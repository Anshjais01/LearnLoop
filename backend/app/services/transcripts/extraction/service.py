"""Orchestrator for multi-strategy YouTube transcript extraction with caching and locks."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from app.core.valkey import ValkeyCoordinator
from app.services.transcripts.extraction.cache_repository import (
    TranscriptCacheRepository,
    cache_row_to_extracted,
)
from app.services.transcripts.extraction.errors import (
    ExtractionError,
    should_retry_same_provider,
    should_try_next_provider,
)
from app.services.transcripts.extraction.models import (
    ExtractedVideo,
    TranscriptQuality,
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
_NEG_TTL_RESTRICTED = timedelta(hours=24)
_NEG_TTL_NO_CAPTIONS = timedelta(hours=12)
_NEG_TTL_INVALID_QUALITY = timedelta(hours=6)
_FORCE_REFRESH_MIN_AGE = timedelta(minutes=10)

_MAX_SAME_PROVIDER_ATTEMPTS = 2
_MAX_TOTAL_WALL_SECONDS = 120.0
_MAX_TOTAL_ATTEMPTS = 4
_LOCK_TTL_SECONDS = 150
_LOCK_WAIT_POLL_SECONDS = 2.0
_LOCK_WAIT_MAX_SECONDS = 60.0

SleepFn = Callable[[float], Awaitable[None]]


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
        self._lock_wait_poll_seconds = lock_wait_poll_seconds
        self._lock_wait_max_seconds = lock_wait_max_seconds
        self._local_locks: dict[str, asyncio.Lock] = {}

    def _get_local_lock(self, key: str) -> asyncio.Lock:
        lock = self._local_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._local_locks[key] = lock
        return lock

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

        # Negative cache entry
        expires = _as_utc(row.expires_at)
        if expires is not None and expires <= now:
            return None
        updated_at = _as_utc(row.updated_at) or now
        if force_refresh and (now - updated_at) >= _FORCE_REFRESH_MIN_AGE:
            logger.info(
                "Bypassing negative transcript cache due to force_refresh (video=%s, lang=%s)",
                video_id,
                language,
            )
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
        raise ExtractionError(
            row.error_code or "captions_unavailable",
            f"Cached extraction result ({row.failure_category or 'unavailable'}).",
            retryable=False,
            permanent=True,
            category=row.failure_category or "no_captions",  # type: ignore[arg-type]
            metadata=meta,
            provider_outcomes=(
                row.provider_outcomes if isinstance(row.provider_outcomes, dict) else {}
            ),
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
        local_lock = self._get_local_lock(lock_key)
        async with local_lock:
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
            "rate_limited",
            "Another worker is still extracting this video transcript.",
            retryable=True,
            permanent=False,
            category="rate_limited",
        )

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
        best_incomplete: tuple[ExtractedVideo, TranscriptQuality] | None = None
        last_error: ExtractionError | None = None
        stop_chain = False

        for strategy in self._strategies:
            if stop_chain:
                break
            if total_attempts >= self._max_total_attempts:
                break
            if (time.monotonic() - started) >= self._max_wall_seconds:
                break

            if await self._coordinator.is_provider_in_cooldown(strategy.name):
                outcomes[strategy.name] = {
                    "code": "cooldown_active",
                    "category": "rate_limited",
                    "at": datetime.now(UTC).isoformat(),
                }
                logger.info(
                    "Skipping transcript provider %s (cooldown active) for video %s",
                    strategy.name,
                    video_id,
                )
                continue

            attempt = 0
            while (
                attempt < _MAX_SAME_PROVIDER_ATTEMPTS
                and total_attempts < self._max_total_attempts
            ):
                attempt += 1
                total_attempts += 1
                try:
                    raw_video = await strategy.extract(video_id, language)
                    validated, quality = validate_extracted(
                        raw_video,
                        expected_video_id=video_id,
                        known_duration_seconds=known_duration_seconds,
                        thresholds=self._thresholds,
                    )
                    await self._coordinator.reset_provider_health(strategy.name)
                    outcomes[strategy.name] = {
                        "code": "ok",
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
                    last_error = exc
                    outcomes[strategy.name] = {
                        "code": exc.code,
                        "category": exc.category,
                        "at": datetime.now(UTC).isoformat(),
                    }
                    logger.warning(
                        "Transcript provider %s failed "
                        "(video=%s, code=%s, category=%s, attempt=%d)",
                        strategy.name,
                        video_id,
                        exc.code,
                        exc.category,
                        attempt,
                    )

                    if exc.code in ("rate_limited", "bot_check"):
                        await self._coordinator.trip_rate_limit_cooldown(strategy.name)
                        break

                    if exc.category == "provider_broken" and exc.code != "extractor_unavailable":
                        await self._coordinator.record_provider_broken(strategy.name)
                        break

                    if not should_try_next_provider(exc.code):
                        stop_chain = True
                        break

                    if (
                        should_retry_same_provider(exc.code)
                        and attempt < _MAX_SAME_PROVIDER_ATTEMPTS
                    ):
                        backoff = float(2 ** (attempt - 1))
                        jitter = random.uniform(0.0, backoff * 0.25)
                        await self._sleep(backoff + jitter)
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
        final_code = last_error.code if last_error else "captions_unavailable"
        final_category = last_error.category if last_error else "no_captions"
        final_message = (
            last_error.message
            if last_error
            else "No transcript providers returned a usable transcript."
        )

        self._maybe_negative_cache(
            video_id=video_id,
            language=language,
            outcomes=outcomes,
            oembed_meta=oembed_meta,
            oembed_status=oembed_status,
        )

        raise ExtractionError(
            final_code,
            final_message,
            retryable=False,
            permanent=final_category
            in ("video_permanent", "restricted", "no_captions", "invalid_quality"),
            category=final_category,
            metadata=oembed_meta,
            provider_outcomes=outcomes,
        )

    def _maybe_negative_cache(
        self,
        *,
        video_id: str,
        language: str,
        outcomes: dict[str, dict[str, object]],
        oembed_meta: VideoMetadataLite | None,
        oembed_status: int | None,
    ) -> None:
        """Persist negative cache ONLY for whole-video conclusions (never single-provider)."""
        if self._cache is None or not outcomes:
            return

        now = datetime.now(UTC)
        attempted = [
            v for v in outcomes.values()
            if v.get("code") not in ("cooldown_active", "extractor_unavailable")
        ]
        if not attempted:
            return

        codes = {str(v.get("code")) for v in attempted}
        categories = {str(v.get("category")) for v in attempted}

        # Never cache if any provider failed transiently, rate-limited, or broke.
        if categories.intersection({"transient", "rate_limited", "provider_broken"}):
            return

        oembed_confirms_unavailable = oembed_status in (401, 403, 404)
        ttl: timedelta | None = None
        neg_category: str | None = None
        neg_code: str | None = None

        if "video_unavailable" in codes and oembed_confirms_unavailable:
            ttl = _NEG_TTL_VIDEO_PERMANENT
            neg_category = "video_permanent"
            neg_code = "video_unavailable"
        elif codes.intersection({"age_restricted", "region_restricted"}):
            ttl = _NEG_TTL_RESTRICTED
            neg_category = "restricted"
            neg_code = "age_restricted" if "age_restricted" in codes else "region_restricted"
        elif len(attempted) >= max(1, min(len(self._strategies), 2)) and codes.issubset(
            {"captions_unavailable", "language_unavailable"}
        ):
            ttl = _NEG_TTL_NO_CAPTIONS
            neg_category = "no_captions"
            neg_code = "captions_unavailable"
        elif len(attempted) >= max(1, min(len(self._strategies), 2)) and codes.issubset(
            {"transcript_empty", "invalid_quality"}
        ):
            ttl = _NEG_TTL_INVALID_QUALITY
            neg_category = "invalid_quality"
            neg_code = "invalid_quality"

        if ttl is None or neg_category is None or neg_code is None:
            return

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
        )
