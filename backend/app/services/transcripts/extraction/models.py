"""Unified data models for multi-strategy YouTube transcript extraction."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from app.services.transcripts.provider import (
    TranscriptData,
    TranscriptSegment,
    compute_transcript_hash,
)

QualityClassification = Literal["valid", "incomplete", "invalid"]


class TranscriptStatus(StrEnum):
    """Canonical transcript extraction outcome status."""

    TRANSCRIPT_AVAILABLE = "TRANSCRIPT_AVAILABLE"
    CAPTIONS_DISABLED = "CAPTIONS_DISABLED"
    CAPTIONS_UNAVAILABLE = "CAPTIONS_UNAVAILABLE"
    VIDEO_UNAVAILABLE = "VIDEO_UNAVAILABLE"
    GEO_RESTRICTED = "GEO_RESTRICTED"
    BOT_CHECK = "BOT_CHECK"
    IP_BLOCKED = "IP_BLOCKED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    RATE_LIMITED = "RATE_LIMITED"
    NETWORK_ERROR = "NETWORK_ERROR"
    UNSUPPORTED_VIDEO = "UNSUPPORTED_VIDEO"


@dataclass(frozen=True, slots=True)
class ExtractedSegment:
    """Normalized caption segment using seconds."""

    text: str
    start_time: float
    duration: float


@dataclass(frozen=True, slots=True)
class VideoMetadataLite:
    """Lightweight metadata returned by YouTube oEmbed (never contains transcripts)."""

    video_id: str
    title: str | None = None
    author: str | None = None
    thumbnail_url: str | None = None


@dataclass(frozen=True, slots=True)
class TranscriptQuality:
    """Multi-signal quality assessment for an extracted transcript."""

    classification: QualityClassification
    word_count: int
    segment_count: int
    valid_timestamp_ratio: float
    duplicate_ratio: float
    coverage_ratio: float | None = None
    max_gap_seconds: float | None = None
    words_per_minute: float | None = None
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "classification": self.classification,
            "word_count": self.word_count,
            "segment_count": self.segment_count,
            "valid_timestamp_ratio": self.valid_timestamp_ratio,
            "duplicate_ratio": self.duplicate_ratio,
            "coverage_ratio": self.coverage_ratio,
            "max_gap_seconds": self.max_gap_seconds,
            "words_per_minute": self.words_per_minute,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True, slots=True)
class ExtractedVideo:
    """Unified output returned by every extraction provider."""

    video_id: str
    title: str | None
    author: str | None
    thumbnail_url: str | None
    duration_seconds: int | None
    transcript_text: str
    transcript_segments: list[ExtractedSegment]
    chapters: list[dict[str, object]]
    extraction_provider: str
    language: str
    transcript_available: bool
    quality: TranscriptQuality | None = None
    status: TranscriptStatus = TranscriptStatus.TRANSCRIPT_AVAILABLE

    def to_transcript_data(self) -> TranscriptData:
        """Convert to the app's canonical TranscriptData type."""
        segments = [
            TranscriptSegment(
                index=idx,
                text=seg.text,
                start_seconds=round(seg.start_time, 3),
                end_seconds=round(seg.start_time + max(0.0, seg.duration), 3),
            )
            for idx, seg in enumerate(self.transcript_segments)
        ]
        full_text = self.transcript_text or " ".join(s.text for s in segments)
        last_end = max((s.end_seconds for s in segments if s.end_seconds is not None), default=None)
        return TranscriptData(
            segments=segments,
            full_text=full_text,
            has_timestamps=bool(segments),
            language=self.language or "en",
            source="unofficial",
            transcript_hash=compute_transcript_hash(full_text),
            duration_seconds=float(self.duration_seconds)
            if self.duration_seconds and self.duration_seconds > 0
            else last_end,
        )
