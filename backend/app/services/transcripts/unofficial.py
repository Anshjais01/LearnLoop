"""Disabled-by-default unofficial YouTube transcript provider adapter."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import inspect
import logging
import os
import socket
from typing import Any

from app.services.transcripts.provider import (
    ClearDisabledError,
    TranscriptData,
    TranscriptError,
    TranscriptProvider,
    TranscriptSegment,
    compute_transcript_hash,
)

logger = logging.getLogger(__name__)
ENABLE_UNOFFICIAL_TRANSCRIPTS_ENV = "ENABLE_UNOFFICIAL_TRANSCRIPTS"

_DISABLED_MESSAGE = (
    "Unofficial YouTube transcript fetching is disabled by default "
    f"({ENABLE_UNOFFICIAL_TRANSCRIPTS_ENV}!=true). Automated scraping or "
    "unofficial caption extraction may violate YouTube's Terms of Service. "
    "Use user-uploaded SRT, WebVTT, or plain text transcripts instead, or "
    f"explicitly set {ENABLE_UNOFFICIAL_TRANSCRIPTS_ENV}=true at your own risk."
)


def is_unofficial_enabled(enabled: bool | None = None) -> bool:
    """Return True only when explicitly opted into unofficial transcripts."""
    if enabled is not None:
        return bool(enabled)
    raw = os.environ.get(ENABLE_UNOFFICIAL_TRANSCRIPTS_ENV)
    if raw is not None:
        return raw.strip().lower() == "true"
    from app.core.config import get_settings

    return bool(get_settings().enable_unofficial_transcripts)


def _build_timeout_session(timeout_seconds: float) -> Any | None:
    """Build a requests.Session enforcing (connect, read) timeouts on every request."""
    try:
        import requests
    except ImportError:
        return None

    timeout = max(1.0, float(timeout_seconds))
    connect_timeout = min(10.0, max(2.0, timeout * 0.35))
    read_timeout = timeout

    class _TimeoutSession(requests.Session):
        def request(self, method: Any, url: Any, **kwargs: Any) -> Any:  # type: ignore[override]
            if kwargs.get("timeout") is None:
                kwargs["timeout"] = (connect_timeout, read_timeout)
            return super().request(method, url, **kwargs)

    return _TimeoutSession()


def _extract_http_status_code(exc: BaseException) -> int | None:
    raw = getattr(exc, "status_code", None)
    if isinstance(raw, int):
        return raw
    resp = getattr(exc, "response", None)
    resp_status = getattr(resp, "status_code", None)
    return resp_status if isinstance(resp_status, int) else None


def _classify_http_status_or_message(
    status_code: int | None,
    msg_lower: str,
) -> str | None:
    if status_code == 429 or "too many requests" in msg_lower or "rate limit" in msg_lower:
        return "rate_limited"
    if (
        "po token" in msg_lower
        or "potoken" in msg_lower
        or "not a bot" in msg_lower
        or "captcha" in msg_lower
        or "sorry/index" in msg_lower
        or "verify you are" in msg_lower
    ):
        return "bot_check"
    if status_code == 403:
        if any(k in msg_lower for k in ("bot", "captcha", "sorry", "verify")):
            return "bot_check"
        if any(k in msg_lower for k in ("ip", "cloud", "block", "forbidden", "subnet")):
            return "ip_blocked"
        return "ip_blocked"
    if any(k in msg_lower for k in ("ip is blocked", "ip blocked", "ip has been blocked")):
        return "ip_blocked"
    if "cloud provider" in msg_lower and "block" in msg_lower:
        return "ip_blocked"
    if "block" in msg_lower and any(
        k in msg_lower for k in ("ip", "cloud", "subnet", "datacenter")
    ):
        return "ip_blocked"
    if status_code is not None and 500 <= status_code <= 599:
        return "provider_unavailable"
    if any(
        k in msg_lower
        for k in (
            "502",
            "503",
            "504",
            "bad gateway",
            "service unavailable",
            "gateway timeout",
        )
    ):
        return "provider_unavailable"
    if any(
        k in msg_lower
        for k in (
            "timed out",
            "timeout",
            "connection reset",
            "connection aborted",
            "connection refused",
            "name resolution",
            "dns",
            "ssl",
            "network is unreachable",
            "max retries exceeded",
        )
    ):
        return "network_error"
    return None


def _classify_unplayable_reason(reason_text: str) -> str:
    lower = reason_text.lower()
    if any(k in lower for k in ("geo", "country", "region", "territory", "location")):
        return "geo_restricted"
    if any(
        k in lower
        for k in (
            "live",
            "premiere",
            "member",
            "drm",
            "age",
            "purchase",
            "rental",
            "pay",
        )
    ):
        return "unsupported_video"
    return "video_unavailable"


def _classify_yt_api_exception(exc: BaseException, video_id: str) -> tuple[str, str]:
    """Map concrete youtube_transcript_api / HTTP / socket exceptions to structured codes."""
    errors_mod: Any | None = None
    with contextlib.suppress(ImportError):
        errors_mod = importlib.import_module("youtube_transcript_api._errors")

    msg = str(exc) or type(exc).__name__
    msg_lower = msg.lower()
    status_code = _extract_http_status_code(exc)

    if errors_mod is not None:

        def _is_err(name: str) -> bool:
            cls = getattr(errors_mod, name, None)
            return isinstance(cls, type) and issubclass(cls, BaseException) and isinstance(exc, cls)

        if _is_err("IpBlocked"):
            return "ip_blocked", f"YouTube blocked requests from this IP for '{video_id}': {msg}"
        if _is_err("PoTokenRequired"):
            return "bot_check", f"YouTube requested bot verification for '{video_id}': {msg}"
        if _is_err("RequestBlocked"):
            if any(k in msg_lower for k in ("ip", "cloud", "subnet", "datacenter")) or (
                "block" in msg_lower and "bot" not in msg_lower and "captcha" not in msg_lower
            ):
                return "ip_blocked", f"YouTube blocked requests for '{video_id}': {msg}"
            return "bot_check", f"YouTube triggered a bot check for '{video_id}': {msg}"
        if _is_err("TranscriptsDisabled"):
            return "captions_disabled", f"Captions are disabled for video '{video_id}': {msg}"
        if _is_err("NoTranscriptFound"):
            return (
                "captions_unavailable",
                f"No matching transcript found for video '{video_id}': {msg}",
            )
        if _is_err("InvalidVideoId"):
            return "invalid_video_id", f"Invalid YouTube video ID '{video_id}': {msg}"
        if _is_err("AgeRestricted"):
            return "age_restricted", f"Video '{video_id}' is age-restricted: {msg}"
        if _is_err("VideoUnplayable"):
            reason = str(getattr(exc, "reason", "") or "")
            code = _classify_unplayable_reason(f"{reason} {msg}")
            return code, f"Video '{video_id}' is unplayable ({code}): {msg}"
        if _is_err("VideoUnavailable"):
            return "video_unavailable", f"Video '{video_id}' is unavailable: {msg}"
        if _is_err("YouTubeRequestFailed") or _is_err("CouldNotRetrieveTranscript"):
            mapped = _classify_http_status_or_message(status_code, msg_lower)
            return (
                mapped or "provider_unavailable",
                f"YouTube transcript request failed for '{video_id}': {msg}",
            )

    # Check requests exceptions safely without hard-importing optional requests.
    requests_exc_mod: Any | None = None
    with contextlib.suppress(ImportError):
        requests_exc_mod = importlib.import_module("requests.exceptions")

    if requests_exc_mod is not None:
        timeout_cls = getattr(requests_exc_mod, "Timeout", None)
        conn_cls = getattr(requests_exc_mod, "ConnectionError", None)
        http_cls = getattr(requests_exc_mod, "HTTPError", None)
        if isinstance(timeout_cls, type) and isinstance(exc, timeout_cls):
            return "timeout", f"Python transcript request timed out for '{video_id}': {msg}"
        if isinstance(conn_cls, type) and isinstance(exc, conn_cls):
            return "network_error", f"Network error fetching transcript for '{video_id}': {msg}"
        if isinstance(http_cls, type) and isinstance(exc, http_cls):
            mapped = _classify_http_status_or_message(status_code, msg_lower)
            return (
                mapped or "provider_unavailable",
                f"HTTP error fetching transcript for '{video_id}': {msg}",
            )

    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout", f"Python transcript request timed out for '{video_id}': {msg}"
    if isinstance(exc, (ConnectionError, OSError)):
        return "network_error", f"Network error fetching transcript for '{video_id}': {msg}"

    # Inspect generic HTTP/message signals as fallback, NEVER assuming no captions!
    mapped = _classify_http_status_or_message(status_code, msg_lower)
    if mapped is not None:
        return mapped, f"Transcript extraction error for '{video_id}': {msg}"

    return (
        "provider_unavailable",
        f"Unexpected transcript extractor error for '{video_id}': {type(exc).__name__}: {msg}",
    )


def _normalize_yt_entries(
    raw_entries: list[Any],
    video_id: str,
    language: str,
) -> TranscriptData:
    segments: list[TranscriptSegment] = []
    texts: list[str] = []
    for idx, entry in enumerate(raw_entries):
        if isinstance(entry, dict):
            text = str(entry.get("text", "")).replace("\n", " ").strip()
            start = float(entry["start"]) if entry.get("start") is not None else None
            duration = float(entry["duration"]) if entry.get("duration") is not None else None
        else:
            text = str(getattr(entry, "text", "")).replace("\n", " ").strip()
            raw_start = getattr(entry, "start", None)
            raw_dur = getattr(entry, "duration", None)
            start = float(raw_start) if raw_start is not None else None
            duration = float(raw_dur) if raw_dur is not None else None
        if not text:
            continue
        end = (start + duration) if (start is not None and duration is not None) else start
        segments.append(
            TranscriptSegment(
                index=idx,
                text=text,
                start_seconds=round(start, 2) if start is not None else None,
                end_seconds=round(end, 2) if end is not None else None,
            )
        )
        texts.append(text)
    if not segments:
        err = TranscriptError(f"Transcript for video '{video_id}' was empty.")
        err.code = "transcript_empty"
        raise err
    full_text = " ".join(texts)
    last_end = max((s.end_seconds for s in segments if s.end_seconds is not None), default=None)
    return TranscriptData(
        segments=segments,
        full_text=full_text,
        has_timestamps=any(s.start_seconds is not None for s in segments),
        language=language,
        source="unofficial",
        transcript_hash=compute_transcript_hash(full_text),
        duration_seconds=last_end,
    )


def _instantiate_yt_api(api_cls: Any, http_client: Any | None) -> Any:
    """Instantiate YouTubeTranscriptApi passing http_client only when supported."""
    if http_client is None:
        return api_cls()
    try:
        sig = inspect.signature(api_cls)
    except (TypeError, ValueError):
        return api_cls()
    if "http_client" in sig.parameters:
        return api_cls(http_client=http_client)
    return api_cls()


def _fetch_via_youtube_transcript_api(
    video_id: str,
    language: str,
    *,
    http_client: Any | None = None,
    timeout_seconds: float | None = None,
) -> TranscriptData:
    try:
        mod = importlib.import_module("youtube_transcript_api")
    except ImportError as exc:
        err = TranscriptError(
            "Unofficial transcript extraction is enabled, but optional package "
            "'youtube-transcript-api' is not installed. Install it or upload SRT/VTT/plain text."
        )
        err.code = "extractor_unavailable"
        raise err from exc

    api_cls = getattr(mod, "YouTubeTranscriptApi", None)
    if api_cls is None:
        err = TranscriptError("Installed youtube_transcript_api does not expose expected API.")
        err.code = "extractor_unavailable"
        raise err

    langs = [language, "en"] if language != "en" else ["en"]
    owns_session = False
    session = http_client
    if session is None and timeout_seconds is not None:
        session = _build_timeout_session(timeout_seconds)
        owns_session = session is not None

    try:
        if hasattr(api_cls, "get_transcript"):
            entries = api_cls.get_transcript(video_id, languages=langs)
        else:
            api = _instantiate_yt_api(api_cls, session)
            fetched = api.fetch(video_id, languages=langs)
            entries = list(fetched)
    except TranscriptError:
        raise
    except Exception as exc:
        code, message = _classify_yt_api_exception(exc, video_id)
        err = TranscriptError(message)
        err.code = code
        raise err from exc
    finally:
        if owns_session and session is not None:
            with contextlib.suppress(Exception):
                session.close()

    return _normalize_yt_entries(list(entries), video_id, language)


class UnofficialTranscriptProvider(TranscriptProvider):
    """Adapter gated behind ENABLE_UNOFFICIAL_TRANSCRIPTS=true using optional extractor."""

    def __init__(self, *, enabled: bool | None = None) -> None:
        self._enabled = enabled

    async def fetch(self, video_id: str, language: str = "en") -> TranscriptData:
        if not is_unofficial_enabled(self._enabled):
            raise ClearDisabledError(_DISABLED_MESSAGE)
        logger.info("Attempting transcript extraction for video %s (lang=%s)", video_id, language)
        return await asyncio.to_thread(_fetch_via_youtube_transcript_api, video_id, language)
