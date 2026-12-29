"""Groq LLM provider preset (OpenAI-compatible API)."""

from __future__ import annotations

import httpx

from app.providers.llm.openai_compatible import OpenAICompatibleBYOKProvider

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"


class GroqBYOKProvider(OpenAICompatibleBYOKProvider):
    """Groq high-speed inference provider using the user's own Groq API key."""

    provider_slug = "groq"

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_GROQ_MODEL,
        base_url: str | None = None,
        timeout_seconds: float = 60.0,
        http_client: httpx.AsyncClient | None = None,
        enforce_ssrf: bool = False,
    ) -> None:
        super().__init__(
            api_key,
            base_url=base_url or GROQ_BASE_URL,
            model=model,
            provider_slug="groq",
            provider_label="Groq",
            timeout_seconds=timeout_seconds,
            http_client=http_client,
            enforce_ssrf=enforce_ssrf,
            max_output_tokens=8192,
        )
