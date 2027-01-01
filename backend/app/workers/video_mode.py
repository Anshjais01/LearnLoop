"""Native Gemini YouTube video-understanding workflow helpers for job_worker."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.valkey import ValkeyCoordinator
from app.models.course import Course, Transcript, Video
from app.models.curriculum import Lesson, Subtopic, Topic
from app.models.enums import (
    CourseStatus,
    JobStage,
    QuestionType,
    QuizDifficulty,
    ScheduleDayStatus,
    ScheduleItemType,
    ScheduleStatus,
    TranscriptSource,
)
from app.models.learning import Note, Quiz, QuizQuestion
from app.models.schedule import ProcessingJob, ScheduleDay, ScheduleDayItem, StudySchedule
from app.repositories.course import (
    CourseRepository,
    TranscriptRepository,
    VideoRepository,
)
from app.repositories.curriculum import LessonRepository, SubtopicRepository, TopicRepository
from app.repositories.schedule import StudyScheduleRepository
from app.services.llm.gemini import GEMINI_MAX_VIDEO_OFFSET_SECONDS, GeminiLLMProvider
from app.services.llm.provider import LLMError, LLMProvider, LLMProviderError
from app.services.pipeline.runner import PipelineRunner
from app.services.pipeline.types import PipelineCheckpoint, PipelineResult
from app.services.pipeline.video_runner import (
    VideoAnalysisInput,
    VideoAnalysisRunner,
    VideoCapableLLM,
)
from app.services.scheduler.dp_scheduler import schedule_topics
from app.services.scheduler.types import ScheduleConfig, SubtopicSpec, TopicSpec
from app.services.transcripts.extraction import (
    ExtractionError,
    ExtractionStrategy,
    NodeExtractorRunner,
    OEmbedClient,
    PythonTranscriptApiStrategy,
    TranscriptCacheRepository,
    TranscriptExtractionService,
    ValidationThresholds,
    YoutubeiJsStrategy,
    YoutubeTranscriptStrategy,
    format_user_facing_extraction_error,
)
from app.services.transcripts.fallback import (
    FALLBACK_ELIGIBLE_CODES,
    AudioTranscriber,
    attempt_video_content_fallback,
    slice_transcript_from_start,
)
from app.services.transcripts.provider import (
    TranscriptData,
    TranscriptError,
    TranscriptProvider,
    TranscriptSegment,
)
from app.services.youtube.client import YouTubeError
from app.services.youtube.url_parser import VideoChapter

logger = logging.getLogger(__name__)

_STAGE_TO_JOB_STAGE: dict[str, JobStage] = {
    "fetching_metadata": JobStage.FETCHING_METADATA,
    "fetching_transcript": JobStage.FETCHING_TRANSCRIPT,
    "segmenting": JobStage.SEGMENTING,
    "outlining": JobStage.OUTLINING,
    "reconciling": JobStage.RECONCILING,
    "validating": JobStage.VALIDATING,
    "generating_notes": JobStage.GENERATING_NOTES,
    "generating_quizzes": JobStage.GENERATING_QUIZZES,
    "scheduling": JobStage.SCHEDULING,
    "completed": JobStage.COMPLETED,
}


def build_video_chapters(video: Video) -> list[VideoChapter]:
    chapters: list[VideoChapter] = []
    for idx, item in enumerate(video.chapters or []):
        start = item.get("start_seconds")
        title = item.get("title")
        if start is None or not title:
            continue
        end_val = item.get("end_seconds")
        chapters.append(
            VideoChapter(
                index=idx,
                title=str(title),
                start_seconds=int(float(str(start))),
                end_seconds=int(float(str(end_val))) if end_val is not None else None,
            )
        )
    return chapters


def persist_course_results(
    db: Session,
    *,
    user_id: UUID,
    course: Course,
    video_results: list[tuple[Video, PipelineResult]],
    daily_target_minutes: int,
    study_weekdays: list[int] | None = None,
) -> None:
    """Persist one or more videos' PipelineResults and schedule the full course."""
    topic_repo = TopicRepository(db)
    subtopic_repo = SubtopicRepository(db)
    lesson_repo = LessonRepository(db)
    schedule_repo = StudyScheduleRepository(db)

    for old_topic in topic_repo.list_for_course(user_id, course.id):
        db.delete(old_topic)
    db.flush()

    global_idx = 0
    topic_specs: list[TopicSpec] = []
    raw_prereqs_by_topic_id: dict[UUID, list[str]] = {}
    local_to_db_by_video: list[tuple[UUID, dict[str, UUID]]] = []

    for video, result in video_results:
        local_topic_map: dict[str, Topic] = {}
        local_lesson_map: dict[str, Lesson] = {}
        local_to_db: dict[str, UUID] = {}

        fallback_duration = max(float(video.duration_seconds or 600), 60.0)
        num_topics = max(len(result.validation.topics), 1)
        slice_len = fallback_duration / num_topics

        for v_idx, v_topic in enumerate(result.validation.topics):
            t_start = (
                float(v_topic.start_seconds)
                if v_topic.start_seconds is not None
                else v_idx * slice_len
            )
            raw_end = (
                float(v_topic.end_seconds)
                if v_topic.end_seconds is not None
                else (v_idx + 1) * slice_len
            )
            t_end = max(raw_end, t_start + 1.0)
            topic_row = topic_repo.add(
                Topic(
                    user_id=user_id,
                    course_id=course.id,
                    video_id=video.id,
                    title=v_topic.title[:240],
                    summary=v_topic.summary or None,
                    order_index=global_idx,
                    start_seconds=t_start,
                    end_seconds=t_end,
                    duration_seconds=t_end - t_start,
                    prerequisite_topic_ids=[],
                    prompt_version=result.prompt_version,
                )
            )
            local_topic_map[v_topic.id] = topic_row
            local_to_db[v_topic.id] = topic_row.id
            raw_prereqs_by_topic_id[topic_row.id] = list(v_topic.prerequisite_ids)

            sub_specs: list[SubtopicSpec] = []
            sub_slice = (t_end - t_start) / max(len(v_topic.subtopics), 1)
            for s_idx, v_sub in enumerate(v_topic.subtopics):
                s_start = (
                    float(v_sub.start_seconds)
                    if v_sub.start_seconds is not None
                    else t_start + s_idx * sub_slice
                )
                s_raw_end = (
                    float(v_sub.end_seconds)
                    if v_sub.end_seconds is not None
                    else t_start + (s_idx + 1) * sub_slice
                )
                s_end = max(s_raw_end, s_start + 1.0)
                sub_row = subtopic_repo.add(
                    Subtopic(
                        user_id=user_id,
                        course_id=course.id,
                        topic_id=topic_row.id,
                        video_id=video.id,
                        title=v_sub.title[:240],
                        summary=v_sub.summary or None,
                        order_index=s_idx,
                        start_seconds=s_start,
                        end_seconds=s_end,
                        duration_seconds=s_end - s_start,
                    )
                )
                sub_specs.append(
                    SubtopicSpec(
                        id=str(sub_row.id),
                        title=sub_row.title,
                        start_seconds=round(s_start),
                        end_seconds=max(round(s_end), round(s_start) + 1),
                    )
                )

            lesson_row = lesson_repo.add(
                Lesson(
                    user_id=user_id,
                    course_id=course.id,
                    video_id=video.id,
                    topic_id=topic_row.id,
                    title=topic_row.title,
                    order_index=global_idx,
                    start_seconds=t_start,
                    end_seconds=t_end,
                    duration_seconds=t_end - t_start,
                )
            )
            local_lesson_map[v_topic.id] = lesson_row
            topic_specs.append(
                TopicSpec(
                    id=str(topic_row.id),
                    title=topic_row.title,
                    order_index=global_idx,
                    start_seconds=round(t_start),
                    end_seconds=max(round(t_end), round(t_start) + 1),
                    subtopics=sub_specs,
                    prerequisite_ids=[],
                    lesson_id=str(lesson_row.id),
                )
            )
            global_idx += 1

        local_to_db_by_video.append((video.id, local_to_db))

        for note_data in result.notes:
            target_topic = local_topic_map.get(note_data.topic_id)
            target_lesson = local_lesson_map.get(note_data.topic_id)
            if target_topic is None:
                continue
            lines = [note_data.summary]
            if note_data.key_points:
                lines.append(
                    "\n### Key Points\n" + "\n".join(f"- {pt}" for pt in note_data.key_points)
                )
            if note_data.recap:
                lines.append(f"\n### Recap\n{note_data.recap}")
            key_terms = [kt.term for kt in note_data.key_terms]
            target_topic.key_terms = key_terms
            db.add(
                Note(
                    user_id=user_id,
                    course_id=course.id,
                    video_id=video.id,
                    topic_id=target_topic.id,
                    lesson_id=target_lesson.id if target_lesson else None,
                    title=note_data.title[:240],
                    content_markdown="\n".join(lines),
                    key_terms=key_terms,
                    timestamp_seconds=target_topic.start_seconds,
                    is_ai_generated=True,
                )
            )

        for quiz_data in result.quizzes:
            target_topic = local_topic_map.get(quiz_data.topic_id)
            target_lesson = local_lesson_map.get(quiz_data.topic_id)
            if target_topic is None or not quiz_data.questions:
                continue
            verified_questions = [q for q in quiz_data.questions if q.verified]
            dropped_count = len(quiz_data.questions) - len(verified_questions)
            if dropped_count > 0:
                logger.warning(
                    "Course %s topic %s: dropped %d/%d unverified quiz questions "
                    "during persistence.",
                    course.id,
                    target_topic.title,
                    dropped_count,
                    len(quiz_data.questions),
                )
            if not verified_questions:
                continue
            quiz_row = Quiz(
                user_id=user_id,
                course_id=course.id,
                topic_id=target_topic.id,
                lesson_id=target_lesson.id if target_lesson else None,
                title=f"{target_topic.title} Quiz"[:240],
                difficulty=QuizDifficulty.MEDIUM,
                is_ai_generated=True,
                prompt_version=result.prompt_version,
            )
            db.add(quiz_row)
            db.flush()
            for q_idx, q in enumerate(verified_questions):
                correct_answer = (
                    q.options[q.correct_index] if 0 <= q.correct_index < len(q.options) else ""
                )
                db.add(
                    QuizQuestion(
                        user_id=user_id,
                        quiz_id=quiz_row.id,
                        order_index=q_idx,
                        question_type=QuestionType.MULTIPLE_CHOICE,
                        prompt=q.question,
                        options=list(q.options),
                        correct_answer=correct_answer,
                        explanation=q.explanation,
                        evidence_quote=q.evidence_quote or None,
                        evidence_timestamp_seconds=(
                            q.evidence_timestamp
                            if q.evidence_timestamp is not None and q.evidence_timestamp >= 0
                            else None
                        ),
                    )
                )

    # Resolve local prerequisite IDs -> real DB Topic UUID strings per video.
    prereq_map_by_db_id: dict[str, list[str]] = {}
    for _, local_to_db in local_to_db_by_video:
        for _local_id, db_id in local_to_db.items():
            resolved = [
                str(local_to_db[p])
                for p in raw_prereqs_by_topic_id.get(db_id, [])
                if p in local_to_db and local_to_db[p] != db_id
            ]
            if resolved:
                topic_obj = topic_repo.get_by_id(user_id, db_id)
                if topic_obj is not None:
                    topic_obj.prerequisite_topic_ids = resolved
                prereq_map_by_db_id[str(db_id)] = resolved

    resolved_specs = [
        TopicSpec(
            id=sp.id,
            title=sp.title,
            order_index=sp.order_index,
            start_seconds=sp.start_seconds,
            end_seconds=sp.end_seconds,
            subtopics=sp.subtopics,
            prerequisite_ids=prereq_map_by_db_id.get(sp.id, []),
            lesson_id=sp.lesson_id,
        )
        for sp in topic_specs
    ]

    if resolved_specs:
        existing_schedules = schedule_repo.list_for_course(user_id, course.id)
        next_version = max((s.version for s in existing_schedules), default=0) + 1
        for prev in existing_schedules:
            if prev.status == ScheduleStatus.ACTIVE:
                prev.status = ScheduleStatus.SUPERSEDED
        weekdays_set = frozenset(int(d) for d in study_weekdays) if study_weekdays else None
        plan = schedule_topics(
            resolved_specs,
            ScheduleConfig(target_minutes=daily_target_minutes, study_weekdays=weekdays_set),
        )
        sched = StudySchedule(
            user_id=user_id,
            course_id=course.id,
            version=next_version,
            status=ScheduleStatus.ACTIVE,
            target_daily_minutes=daily_target_minutes,
            tolerance_pct=35,
            total_days=len(plan.days),
            total_duration_seconds=float(plan.total_seconds),
        )
        db.add(sched)
        db.flush()
        for day in plan.days:
            day_row = ScheduleDay(
                user_id=user_id,
                schedule_id=sched.id,
                day_number=day.day_number,
                scheduled_date=day.study_date,
                title=f"Day {day.day_number}",
                total_duration_seconds=float(day.total_seconds),
                is_overflow=day.overflow_seconds > 0,
                overflow_seconds=float(day.overflow_seconds),
                reason_code=",".join(day.reason_codes) if day.reason_codes else None,
                explanation=day.explanation,
                status=ScheduleDayStatus.PENDING,
            )
            db.add(day_row)
            db.flush()
            for item_idx, item in enumerate(day.items):
                db.add(
                    ScheduleDayItem(
                        user_id=user_id,
                        schedule_day_id=day_row.id,
                        topic_id=UUID(item.topic_id),
                        lesson_id=UUID(item.lesson_id) if item.lesson_id else None,
                        item_type=(
                            ScheduleItemType.SUBTOPIC_PART
                            if item.part_index is not None
                            else ScheduleItemType.TOPIC
                        ),
                        title=item.display_title[:240],
                        part_label=(
                            f"Part {item.part_index} of {item.part_total}"
                            if item.part_index and item.part_total
                            else None
                        ),
                        order_index=item_idx,
                        start_seconds=float(item.start_seconds),
                        end_seconds=float(item.end_seconds),
                        duration_seconds=float(item.duration_seconds),
                    )
                )

    course.status = CourseStatus.READY
    course.error_message = None


