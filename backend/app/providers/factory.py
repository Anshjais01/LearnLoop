"""Factory for instantiating user-scoped BYOK providers and bounded fallback wrapper."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from typing import TypeVar

import httpx
from pydantic import BaseModel

from app.core.errors import ValidationError
from app.core.valkey import ValkeyCoordinator
from app.providers.base import BaseBYOKLLMProvider
from app.providers.llm.anthropic import AnthropicBYOKProvider
from app.providers.llm.gemini import GeminiBYOKProvider
from app.providers.llm.groq import GroqBYOKProvider
from app.providers.llm.openai import OpenAIBYOKProvider
from app.providers.llm.openai_compatible import OpenAICompatibleBYOKProvider
from app.providers.registry import get_provider_spec
from app.services.llm.provider import LLMError, LLMResult, TokenUsage

T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger(__name__)

# Retryable transient errors (bounded retry on primary before fallback).
RETRYABLE_TRANSIENT_CODES = frozenset(
    {
        "llm_high_demand",
        "llm_timeout",
        "llm_connection_error",
        "llm_rate_limited",
        "llm_token_quota_exceeded",
    }
)
# Backward-compatible alias used by older imports/tests.
FALLBACK_TRANSIENT_CODES = RETRYABLE_TRANSIENT_CODES

# Errors that warrant switching to the user's configured backup provider (e.g. Groq).
# Non-retryable quota/auth/model errors skip primary retries and switch immediately.
FALLBACK_ELIGIBLE_CODES = frozenset(
    {
        "llm_high_demand",
        "llm_timeout",
        "llm_connection_error",
        "llm_rate_limited",
        "llm_token_quota_exceeded",
        "llm_daily_quota_exceeded",
        "llm_quota_exceeded",
        "llm_auth_failed",
        "llm_model_not_found",
        "llm_output_parse_error",
    }
)

_DAILY_QUOTA_COOLDOWN_SECONDS = 3600
_SHORT_QUOTA_COOLDOWN_SECONDS = 60

UsageRecorder = Callable[
    [str, str, str, TokenUsage | None, str, bool, str | None],
    None,
]
ProviderSwitchCallback = Callable[[str, str, str], None]


def create_byok_llm_provider(
    provider_slug: str,
    *,
    api_key: str,
    model: str | None = None,
    base_url: str | None = None,
    timeout_seconds: float = 90.0,
    http_client: httpx.AsyncClient | None = None,
    enforce_ssrf: bool = False,
) -> BaseBYOKLLMProvider:
    """Instantiate a concrete BYOK LLM provider from decrypted user credentials."""
    spec = get_provider_spec(provider_slug)
    resolved_model = (model or (spec.suggested_models[0] if spec.suggested_models else "")).strip()
    if not resolved_model:
        raise ValidationError(
            f"Please specify a model ID for {spec.display_name}.",
            code="model_required",
        )

    if spec.slug == "gemini":
        return GeminiBYOKProvider(
            api_key=api_key,
            model=resolved_model,
            timeout_seconds=timeout_seconds,
            http_client=http_client,
        )
    if spec.slug == "anthropic":
        return AnthropicBYOKProvider(
            api_key=api_key,
            model=resolved_model,
            timeout_seconds=timeout_seconds,
            http_client=http_client,
        )
    if spec.slug == "groq":
        return GroqBYOKProvider(
            api_key=api_key,
            model=resolved_model,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            http_client=http_client,
            enforce_ssrf=enforce_ssrf,
        )
    if spec.slug == "openai":
        return OpenAIBYOKProvider(
            api_key=api_key,
            model=resolved_model,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            http_client=http_client,
            enforce_ssrf=enforce_ssrf,
        )

    resolved_base_url = (base_url or spec.default_base_url or "").strip()
    if not resolved_base_url:
        raise ValidationError(
            f"{spec.display_name} requires a custom base URL.",
            code="base_url_required",
        )
    return OpenAICompatibleBYOKProvider(
        api_key=api_key,
        base_url=resolved_base_url,
        model=resolved_model,
        provider_slug=spec.slug,
        provider_label=spec.display_name,
        timeout_seconds=timeout_seconds,
        http_client=http_client,
        enforce_ssrf=enforce_ssrf,
    )


def _classify_usage_status(exc: LLMError) -> str:
    if exc.code in ("llm_auth_failed", "llm_api_key_missing"):
        return "auth_failed"
    if exc.code in (
        "llm_rate_limited",
        "llm_quota_exceeded",
        "llm_daily_quota_exceeded",
        "llm_token_quota_exceeded",
    ):
        return "rate_limited"
    return "error"


def _cooldown_ttl_for_error(exc: LLMError) -> int | None:
    if exc.code in ("llm_daily_quota_exceeded", "llm_quota_exceeded"):
        if exc.retry_after_seconds is not None and exc.retry_after_seconds > 0:
            return min(max(int(exc.retry_after_seconds), 60), 86_400)
        return _DAILY_QUOTA_COOLDOWN_SECONDS
    if exc.code in ("llm_rate_limited", "llm_token_quota_exceeded"):
        if exc.retry_after_seconds is not None and exc.retry_after_seconds > 0:
            return min(max(int(exc.retry_after_seconds), 15), 3600)
        return _SHORT_QUOTA_COOLDOWN_SECONDS
    # Note: llm_high_demand (HTTP 503) uses in-job sticky fallback (_active_is_backup)
    # rather than a cross-job quota cooldown so manual retries aren't blocked when no backup exists.
    return None


class FallbackBYOKLLMProvider(BaseBYOKLLMProvider):
    """Wraps a user's primary LLM with bounded retries, optional backup fallback, and usage logs.

    NEVER uses any platform/developer-owned credentials.
    """

    def __init__(
        self,
        primary: BaseBYOKLLMProvider,
        *,
        backup: BaseBYOKLLMProvider | None = None,
        fallback_enabled: bool = True,
        operation: str = "generation",
        max_primary_attempts: int = 2,
        usage_recorder: UsageRecorder | None = None,
        coordinator: ValkeyCoordinator | None = None,
        cooldown_scope: str | None = None,
        on_provider_switch: ProviderSwitchCallback | None = None,
    ) -> None:
        self._primary = primary
        self._backup = backup
        self._fallback_enabled = fallback_enabled and backup is not None
        self._operation = operation
        self._max_primary_attempts = max(1, min(max_primary_attempts, 2))
        self._usage_recorder = usage_recorder
        self._coordinator = coordinator
        self._cooldown_scope = cooldown_scope
        self._on_provider_switch = on_provider_switch
        self._active_is_backup: bool = False
        self.provider_slug = primary.provider_slug
        self.last_provider_used: str = primary.provider_slug
        self.last_model_used: str = primary.model_name
        self.last_used_fallback: bool = False
        self.last_failure_reason: str | None = None
        self.retry_count: int = 0

    @property
    def active_provider_slug(self) -> str:
        if self._active_is_backup and self._backup is not None:
            return self._backup.provider_slug
        return self._primary.provider_slug

    @property
    def model_name(self) -> str:
        return self._primary.model_name

    @property
    def supports_video_url(self) -> bool:
        return hasattr(self._primary, "generate_structured_from_video")

    @property
    def fallback_enabled(self) -> bool:
        return self._fallback_enabled

    @property
    def backup_provider_slug(self) -> str | None:
        return self._backup.provider_slug if self._backup is not None else None

    @property
    def backup_supports_video_url(self) -> bool:
        return self._backup is not None and hasattr(
            self._backup, "generate_structured_from_video"
        )

    @property
    def active_is_backup(self) -> bool:
        return self._active_is_backup

    def activate_backup_for_transcript_fallback(self, reason: str) -> bool:
        """Switch sticky to backup for transcript-based continuation after a video failure."""
        if not self._fallback_enabled or self._backup is None:
            return False
        self._notify_switch(reason)
        return True

    def _record(
        self,
        provider_slug: str,
        model_name: str,
        usage: TokenUsage | None,
        status: str,
        used_fallback: bool,
        error_code: str | None = None,
        operation_override: str | None = None,
    ) -> None:
        if self._usage_recorder is None:
            return
        try:
            self._usage_recorder(
                provider_slug,
                model_name,
                operation_override or self._operation,
                usage,
                status,
                used_fallback,
                error_code,
            )
        except Exception:
            logger.exception("Failed to record BYOK usage log")

    def _can_fallback(self, exc: LLMError) -> bool:
        return (
            self._fallback_enabled
            and self._backup is not None
            and exc.code in FALLBACK_ELIGIBLE_CODES
        )

    def _notify_switch(self, reason: str) -> None:
        if self._backup is None:
            return
        was_backup = self._active_is_backup
        self._active_is_backup = True
        self.last_failure_reason = reason
        if not was_backup and self._on_provider_switch is not None:
            try:
                self._on_provider_switch(
                    self._primary.provider_slug,
                    self._backup.provider_slug,
                    reason,
                )
            except Exception:
                logger.exception("Provider switch callback failed")

    async def _check_primary_cooldown(self) -> tuple[bool, str | None]:
        if self._coordinator is None or not self._cooldown_scope:
            return False, None
        return await self._coordinator.is_llm_in_cooldown(self._cooldown_scope)

    async def _maybe_set_cooldown(self, exc: LLMError) -> None:
        if self._coordinator is None or not self._cooldown_scope:
            return
        ttl = _cooldown_ttl_for_error(exc)
        if ttl is not None:
            await self._coordinator.set_llm_cooldown(
                self._cooldown_scope,
                reason=exc.code,
                ttl_seconds=ttl,
            )

    def _with_missing_backup_hint(self, exc: LLMError) -> LLMError:
        hint_codes = (
            "llm_daily_quota_exceeded",
            "llm_quota_exceeded",
            "llm_rate_limited",
            "llm_token_quota_exceeded",
            "llm_auth_failed",
            "llm_high_demand",
        )
        if exc.code not in hint_codes:
            return exc
        if "Settings -> API Providers" in exc.message:
            return exc
        if self._backup is None:
            hint = (
                f"{exc.message} Progress has been saved. Configure a backup AI provider "
                "(such as Groq) in Settings -> API Providers to resume from this checkpoint."
            )
        elif not self._fallback_enabled:
            hint = (
                f"{exc.message} Progress has been saved. Automatic fallback is disabled; "
                "enable backup fallback in Settings -> API Providers or retry when the "
                "primary provider recovers."
            )
        else:
            return exc
        wrapped = LLMError(
            hint,
            retry_after_seconds=exc.retry_after_seconds,
            quota_scope=exc.quota_scope,
        )
        wrapped.code = exc.code
        wrapped.http_status = exc.http_status
        return wrapped

    async def validate_connection(self) -> object:  # type: ignore[override]
        return await self._primary.validate_connection()

    async def list_models(self) -> list[object]:  # type: ignore[override]
        return await self._primary.list_models()  # type: ignore[return-value]

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        return await self.generate_text(
            prompt, system=system, max_tokens=max_tokens, temperature=temperature
        )

    def _should_retry_primary(self, attempt: int, exc: LLMError) -> bool:
        if attempt + 1 >= self._max_primary_attempts:
            return False
        if exc.code not in RETRYABLE_TRANSIENT_CODES:
            return False
        retry_after = getattr(exc, "retry_after_seconds", None)
        return not (retry_after is not None and retry_after > 60.0)

    async def generate_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        in_cooldown, cooldown_reason = await self._check_primary_cooldown()
        if (self._active_is_backup or in_cooldown) and self._fallback_enabled and self._backup:
            self._notify_switch(cooldown_reason or self.last_failure_reason or "cooldown")
            return await self._run_backup_text(
                prompt, system=system, max_tokens=max_tokens, temperature=temperature
            )
        if in_cooldown and not self._backup:
            err = LLMError(
                f"Primary provider ({self._primary.provider_slug}) is in cooldown "
                f"({cooldown_reason or 'quota'}). Progress has been saved. Configure a backup "
                "AI provider (such as Groq) in Settings -> API Providers to resume.",
                quota_scope="rpd" if cooldown_reason == "llm_daily_quota_exceeded" else "rpm",
            )
            err.code = cooldown_reason or "llm_daily_quota_exceeded"
            err.http_status = 429
            raise err

        last_exc: LLMError | None = None
        for attempt in range(self._max_primary_attempts):
            try:
                res = await self._primary.generate_text(
                    prompt, system=system, max_tokens=max_tokens, temperature=temperature
                )
                self.last_provider_used = self._primary.provider_slug
                self.last_model_used = res.model
                self.last_used_fallback = False
                self._record(
                    self._primary.provider_slug, res.model, res.usage, "success", False
                )
                return res
            except LLMError as exc:
                last_exc = exc
                self.last_failure_reason = exc.code
                self._record(
                    self._primary.provider_slug,
                    self._primary.model_name,
                    None,
                    _classify_usage_status(exc),
                    False,
                    exc.code,
                )
                if self._should_retry_primary(attempt, exc):
                    self.retry_count += 1
                    continue
                break

        assert last_exc is not None
        await self._maybe_set_cooldown(last_exc)
        if self._can_fallback(last_exc) and self._backup is not None:
            logger.warning(
                "Primary provider %s failed (%s); falling back to backup %s",
                self._primary.provider_slug,
                last_exc.code,
                self._backup.provider_slug,
            )
            self._notify_switch(last_exc.code)
            try:
                return await self._run_backup_text(
                    prompt, system=system, max_tokens=max_tokens, temperature=temperature
                )
            except LLMError as fb_exc:
                raise fb_exc from last_exc
        raise self._with_missing_backup_hint(last_exc)

    async def _run_backup_text(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        assert self._backup is not None
        try:
            res = await self._backup.generate_text(
                prompt, system=system, max_tokens=max_tokens, temperature=temperature
            )
            self.last_provider_used = self._backup.provider_slug
            self.last_model_used = res.model
            self.last_used_fallback = True
            self._record(self._backup.provider_slug, res.model, res.usage, "success", True)
            return res
        except LLMError as fb_exc:
            self.last_provider_used = self._backup.provider_slug
            self.last_model_used = self._backup.model_name
            self.last_used_fallback = True
            self.last_failure_reason = fb_exc.code
            self._record(
                self._backup.provider_slug,
                self._backup.model_name,
                None,
                _classify_usage_status(fb_exc),
                True,
                fb_exc.code,
            )
            raise

    async def generate_structured(
        self,
        schema: type[T],
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        op_name = f"structured:{schema.__name__}"[:64]
        in_cooldown, cooldown_reason = await self._check_primary_cooldown()
        if (self._active_is_backup or in_cooldown) and self._fallback_enabled and self._backup:
            self._notify_switch(cooldown_reason or self.last_failure_reason or "cooldown")
            return await self._run_backup_structured(
                schema,
                prompt,
                system=system,
                max_tokens=max_tokens,
                temperature=temperature,
                op_name=op_name,
            )
        if in_cooldown and not self._backup:
            err = LLMError(
                f"Primary provider ({self._primary.provider_slug}) is in cooldown "
                f"({cooldown_reason or 'quota'}). Progress has been saved. Configure a backup "
                "AI provider (such as Groq) in Settings -> API Providers to resume.",
                quota_scope="rpd" if cooldown_reason == "llm_daily_quota_exceeded" else "rpm",
            )
            err.code = cooldown_reason or "llm_daily_quota_exceeded"
            err.http_status = 429
            raise err

        last_exc: LLMError | None = None
        for attempt in range(self._max_primary_attempts):
            try:
                res = await self._primary.generate_structured(
                    schema, prompt, system=system, max_tokens=max_tokens, temperature=temperature
                )
                self.last_provider_used = self._primary.provider_slug
                self.last_model_used = res.model
                self.last_used_fallback = False
                self._record(
                    self._primary.provider_slug,
                    res.model,
                    res.usage,
                    "success",
                    False,
                    operation_override=op_name,
                )
                return res
            except LLMError as exc:
                last_exc = exc
                self.last_failure_reason = exc.code
                self._record(
                    self._primary.provider_slug,
                    self._primary.model_name,
                    None,
                    _classify_usage_status(exc),
                    False,
                    exc.code,
                    operation_override=op_name,
                )
                if self._should_retry_primary(attempt, exc):
                    self.retry_count += 1
                    continue
                break

        assert last_exc is not None
        await self._maybe_set_cooldown(last_exc)
        if self._can_fallback(last_exc) and self._backup is not None:
            logger.warning(
                "Primary provider %s failed (%s) on %s; falling back to backup %s",
                self._primary.provider_slug,
                last_exc.code,
                op_name,
                self._backup.provider_slug,
            )
            self._notify_switch(last_exc.code)
            try:
                return await self._run_backup_structured(
                    schema,
                    prompt,
                    system=system,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    op_name=op_name,
                )
            except LLMError as fb_exc:
                raise fb_exc from last_exc
        raise self._with_missing_backup_hint(last_exc)

    async def _run_backup_structured(
        self,
        schema: type[T],
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.0,
        op_name: str,
    ) -> LLMResult[T]:
        assert self._backup is not None
        try:
            res = await self._backup.generate_structured(
                schema, prompt, system=system, max_tokens=max_tokens, temperature=temperature
            )
            self.last_provider_used = self._backup.provider_slug
            self.last_model_used = res.model
            self.last_used_fallback = True
            self._record(
                self._backup.provider_slug,
                res.model,
                res.usage,
                "success",
                True,
                operation_override=op_name,
            )
            return res
        except LLMError as fb_exc:
            self.last_provider_used = self._backup.provider_slug
            self.last_model_used = self._backup.model_name
            self.last_used_fallback = True
            self.last_failure_reason = fb_exc.code
            self._record(
                self._backup.provider_slug,
                self._backup.model_name,
                None,
                _classify_usage_status(fb_exc),
                True,
                fb_exc.code,
                operation_override=op_name,
            )
            raise

    async def generate_structured_from_video(
        self,
        schema: type[T],
        video_url: str,
        prompt: str,
        system: str | None = None,
        *,
        start_seconds: int | None = None,
        end_seconds: int | None = None,
        fps: float | None = None,
        max_tokens: int = 8192,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        video_fn = getattr(self._primary, "generate_structured_from_video", None)
        if video_fn is None:
            err = LLMError(
                f"Your primary provider ({self._primary.provider_slug}) does not support native "
                "YouTube video analysis. Switch your primary provider to Google Gemini in "
                "Settings -> API Providers, or upload a transcript."
            )
            err.code = "llm_video_provider_required"
            err.http_status = 422
            raise err

        op_name = f"video:{schema.__name__}"[:64]
        backup_video_fn = (
            getattr(self._backup, "generate_structured_from_video", None)
            if self._backup is not None
            else None
        )
        if (
            self._active_is_backup
            and self._fallback_enabled
            and self._backup is not None
            and backup_video_fn is not None
        ):
            return await self._run_backup_video(
                backup_video_fn,
                schema,
                video_url,
                prompt,
                system=system,
                start_seconds=start_seconds,
                end_seconds=end_seconds,
                fps=fps,
                max_tokens=max_tokens,
                temperature=temperature,
                op_name=op_name,
            )

        try:
            res: LLMResult[T] = await video_fn(
                schema,
                video_url,
                prompt,
                system=system,
                start_seconds=start_seconds,
                end_seconds=end_seconds,
                fps=fps,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            self.last_provider_used = self._primary.provider_slug
            self.last_model_used = res.model
            self.last_used_fallback = False
            self._record(
                self._primary.provider_slug,
                res.model,
                res.usage,
                "success",
                False,
                operation_override=op_name,
            )
            return res
        except LLMError as exc:
            self.last_failure_reason = exc.code
            self._record(
                self._primary.provider_slug,
                self._primary.model_name,
                None,
                _classify_usage_status(exc),
                False,
                exc.code,
                operation_override=op_name,
            )
            await self._maybe_set_cooldown(exc)
            # Only notify and switch here when the backup provider can actually execute
            # native video analysis. Non-video backups are activated by video_mode.py only
            # when a transcript fallback is available (no fake switch events on failure).
            if self._can_fallback(exc) and self._backup is not None and backup_video_fn is not None:
                logger.warning(
                    "Primary video provider %s failed (%s) on %s; falling back to video backup %s",
                    self._primary.provider_slug,
                    exc.code,
                    op_name,
                    self._backup.provider_slug,
                )
                self._notify_switch(exc.code)
                try:
                    return await self._run_backup_video(
                        backup_video_fn,
                        schema,
                        video_url,
                        prompt,
                        system=system,
                        start_seconds=start_seconds,
                        end_seconds=end_seconds,
                        fps=fps,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        op_name=op_name,
                    )
                except LLMError as fb_exc:
                    raise fb_exc from exc
            raise

    async def _run_backup_video(
        self,
        backup_video_fn: Callable[..., object],
        schema: type[T],
        video_url: str,
        prompt: str,
        *,
        system: str | None = None,
        start_seconds: int | None = None,
        end_seconds: int | None = None,
        fps: float | None = None,
        max_tokens: int = 8192,
        temperature: float = 0.0,
        op_name: str,
    ) -> LLMResult[T]:
        assert self._backup is not None
        try:
            res: LLMResult[T] = await backup_video_fn(  # type: ignore[misc]
                schema,
                video_url,
                prompt,
                system=system,
                start_seconds=start_seconds,
                end_seconds=end_seconds,
                fps=fps,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            self.last_provider_used = self._backup.provider_slug
            self.last_model_used = res.model
            self.last_used_fallback = True
            self._record(
                self._backup.provider_slug,
                res.model,
                res.usage,
                "success",
                True,
                operation_override=op_name,
            )
            return res
        except LLMError as fb_exc:
            self.last_provider_used = self._backup.provider_slug
            self.last_model_used = self._backup.model_name
            self.last_used_fallback = True
            self.last_failure_reason = fb_exc.code
            self._record(
                self._backup.provider_slug,
                self._backup.model_name,
                None,
                _classify_usage_status(fb_exc),
                True,
                fb_exc.code,
                operation_override=op_name,
            )
            raise

    async def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        emitted = False
        try:
            async for delta in self._primary.stream_text(
                prompt, system=system, max_tokens=max_tokens, temperature=temperature
            ):
                emitted = True
                yield delta
            self.last_provider_used = self._primary.provider_slug
            self.last_model_used = self._primary.model_name
            self.last_used_fallback = False
            self._record(
                self._primary.provider_slug,
                self._primary.model_name,
                None,
                "success",
                False,
            )
        except LLMError as exc:
            self._record(
                self._primary.provider_slug,
                self._primary.model_name,
                None,
                _classify_usage_status(exc),
                False,
                exc.code,
            )
            # Only fallback before emitting any tokens to avoid garbling the stream.
            if not emitted and self._can_fallback(exc) and self._backup is not None:
                logger.warning(
                    "Primary stream %s failed before output (%s); falling back to %s",
                    self._primary.provider_slug,
                    exc.code,
                    self._backup.provider_slug,
                )
                try:
                    async for delta in self._backup.stream_text(
                        prompt, system=system, max_tokens=max_tokens, temperature=temperature
                    ):
                        yield delta
                    self.last_provider_used = self._backup.provider_slug
                    self.last_model_used = self._backup.model_name
                    self.last_used_fallback = True
                    self._record(
                        self._backup.provider_slug,
                        self._backup.model_name,
                        None,
                        "success",
                        True,
                    )
                    return
                except LLMError as fb_exc:
                    self._record(
                        self._backup.provider_slug,
                        self._backup.model_name,
                        None,
                        _classify_usage_status(fb_exc),
                        True,
                        fb_exc.code,
                    )
                    raise fb_exc from exc
            raise
