"""Versioned prompt builders and deterministic pipeline cache keys."""

from __future__ import annotations

import hashlib
import json

from app.services.pipeline.types import (
    ChunkOutline,
    ReconciledOutline,
    ValidatedTopic,
    ValidationIssue,
)
from app.services.youtube.url_parser import VideoChapter

PROMPT_VERSION = "v1.1.0"

SYSTEM_COURSE_ARCHITECT = (
    "You are an expert curriculum designer for Kramet Learn. Extract accurate, "
    "well-structured topics, subtopics, study notes, and comprehension checks "
    "strictly grounded in the provided lecture transcript. Never invent facts, "
    "quotes, or timestamps that do not appear in the transcript."
)


def compute_cache_key(
    video_id: str,
    transcript_hash: str,
    prompt_version: str,
    model: str,
) -> str:
    """Deterministic cache key over (video_id, transcript_hash, prompt_version, model)."""
    payload = (
        f"{video_id.strip()}|{transcript_hash.strip()}|{prompt_version.strip()}|{model.strip()}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_outline_prompt(
    *,
    title: str,
    chunk_index: int,
    total_chunks: int,
    chunk_text: str,
    has_timestamps: bool,
) -> str:
    ts_rule = (
        "Provide exact integer start_seconds and end_seconds copied directly from the seconds "
        "value after '|' in each [H:MM:SS | 36915s] marker "
        "(NEVER concatenate clock digits like 101515 or 114345)."
        if has_timestamps
        else "This transcript has NO timestamps. Set start_seconds and end_seconds to null."
    )
    return (
        f"Video title: {title}\n"
        f"Chunk {chunk_index + 1} of {total_chunks}\n\n"
        f"Identify every coherent topic and subtopic taught in this chunk. {ts_rule}\n"
        "List prerequisites only when a topic depends on an earlier topic title.\n\n"
        "TRANSCRIPT CHUNK:\n"
        f"{chunk_text}"
    )


def build_reconcile_prompt(
    *,
    title: str,
    chunk_outlines: list[ChunkOutline],
    has_timestamps: bool,
    video_duration_seconds: float | None,
    chapters: list[VideoChapter] | None = None,
) -> str:
    serialized_chunks = json.dumps(
        [c.model_dump() for c in chunk_outlines],
        ensure_ascii=False,
    )
    chapter_block = ""
    if chapters:
        chapter_lines = [f"- {c.start_seconds}s: {c.title}" for c in chapters]
        chapter_block = (
            "\nCreator chapters (hints only, verify against chunk topics):\n"
            + "\n".join(chapter_lines)
        )

    coverage_rule = (
        f"Topics must be monotonically ordered, non-overlapping, and cover 0 to "
        f"{round(video_duration_seconds)}s."
        if has_timestamps and video_duration_seconds is not None
        else (
            "Topics must be monotonically ordered and non-overlapping."
            if has_timestamps
            else "No timestamps exist: keep start_seconds and end_seconds as null."
        )
    )
    if has_timestamps and chunk_outlines:
        first_chunk_start = min(
            (
                t.start_seconds
                for c in chunk_outlines
                for t in c.topics
                if t.start_seconds is not None
            ),
            default=None,
        )
        if first_chunk_start is not None and first_chunk_start > 60:
            coverage_rule = (
                f"Topics must be monotonically ordered, non-overlapping, and cover ONLY the "
                f"provided transcript range from {round(first_chunk_start)}s to "
                f"{round(video_duration_seconds)}s (do NOT add topics before "
                f"{round(first_chunk_start)}s)."
                if video_duration_seconds is not None
                else (
                    f"Topics must be monotonically ordered, non-overlapping, and start at "
                    f"{round(first_chunk_start)}s."
                )
            )
    conciseness_rule = (
        "For long lectures (multiple hours), group closely related short sub-steps into cohesive "
        "lesson topics (typically 10-35 minutes each) with concise 1-sentence summaries so the "
        "outline stays focused, well-structured, and easy to study."
    )
    return (
        f"Video title: {title}\n"
        "Merge overlapping chunk outlines into one clean, deduplicated course outline.\n"
        f"{coverage_rule}\n"
        f"{conciseness_rule}\n"
        "Ensure prerequisite references match exact earlier topic titles.\n"
        f"{chapter_block}\n\n"
        "CHUNK OUTLINES JSON:\n"
        f"{serialized_chunks}"
    )