def resolve_video_llm(llm_factory: Callable[[], LLMProvider] | None) -> VideoCapableLLM:
    """Ensure active provider supports native Gemini YouTube video understanding."""
    if llm_factory is not None:
        candidate = llm_factory()
        if not hasattr(candidate, "generate_structured_from_video"):
            raise LLMError(
                "Configured LLM provider does not support native YouTube video analysis. "
                "Set LLM_PROVIDER=gemini with a valid GEMINI_API_KEY, or upload a transcript."
            )
        return candidate

    settings = get_settings()
    if not settings.platform_api_keys_enabled:
        err = LLMError(
            "No user LLM API key is configured for this job. "
            "Configure and validate your own LLM provider key in API Provider Settings."
        )
        err.code = "byok_llm_required"
        err.http_status = 403
        raise err
    if settings.llm_provider != "gemini":
        err = LLMError(
            f"Native transcript-free YouTube video analysis requires LLM_PROVIDER=gemini "
            f"(current: {settings.llm_provider}). Set LLM_PROVIDER=gemini with GEMINI_API_KEY, "
            "or upload an SRT/VTT transcript."
        )
        err.code = "llm_video_provider_required"
        err.http_status = 503
        raise err
    if not settings.gemini_api_key or not settings.gemini_api_key.strip():
        err = LLMError(
            "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY to analyze YouTube videos "
            "automatically without uploading a transcript."
        )
        err.code = "llm_api_key_missing"
        err.http_status = 503
        raise err
    return GeminiLLMProvider(api_key=settings.gemini_api_key, model=settings.gemini_model)


