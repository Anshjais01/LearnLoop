"""Resumable DB-backed background worker for transcript and Gemini video jobs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.db import get_engine, get_sessionmaker
from app.core.valkey import ValkeyCoordinator
from app.models.course import Transcript, Video
from app.models.enums import CourseStatus, JobStage, JobStatus, TranscriptSource
from app.models.schedule import ProcessingJob
from app.providers.youtube import YouTubeProvider
from app.repositories.course import (
    CourseRepository,
    CourseVideoRepository,
    TranscriptRepository,
    VideoRepository,
)
from app.services.byok.rotation import process_due_rotation_reminders
from app.services.byok.service import BYOKService
from app.services.llm.provider import LLMError, LLMProvider
from app.services.pipeline.runner import PipelineRunner
from app.services.pipeline.types import PipelineCheckpoint, PipelineResult
from app.services.transcripts.fallback import slice_transcript_from_start
from app.services.transcripts.provider import TranscriptData, TranscriptSegment
from app.services.youtube.client import YouTubeError
from app.workers import video_mode as _video_mode
from app.workers.video_mode import (
    build_video_chapters,
    persist_course_results,
    run_gemini_video_course,
)

logger = logging.getLogger(__name__)

_STAGE_PROGRESS: dict[str, int] = {
    "queued": 0,
    "fetching_metadata": 10,
    "fetching_transcript": 20,
    "segmenting": 30,
    "outlining": 45,
    "reconciling": 60,
    "validating": 70,
    "generating_notes": 82,
    "generating_quizzes": 92,
    "scheduling": 96,
    "completed": 100,
    "failed": 0,
}


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    poll_interval_seconds: float = 1.0
    max_attempts: int = 3
    stale_after_seconds: int = 300
    inter_video_delay_seconds: float = 1.0
    rotation_check_interval_seconds: float = 3600.0


LLMFactory = Callable[[], LLMProvider]


def _record_provider_switch(
    factory: sessionmaker[Session],
    job_id: UUID,
    from_provider: str,
    to_provider: str,
    reason: str,
) -> None:
    """Persist a sanitized provider-switch event and human-readable status message."""
    with factory() as sw_db:
        sw_job = sw_db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
        if sw_job is None:
            return
        cp = dict(sw_job.checkpoint_data or {})
        raw_events = cp.get("provider_events")
        events: list[object] = list(raw_events) if isinstance(raw_events, list) else []
        topic_idx = cp.get("current_topic_index", 0)
        lesson_idx = cp.get("current_lesson_index", 0)
        resume_note = (
            f"Topic {int(topic_idx) + 1}, Lesson {int(lesson_idx) + 1}"
            if isinstance(topic_idx, (int, float)) and isinstance(lesson_idx, (int, float))
            else "last checkpoint"
        )
        msg = (
            f"{from_provider.capitalize()} unavailable ({reason}). "
            f"Switching to {to_provider.capitalize()} — resuming from {resume_note}."
        )
        events.append(
            {
                "from_provider": from_provider,
                "to_provider": to_provider,
                "reason": reason,
                "message": msg,
                "at": datetime.now(UTC).isoformat(),
            }
        )
        cp["provider_events"] = events[-20:]
        cp["active_provider"] = to_provider
        cp["used_fallback"] = True
        cp["last_failure_reason"] = reason
        sw_job.checkpoint_data = cp
        sw_job.message = msg[:500]
        sw_db.commit()


def _resolve_user_byok_llm(
    factory: sessionmaker[Session],
    user_id: UUID,
    job_id: UUID,
    operation: str,
) -> LLMProvider:
    """Load and decrypt the job owner's BYOK LLM credentials fresh at execution time."""

    def _on_switch(from_p: str, to_p: str, reason: str) -> None:
        _record_provider_switch(factory, job_id, from_p, to_p, reason)

    with factory() as byok_db:
        return BYOKService(byok_db).resolve_llm_provider(
            user_id,
            job_id=job_id,
            operation=operation,
            session_factory=factory,
            on_provider_switch=_on_switch,
        )


def _resolve_user_youtube_and_gemini(
    factory: sessionmaker[Session],
    user_id: UUID,
) -> tuple[YouTubeProvider | None, str | None]:
    """Load job owner's optional YouTube metadata client and Gemini audio-fallback key."""
    with factory() as byok_db:
        service = BYOKService(byok_db)
        yt_provider: YouTubeProvider | None
        try:
            yt_provider = service.resolve_youtube_provider(user_id)
        except Exception:
            yt_provider = None
        gemini_key = service.resolve_gemini_key_for_user(user_id)
        if yt_provider is not None:
            byok_db.commit()
        return yt_provider, gemini_key


