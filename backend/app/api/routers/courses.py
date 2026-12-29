"""Course preview, creation, dedup, transcript upload, and topic/subtopic editing routes."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.routers.jobs import sanitize_public_checkpoint
from app.core.config import Settings, get_settings
from app.core.db import get_db
from app.core.errors import AppError, ConflictError, NotFoundError, ValidationError
from app.models.auth import User
from app.models.course import Course, CourseVideo, Playlist, Transcript, Video
from app.models.curriculum import Subtopic, Topic
from app.models.enums import CourseSourceType, CourseStatus, JobStage, JobStatus, TranscriptSource
from app.models.schedule import ProcessingJob
from app.providers.youtube import YouTubeProvider
from app.repositories.course import (
    CourseRepository,
    CourseVideoRepository,
    PlaylistRepository,
    TranscriptRepository,
    VideoRepository,
)
from app.repositories.curriculum import LessonRepository, SubtopicRepository, TopicRepository
from app.repositories.schedule import ProcessingJobRepository
from app.schemas.common import MessageResponse
from app.schemas.course import (
    CourseRead,
    CourseUpdateRequest,
    CourseVideoRead,
    TranscriptRead,
    VideoRead,
)
from app.schemas.curriculum import LessonRead, SubtopicRead, TopicRead
from app.schemas.schedule import ProcessingJobRead
from app.services.byok.service import BYOKService
from app.services.transcripts.extraction.errors import ExtractionError
from app.services.transcripts.extraction.node_runner import NodeExtractorRunner
from app.services.transcripts.extraction.strategies import OEmbedClient
from app.services.transcripts.parsers import detect_and_parse, parse_transcript
from app.services.transcripts.provider import TranscriptData, TranscriptParseError
from app.services.youtube.client import (
    PlaylistItemMetadata,
    PlaylistMetadata,
    PlaylistNotFoundError,
    VideoMetadata,
    YouTubeAPIError,
    YouTubeError,
)
from app.services.youtube.url_parser import (
    InvalidYouTubeURLError,
    ParsedYouTubeURL,
    parse_youtube_url,
)
from app.workers.job_worker import run_job

router = APIRouter(prefix="/courses", tags=["courses"])
logger = logging.getLogger(__name__)
MAX_TRANSCRIPT_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB safety limit


class CoursePreviewRequest(BaseModel):
    source_url: str = Field(min_length=1, max_length=1024)


class CourseCreatePayload(BaseModel):
    source_url: str = Field(min_length=1, max_length=1024)
    daily_target_minutes: int = Field(default=45, ge=5, le=600)
    study_weekdays: list[int] | None = None
    start_time_seconds: int = Field(default=0, ge=0)
    title_override: str | None = Field(default=None, max_length=300)
    regenerate: bool = False
    auto_start: bool = True


class TranscriptPastePayload(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_TRANSCRIPT_UPLOAD_BYTES)
    format: Literal["auto", "srt", "vtt", "plain_text"] = "auto"
    language: str = Field(default="en", max_length=16)


class PayloadTooLargeError(AppError):
    status_code = 413
    default_code = "payload_too_large"


class TopicCreatePayload(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    summary: str | None = None
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)
    video_id: UUID | None = None


class TopicPatchPayload(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=240)
    summary: str | None = None
    start_seconds: float | None = Field(default=None, ge=0)
    end_seconds: float | None = Field(default=None, gt=0)
    is_completed: bool | None = None


class SubtopicCreatePayload(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    summary: str | None = None
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)


class SubtopicPatchPayload(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=240)
    summary: str | None = None
    start_seconds: float | None = Field(default=None, ge=0)
    end_seconds: float | None = Field(default=None, gt=0)


def _find_existing_course(db: Session, user_id: UUID, canonical_url: str) -> Course | None:
    return db.scalar(
        select(Course)
        .where(Course.user_id == user_id, Course.source_url == canonical_url)
        .order_by(Course.created_at.desc())
        .limit(1)
    )


def _parse_url_or_422(raw_url: str) -> ParsedYouTubeURL:
    try:
        return parse_youtube_url(raw_url)
    except InvalidYouTubeURLError as exc:
        raise ValidationError(str(exc), code="invalid_youtube_url") from exc


def _yt_error_to_app_error(exc: YouTubeError) -> AppError:
    return AppError(exc.message, code=exc.code, status_code=exc.http_status)


def _source_enum(parsed_source: str, *, is_upload: bool) -> TranscriptSource:
    if parsed_source == "srt":
        return TranscriptSource.UPLOAD_SRT
    if parsed_source == "vtt":
        return TranscriptSource.UPLOAD_VTT
    return TranscriptSource.UPLOAD_TEXT if is_upload else TranscriptSource.MANUAL_PASTE


def _store_transcript(
    db: Session,
    user_id: UUID,
    course: Course,
    video: Video,
    parsed: TranscriptData,
    *,
    is_upload: bool,
) -> tuple[Transcript, ProcessingJob]:
    t_repo = TranscriptRepository(db)
    existing = t_repo.get_by_video_and_hash(user_id, video.id, parsed.transcript_hash)
    if existing is None:
        seg_dicts: list[dict[str, object]] = [
            {
                "index": s.index,
                "text": s.text,
                "start_seconds": s.start_seconds,
                "end_seconds": s.end_seconds,
            }
            for s in parsed.segments
        ]
        existing = t_repo.add(
            Transcript(
                user_id=user_id,
                video_id=video.id,
                source=_source_enum(parsed.source, is_upload=is_upload),
                language=parsed.language,
                has_timestamps=parsed.has_timestamps,
                content_hash=parsed.transcript_hash,
                raw_text=parsed.full_text,
                segments=seg_dicts,
                word_count=len(parsed.full_text.split()),
            )
        )
    if video.duration_seconds == 0 and parsed.duration_seconds:
        video.duration_seconds = int(parsed.duration_seconds)
        course.total_duration_seconds = max(course.total_duration_seconds, video.duration_seconds)

    job_repo = ProcessingJobRepository(db)
    prev_job = job_repo.get_latest_for_course(user_id, course.id)
    preserved_cp: dict[str, object] = {}
    if prev_job is not None and isinstance(prev_job.checkpoint_data, dict):
        if "study_weekdays" in prev_job.checkpoint_data:
            preserved_cp["study_weekdays"] = prev_job.checkpoint_data["study_weekdays"]
        if "start_time_seconds" in prev_job.checkpoint_data:
            preserved_cp["start_time_seconds"] = prev_job.checkpoint_data["start_time_seconds"]

    job = job_repo.add(
        ProcessingJob(
            user_id=user_id,
            course_id=course.id,
            stage=JobStage.QUEUED,
            status=JobStatus.QUEUED,
            progress_pct=0,
            message="Transcript uploaded; queued for curriculum generation.",
            checkpoint_data=preserved_cp or None,
        )
    )
    course.status = CourseStatus.PENDING
    course.error_message = None
    return existing, job


async def _fetch_public_video_metadata(video_id: str) -> VideoMetadata:
    """Fetch lightweight public video metadata via oEmbed without a YouTube Data API key."""
    oembed_meta, _ = await OEmbedClient().fetch_metadata(video_id)
    return VideoMetadata(
        video_id=video_id,
        title=(oembed_meta.title if oembed_meta and oembed_meta.title else video_id),
        description="",
        channel_title=(oembed_meta.author if oembed_meta and oembed_meta.author else ""),
        duration_seconds=0,
        thumbnail_url=(
            oembed_meta.thumbnail_url
            if oembed_meta and oembed_meta.thumbnail_url
            else f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
        ),
        published_at=None,
        chapters=[],
    )


async def _fetch_public_playlist_metadata(
    playlist_id: str,
    settings: Settings,
) -> PlaylistMetadata:
    """Fetch public playlist metadata and items via youtubei.js without a YouTube API key."""
    runner = NodeExtractorRunner(
        node_binary=settings.node_binary,
        extractor_dir=settings.transcript_extractor_dir,
        timeout_seconds=settings.transcript_extractor_timeout_seconds,
    )
    try:
        data = await runner.run_playlist(playlist_id=playlist_id)
    except ExtractionError as exc:
        if exc.code in ("video_unavailable", "playlist_empty"):
            raise PlaylistNotFoundError(exc.message) from exc
        raise YouTubeAPIError(exc.message) from exc

    return PlaylistMetadata(
        playlist_id=str(data.get("playlist_id") or playlist_id),
        title=str(data.get("title") or playlist_id),
        description=str(data.get("description") or ""),
        channel_title=str(data.get("channel_title") or ""),
        published_at=None,
        items=[
            PlaylistItemMetadata(
                video_id=str(item["video_id"]),
                title=str(item.get("title") or item["video_id"]),
                position=int(item.get("position", idx)),
                thumbnail_url=item.get("thumbnail_url"),
            )
            for idx, item in enumerate(data.get("items") or [])
        ],
    )


async def _resolve_video_metadata(
    client: YouTubeProvider | None, video_id: str
) -> VideoMetadata:
    if client is not None:
        return await client.get_video(video_id)
    return await _fetch_public_video_metadata(video_id)


async def _resolve_playlist_metadata(
    client: YouTubeProvider | None,
    playlist_id: str,
    settings: Settings,
) -> PlaylistMetadata:
    if client is not None:
        return await client.get_playlist(playlist_id)
    return await _fetch_public_playlist_metadata(playlist_id, settings)


@router.post("/preview")
async def preview_course(
    payload: CoursePreviewRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """Validate YouTube URL, check duplicates, and fetch metadata (API key optional)."""
    parsed = _parse_url_or_422(payload.source_url)
    existing = _find_existing_course(db, user.id, parsed.canonical_url)
    client = BYOKService(db, settings=settings).resolve_optional_youtube_provider(user.id)
    duplicate_course_id = str(existing.id) if existing else None
    try:
        if parsed.kind == "video" and parsed.video_id:
            meta = await _resolve_video_metadata(client, parsed.video_id)
            db.commit()
            return {
                "kind": "video",
                "canonical_url": parsed.canonical_url,
                "youtube_id": parsed.video_id,
                "title": meta.title,
                "description": meta.description,
                "channel_title": meta.channel_title,
                "duration_seconds": meta.duration_seconds,
                "thumbnail_url": meta.thumbnail_url,
                "published_at": meta.published_at,
                "chapter_count": len(meta.chapters),
                "duplicate_course_id": duplicate_course_id,
            }
        if parsed.playlist_id:
            p_meta = await _resolve_playlist_metadata(client, parsed.playlist_id, settings)
            db.commit()
            return {
                "kind": "playlist",
                "canonical_url": parsed.canonical_url,
                "youtube_id": parsed.playlist_id,
                "title": p_meta.title,
                "description": p_meta.description,
                "channel_title": p_meta.channel_title,
                "published_at": p_meta.published_at,
                "video_count": len(p_meta.items),
                "videos": [
                    {
                        "youtube_video_id": item.video_id,
                        "title": item.title,
                        "duration_seconds": 0,
                        "thumbnail_url": item.thumbnail_url,
                        "position": item.position,
                    }
                    for item in p_meta.items
                ],
                "duplicate_course_id": duplicate_course_id,
            }
    except YouTubeError as exc:
        raise _yt_error_to_app_error(exc) from exc
    raise ValidationError("Could not resolve YouTube URL", code="invalid_youtube_url")


@router.post("", status_code=201)
async def create_course(
    payload: CourseCreatePayload,
    background_tasks: BackgroundTasks,
    run_worker: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """Create a course from a YouTube URL with dedup check and auto-queued generation job."""
    parsed = _parse_url_or_422(payload.source_url)
    weekdays: list[int] | None = None
    if payload.study_weekdays is not None:
        weekdays = sorted({int(d) for d in payload.study_weekdays})
        if not weekdays or any(d < 0 or d > 6 for d in weekdays):
            raise ValidationError(
                "study_weekdays must contain integers from 0 (Mon) to 6 (Sun).",
                code="invalid_study_days",
            )
    effective_start = int(payload.start_time_seconds)
    if parsed.kind == "playlist" and effective_start > 0:
        raise ValidationError(
            "Starting point offset is only supported for single YouTube videos, not playlists.",
            code="invalid_start_time",
        )
    existing = _find_existing_course(db, user.id, parsed.canonical_url)
    if existing is not None and not payload.regenerate:
        latest_job = ProcessingJobRepository(db).get_latest_for_course(user.id, existing.id)
        raw_ex_start = (
            (latest_job.checkpoint_data or {}).get("start_time_seconds") if latest_job else None
        )
        existing_start = (
            int(str(raw_ex_start)) if isinstance(raw_ex_start, (int, float)) else 0
        )
        if existing_start == effective_start:
            return {
                "course": CourseRead.model_validate(existing).model_dump(mode="json"),
                "job": ProcessingJobRead.model_validate(latest_job).model_dump(mode="json")
                if latest_job is not None
                else None,
                "deduplicated": True,
            }

    byok_service = BYOKService(db, settings=settings)
    if settings.byok_enforce_setup:
        byok_service.require_setup_complete(user.id)
    client = byok_service.resolve_optional_youtube_provider(user.id)
    playlist_row: Playlist | None = None
    video_rows: list[Video] = []
    total_duration = 0
    title = payload.title_override or ""
    description: str | None = None
    channel_title: str | None = None
    thumbnail_url: str | None = None
    source_type = (
        CourseSourceType.PLAYLIST if parsed.kind == "playlist" else CourseSourceType.VIDEO
    )

    try:
        if parsed.kind == "video" and parsed.video_id:
            meta = await _resolve_video_metadata(client, parsed.video_id)
            if meta.duration_seconds > 0 and effective_start >= meta.duration_seconds:
                db.commit()
                raise ValidationError(
                    "Selected starting point must be shorter than the video duration.",
                    code="invalid_start_time",
                )
            title = title or meta.title or parsed.video_id
            description = meta.description or None
            channel_title = meta.channel_title or None
            thumbnail_url = meta.thumbnail_url
            total_duration = meta.duration_seconds
            v_repo = VideoRepository(db)
            video = v_repo.get_by_youtube_id(user.id, meta.video_id)
            if video is None:
                pub_at = None
                if meta.published_at:
                    try:
                        pub_at = datetime.fromisoformat(meta.published_at.replace("Z", "+00:00"))
                    except ValueError:
                        pub_at = None
                video = v_repo.add(
                    Video(
                        user_id=user.id,
                        youtube_video_id=meta.video_id,
                        source_url=parsed.canonical_url,
                        title=meta.title[:300],
                        description=meta.description or None,
                        channel_title=meta.channel_title or None,
                        thumbnail_url=meta.thumbnail_url,
                        duration_seconds=meta.duration_seconds,
                        published_at=pub_at,
                        chapters=[
                            {
                                "index": ch.index,
                                "title": ch.title,
                                "start_seconds": ch.start_seconds,
                                "end_seconds": ch.end_seconds,
                            }
                            for ch in meta.chapters
                        ],
                    )
                )
            video_rows.append(video)
        elif parsed.playlist_id:
            p_meta = await _resolve_playlist_metadata(client, parsed.playlist_id, settings)
            title = title or p_meta.title or parsed.playlist_id
            description = p_meta.description or None
            channel_title = p_meta.channel_title or None
            p_repo = PlaylistRepository(db)
            playlist_row = p_repo.get_by_youtube_id(user.id, p_meta.playlist_id)
            if playlist_row is None:
                playlist_row = p_repo.add(
                    Playlist(
                        user_id=user.id,
                        youtube_playlist_id=p_meta.playlist_id,
                        source_url=parsed.canonical_url,
                        title=p_meta.title[:300],
                        description=p_meta.description or None,
                        channel_title=p_meta.channel_title or None,
                        video_count=len(p_meta.items),
                    )
                )
            v_repo = VideoRepository(db)
            for item in p_meta.items:
                v_url = f"https://www.youtube.com/watch?v={item.video_id}"
                video = v_repo.get_by_youtube_id(user.id, item.video_id)
                if video is None:
                    video = v_repo.add(
                        Video(
                            user_id=user.id,
                            youtube_video_id=item.video_id,
                            source_url=v_url,
                            title=item.title[:300] or item.video_id,
                            thumbnail_url=item.thumbnail_url,
                        )
                    )
                if thumbnail_url is None and item.thumbnail_url:
                    thumbnail_url = item.thumbnail_url
                video_rows.append(video)
    except YouTubeError as exc:
        raise _yt_error_to_app_error(exc) from exc

    course = CourseRepository(db).add(
        Course(
            user_id=user.id,
            playlist_id=playlist_row.id if playlist_row else None,
            source_type=source_type,
            source_url=parsed.canonical_url,
            title=title[:300],
            description=description,
            thumbnail_url=thumbnail_url,
            channel_title=channel_title,
            status=CourseStatus.PENDING if payload.auto_start else CourseStatus.NEEDS_TRANSCRIPT,
            total_duration_seconds=total_duration,
            daily_target_minutes=payload.daily_target_minutes,
        )
    )
    cv_repo = CourseVideoRepository(db)
    for idx, video in enumerate(video_rows):
        cv_repo.add(
            CourseVideo(user_id=user.id, course_id=course.id, video_id=video.id, position=idx)
        )

    job_row: ProcessingJob | None = None
    if payload.auto_start:
        job_row = ProcessingJobRepository(db).add(
            ProcessingJob(
                user_id=user.id,
                course_id=course.id,
                stage=JobStage.QUEUED,
                status=JobStatus.QUEUED,
                progress_pct=0,
                message="Queued for transcript extraction and lesson generation.",
                checkpoint_data={
                    "analysis_mode": "gemini_video",
                    "daily_target_minutes": payload.daily_target_minutes,
                    "study_weekdays": weekdays,
                    "start_time_seconds": effective_start,
                    "playlist_order": [str(v.id) for v in video_rows],
                    "playlist_total_count": len(video_rows),
                    "playlist_completed_count": 0,
                    "completed_video_ids": [],
                },
            )
        )

    db.commit()
    db.refresh(course)
    if job_row is not None:
        db.refresh(job_row)
        logger.info(
            "Course %s created; queued processing job %s "
            "(run_worker=%s, start_time_seconds=%d, videos=%d)",
            course.id,
            job_row.id,
            run_worker,
            effective_start,
            len(video_rows),
        )
        if run_worker and settings.inline_job_execution:
            background_tasks.add_task(run_job, job_row.id)
    return {
        "course": CourseRead.model_validate(course).model_dump(mode="json"),
        "job": ProcessingJobRead.model_validate(job_row).model_dump(mode="json")
        if job_row is not None
        else None,
        "deduplicated": False,
    }


@router.get("", response_model=list[CourseRead])
def list_courses(
    status: CourseStatus | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[CourseRead]:
    rows = CourseRepository(db).list_by_status(user.id, status, limit=limit, offset=offset)
    return [CourseRead.model_validate(c) for c in rows]


@router.get("/{course_id}")
def get_course_detail(
    course_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    course = CourseRepository(db).get_or_raise(user.id, course_id)
    cv_links = CourseVideoRepository(db).list_for_course(user.id, course.id)
    v_repo = VideoRepository(db)
    videos_out = []
    for cv in cv_links:
        v = v_repo.get_by_id(user.id, cv.video_id)
        videos_out.append(
            CourseVideoRead(
                id=cv.id,
                course_id=cv.course_id,
                video_id=cv.video_id,
                position=cv.position,
                created_at=cv.created_at,
                updated_at=cv.updated_at,
                video=VideoRead.model_validate(v) if v else None,
            ).model_dump(mode="json")
        )
    topics = TopicRepository(db).list_for_course(user.id, course.id)
    subtopics = SubtopicRepository(db).list_for_course(user.id, course.id)
    lessons = LessonRepository(db).list_for_course(user.id, course.id)
    jobs = ProcessingJobRepository(db).list_for_course(user.id, course.id)

    subs_by_topic: dict[UUID, list[dict[str, object]]] = {}
    for s in subtopics:
        subs_by_topic.setdefault(s.topic_id, []).append(
            SubtopicRead.model_validate(s).model_dump(mode="json")
        )
    lessons_by_topic: dict[UUID, list[dict[str, object]]] = {}
    for ls in lessons:
        lessons_by_topic.setdefault(ls.topic_id, []).append(
            LessonRead.model_validate(ls).model_dump(mode="json")
        )

    topics_out = []
    for t in topics:
        data = TopicRead.model_validate(t).model_dump(mode="json")
        data["subtopics"] = subs_by_topic.get(t.id, [])
        data["lessons"] = lessons_by_topic.get(t.id, [])
        data["user_edited"] = t.prompt_version == "user-edited"
        topics_out.append(data)

    raw_latest_start = (
        (jobs[0].checkpoint_data or {}).get("start_time_seconds") if jobs else None
    )
    latest_start = (
        int(str(raw_latest_start)) if isinstance(raw_latest_start, (int, float)) else 0
    )
    jobs_out: list[dict[str, object]] = []
    for j in jobs:
        j_data = ProcessingJobRead.model_validate(j).model_dump(mode="json")
        j_data["checkpoint"] = sanitize_public_checkpoint(j.checkpoint_data)
        jobs_out.append(j_data)
    return {
        **CourseRead.model_validate(course).model_dump(mode="json"),
        "start_time_seconds": latest_start,
        "videos": videos_out,
        "topics": topics_out,
        "jobs": jobs_out,
    }


@router.patch("/{course_id}", response_model=CourseRead)
def update_course(
    course_id: UUID,
    payload: CourseUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CourseRead:
    course = CourseRepository(db).get_or_raise(user.id, course_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(course, field, value)
    db.commit()
    db.refresh(course)
    return CourseRead.model_validate(course)


@router.delete("/{course_id}", response_model=MessageResponse)
def delete_course(
    course_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    if not CourseRepository(db).delete_by_id(user.id, course_id):
        raise NotFoundError("Course not found", code="courses_not_found")
    db.commit()
    return MessageResponse(message="Course deleted.")


@router.post("/{course_id}/transcript", status_code=201)
def paste_transcript(
    course_id: UUID,
    payload: TranscriptPastePayload,
    background_tasks: BackgroundTasks,
    run_worker: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    if len(payload.content.encode("utf-8")) > MAX_TRANSCRIPT_UPLOAD_BYTES:
        raise PayloadTooLargeError(
            "Pasted transcript exceeds maximum allowed size of 5 MB.",
            code="transcript_too_large",
        )
    course = CourseRepository(db).get_or_raise(user.id, course_id)
    cv_links = CourseVideoRepository(db).list_for_course(user.id, course.id)
    if not cv_links:
        raise ValidationError("Course has no video attached", code="no_videos")
    video = VideoRepository(db).get_or_raise(user.id, cv_links[0].video_id)
    try:
        parsed = (
            detect_and_parse(payload.content, language=payload.language)
            if payload.format == "auto"
            else parse_transcript(payload.content, payload.format, language=payload.language)
        )
    except TranscriptParseError as exc:
        raise ValidationError(exc.message, code=exc.code) from exc

    transcript_row, job = _store_transcript(db, user.id, course, video, parsed, is_upload=False)
    db.commit()
    if run_worker and settings.inline_job_execution:
        background_tasks.add_task(run_job, job.id)
    return {
        "transcript": TranscriptRead.model_validate(transcript_row).model_dump(mode="json"),
        "job": ProcessingJobRead.model_validate(job).model_dump(mode="json"),
    }


@router.post("/{course_id}/transcript/upload", status_code=201)
async def upload_transcript_file(
    course_id: UUID,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    language: str = Form(default="en"),
    run_worker: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    course = CourseRepository(db).get_or_raise(user.id, course_id)
    cv_links = CourseVideoRepository(db).list_for_course(user.id, course.id)
    if not cv_links:
        raise ValidationError("Course has no video attached", code="no_videos")
    video = VideoRepository(db).get_or_raise(user.id, cv_links[0].video_id)

    raw_bytes = await file.read(MAX_TRANSCRIPT_UPLOAD_BYTES + 1)
    if len(raw_bytes) > MAX_TRANSCRIPT_UPLOAD_BYTES:
        raise PayloadTooLargeError(
            "Transcript file exceeds maximum allowed size of 5 MB.",
            code="file_too_large",
        )
    try:
        content = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError(
            "Transcript file must be UTF-8 encoded text.", code="invalid_encoding"
        ) from exc
    try:
        parsed = detect_and_parse(content, filename=file.filename, language=language)
    except TranscriptParseError as exc:
        raise ValidationError(exc.message, code=exc.code) from exc

    transcript_row, job = _store_transcript(db, user.id, course, video, parsed, is_upload=True)
    db.commit()
    if run_worker and settings.inline_job_execution:
        background_tasks.add_task(run_job, job.id)
    return {
        "transcript": TranscriptRead.model_validate(transcript_row).model_dump(mode="json"),
        "job": ProcessingJobRead.model_validate(job).model_dump(mode="json"),
    }


@router.post("/{course_id}/topics", status_code=201)
def create_topic(
    course_id: UUID,
    payload: TopicCreatePayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    course = CourseRepository(db).get_or_raise(user.id, course_id)
    if payload.end_seconds <= payload.start_seconds:
        raise ValidationError("end_seconds must be greater than start_seconds")
    vid = payload.video_id
    if vid is None:
        links = CourseVideoRepository(db).list_for_course(user.id, course.id)
        if not links:
            raise ValidationError("Course has no video attached", code="no_videos")
        vid = links[0].video_id
    else:
        VideoRepository(db).get_or_raise(user.id, vid)

    t_repo = TopicRepository(db)
    existing = t_repo.list_for_course(user.id, course.id)
    next_idx = max((t.order_index for t in existing), default=-1) + 1
    topic = t_repo.add(
        Topic(
            user_id=user.id,
            course_id=course.id,
            video_id=vid,
            title=payload.title.strip(),
            summary=payload.summary,
            order_index=next_idx,
            start_seconds=payload.start_seconds,
            end_seconds=payload.end_seconds,
            duration_seconds=payload.end_seconds - payload.start_seconds,
            prompt_version="user-edited",
        )
    )
    db.commit()
    db.refresh(topic)
    out = TopicRead.model_validate(topic).model_dump(mode="json")
    out["user_edited"] = True
    return out


@router.patch("/{course_id}/topics/{topic_id}")
def update_topic(
    course_id: UUID,
    topic_id: UUID,
    payload: TopicPatchPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    CourseRepository(db).get_or_raise(user.id, course_id)
    topic = TopicRepository(db).get_or_raise(user.id, topic_id)
    if topic.course_id != course_id:
        raise NotFoundError("Topic not found in course", code="topics_not_found")
    updates = payload.model_dump(exclude_unset=True)
    new_start = float(updates.get("start_seconds", topic.start_seconds))
    new_end = float(updates.get("end_seconds", topic.end_seconds))
    if new_end <= new_start:
        raise ValidationError("end_seconds must be greater than start_seconds")
    for k, v in updates.items():
        setattr(topic, k, v)
    topic.duration_seconds = new_end - new_start
    topic.prompt_version = "user-edited"
    db.commit()
    db.refresh(topic)
    out = TopicRead.model_validate(topic).model_dump(mode="json")
    out["user_edited"] = True
    return out


@router.delete("/{course_id}/topics/{topic_id}", response_model=MessageResponse)
def delete_topic(
    course_id: UUID,
    topic_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    CourseRepository(db).get_or_raise(user.id, course_id)
    topic = TopicRepository(db).get_or_raise(user.id, topic_id)
    if topic.course_id != course_id:
        raise NotFoundError("Topic not found in course", code="topics_not_found")
    db.delete(topic)
    db.commit()
    return MessageResponse(message="Topic deleted.")


@router.post("/{course_id}/topics/{topic_id}/subtopics", status_code=201)
def create_subtopic(
    course_id: UUID,
    topic_id: UUID,
    payload: SubtopicCreatePayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    CourseRepository(db).get_or_raise(user.id, course_id)
    topic = TopicRepository(db).get_or_raise(user.id, topic_id)
    if topic.course_id != course_id:
        raise NotFoundError("Topic not found in course", code="topics_not_found")
    if payload.end_seconds <= payload.start_seconds:
        raise ValidationError("end_seconds must be greater than start_seconds")
    s_repo = SubtopicRepository(db)
    existing = s_repo.list_for_topic(user.id, topic.id)
    next_idx = max((s.order_index for s in existing), default=-1) + 1
    sub = s_repo.add(
        Subtopic(
            user_id=user.id,
            course_id=course_id,
            topic_id=topic.id,
            video_id=topic.video_id,
            title=payload.title.strip(),
            summary=payload.summary,
            order_index=next_idx,
            start_seconds=payload.start_seconds,
            end_seconds=payload.end_seconds,
            duration_seconds=payload.end_seconds - payload.start_seconds,
        )
    )
    topic.prompt_version = "user-edited"
    db.commit()
    db.refresh(sub)
    out = SubtopicRead.model_validate(sub).model_dump(mode="json")
    out["user_edited"] = True
    return out


@router.patch("/{course_id}/topics/{topic_id}/subtopics/{subtopic_id}")
def update_subtopic(
    course_id: UUID,
    topic_id: UUID,
    subtopic_id: UUID,
    payload: SubtopicPatchPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    CourseRepository(db).get_or_raise(user.id, course_id)
    topic = TopicRepository(db).get_or_raise(user.id, topic_id)
    sub = SubtopicRepository(db).get_or_raise(user.id, subtopic_id)
    if topic.course_id != course_id or sub.topic_id != topic_id:
        raise NotFoundError("Subtopic not found", code="subtopics_not_found")
    updates = payload.model_dump(exclude_unset=True)
    new_start = float(updates.get("start_seconds", sub.start_seconds))
    new_end = float(updates.get("end_seconds", sub.end_seconds))
    if new_end <= new_start:
        raise ValidationError("end_seconds must be greater than start_seconds")
    for k, v in updates.items():
        setattr(sub, k, v)
    sub.duration_seconds = new_end - new_start
    topic.prompt_version = "user-edited"
    db.commit()
    db.refresh(sub)
    out = SubtopicRead.model_validate(sub).model_dump(mode="json")
    out["user_edited"] = True
    return out


@router.delete(
    "/{course_id}/topics/{topic_id}/subtopics/{subtopic_id}",
    response_model=MessageResponse,
)
def delete_subtopic(
    course_id: UUID,
    topic_id: UUID,
    subtopic_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    CourseRepository(db).get_or_raise(user.id, course_id)
    topic = TopicRepository(db).get_or_raise(user.id, topic_id)
    sub = SubtopicRepository(db).get_or_raise(user.id, subtopic_id)
    if topic.course_id != course_id or sub.topic_id != topic_id:
        raise ConflictError("Subtopic does not belong to topic", code="subtopics_not_found")
    db.delete(sub)
    topic.prompt_version = "user-edited"
    db.commit()
    return MessageResponse(message="Subtopic deleted.")