def _llm_supports_video(llm: object) -> bool:
    """Detect real video capability (FallbackBYOKLLMProvider always defines the method)."""
    return bool(getattr(llm, "supports_video_url", hasattr(llm, "generate_structured_from_video")))


_DEFAULT_COORDINATORS: dict[str, ValkeyCoordinator] = {}


def get_shared_coordinator(redis_url: str | None) -> ValkeyCoordinator:
    """Return a per-URL shared coordinator so offline in-process cooldowns persist across jobs."""
    key = (redis_url or "").strip()
    coord = _DEFAULT_COORDINATORS.get(key)
    if coord is None:
        coord = ValkeyCoordinator(key or None)
        _DEFAULT_COORDINATORS[key] = coord
    return coord


_get_shared_coordinator = get_shared_coordinator


def build_default_transcript_extractor(
    factory: sessionmaker[Session],
    settings: Settings | None = None,
    *,
    coordinator: ValkeyCoordinator | None = None,
) -> TranscriptExtractionService | None:
    """Return configured transcript-first extractor, or None when unofficial flag is off."""
    cfg = settings or get_settings()
    if not cfg.enable_unofficial_transcripts:
        return None
    coord = coordinator or _get_shared_coordinator(cfg.redis_url)
    strategies: list[ExtractionStrategy] = []
    if cfg.enable_node_transcript_extractor:
        runner = NodeExtractorRunner(
            node_binary=cfg.node_binary,
            extractor_dir=cfg.transcript_extractor_dir,
            timeout_seconds=cfg.transcript_extractor_timeout_seconds,
            max_concurrency=cfg.transcript_max_concurrency,
        )
        strategies.append(YoutubeiJsStrategy(runner))
        strategies.append(YoutubeTranscriptStrategy(runner))
    if cfg.enable_python_transcript_extractor:
        strategies.append(
            PythonTranscriptApiStrategy(
                timeout_seconds=cfg.transcript_python_timeout_seconds,
                max_concurrency=cfg.transcript_max_concurrency,
            )
        )
    if not strategies:
        return None
    thresholds = ValidationThresholds(
        min_words=cfg.transcript_min_words,
        max_duplicate_ratio=cfg.transcript_max_duplicate_ratio,
        min_valid_timestamp_ratio=cfg.transcript_min_valid_timestamp_ratio,
        partial_coverage=cfg.transcript_partial_coverage,
        max_gap_seconds=cfg.transcript_max_gap_seconds,
        min_wpm=cfg.transcript_min_wpm,
    )
    provider_timeout = (
        cfg.transcript_extractor_timeout_seconds
        if cfg.enable_node_transcript_extractor
        else cfg.transcript_python_timeout_seconds
    )
    return TranscriptExtractionService(
        strategies=strategies,
        cache_repo=TranscriptCacheRepository(factory),
        oembed_client=OEmbedClient(),
        coordinator=coord,
        thresholds=thresholds,
        provider_timeout_seconds=provider_timeout,
    )


def _transcript_row_to_data(row: Transcript) -> TranscriptData:
    segments = [
        TranscriptSegment(
            index=idx,
            text=str(seg.get("text", "")),
            start_seconds=float(str(seg["start_seconds"]))
            if seg.get("start_seconds") is not None
            else None,
            end_seconds=float(str(seg["end_seconds"]))
            if seg.get("end_seconds") is not None
            else None,
        )
        for idx, seg in enumerate(row.segments or [])
    ]
    last_end = max((s.end_seconds for s in segments if s.end_seconds is not None), default=None)
    return TranscriptData(
        segments=segments,
        full_text=row.raw_text,
        has_timestamps=row.has_timestamps,
        language=row.language,
        source=row.source.value,
        transcript_hash=row.content_hash,
        duration_seconds=last_end,
    )


