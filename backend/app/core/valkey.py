"""Best-effort async Valkey helper for distributed locks and provider cooldowns."""

from __future__ import annotations

import contextlib
import logging
import secrets
import time
from typing import Any

logger = logging.getLogger(__name__)

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
  return redis.call("del", KEYS[1])
else
  return 0
end
"""

_COOLDOWN_PREFIX = "kl:tx-cooldown:"
_FAIL_PREFIX = "kl:tx-fail:"
_LOCK_PREFIX = "kl:tx-lock:"
_COOLDOWN_LEVEL_PREFIX = "kl:tx-coollvl:"
_IP_COOLDOWN_LEVEL_PREFIX = "kl:tx-ipcoollvl:"
_GEMINI_REGION_COOLDOWN_KEY = "kl:gemini-video:region-cooldown"
_LLM_COOLDOWN_PREFIX = "kl:llm-cooldown:"
_JOB_LOCK_PREFIX = "kl:job-lock:"

_BASE_IP_BLOCK_COOLDOWN_SECONDS = 30 * 60
_MAX_IP_BLOCK_COOLDOWN_SECONDS = 120 * 60
_BASE_RATE_LIMIT_COOLDOWN_SECONDS = 15 * 60
_MAX_RATE_LIMIT_COOLDOWN_SECONDS = 60 * 60
_CIRCUIT_BREAKER_THRESHOLD = 3
_CIRCUIT_BREAKER_COOLDOWN_SECONDS = 5 * 60
_DEFAULT_GEMINI_REGION_COOLDOWN_SECONDS = 3600


class ValkeyCoordinator:
    """Async Redis/Valkey coordinator that degrades silently when unavailable."""

    def __init__(self, redis_url: str | None) -> None:
        self._redis_url = (redis_url or "").strip()
        self._client: Any | None = None
        self._unavailable_logged = False
        # Monotonic-clock in-process fallback state when Valkey is offline / unconfigured.
        self._mem_cooldowns: dict[str, tuple[str, float]] = {}
        self._mem_failures: dict[str, tuple[int, float]] = {}
        self._mem_cooldown_levels: dict[str, tuple[int, float]] = {}
        self._mem_gemini_region_until: float = 0.0

    def _mem_get_cooldown_reason(self, provider: str) -> str | None:
        entry = self._mem_cooldowns.get(provider)
        if entry is None:
            return None
        reason, deadline = entry
        if time.monotonic() >= deadline:
            self._mem_cooldowns.pop(provider, None)
            return None
        return reason

    def _mem_set_cooldown(self, provider: str, reason: str, ttl_seconds: int) -> None:
        self._mem_cooldowns[provider] = (reason[:64], time.monotonic() + max(1, int(ttl_seconds)))

    @staticmethod
    def _mem_incr_with_ttl(
        store: dict[str, tuple[int, float]],
        key: str,
        ttl_seconds: int,
    ) -> int:
        now = time.monotonic()
        existing = store.get(key)
        count = 1 if existing is None or now >= existing[1] else existing[0] + 1
        store[key] = (count, now + max(1, int(ttl_seconds)))
        return count

    def _get_client(self) -> Any | None:
        if not self._redis_url:
            return None
        if self._client is not None:
            return self._client
        try:
            import redis.asyncio as aioredis

            self._client = aioredis.from_url(
                self._redis_url,
                socket_timeout=2.0,
                socket_connect_timeout=2.0,
                decode_responses=True,
            )
            return self._client
        except Exception as exc:
            if not self._unavailable_logged:
                logger.warning("Valkey unavailable (%s); using in-process coordination.", exc)
                self._unavailable_logged = True
            return None

    async def acquire_lock(self, key: str, ttl_seconds: int = 150) -> tuple[bool, str | None]:
        """Return (acquired, token). If Valkey is unreachable, returns (True, None)."""
        client = self._get_client()
        if client is None:
            return True, None
        token = secrets.token_hex(16)
        full_key = f"{_LOCK_PREFIX}{key}"
        try:
            ok = await client.set(full_key, token, nx=True, ex=max(1, int(ttl_seconds)))
            return (True, token) if ok else (False, None)
        except Exception as exc:
            if not self._unavailable_logged:
                logger.warning(
                    "Valkey lock failed (%s); degrading to in-process lock.",
                    type(exc).__name__,
                )
                self._unavailable_logged = True
            return True, None

    async def release_lock(self, key: str, token: str | None) -> None:
        if not token:
            return
        client = self._get_client()
        if client is None:
            return
        with contextlib.suppress(Exception):
            await client.eval(_RELEASE_LOCK_LUA, 1, f"{_LOCK_PREFIX}{key}", token)

    async def get_provider_cooldown_reason(self, provider: str) -> str | None:
        """Return active cooldown reason for provider (Valkey or monotonic in-process fallback)."""
        client = self._get_client()
        if client is None:
            return self._mem_get_cooldown_reason(provider)
        try:
            val = await client.get(f"{_COOLDOWN_PREFIX}{provider}")
            if val is not None:
                return str(val)
            return self._mem_get_cooldown_reason(provider)
        except Exception:
            return self._mem_get_cooldown_reason(provider)

    async def is_provider_in_cooldown(self, provider: str) -> bool:
        return (await self.get_provider_cooldown_reason(provider)) is not None

    async def trip_ip_block_cooldown(self, provider: str) -> int:
        """Apply exponential cooldown (30m -> 60m -> 120m cap) for ip_blocked."""
        lvl_key = f"{_IP_COOLDOWN_LEVEL_PREFIX}{provider}"
        window = 2 * _MAX_IP_BLOCK_COOLDOWN_SECONDS
        client = self._get_client()
        if client is None:
            level = self._mem_incr_with_ttl(self._mem_cooldown_levels, lvl_key, window)
            ttl = min(
                _BASE_IP_BLOCK_COOLDOWN_SECONDS * (2 ** max(0, level - 1)),
                _MAX_IP_BLOCK_COOLDOWN_SECONDS,
            )
            self._mem_set_cooldown(provider, "ip_blocked", ttl)
            return ttl
        try:
            level = int(await client.incr(lvl_key))
            await client.expire(lvl_key, window)
            ttl = min(
                _BASE_IP_BLOCK_COOLDOWN_SECONDS * (2 ** max(0, level - 1)),
                _MAX_IP_BLOCK_COOLDOWN_SECONDS,
            )
            await client.set(f"{_COOLDOWN_PREFIX}{provider}", "ip_blocked", ex=ttl)
            self._mem_set_cooldown(provider, "ip_blocked", ttl)
            return ttl
        except Exception:
            level = self._mem_incr_with_ttl(self._mem_cooldown_levels, lvl_key, window)
            ttl = min(
                _BASE_IP_BLOCK_COOLDOWN_SECONDS * (2 ** max(0, level - 1)),
                _MAX_IP_BLOCK_COOLDOWN_SECONDS,
            )
            self._mem_set_cooldown(provider, "ip_blocked", ttl)
            return ttl

    async def trip_rate_limit_cooldown(
        self,
        provider: str,
        *,
        reason: str = "rate_limited",
    ) -> int:
        """Apply exponential cooldown (15m -> 30m -> 60m cap) for rate_limited/bot_check."""
        safe_reason = (reason or "rate_limited").strip()[:64] or "rate_limited"
        lvl_key = f"{_COOLDOWN_LEVEL_PREFIX}{provider}"
        window = 2 * _MAX_RATE_LIMIT_COOLDOWN_SECONDS
        client = self._get_client()
        if client is None:
            level = self._mem_incr_with_ttl(self._mem_cooldown_levels, lvl_key, window)
            ttl = min(
                _BASE_RATE_LIMIT_COOLDOWN_SECONDS * (2 ** max(0, level - 1)),
                _MAX_RATE_LIMIT_COOLDOWN_SECONDS,
            )
            self._mem_set_cooldown(provider, safe_reason, ttl)
            return ttl
        try:
            level = int(await client.incr(lvl_key))
            await client.expire(lvl_key, window)
            ttl = min(
                _BASE_RATE_LIMIT_COOLDOWN_SECONDS * (2 ** max(0, level - 1)),
                _MAX_RATE_LIMIT_COOLDOWN_SECONDS,
            )
            await client.set(f"{_COOLDOWN_PREFIX}{provider}", safe_reason, ex=ttl)
            self._mem_set_cooldown(provider, safe_reason, ttl)
            return ttl
        except Exception:
            level = self._mem_incr_with_ttl(self._mem_cooldown_levels, lvl_key, window)
            ttl = min(
                _BASE_RATE_LIMIT_COOLDOWN_SECONDS * (2 ** max(0, level - 1)),
                _MAX_RATE_LIMIT_COOLDOWN_SECONDS,
            )
            self._mem_set_cooldown(provider, safe_reason, ttl)
            return ttl

    async def record_provider_broken(self, provider: str) -> bool:
        """Trip 5-minute circuit breaker after 3 consecutive broken-provider failures."""
        fail_key = f"{_FAIL_PREFIX}{provider}"
        window = _CIRCUIT_BREAKER_COOLDOWN_SECONDS * 2
        client = self._get_client()
        if client is None:
            count = self._mem_incr_with_ttl(self._mem_failures, provider, window)
            if count >= _CIRCUIT_BREAKER_THRESHOLD:
                self._mem_set_cooldown(
                    provider, "provider_broken", _CIRCUIT_BREAKER_COOLDOWN_SECONDS
                )
                return True
            return False
        try:
            count = int(await client.incr(fail_key))
            await client.expire(fail_key, window)
            if count >= _CIRCUIT_BREAKER_THRESHOLD:
                await client.set(
                    f"{_COOLDOWN_PREFIX}{provider}",
                    "provider_broken",
                    ex=_CIRCUIT_BREAKER_COOLDOWN_SECONDS,
                )
                self._mem_set_cooldown(
                    provider, "provider_broken", _CIRCUIT_BREAKER_COOLDOWN_SECONDS
                )
                return True
            return False
        except Exception:
            count = self._mem_incr_with_ttl(self._mem_failures, provider, window)
            if count >= _CIRCUIT_BREAKER_THRESHOLD:
                self._mem_set_cooldown(
                    provider, "provider_broken", _CIRCUIT_BREAKER_COOLDOWN_SECONDS
                )
                return True
            return False

    async def reset_provider_health(self, provider: str) -> None:
        self._mem_failures.pop(provider, None)
        self._mem_cooldown_levels.pop(f"{_COOLDOWN_LEVEL_PREFIX}{provider}", None)
        self._mem_cooldown_levels.pop(f"{_IP_COOLDOWN_LEVEL_PREFIX}{provider}", None)
        self._mem_cooldowns.pop(provider, None)
        client = self._get_client()
        if client is None:
            return
        with contextlib.suppress(Exception):
            await client.delete(
                f"{_FAIL_PREFIX}{provider}",
                f"{_COOLDOWN_LEVEL_PREFIX}{provider}",
                f"{_IP_COOLDOWN_LEVEL_PREFIX}{provider}",
                f"{_COOLDOWN_PREFIX}{provider}",
            )

    async def is_gemini_video_region_blocked(self) -> bool:
        """Return True when Gemini video fallback is in region cooldown."""
        if self._mem_gemini_region_until > time.monotonic():
            return True
        client = self._get_client()
        if client is None:
            return False
        try:
            val = await client.get(_GEMINI_REGION_COOLDOWN_KEY)
            return val is not None
        except Exception:
            return False

    async def trip_gemini_video_region_cooldown(
        self,
        ttl_seconds: int = _DEFAULT_GEMINI_REGION_COOLDOWN_SECONDS,
    ) -> int:
        """Put Gemini video fallback into cooldown after a region-restriction error."""
        ttl = max(60, int(ttl_seconds))
        self._mem_gemini_region_until = time.monotonic() + ttl
        client = self._get_client()
        if client is None:
            return ttl
        with contextlib.suppress(Exception):
            await client.set(_GEMINI_REGION_COOLDOWN_KEY, "region_blocked", ex=ttl)
        return ttl

    async def clear_gemini_video_region_cooldown(self) -> None:
        """Clear Gemini video region cooldown in memory and Valkey."""
        self._mem_gemini_region_until = 0.0
        client = self._get_client()
        if client is None:
            return
        with contextlib.suppress(Exception):
            await client.delete(_GEMINI_REGION_COOLDOWN_KEY)

    async def is_llm_in_cooldown(self, scope_key: str) -> tuple[bool, str | None]:
        """Return (in_cooldown, reason) for a user/provider/model LLM cooldown scope."""
        client = self._get_client()
        if client is None:
            return False, None
        try:
            val = await client.get(f"{_LLM_COOLDOWN_PREFIX}{scope_key}")
            if val is None:
                return False, None
            return True, str(val)
        except Exception:
            return False, None

    async def set_llm_cooldown(
        self,
        scope_key: str,
        *,
        reason: str,
        ttl_seconds: int,
    ) -> None:
        """Record a bounded LLM provider cooldown across workers."""
        client = self._get_client()
        if client is None:
            return
        with contextlib.suppress(Exception):
            await client.set(
                f"{_LLM_COOLDOWN_PREFIX}{scope_key}",
                reason[:64],
                ex=max(1, int(ttl_seconds)),
            )

    async def clear_llm_cooldown(self, scope_key: str) -> None:
        client = self._get_client()
        if client is None:
            return
        with contextlib.suppress(Exception):
            await client.delete(f"{_LLM_COOLDOWN_PREFIX}{scope_key}")

    async def acquire_job_lock(
        self,
        job_id: str,
        ttl_seconds: int = 300,
    ) -> tuple[bool, str | None]:
        """Acquire a per-job distributed lock across workers (degrades to True if offline)."""
        client = self._get_client()
        if client is None:
            return True, None
        token = secrets.token_hex(16)
        full_key = f"{_JOB_LOCK_PREFIX}{job_id}"
        try:
            ok = await client.set(full_key, token, nx=True, ex=max(1, int(ttl_seconds)))
            return (True, token) if ok else (False, None)
        except Exception as exc:
            if not self._unavailable_logged:
                logger.warning(
                    "Valkey job lock failed (%s); degrading to DB atomic claim.",
                    type(exc).__name__,
                )
                self._unavailable_logged = True
            return True, None

    async def release_job_lock(self, job_id: str, token: str | None) -> None:
        if not token:
            return
        client = self._get_client()
        if client is None:
            return
        with contextlib.suppress(Exception):
            await client.eval(_RELEASE_LOCK_LUA, 1, f"{_JOB_LOCK_PREFIX}{job_id}", token)
