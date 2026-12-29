"""Structured error types, status taxonomy, and fallback/retry policies."""

from __future__ import annotations

from typing import Literal

from app.services.transcripts.extraction.models import TranscriptStatus, VideoMetadataLite

FailureCategory = Literal[
    "video_permanent",
    "no_captions",
    "restricted",
    "unsupported_video",
    "invalid_quality",
    "ip_blocked",
    "bot_check",
    "rate_limited",
    "transient",
    "provider_broken",
]

_SAME_PROVIDER_RETRY_CODES = frozenset({"timeout", "network_error"})
_STOP_CHAIN_CODES = frozenset({"invalid_video_id", "invalid_language", "invalid_strategy"})
_PERMANENT_CODES = frozenset(
    {
        "invalid_video_id",
        "invalid_playlist_id",
        "video_unavailable",
        "age_restricted",
        "unsupported_video",
        "geo_restricted",
        "region_restricted",
        "captions_disabled",
        "captions_unavailable",
        "language_unavailable",
        "transcript_empty",
        "invalid_quality",
    }
)

_TEMPORARY_STATUSES = frozenset(
    {
        TranscriptStatus.IP_BLOCKED,
        TranscriptStatus.BOT_CHECK,
        TranscriptStatus.RATE_LIMITED,
        TranscriptStatus.NETWORK_ERROR,
        TranscriptStatus.PROVIDER_UNAVAILABLE,
    }
)

_PERMANENT_STATUSES = frozenset(
    {
        TranscriptStatus.CAPTIONS_DISABLED,
        TranscriptStatus.CAPTIONS_UNAVAILABLE,
        TranscriptStatus.VIDEO_UNAVAILABLE,
        TranscriptStatus.GEO_RESTRICTED,
        TranscriptStatus.UNSUPPORTED_VIDEO,
    }
)

_CODE_TO_CATEGORY: dict[str, FailureCategory] = {
    "invalid_video_id": "video_permanent",
    "invalid_playlist_id": "video_permanent",
    "video_unavailable": "video_permanent",
    "age_restricted": "unsupported_video",
    "unsupported_video": "unsupported_video",
    "geo_restricted": "restricted",
    "region_restricted": "restricted",
    "captions_disabled": "no_captions",
    "captions_unavailable": "no_captions",
    "language_unavailable": "no_captions",
    "transcript_empty": "invalid_quality",
    "invalid_quality": "invalid_quality",
    "ip_blocked": "ip_blocked",
    "bot_check": "bot_check",
    "rate_limited": "rate_limited",
    "timeout": "transient",
    "network_error": "transient",
    "provider_unavailable": "provider_broken",
    "malformed_response": "provider_broken",
    "extractor_unavailable": "provider_broken",
    "provider_crash": "provider_broken",
    "invalid_request": "provider_broken",
    "invalid_strategy": "provider_broken",
    "invalid_language": "provider_broken",
}