def _transcript_model_to_data(row: Transcript) -> TranscriptData:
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


def recover_stale_jobs(
    session_factory: sessionmaker[Session] | None = None,
    *,
    config: WorkerConfig | None = None,
) -> int:
    """Re-queue stale RUNNING jobs after a crash, or mark FAILED if retries exhausted."""
    cfg = config or WorkerConfig()
    factory = session_factory or get_sessionmaker()
    cutoff = datetime.now(UTC) - timedelta(seconds=cfg.stale_after_seconds)
    recovered = 0
    with factory() as db:
        stmt = select(ProcessingJob).where(
            ProcessingJob.status == JobStatus.RUNNING,
            ProcessingJob.updated_at < cutoff,
        )
        for job in db.scalars(stmt).all():
            if job.attempts < cfg.max_attempts:
                job.status = JobStatus.QUEUED
                job.message = "Recovered after worker interruption; queued for resume."
            else:
                job.status = JobStatus.FAILED
                job.stage = JobStage.FAILED
                job.error_code = "max_retries_exceeded"
                job.error_detail = "Job exceeded maximum retry attempts after crash recovery."
            recovered += 1
        db.commit()
    return recovered


async def run_job(
    job_id: UUID,
    *,
    session_factory: sessionmaker[Session] | None = None,
    llm_factory: LLMFactory | None = None,
    inter_video_delay_seconds: float = 0.0,
    coordinator: ValkeyCoordinator | None = None,
) -> ProcessingJob | None:
    """Execute or resume a single processing job (transcript or native Gemini video mode)."""
    factory = session_factory or get_sessionmaker()
    lock_coord = coordinator or _video_mode.get_shared_coordinator(get_settings().redis_url)
    acquired, lock_token = await lock_coord.acquire_job_lock(str(job_id))
    if not acquired:
        logger.info("Skipping job %s: held by another worker lock.", job_id)
        with factory() as lock_db:
            return lock_db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))

    try:
        return await _run_job_locked(
            job_id,
            factory=factory,
            llm_factory=llm_factory,
            inter_video_delay_seconds=inter_video_delay_seconds,
            coordinator=lock_coord,
        )
    finally:
        await lock_coord.release_job_lock(str(job_id), lock_token)


