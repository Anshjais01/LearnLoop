"""Best-effort async Valkey helper for distributed locks and provider cooldowns."""

from __future__ import annotations

import contextlib
import logging
import secrets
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

_BASE_RATE_LIMIT_COOLDOWN_SECONDS = 15 * 60
_MAX_RATE_LIMIT_COOLDOWN_SECONDS = 60 * 60
_CIRCUIT_BREAKER_THRESHOLD = 3
_CIRCUIT_BREAKER_COOLDOWN_SECONDS = 5 * 60


class ValkeyCoordinator:
    """Async Redis/Valkey coordinator that degrades silently when unavailable."""

    def __init__(self, redis_url: str | None) -> None:
        self._redis_url = (redis_url or "").strip()
        self._client: Any | None = None
        self._unavailable_logged = False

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

    async def is_provider_in_cooldown(self, provider: str) -> bool:
        client = self._get_client()
        if client is None:
            return False
        try:
            val = await client.get(f"{_COOLDOWN_PREFIX}{provider}")
            return val is not None
        except Exception:
            return False

    async def trip_rate_limit_cooldown(self, provider: str) -> int:
        """Apply exponential cooldown (15m -> 30m -> 60m cap) for rate_limited/bot_check."""
        client = self._get_client()
        if client is None:
            return _BASE_RATE_LIMIT_COOLDOWN_SECONDS
        lvl_key = f"{_COOLDOWN_LEVEL_PREFIX}{provider}"
        try:
            level = int(await client.incr(lvl_key))
            await client.expire(lvl_key, 2 * _MAX_RATE_LIMIT_COOLDOWN_SECONDS)
            ttl = min(
                _BASE_RATE_LIMIT_COOLDOWN_SECONDS * (2 ** max(0, level - 1)),
                _MAX_RATE_LIMIT_COOLDOWN_SECONDS,
            )
            await client.set(f"{_COOLDOWN_PREFIX}{provider}", "rate_limited", ex=ttl)
            return ttl
        except Exception:
            return _BASE_RATE_LIMIT_COOLDOWN_SECONDS

    async def record_provider_broken(self, provider: str) -> bool:
        """Trip 5-minute circuit breaker after 3 consecutive broken-provider failures."""
        client = self._get_client()
        if client is None:
            return False
        fail_key = f"{_FAIL_PREFIX}{provider}"
        try:
            count = int(await client.incr(fail_key))
            await client.expire(fail_key, _CIRCUIT_BREAKER_COOLDOWN_SECONDS * 2)
            if count >= _CIRCUIT_BREAKER_THRESHOLD:
                await client.set(
                    f"{_COOLDOWN_PREFIX}{provider}",
                    "provider_broken",
                    ex=_CIRCUIT_BREAKER_COOLDOWN_SECONDS,
                )
                return True
            return False
        except Exception:
            return False

    async def reset_provider_health(self, provider: str) -> None:
        client = self._get_client()
        if client is None:
            return
        with contextlib.suppress(Exception):
            await client.delete(
                f"{_FAIL_PREFIX}{provider}",
                f"{_COOLDOWN_LEVEL_PREFIX}{provider}",
            )
