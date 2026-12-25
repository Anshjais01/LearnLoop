"""Multi-signal transcript validation distinguishing valid, incomplete, and invalid."""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.services.transcripts.extraction.errors import ExtractionError
from app.services.transcripts.extraction.models import (
    ExtractedSegment,
    ExtractedVideo,
    TranscriptQuality,
)

_MAX_REASONABLE_TIMESTAMP_SECONDS = 24 * 3600  # 24 hours
_DURATION_SLACK_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class ValidationThresholds:
    """Configurable quality-signal thresholds (coverage < 0.5 alone never rejects)."""

    min_words: int = 30
    max_duplicate_ratio: float = 0.5
    min_valid_timestamp_ratio: float = 0.9
    partial_coverage: float = 0.5
    max_gap_seconds: float = 300.0
    max_gap_ratio: float = 0.2
    min_wpm: float = 20.0


def _is_valid_segment_time(
    seg: ExtractedSegment,
    duration_ceiling: float | None,
) -> bool:
    if not (math.isfinite(seg.start_time) and math.isfinite(seg.duration)):
        return False
    if seg.start_time < 0 or seg.duration < 0:
        return False
    if seg.start_time > _MAX_REASONABLE_TIMESTAMP_SECONDS:
        return False
    return not (
        duration_ceiling is not None and seg.start_time > duration_ceiling + _DURATION_SLACK_SECONDS
    )


def assess_transcript_quality(
    video: ExtractedVideo,
    *,
    known_duration_seconds: int | None = None,
    thresholds: ValidationThresholds | None = None,
) -> tuple[list[ExtractedSegment], TranscriptQuality]:
    """Compute multi-signal quality metrics and classify valid / incomplete / invalid."""
    cfg = thresholds or ValidationThresholds()
    invalid_reasons: list[str] = []
    incomplete_reasons: list[str] = []

    raw_duration = (
        known_duration_seconds
        if known_duration_seconds is not None and known_duration_seconds > 0
        else (
            video.duration_seconds
            if video.duration_seconds and video.duration_seconds > 0
            else None
        )
    )
    duration_float = float(raw_duration) if raw_duration is not None else None

    if not video.transcript_segments:
        return [], TranscriptQuality(
            classification="invalid",
            word_count=0,
            segment_count=0,
            valid_timestamp_ratio=0.0,
            duplicate_ratio=0.0,
            coverage_ratio=0.0 if duration_float else None,
            max_gap_seconds=None,
            words_per_minute=0.0 if duration_float else None,
            reasons=["no_segments"],
        )

    cleaned: list[ExtractedSegment] = []
    valid_ts_count = 0
    seen_texts: set[str] = set()
    dup_count = 0

    for seg in video.transcript_segments:
        text = " ".join((seg.text or "").split())
        if not text:
            continue
        is_valid_ts = _is_valid_segment_time(seg, duration_float)
        if is_valid_ts:
            valid_ts_count += 1
        norm_key = text.lower()
        if norm_key in seen_texts:
            dup_count += 1
        else:
            seen_texts.add(norm_key)
        cleaned.append(
            ExtractedSegment(
                text=text,
                start_time=round(seg.start_time, 3) if math.isfinite(seg.start_time) else 0.0,
                duration=round(max(0.0, seg.duration), 3) if math.isfinite(seg.duration) else 0.0,
            )
        )

    seg_count = len(cleaned)
    if seg_count == 0:
        return [], TranscriptQuality(
            classification="invalid",
            word_count=0,
            segment_count=0,
            valid_timestamp_ratio=0.0,
            duplicate_ratio=0.0,
            coverage_ratio=0.0 if duration_float else None,
            max_gap_seconds=None,
            words_per_minute=0.0 if duration_float else None,
            reasons=["empty_text"],
        )

    cleaned.sort(key=lambda s: s.start_time)

    full_text = " ".join(s.text for s in cleaned)
    word_count = len(full_text.split())
    valid_ts_ratio = round(valid_ts_count / seg_count, 4)
    duplicate_ratio = round(dup_count / seg_count, 4)

    first_start = cleaned[0].start_time
    last_end = max(s.start_time + s.duration for s in cleaned)

    max_gap: float | None = None
    if seg_count >= 2:
        gap_max = 0.0
        running_end = cleaned[0].start_time + cleaned[0].duration
        for seg in cleaned[1:]:
            gap = seg.start_time - running_end
            if gap > gap_max:
                gap_max = gap
            end_val = seg.start_time + seg.duration
            if end_val > running_end:
                running_end = end_val
        max_gap = round(gap_max, 3)

    coverage_ratio: float | None = None
    wpm: float | None = None
    if duration_float is not None and duration_float > 0:
        covered_span = max(0.0, min(last_end, duration_float) - max(0.0, first_start))
        coverage_ratio = round(covered_span / duration_float, 4)
        wpm = round(word_count / (duration_float / 60.0), 2)

    # Hard invalid checks (never triggered by coverage alone).
    if word_count < cfg.min_words:
        invalid_reasons.append(f"too_few_words:{word_count}<{cfg.min_words}")
    if duplicate_ratio > cfg.max_duplicate_ratio:
        invalid_reasons.append(
            f"high_duplicate_ratio:{duplicate_ratio:.2f}>{cfg.max_duplicate_ratio:.2f}"
        )
    if valid_ts_ratio < cfg.min_valid_timestamp_ratio:
        invalid_reasons.append(
            f"low_valid_timestamp_ratio:{valid_ts_ratio:.2f}<{cfg.min_valid_timestamp_ratio:.2f}"
        )

    if invalid_reasons:
        return cleaned, TranscriptQuality(
            classification="invalid",
            word_count=word_count,
            segment_count=seg_count,
            valid_timestamp_ratio=valid_ts_ratio,
            duplicate_ratio=duplicate_ratio,
            coverage_ratio=coverage_ratio,
            max_gap_seconds=max_gap,
            words_per_minute=wpm,
            reasons=invalid_reasons,
        )

    # Incomplete checks (accepted as signal, never rejected solely for coverage < 50%).
    if duration_float is not None and duration_float > 0:
        if coverage_ratio is not None and coverage_ratio < cfg.partial_coverage:
            incomplete_reasons.append(
                f"low_coverage:{coverage_ratio:.2f}<{cfg.partial_coverage:.2f}"
            )
        gap_limit = max(cfg.max_gap_seconds, duration_float * cfg.max_gap_ratio)
        if max_gap is not None and max_gap > gap_limit:
            incomplete_reasons.append(f"large_gap:{max_gap:.0f}s>{gap_limit:.0f}s")
        if wpm is not None and wpm < cfg.min_wpm:
            incomplete_reasons.append(f"low_wpm:{wpm:.1f}<{cfg.min_wpm:.1f}")

    if incomplete_reasons:
        return cleaned, TranscriptQuality(
            classification="incomplete",
            word_count=word_count,
            segment_count=seg_count,
            valid_timestamp_ratio=valid_ts_ratio,
            duplicate_ratio=duplicate_ratio,
            coverage_ratio=coverage_ratio,
            max_gap_seconds=max_gap,
            words_per_minute=wpm,
            reasons=incomplete_reasons,
        )

    return cleaned, TranscriptQuality(
        classification="valid",
        word_count=word_count,
        segment_count=seg_count,
        valid_timestamp_ratio=valid_ts_ratio,
        duplicate_ratio=duplicate_ratio,
        coverage_ratio=coverage_ratio,
        max_gap_seconds=max_gap,
        words_per_minute=wpm,
        reasons=[],
    )