async def _run_job_locked(
    job_id: UUID,
    *,
    factory: sessionmaker[Session],
    llm_factory: LLMFactory | None = None,
    inter_video_delay_seconds: float = 0.0,
    coordinator: ValkeyCoordinator | None = None,
) -> ProcessingJob | None:
    """Execute or resume a locked processing job."""

    with factory() as db:
        now = datetime.now(UTC)
        claim_res = db.execute(
            update(ProcessingJob)
            .where(
                ProcessingJob.id == job_id,
                ProcessingJob.status.in_([JobStatus.QUEUED, JobStatus.PAUSED]),
            )
            .values(
                status=JobStatus.RUNNING,
                attempts=ProcessingJob.attempts + 1,
                started_at=func.coalesce(ProcessingJob.started_at, now),
                updated_at=now,
                error_code=None,
                error_detail=None,
                message="Worker claimed job; preparing analysis.",
            )
        )
        if not claim_res.rowcount:  # type: ignore[attr-defined]
            existing = db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
            if existing is None:
                return None
            logger.info(
                "Skipping job %s: already %s (attempts=%d)",
                job_id,
                existing.status.value,
                existing.attempts,
            )
            db.commit()
            return existing

        job = db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
        if job is None:
            return None
        logger.info(
            "Claimed processing job %s (course=%s, attempt=%d)",
            job.id,
            job.course_id,
            job.attempts,
        )
        course = CourseRepository(db).get_by_id(job.user_id, job.course_id)
        if course is None:
            job.status = JobStatus.FAILED
            job.stage = JobStage.FAILED
            job.error_code = "course_not_found"
            job.error_detail = "Associated course no longer exists."
            db.commit()
            return job

        course.status = CourseStatus.PROCESSING
        cv_links = CourseVideoRepository(db).list_for_course(job.user_id, course.id)
        if not cv_links:
            job.status = JobStatus.FAILED
            job.stage = JobStage.FAILED
            job.error_code = "no_videos"
            job.error_detail = "Course has no associated videos to process."
            course.status = CourseStatus.FAILED
            course.error_message = job.error_detail
            db.commit()
            return job

        ordered_video_ids = [cv.video_id for cv in cv_links]
        first_video = VideoRepository(db).get_by_id(job.user_id, ordered_video_ids[0])
        is_single_video = len(ordered_video_ids) == 1
        transcript_row = (
            TranscriptRepository(db).get_preferred_for_video(
                user_id=job.user_id, video_id=first_video.id
            )
            if (is_single_video and first_video is not None)
            else None
        )
        initial_cp: dict[str, object] = dict(job.checkpoint_data or {})
        force_refresh = bool(initial_cp.get("transcript_force_refresh"))
        if (
            force_refresh
            and transcript_row is not None
            and transcript_row.source == TranscriptSource.UNOFFICIAL
        ):
            logger.info(
                "Job %s has transcript_force_refresh=True and only UNOFFICIAL transcript; "
                "routing into video_mode for fresh extraction.",
                job_id,
            )
            transcript_row = None
        raw_target = initial_cp.get("daily_target_minutes")
        daily_target = (
            int(str(raw_target))
            if isinstance(raw_target, (int, float))
            else course.daily_target_minutes
        )
        raw_weekdays = initial_cp.get("study_weekdays")
        study_weekdays = (
            [int(d) for d in raw_weekdays]
            if isinstance(raw_weekdays, list)
            else None
        )
        raw_start = initial_cp.get("start_time_seconds")
        start_time_seconds = (
            max(0, int(str(raw_start)))
            if isinstance(raw_start, (int, float))
            else 0
        )
        user_id = job.user_id
        course_id = course.id

        if first_video is None:
            db.commit()
            return _mark_job_failed(
                factory, job_id, user_id, course_id, "no_videos", "Primary video missing."
            )

        if transcript_row is not None:
            raw_tx = _transcript_model_to_data(transcript_row)
            if start_time_seconds > 0 and raw_tx.has_timestamps:
                try:
                    transcript_data: TranscriptData | None = slice_transcript_from_start(
                        raw_tx, start_time_seconds
                    )
                except Exception:
                    transcript_data = raw_tx
            else:
                transcript_data = raw_tx
            all_chapters = build_video_chapters(first_video)
            chapters = (
                [ch for ch in all_chapters if ch.start_seconds >= start_time_seconds - 60]
                if start_time_seconds > 0
                else all_chapters
            )
            video_id = first_video.id
            video_yt_id = first_video.youtube_video_id
            video_title = first_video.title
            video_duration = (
                float(first_video.duration_seconds) if first_video.duration_seconds else None
            )
            saved_cp: PipelineCheckpoint | None = None
            if initial_cp:
                try:
                    saved_cp = PipelineCheckpoint.model_validate(initial_cp)
                except Exception:
                    saved_cp = None
        else:
            transcript_data = None
            chapters = []
            video_id = first_video.id
            video_yt_id = first_video.youtube_video_id
            video_title = first_video.title
            video_duration = None
            saved_cp = None
        db.commit()

    ordered_results: list[tuple[UUID, PipelineResult]]
    run_started = time.monotonic()
    video_llm: LLMProvider | None = None
    llm: LLMProvider | None = None

    def _fallback_actually_ran() -> bool:
        ref = video_llm if transcript_data is None else llm
        if ref is None:
            return False
        return bool(
            getattr(ref, "last_used_fallback", False)
            or getattr(ref, "active_is_backup", False)
        )

    def _primary_slug() -> str | None:
        ref = video_llm if transcript_data is None else llm
        slug = getattr(ref, "provider_slug", None)
        return str(slug) if slug else None

    if transcript_data is None:
        logger.info(
            "Starting Gemini video job %s (course=%s, videos=%d, start_time_seconds=%d)",
            job_id,
            course_id,
            len(ordered_video_ids),
            start_time_seconds,
        )
        try:
            transcript_extractor = _video_mode.build_default_transcript_extractor(
                factory, get_settings(), coordinator=coordinator
            )
            if llm_factory is not None:
                video_llm = llm_factory()
                if transcript_extractor is None and not hasattr(
                    video_llm, "generate_structured_from_video"
                ):
                    raise LLMError(
                        "Configured LLM provider does not support native YouTube video analysis. "
                        "Select Google Gemini in Settings -> API Providers, or upload a transcript."
                    )
                yt_provider: YouTubeProvider | None = None
                user_gemini_key: str | None = None
            else:
                video_llm = _resolve_user_byok_llm(factory, user_id, job_id, "video_analysis")
                yt_provider, user_gemini_key = _resolve_user_youtube_and_gemini(factory, user_id)

            ordered_results = await run_gemini_video_course(
                factory=factory,
                job_id=job_id,
                user_id=user_id,
                course_id=course_id,
                video_ids=ordered_video_ids,
                initial_checkpoint=initial_cp,
                daily_target_minutes=daily_target,
                study_weekdays=study_weekdays,
                start_time_seconds=start_time_seconds,
                llm=video_llm,  # type: ignore[arg-type]
                inter_video_delay_seconds=inter_video_delay_seconds,
                transcript_extractor=transcript_extractor,
                youtube_client=yt_provider,
                user_gemini_api_key=user_gemini_key,
                coordinator=coordinator,
            )
        except TimeoutError as exc:
            logger.warning("Video processing job %s timed out: %s", job_id, exc)
            return _mark_job_failed(
                factory,
                job_id,
                user_id,
                course_id,
                "llm_timeout",
                "Video analysis timed out before completing. "
                "Click Retry to resume from checkpoint.",
                fallback_ran=_fallback_actually_ran(),
                primary_provider=_primary_slug(),
            )
        except (LLMError, YouTubeError) as exc:
            logger.warning(
                "Video processing job %s failed (%s): %s", job_id, exc.code, exc.message
            )
            return _mark_job_failed(
                factory,
                job_id,
                user_id,
                course_id,
                exc.code,
                exc.message,
                fallback_ran=_fallback_actually_ran(),
                primary_provider=_primary_slug(),
            )
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if isinstance(err_code, str) and err_code.startswith("byok_"):
                logger.warning("Video job %s blocked by BYOK (%s)", job_id, err_code)
                return _mark_job_failed(
                    factory,
                    job_id,
                    user_id,
                    course_id,
                    err_code,
                    getattr(exc, "message", str(exc)),
                )
            logger.exception("Video processing job %s failed unexpectedly", job_id)
            return _mark_job_failed(
                factory, job_id, user_id, course_id, "pipeline_error", str(exc)
            )
    else:

        def _save_checkpoint(cp: PipelineCheckpoint) -> None:
            with factory() as cp_db:
                cp_job = cp_db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
                if cp_job is None:
                    return
                existing_cp = dict(cp_job.checkpoint_data or {})
                cp_dump = cp.model_dump(mode="json")
                existing_events = existing_cp.get("provider_events")
                incoming_events = cp_dump.get("provider_events")
                merged_cp = dict(existing_cp)
                merged_cp.update(cp_dump)
                # Preserve out-of-band provider switch events written by _record_provider_switch;
                # PipelineCheckpoint.provider_events defaults to [] and would otherwise wipe them.
                if isinstance(existing_events, list) and existing_events and (
                    not isinstance(incoming_events, list)
                    or len(existing_events) >= len(incoming_events)
                ):
                    merged_cp["provider_events"] = list(existing_events)
                if existing_cp.get("used_fallback"):
                    merged_cp["used_fallback"] = True
                cp_job.checkpoint_data = merged_cp
                cp_job.cache_key = cp.cache_key
                stage_key = cp.current_stage
                if stage_key in JobStage._value2member_map_:
                    cp_job.stage = JobStage(stage_key)
                cp_job.progress_pct = _STAGE_PROGRESS.get(stage_key, cp_job.progress_pct)
                prov = cp.active_provider or "AI"
                if stage_key in ("generating_notes", "generating_quizzes"):
                    cp_job.message = (
                        f"Generating with {prov}: {stage_key.replace('_', ' ')} "
                        f"(Topic {cp.current_topic_index + 1}, "
                        f"Lesson {cp.current_lesson_index + 1})."
                    )
                else:
                    cp_job.message = f"Completed stage: {stage_key.replace('_', ' ')}."
                cp_db.commit()

        try:
            llm = (
                llm_factory()
                if llm_factory is not None
                else _resolve_user_byok_llm(factory, user_id, job_id, "transcript_pipeline")
            )
            runner = PipelineRunner(llm, on_stage_complete=_save_checkpoint)
            single_res = await runner.run(
                video_id=video_yt_id,
                title=video_title,
                transcript=transcript_data,
                video_duration_seconds=video_duration,
                chapters=chapters or None,
                checkpoint=saved_cp,
                course_id=str(course_id),
                job_id=str(job_id),
            )
            ordered_results = [(video_id, single_res)]
        except (LLMError, YouTubeError) as exc:
            return _mark_job_failed(
                factory,
                job_id,
                user_id,
                course_id,
                exc.code,
                exc.message,
                fallback_ran=_fallback_actually_ran(),
                primary_provider=_primary_slug(),
            )
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if isinstance(err_code, str) and err_code.startswith("byok_"):
                logger.warning("Transcript job %s blocked by BYOK (%s)", job_id, err_code)
                return _mark_job_failed(
                    factory,
                    job_id,
                    user_id,
                    course_id,
                    err_code,
                    getattr(exc, "message", str(exc)),
                )
            logger.exception("Processing job %s failed unexpectedly", job_id)
            return _mark_job_failed(
                factory, job_id, user_id, course_id, "pipeline_error", str(exc)
            )

    try:
        with factory() as done_db:
            done_job = done_db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
            done_course = CourseRepository(done_db).get_by_id(user_id, course_id)
            if done_job is None or done_course is None:
                return None
            v_repo = VideoRepository(done_db)
            video_results: list[tuple[Video, PipelineResult]] = []
            for v_id, v_res in ordered_results:
                v_row = v_repo.get_by_id(user_id, v_id)
                if v_row is not None:
                    video_results.append((v_row, v_res))
            done_job.stage = JobStage.SCHEDULING
            done_job.progress_pct = _STAGE_PROGRESS["scheduling"]
            persist_course_results(
                done_db,
                user_id=user_id,
                course=done_course,
                video_results=video_results,
                daily_target_minutes=daily_target,
                study_weekdays=study_weekdays,
            )
            done_job.status = JobStatus.COMPLETED
            done_job.stage = JobStage.COMPLETED
            done_job.progress_pct = 100
            done_job.message = "Course processing completed."
            done_job.completed_at = datetime.now(UTC)
            active_llm_ref = video_llm if transcript_data is None else llm
            prov_used = getattr(active_llm_ref, "last_provider_used", None)
            model_used = getattr(active_llm_ref, "last_model_used", None)
            fb_used = getattr(active_llm_ref, "last_used_fallback", None)
            if prov_used or model_used:
                cp_final = dict(done_job.checkpoint_data or {})
                if prov_used:
                    cp_final["provider_used"] = prov_used
                if model_used:
                    cp_final["model_used"] = model_used
                if fb_used is not None:
                    cp_final["used_fallback"] = bool(fb_used)
                done_job.checkpoint_data = cp_final
            done_db.commit()
            done_db.refresh(done_job)
            logger.info(
                "Completed processing job %s (course=%s) in %.2fs",
                job_id,
                course_id,
                time.monotonic() - run_started,
            )
            return done_job
    except Exception as exc:
        logger.exception("Persisting output for job %s failed", job_id)
        return _mark_job_failed(factory, job_id, user_id, course_id, "persist_error", str(exc))


