"""Structured error types and fallback/retry policies for transcript extraction."""

from __future__ import annotations

from typing import Literal

from app.services.transcripts.extraction.models import VideoMetadataLite

FailureCategory = Literal[
    "video_permanent",
    "no_captions",
    "restricted",
    "invalid_quality",
    "rate_limited",
    "transient",
    "provider_broken",
]

_SAME_PROVIDER_RETRY_CODES = frozenset({"timeout", "network_error"})
_STOP_CHAIN_CODES = frozenset({"invalid_video_id", "invalid_language", "invalid_strategy"})
_PERMANENT_CODES = frozenset(
    {
        "invalid_video_id",
        "video_unavailable",
        "age_restricted",
        "region_restricted",
        "captions_unavailable",
        "language_unavailable",
        "transcript_empty",
        "invalid_quality",
    }
)

_CODE_TO_CATEGORY: dict[str, FailureCategory] = {
    "invalid_video_id": "video_permanent",
    "video_unavailable": "video_permanent",
    "age_restricted": "restricted",
    "region_restricted": "restricted",
    "captions_unavailable": "no_captions",
    "language_unavailable": "no_captions",
    "transcript_empty": "invalid_quality",
    "invalid_quality": "invalid_quality",
    "rate_limited": "rate_limited",
    "bot_check": "rate_limited",
    "timeout": "transient",
    "network_error": "transient",
    "malformed_response": "provider_broken",
    "extractor_unavailable": "provider_broken",
    "provider_crash": "provider_broken",
    "invalid_request": "provider_broken",
    "invalid_strategy": "provider_broken",
    "invalid_language": "provider_broken",
}


def classify_failure_category(code: str) -> FailureCategory:
    return _CODE_TO_CATEGORY.get(code, "transient")


def should_retry_same_provider(code: str) -> bool:
    return code in _SAME_PROVIDER_RETRY_CODES


def should_try_next_provider(code: str) -> bool:
    return code not in _STOP_CHAIN_CODES


def is_permanent_code(code: str) -> bool:
    return code in _PERMANENT_CODES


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
        metadata: VideoMetadataLite | None = None,
        provider_outcomes: dict[str, dict[str, object]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.category: FailureCategory = category or classify_failure_category(code)
        self.retryable = should_retry_same_provider(code) if retryable is None else retryable
        self.permanent = is_permanent_code(code) if permanent is None else permanent
        self.metadata = metadata
        self.provider_outcomes: dict[str, dict[str, object]] = dict(provider_outcomes or {})