def validate_extracted(
    video: ExtractedVideo,
    *,
    expected_video_id: str | None = None,
    known_duration_seconds: int | None = None,
    thresholds: ValidationThresholds | None = None,
) -> tuple[ExtractedVideo, TranscriptQuality]:
    """Validate an ExtractedVideo; raise ExtractionError only for invalid results."""
    if expected_video_id and video.video_id != expected_video_id:
        raise ExtractionError(
            "malformed_response",
            f"Extractor returned mismatched video_id (expected {expected_video_id}).",
            retryable=False,
            permanent=False,
            category="provider_broken",
        )

    cleaned, quality = assess_transcript_quality(
        video,
        known_duration_seconds=known_duration_seconds,
        thresholds=thresholds,
    )
    if quality.classification == "invalid":
        code = "transcript_empty" if quality.segment_count == 0 else "invalid_quality"
        raise ExtractionError(
            code,
            f"Transcript rejected by quality checks: {', '.join(quality.reasons)}",
            retryable=False,
            permanent=True,
            category="invalid_quality",
        )

    full_text = " ".join(s.text for s in cleaned)
    updated = ExtractedVideo(
        video_id=video.video_id,
        title=video.title,
        author=video.author,
        thumbnail_url=video.thumbnail_url,
        duration_seconds=video.duration_seconds,
        transcript_text=full_text,
        transcript_segments=cleaned,
        chapters=list(video.chapters),
        extraction_provider=video.extraction_provider,
        language=video.language,
        transcript_available=True,
        quality=quality,
    )
    return updated, quality