_CODE_TO_STATUS: dict[str, TranscriptStatus] = {
    "ok": TranscriptStatus.TRANSCRIPT_AVAILABLE,
    "transcript_available": TranscriptStatus.TRANSCRIPT_AVAILABLE,
    "ip_blocked": TranscriptStatus.IP_BLOCKED,
    "bot_check": TranscriptStatus.BOT_CHECK,
    "rate_limited": TranscriptStatus.RATE_LIMITED,
    "network_error": TranscriptStatus.NETWORK_ERROR,
    "timeout": TranscriptStatus.NETWORK_ERROR,
    "provider_unavailable": TranscriptStatus.PROVIDER_UNAVAILABLE,
    "extractor_unavailable": TranscriptStatus.PROVIDER_UNAVAILABLE,
    "provider_crash": TranscriptStatus.PROVIDER_UNAVAILABLE,
    "malformed_response": TranscriptStatus.PROVIDER_UNAVAILABLE,
    "invalid_request": TranscriptStatus.PROVIDER_UNAVAILABLE,
    "invalid_strategy": TranscriptStatus.PROVIDER_UNAVAILABLE,
    "invalid_language": TranscriptStatus.PROVIDER_UNAVAILABLE,
    "captions_disabled": TranscriptStatus.CAPTIONS_DISABLED,
    "captions_unavailable": TranscriptStatus.CAPTIONS_UNAVAILABLE,
    "language_unavailable": TranscriptStatus.CAPTIONS_UNAVAILABLE,
    "transcript_empty": TranscriptStatus.CAPTIONS_UNAVAILABLE,
    "invalid_quality": TranscriptStatus.CAPTIONS_UNAVAILABLE,
    "video_unavailable": TranscriptStatus.VIDEO_UNAVAILABLE,
    "invalid_video_id": TranscriptStatus.VIDEO_UNAVAILABLE,
    "invalid_playlist_id": TranscriptStatus.VIDEO_UNAVAILABLE,
    "geo_restricted": TranscriptStatus.GEO_RESTRICTED,
    "region_restricted": TranscriptStatus.GEO_RESTRICTED,
    "unsupported_video": TranscriptStatus.UNSUPPORTED_VIDEO,
    "age_restricted": TranscriptStatus.UNSUPPORTED_VIDEO,
}

KNOWN_ERROR_CODES: frozenset[str] = frozenset(_CODE_TO_CATEGORY.keys())

_MSG_INFRA = (
    "Automatic transcript extraction is currently unavailable. YouTube may be restricting "
    "requests from our server. You can upload an SRT/VTT transcript or paste transcript text "
    "to continue."
)
_MSG_NO_CAPTIONS = (
    "This video does not have accessible YouTube captions. You can upload an SRT/VTT/TXT "
    "transcript or paste transcript text to continue."
)
_MSG_VIDEO_UNAVAILABLE = (
    "This YouTube video is unavailable or private. Verify the link or upload an SRT/VTT/TXT "
    "transcript or paste transcript text if you have one."
)
_MSG_RESTRICTED = (
    "This video cannot be automatically transcribed due to video or regional restrictions. "
    "You can upload an SRT/VTT/TXT transcript or paste transcript text to continue."
)


def classify_failure_category(code: str) -> FailureCategory:
    return _CODE_TO_CATEGORY.get(code, "provider_broken")


def classify_status(code: str) -> TranscriptStatus:
    return _CODE_TO_STATUS.get(code, TranscriptStatus.PROVIDER_UNAVAILABLE)


def is_temporary_status(status: TranscriptStatus) -> bool:
    return status in _TEMPORARY_STATUSES


def is_permanent_status(status: TranscriptStatus) -> bool:
    return status in _PERMANENT_STATUSES


def should_retry_same_provider(code: str) -> bool:
    return code in _SAME_PROVIDER_RETRY_CODES


def should_try_next_provider(code: str) -> bool:
    return code not in _STOP_CHAIN_CODES


def is_permanent_code(code: str) -> bool:
    return code in _PERMANENT_CODES


def format_user_facing_extraction_error(
    status: TranscriptStatus,
    code: str | None = None,
) -> str:
    """Return safe, actionable user-facing message for an extraction outcome."""
    _ = code
    if status in _TEMPORARY_STATUSES:
        return _MSG_INFRA
    if status in (TranscriptStatus.CAPTIONS_DISABLED, TranscriptStatus.CAPTIONS_UNAVAILABLE):
        return _MSG_NO_CAPTIONS
    if status == TranscriptStatus.VIDEO_UNAVAILABLE:
        return _MSG_VIDEO_UNAVAILABLE
    if status in (TranscriptStatus.GEO_RESTRICTED, TranscriptStatus.UNSUPPORTED_VIDEO):
        return _MSG_RESTRICTED
    return _MSG_INFRA


