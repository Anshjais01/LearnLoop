"""PostgreSQL/SQLite repository for shared public YouTube transcript cache."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from app.models.transcript_cache import YouTubeTranscriptCache
from app.services.transcripts.extraction.models import (
    ExtractedSegment,
    ExtractedVideo,
    TranscriptQuality,
)
from app.services.transcripts.provider import compute_transcript_hash

logger = logging.getLogger(__name__)


def _is_missing_table_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return (
        "youtube_transcript_cache" in text
        and (
            "no such table" in text
            or "does not exist" in text
            or "undefinedtable" in text
            or "undefined table" in text
        )
    )


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


class TranscriptCacheRepository:
    """Shared transcript cache repo with upsert and missing-table resilience."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory
        self._disabled = False
        self._missing_logged = False

    def _disable_if_missing(self, exc: Exception) -> bool:
        if _is_missing_table_error(exc):
            self._disabled = True
            if not self._missing_logged:
                logger.warning(
                    "youtube_transcript_cache table is missing; DB transcript cache disabled "
                    "for this process until Alembic migration 0004 is applied."
                )
                self._missing_logged = True
            return True
        return False

    def get(self, video_id: str, language: str) -> YouTubeTranscriptCache | None:
        if self._disabled:
            return None
        try:
            with self._factory() as db:
                row = db.scalar(
                    select(YouTubeTranscriptCache).where(
                        YouTubeTranscriptCache.youtube_video_id == video_id,
                        YouTubeTranscriptCache.language == language,
                    )
                )
                if row is not None:
                    db.expunge(row)
                return row
        except (OperationalError, ProgrammingError) as exc:
            if self._disable_if_missing(exc):
                return None
            logger.warning("Transcript cache read error for %s: %s", video_id, type(exc).__name__)
            return None

    def upsert_positive(
        self,
        video: ExtractedVideo,
        *,
        requested_language: str,
        quality: TranscriptQuality,
        provider_outcomes: dict[str, dict[str, object]],
        extractor_version: str = "1",
    ) -> None:
        if self._disabled:
            return
        status = "partial" if quality.classification == "incomplete" else "available"
        segments_json: list[dict[str, object]] = [
            {
                "text": s.text,
                "start_time": s.start_time,
                "duration": s.duration,
            }
            for s in video.transcript_segments
        ]
        values: dict[str, object] = {
            "status": status,
            "failure_category": None,
            "extraction_provider": video.extraction_provider,
            "transcript_language": video.language,
            "title": video.title[:300] if video.title else None,
            "author": video.author[:200] if video.author else None,
            "thumbnail_url": video.thumbnail_url[:1024] if video.thumbnail_url else None,
            "duration_seconds": video.duration_seconds,
            "chapters": list(video.chapters),
            "transcript_text": video.transcript_text,
            "segments": segments_json,
            "segment_count": len(segments_json),
            "word_count": quality.word_count,
            "content_hash": compute_transcript_hash(video.transcript_text),
            "quality": quality.to_dict(),
            "provider_outcomes": dict(provider_outcomes),
            "error_code": None,
            "extractor_version": extractor_version,
            "expires_at": None,
        }
        self._upsert_row(video.video_id, requested_language, values)

    def upsert_negative(
        self,
        video_id: str,
        *,
        requested_language: str,
        failure_category: str,
        error_code: str,
        expires_at: datetime,
        provider_outcomes: dict[str, dict[str, object]],
        title: str | None = None,
        author: str | None = None,
        thumbnail_url: str | None = None,
        extractor_version: str = "1",
        status: str = "unavailable",
    ) -> None:
        if self._disabled:
            return
        values: dict[str, object] = {
            "status": status[:16],
            "failure_category": failure_category[:32],
            "extraction_provider": None,
            "transcript_language": None,
            "title": title[:300] if title else None,
            "author": author[:200] if author else None,
            "thumbnail_url": thumbnail_url[:1024] if thumbnail_url else None,
            "duration_seconds": None,
            "chapters": [],
            "transcript_text": None,
            "segments": [],
            "segment_count": 0,
            "word_count": 0,
            "content_hash": None,
            "quality": {},
            "provider_outcomes": dict(provider_outcomes),
            "error_code": error_code[:64],
            "extractor_version": extractor_version,
            "expires_at": _as_utc(expires_at),
        }
        self._upsert_row(video_id, requested_language, values)

    def upsert_temporary_failure(
        self,
        video_id: str,
        *,
        requested_language: str,
        failure_category: str,
        error_code: str,
        expires_at: datetime,
        provider_outcomes: dict[str, dict[str, object]],
        title: str | None = None,
        author: str | None = None,
        thumbnail_url: str | None = None,
        extractor_version: str = "1",
    ) -> None:
        """Persist a short-TTL temporary failure row (status='temp_failed')."""
        self.upsert_negative(
            video_id,
            requested_language=requested_language,
            failure_category=failure_category,
            error_code=error_code,
            expires_at=expires_at,
            provider_outcomes=provider_outcomes,
            title=title,
            author=author,
            thumbnail_url=thumbnail_url,
            extractor_version=extractor_version,
            status="temp_failed",
        )

    def _upsert_row(self, video_id: str, language: str, values: dict[str, object]) -> None:
        try:
            with self._factory() as db:
                row = YouTubeTranscriptCache(
                    youtube_video_id=video_id,
                    language=language,
                    **values,
                )
                db.add(row)
                try:
                    db.commit()
                    return
                except IntegrityError:
                    db.rollback()
                existing = db.scalar(
                    select(YouTubeTranscriptCache).where(
                        YouTubeTranscriptCache.youtube_video_id == video_id,
                        YouTubeTranscriptCache.language == language,
                    )
                )
                if existing is not None:
                    for key, val in values.items():
                        setattr(existing, key, val)
                    existing.updated_at = datetime.now(UTC)
                    db.commit()
        except (OperationalError, ProgrammingError) as exc:
            if self._disable_if_missing(exc):
                return
            logger.warning("Transcript cache write error for %s: %s", video_id, type(exc).__name__)