def _mark_job_failed(
    factory: sessionmaker[Session],
    job_id: UUID,
    user_id: UUID,
    course_id: UUID,
    code: str,
    detail: str,
    *,
    fallback_ran: bool | None = None,
    primary_provider: str | None = None,
) -> ProcessingJob | None:
    with factory() as err_db:
        err_job = err_db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
        err_course = CourseRepository(err_db).get_by_id(user_id, course_id)
        if err_job is None:
            return None
        if fallback_ran is False:
            cp = dict(err_job.checkpoint_data or {})
            cp["used_fallback"] = False
            cp["last_failure_reason"] = code[:64]
            if primary_provider:
                cp["active_provider"] = primary_provider
            err_job.checkpoint_data = cp
        elif fallback_ran is True:
            cp = dict(err_job.checkpoint_data or {})
            cp["used_fallback"] = True
            cp["last_failure_reason"] = code[:64]
            err_job.checkpoint_data = cp
        err_job.status = JobStatus.FAILED
        err_job.stage = JobStage.FAILED
        err_job.error_code = code[:64]
        err_job.error_detail = detail
        err_job.message = detail[:500]
        if err_course is not None:
            err_course.status = CourseStatus.FAILED
            err_course.error_message = detail
        err_db.commit()
        err_db.refresh(err_job)
        return err_job


