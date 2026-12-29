"""Workflow integration tests for transcript-first routing, fallbacks, and playlists."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import TypeVar
from uuid import UUID, uuid4

import pytest
from app.api.routers.jobs import serialize_job_with_checkpoint
from app.core.db import Base, create_db_engine, get_sessionmaker
from app.models.auth import User
from app.models.course import Course, CourseVideo, Transcript, Video
from app.models.enums import CourseStatus, JobStage, JobStatus, TranscriptSource
from app.models.schedule import ProcessingJob
from app.repositories.course import TranscriptRepository
from app.services.llm.provider import LLMError, LLMResult, TokenUsage
from app.services.pipeline.types import (
    ChunkOutline,
    LessonNote,
    NoteKeyTerm,
    QuizDraft,
    QuizQuestionCandidate,
    RawSubtopic,
    RawTopic,
    ReconciledOutline,
)
from app.services.transcripts.extraction import (
    ExtractedSegment,
    ExtractedVideo,
    ExtractionError,
    TranscriptQuality,
)
from app.services.transcripts.provider import compute_transcript_hash
from app.workers.job_worker import run_job
from app.workers.video_mode import _persist_fallback_transcript, run_gemini_video_course
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

T = TypeVar("T", bound=BaseModel)


def _fake_structured[T: BaseModel](schema: type[T]) -> T:
    if schema is ChunkOutline:
        val: BaseModel = ChunkOutline(
            chunk_index=0,
            topics=[
                RawTopic(
                    title="Intro",
                    summary="Overview",
                    start_seconds=0.0,
                    end_seconds=120.0,
                    subtopics=[
                        RawSubtopic(title="Basics", start_seconds=0.0, end_seconds=120.0)
                    ],
                )
            ],
        )
    elif schema is ReconciledOutline:
        val = ReconciledOutline(
            course_summary="Course summary",
            topics=[
                RawTopic(
                    title="Intro",
                    summary="Overview",
                    start_seconds=0.0,
                    end_seconds=120.0,
                    subtopics=[
                        RawSubtopic(title="Basics", start_seconds=0.0, end_seconds=120.0)
                    ],
                )
            ],
        )
    elif schema is LessonNote:
        val = LessonNote(
            title="Intro Notes",
            summary="Grounded notes",
            key_points=["Point 1"],
            key_terms=[NoteKeyTerm(term="Term", definition="Def", timestamp_seconds=5.0)],
            recap="Recap",
        )
    elif schema is QuizDraft:
        val = QuizDraft(
            questions=[
                QuizQuestionCandidate(
                    question="What is covered?",
                    options=["Intro", "Other"],
                    correct_index=0,
                    explanation="Covered in intro.",
                    evidence_quote="word0 word1 word2",
                    evidence_timestamp=5.0,
                )
            ]
        )
    else:
        raise AssertionError(f"Unexpected schema: {schema}")
    return schema.model_validate(val.model_dump())


class _FakeGeminiLLM:
    provider_slug = "gemini"
    model_name = "gemini-2.5-flash"
    supports_video_url = True

    def __init__(self) -> None:
        self.structured_calls = 0
        self.video_calls = 0

    async def generate_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        return LLMResult(value="ok", model=self.model_name, usage=TokenUsage())

    async def generate_structured(
        self,
        schema: type[T],
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        self.structured_calls += 1
        return LLMResult(value=_fake_structured(schema), model=self.model_name, usage=TokenUsage())

    async def generate_structured_from_video(
        self,
        schema: type[T],
        video_url: str,
        prompt: str,
        system: str | None = None,
        *,
        start_seconds: int | None = None,
        end_seconds: int | None = None,
        fps: float | None = None,
        max_tokens: int = 8192,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        self.video_calls += 1
        return LLMResult(value=_fake_structured(schema), model=self.model_name, usage=TokenUsage())

    async def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        yield "ok"


class _FakeGroqLikeWrapper:
    """Mimics FallbackBYOKLLMProvider wrapping Groq (has method, supports_video_url=False)."""

    provider_slug = "groq"
    model_name = "llama-3.3-70b-versatile"
    supports_video_url = False

    def __init__(self) -> None:
        self.structured_calls = 0

    async def generate_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        return LLMResult(value="ok", model=self.model_name, usage=TokenUsage())

    async def generate_structured(
        self,
        schema: type[T],
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        self.structured_calls += 1
        return LLMResult(value=_fake_structured(schema), model=self.model_name, usage=TokenUsage())

    async def generate_structured_from_video(
        self, *args: object, **kwargs: object
    ) -> LLMResult[object]:
        err = LLMError("Non-video provider")
        err.code = "llm_video_provider_required"
        err.http_status = 422
        raise err

    async def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        yield "ok"


class _FakeExtractor:
    def __init__(self, responses: dict[str, ExtractedVideo | ExtractionError]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, int | None, bool]] = []

    async def get_transcript(
        self,
        youtube_video_id: str,
        *,
        language: str = "en",
        known_duration_seconds: int | None = None,
        force_refresh: bool = False,
    ) -> ExtractedVideo:
        self.calls.append((youtube_video_id, known_duration_seconds, force_refresh))
        item = self._responses[youtube_video_id]
        if isinstance(item, ExtractionError):
            raise item
        return item


def _extracted_video(yt_id: str, *, classification: str = "valid") -> ExtractedVideo:
    text = " ".join(f"word{i}" for i in range(50))
    return ExtractedVideo(
        video_id=yt_id,
        title="Extracted Title",
        author="Channel",
        thumbnail_url=None,
        duration_seconds=120,
        transcript_text=text,
        transcript_segments=[ExtractedSegment(text=text, start_time=0.0, duration=110.0)],
        chapters=[],
        extraction_provider="youtubei_js",
        language="en",
        transcript_available=True,
        quality=TranscriptQuality(
            classification=classification,  # type: ignore[arg-type]
            word_count=50,
            segment_count=1,
            valid_timestamp_ratio=1.0,
            duplicate_ratio=0.0,
            coverage_ratio=0.3 if classification == "incomplete" else 0.92,
        ),
    )


def _seed_course(
    tmp_path: Path,
    yt_ids: list[str],
    *,
    durations: list[int] | None = None,
) -> tuple[sessionmaker[Session], UUID, UUID, UUID, list[UUID]]:
    engine = create_db_engine(f"sqlite:///{(tmp_path / f'wf_{uuid4().hex[:6]}.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(engine)
    durs = durations or [120] * len(yt_ids)
    with factory() as db:
        user = User(email=f"wf-{uuid4().hex[:6]}@example.com", password_hash="h", display_name="U")
        db.add(user)
        db.flush()
        course = Course(
            user_id=user.id,
            source_url=f"https://www.youtube.com/watch?v={yt_ids[0]}",
            title="Test Course",
            status=CourseStatus.PENDING,
            total_duration_seconds=sum(durs),
        )
        db.add(course)
        db.flush()
        vid_ids: list[UUID] = []
        for idx, (yt_id, dur) in enumerate(zip(yt_ids, durs, strict=True)):
            video = Video(
                user_id=user.id,
                youtube_video_id=yt_id,
                source_url=f"https://www.youtube.com/watch?v={yt_id}",
                title=f"Video {idx + 1}",
                duration_seconds=dur,
            )
            db.add(video)
            db.flush()
            db.add(
                CourseVideo(user_id=user.id, course_id=course.id, video_id=video.id, position=idx)
            )
            vid_ids.append(video.id)
        job = ProcessingJob(
            user_id=user.id,
            course_id=course.id,
            stage=JobStage.QUEUED,
            status=JobStatus.QUEUED,
            progress_pct=0,
        )
        db.add(job)
        db.commit()
        return factory, user.id, course.id, job.id, vid_ids


@pytest.mark.asyncio
async def test_transcript_first_skips_gemini_video_call(tmp_path: Path) -> None:
    factory, user_id, course_id, job_id, vid_ids = _seed_course(tmp_path, ["vid00000001"])
    llm = _FakeGeminiLLM()
    extractor = _FakeExtractor({"vid00000001": _extracted_video("vid00000001")})

    results = await run_gemini_video_course(
        factory=factory,
        job_id=job_id,
        user_id=user_id,
        course_id=course_id,
        video_ids=vid_ids,
        initial_checkpoint={},
        daily_target_minutes=45,
        study_weekdays=None,
        llm=llm,
        transcript_extractor=extractor,  # type: ignore[arg-type]
    )
    assert len(results) == 1
    assert results[0][1].analysis_mode == "transcript"
    assert llm.video_calls == 0
    assert llm.structured_calls > 0
    with factory() as db:
        job = db.get(ProcessingJob, job_id)
        assert job is not None
        assert job.checkpoint_data["analysis_mode"] == "transcript"


@pytest.mark.asyncio
async def test_gemini_video_fallback_runs_when_extraction_fails(tmp_path: Path) -> None:
    factory, user_id, course_id, job_id, vid_ids = _seed_course(
        tmp_path, ["vid00000002"], durations=[0]
    )
    llm = _FakeGeminiLLM()
    extractor = _FakeExtractor(
        {"vid00000002": ExtractionError("captions_unavailable", "No captions")}
    )

    results = await run_gemini_video_course(
        factory=factory,
        job_id=job_id,
        user_id=user_id,
        course_id=course_id,
        video_ids=vid_ids,
        initial_checkpoint={},
        daily_target_minutes=45,
        study_weekdays=None,
        llm=llm,
        transcript_extractor=extractor,  # type: ignore[arg-type]
    )
    assert len(results) == 1
    assert llm.video_calls > 0
    # Verify real duration (None when DB has 0), NEVER synthetic 600s!
    assert extractor.calls[0][1] is None
    with factory() as db:
        job = db.get(ProcessingJob, job_id)
        assert job is not None
        assert job.checkpoint_data["analysis_mode"] == "gemini_video"


@pytest.mark.asyncio
async def test_non_gemini_provider_works_with_transcript_and_fails_without(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Case 1: valid transcript exists -> Groq-like wrapper succeeds!
    f1, _u1, _c1, j1, _v1 = _seed_course(tmp_path, ["groq0000001"])
    groq_llm = _FakeGroqLikeWrapper()
    ex_ok = _FakeExtractor({"groq0000001": _extracted_video("groq0000001")})
    monkeypatch.setattr(
        "app.workers.video_mode.build_default_transcript_extractor",
        lambda *_a, **_kw: ex_ok,
    )
    done = await run_job(j1, session_factory=f1, llm_factory=lambda: groq_llm)  # type: ignore[arg-type,return-value]
    assert done is not None and done.status == JobStatus.COMPLETED
    assert groq_llm.structured_calls > 0

    # Case 2: incomplete transcript -> Groq-like accepts it (does NOT misclassify as video-capable)!
    f2, _u2, _c2, j2, _v2 = _seed_course(tmp_path, ["groq0000002"])
    groq_llm2 = _FakeGroqLikeWrapper()
    ex_partial = _FakeExtractor(
        {"groq0000002": _extracted_video("groq0000002", classification="incomplete")}
    )
    monkeypatch.setattr(
        "app.workers.video_mode.build_default_transcript_extractor",
        lambda *_a, **_kw: ex_partial,
    )
    done2 = await run_job(j2, session_factory=f2, llm_factory=lambda: groq_llm2)  # type: ignore[arg-type,return-value]
    assert done2 is not None and done2.status == JobStatus.COMPLETED

    # Case 3: no transcript & extraction failed -> preserves real extraction error code.
    f3, _u3, _c3, j3, _v3 = _seed_course(tmp_path, ["groq0000003"])
    ex_fail = _FakeExtractor(
        {"groq0000003": ExtractionError("captions_unavailable", "No captions")}
    )
    monkeypatch.setattr(
        "app.workers.video_mode.build_default_transcript_extractor",
        lambda *_a, **_kw: ex_fail,
    )
    done3 = await run_job(j3, session_factory=f3, llm_factory=lambda: _FakeGroqLikeWrapper())  # type: ignore[arg-type,return-value]
    assert done3 is not None and done3.status == JobStatus.FAILED
    assert done3.error_code == "captions_unavailable"
    assert "No usable transcript was available" not in (done3.error_detail or "")


@pytest.mark.asyncio
async def test_playlist_mixed_mode_and_retry_processes_all_videos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory, user_id, _course_id, job_id, vid_ids = _seed_course(
        tmp_path, ["play0000001", "play0000002"]
    )
    # Pre-seed an UNOFFICIAL transcript on video 1 ONLY (reproduces old latent bug!).
    with factory() as db:
        txt = " ".join(f"tok{i}" for i in range(40))
        db.add(
            Transcript(
                user_id=user_id,
                video_id=vid_ids[0],
                source=TranscriptSource.UNOFFICIAL,
                language="en",
                has_timestamps=True,
                content_hash=compute_transcript_hash(txt),
                raw_text=txt,
                segments=[{"index": 0, "text": txt, "start_seconds": 0.0, "end_seconds": 110.0}],
                word_count=40,
            )
        )
        db.commit()

    llm = _FakeGeminiLLM()
    monkeypatch.setattr(
        "app.workers.video_mode.build_default_transcript_extractor",
        lambda *_a, **_kw: None,
    )
    done = await run_job(job_id, session_factory=factory, llm_factory=lambda: llm)  # type: ignore[arg-type,return-value]
    assert done is not None and done.status == JobStatus.COMPLETED
    # Video 1 used transcript, Video 2 used Gemini video -> BOTH processed, mode='mixed'!
    assert llm.video_calls > 0
    assert llm.structured_calls > 0
    assert done.checkpoint_data["playlist_completed_count"] == 2
    assert done.checkpoint_data["analysis_mode"] == "mixed"


def test_user_uploaded_transcript_priority_over_unofficial(tmp_path: Path) -> None:
    factory, user_id, _course_id, _job_id, vid_ids = _seed_course(tmp_path, ["prio0000001"])
    with factory() as db:
        db.add(
            Transcript(
                user_id=user_id,
                video_id=vid_ids[0],
                source=TranscriptSource.UPLOAD_SRT,
                language="en",
                has_timestamps=True,
                content_hash=compute_transcript_hash("uploaded text"),
                raw_text="uploaded text",
                segments=[],
                word_count=2,
            )
        )
        db.flush()
        db.add(
            Transcript(
                user_id=user_id,
                video_id=vid_ids[0],
                source=TranscriptSource.UNOFFICIAL,
                language="en",
                has_timestamps=True,
                content_hash=compute_transcript_hash("unofficial text"),
                raw_text="unofficial text",
                segments=[],
                word_count=2,
            )
        )
        db.commit()

        chosen = TranscriptRepository(db).get_preferred_for_video(user_id, vid_ids[0])
        assert chosen is not None
        assert chosen.source == TranscriptSource.UPLOAD_SRT
        assert chosen.raw_text == "uploaded text"


def test_persist_fallback_transcript_handles_duplicate_safely(tmp_path: Path) -> None:
    factory, user_id, _course_id, _job_id, vid_ids = _seed_course(tmp_path, ["dup00000001"])
    tx_data = _extracted_video("dup00000001").to_transcript_data()
    _persist_fallback_transcript(factory, user_id=user_id, video_id=vid_ids[0], transcript=tx_data)
    _persist_fallback_transcript(factory, user_id=user_id, video_id=vid_ids[0], transcript=tx_data)
    with factory() as db:
        rows = db.query(Transcript).filter_by(video_id=vid_ids[0]).all()
        assert len(rows) == 1


def test_retry_checkpoint_public_contract_hides_private_force_refresh(tmp_path: Path) -> None:
    factory, _user_id, _course_id, job_id, _vid_ids = _seed_course(tmp_path, ["rty00000001"])
    with factory() as db:
        job = db.get(ProcessingJob, job_id)
        assert job is not None
        job.checkpoint_data = {"analysis_mode": "transcript", "transcript_force_refresh": True}
        db.commit()
        db.refresh(job)
        public = serialize_job_with_checkpoint(job)
        cp = public["checkpoint"]
        assert isinstance(cp, dict)
        assert cp["analysis_mode"] == "transcript"
        assert "transcript_force_refresh" not in cp