class ExtractionError(Exception):
    """Structured error raised when a strategy or the full extraction chain fails."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool | None = None,
        permanent: bool | None = None,
        category: FailureCategory | None = None,
        status: TranscriptStatus | None = None,
        metadata: VideoMetadataLite | None = None,
        provider_outcomes: dict[str, dict[str, object]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status: TranscriptStatus = status if status is not None else classify_status(code)
        self.category: FailureCategory = category or classify_failure_category(code)
        self.retryable = should_retry_same_provider(code) if retryable is None else retryable
        self.permanent = is_permanent_code(code) if permanent is None else permanent
        self.metadata = metadata
        self.provider_outcomes: dict[str, dict[str, object]] = dict(provider_outcomes or {})


def select_dominant_failure(
    errors: list[ExtractionError],
    outcomes: dict[str, dict[str, object]],
    *,
    oembed_status: int | None = None,
) -> tuple[str, TranscriptStatus, FailureCategory, str]:
    """Select dominant failure with strict precedence so infra blocks never look like no captions.

    Precedence:
    1. invalid_video_id, or video_unavailable corroborated by oEmbed 401/403/404.
    2. IP_BLOCKED (attempted error or skipped cooldown reason "ip_blocked").
    3. BOT_CHECK (attempted error or skipped cooldown reason "bot_check").
    4. RATE_LIMITED (attempted error or skipped cooldown reason "rate_limited").
    5. NETWORK_ERROR / PROVIDER_UNAVAILABLE (incl. all-skipped cooldown / budget exhausted).
    6. GEO_RESTRICTED / UNSUPPORTED_VIDEO (only if zero infra/block errors).
    7. CAPTIONS_DISABLED / CAPTIONS_UNAVAILABLE (only if zero infra/block errors and ran).
    """
    oembed_confirms_unavail = oembed_status in (401, 403, 404)

    # Tier 1: invalid_video_id or corroborated video_unavailable
    for err in errors:
        if err.code == "invalid_video_id":
            return err.code, TranscriptStatus.VIDEO_UNAVAILABLE, "video_permanent", err.message
    if oembed_confirms_unavail:
        for err in errors:
            if err.code == "video_unavailable":
                return (
                    "video_unavailable",
                    TranscriptStatus.VIDEO_UNAVAILABLE,
                    "video_permanent",
                    err.message,
                )

    cooldown_reasons = {
        str(v.get("cooldown_reason") or "").strip().lower()
        for v in outcomes.values()
        if v.get("code") == "cooldown_active"
    }
    outcome_codes = {
        str(v.get("code") or "")
        for v in outcomes.values()
        if v.get("code") not in (None, "", "ok")
    }

    # Tier 2: IP_BLOCKED
    for err in errors:
        if err.status == TranscriptStatus.IP_BLOCKED:
            return err.code, TranscriptStatus.IP_BLOCKED, "ip_blocked", err.message
    if "ip_blocked" in cooldown_reasons or "ip_blocked" in outcome_codes:
        return (
            "ip_blocked",
            TranscriptStatus.IP_BLOCKED,
            "ip_blocked",
            format_user_facing_extraction_error(TranscriptStatus.IP_BLOCKED, "ip_blocked"),
        )

    # Tier 3: BOT_CHECK
    for err in errors:
        if err.status == TranscriptStatus.BOT_CHECK:
            return err.code, TranscriptStatus.BOT_CHECK, "bot_check", err.message
    if "bot_check" in cooldown_reasons or "bot_check" in outcome_codes:
        return (
            "bot_check",
            TranscriptStatus.BOT_CHECK,
            "bot_check",
            format_user_facing_extraction_error(TranscriptStatus.BOT_CHECK, "bot_check"),
        )

    # Tier 4: RATE_LIMITED
    for err in errors:
        if err.status == TranscriptStatus.RATE_LIMITED:
            return err.code, TranscriptStatus.RATE_LIMITED, "rate_limited", err.message
    if "rate_limited" in cooldown_reasons or "rate_limited" in outcome_codes:
        return (
            "rate_limited",
            TranscriptStatus.RATE_LIMITED,
            "rate_limited",
            format_user_facing_extraction_error(TranscriptStatus.RATE_LIMITED, "rate_limited"),
        )

    # Tier 5: NETWORK_ERROR / PROVIDER_UNAVAILABLE
    for err in errors:
        if err.status == TranscriptStatus.NETWORK_ERROR:
            return err.code, TranscriptStatus.NETWORK_ERROR, err.category, err.message
    for err in errors:
        if err.status == TranscriptStatus.PROVIDER_UNAVAILABLE:
            return err.code, TranscriptStatus.PROVIDER_UNAVAILABLE, "provider_broken", err.message

    if not errors:
        # No attempted errors (e.g. all skipped due to cooldown, or wall-clock budget exhausted).
        for code in ("network_error", "timeout"):
            if code in outcome_codes:
                return (
                    code,
                    TranscriptStatus.NETWORK_ERROR,
                    "transient",
                    format_user_facing_extraction_error(TranscriptStatus.NETWORK_ERROR, code),
                )
        return (
            "provider_unavailable",
            TranscriptStatus.PROVIDER_UNAVAILABLE,
            "provider_broken",
            format_user_facing_extraction_error(
                TranscriptStatus.PROVIDER_UNAVAILABLE, "provider_unavailable"
            ),
        )

    for code in outcome_codes:
        if code == "cooldown_active":
            return (
                "provider_unavailable",
                TranscriptStatus.PROVIDER_UNAVAILABLE,
                "provider_broken",
                format_user_facing_extraction_error(
                    TranscriptStatus.PROVIDER_UNAVAILABLE, "provider_unavailable"
                ),
            )
        if code not in ("extractor_unavailable",):
            st = classify_status(code)
            if st in (TranscriptStatus.NETWORK_ERROR, TranscriptStatus.PROVIDER_UNAVAILABLE):
                return (
                    code,
                    st,
                    classify_failure_category(code),
                    format_user_facing_extraction_error(st, code),
                )

    # Tier 6: GEO_RESTRICTED / UNSUPPORTED_VIDEO (zero infra/block errors)
    for err in errors:
        if err.status == TranscriptStatus.GEO_RESTRICTED:
            return err.code, TranscriptStatus.GEO_RESTRICTED, "restricted", err.message
    for err in errors:
        if err.status == TranscriptStatus.UNSUPPORTED_VIDEO:
            return err.code, TranscriptStatus.UNSUPPORTED_VIDEO, "unsupported_video", err.message

    # Uncorroborated video_unavailable (when zero infra/block errors occurred)
    for err in errors:
        if err.code == "video_unavailable":
            return err.code, TranscriptStatus.VIDEO_UNAVAILABLE, "video_permanent", err.message

    # Tier 7: CAPTIONS_DISABLED / CAPTIONS_UNAVAILABLE (zero infra/block errors and ran)
    for err in errors:
        if err.status == TranscriptStatus.CAPTIONS_DISABLED:
            return err.code, TranscriptStatus.CAPTIONS_DISABLED, "no_captions", err.message
    for err in errors:
        if err.code in ("invalid_quality", "transcript_empty"):
            return err.code, TranscriptStatus.CAPTIONS_UNAVAILABLE, "invalid_quality", err.message
    for err in errors:
        if err.status == TranscriptStatus.CAPTIONS_UNAVAILABLE:
            return err.code, TranscriptStatus.CAPTIONS_UNAVAILABLE, "no_captions", err.message

    return (
        "provider_unavailable",
        TranscriptStatus.PROVIDER_UNAVAILABLE,
        "provider_broken",
        format_user_facing_extraction_error(
            TranscriptStatus.PROVIDER_UNAVAILABLE, "provider_unavailable"
        ),
    )


__all__ = [
    "KNOWN_ERROR_CODES",
    "ExtractionError",
    "FailureCategory",
    "TranscriptStatus",
    "classify_failure_category",
    "classify_status",
    "format_user_facing_extraction_error",
    "is_permanent_code",
    "is_permanent_status",
    "is_temporary_status",
    "select_dominant_failure",
    "should_retry_same_provider",
    "should_try_next_provider",
]