async def process_next_queued_job(
    *,
    session_factory: sessionmaker[Session] | None = None,
    llm_factory: LLMFactory | None = None,
    inter_video_delay_seconds: float = 0.0,
) -> ProcessingJob | None:
    """Pick the oldest QUEUED job and execute it."""
    factory = session_factory or get_sessionmaker()
    with factory() as db:
        next_job_id = db.scalar(
            select(ProcessingJob.id)
            .where(ProcessingJob.status == JobStatus.QUEUED)
            .order_by(ProcessingJob.created_at)
            .limit(1)
        )
    if next_job_id is None:
        return None
    return await run_job(
        next_job_id,
        session_factory=factory,
        llm_factory=llm_factory,
        inter_video_delay_seconds=inter_video_delay_seconds,
    )


def _run_rotation_reminders_safely(factory: sessionmaker[Session]) -> None:
    try:
        process_due_rotation_reminders(factory)
    except Exception:
        logger.exception("API key rotation reminder sweep failed; continuing worker loop.")


async def run_worker_loop(
    stop_event: asyncio.Event | None = None,
    *,
    config: WorkerConfig | None = None,
    session_factory: sessionmaker[Session] | None = None,
    llm_factory: LLMFactory | None = None,
) -> None:
    """Standalone polling loop recovering stale jobs and processing queued work."""
    cfg = config or WorkerConfig()
    factory = session_factory or get_sessionmaker()
    recover_stale_jobs(factory, config=cfg)
    _run_rotation_reminders_safely(factory)
    last_rotation_check = time.monotonic()
    while stop_event is None or not stop_event.is_set():
        now_mono = time.monotonic()
        if now_mono - last_rotation_check >= cfg.rotation_check_interval_seconds:
            _run_rotation_reminders_safely(factory)
            last_rotation_check = now_mono
        processed = await process_next_queued_job(
            session_factory=factory,
            llm_factory=llm_factory,
            inter_video_delay_seconds=cfg.inter_video_delay_seconds,
        )
        if processed is None:
            if stop_event is None:
                await asyncio.sleep(cfg.poll_interval_seconds)
            else:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=cfg.poll_interval_seconds)


