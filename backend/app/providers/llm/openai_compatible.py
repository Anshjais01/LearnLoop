"""OpenAI-compatible Chat Completions provider via httpx (Groq, OpenAI, OpenRouter, etc.)."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.core.crypto import sanitize_secret_text
from app.core.errors import ValidationError as AppValidationError
from app.models.enums import ValidationStatus
from app.providers.base import BaseBYOKLLMProvider, ModelInfo, ProviderValidationResult
from app.providers.registry import validate_custom_base_url
from app.services.llm.provider import (
    LLMOutputParseError,
    LLMProviderError,
    LLMResult,
    MissingApiKeyError,
    TokenUsage,
)

T = TypeVar("T", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_BILLING_MARKERS = ("insufficient_quota", "billing", "credit balance", "out of credits")


def _extract_json_object(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _make_provider_error(message: str, code: str, http_status: int) -> LLMProviderError:
    err = LLMProviderError(message)
    err.code = code
    err.http_status = http_status
    return err


def _extract_usage(raw_usage: Any) -> TokenUsage:
    if not isinstance(raw_usage, dict):
        return TokenUsage()
    return TokenUsage(
        input_tokens=int(raw_usage.get("prompt_tokens") or 0),
        output_tokens=int(raw_usage.get("completion_tokens") or 0),
    )


class OpenAICompatibleBYOKProvider(BaseBYOKLLMProvider):
    """Generic async client for OpenAI-compatible `/chat/completions` and `/models` APIs."""

    provider_slug = "openai_compatible"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str,
        model: str,
        provider_slug: str = "openai_compatible",
        provider_label: str = "OpenAI-Compatible",
        timeout_seconds: float = 90.0,
        http_client: httpx.AsyncClient | None = None,
        extra_headers: dict[str, str] | None = None,
        enforce_ssrf: bool = False,
        max_output_tokens: int | None = None,
    ) -> None:
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise MissingApiKeyError(
                f"No {provider_label} API key configured. "
                "Add your key in Settings -> API Providers."
            )
        cleaned_url = base_url.strip().rstrip("/")
        if not cleaned_url:
            raise ValueError(f"{provider_label} requires a base URL.")
        self._api_key = cleaned_key
        self._base_url = cleaned_url
        self._model = model.strip()
        self.provider_slug = provider_slug
        self._provider_label = provider_label
        self._timeout = timeout_seconds
        self._http_client = http_client
        self._extra_headers = dict(extra_headers or {})
        self._enforce_ssrf = enforce_ssrf
        self._max_output_tokens = max_output_tokens

    def _clamp_max_tokens(self, max_tokens: int) -> int:
        if self._max_output_tokens is not None and self._max_output_tokens > 0:
            return min(max_tokens, self._max_output_tokens)
        return max_tokens

    def _check_outbound_target(self) -> None:
        """Re-validate base URL (including DNS resolution) immediately before outbound requests."""
        if self._http_client is not None:
            return
        try:
            validate_custom_base_url(
                self._base_url,
                is_production=self._enforce_ssrf,
                resolve_dns=self._enforce_ssrf,
            )
        except AppValidationError as exc:
            raise _make_provider_error(
                exc.message,
                "forbidden_base_url",
                400,
            ) from exc

    @property
    def model_name(self) -> str:
        return self._model

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            **self._extra_headers,
        }

    def _map_http_error(self, response: httpx.Response) -> LLMProviderError:
        safe_body = sanitize_secret_text(response.text or "", (self._api_key,))
        lower = safe_body.lower()
        code_status = response.status_code

        if 300 <= code_status < 400:
            return _make_provider_error(
                f"{self._provider_label} returned an unexpected redirect (HTTP {code_status}).",
                "llm_redirect_blocked",
                502,
            )
        if code_status in (401, 403):
            return _make_provider_error(
                f"{self._provider_label} authentication failed: check your API key.",
                "llm_auth_failed",
                502,
            )
        if code_status == 404:
            return _make_provider_error(
                f"{self._provider_label} model or endpoint not found (HTTP 404).",
                "llm_model_not_found",
                404,
            )
        if code_status == 429:
            if any(marker in lower for marker in _BILLING_MARKERS):
                return _make_provider_error(
                    f"{self._provider_label} billing quota exhausted (HTTP 429).",
                    "llm_quota_exceeded",
                    429,
                )
            return _make_provider_error(
                f"{self._provider_label} rate limit exceeded (HTTP 429).",
                "llm_rate_limited",
                429,
            )
        if code_status == 503 or "overloaded" in lower:
            return _make_provider_error(
                f"{self._provider_label} is temporarily overloaded (HTTP {code_status}).",
                "llm_high_demand",
                503,
            )
        if code_status in (408, 504):
            return _make_provider_error(
                f"{self._provider_label} request timed out (HTTP {code_status}).",
                "llm_timeout",
                504,
            )
        if code_status >= 500:
            return _make_provider_error(
                f"{self._provider_label} server error (HTTP {code_status}).",
                "llm_high_demand",
                503,
            )
        err = _make_provider_error(
            f"{self._provider_label} API error (HTTP {code_status}).",
            "llm_provider_error",
            502,
        )
        # Internal flag allows response_format fallback without leaking upstream bodies.
        err._retry_without_response_format = "response_format" in lower  # type: ignore[attr-defined]
        return err

    async def _post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._check_outbound_target()
        url = f"{self._base_url}/chat/completions"
        try:
            if self._http_client is not None:
                response = await self._http_client.post(
                    url, headers=self._headers(), json=payload, follow_redirects=False
                )
            else:
                async with httpx.AsyncClient(
                    timeout=self._timeout, follow_redirects=False
                ) as client:
                    response = await client.post(url, headers=self._headers(), json=payload)
        except httpx.TimeoutException as exc:
            raise _make_provider_error(
                f"{self._provider_label} request timed out.", "llm_timeout", 504
            ) from exc
        except httpx.HTTPError as exc:
            safe = sanitize_secret_text(str(exc), (self._api_key,))
            raise _make_provider_error(
                f"Could not reach {self._provider_label}: {safe}",
                "llm_connection_error",
                503,
            ) from exc

        if response.status_code >= 300:
            raise self._map_http_error(response)
        try:
            return dict(response.json())
        except ValueError as exc:
            raise LLMOutputParseError(
                f"{self._provider_label} returned invalid JSON response."
            ) from exc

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

    async def generate_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "max_tokens": self._clamp_max_tokens(max_tokens),
            "temperature": temperature,
        }
        data = await self._post_chat(payload)
        choices = data.get("choices") or []
        if not choices:
            raise LLMOutputParseError(f"{self._provider_label} returned no completion choices.")
        choice = choices[0]
        content = str((choice.get("message") or {}).get("content") or "")
        finish = choice.get("finish_reason")
        return LLMResult(
            value=content,
            model=str(data.get("model") or self._model),
            usage=_extract_usage(data.get("usage")),
            stop_reason=str(finish) if finish is not None else None,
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
        schema_json = json.dumps(schema.model_json_schema())
        json_instruction = (
            f"Respond ONLY with a single valid JSON object strictly matching this JSON Schema "
            f"for {schema.__name__}. Do not include markdown fences or commentary.\n"
            f"Schema: {schema_json}"
        )
        full_system = f"{system}\n\n{json_instruction}" if system else json_instruction
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": full_system},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": self._clamp_max_tokens(max_tokens),
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        try:
            data = await self._post_chat(payload)
        except LLMProviderError as exc:
            # Some OpenAI-compatible gateways reject response_format; retry once without it.
            if exc.code == "llm_provider_error" and getattr(
                exc, "_retry_without_response_format", False
            ):
                payload.pop("response_format", None)
                data = await self._post_chat(payload)
            else:
                raise

        choices = data.get("choices") or []
        if not choices:
            raise LLMOutputParseError(f"{self._provider_label} returned no completion choices.")
        choice = choices[0]
        raw_content = str((choice.get("message") or {}).get("content") or "")
        finish = choice.get("finish_reason")
        if str(finish or "").lower() == "length":
            raise LLMOutputParseError(
                f"{self._provider_label} truncated structured output for {schema.__name__} "
                f"(max_tokens={max_tokens})."
            )
        json_text = _extract_json_object(raw_content)
        try:
            parsed = schema.model_validate_json(json_text)
        except (ValidationError, ValueError) as exc:
            raise LLMOutputParseError(
                f"{self._provider_label} output failed {schema.__name__} validation: {exc}"
            ) from exc

        return LLMResult(
            value=parsed,
            model=str(data.get("model") or self._model),
            usage=_extract_usage(data.get("usage")),
            stop_reason=str(finish) if finish is not None else None,
        )

    async def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "max_tokens": self._clamp_max_tokens(max_tokens),
            "temperature": temperature,
            "stream": True,
        }
        self._check_outbound_target()
        url = f"{self._base_url}/chat/completions"

        async def _consume(client: httpx.AsyncClient) -> AsyncIterator[str]:
            async with client.stream(
                "POST",
                url,
                headers=self._headers(),
                json=payload,
                follow_redirects=False,
            ) as response:
                if response.status_code >= 300:
                    await response.aread()
                    raise self._map_http_error(response)
                async for line in response.aiter_lines():
                    stripped = line.strip()
                    if not stripped or not stripped.startswith("data:"):
                        continue
                    data_str = stripped[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except ValueError:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = (choices[0].get("delta") or {}).get("content")
                    if isinstance(delta, str) and delta:
                        yield delta

        try:
            if self._http_client is not None:
                async for token in _consume(self._http_client):
                    yield token
            else:
                async with httpx.AsyncClient(
                    timeout=self._timeout, follow_redirects=False
                ) as client:
                    async for token in _consume(client):
                        yield token
        except LLMProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise _make_provider_error(
                f"{self._provider_label} stream timed out.", "llm_timeout", 504
            ) from exc
        except httpx.HTTPError as exc:
            safe = sanitize_secret_text(str(exc), (self._api_key,))
            raise _make_provider_error(
                f"Could not reach {self._provider_label}: {safe}",
                "llm_connection_error",
                503,
            ) from exc

    async def _fetch_models_raw(self) -> httpx.Response:
        self._check_outbound_target()
        url = f"{self._base_url}/models"
        if self._http_client is not None:
            return await self._http_client.get(
                url, headers=self._headers(), follow_redirects=False
            )
        async with httpx.AsyncClient(
            timeout=min(self._timeout, 20.0), follow_redirects=False
        ) as client:
            return await client.get(url, headers=self._headers())

    @staticmethod
    def _parse_models(payload: Any) -> list[ModelInfo]:
        raw_items = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(raw_items, list):
            return []
        models: list[ModelInfo] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            model_id = str(entry.get("id") or "").strip()
            if not model_id:
                continue
            display = str(entry.get("name") or model_id)
            ctx_raw = entry.get("context_window") or entry.get("context_length")
            ctx = int(ctx_raw) if isinstance(ctx_raw, int) else None
            models.append(
                ModelInfo(
                    id=model_id,
                    display_name=display,
                    context_window=ctx,
                    supports_structured_output=True,
                    supports_video_url=False,
                )
            )
        return sorted(models, key=lambda m: m.id)

    async def list_models(self) -> list[ModelInfo]:
        try:
            response = await self._fetch_models_raw()
        except Exception:
            return []
        if response.status_code >= 400:
            return []
        try:
            return self._parse_models(response.json())
        except Exception:
            return []

    async def validate_connection(self) -> ProviderValidationResult:
        try:
            response = await self._fetch_models_raw()
        except httpx.TimeoutException:
            return ProviderValidationResult(
                ok=False,
                status=ValidationStatus.ERROR,
                message=f"{self._provider_label} validation timed out. Please retry.",
                error_code="llm_timeout",
            )
        except LLMProviderError as exc:
            return ProviderValidationResult(
                ok=False,
                status=ValidationStatus.ERROR,
                message=exc.message,
                error_code=exc.code,
            )
        except httpx.HTTPError as exc:
            safe = sanitize_secret_text(str(exc), (self._api_key,))
            return ProviderValidationResult(
                ok=False,
                status=ValidationStatus.ERROR,
                message=f"Could not reach {self._provider_label}: {safe}",
                error_code="llm_connection_error",
            )

        if response.status_code < 300:
            try:
                models = self._parse_models(response.json())
            except Exception:
                models = []
            return ProviderValidationResult(
                ok=True,
                status=ValidationStatus.VALID,
                message=(
                    f"Connected to {self._provider_label} ({len(models)} models available)."
                    if models
                    else f"Connected to {self._provider_label}."
                ),
                available_models=models,
            )

        mapped = self._map_http_error(response)
        status = ValidationStatus.ERROR
        if mapped.code == "llm_auth_failed":
            status = ValidationStatus.INVALID
        elif mapped.code in ("llm_quota_exceeded", "llm_rate_limited"):
            status = ValidationStatus.QUOTA_EXCEEDED
        return ProviderValidationResult(
            ok=False,
            status=status,
            message=mapped.message,
            error_code=mapped.code,
        )