def cache_row_to_extracted(row: YouTubeTranscriptCache) -> ExtractedVideo:
    """Rehydrate a positive cache row into an ExtractedVideo."""
    segments = [
        ExtractedSegment(
            text=str(s.get("text", "")),
            start_time=float(str(s.get("start_time", 0.0))),
            duration=float(str(s.get("duration", 0.0))),
        )
        for s in (row.segments or [])
        if isinstance(s, dict)
    ]
    q_raw = row.quality if isinstance(row.quality, dict) else {}
    classification = str(
        q_raw.get("classification") or ("incomplete" if row.status == "partial" else "valid")
    )
    if classification not in ("valid", "incomplete", "invalid"):
        classification = "valid"
    quality = TranscriptQuality(
        classification=classification,  # type: ignore[arg-type]
        word_count=int(str(q_raw.get("word_count") or row.word_count or 0)),
        segment_count=int(str(q_raw.get("segment_count") or row.segment_count or len(segments))),
        valid_timestamp_ratio=float(str(q_raw.get("valid_timestamp_ratio") or 1.0)),
        duplicate_ratio=float(str(q_raw.get("duplicate_ratio") or 0.0)),
        coverage_ratio=(
            float(str(q_raw["coverage_ratio"]))
            if q_raw.get("coverage_ratio") is not None
            else None
        ),
        max_gap_seconds=(
            float(str(q_raw["max_gap_seconds"]))
            if q_raw.get("max_gap_seconds") is not None
            else None
        ),
        words_per_minute=(
            float(str(q_raw["words_per_minute"]))
            if q_raw.get("words_per_minute") is not None
            else None
        ),
        reasons=(
            [str(r) for r in raw_reasons]
            if isinstance((raw_reasons := q_raw.get("reasons")), list)
            else []
        ),
    )
    return ExtractedVideo(
        video_id=row.youtube_video_id,
        title=row.title,
        author=row.author,
        thumbnail_url=row.thumbnail_url,
        duration_seconds=row.duration_seconds,
        transcript_text=row.transcript_text or "",
        transcript_segments=segments,
        chapters=list(row.chapters or []),
        extraction_provider=f"cache:{row.extraction_provider or 'unknown'}",
        language=row.transcript_language or row.language,
        transcript_available=True,
        quality=quality,
    )
