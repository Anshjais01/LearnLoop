"""Abstract LLM provider interface and token accounting models."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Base error for LLM operations."""

    code: str = "llm_error"
    http_status: int = 502

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        quota_scope: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after_seconds = retry_after_seconds
        self.quota_scope = quota_scope


class MissingApiKeyError(LLMError):
    code = "llm_api_key_missing"
    http_status = 503


class LLMOutputParseError(LLMError):
    code = "llm_output_parse_error"
    http_status = 502


class LLMProviderError(LLMError):
    code = "llm_provider_error"
    http_status = 502


@dataclass(slots=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, other: TokenUsage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_creation_tokens += other.cache_creation_tokens


@dataclass(frozen=True, slots=True)
class LLMResult[R]:
    value: R
    model: str
    usage: TokenUsage = field(default_factory=TokenUsage)
    stop_reason: str | None = None


class LLMProvider(ABC):
    """Provider-agnostic interface for structured, text, and streaming generation."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Identifier of the backing model."""

    @abstractmethod
    async def generate_structured(
        self,
        schema: type[T],
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        """Generate output strictly validated against a Pydantic schema."""

    @abstractmethod
    async def generate_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        """Generate plain text output."""

    @abstractmethod
    def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        """Yield incremental text deltas as an async iterator."""
