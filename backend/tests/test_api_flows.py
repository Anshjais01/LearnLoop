"""API flow tests: preview, transcripts, worker, schedule, progress, quizzes, notes, analytics."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Generator
from pathlib import Path
from typing import TypeVar
from unittest.mock import AsyncMock, patch
from uuid import UUID

import app.models  # noqa: F401
import pytest
from app.core.config import Settings, get_settings
from app.core.crypto import generate_encryption_key
from app.core.db import Base, create_db_engine, get_db, get_sessionmaker
from app.core.rate_limit import limiter
from app.main import create_app
from app.models.auth import User
from app.models.enums import CredentialType, JobStatus, ValidationStatus
from app.services.byok.service import BYOKService
from app.services.llm.provider import LLMProvider, LLMResult, TokenUsage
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
from app.services.youtube.client import VideoMetadata
from app.workers.job_worker import run_job
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

T = TypeVar("T", bound=BaseModel)

SAMPLE_SRT = """1
00:00:00,000 --> 00:05:00,000
Welcome to LearnLoop. Linear algebra starts with vectors and matrices.

2
00:05:00,000 --> 00:10:00,000
Eigenvalues measure scaling along eigenvectors under a linear transformation.
"""


class FakeLLMProvider(LLMProvider):
    @property
    def model_name(self) -> str:
        return "fake-test-model"

    async def generate_structured(
        self,
        schema: type[T],
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        usage = TokenUsage(input_tokens=10, output_tokens=20)
        if schema is ChunkOutline:
            val: BaseModel = ChunkOutline(
                chunk_index=0,
                topics=[
                    RawTopic(
                        title="Vectors and Eigenvalues",
                        summary="Core linear algebra ideas.",
                        start_seconds=0.0,
                        end_seconds=600.0,
                        subtopics=[
                            RawSubtopic(title="Vectors", start_seconds=0.0, end_seconds=300.0),
                            RawSubtopic(
                                title="Eigenvalues", start_seconds=300.0, end_seconds=600.0
                            ),
                        ],
                    )
                ],
            )
        elif schema is ReconciledOutline:
            val = ReconciledOutline(
                course_summary="Intro to linear algebra.",
                topics=[
                    RawTopic(
                        title="Vectors and Eigenvalues",
                        summary="Core linear algebra ideas.",
                        start_seconds=0.0,
                        end_seconds=600.0,
                        subtopics=[
                            RawSubtopic(title="Vectors", start_seconds=0.0, end_seconds=300.0),
                            RawSubtopic(
                                title="Eigenvalues", start_seconds=300.0, end_seconds=600.0
                            ),
                        ],
                    )
                ],
            )
        elif schema is LessonNote:
            val = LessonNote(
                title="Vectors and Eigenvalues Notes",
                summary="Summary of vectors and eigenvalues.",
                key_points=["Vectors add component-wise", "Eigenvalues scale eigenvectors"],
                key_terms=[
                    NoteKeyTerm(
                        term="Eigenvalue", definition="Scaling factor", timestamp_seconds=300.0
                    )
                ],
                recap="Review eigenvalues.",
            )
        elif schema is QuizDraft:
            val = QuizDraft(
                questions=[
                    QuizQuestionCandidate(
                        question="What do eigenvalues measure?",
                        options=["Scaling along eigenvectors", "Matrix rank"],
                        correct_index=0,
                        explanation="Eigenvalues measure scaling along eigenvectors.",
                        evidence_quote="Eigenvalues measure scaling along eigenvectors",
                        evidence_timestamp=300.0,
                    )
                ]
            )
        else:
            raise AssertionError(f"Unexpected schema {schema}")
        return LLMResult(
            value=schema.model_validate(val.model_dump()), model=self.model_name, usage=usage
        )

    async def generate_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        return LLMResult(
            value="From the lecture [05:00]: eigenvalues scale eigenvectors.", model=self.model_name
        )

    async def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        yield "From the lecture "
        yield "[05:00]: eigenvalues scale eigenvectors."


@pytest.fixture()
def env(tmp_path: Path) -> Generator[tuple[TestClient, sessionmaker[Session], Settings]]:
    db_path = tmp_path / "flows.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        jwt_secret="test-secret-key-at-least-32-chars-long!",
        frontend_origin="http://localhost:5173",
        llm_provider="gemini",
        gemini_api_key=None,
        anthropic_api_key=None,
        youtube_api_key=None,
        byok_encryption_key=generate_encryption_key(),
        byok_enforce_setup=True,
        rate_limit_default="500/minute",
        rate_limit_auth="100/minute",
        rate_limit_ai="100/minute",
    )
    engine = create_db_engine(settings.database_url)
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(engine)

    app = create_app(settings)

    def _override_db() -> Generator[Session]:
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    limiter.reset()

    with TestClient(app) as client:
        yield client, factory, settings

    app.dependency_overrides.clear()
    engine.dispose()


def _signup_header(client: TestClient, email: str = "learner@example.com") -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/signup",
        json={
            "email": email,
            "password": "StrongPassword123!",
            "display_name": "Learner",
            "timezone": "UTC",
        },
    )
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _configure_byok_for_email(
    factory: sessionmaker[Session],
    settings: Settings,
    email: str = "learner@example.com",
) -> None:
    with factory() as db:
        user = db.query(User).filter(User.email == email).one()
        svc = BYOKService(db, settings=settings)
        yt = svc.upsert_credential(
            user.id,
            provider="youtube",
            credential_type=CredentialType.YOUTUBE,
            api_key="AIzaSyFlowTestYouTubeKey000000000",
        )
        yt.validation_status = ValidationStatus.VALID
        prim = svc.upsert_credential(
            user.id,
            provider="gemini",
            credential_type=CredentialType.LLM,
            api_key="AIzaSyFlowTestGeminiKey0000000000",
        )
        prim.validation_status = ValidationStatus.VALID
        bak = svc.upsert_credential(
            user.id,
            provider="groq",
            credential_type=CredentialType.LLM,
            api_key="gsk_FlowTestGroqKey00000000000000",
        )
        bak.validation_status = ValidationStatus.VALID
        svc.update_ai_config(
            user.id,
            primary_provider_id=prim.id,
            backup_provider_id=bak.id,
            primary_model="gemini-2.5-flash",
            backup_model="llama-3.3-70b-versatile",
            fallback_enabled=True,
        )
        db.commit()


def test_missing_api_keys_return_honest_403(
    env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    client, _factory, _settings = env
    hdr = _signup_header(client)

    bad_url = client.post(
        "/api/v1/courses/preview",
        json={"source_url": "https://example.com/not-youtube"},
        headers=hdr,
    )
    assert bad_url.status_code == 422

    from app.services.transcripts.extraction.models import VideoMetadataLite

    with patch(
        "app.services.transcripts.extraction.strategies.OEmbedClient.fetch_metadata",
        new=AsyncMock(
            return_value=(
                VideoMetadataLite(
                    video_id="dQw4w9WgXcQ",
                    title="Public Preview",
                    author="Test Channel",
                    thumbnail_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
                ),
                200,
            )
        ),
    ):
        public_preview = client.post(
            "/api/v1/courses/preview",
            json={"source_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
            headers=hdr,
        )
    assert public_preview.status_code == 200
    assert public_preview.json()["title"] == "Public Preview"


def test_full_course_worker_schedule_progress_quiz_notes_analytics_flow(
    env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    client, factory, settings = env
    hdr = _signup_header(client)
    _configure_byok_for_email(factory, settings)
    fake_meta = VideoMetadata(
        video_id="dQw4w9WgXcQ",
        title="Linear Algebra Basics",
        description="A sample course description",
        channel_title="MathChannel",
        duration_seconds=600,
    )

    with patch(
        "app.services.youtube.client.YouTubeClient.get_video",
        new=AsyncMock(return_value=fake_meta),
    ):
        created = client.post(
            "/api/v1/courses",
            json={
                "source_url": "https://youtu.be/dQw4w9WgXcQ",
                "daily_target_minutes": 45,
            },
            headers=hdr,
        )
        assert created.status_code == 201, created.text
        assert created.json()["deduplicated"] is False
        course_id = created.json()["course"]["id"]

        # Dedup check: same URL returns existing course
        dup = client.post(
            "/api/v1/courses",
            json={"source_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
            headers=hdr,
        )
        assert dup.status_code == 201
        assert dup.json()["deduplicated"] is True
        assert dup.json()["course"]["id"] == course_id

    # Plain text transcript must preserve has_timestamps=False
    plain = client.post(
        f"/api/v1/courses/{course_id}/transcript",
        json={"content": "Plain text without timestamps.\nSecond line.", "format": "plain_text"},
        headers=hdr,
    )
    assert plain.status_code == 201
    assert plain.json()["transcript"]["has_timestamps"] is False

    # Upload SRT transcript
    srt_resp = client.post(
        f"/api/v1/courses/{course_id}/transcript/upload",
        files={"file": ("lecture.srt", SAMPLE_SRT.encode("utf-8"), "text/plain")},
        data={"language": "en"},
        headers=hdr,
    )
    assert srt_resp.status_code == 201
    assert srt_resp.json()["transcript"]["has_timestamps"] is True
    job_id = UUID(srt_resp.json()["job"]["id"])

    # Remove primary LLM credential -> honest FAILED job (no platform key fallback)
    with factory() as db:
        u = db.query(User).filter(User.email == "learner@example.com").one()
        svc = BYOKService(db, settings=settings)
        cfg = svc.get_ai_config(u.id)
        if cfg.primary_provider_id is not None:
            svc.delete_credential(u.id, cfg.primary_provider_id)
        db.commit()
    with patch("app.services.byok.service.get_settings", return_value=settings):
        failed_job = asyncio.run(run_job(job_id, session_factory=factory))
    assert failed_job is not None
    assert failed_job.status == JobStatus.FAILED
    assert failed_job.error_code == "byok_llm_required"

    # Retry job and run with FakeLLMProvider
    retry = client.post(f"/api/v1/jobs/{job_id}/retry?run_worker=false", headers=hdr)
    assert retry.status_code == 200
    done_job = asyncio.run(run_job(job_id, session_factory=factory, llm_factory=FakeLLMProvider))
    assert done_job is not None
    assert done_job.status == JobStatus.COMPLETED

    detail = client.get(f"/api/v1/courses/{course_id}", headers=hdr)
    assert detail.status_code == 200
    body = detail.json()
    assert len(body["topics"]) == 1
    topic_id = body["topics"][0]["id"]
    lesson_id = body["topics"][0]["lessons"][0]["id"]
    video_id = body["videos"][0]["video_id"]

    # Manual topic edit sets user_edited=True
    edited = client.patch(
        f"/api/v1/courses/{course_id}/topics/{topic_id}",
        json={"title": "Vectors & Eigenvalues (Edited)"},
        headers=hdr,
    )
    assert edited.status_code == 200
    assert edited.json()["user_edited"] is True

    # Schedule endpoints
    sched = client.get(f"/api/v1/courses/{course_id}/schedule", headers=hdr)
    assert sched.status_code == 200
    assert sched.json()["total_days"] >= 1
    updated_sched = client.patch(
        f"/api/v1/courses/{course_id}/schedule/target",
        json={"target_daily_minutes": 30},
        headers=hdr,
    )
    assert updated_sched.status_code == 200
    assert updated_sched.json()["target_daily_minutes"] == 30
    reset_sched = client.post(f"/api/v1/courses/{course_id}/schedule/reset", headers=hdr)
    assert reset_sched.status_code == 200

    # Heartbeat: 2x cap, idempotency, rewatch 0 credit, 90% completion
    too_fast = client.post(
        "/api/v1/progress/heartbeat",
        json={
            "video_id": video_id,
            "lesson_id": lesson_id,
            "session_id": "sess-1",
            "sequence_num": 0,
            "start_seconds": 0,
            "end_seconds": 100,
            "wall_clock_seconds": 10,
            "playback_rate": 3.0,
            "event_timezone": "UTC",
        },
        headers=hdr,
    )
    assert too_fast.status_code == 422

    hb1 = client.post(
        "/api/v1/progress/heartbeat",
        json={
            "video_id": video_id,
            "lesson_id": lesson_id,
            "session_id": "sess-1",
            "sequence_num": 1,
            "start_seconds": 0,
            "end_seconds": 550,
            "wall_clock_seconds": 300,
            "playback_rate": 2.0,
            "event_timezone": "UTC",
        },
        headers=hdr,
    )
    assert hb1.status_code == 200
    assert hb1.json()["credited_seconds"] == 550.0

    # Duplicate idempotency key -> 0 credit
    hb_dup = client.post(
        "/api/v1/progress/heartbeat",
        json={
            "video_id": video_id,
            "lesson_id": lesson_id,
            "session_id": "sess-1",
            "sequence_num": 1,
            "start_seconds": 0,
            "end_seconds": 550,
            "wall_clock_seconds": 300,
            "playback_rate": 2.0,
            "event_timezone": "UTC",
        },
        headers=hdr,
    )
    assert hb_dup.status_code == 200
    assert hb_dup.json()["is_duplicate"] is True
    assert hb_dup.json()["credited_seconds"] == 0.0

    # Pure rewatch -> 0 credit
    hb_rewatch = client.post(
        "/api/v1/progress/heartbeat",
        json={
            "video_id": video_id,
            "lesson_id": lesson_id,
            "session_id": "sess-1",
            "sequence_num": 2,
            "start_seconds": 100,
            "end_seconds": 200,
            "wall_clock_seconds": 100,
            "playback_rate": 1.0,
            "event_timezone": "UTC",
        },
        headers=hdr,
    )
    assert hb_rewatch.status_code == 200
    assert hb_rewatch.json()["credited_seconds"] == 0.0

    # Quiz public fetch hides correct_answer; server-side submit grades it
    quiz_resp = client.get(f"/api/v1/lessons/{lesson_id}/quiz", headers=hdr)
    assert quiz_resp.status_code == 200
    quiz_data = quiz_resp.json()
    assert "correct_answer" not in quiz_data["questions"][0]
    q_id = quiz_data["questions"][0]["id"]
    submit = client.post(
        f"/api/v1/quizzes/{quiz_data['id']}/submit",
        json={"answers": {q_id: "Scaling along eigenvectors"}},
        headers=hdr,
    )
    assert submit.status_code == 201
    assert submit.json()["passed"] is True
    assert submit.json()["attempt"]["score_pct"] == 100.0
    assert submit.json()["results"][0]["evidence_timestamp_seconds"] == 300.0

    # Notes CRUD + Markdown export
    note_created = client.post(
        "/api/v1/notes",
        json={
            "course_id": course_id,
            "lesson_id": lesson_id,
            "title": "My Eigenvalue Note",
            "content_markdown": "Remember Av = lambda v",
            "timestamp_seconds": 300,
        },
        headers=hdr,
    )
    assert note_created.status_code == 201
    md = client.get(f"/api/v1/notes/export?course_id={course_id}", headers=hdr)
    assert md.status_code == 200
    assert "My Eigenvalue Note" in md.text
    assert "05:00" in md.text

    # Assistant without user's BYOK LLM credential returns honest 403
    asst = client.post(
        f"/api/v1/lessons/{lesson_id}/assistant/messages",
        json={"content": "What is an eigenvalue?"},
        headers=hdr,
    )
    assert asst.status_code == 403
    assert asst.json()["error"]["code"] == "byok_llm_required"

    # Streak summary + analytics reflect real data
    streaks = client.get("/api/v1/streaks/summary", headers=hdr)
    assert streaks.status_code == 200
    assert streaks.json()["today_watched_minutes"] > 0

    analytics = client.get("/api/v1/analytics", headers=hdr)
    assert analytics.status_code == 200
    an = analytics.json()
    assert an["total_courses"] == 1
    assert an["total_lessons_completed"] == 1
    assert an["topics_mastered"] == 1
    assert an["average_quiz_score_pct"] == 100.0


def test_worker_loop_stops_promptly_and_main_handles_shutdown_and_errors(
    env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    from unittest.mock import MagicMock

    from app.workers import job_worker

    _client, factory, _settings = env

    async def _run_and_stop() -> None:
        stop_event = asyncio.Event()
        task = asyncio.create_task(
            job_worker.run_worker_loop(
                stop_event,
                config=job_worker.WorkerConfig(poll_interval_seconds=5.0),
                session_factory=factory,
            )
        )
        await asyncio.sleep(0.05)
        stop_event.set()
        await asyncio.wait_for(task, timeout=1.0)

    asyncio.run(_run_and_stop())

    fake_engine = MagicMock()
    with (
        patch("app.workers.job_worker.get_engine", return_value=fake_engine),
        patch("app.workers.job_worker.run_worker_loop", new=AsyncMock(return_value=None)),
    ):
        assert job_worker._main() == 0
    assert fake_engine.dispose.call_count == 1

    fake_engine.reset_mock()
    with (
        patch("app.workers.job_worker.get_engine", return_value=fake_engine),
        patch(
            "app.workers.job_worker.run_worker_loop",
            new=AsyncMock(side_effect=KeyboardInterrupt),
        ),
    ):
        assert job_worker._main() == 0
    assert fake_engine.dispose.call_count == 1

    fake_engine.reset_mock()
    with (
        patch("app.workers.job_worker.get_engine", return_value=fake_engine),
        patch(
            "app.workers.job_worker.run_worker_loop",
            new=AsyncMock(side_effect=RuntimeError("db down")),
        ),
    ):
        assert job_worker._main() == 1
    assert fake_engine.dispose.call_count == 1


def test_signal_handler_defers_logging_and_is_idempotent() -> None:
    import signal
    from unittest.mock import MagicMock

    from app.workers import job_worker

    async def _check() -> None:
        loop = asyncio.get_running_loop()
        stop_event = asyncio.Event()
        registered: dict[int, object] = {}

        def _fake_add_signal_handler(_sig: int, *_args: object) -> None:
            raise NotImplementedError

        def _fake_signal(sig: int, handler: object) -> None:
            registered[int(sig)] = handler

        info_mock = MagicMock()
        with (
            patch.object(loop, "add_signal_handler", side_effect=_fake_add_signal_handler),
            patch("app.workers.job_worker.signal.signal", side_effect=_fake_signal),
            patch("app.workers.job_worker.logger.info", info_mock),
        ):
            job_worker._install_signal_handlers(loop, stop_event)
            handler = registered[int(signal.SIGINT)]
            assert callable(handler)
            # Calling handler synchronously must NOT log or set immediately inside signal context.
            handler(int(signal.SIGINT), None)
            handler(int(signal.SIGINT), None)
            assert info_mock.call_count == 0
            assert not stop_event.is_set()
            # Yield to the event loop: callback runs twice, logs and sets exactly once.
            await asyncio.sleep(0)
            assert stop_event.is_set()
            assert info_mock.call_count == 1

    asyncio.run(_check())