def _install_signal_handlers(loop: asyncio.AbstractEventLoop, stop_event: asyncio.Event) -> None:
    """Register SIGINT/SIGTERM (and SIGBREAK on Windows) shutdown handlers."""

    def _trigger_shutdown(sig_name: str) -> None:
        if not stop_event.is_set():
            logger.info("Shutdown signal (%s) received; stopping job worker.", sig_name)
            stop_event.set()

    def _handle_stop(signum: int, _frame: object = None) -> None:
        try:
            sig_name = signal.Signals(signum).name
        except ValueError:
            sig_name = str(signum)
        if not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_trigger_shutdown, sig_name)

    signals = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGBREAK"):
        signals.append(signal.SIGBREAK)
    for sig in signals:
        try:
            loop.add_signal_handler(sig, _trigger_shutdown, sig.name)
        except NotImplementedError:
            signal.signal(sig, _handle_stop)


def _configure_worker_logging() -> None:
    if logging.getLogger().handlers:
        return
    settings = get_settings()
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _main(config: WorkerConfig | None = None) -> int:
    """CLI entrypoint for `python -m app.workers.job_worker`."""
    _configure_worker_logging()
    cfg = config or WorkerConfig()

    async def _run() -> None:
        stop_event = asyncio.Event()
        _install_signal_handlers(asyncio.get_running_loop(), stop_event)
        logger.info(
            "Kramet Learn job worker started "
            "(poll_interval=%.1fs, max_attempts=%d, stale_after=%ds).",
            cfg.poll_interval_seconds,
            cfg.max_attempts,
            cfg.stale_after_seconds,
        )
        await run_worker_loop(stop_event, config=cfg)

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        logger.info("Kramet Learn job worker interrupted; shutting down cleanly.")
    except Exception:
        logger.exception("Kramet Learn job worker terminated due to an unexpected error.")
        return 1
    else:
        logger.info("Kramet Learn job worker stopped cleanly.")
    finally:
        try:
            get_engine().dispose()
        except Exception:
            logger.exception("Failed to dispose database engine during worker shutdown.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
