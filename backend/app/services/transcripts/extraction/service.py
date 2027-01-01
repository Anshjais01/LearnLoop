"""Orchestrator for multi-strategy YouTube transcript extraction with caching and locks."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import random
import re
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta

from app.core.valkey import ValkeyCoordinator
from app.services.transcripts.extraction.cache_repository import (
    TranscriptCacheRepository,
    cache_row_to_extracted,
)
from app.services.transcripts.extraction.errors import (
    ExtractionError,
    classify_failure_category,
    classify_status,
    format_user_facing_extraction_error,
    is_temporary_status,
    select_dominant_failure,
    should_retry_same_provider,
    should_try_next_provider,
)
from app.services.transcripts.extraction.models import (
    ExtractedVideo,
    TranscriptQuality,
    TranscriptStatus,
    VideoMetadataLite,
)
from app.services.transcripts.extraction.strategies import ExtractionStrategy, OEmbedClient
from app.services.transcripts.extraction.validation import (
    ValidationThresholds,
    validate_extracted,
)

logger = logging.getLogger(__name__)

EXTRACTOR_VERSION = "1"
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

_NEG_TTL_VIDEO_PERMANENT = timedelta(hours=24)
_NEG_TTL_RESTRICTED = timedelta(hours=12)
_NEG_TTL_NO_CAPTIONS = timedelta(hours=12)
_NEG_TTL_INVALID_QUALITY = timedelta(hours=6)
_TEMP_FAILURE_TTL = timedelta(minutes=3)
_FORCE_REFRESH_MIN_AGE = timedelta(minutes=10)

_MAX_SAME_PROVIDER_ATTEMPTS = 2
_MAX_TOTAL_WALL_SECONDS = 120.0
_MAX_TOTAL_ATTEMPTS = 4
_LOCK_TTL_SECONDS = 150
_LOCK_WAIT_POLL_SECONDS = 2.0
_LOCK_WAIT_MAX_SECONDS = 60.0

_MIN_BUDGET_REMAINING_SECONDS = 0.5

SleepFn = Callable[[float], Awaitable[None]]


class _RefCountedLock:
    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.refs = 0


_LOCAL_LOCK_REGISTRIES: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, _RefCountedLock]
] = weakref.WeakKeyDictionary()


@contextlib.asynccontextmanager
async def _acquire_shared_local_lock(key: str) -> AsyncIterator[None]:
    """Process-shared ref-counted per-key asyncio lock that evicts idle entries on release."""
    loop = asyncio.get_running_loop()
    registry = _LOCAL_LOCK_REGISTRIES.get(loop)
    if registry is None:
        registry = {}
        _LOCAL_LOCK_REGISTRIES[loop] = registry
    entry = registry.get(key)
    if entry is None:
        entry = _RefCountedLock()
        registry[key] = entry
    entry.refs += 1
    try:
        async with entry.lock:
            yield
    finally:
        entry.refs -= 1
        if entry.refs <= 0 and registry.get(key) is entry:
            registry.pop(key, None)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _normalize_language(language: str | None) -> str:
    cleaned = (language or "en").strip().lower()
    return cleaned if cleaned else "en"


def _candidate_rank(candidate: tuple[ExtractedVideo, TranscriptQuality]) -> tuple[float, int]:
    _, q = candidate
    return (q.coverage_ratio if q.coverage_ratio is not None else -1.0, q.word_count)


def _strategy_accepts_timeout(strategy: ExtractionStrategy) -> bool:
    try:
        sig = inspect.signature(strategy.extract)
    except (TypeError, ValueError):
        return False
    return "timeout_seconds" in sig.parameters


def _parse_cached_status(failure_category: str | None, error_code: str | None) -> TranscriptStatus:
    if failure_category:
        try:
            return TranscriptStatus(failure_category)
        except ValueError:
            pass
    return classify_status(error_code or "provider_unavailable")


class TranscriptExtractionService:
    """Runs cache -> Valkey lock -> strategies -> validate -> oEmbed metadata fallback."""

    def __init__(
        self,
        *,
        strategies: list[ExtractionStrategy],
        cache_repo: TranscriptCacheRepository | None = None,
        oembed_client: OEmbedClient | None = None,
        coordinator: ValkeyCoordinator | None = None,
        thresholds: ValidationThresholds | None = None,
        sleep_fn: SleepFn = asyncio.sleep,
        max_total_attempts: int = _MAX_TOTAL_ATTEMPTS,
        max_wall_seconds: float = _MAX_TOTAL_WALL_SECONDS,
        provider_timeout_seconds: float | None = None,
        lock_wait_poll_seconds: float = _LOCK_WAIT_POLL_SECONDS,
        lock_wait_max_seconds: float = _LOCK_WAIT_MAX_SECONDS,
    ) -> None:
        self._strategies = list(strategies)
        self._cache = cache_repo
        self._oembed = oembed_client or OEmbedClient()
        self._coordinator = coordinator or ValkeyCoordinator(None)
        self._thresholds = thresholds or ValidationThresholds()
        self._sleep = sleep_fn
        self._max_total_attempts = max(1, max_total_attempts)
        self._max_wall_seconds = max(1.0, max_wall_seconds)
        self._provider_timeout_seconds = (
            max(1.0, float(provider_timeout_seconds))
            if provider_timeout_seconds is not None
            else None
        )
        self._lock_wait_poll_seconds = lock_wait_poll_seconds
        self._lock_wait_max_seconds = lock_wait_max_seconds

    def _check_cache(
        self,
        video_id: str,
        language: str,
        *,
        known_duration_seconds: int | None,
        force_refresh: bool,
    ) -> ExtractedVideo | None:
        """Return cached ExtractedVideo on hit, or raise ExtractionError on active negative hit."""
        if self._cache is None:
            return None
        row = self._cache.get(video_id, language)
        if row is None:
            return None

        now = datetime.now(UTC)
        if row.status in ("available", "partial"):
            if row.extractor_version != EXTRACTOR_VERSION:
                return None
            rehydrated = cache_row_to_extracted(row)
            try:
                validated, quality = validate_extracted(
                    rehydrated,
                    expected_video_id=video_id,
                    known_duration_seconds=known_duration_seconds,
                    thresholds=self._thresholds,
                )
            except ExtractionError:
                return None
            logger.info(
                "Transcript cache hit (video=%s, lang=%s, provider=%s, quality=%s, words=%d)",
                video_id,
                language,
                validated.extraction_provider,
                quality.classification,
                quality.word_count,
            )
            return validated

        # Expired negative or temporary cache entry.
        expires = _as_utc(row.expires_at)
        if expires is not None and expires <= now:
            return None

        meta = (
            VideoMetadataLite(
                video_id=video_id,
                title=row.title,
                author=row.author,
                thumbnail_url=row.thumbnail_url,
            )
            if (row.title or row.author or row.thumbnail_url)
            else None
        )
        raw_outcomes = row.provider_outcomes if isinstance(row.provider_outcomes, dict) else {}
        outcomes: dict[str, dict[str, object]] = {
            str(k): v for k, v in raw_outcomes.items() if isinstance(v, dict)
        }

        # Temporary failure cache: bypassed immediately when force_refresh=True.
        if row.status == "temp_failed":
            if force_refresh:
                logger.info(
                    "Bypassing temp_failed transcript cache due to force_refresh "
                    "(video=%s, lang=%s)",
                    video_id,
                    language,
                )
                return None
            err_code = row.error_code or "provider_unavailable"
            status = _parse_cached_status(row.failure_category, err_code)
            raise ExtractionError(
                err_code,
                format_user_facing_extraction_error(status, err_code),
                retryable=True,
                permanent=False,
                category=classify_failure_category(err_code),
                status=status,
                metadata=meta,
                provider_outcomes=outcomes,
            )

        # Permanent negative cache entry.
        updated_at = _as_utc(row.updated_at) or now
        if force_refresh and (now - updated_at) >= _FORCE_REFRESH_MIN_AGE:
            logger.info(
                "Bypassing negative transcript cache due to force_refresh (video=%s, lang=%s)",
                video_id,
                language,
            )
            return None

        err_code = row.error_code or "captions_unavailable"
        status = classify_status(err_code)
        raise ExtractionError(
            err_code,
            format_user_facing_extraction_error(status, err_code),
            retryable=False,
            permanent=True,
            category=row.failure_category or classify_failure_category(err_code),  # type: ignore[arg-type]
            status=status,
            metadata=meta,
            provider_outcomes=outcomes,
        )

    async def get_transcript(
        self,
        youtube_video_id: str,
        *,
        language: str = "en",
        known_duration_seconds: int | None = None,
        force_refresh: bool = False,
    ) -> ExtractedVideo:
        video_id = (youtube_video_id or "").strip()
        if not _VIDEO_ID_RE.match(video_id):
            raise ExtractionError(
                "invalid_video_id",
                "Invalid YouTube video ID.",
                retryable=False,
                permanent=True,
                category="video_permanent",
                status=TranscriptStatus.VIDEO_UNAVAILABLE,
            )
        norm_lang = _normalize_language(language)

        # Fast-path cache check before locking.
        cached = self._check_cache(
            video_id,
            norm_lang,
            known_duration_seconds=known_duration_seconds,
            force_refresh=force_refresh,
        )
        if cached is not None:
            return cached

        lock_key = f"{video_id}:{norm_lang}"
        async with _acquire_shared_local_lock(lock_key):
            # Re-check cache after acquiring local lock.
            cached = self._check_cache(
                video_id,
                norm_lang,
                known_duration_seconds=known_duration_seconds,
                force_refresh=force_refresh,
            )
            if cached is not None:
                return cached

            acquired, token = await self._coordinator.acquire_lock(
                lock_key, ttl_seconds=_LOCK_TTL_SECONDS
            )
            if not acquired:
                return await self._wait_for_other_worker(
                    video_id,
                    norm_lang,
                    known_duration_seconds=known_duration_seconds,
                    force_refresh=force_refresh,
                )

            try:
                # Re-check cache after acquiring distributed lock.
                cached = self._check_cache(
                    video_id,
                    norm_lang,
                    known_duration_seconds=known_duration_seconds,
                    force_refresh=force_refresh,
                )
                if cached is not None:
                    return cached

                return await self._extract_and_cache(
                    video_id,
                    norm_lang,
                    known_duration_seconds=known_duration_seconds,
                )
            finally:
                await self._coordinator.release_lock(lock_key, token)

    async def _wait_for_other_worker(
        self,
        video_id: str,
        language: str,
        *,
        known_duration_seconds: int | None,
        force_refresh: bool,
    ) -> ExtractedVideo:
        waited = 0.0
        while waited < self._lock_wait_max_seconds:
            await self._sleep(self._lock_wait_poll_seconds)
            waited += self._lock_wait_poll_seconds
            cached = self._check_cache(
                video_id,
                language,
                known_duration_seconds=known_duration_seconds,
                force_refresh=force_refresh,
            )
            if cached is not None:
                return cached
        raise ExtractionError(
            "provider_unavailable",
            "Another worker is still extracting this video transcript.",
            retryable=True,
            permanent=False,
            category="provider_broken",
            status=TranscriptStatus.PROVIDER_UNAVAILABLE,
        )

    async def _invoke_strategy(
        self,
        strategy: ExtractionStrategy,
        video_id: str,
        language: str,
        *,
        remaining_budget: float,
    ) -> ExtractedVideo:
        call_timeout = (
            min(self._provider_timeout_seconds, remaining_budget)
            if self._provider_timeout_seconds is not None
            else remaining_budget
        )
        if _strategy_accepts_timeout(strategy):
            coro = strategy.extract(
                video_id,
                language,
                timeout_seconds=call_timeout,  # type: ignore[call-arg]
            )
        else:
            coro = strategy.extract(video_id, language)
        try:
            return await asyncio.wait_for(coro, timeout=remaining_budget)
        except TimeoutError as exc:
            raise ExtractionError(
                "timeout",
                f"Transcript provider '{strategy.name}' timed out after {remaining_budget:.1f}s.",
                retryable=True,
                permanent=False,
            ) from exc

    async def _extract_and_cache(
        self,
        video_id: str,
        language: str,
        *,
        known_duration_seconds: int | None,
    ) -> ExtractedVideo:
        started = time.monotonic()
        total_attempts = 0
        outcomes: dict[str, dict[str, object]] = {}
        errors: list[ExtractionError] = []
        best_incomplete: tuple[ExtractedVideo, TranscriptQuality] | None = None
        stop_chain = False

        for strategy in self._strategies:
            if stop_chain:
                break
            if total_attempts >= self._max_total_attempts:
                break
            remaining = self._max_wall_seconds - (time.monotonic() - started)
            if remaining <= _MIN_BUDGET_REMAINING_SECONDS:
                break

            cooldown_reason = await self._coordinator.get_provider_cooldown_reason(strategy.name)
            if cooldown_reason is not None:
                outcomes[strategy.name] = {
                    "code": "cooldown_active",
                    "cooldown_reason": cooldown_reason,
                    "category": (
                        cooldown_reason
                        if cooldown_reason in ("ip_blocked", "bot_check", "rate_limited")
                        else "provider_broken"
                    ),
                    "at": datetime.now(UTC).isoformat(),
                }
                logger.info(
                    "Skipping transcript provider %s (cooldown=%s) for video %s",
                    strategy.name,
                    cooldown_reason,
                    video_id,
                )
                continue

            attempt = 0
            while (
                attempt < _MAX_SAME_PROVIDER_ATTEMPTS
                and total_attempts < self._max_total_attempts
            ):
                remaining = self._max_wall_seconds - (time.monotonic() - started)
                if remaining <= _MIN_BUDGET_REMAINING_SECONDS:
                    break
                attempt += 1
                total_attempts += 1
                try:
                    raw_video = await self._invoke_strategy(
                        strategy,
                        video_id,
                        language,
                        remaining_budget=remaining,
                    )
                    validated, quality = validate_extracted(
                        raw_video,
                        expected_video_id=video_id,
                        known_duration_seconds=known_duration_seconds,
                        thresholds=self._thresholds,
                    )
                    await self._coordinator.reset_provider_health(strategy.name)
                    outcomes[strategy.name] = {
                        "code": "ok",
                        "status": TranscriptStatus.TRANSCRIPT_AVAILABLE.value,
                        "quality": quality.classification,
                        "segment_count": quality.segment_count,
                        "word_count": quality.word_count,
                        "at": datetime.now(UTC).isoformat(),
                    }
                    logger.info(
                        "Transcript extracted (video=%s, lang=%s, provider=%s, quality=%s, "
                        "segments=%d, words=%d)",
                        video_id,
                        validated.language,
                        strategy.name,
                        quality.classification,
                        quality.segment_count,
                        quality.word_count,
                    )
                    if quality.classification == "valid":
                        if self._cache is not None:
                            self._cache.upsert_positive(
                                validated,
                                requested_language=language,
                                quality=quality,
                                provider_outcomes=outcomes,
                                extractor_version=EXTRACTOR_VERSION,
                            )
                        return validated

                    # Incomplete: keep best candidate and try remaining providers once for valid.
                    if (
                        best_incomplete is None
                        or _candidate_rank((validated, quality))
                        > _candidate_rank(best_incomplete)
                    ):
                        best_incomplete = (validated, quality)
                    break
                except ExtractionError as exc:
                    errors.append(exc)
                    outcomes[strategy.name] = {
                        "code": exc.code,
                        "status": exc.status.value,
                        "category": exc.category,
                        "at": datetime.now(UTC).isoformat(),
                    }
                    logger.warning(
                        "Transcript provider %s failed "
                        "(video=%s, code=%s, status=%s, category=%s, attempt=%d)",
                        strategy.name,
                        video_id,
                        exc.code,
                        exc.status.value,
                        exc.category,
                        attempt,
                    )

                    if exc.status == TranscriptStatus.IP_BLOCKED:
                        await self._coordinator.trip_ip_block_cooldown(strategy.name)
                        break

                    if exc.status in (TranscriptStatus.BOT_CHECK, TranscriptStatus.RATE_LIMITED):
                        await self._coordinator.trip_rate_limit_cooldown(
                            strategy.name,
                            reason=exc.code,
                        )
                        break

                    if (
                        exc.status == TranscriptStatus.PROVIDER_UNAVAILABLE
                        and exc.code != "extractor_unavailable"
                    ):
                        await self._coordinator.record_provider_broken(strategy.name)
                        break

                    if not should_try_next_provider(exc.code):
                        stop_chain = True
                        break

                    if (
                        exc.status == TranscriptStatus.NETWORK_ERROR
                        and should_retry_same_provider(exc.code)
                        and attempt < _MAX_SAME_PROVIDER_ATTEMPTS
                    ):
                        backoff = float(2 ** (attempt - 1))
                        jitter = random.uniform(0.0, backoff * 0.25)
                        delay = backoff + jitter
                        rem_after = self._max_wall_seconds - (time.monotonic() - started)
                        if rem_after > delay + _MIN_BUDGET_REMAINING_SECONDS:
                            await self._sleep(delay)
                            continue
                    break

        if best_incomplete is not None:
            best_video, best_quality = best_incomplete
            if self._cache is not None:
                self._cache.upsert_positive(
                    best_video,
                    requested_language=language,
                    quality=best_quality,
                    provider_outcomes=outcomes,
                    extractor_version=EXTRACTOR_VERSION,
                )
            return best_video

        # All providers failed: fetch lightweight oEmbed metadata only (never a transcript).
        oembed_meta, oembed_status = await self._oembed.fetch_metadata(video_id)
        final_code, final_status, final_category, final_message = select_dominant_failure(
            errors,
            outcomes,
            oembed_status=oembed_status,
        )

        cached_permanent = self._maybe_cache_failure(
            video_id=video_id,
            language=language,
            final_code=final_code,
            final_status=final_status,
            outcomes=outcomes,
            oembed_meta=oembed_meta,
            oembed_status=oembed_status,
        )

        raise ExtractionError(
            final_code,
            final_message,
            retryable=is_temporary_status(final_status),
            permanent=cached_permanent or (final_code == "invalid_video_id"),
            category=final_category,
            status=final_status,
            metadata=oembed_meta,
            provider_outcomes=outcomes,
        )

    def _maybe_cache_failure(
        self,
        *,
        video_id: str,
        language: str,
        final_code: str,
        final_status: TranscriptStatus,
        outcomes: dict[str, dict[str, object]],
        oembed_meta: VideoMetadataLite | None,
        oembed_status: int | None,
    ) -> bool:
        """Cache temporary infra failures for 3m, or permanent whole-video failures when proven.

        Returns True only when a permanent negative cache row was written.
        """
        if self._cache is None or not outcomes:
            return False

        now = datetime.now(UTC)

        # Temporary infra / block / provider failures -> 3-minute temp_failed cache.
        if is_temporary_status(final_status):
            self._cache.upsert_temporary_failure(
                video_id,
                requested_language=language,
                failure_category=final_status.value,
                error_code=final_code,
                expires_at=now + _TEMP_FAILURE_TTL,
                provider_outcomes=outcomes,
                title=oembed_meta.title if oembed_meta else None,
                author=oembed_meta.author if oembed_meta else None,
                thumbnail_url=oembed_meta.thumbnail_url if oembed_meta else None,
                extractor_version=EXTRACTOR_VERSION,
            )
            return False

        skipped_infra = any(v.get("code") == "cooldown_active" for v in outcomes.values())
        attempted = {
            name: val
            for name, val in outcomes.items()
            if val.get("code") not in ("cooldown_active", "extractor_unavailable")
        }
        if not attempted or skipped_infra:
            return False

        attempted_codes = {str(v.get("code") or "") for v in attempted.values()}
        attempted_statuses = [classify_status(code) for code in attempted_codes]

        # NEVER permanently cache if ANY provider had an infra/block/network/provider error.
        if any(is_temporary_status(st) for st in attempted_statuses):
            return False

        ttl: timedelta | None = None
        neg_category: str | None = None
        neg_code: str | None = None

        oembed_confirms_unavailable = oembed_status in (401, 403, 404)
        if (
            final_status == TranscriptStatus.VIDEO_UNAVAILABLE
            and "video_unavailable" in attempted_codes
            and oembed_confirms_unavailable
        ):
            ttl = _NEG_TTL_VIDEO_PERMANENT
            neg_category = "video_permanent"
            neg_code = "video_unavailable"
        elif final_status == TranscriptStatus.GEO_RESTRICTED:
            geo_count = sum(
                1
                for val in attempted.values()
                if classify_status(str(val.get("code") or "")) == TranscriptStatus.GEO_RESTRICTED
            )
            playability_confirmed = any(
                bool(val.get("playability_confirmed")) for val in attempted.values()
            )
            if geo_count >= 2 or playability_confirmed:
                ttl = _NEG_TTL_RESTRICTED
                neg_category = "restricted"
                neg_code = "geo_restricted"
        elif final_status == TranscriptStatus.UNSUPPORTED_VIDEO:
            unsup_count = sum(
                1
                for val in attempted.values()
                if classify_status(str(val.get("code") or "")) == TranscriptStatus.UNSUPPORTED_VIDEO
            )
            playability_confirmed = any(
                bool(val.get("playability_confirmed")) for val in attempted.values()
            )
            if unsup_count >= 2 or playability_confirmed:
                ttl = _NEG_TTL_RESTRICTED
                neg_category = "unsupported_video"
                neg_code = final_code
        elif final_status in (
            TranscriptStatus.CAPTIONS_DISABLED,
            TranscriptStatus.CAPTIONS_UNAVAILABLE,
        ):
            corroborating = [
                name
                for name, val in attempted.items()
                if classify_status(str(val.get("code") or ""))
                in (TranscriptStatus.CAPTIONS_DISABLED, TranscriptStatus.CAPTIONS_UNAVAILABLE)
            ]
            # Strict >= 2 independent providers required before permanently caching no captions.
            if len(corroborating) >= 2 and len(corroborating) == len(attempted):
                if attempted_codes.issubset({"transcript_empty", "invalid_quality"}):
                    ttl = _NEG_TTL_INVALID_QUALITY
                    neg_category = "invalid_quality"
                    neg_code = "invalid_quality"
                else:
                    ttl = _NEG_TTL_NO_CAPTIONS
                    neg_category = "no_captions"
                    neg_code = final_code

        if ttl is None or neg_category is None or neg_code is None:
            return False

        self._cache.upsert_negative(
            video_id,
            requested_language=language,
            failure_category=neg_category,
            error_code=neg_code,
            expires_at=now + ttl,
            provider_outcomes=outcomes,
            title=oembed_meta.title if oembed_meta else None,
            author=oembed_meta.author if oembed_meta else None,
            thumbnail_url=oembed_meta.thumbnail_url if oembed_meta else None,
            extractor_version=EXTRACTOR_VERSION,
            status="unavailable",
        )
        return True
