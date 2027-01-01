"""Core BYOK service: encrypted CRUD, validation, runtime resolution, and usage tracking."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

import httpx
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.crypto import (
    EncryptionError,
    build_aad,
    decrypt_secret,
    encrypt_secret,
    mask_api_key,
    sanitize_secret_text,
)
from app.core.db import get_sessionmaker
from app.core.errors import AppError, ValidationError
from app.core.valkey import ValkeyCoordinator
from app.models.byok import AIUsageLog, UserAIConfig, UserNotification, UserProviderCredential
from app.models.enums import CredentialType, UsageStatus, ValidationStatus
from app.providers.base import BaseBYOKLLMProvider, ModelInfo, ProviderValidationResult
from app.providers.factory import (
    FallbackBYOKLLMProvider,
    ProviderSwitchCallback,
    create_byok_llm_provider,
)
from app.providers.registry import get_provider_spec, validate_custom_base_url
from app.providers.youtube import YouTubeProvider
from app.repositories.byok import (
    AIUsageLogRepository,
    ProviderCredentialRepository,
    UserAIConfigRepository,
    UserNotificationRepository,
)
from app.services.byok.rotation import ROTATION_REMINDER_KIND
from app.services.llm.provider import TokenUsage

logger = logging.getLogger(__name__)


class BYOKSetupRequiredError(AppError):
    """Raised when a user attempts AI or YouTube processing without valid BYOK credentials."""

    status_code = 403
    default_code = "byok_setup_required"


@dataclass(frozen=True, slots=True)
class BYOKSetupStatus:
    setup_complete: bool
    encryption_configured: bool
    youtube_configured: bool
    youtube_validated: bool
    youtube_status: ValidationStatus | None
    primary_configured: bool
    primary_validated: bool
    primary_provider: str | None
    primary_model: str | None
    backup_configured: bool
    backup_validated: bool
    backup_provider: str | None
    backup_model: str | None
    fallback_enabled: bool
    platform_api_keys_enabled: bool = False
    missing_steps: list[str] = field(default_factory=list)


def record_usage_log(
    session_factory: sessionmaker[Session] | None,
    *,
    user_id: UUID,
    job_id: UUID | None,
    provider: str,
    model: str,
    operation: str,
    usage: TokenUsage | None,
    status: str,
    used_fallback: bool,
    error_code: str | None = None,
    credential_id: UUID | None = None,
) -> None:
    """Persist a single per-user AI/YouTube usage log row without storing prompts or keys.

    Also updates the corresponding credential's last_used_at on successful calls without
    decrypting any secret material.
    """
    factory = session_factory or get_sessionmaker()
    try:
        usage_status = UsageStatus(status)
    except ValueError:
        usage_status = UsageStatus.ERROR

    input_tokens = usage.input_tokens if usage is not None and usage.input_tokens > 0 else None
    output_tokens = usage.output_tokens if usage is not None and usage.output_tokens > 0 else None
    try:
        with factory() as db:
            AIUsageLogRepository(db).add(
                AIUsageLog(
                    user_id=user_id,
                    job_id=job_id,
                    provider=provider[:64],
                    model=(model or "unknown")[:160],
                    operation=operation[:64],
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    status=usage_status,
                    used_fallback=used_fallback,
                    error_code=error_code[:64] if error_code else None,
                )
            )
            if usage_status == UsageStatus.SUCCESS:
                now = datetime.now(UTC)
                if credential_id is not None:
                    ProviderCredentialRepository(db).touch_last_used(
                        user_id, credential_id, at=now
                    )
                else:
                    norm_provider = provider.strip().lower()
                    if norm_provider == "claude":
                        norm_provider = "anthropic"
                    db.execute(
                        update(UserProviderCredential)
                        .where(
                            UserProviderCredential.user_id == user_id,
                            UserProviderCredential.provider == norm_provider,
                            UserProviderCredential.is_active.is_(True),
                        )
                        .values(last_used_at=now)
                    )
            db.commit()
    except Exception:
        logger.exception("Could not persist BYOK usage log for user %s", user_id)


def _normalize_provider(raw: str, cred_type: CredentialType) -> str:
    spec = get_provider_spec(raw)
    if spec.credential_type != cred_type:
        raise ValidationError(
            f"Provider '{spec.display_name}' is type '{spec.credential_type.value}', "
            f"not '{cred_type.value}'.",
            code="provider_type_mismatch",
        )
    return spec.slug


def _decrypt_credential_fields(
    cred: UserProviderCredential,
    settings: Settings,
) -> tuple[str, str | None]:
    aad = build_aad(str(cred.user_id), cred.provider, cred.credential_type.value)
    try:
        api_key = decrypt_secret(cred.encrypted_api_key, aad=aad, settings=settings)
        base_url = (
            decrypt_secret(cred.encrypted_base_url, aad=aad, settings=settings)
            if cred.encrypted_base_url
            else None
        )
    except EncryptionError as exc:
        raise BYOKSetupRequiredError(
            f"Stored credential for '{cred.provider}' could not be decrypted. "
            "Please re-save your API key in Settings -> API Providers.",
            code="byok_decryption_failed",
        ) from exc
    return api_key, base_url


class BYOKService:
    """High-level manager for encrypted per-user BYOK credentials and provider resolution."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.http_client = http_client
        self.creds = ProviderCredentialRepository(db)
        self.configs = UserAIConfigRepository(db)
        self.usage = AIUsageLogRepository(db)
        self.notifications = UserNotificationRepository(db)

    def list_credentials(self, user_id: UUID) -> list[UserProviderCredential]:
        return self.creds.list_for_user(user_id)

    def get_credential(self, user_id: UUID, credential_id: UUID) -> UserProviderCredential:
        return self.creds.get_or_raise(user_id, credential_id)

    def upsert_credential(
        self,
        user_id: UUID,
        *,
        provider: str,
        credential_type: CredentialType,
        api_key: str,
        base_url: str | None = None,
        display_label: str | None = None,
        is_active: bool = True,
    ) -> UserProviderCredential:
        slug = _normalize_provider(provider, credential_type)
        spec = get_provider_spec(slug)
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise ValidationError("API key must not be empty.", code="empty_credential")

        encrypted_base: str | None = None
        base_host: str | None = None
        aad = build_aad(str(user_id), slug, credential_type.value)
        if base_url and base_url.strip():
            norm_url, base_host = validate_custom_base_url(
                base_url, is_production=self.settings.is_restricted_env
            )
            encrypted_base = encrypt_secret(norm_url, aad=aad, settings=self.settings)
        elif spec.requires_base_url:
            raise ValidationError(
                f"{spec.display_name} requires a custom base URL.",
                code="base_url_required",
            )

        encrypted_key = encrypt_secret(cleaned_key, aad=aad, settings=self.settings)
        key_hint = mask_api_key(cleaned_key)
        now = datetime.now(UTC)
        existing = self.creds.get_by_provider(user_id, slug, credential_type)
        if existing is not None:
            existing.encrypted_api_key = encrypted_key
            existing.key_hint = key_hint
            existing.encrypted_base_url = encrypted_base
            existing.base_url_host = base_host
            if display_label is not None:
                existing.display_label = display_label.strip() or None
            existing.is_active = is_active
            existing.validation_status = ValidationStatus.PENDING
            existing.last_validated_at = None
            existing.last_validation_error = None
            existing.last_rotated_at = now
            existing.last_rotation_reminder_at = None
            existing.rotation_reminder_dismissed_at = None
            self.notifications.dismiss_for_credential(
                user_id, existing.id, kind=ROTATION_REMINDER_KIND, at=now
            )
            row = self.creds.save(existing)
        else:
            row = self.creds.add(
                UserProviderCredential(
                    user_id=user_id,
                    provider=slug,
                    credential_type=credential_type,
                    display_label=(display_label.strip() or None) if display_label else None,
                    encrypted_api_key=encrypted_key,
                    key_hint=key_hint,
                    encrypted_base_url=encrypted_base,
                    base_url_host=base_host,
                    is_active=is_active,
                    validation_status=ValidationStatus.PENDING,
                    last_rotated_at=now,
                    last_rotation_reminder_at=None,
                    rotation_reminder_dismissed_at=None,
                )
            )
        return row

    def update_credential(
        self,
        user_id: UUID,
        credential_id: UUID,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        display_label: str | None = None,
        is_active: bool | None = None,
    ) -> UserProviderCredential:
        cred = self.creds.get_or_raise(user_id, credential_id)
        spec = get_provider_spec(cred.provider)
        aad = build_aad(str(user_id), cred.provider, cred.credential_type.value)
        must_revalidate = False

        if api_key is not None:
            cleaned_key = api_key.strip()
            if not cleaned_key:
                raise ValidationError("API key must not be empty.", code="empty_credential")
            now = datetime.now(UTC)
            cred.encrypted_api_key = encrypt_secret(cleaned_key, aad=aad, settings=self.settings)
            cred.key_hint = mask_api_key(cleaned_key)
            cred.last_rotated_at = now
            cred.last_rotation_reminder_at = None
            cred.rotation_reminder_dismissed_at = None
            self.notifications.dismiss_for_credential(
                user_id, cred.id, kind=ROTATION_REMINDER_KIND, at=now
            )
            must_revalidate = True

        if base_url is not None:
            if base_url.strip():
                norm_url, base_host = validate_custom_base_url(
                    base_url, is_production=self.settings.is_restricted_env
                )
                cred.encrypted_base_url = encrypt_secret(norm_url, aad=aad, settings=self.settings)
                cred.base_url_host = base_host
            else:
                if spec.requires_base_url:
                    raise ValidationError(
                        f"{spec.display_name} requires a custom base URL.",
                        code="base_url_required",
                    )
                cred.encrypted_base_url = None
                cred.base_url_host = None
            must_revalidate = True

        if display_label is not None:
            cred.display_label = display_label.strip() or None
        if is_active is not None:
            cred.is_active = is_active
        if must_revalidate:
            cred.validation_status = ValidationStatus.PENDING
            cred.last_validated_at = None
            cred.last_validation_error = None
        return self.creds.save(cred)

    def mark_credential_rotated(
        self,
        user_id: UUID,
        credential_id: UUID,
    ) -> UserProviderCredential:
        """Reset rotation cycle timestamps and dismiss active rotation reminders."""
        cred = self.creds.get_or_raise(user_id, credential_id)
        now = datetime.now(UTC)
        cred.last_rotated_at = now
        cred.last_rotation_reminder_at = None
        cred.rotation_reminder_dismissed_at = None
        self.notifications.dismiss_for_credential(
            user_id, cred.id, kind=ROTATION_REMINDER_KIND, at=now
        )
        return self.creds.save(cred)

    def dismiss_rotation_reminder(
        self,
        user_id: UUID,
        credential_id: UUID,
    ) -> UserProviderCredential:
        """Mark the current rotation reminder dismissed without modifying the credential."""
        cred = self.creds.get_or_raise(user_id, credential_id)
        now = datetime.now(UTC)
        cred.rotation_reminder_dismissed_at = now
        self.notifications.dismiss_for_credential(
            user_id, cred.id, kind=ROTATION_REMINDER_KIND, at=now
        )
        return self.creds.save(cred)

    def list_notifications(
        self,
        user_id: UUID,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[UserNotification]:
        return self.notifications.list_active_for_user(user_id, limit=limit, offset=offset)

    def dismiss_notification(
        self,
        user_id: UUID,
        notification_id: UUID,
    ) -> UserNotification:
        note = self.notifications.get_or_raise(user_id, notification_id)
        dismissed = self.notifications.dismiss(user_id, note.id, at=datetime.now(UTC))
        return dismissed or note

    def delete_credential(self, user_id: UUID, credential_id: UUID) -> None:
        cred = self.creds.get_or_raise(user_id, credential_id)
        cfg = self.configs.get_for_user(user_id)
        if cfg is not None:
            if cfg.primary_provider_id == cred.id:
                cfg.primary_provider_id = None
                cfg.primary_model = None
            if cfg.backup_provider_id == cred.id:
                cfg.backup_provider_id = None
                cfg.backup_model = None
            self.configs.save(cfg)
        self.notifications.delete_for_credential(user_id, cred.id)
        self.db.expire(cred, ["notifications"])
        self.creds.delete(cred)

    async def validate_credential(
        self,
        user_id: UUID,
        credential_id: UUID,
    ) -> tuple[UserProviderCredential, ProviderValidationResult]:
        cred = self.creds.get_or_raise(user_id, credential_id)
        api_key, base_url = _decrypt_credential_fields(cred, self.settings)

        if cred.credential_type == CredentialType.YOUTUBE:
            yt = YouTubeProvider(api_key=api_key, http_client=self.http_client)
            result = await yt.validate_connection()
        else:
            spec = get_provider_spec(cred.provider)
            placeholder_model = (
                spec.suggested_models[0] if spec.suggested_models else "validation-probe"
            )
            llm = create_byok_llm_provider(
                cred.provider,
                api_key=api_key,
                model=placeholder_model,
                base_url=base_url,
                http_client=self.http_client,
                enforce_ssrf=self.settings.is_restricted_env,
            )
            result = await llm.validate_connection()

        cred.validation_status = result.status
        if result.ok:
            cred.last_validated_at = datetime.now(UTC)
            cred.last_validation_error = None
        else:
            sanitized_message = sanitize_secret_text(result.message, (api_key,))
            cred.last_validation_error = sanitized_message
            result = ProviderValidationResult(
                ok=result.ok,
                status=result.status,
                message=sanitized_message,
                error_code=result.error_code,
                available_models=result.available_models,
            )
        saved = self.creds.save(cred)
        return saved, result

    async def list_models_for_credential(
        self,
        user_id: UUID,
        credential_id: UUID,
    ) -> list[ModelInfo]:
        cred = self.creds.get_or_raise(user_id, credential_id)
        if cred.credential_type != CredentialType.LLM:
            return []
        api_key, base_url = _decrypt_credential_fields(cred, self.settings)
        spec = get_provider_spec(cred.provider)
        placeholder_model = spec.suggested_models[0] if spec.suggested_models else "model-list"
        llm = create_byok_llm_provider(
            cred.provider,
            api_key=api_key,
            model=placeholder_model,
            base_url=base_url,
            http_client=self.http_client,
            enforce_ssrf=self.settings.is_restricted_env,
        )
        return await llm.list_models()

    def get_ai_config(self, user_id: UUID) -> UserAIConfig:
        return self.configs.get_or_create(user_id)

    def update_ai_config(
        self,
        user_id: UUID,
        *,
        primary_provider_id: UUID | None = None,
        backup_provider_id: UUID | None = None,
        primary_model: str | None = None,
        backup_model: str | None = None,
        fallback_enabled: bool | None = None,
        fields_set: set[str] | None = None,
    ) -> UserAIConfig:
        cfg = self.configs.get_or_create(user_id)
        present = fields_set if fields_set is not None else {
            k
            for k, v in (
                ("primary_provider_id", primary_provider_id),
                ("backup_provider_id", backup_provider_id),
                ("primary_model", primary_model),
                ("backup_model", backup_model),
                ("fallback_enabled", fallback_enabled),
            )
            if v is not None
        }

        if "primary_provider_id" in present:
            if primary_provider_id is not None:
                cred = self.creds.get_or_raise(user_id, primary_provider_id)
                if cred.credential_type != CredentialType.LLM:
                    raise ValidationError(
                        "Primary AI provider must be an LLM credential.",
                        code="invalid_primary_provider",
                    )
            cfg.primary_provider_id = primary_provider_id

        if "backup_provider_id" in present:
            if backup_provider_id is not None:
                cred = self.creds.get_or_raise(user_id, backup_provider_id)
                if cred.credential_type != CredentialType.LLM:
                    raise ValidationError(
                        "Backup AI provider must be an LLM credential.",
                        code="invalid_backup_provider",
                    )
            cfg.backup_provider_id = backup_provider_id

        if "primary_model" in present:
            cfg.primary_model = (
                primary_model.strip() if primary_model and primary_model.strip() else None
            )
        if "backup_model" in present:
            cfg.backup_model = (
                backup_model.strip() if backup_model and backup_model.strip() else None
            )
        if "fallback_enabled" in present and fallback_enabled is not None:
            cfg.fallback_enabled = fallback_enabled

        return self.configs.save(cfg)

    def get_setup_status(self, user_id: UUID) -> BYOKSetupStatus:
        encryption_ok = bool(
            self.settings.byok_encryption_key and self.settings.byok_encryption_key.strip()
        )
        yt = self.creds.get_active_youtube(user_id)
        cfg = self.configs.get_for_user(user_id)

        primary_cred = (
            self.creds.get_by_id(user_id, cfg.primary_provider_id)
            if cfg is not None and cfg.primary_provider_id is not None
            else None
        )
        backup_cred = (
            self.creds.get_by_id(user_id, cfg.backup_provider_id)
            if cfg is not None and cfg.backup_provider_id is not None
            else None
        )

        yt_configured = yt is not None and yt.is_active
        yt_validated = (
            yt is not None and yt.is_active and yt.validation_status == ValidationStatus.VALID
        )

        primary_configured = primary_cred is not None and primary_cred.is_active
        primary_validated = (
            primary_cred is not None
            and primary_cred.is_active
            and primary_cred.validation_status == ValidationStatus.VALID
        )
        backup_configured = backup_cred is not None and backup_cred.is_active
        backup_validated = (
            backup_cred is not None
            and backup_cred.is_active
            and backup_cred.validation_status == ValidationStatus.VALID
        )

        missing: list[str] = []
        if not primary_configured:
            missing.append("Configure your primary AI provider key")
        elif not primary_validated:
            missing.append("Validate your primary AI provider key")

        # YouTube Data API v3 and backup AI provider are optional;
        # public videos and playlists use transcript-first extraction + oEmbed/youtubei.
        setup_complete = primary_validated
        return BYOKSetupStatus(
            setup_complete=setup_complete,
            encryption_configured=encryption_ok,
            youtube_configured=yt_configured,
            youtube_validated=yt_validated,
            youtube_status=yt.validation_status if yt is not None else None,
            primary_configured=primary_configured,
            primary_validated=primary_validated,
            primary_provider=primary_cred.provider if primary_cred is not None else None,
            primary_model=cfg.primary_model if cfg is not None else None,
            backup_configured=backup_configured,
            backup_validated=backup_validated,
            backup_provider=backup_cred.provider if backup_cred is not None else None,
            backup_model=cfg.backup_model if cfg is not None else None,
            fallback_enabled=cfg.fallback_enabled if cfg is not None else True,
            platform_api_keys_enabled=self.settings.platform_api_keys_enabled,
            missing_steps=missing,
        )

    def require_setup_complete(self, user_id: UUID) -> BYOKSetupStatus:
        status = self.get_setup_status(user_id)
        if not status.setup_complete:
            joined = "; ".join(status.missing_steps)
            raise BYOKSetupRequiredError(
                f"Complete BYOK setup in Settings -> API Providers before creating "
                f"YouTube courses ({joined}).",
                code="byok_setup_incomplete",
                details={"missing_steps": status.missing_steps},
            )
        return status

    def resolve_optional_youtube_provider(
        self,
        user_id: UUID,
        *,
        session_factory: sessionmaker[Session] | None = None,
    ) -> YouTubeProvider | None:
        """Return user's YouTubeProvider if configured and active, else None."""
        yt = self.creds.get_active_youtube(user_id)
        if yt is None:
            return None
        return self.resolve_youtube_provider(user_id, session_factory=session_factory)

    def resolve_youtube_provider(
        self,
        user_id: UUID,
        *,
        session_factory: sessionmaker[Session] | None = None,
    ) -> YouTubeProvider:
        yt = self.creds.get_active_youtube(user_id)
        if yt is None:
            raise BYOKSetupRequiredError(
                "YouTube Data API v3 key is required. Add and validate your key in "
                "Settings -> API Providers.",
                code="byok_youtube_required",
            )
        api_key, _ = _decrypt_credential_fields(yt, self.settings)
        yt_id = yt.id
        session_bind = self.db.get_bind()

        def _mark_used() -> None:
            now = datetime.now(UTC)
            if session_factory is not None:
                try:
                    with session_factory() as tx_db:
                        ProviderCredentialRepository(tx_db).touch_last_used(
                            user_id, yt_id, at=now
                        )
                        tx_db.commit()
                except Exception:
                    logger.exception(
                        "Could not persist YouTube last_used_at for user %s", user_id
                    )
                return
            if self.db.is_active and self.db.in_transaction():
                try:
                    ProviderCredentialRepository(self.db).touch_last_used(
                        user_id, yt_id, at=now
                    )
                except Exception:
                    logger.exception(
                        "Could not update YouTube last_used_at for user %s", user_id
                    )
                return
            try:
                with sessionmaker(bind=session_bind)() as tx_db:
                    ProviderCredentialRepository(tx_db).touch_last_used(
                        user_id, yt_id, at=now
                    )
                    tx_db.commit()
            except Exception:
                logger.exception(
                    "Could not persist YouTube last_used_at for user %s", user_id
                )

        return YouTubeProvider(
            api_key=api_key,
            http_client=self.http_client,
            on_used=_mark_used,
        )

    def resolve_gemini_key_for_user(self, user_id: UUID) -> str | None:
        """Return user's own active decrypted Gemini key (e.g. for audio fallback), or None."""
        cred = self.creds.get_by_provider(user_id, "gemini", CredentialType.LLM)
        if cred is None or not cred.is_active:
            return None
        try:
            api_key, _ = _decrypt_credential_fields(cred, self.settings)
        except BYOKSetupRequiredError:
            return None
        return api_key

    def resolve_llm_provider(
        self,
        user_id: UUID,
        *,
        job_id: UUID | None = None,
        operation: str = "generation",
        timeout_seconds: float = 90.0,
        session_factory: sessionmaker[Session] | None = None,
        on_provider_switch: ProviderSwitchCallback | None = None,
    ) -> FallbackBYOKLLMProvider:
        cfg = self.configs.get_for_user(user_id)
        if cfg is None or cfg.primary_provider_id is None:
            raise BYOKSetupRequiredError(
                "No primary AI provider configured. Add and validate your API keys in "
                "Settings -> API Providers.",
                code="byok_llm_required",
            )
        primary_cred = self.creds.get_by_id(user_id, cfg.primary_provider_id)
        if primary_cred is None or not primary_cred.is_active:
            raise BYOKSetupRequiredError(
                "Your selected primary AI provider credential is missing or disabled. "
                "Update it in Settings -> API Providers.",
                code="byok_llm_required",
            )

        primary_key, primary_base = _decrypt_credential_fields(primary_cred, self.settings)
        primary_llm: BaseBYOKLLMProvider = create_byok_llm_provider(
            primary_cred.provider,
            api_key=primary_key,
            model=cfg.primary_model,
            base_url=primary_base,
            timeout_seconds=timeout_seconds,
            http_client=self.http_client,
            enforce_ssrf=self.settings.is_restricted_env,
        )

        primary_cred_id = primary_cred.id
        primary_provider_slug = primary_cred.provider
        backup_cred_id: UUID | None = None
        backup_provider_slug: str | None = None
        backup_llm: BaseBYOKLLMProvider | None = None
        if cfg.fallback_enabled and cfg.backup_provider_id is not None:
            backup_cred = self.creds.get_by_id(user_id, cfg.backup_provider_id)
            if (
                backup_cred is not None
                and backup_cred.is_active
                and backup_cred.id != primary_cred.id
            ):
                try:
                    backup_key, backup_base = _decrypt_credential_fields(
                        backup_cred, self.settings
                    )
                    backup_llm = create_byok_llm_provider(
                        backup_cred.provider,
                        api_key=backup_key,
                        model=cfg.backup_model,
                        base_url=backup_base,
                        timeout_seconds=timeout_seconds,
                        http_client=self.http_client,
                        enforce_ssrf=self.settings.is_restricted_env,
                    )
                    backup_cred_id = backup_cred.id
                    backup_provider_slug = backup_cred.provider
                except Exception as exc:
                    logger.warning(
                        "Backup BYOK credential for user %s unavailable (%s); primary only",
                        user_id,
                        type(exc).__name__,
                    )
                    backup_llm = None

        def _record(
            provider_slug: str,
            model_name: str,
            op_name: str,
            usage: TokenUsage | None,
            status: str,
            used_fallback: bool,
            error_code: str | None,
        ) -> None:
            resolved_cred_id: UUID | None = None
            if used_fallback and backup_cred_id is not None:
                resolved_cred_id = backup_cred_id
            elif provider_slug == primary_provider_slug:
                resolved_cred_id = primary_cred_id
            elif backup_provider_slug is not None and provider_slug == backup_provider_slug:
                resolved_cred_id = backup_cred_id
            record_usage_log(
                session_factory,
                user_id=user_id,
                job_id=job_id,
                provider=provider_slug,
                model=model_name,
                operation=op_name,
                usage=usage,
                status=status,
                used_fallback=used_fallback,
                error_code=error_code,
                credential_id=resolved_cred_id,
            )

        cooldown_scope = f"{user_id}:{primary_cred.provider}:{primary_llm.model_name}"
        coordinator = ValkeyCoordinator(self.settings.redis_url)
        return FallbackBYOKLLMProvider(
            primary_llm,
            backup=backup_llm,
            fallback_enabled=cfg.fallback_enabled,
            operation=operation,
            usage_recorder=_record,
            coordinator=coordinator,
            cooldown_scope=cooldown_scope,
            on_provider_switch=on_provider_switch,
        )