def _persist_fallback_transcript(
    factory: sessionmaker[Session],
    *,
    user_id: UUID,
    video_id: UUID,
    transcript: TranscriptData,
) -> None:
    with factory() as tx_db:
        repo = TranscriptRepository(tx_db)
        existing = repo.get_by_video_and_hash(user_id, video_id, transcript.transcript_hash)
        if existing is not None:
            return
        repo.add(
            Transcript(
                user_id=user_id,
                video_id=video_id,
                source=TranscriptSource.UNOFFICIAL,
                language=transcript.language,
                has_timestamps=transcript.has_timestamps,
                content_hash=transcript.transcript_hash,
                raw_text=transcript.full_text,
                segments=[
                    {
                        "index": s.index,
                        "text": s.text,
                        "start_seconds": s.start_seconds,
                        "end_seconds": s.end_seconds,
                    }
                    for s in transcript.segments
                ],
                word_count=len(transcript.full_text.split()),
            )
        )
        try:
            tx_db.commit()
        except IntegrityError:
            tx_db.rollback()
            logger.info(
                "Concurrent transcript insert ignored (video=%s, user=%s).",
                video_id,
                user_id,
            )


async def _run_transcript_pipeline(
    *,
    llm: object,
    v_input: VideoAnalysisInput,
    transcript: TranscriptData,
    analysis_mode: str,
    persist_state: Callable[[str, int, str], None],
    base_pct: int,
    span_pct: int,
    saved_checkpoint: PipelineCheckpoint | None = None,
    on_checkpoint: Callable[[PipelineCheckpoint], None] | None = None,
    course_id: str | None = None,
    job_id: str | None = None,
) -> PipelineResult:
    def _on_tx_stage(
        tx_cp: PipelineCheckpoint,
        *,
        _base: int = base_pct,
        _span: int = span_pct,
        _title: str = v_input.title,
        _mode: str = analysis_mode,
    ) -> None:
        if on_checkpoint is not None:
            on_checkpoint(tx_cp)
        provider_label = tx_cp.active_provider or getattr(llm, "last_provider_used", None) or "ai"
        stage_label = tx_cp.current_stage.replace("_", " ")
        unit_detail = ""
        if tx_cp.current_stage in ("generating_notes", "generating_quizzes"):
            unit_detail = (
                f" (Topic {tx_cp.current_topic_index + 1}, "
                f"Lesson {tx_cp.current_lesson_index + 1})"
            )
        persist_state(
            tx_cp.current_stage,
            _base + int(0.5 * _span),
            f"Generating '{_title}' with {provider_label}: {stage_label}{unit_detail}",
        )

    relevant_chapters = (
        [
            ch
            for ch in v_input.chapters
            if ch.start_seconds >= v_input.start_time_seconds - 60
        ]
        if v_input.start_time_seconds > 0
        else v_input.chapters
    )
    tx_runner = PipelineRunner(llm, on_stage_complete=_on_tx_stage)  # type: ignore[arg-type]
    tx_res = await tx_runner.run(
        video_id=v_input.video_id,
        title=v_input.title,
        transcript=transcript,
        video_duration_seconds=(
            float(v_input.duration_seconds) if v_input.duration_seconds > 0 else None
        ),
        chapters=relevant_chapters or None,
        checkpoint=saved_checkpoint,
        course_id=course_id,
        job_id=job_id,
    )
    return tx_res.model_copy(update={"analysis_mode": analysis_mode})


def _validate_start_time(video_start: int, duration_seconds: int | None) -> None:
    """Reject negative start_time_seconds; enforce upper bound only when duration is known."""
    if video_start < 0:
        err = LLMError("Selected starting point cannot be negative.")
        err.code = "invalid_start_time"
        err.http_status = 422
        raise err
    if duration_seconds is not None and duration_seconds > 0 and video_start >= duration_seconds:
        err = LLMError(
            f"Selected starting point ({video_start}s) must be shorter than "
            f"video duration ({duration_seconds}s)."
        )
        err.code = "invalid_start_time"
        err.http_status = 422
        raise err


def _resolve_overall_analysis_mode(modes: set[str]) -> str:
    if not modes:
        return "gemini_video"
    if len(modes) == 1:
        return next(iter(modes))
    return "mixed"


