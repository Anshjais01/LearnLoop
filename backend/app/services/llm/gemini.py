"""Google Gemini LLM provider via official `google-genai` SDK — never fakes output."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import random
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.services.llm.provider import (
    LLMOutputParseError,
    LLMProvider,
    LLMProviderError,
    LLMResult,
    MissingApiKeyError,
    TokenUsage,
)

T = TypeVar("T", bound=BaseModel)
SleepFn = Callable[[float], Awaitable[None]]

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
# Verified live against YouTube video URLs on Gemini API:
# end_offset="59999s" succeeds, while start_offset/end_offset="60000s" returns 400 INVALID_ARGUMENT.
GEMINI_MAX_VIDEO_OFFSET_SECONDS = 59_999
logger = logging.getLogger(__name__)

_BLOCKED_FINISH_REASONS = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
    }
)
_RETRYABLE_CODES = frozenset({"llm_high_demand", "llm_rate_limited", "llm_token_quota_exceeded"})
_RETRY_AFTER_RE = re.compile(
    r"(?:retry\s+(?:in|after)\s+|\"retryDelay\"\s*:\s*\"?)(\d+(?:\.\d+)?)\s*s\b",
    re.IGNORECASE,
)
_DURATION_SECONDS_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*s?$", re.IGNORECASE)
_DAILY_QUOTA_RE = re.compile(
    r"(per\s*day|requests?\s+per\s+day|perday|\brpd\b|daily|generaterequestsperday|"
    r"limit[\"':=\s]+0\b)",
    re.IGNORECASE,
)
_TOKEN_QUOTA_RE = re.compile(
    r"(tokens?\s*per\s*minute|tokensperminute|input[_\s-]*tokens?|\btpm\b)",
    re.IGNORECASE,
)
_RPM_QUOTA_RE = re.compile(
    r"(requests?\s*per\s*minute|per\s*minute|perminute|\brpm\b)",
    re.IGNORECASE,
)
_REGION_UNSUPPORTED_MARKERS = (
    "user location is not supported",
    "location is not supported",
    "not available in your country",
    "not available in your region",
    "region is not supported",
    "country is not supported",
    "unsupported location",
    "unsupported region",
)


def _extract_retry_after_seconds(message: str) -> float | None:
    match = _RETRY_AFTER_RE.search(message)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _parse_structured_quota_details(
    details: Any,
) -> tuple[list[str], list[str], list[str], float | None]:
    """Extract (quota_ids, quota_metrics, quota_values, retry_delay_s) from Google API details."""
    items: list[Any] = []
    if isinstance(details, dict):
        err_obj = details.get("error")
        if isinstance(err_obj, dict) and isinstance(err_obj.get("details"), list):
            items = err_obj["details"]
        elif isinstance(details.get("details"), list):
            items = details["details"]
    elif isinstance(details, list):
        items = details

    quota_ids: list[str] = []
    quota_metrics: list[str] = []
    quota_values: list[str] = []
    retry_delay_s: float | None = None

    for entry in items:
        if not isinstance(entry, dict):
            continue
        type_url = str(entry.get("@type") or "").lower()
        if "quotafailure" in type_url or "violations" in entry:
            violations = entry.get("violations")
            if isinstance(violations, list):
                for v in violations:
                    if not isinstance(v, dict):
                        continue
                    qid = v.get("quotaId") or v.get("quota_id")
                    qmetric = v.get("quotaMetric") or v.get("quota_metric")
                    qval = v.get("quotaValue") if "quotaValue" in v else v.get("quota_value")
                    if qid is not None:
                        quota_ids.append(str(qid))
                    if qmetric is not None:
                        quota_metrics.append(str(qmetric))
                    if qval is not None:
                        quota_values.append(str(qval).strip())
        if "retryinfo" in type_url or "retryDelay" in entry or "retry_delay" in entry:
            raw_delay = entry.get("retryDelay") or entry.get("retry_delay")
            if isinstance(raw_delay, (int, float)):
                retry_delay_s = float(raw_delay)
            elif isinstance(raw_delay, str):
                m = _DURATION_SECONDS_RE.match(raw_delay.strip())
                if m:
                    with contextlib.suppress(ValueError):
                        retry_delay_s = float(m.group(1))

    return quota_ids, quota_metrics, quota_values, retry_delay_s


def _classify_429_quota(message: str, details: Any = None) -> tuple[str, str, float | None]:
    """Classify a Gemini 429/RESOURCE_EXHAUSTED error into (code, quota_scope, retry_after).

    Uses explicit structured Google QuotaFailure/RetryInfo evidence first, then message text.
    Ambiguous 429 responses default conservatively to quota_scope='unknown' (never 'rpd').
    """
    quota_ids, quota_metrics, quota_values, struct_retry = _parse_structured_quota_details(details)
    retry_after = (
        struct_retry if struct_retry is not None else _extract_retry_after_seconds(message)
    )

    id_blob = " ".join(quota_ids).lower()
    metric_blob = " ".join(quota_metrics).lower()
    combined_struct = f"{id_blob} {metric_blob}"

    # 1. Explicit RPD / zero-quota evidence (takes precedence over short RetryInfo delays).
    if (
        "perday" in combined_struct
        or "daily" in combined_struct
        or "0" in quota_values
        or _DAILY_QUOTA_RE.search(message)
    ):
        return "llm_daily_quota_exceeded", "rpd", retry_after

    # 2. Explicit TPM evidence.
    if (
        "tokensperminute" in combined_struct
        or "tokens_per_minute" in combined_struct
        or "input_token" in combined_struct
        or _TOKEN_QUOTA_RE.search(message)
    ):
        return "llm_token_quota_exceeded", "tpm", retry_after

    # 3. Explicit RPM evidence.
    if (
        "perminute" in combined_struct
        or "requests_per_minute" in combined_struct
        or _RPM_QUOTA_RE.search(message)
    ):
        return "llm_rate_limited", "rpm", retry_after

    # 4. Conservative fallback when no explicit quota metric/window evidence is present.
    return "llm_rate_limited", "unknown", retry_after


def _sanitize_error_text(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "[REDACTED]")
    return text


def _extract_usage(raw_usage: Any) -> TokenUsage:
    if raw_usage is None:
        return TokenUsage()
    input_tokens = int(getattr(raw_usage, "prompt_token_count", 0) or 0)
    candidates_tokens = int(getattr(raw_usage, "candidates_token_count", 0) or 0)
    thoughts_tokens = int(getattr(raw_usage, "thoughts_token_count", 0) or 0)
    cached_tokens = int(getattr(raw_usage, "cached_content_token_count", 0) or 0)
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=candidates_tokens + thoughts_tokens,
        cache_read_tokens=cached_tokens,
        cache_creation_tokens=0,
    )


def _get_finish_reason(response: Any) -> str | None:
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return None
    reason = getattr(candidates[0], "finish_reason", None)
    if reason is None:
        return None
    name = getattr(reason, "name", None)
    return str(name if name is not None else reason)


def _check_blocked_response(response: Any, *, schema_name: str | None = None) -> str | None:
    prompt_feedback = getattr(response, "prompt_feedback", None)
    block_reason = getattr(prompt_feedback, "block_reason", None)
    if block_reason is not None:
        label = getattr(block_reason, "name", None) or block_reason
        if str(label) not in ("", "BLOCK_REASON_UNSPECIFIED", "NONE"):
            target = f" for {schema_name}" if schema_name else ""
            raise LLMOutputParseError(f"Gemini blocked prompt{target} (reason={label}).")

    finish_reason = _get_finish_reason(response)
    if finish_reason and finish_reason.upper() in _BLOCKED_FINISH_REASONS:
        target = f" for {schema_name}" if schema_name else ""
        raise LLMOutputParseError(
            f"Gemini stopped response{target} due to policy (finish_reason={finish_reason})."
        )
    return finish_reason


def _make_error(
    message: str,
    code: str,
    http_status: int,
    *,
    retry_after_seconds: float | None = None,
    quota_scope: str | None = None,
) -> LLMProviderError:
    err = LLMProviderError(
        message,
        retry_after_seconds=retry_after_seconds,
        quota_scope=quota_scope,
    )
    err.code = code
    err.http_status = http_status
    return err


def _map_gemini_error(exc: Exception, secret: str, *, is_video: bool = False) -> LLMProviderError:
    """Translate google-genai SDK and transport exceptions into typed LLM errors."""
    import httpx
    from google.genai import errors as genai_errors

    if isinstance(exc, LLMProviderError):
        return exc

    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return _make_error("Gemini request timed out.", "llm_timeout", 504)

    if isinstance(exc, httpx.HTTPError):
        safe = _sanitize_error_text(str(exc), secret)
        return _make_error(f"Could not reach Gemini API: {safe}", "llm_connection_error", 503)

    if isinstance(exc, genai_errors.APIError):
        status_code = int(getattr(exc, "code", 0) or 0)
        raw_status = str(getattr(exc, "status", "") or "").upper()
        raw_msg = _sanitize_error_text(str(getattr(exc, "message", "") or exc), secret)
        lower_msg = raw_msg.lower()

        if status_code in (500, 503) or raw_status == "UNAVAILABLE":
            return _make_error(
                f"Gemini is temporarily busy (HTTP {status_code or 503}): {raw_msg}",
                "llm_high_demand",
                503,
            )
        if status_code == 429 or raw_status == "RESOURCE_EXHAUSTED":
            q_code, q_scope, retry_after = _classify_429_quota(
                raw_msg,
                details=getattr(exc, "details", None),
            )
            label = {
                "rpd": "daily quota exhausted",
                "tpm": "token-per-minute quota exhausted",
                "rpm": "rate limit reached",
            }.get(q_scope, "rate limit or quota exceeded")
            return _make_error(
                f"Gemini {label}: {raw_msg}",
                q_code,
                429,
                retry_after_seconds=retry_after,
                quota_scope=q_scope,
            )
        if status_code in (408, 504) or raw_status == "DEADLINE_EXCEEDED":
            return _make_error(f"Gemini request timed out: {raw_msg}", "llm_timeout", 504)
        is_region_unsupported = any(
            marker in lower_msg for marker in _REGION_UNSUPPORTED_MARKERS
        )
        if is_video and is_region_unsupported:
            return _make_error(
                f"Gemini video analysis is not supported in this server location: {raw_msg}",
                "llm_video_region_unsupported",
                422,
            )
        if is_video and (
            raw_status == "INVALID_ARGUMENT"
            or (status_code in (400, 422) and raw_status != "FAILED_PRECONDITION")
        ):
            return _make_error(
                f"Gemini could not analyze this video URL: {raw_msg}",
                "llm_video_unsupported",
                422,
            )
        if status_code in (400, 422) or raw_status in ("INVALID_ARGUMENT", "FAILED_PRECONDITION"):
            return _make_error(
                f"Gemini invalid request (HTTP {status_code or 400}): {raw_msg}",
                "llm_invalid_request",
                400,
            )
        if is_video and (
            status_code == 403
            and (
                "video" in lower_msg
                or "file" in lower_msg
                or "access" in lower_msg
                or "private" in lower_msg
            )
        ):
            return _make_error(
                f"Video is private or inaccessible to Gemini: {raw_msg}",
                "llm_video_inaccessible",
                403,
            )
        if status_code in (401, 403) or raw_status in ("UNAUTHENTICATED", "PERMISSION_DENIED"):
            return _make_error(
                f"Gemini authentication/permission failed (HTTP {status_code or 403}): {raw_msg}",
                "llm_auth_failed",
                502,
            )
        if status_code == 404 or raw_status == "NOT_FOUND":
            if is_video and "video" in lower_msg and "model" not in lower_msg:
                return _make_error(
                    f"Video was not found or is inaccessible to Gemini: {raw_msg}",
                    "llm_video_inaccessible",
                    404,
                )
            return _make_error(
                f"Gemini model or resource not found: {raw_msg}", "llm_model_not_found", 502
            )
        return _make_error(
            f"Gemini API error (HTTP {status_code or 502}): {raw_msg}",
            "llm_provider_error",
            502,
        )

    safe = _sanitize_error_text(str(exc), secret)
    return LLMProviderError(f"Gemini request failed: {safe}")


def _build_video_part(
    video_url: str,
    *,
    start_seconds: int | None = None,
    end_seconds: int | None = None,
    fps: float | None = None,
) -> Any:
    from google.genai import types

    if not video_url or not video_url.strip():
        raise ValueError("video_url must be non-empty.")
    meta_kwargs: dict[str, Any] = {}
    if start_seconds is not None:
        start_val = max(0, int(start_seconds))
        if start_val > GEMINI_MAX_VIDEO_OFFSET_SECONDS:
            raise _make_error(
                f"Gemini YouTube video analysis supports offsets up to 16:39:59 "
                f"({GEMINI_MAX_VIDEO_OFFSET_SECONDS}s); requested start_offset={start_val}s.",
                "llm_video_offset_exceeded",
                422,
            )
        meta_kwargs["start_offset"] = f"{start_val}s"
    if end_seconds is not None:
        end_val = int(end_seconds)
        if start_seconds is not None and end_val <= max(0, int(start_seconds)):
            raise ValueError("end_seconds must be greater than start_seconds.")
        if end_val > GEMINI_MAX_VIDEO_OFFSET_SECONDS:
            raise _make_error(
                f"Gemini YouTube video analysis supports offsets up to 16:39:59 "
                f"({GEMINI_MAX_VIDEO_OFFSET_SECONDS}s); requested end_offset={end_val}s.",
                "llm_video_offset_exceeded",
                422,
            )
        meta_kwargs["end_offset"] = f"{end_val}s"
    if fps is not None:
        meta_kwargs["fps"] = float(fps)

    return types.Part(
        file_data=types.FileData(file_uri=video_url.strip()),
        video_metadata=types.VideoMetadata(**meta_kwargs) if meta_kwargs else None,
    )


class GeminiLLMProvider(LLMProvider):
    """Google Gemini provider using the official `google-genai` SDK."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        model: str | None = None,
        timeout_seconds: float = 60.0,
        video_timeout_seconds: float = 180.0,
        max_transient_retries: int = 2,
        retry_base_delay: float = 1.5,
        sleep_fn: SleepFn | None = None,
        client: Any | None = None,
    ) -> None:
        if api_key is not None:
            resolved_key: str | None = api_key
        else:
            # Guard implicit env fallback behind PLATFORM_API_KEYS_ENABLED (BYOK-only by default).
            from app.core.config import get_settings

            resolved_key = (
                os.environ.get("GEMINI_API_KEY")
                if get_settings().platform_api_keys_enabled
                else None
            )
        self._api_key = resolved_key.strip() if resolved_key else ""
        resolved_model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        self._model = resolved_model.strip()
        self._timeout_seconds = timeout_seconds
        self._video_timeout_seconds = video_timeout_seconds
        self._max_transient_retries = max(0, max_transient_retries)
        self._retry_base_delay = max(0.0, retry_base_delay)
        self._sleep_fn: SleepFn = sleep_fn or asyncio.sleep
        self._client = client
        self._video_client: Any | None = None

    @property
    def model_name(self) -> str:
        return self._model

    def _get_client(self, *, for_video: bool = False) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise MissingApiKeyError(
                "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY to enable "
                "AI course generation and the grounded course assistant."
            )
        from google import genai
        from google.genai import types

        if for_video:
            if self._video_client is None:
                self._video_client = genai.Client(
                    api_key=self._api_key,
                    http_options=types.HttpOptions(
                        timeout=max(1000, round(self._video_timeout_seconds * 1000))
                    ),
                )
            return self._video_client

        self._client = genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(timeout=max(1000, round(self._timeout_seconds * 1000))),
        )
        return self._client

    async def _call_with_retry(
        self,
        contents: Any,
        config: Any,
        *,
        for_video: bool = False,
    ) -> Any:
        client = self._get_client(for_video=for_video)
        call_timeout = self._video_timeout_seconds if for_video else self._timeout_seconds
        attempt = 0
        while True:
            try:
                return await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=self._model,
                        contents=contents,
                        config=config,
                    ),
                    timeout=call_timeout,
                )
            except MissingApiKeyError:
                raise
            except Exception as exc:
                mapped = _map_gemini_error(exc, self._api_key, is_video=for_video)
                if mapped.code == "llm_timeout":
                    mapped = _make_error(
                        f"Gemini {'video ' if for_video else ''}request timed out after "
                        f"{call_timeout:.0f}s.",
                        "llm_timeout",
                        504,
                    )
                if mapped.code in _RETRYABLE_CODES:
                    retry_after = mapped.retry_after_seconds
                    # Fail fast when provider asks to wait longer than 60s so fallback triggers.
                    if retry_after is not None and retry_after > 60.0:
                        logger.warning(
                            "Gemini requested %.1fs retry wait (%s); failing fast for fallback.",
                            retry_after,
                            mapped.code,
                        )
                        raise mapped from exc
                    max_retries = min(self._max_transient_retries, 3)
                    if attempt < max_retries:
                        backoff = self._retry_base_delay * (2**attempt)
                        if retry_after is not None:
                            wait_s = min(max(retry_after + 0.5, 0.5), 60.0)
                        else:
                            jitter = random.uniform(0.0, backoff * 0.25) if backoff > 0 else 0.0
                            wait_s = min(backoff + jitter, 30.0)
                        attempt += 1
                        logger.warning(
                            "Gemini transient error (%s, scope=%s) on attempt %d/%d; "
                            "retrying in %.1fs",
                            mapped.code,
                            mapped.quota_scope or "transient",
                            attempt,
                            max_retries,
                            wait_s,
                        )
                        await self._sleep_fn(wait_s)
                        continue
                logger.warning(
                    "Gemini request failed (model=%s, for_video=%s, code=%s): %s",
                    self._model,
                    for_video,
                    mapped.code,
                    mapped.message,
                )
                raise mapped from exc

    async def _parse_structured_response(self, response: Any, schema: type[T]) -> LLMResult[T]:
        finish_reason = _check_blocked_response(response, schema_name=schema.__name__)
        raw_text = (getattr(response, "text", None) or "").strip()
        if not raw_text:
            raise LLMOutputParseError(
                f"Gemini returned empty structured output for {schema.__name__} "
                f"(finish_reason={finish_reason})."
            )
        if finish_reason and finish_reason.upper() == "MAX_TOKENS":
            raise LLMOutputParseError(
                f"Gemini truncated structured output for {schema.__name__} "
                "(finish_reason=MAX_TOKENS). Increase max_tokens or reduce topic count."
            )
        try:
            validated = schema.model_validate_json(raw_text)
        except ValidationError as exc:
            raise LLMOutputParseError(
                f"Gemini structured output failed {schema.__name__} validation: {exc}"
            ) from exc
        return LLMResult(
            value=validated,
            model=getattr(response, "model_version", None) or self._model,
            usage=_extract_usage(getattr(response, "usage_metadata", None)),
            stop_reason=finish_reason,
        )

    async def generate_structured(
        self,
        schema: type[T],
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system or None,
            max_output_tokens=max_tokens,
            temperature=temperature,
            response_mime_type="application/json",
            response_json_schema=schema.model_json_schema(),
        )
        response = await self._call_with_retry(prompt, config, for_video=False)
        return await self._parse_structured_response(response, schema)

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
        """Analyze a YouTube URL natively via Gemini FileData + VideoMetadata."""
        from google.genai import types

        video_part = _build_video_part(
            video_url, start_seconds=start_seconds, end_seconds=end_seconds, fps=fps
        )
        config = types.GenerateContentConfig(
            system_instruction=system or None,
            max_output_tokens=max_tokens,
            temperature=temperature,
            response_mime_type="application/json",
            response_json_schema=schema.model_json_schema(),
        )
        response = await self._call_with_retry(
            [video_part, prompt],
            config,
            for_video=True,
        )
        return await self._parse_structured_response(response, schema)

    async def generate_text_from_video(
        self,
        video_url: str,
        prompt: str,
        system: str | None = None,
        *,
        start_seconds: int | None = None,
        end_seconds: int | None = None,
        fps: float | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        """Generate grounded text directly from a YouTube video segment."""
        from google.genai import types

        video_part = _build_video_part(
            video_url, start_seconds=start_seconds, end_seconds=end_seconds, fps=fps
        )
        config = types.GenerateContentConfig(
            system_instruction=system or None,
            max_output_tokens=max_tokens,
            temperature=temperature,
        )
        response = await self._call_with_retry(
            [video_part, prompt],
            config,
            for_video=True,
        )
        finish_reason = _check_blocked_response(response)
        raw_text = (getattr(response, "text", None) or "").strip()
        return LLMResult(
            value=raw_text,
            model=getattr(response, "model_version", None) or self._model,
            usage=_extract_usage(getattr(response, "usage_metadata", None)),
            stop_reason=finish_reason,
        )

    async def generate_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system or None,
            max_output_tokens=max_tokens,
            temperature=temperature,
        )
        response = await self._call_with_retry(prompt, config, for_video=False)
        finish_reason = _check_blocked_response(response)
        raw_text = (getattr(response, "text", None) or "").strip()
        return LLMResult(
            value=raw_text,
            model=getattr(response, "model_version", None) or self._model,
            usage=_extract_usage(getattr(response, "usage_metadata", None)),
            stop_reason=finish_reason,
        )

    async def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        from google.genai import types

        client = self._get_client(for_video=False)
        config = types.GenerateContentConfig(
            system_instruction=system or None,
            max_output_tokens=max_tokens,
            temperature=temperature,
        )
        try:
            stream = await client.aio.models.generate_content_stream(
                model=self._model,
                contents=prompt,
                config=config,
            )
            async for chunk in stream:
                _check_blocked_response(chunk)
                delta = getattr(chunk, "text", None)
                if delta:
                    yield delta
        except (MissingApiKeyError, LLMOutputParseError):
            raise
        except Exception as exc:
            raise _map_gemini_error(exc, self._api_key, is_video=False) from exc