def build_repair_prompt(
    *,
    title: str,
    outline: ReconciledOutline,
    issues: list[ValidationIssue],
    video_duration_seconds: float | None,
) -> str:
    issue_lines = "\n".join(f"- [{i.severity.upper()}] {i.code}: {i.message}" for i in issues)
    duration_note = (
        f"Total duration is {round(video_duration_seconds)} seconds."
        if video_duration_seconds is not None
        else ""
    )
    return (
        f"Video title: {title}\n"
        f"Repair the course outline to fix every validation error listed below. {duration_note}\n"
        "Keep topic titles and content faithful to the original outline.\n\n"
        f"VALIDATION ISSUES:\n{issue_lines}\n\n"
        "CURRENT OUTLINE JSON:\n"
        f"{outline.model_dump_json()}"
    )


def build_notes_prompt(
    *,
    title: str,
    topic: ValidatedTopic,
    transcript_slice: str,
    has_timestamps: bool,
    course_summary: str | None = None,
    topic_outline: list[str] | None = None,
    completed_lessons: list[str] | None = None,
) -> str:
    ts_rule = (
        "Include accurate integer timestamp_seconds copied from the seconds after '|' in the "
        "[H:MM:SS | 36915s] markers (NEVER concatenate clock digits)."
        if has_timestamps
        else "Set timestamp_seconds to null (no timestamps available)."
    )
    context_lines: list[str] = [f"Course: {title}"]
    if course_summary:
        context_lines.append(f"Course summary: {course_summary}")
    if topic_outline:
        context_lines.append("Full topic outline: " + " | ".join(topic_outline))
    if completed_lessons:
        context_lines.append(
            "Already completed lessons (maintain consistent terminology; do NOT repeat them): "
            + ", ".join(completed_lessons)
        )
    context_lines.append(f"Current lesson topic: {topic.title}")
    context_lines.append(f"Summary hint: {topic.summary}")
    header = "\n".join(context_lines)
    return (
        f"{header}\n\n"
        "Write crisp, scannable study notes grounded ONLY in the transcript below. "
        f"{ts_rule}\n\n"
        "TRANSCRIPT SLICE:\n"
        f"{transcript_slice}"
    )


def build_quiz_prompt(
    *,
    title: str,
    topic: ValidatedTopic,
    transcript_slice: str,
    has_timestamps: bool,
    question_count: int = 3,
    course_summary: str | None = None,
    topic_outline: list[str] | None = None,
    completed_lessons: list[str] | None = None,
) -> str:
    ts_rule = (
        "Set evidence_timestamp to the exact integer seconds after '|' in the "
        "[H:MM:SS | 36915s] marker of the verbatim quote (NEVER concatenate clock digits)."
        if has_timestamps
        else "Set evidence_timestamp to null (no timestamps available)."
    )
    context_lines: list[str] = [f"Course: {title}"]
    if course_summary:
        context_lines.append(f"Course summary: {course_summary}")
    if topic_outline:
        context_lines.append("Full topic outline: " + " | ".join(topic_outline))
    if completed_lessons:
        context_lines.append("Already completed lessons: " + ", ".join(completed_lessons))
    context_lines.append(f"Lesson topic: {topic.title}")
    header = "\n".join(context_lines)
    return (
        f"{header}\n\n"
        f"Create {question_count} multiple-choice comprehension questions testing key concepts "
        "actually taught in the transcript below.\n"
        "Each question MUST include a verbatim `evidence_quote` copied word-for-word from the "
        f"transcript. {ts_rule}\n\n"
        "TRANSCRIPT SLICE:\n"
        f"{transcript_slice}"
    )