async def run_gemini_video_course(
    *,
    factory: sessionmaker[Session],
    job_id: UUID,
    user_id: UUID,
    course_id: UUID,
    video_ids: list[UUID],
    initial_checkpoint: dict[str, Any],
    daily_target_minutes: int,
    study_weekdays: list[int] | None,
    llm: VideoCapableLLM,
    start_time_seconds: int = 0,
    inter_video_delay_seconds: float = 0.0,
    transcript_provider: TranscriptProvider | None = None,
    transcript_extractor: TranscriptExtractionService | None = None,
    audio_transcriber: AudioTranscriber | None = None,
    youtube_client: Any | None = None,
    user_gemini_api_key: str | None = None,
    coordinator: ValkeyCoordinator | None = None,
) -> list[tuple[UUID, PipelineResult]]:
    """Analyze every video in playlist order (transcript-first, Gemini video fallback)."""
    settings = get_settings()
    coord = coordinator or _get_shared_coordinator(settings.redis_url)
    state: dict[str, Any] = dict(initial_checkpoint)
    state["daily_target_minutes"] = daily_target_minutes
    state["study_weekdays"] = study_weekdays
    state["start_time_seconds"] = max(0, int(start_time_seconds))
    state["playlist_total_count"] = len(video_ids)
    force_refresh = bool(state.get("transcript_force_refresh"))

    completed_ids: list[str] = list(state.get("completed_video_ids") or [])
    results_json: dict[str, dict[str, Any]] = dict(state.get("video_results_by_id") or {})
    video_checkpoints: dict[str, dict[str, Any]] = dict(state.get("video_checkpoints") or {})
    tx_meta: dict[str, dict[str, Any]] = dict(state.get("transcript_extraction") or {})
    used_modes: set[str] = set()
    total = max(len(video_ids), 1)

    def _merge_provider_metadata(
        target: dict[str, Any], existing: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Preserve out-of-band provider switch metadata written by callbacks."""
        base = dict(existing or {})
        merged = dict(base)
        existing_events = base.get("provider_events")
        target_events = target.get("provider_events")
        merged.update(target)
        if isinstance(existing_events, list) and existing_events and (
            not isinstance(target_events, list) or len(existing_events) >= len(target_events)
        ):
            merged["provider_events"] = list(existing_events)
            target["provider_events"] = list(existing_events)
        for key in ("used_fallback", "active_provider", "last_failure_reason"):
            if key not in target and key in base:
                merged[key] = base[key]
        return merged

    def _persist_state(stage_name: str, overall_pct: int, msg: str) -> None:
        state["completed_video_ids"] = completed_ids
        state["video_results_by_id"] = results_json
        state["video_checkpoints"] = video_checkpoints
        state["transcript_extraction"] = tx_meta
        state["playlist_completed_count"] = len(completed_ids)
        if used_modes:
            state["analysis_mode"] = _resolve_overall_analysis_mode(used_modes)
        with factory() as cp_db:
            cp_job = cp_db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
            if cp_job is None:
                return
            cp_job.checkpoint_data = _merge_provider_metadata(state, cp_job.checkpoint_data)
            cp_job.stage = _STAGE_TO_JOB_STAGE.get(stage_name, JobStage.OUTLINING)
            cp_job.progress_pct = max(0, min(95, overall_pct))
            cp_job.message = msg[:500]
            cp_db.commit()
        logger.info(
            "Job %s stage=%s progress=%d%% msg=%s",
            job_id,
            stage_name,
            max(0, min(95, overall_pct)),
            msg[:160],
        )

    ordered_results: list[tuple[UUID, PipelineResult]] = []

    for idx, vid in enumerate(video_ids):
        vid_key = str(vid)
        if vid_key in completed_ids and vid_key in results_json:
            cached_res = PipelineResult.model_validate(results_json[vid_key])
            used_modes.add(
                "transcript"
                if cached_res.analysis_mode in ("transcript", "transcript_fallback")
                else "gemini_video"
            )
            ordered_results.append((vid, cached_res))
            continue

        if idx > 0 and inter_video_delay_seconds > 0:
            await asyncio.sleep(inter_video_delay_seconds)

        existing_user_tx: TranscriptData | None = None
        real_duration_seconds: int | None = None
        with factory() as v_db:
            video = VideoRepository(v_db).get_by_id(user_id, vid)
            if video is None:
                continue
            if video.duration_seconds == 0 and youtube_client is not None:
                _persist_state(
                    "fetching_metadata",
                    max(5, int((idx / total) * 90)),
                    f"Fetching metadata for '{video.title}'...",
                )
                try:
                    yt_meta = await youtube_client.get_video(video.youtube_video_id)
                except YouTubeError as exc:
                    logger.warning(
                        "Job %s could not refresh YouTube metadata for %s (%s): %s",
                        job_id,
                        video.youtube_video_id,
                        exc.code,
                        exc.message,
                    )
                    yt_meta = None
                if yt_meta is not None:
                    video.duration_seconds = yt_meta.duration_seconds
                    video.description = video.description or yt_meta.description or None
                    if not video.chapters and yt_meta.chapters:
                        video.chapters = [
                            {
                                "index": ch.index,
                                "title": ch.title,
                                "start_seconds": ch.start_seconds,
                                "end_seconds": ch.end_seconds,
                            }
                            for ch in yt_meta.chapters
                        ]
                    v_db.commit()
                    v_db.refresh(video)
            real_duration_seconds = video.duration_seconds if video.duration_seconds > 0 else None
            video_start = int(start_time_seconds) if len(video_ids) == 1 else 0
            _validate_start_time(video_start, real_duration_seconds)
            pref_row = TranscriptRepository(v_db).get_preferred_for_video(user_id, vid)
            if pref_row is not None and not (
                force_refresh and pref_row.source == TranscriptSource.UNOFFICIAL
            ):
                existing_user_tx = _transcript_row_to_data(pref_row)
            v_input = VideoAnalysisInput(
                video_id=video.youtube_video_id,
                video_url=video.source_url,
                title=video.title,
                duration_seconds=real_duration_seconds or 0,
                description=video.description or "",
                chapters=build_video_chapters(video),
                start_time_seconds=video_start,
            )

        base_pct = int((idx / total) * 90)
        span_pct = max(1, int(90 / total))
        prefix = f"[{idx + 1}/{len(video_ids)}] " if len(video_ids) > 1 else ""

        # Step 1: Prefer existing per-user transcript (user uploads beat unofficial rows).
        res: PipelineResult | None = None
        saved_tx_cp: PipelineCheckpoint | None = None
        raw_saved_cp = video_checkpoints.get(vid_key)
        if isinstance(raw_saved_cp, dict) and "transcript_hash" in raw_saved_cp:
            try:
                saved_tx_cp = PipelineCheckpoint.model_validate(raw_saved_cp)
            except Exception:
                saved_tx_cp = None

        def _capture_tx_cp(tx_cp: PipelineCheckpoint, *, _vid_key: str = vid_key) -> None:
            video_checkpoints[_vid_key] = tx_cp.model_dump(mode="json")
            state["active_provider"] = tx_cp.active_provider or state.get("active_provider")
            state["current_topic_index"] = tx_cp.current_topic_index
            state["current_lesson_index"] = tx_cp.current_lesson_index
            state["completed_topics"] = list(tx_cp.completed_topics)
            state["completed_lessons"] = list(tx_cp.completed_lessons)
            state["pending_units"] = list(tx_cp.pending_units)
            state["provider_by_unit"] = dict(tx_cp.provider_by_unit)
            state["last_successful_checkpoint"] = tx_cp.last_successful_checkpoint
            if tx_cp.last_failure_reason:
                state["last_failure_reason"] = tx_cp.last_failure_reason

        if existing_user_tx is not None:
            sliced_tx = existing_user_tx
            if v_input.start_time_seconds > 0 and existing_user_tx.has_timestamps:
                try:
                    sliced_tx = slice_transcript_from_start(
                        existing_user_tx, v_input.start_time_seconds
                    )
                except TranscriptError:
                    sliced_tx = existing_user_tx
            used_modes.add("transcript")
            _persist_state(
                "segmenting",
                base_pct,
                f"{prefix}Analyzing '{v_input.title}' from saved transcript...",
            )
            res = await _run_transcript_pipeline(
                llm=llm,
                v_input=v_input,
                transcript=sliced_tx,
                analysis_mode="transcript",
                persist_state=_persist_state,
                base_pct=base_pct,
                span_pct=span_pct,
                saved_checkpoint=saved_tx_cp,
                on_checkpoint=_capture_tx_cp,
                course_id=str(course_id),
                job_id=str(job_id),
            )

        # Step 2: Transcript-first multi-strategy extraction (never fails the job on error).
        tx_already_attempted = False
        tx_error: ExtractionError | None = None
        deferred_partial_tx: TranscriptData | None = None
        if res is None and transcript_extractor is not None:
            tx_already_attempted = True
            _persist_state(
                "fetching_transcript",
                base_pct,
                f"{prefix}Fetching transcript for '{v_input.title}'...",
            )
            try:
                extracted = await transcript_extractor.get_transcript(
                    v_input.video_id,
                    known_duration_seconds=real_duration_seconds,
                    force_refresh=force_refresh,
                )
                quality = extracted.quality
                tx_meta[vid_key] = {
                    "provider": extracted.extraction_provider,
                    "language": extracted.language,
                    "quality": quality.classification if quality else "valid",
                    "word_count": (
                        quality.word_count
                        if quality
                        else len(extracted.transcript_text.split())
                    ),
                }
                discovered_duration = (
                    int(extracted.duration_seconds)
                    if extracted.duration_seconds and extracted.duration_seconds > 0
                    else None
                )
                effective_duration = real_duration_seconds or discovered_duration
                _validate_start_time(v_input.start_time_seconds, effective_duration)
                if discovered_duration is not None and real_duration_seconds is None:
                    real_duration_seconds = discovered_duration
                if (
                    (discovered_duration is not None and v_input.duration_seconds <= 0)
                    or (extracted.title and v_input.title == v_input.video_id)
                ):
                    v_input = VideoAnalysisInput(
                        video_id=v_input.video_id,
                        video_url=v_input.video_url,
                        title=(
                            extracted.title[:300]
                            if (extracted.title and v_input.title == v_input.video_id)
                            else v_input.title
                        ),
                        duration_seconds=real_duration_seconds or v_input.duration_seconds,
                        description=v_input.description,
                        chapters=v_input.chapters,
                        start_time_seconds=v_input.start_time_seconds,
                    )
                prefer_video_for_partial = (
                    quality is not None
                    and quality.classification == "incomplete"
                    and settings.transcript_partial_policy == "prefer_video"
                    and _llm_supports_video(llm)
                    and (
                        real_duration_seconds is None
                        or real_duration_seconds <= GEMINI_MAX_VIDEO_OFFSET_SECONDS
                    )
                )
                if prefer_video_for_partial:
                    logger.info(
                        "Job %s video %s transcript is incomplete (%s); preferring Gemini video.",
                        job_id,
                        v_input.video_id,
                        ",".join(quality.reasons) if quality else "",
                    )
                    tx_meta[vid_key]["routed_to"] = "gemini_video"
                    deferred_partial_tx = extracted.to_transcript_data()
                else:
                    # Backfill missing video metadata only where empty.
                    with factory() as meta_db:
                        v_row = VideoRepository(meta_db).get_by_id(user_id, vid)
                        if v_row is not None:
                            changed = False
                            if extracted.title and v_row.title == v_row.youtube_video_id:
                                v_row.title = extracted.title[:300]
                                changed = True
                            if (not v_row.duration_seconds) and extracted.duration_seconds:
                                v_row.duration_seconds = int(extracted.duration_seconds)
                                changed = True
                            if (not v_row.chapters) and extracted.chapters:
                                v_row.chapters = [
                                    {
                                        "index": c_idx,
                                        "title": ch.get("title"),
                                        "start_seconds": ch.get("start_seconds"),
                                        "end_seconds": None,
                                    }
                                    for c_idx, ch in enumerate(extracted.chapters)
                                    if ch.get("title") and ch.get("start_seconds") is not None
                                ]
                                changed = True
                            if (not v_row.thumbnail_url) and extracted.thumbnail_url:
                                v_row.thumbnail_url = extracted.thumbnail_url[:1024]
                                changed = True
                            if changed:
                                if len(video_ids) == 1 and extracted.title:
                                    c_row = CourseRepository(meta_db).get_by_id(user_id, course_id)
                                    if c_row is not None and c_row.title == v_row.youtube_video_id:
                                        c_row.title = extracted.title[:300]
                                meta_db.commit()
                    tx_data = extracted.to_transcript_data()
                    _persist_fallback_transcript(
                        factory, user_id=user_id, video_id=vid, transcript=tx_data
                    )
                    sliced_tx = tx_data
                    if v_input.start_time_seconds > 0 and tx_data.has_timestamps:
                        try:
                            sliced_tx = slice_transcript_from_start(
                                tx_data, v_input.start_time_seconds
                            )
                        except TranscriptError:
                            sliced_tx = tx_data
                    tx_meta[vid_key]["routed_to"] = "transcript"
                    used_modes.add("transcript")
                    res = await _run_transcript_pipeline(
                        llm=llm,
                        v_input=v_input,
                        transcript=sliced_tx,
                        analysis_mode="transcript",
                        persist_state=_persist_state,
                        base_pct=base_pct,
                        span_pct=span_pct,
                        saved_checkpoint=saved_tx_cp,
                        on_checkpoint=_capture_tx_cp,
                        course_id=str(course_id),
                        job_id=str(job_id),
                    )
            except ExtractionError as exc:
                tx_error = exc
                tx_meta[vid_key] = {
                    "code": exc.code,
                    "status": exc.status.value,
                    "category": exc.category,
                    "message": exc.message,
                    "user_message": format_user_facing_extraction_error(exc.status, exc.code),
                    "providers_tried": list(exc.provider_outcomes.keys()),
                    "routed_to": "gemini_video",
                }
                logger.warning(
                    "Job %s transcript-first unavailable for %s (%s/%s); "
                    "evaluating video fallback.",
                    job_id,
                    v_input.video_id,
                    exc.code,
                    exc.status.value,
                )

        # Step 3: Gemini direct-video path (strictly gated).
        if res is None:
            def _raise_skip_error(
                *,
                skip_reason: str,
                fallback_code: str,
                fallback_message: str,
                fallback_http_status: int = 422,
                _vid_key: str = vid_key,
                _base_pct: int = base_pct,
                _tx_error: ExtractionError | None = tx_error,
            ) -> None:
                if _vid_key in tx_meta:
                    tx_meta[_vid_key]["routed_to"] = "failed"
                    tx_meta[_vid_key]["skip_reason"] = skip_reason
                else:
                    tx_meta[_vid_key] = {
                        "code": fallback_code,
                        "routed_to": "failed",
                        "skip_reason": skip_reason,
                        "user_message": fallback_message,
                    }
                _persist_state("fetching_transcript", _base_pct, fallback_message)
                if _tx_error is not None:
                    err = LLMError(
                        format_user_facing_extraction_error(_tx_error.status, _tx_error.code)
                    )
                    err.code = _tx_error.code
                    err.http_status = fallback_http_status
                    raise err
                err = LLMError(fallback_message)
                err.code = fallback_code
                err.http_status = fallback_http_status
                raise err

            confirmed_video_dead = tx_error is not None and (
                tx_error.code == "invalid_video_id"
                or (tx_error.code == "video_unavailable" and tx_error.permanent)
            )
            if confirmed_video_dead:
                assert tx_error is not None
                _raise_skip_error(
                    skip_reason="video_unavailable",
                    fallback_code=tx_error.code,
                    fallback_message=format_user_facing_extraction_error(
                        tx_error.status, tx_error.code
                    ),
                    fallback_http_status=404 if tx_error.code == "video_unavailable" else 422,
                )
            if not settings.enable_gemini_video_fallback:
                _raise_skip_error(
                    skip_reason="gemini_fallback_disabled",
                    fallback_code="llm_video_fallback_disabled",
                    fallback_message=(
                        "Gemini direct-video fallback is disabled. "
                        "Upload an SRT/VTT/TXT transcript or paste transcript text to continue."
                    ),
                )
            if not _llm_supports_video(llm):
                _raise_skip_error(
                    skip_reason="provider_no_video",
                    fallback_code="llm_video_provider_required",
                    fallback_message=(
                        "Your active LLM provider does not support native YouTube video analysis. "
                        "Switch to Google Gemini in Settings -> API Providers, or upload a "
                        "transcript."
                    ),
                )
            region_blocked_fn = getattr(coord, "is_gemini_video_region_blocked", None)
            if callable(region_blocked_fn) and await region_blocked_fn():
                logger.info(
                    "Job %s skipping Gemini video fallback for %s: region cooldown active.",
                    job_id,
                    v_input.video_id,
                )
                _raise_skip_error(
                    skip_reason="gemini_region_blocked",
                    fallback_code="llm_video_region_unsupported",
                    fallback_message=(
                        "Gemini video analysis is temporarily unavailable in this server region. "
                        "Upload an SRT/VTT/TXT transcript or paste transcript text to continue."
                    ),
                )

            if vid_key in tx_meta:
                tx_meta[vid_key]["routed_to"] = "gemini_video"

            def _on_progress(
                stage_name: str,
                stage_pct: int,
                cp_dict: dict[str, Any],
                *,
                _vid_key: str = vid_key,
                _base: int = base_pct,
                _span: int = span_pct,
                _prefix: str = prefix,
                _title: str = v_input.title,
            ) -> None:
                video_checkpoints[_vid_key] = cp_dict
                overall = _base + int((stage_pct / 100.0) * _span)
                _persist_state(
                    stage_name,
                    overall,
                    f"{_prefix}Analyzing '{_title}': {stage_name.replace('_', ' ')}",
                )

            used_modes.add("gemini_video")
            logger.info(
                "Job %s analyzing video %d/%d (%s, duration=%ds, start=%ds)",
                job_id,
                idx + 1,
                len(video_ids),
                v_input.video_id,
                v_input.duration_seconds,
                v_input.start_time_seconds,
            )
            runner = VideoAnalysisRunner(llm, on_stage_progress=_on_progress)
            saved_cp = video_checkpoints.get(vid_key)
            runner_input = (
                v_input
                if v_input.duration_seconds > 0
                else VideoAnalysisInput(
                    video_id=v_input.video_id,
                    video_url=v_input.video_url,
                    title=v_input.title,
                    duration_seconds=max(v_input.start_time_seconds + 600, 600),
                    description=v_input.description,
                    chapters=v_input.chapters,
                    start_time_seconds=v_input.start_time_seconds,
                )
            )
            try:
                if (
                    v_input.duration_seconds > 0
                    and v_input.duration_seconds > GEMINI_MAX_VIDEO_OFFSET_SECONDS
                ):
                    offset_err = LLMError(
                        f"Video duration ({v_input.duration_seconds}s) exceeds Gemini YouTube "
                        f"URL offset limit of 16:39:59 ({GEMINI_MAX_VIDEO_OFFSET_SECONDS}s)."
                    )
                    offset_err.code = "llm_video_offset_exceeded"
                    offset_err.http_status = 422
                    raise offset_err
                res = await runner.run(runner_input, checkpoint=saved_cp)
            except LLMError as exc:
                if exc.code == "llm_video_region_unsupported":
                    trip_region_fn = getattr(coord, "trip_gemini_video_region_cooldown", None)
                    if callable(trip_region_fn):
                        ttl = await trip_region_fn(settings.gemini_video_region_cooldown_seconds)
                        logger.warning(
                            "Tripped Gemini video region cooldown for %ds after %s on video %s.",
                            ttl,
                            exc.code,
                            v_input.video_id,
                        )
                if deferred_partial_tx is not None and exc.code in (
                    FALLBACK_ELIGIBLE_CODES
                    | frozenset(
                        {
                            "llm_daily_quota_exceeded",
                            "llm_token_quota_exceeded",
                            "llm_rate_limited",
                            "llm_quota_exceeded",
                            "llm_high_demand",
                            "llm_timeout",
                            "llm_auth_failed",
                        }
                    )
                ):
                    activate_fn = getattr(
                        llm, "activate_backup_for_transcript_fallback", None
                    )
                    switched_to_backup = False
                    if callable(activate_fn):
                        switched_to_backup = bool(activate_fn(exc.code))
                        if not switched_to_backup and exc.code == "llm_high_demand":
                            primary_slug = str(getattr(llm, "provider_slug", None) or "primary")
                            err = LLMProviderError(
                                f"{exc.message} Progress has been saved. Automatic fallback is "
                                f"disabled or no backup provider is configured; enable a backup "
                                f"provider in Settings -> API Providers to resume with the "
                                f"available transcript, or retry when {primary_slug.capitalize()} "
                                f"recovers."
                            )
                            err.code = exc.code
                            err.http_status = exc.http_status
                            raise err from exc

                    logger.warning(
                        "Job %s video %s Gemini video failed (%s); falling back to deferred "
                        "partial transcript (switched_to_backup=%s).",
                        job_id,
                        v_input.video_id,
                        exc.code,
                        switched_to_backup,
                    )
                    tx_meta[vid_key]["routed_to"] = "transcript_fallback"
                    if switched_to_backup:
                        backup_slug = str(getattr(llm, "backup_provider_slug", None) or "backup")
                        state["used_fallback"] = True
                        state["active_provider"] = backup_slug
                        state["last_failure_reason"] = exc.code
                        fallback_msg = (
                            f"Primary video analysis unavailable ({exc.code}); "
                            f"switching to {backup_slug.capitalize()} with extracted transcript..."
                        )
                    else:
                        fallback_msg = (
                            f"Gemini video unavailable ({exc.code}); resuming with extracted "
                            "transcript..."
                        )
                    _persist_state(
                        "fetching_transcript",
                        base_pct,
                        fallback_msg,
                    )
                    sliced_partial = deferred_partial_tx
                    if v_input.start_time_seconds > 0 and deferred_partial_tx.has_timestamps:
                        try:
                            sliced_partial = slice_transcript_from_start(
                                deferred_partial_tx, v_input.start_time_seconds
                            )
                        except TranscriptError:
                            sliced_partial = deferred_partial_tx
                    _persist_fallback_transcript(
                        factory, user_id=user_id, video_id=vid, transcript=deferred_partial_tx
                    )
                    used_modes.add("transcript")
                    res = await _run_transcript_pipeline(
                        llm=llm,
                        v_input=v_input,
                        transcript=sliced_partial,
                        analysis_mode="transcript_fallback",
                        persist_state=_persist_state,
                        base_pct=base_pct,
                        span_pct=span_pct,
                        saved_checkpoint=saved_tx_cp,
                        on_checkpoint=_capture_tx_cp,
                        course_id=str(course_id),
                        job_id=str(job_id),
                    )
                else:
                    if exc.code == "llm_high_demand":
                        if vid_key in tx_meta:
                            tx_meta[vid_key]["routed_to"] = "failed"
                            _persist_state("fetching_transcript", base_pct, exc.message)
                        primary_slug = str(getattr(llm, "provider_slug", None) or "primary")
                        configured_backup = getattr(llm, "backup_provider_slug", None)
                        fb_enabled = bool(getattr(llm, "fallback_enabled", False))
                        if fb_enabled and configured_backup:
                            detail = (
                                f"{exc.message} No transcript was available for this video, "
                                f"and backup provider '{configured_backup}' cannot analyze YouTube "
                                "video URLs directly without a transcript. Progress has been "
                                "saved. Upload a transcript (SRT, VTT, or plain text) or retry "
                                f"when {primary_slug.capitalize()} is available."
                            )
                        else:
                            detail = (
                                f"{exc.message} No transcript was available for this video, "
                                "and automatic backup fallback is not enabled or configured. "
                                "Progress has been saved. Configure a backup AI provider in "
                                "Settings -> API Providers (with a transcript) or retry when "
                                f"{primary_slug.capitalize()} is available."
                            )
                        err = LLMProviderError(detail)
                        err.code = exc.code
                        err.http_status = exc.http_status
                        raise err from exc
                    if exc.code not in FALLBACK_ELIGIBLE_CODES:
                        if vid_key in tx_meta:
                            tx_meta[vid_key]["routed_to"] = "failed"
                            _persist_state("fetching_transcript", base_pct, exc.message)
                        raise
                    logger.warning(
                        "Job %s video %s Gemini analysis failed (%s); "
                        "attempting content fallbacks.",
                        job_id,
                        v_input.video_id,
                        exc.code,
                    )
                    _persist_state(
                        "fetching_transcript",
                        base_pct,
                        f"Gemini video analysis unavailable ({exc.code}); "
                        "checking content fallback...",
                    )
                    try:
                        fb_tx, fb_mode = await attempt_video_content_fallback(
                            video_id=v_input.video_id,
                            video_url=v_input.video_url,
                            primary_error_code=exc.code,
                            primary_error_message=exc.message,
                            start_time_seconds=v_input.start_time_seconds,
                            unofficial_enabled=settings.enable_unofficial_transcripts,
                            transcript_provider=transcript_provider,
                            audio_transcriber=audio_transcriber,
                            gemini_api_key=user_gemini_api_key,
                            gemini_model=getattr(llm, "model_name", settings.gemini_model),
                            skip_transcript_tier=tx_already_attempted,
                            prior_extraction_error=tx_error,
                        )
                    except TranscriptError as fb_exc:
                        if vid_key in tx_meta:
                            tx_meta[vid_key]["routed_to"] = "failed"
                            tx_meta[vid_key]["gemini_error_code"] = exc.code
                        final_code = tx_error.code if tx_error is not None else exc.code
                        final_msg = (
                            format_user_facing_extraction_error(tx_error.status, tx_error.code)
                            if tx_error is not None
                            else fb_exc.message
                        )
                        _persist_state("fetching_transcript", base_pct, final_msg)
                        combined = LLMProviderError(final_msg)
                        combined.code = final_code
                        combined.http_status = exc.http_status
                        raise combined from fb_exc

                    if vid_key in tx_meta:
                        tx_meta[vid_key]["routed_to"] = fb_mode
                    _persist_fallback_transcript(
                        factory, user_id=user_id, video_id=vid, transcript=fb_tx
                    )
                    res = await _run_transcript_pipeline(
                        llm=llm,
                        v_input=v_input,
                        transcript=fb_tx,
                        analysis_mode=fb_mode,
                        persist_state=_persist_state,
                        base_pct=base_pct,
                        span_pct=span_pct,
                        saved_checkpoint=saved_tx_cp,
                        on_checkpoint=_capture_tx_cp,
                        course_id=str(course_id),
                        job_id=str(job_id),
                    )

        results_json[vid_key] = res.model_dump(mode="json")
        if vid_key not in completed_ids:
            completed_ids.append(vid_key)
        ordered_results.append((vid, res))
        _persist_state(
            "generating_quizzes",
            int(((idx + 1) / total) * 90),
            f"Completed video {idx + 1} of {len(video_ids)}: {v_input.title}",
        )

    # Clear one-shot force-refresh flag after loop finishes.
    state["transcript_force_refresh"] = False
    state["analysis_mode"] = _resolve_overall_analysis_mode(used_modes)
    with factory() as fin_db:
        fin_job = fin_db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
        if fin_job is not None:
            fin_job.checkpoint_data = _merge_provider_metadata(state, fin_job.checkpoint_data)
            fin_db.commit()

    # Refresh course duration sum when playlist items started at 0.
    with factory() as dur_db:
        course = CourseRepository(dur_db).get_by_id(user_id, course_id)
        if course is not None and course.total_duration_seconds == 0:
            total_s = 0
            for v_id, v_res in ordered_results:
                ends = [t.end_seconds for t in v_res.validation.topics if t.end_seconds is not None]
                if ends:
                    max_end = int(max(ends))
                    v_row = VideoRepository(dur_db).get_by_id(user_id, v_id)
                    if v_row is not None and v_row.duration_seconds == 0:
                        v_row.duration_seconds = max_end
                    total_s += max_end
            if total_s > 0:
                course.total_duration_seconds = total_s
                dur_db.commit()

    return ordered_results
