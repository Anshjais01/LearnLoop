"""Processing job status, SSE progress stream, and retry routes."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy.orm import Session
from sse_starlette.sse import EventSourceResponse

from app.api.deps import get_current_user
from app.core.config import Settings, get_settings
from app.core.db import get_db, get_sessionmaker
from app.core.errors import ConflictError
from app.models.auth import User
from app.models.enums import JobStatus
from app.repositories.schedule import ProcessingJobRepository
from app.schemas.schedule import ProcessingJobRead
from app.workers.job_worker import run_job

router = APIRouter(prefix="/jobs", tags=["jobs"])
logger = logging.getLogger(__name__)

_TERMINAL_STATUSES = {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}
SSE_POLL_INTERVAL_SECONDS = 0.5
SSE_MAX_DURATION_SECONDS = 600.0
SSE_HEARTBEAT_INTERVAL_SECONDS = 15.0
SSE_QUEUE_STALL_WARNING_SECONDS = 20.0


_PUBLIC_CHECKPOINT_KEYS = (
    "analysis_mode",
    "start_time_seconds",
    "playlist_total_count",
    "playlist_completed_count",
    "completed_video_ids",
    "playlist_order",
    "active_provider",
    "provider_used",
    "model_used",
    "used_fallback",
    "current_topic_index",
    "current_lesson_index",
    "completed_topics",
    "completed_lessons",
    "pending_units",
    "provider_by_unit",
    "provider_events",
    "last_failure_reason",
    "last_successful_checkpoint",
    "transcript_extraction",
)


def sanitize_public_checkpoint(
    checkpoint_data: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return allowlisted public checkpoint fields safe for API responses."""
    if not checkpoint_data:
        return None
    summary = {k: checkpoint_data[k] for k in _PUBLIC_CHECKPOINT_KEYS if k in checkpoint_data}
    return summary or None


def serialize_job_with_checkpoint(job: object) -> dict[str, object]:
    """Serialize ProcessingJob with a compact public checkpoint summary."""
    from app.models.schedule import ProcessingJob

    assert isinstance(job, ProcessingJob)
    data = ProcessingJobRead.model_validate(job).model_dump(mode="json")
    data["checkpoint"] = sanitize_public_checkpoint(job.checkpoint_data)
    return data


@router.get("/{job_id}")
def get_job_status(
    job_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    job = ProcessingJobRepository(db).get_or_raise(user.id, job_id)
    return serialize_job_with_checkpoint(job)


@router.get("/{job_id}/stream")
async def stream_job_progress(
    job_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> EventSourceResponse:
    # Verify ownership before starting SSE stream.
    ProcessingJobRepository(db).get_or_raise(user.id, job_id)
    user_id = user.id

    async def event_generator() -> AsyncIterator[dict[str, str]]:
        factory = get_sessionmaker()
        last_signature: tuple[str, str, int, str | None, object] | None = None
        started = time.monotonic()
        last_emit = started
        queue_warning_sent = False
        while (time.monotonic() - started) < SSE_MAX_DURATION_SECONDS:
            with factory() as poll_db:
                job = ProcessingJobRepository(poll_db).get_by_id(user_id, job_id)
                if job is None:
                    yield {"event": "error", "data": json.dumps({"message": "Job not found"})}
                    return
                payload = serialize_job_with_checkpoint(job)
                sig = (
                    job.status.value,
                    job.stage.value,
                    job.progress_pct,
                    job.message,
                    (job.checkpoint_data or {}).get("playlist_completed_count"),
                )
                status = job.status
                attempts = job.attempts
                ref_time = job.updated_at or job.created_at
            now = time.monotonic()
            if sig != last_signature:
                yield {"event": "progress", "data": json.dumps(payload)}
                last_signature = sig
                last_emit = now
            if status in _TERMINAL_STATUSES:
                yield {"event": "done", "data": json.dumps(payload)}
                return
            if not queue_warning_sent and status == JobStatus.QUEUED and attempts == 0:
                ref_utc = ref_time if ref_time.tzinfo is not None else ref_time.replace(tzinfo=UTC)
                waited_s = (datetime.now(UTC) - ref_utc).total_seconds()
                if waited_s >= SSE_QUEUE_STALL_WARNING_SECONDS:
                    logger.warning(
                        "Job %s has remained queued with 0 attempts for %.0fs", job_id, waited_s
                    )
                    yield {
                        "event": "warning",
                        "data": json.dumps(
                            {
                                "code": "job_queue_stalled",
                                "message": (
                                    "Job is still queued and has not been claimed by a worker yet. "
                                    "Ensure the background worker is running or click Retry."
                                ),
                                "waited_seconds": int(waited_s),
                            }
                        ),
                    }
                    queue_warning_sent = True
                    last_emit = now
            elif (now - last_emit) >= SSE_HEARTBEAT_INTERVAL_SECONDS:
                yield {"comment": "keepalive"}
                last_emit = now
            await asyncio.sleep(SSE_POLL_INTERVAL_SECONDS)

        yield {
            "event": "timeout",
            "data": json.dumps(
                {
                    "code": "stream_timeout",
                    "message": (
                        "Live progress stream timed out while the job is still running. "
                        "Status polling will continue automatically."
                    ),
                }
            ),
        }

    return EventSourceResponse(event_generator())


@router.post("/{job_id}/retry")
def retry_job(
    job_id: UUID,
    background_tasks: BackgroundTasks,
    run_worker: bool = Query(default=True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    job = ProcessingJobRepository(db).get_or_raise(user.id, job_id)
    if job.status not in (JobStatus.FAILED, JobStatus.PAUSED, JobStatus.CANCELLED):
        raise ConflictError(
            f"Only failed, paused, or cancelled jobs can be retried (current: {job.status.value}).",
            code="job_not_retryable",
        )
    job.status = JobStatus.QUEUED
    job.error_code = None
    job.error_detail = None
    job.message = "Queued for retry."
    cp = dict(job.checkpoint_data or {})
    cp["transcript_force_refresh"] = True
    job.checkpoint_data = cp
    db.commit()
    db.refresh(job)
    if run_worker and settings.inline_job_execution:
        background_tasks.add_task(run_job, job.id)
    return serialize_job_with_checkpoint(job)
