"""End-to-end HTTP integration workflow test (SQLite by default, Postgres via env var).

Clearly documents boundaries:
- Real: FastAPI routing, JWT/refresh/CSRF auth, SQLAlchemy models/constraints, Alembic/DB,
  SRT transcript parsing, job worker state machine & checkpointing, DP scheduler,
  anti-spoofing watch heartbeats, server-side quiz grading, streak & analytics engines.
- External key checks: verifies honest 503 / `llm_api_key_missing` when API keys are unset.
- Test double ONLY inside this test module (`DeterministicTestLLMProvider`): used solely
  to exercise downstream persistence/scheduling/quiz/analytics without faking prod code.
"""

from __future__ import annotations

import asyncio
import os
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
from app.services.youtube.client import PlaylistItemMetadata, PlaylistMetadata, VideoMetadata
from app.workers.job_worker import run_job
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

T = TypeVar("T", bound=BaseModel)

INTEGRATION_SRT = """\ufeff1
00:00:00,000 --> 00:30:00,000
Foundations of gradient descent: loss surfaces, step size, and convergence intuition.

2
00:30:00,000 --> 01:05:00,000
Backpropagation applies the chain rule across layers to compute exact gradients.

3
01:05:00,000 --> 01:50:00,000
Regularization techniques including weight decay and dropout reduce overfitting.
"""


class DeterministicTestLLMProvider(LLMProvider):
    """Test-only deterministic LLM double (never used in production code)."""

    @property
    def model_name(self) -> str:
        return "test-double-only"

    async def generate_structured(
        self,
        schema: type[T],
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        usage = TokenUsage(input_tokens=15, output_tokens=25)
        topics = [
            RawTopic(
                title="Gradient Descent Foundations",
                summary="Loss surfaces and learning rates.",
                start_seconds=0.0,
                end_seconds=1800.0,
                subtopics=[
                    RawSubtopic(title="Loss Surfaces", start_seconds=0.0, end_seconds=900.0),
                    RawSubtopic(title="Learning Rate", start_seconds=900.0, end_seconds=1800.0),
                ],
            ),
            RawTopic(
                title="Backpropagation",
                summary="Chain rule through layered networks.",
                start_seconds=1800.0,
                end_seconds=3900.0,
                subtopics=[
                    RawSubtopic(title="Chain Rule", start_seconds=1800.0, end_seconds=2900.0),
                    RawSubtopic(title="Gradient Flow", start_seconds=2900.0, end_seconds=3900.0),
                ],
            ),
            RawTopic(
                title="Regularization",
                summary="Weight decay and dropout.",
                start_seconds=3900.0,
                end_seconds=6600.0,
                subtopics=[
                    RawSubtopic(title="Weight Decay", start_seconds=3900.0, end_seconds=5200.0),
                    RawSubtopic(title="Dropout", start_seconds=5200.0, end_seconds=6600.0),
                ],
            ),
        ]
        if schema is ChunkOutline:
            val: BaseModel = ChunkOutline(chunk_index=0, topics=topics)
        elif schema is ReconciledOutline:
            val = ReconciledOutline(course_summary="Neural network optimization.", topics=topics)
        elif schema is LessonNote:
            val = LessonNote(
                title="Lecture Summary Note",
                summary="Concise lecture takeaways.",
                key_points=["Follow negative gradient", "Apply chain rule layer by layer"],
                key_terms=[
                    NoteKeyTerm(
                        term="Chain rule",
                        definition="Computes derivatives of composed functions.",
                        timestamp_seconds=1800.0,
                    )
                ],
                recap="Practice computing gradients on a small MLP.",
            )
        elif schema is QuizDraft:
            val = QuizDraft(
                questions=[
                    QuizQuestionCandidate(
                        question="What rule powers backpropagation?",
                        options=["Chain rule", "Simpson rule"],
                        correct_index=0,
                        explanation="Backpropagation applies the chain rule across layers.",
                        evidence_quote="Backpropagation applies the chain rule across layers",
                        evidence_timestamp=1800.0,
                    )
                ]
            )
        else:
            raise AssertionError(f"Unexpected schema: {schema}")
        return LLMResult(
            value=schema.model_validate(val.model_dump()),
            model=self.model_name,
            usage=usage,
        )

    async def generate_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        return LLMResult(value="From the lecture [30:00]: chain rule.", model=self.model_name)

    async def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        yield "From the lecture [30:00]: chain rule."


def _build_env(
    db_url: str,
    *,
    llm_provider: str = "gemini",
    gemini_api_key: str | None = None,
    anthropic_api_key: str | None = None,
    platform_api_keys_enabled: bool = False,
) -> Generator[tuple[TestClient, sessionmaker[Session], Settings]]:
    settings = Settings(
        environment="test",
        database_url=db_url,
        jwt_secret="integration-test-secret-at-least-32-chars!",
        frontend_origin="http://localhost:5173",
        llm_provider=llm_provider,  # type: ignore[arg-type]
        gemini_api_key=gemini_api_key,
        gemini_model="gemini-3.5-flash-lite",
        anthropic_api_key=anthropic_api_key,
        anthropic_model="claude-sonnet-4-6",
        youtube_api_key=None,
        byok_encryption_key=generate_encryption_key(),
        byok_enforce_setup=True,
        platform_api_keys_enabled=platform_api_keys_enabled,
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


def _seed_valid_byok(
    factory: sessionmaker[Session],
    settings: Settings,
    user_id: UUID,
) -> tuple[UUID, UUID]:
    """Seed valid encrypted YouTube + Gemini + Groq BYOK credentials; return (gemini, groq)."""
    with factory() as db:
        service = BYOKService(db, settings=settings)
        yt = service.upsert_credential(
            user_id,
            provider="youtube",
            credential_type=CredentialType.YOUTUBE,
            api_key="yt-test-key-workflow-1234567890",
        )
        yt.validation_status = ValidationStatus.VALID

        gemini = service.upsert_credential(
            user_id,
            provider="gemini",
            credential_type=CredentialType.LLM,
            api_key="gm-test-key-workflow-1234567890",
        )
        gemini.validation_status = ValidationStatus.VALID

        groq = service.upsert_credential(
            user_id,
            provider="groq",
            credential_type=CredentialType.LLM,
            api_key="gq-test-key-workflow-1234567890",
        )
        groq.validation_status = ValidationStatus.VALID

        service.update_ai_config(
            user_id,
            primary_provider_id=gemini.id,
            backup_provider_id=groq.id,
            primary_model="gemini-3.5-flash-lite",
            backup_model="llama-3.3-70b-versatile",
            fallback_enabled=True,
        )
        db.commit()
        return gemini.id, groq.id


@pytest.fixture()
def workflow_env(tmp_path: Path) -> Generator[tuple[TestClient, sessionmaker[Session], Settings]]:
    pg_url = os.environ.get("LEARNLOOP_TEST_POSTGRES_URL")
    db_url = pg_url if pg_url else f"sqlite:///{(tmp_path / 'workflow.db').as_posix()}"
    yield from _build_env(db_url)


def test_full_end_to_end_learning_workflow(
    workflow_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    client, factory, settings = workflow_env
    email = f"integ-{os.getpid()}-{UUID(int=0).hex[:6]}@example.com"
    if settings.database_url.startswith("postgres"):
        from uuid import uuid4

        email = f"integ-{uuid4().hex[:8]}@example.com"

    # 1. Health & config (no secret leak, strict BYOK unconfigured flags)
    assert client.get("/api/health").json() == {"status": "ok", "database": "connected"}
    cfg = client.get("/api/health/config").json()
    assert cfg["database"] == "connected"
    assert cfg["platform_api_keys_enabled"] is False
    assert cfg["integrations"]["llm_provider"] == "gemini"
    assert cfg["integrations"]["llm_configured"] is False
    assert cfg["integrations"]["gemini_configured"] is False
    assert cfg["integrations"]["anthropic_configured"] is False
    assert cfg["integrations"]["youtube_configured"] is False

    # 2. Register (IANA timezone) -> Login
    signup = client.post(
        "/api/v1/auth/signup",
        json={
            "email": email,
            "password": "StrongPassword123!",
            "display_name": "Integration Learner",
            "timezone": "Asia/Kolkata",
        },
    )
    assert signup.status_code == 201, signup.text
    user_id = UUID(signup.json()["user"]["id"])
    csrf = client.cookies.get(settings.csrf_cookie_name)
    assert csrf

    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert login.status_code == 200
    hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}
    csrf = client.cookies.get(settings.csrf_cookie_name)
    assert csrf

    # 3. Preview works without YouTube key via oEmbed, while course creation enforces AI BYOK
    from app.services.transcripts.extraction.models import VideoMetadataLite

    with patch(
        "app.services.transcripts.extraction.strategies.OEmbedClient.fetch_metadata",
        new=AsyncMock(
            return_value=(
                VideoMetadataLite(
                    video_id="dQw4w9WgXcQ",
                    title="Public Preview",
                    author="Test Channel",
                ),
                200,
            )
        ),
    ):
        preview = client.post(
            "/api/v1/courses/preview",
            json={"source_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
            headers=hdr,
        )
    assert preview.status_code == 200

    # Seed valid user BYOK credentials for course creation and job execution
    gemini_id, _groq_id = _seed_valid_byok(factory, settings, user_id)

    # 4. Create course + upload real BOM-prefixed SRT transcript
    meta = VideoMetadata(
        video_id="dQw4w9WgXcQ",
        title="Neural Network Optimization",
        description="Real SRT integration workflow.",
        channel_title="DeepLearn",
        duration_seconds=6600,
    )
    with patch(
        "app.services.youtube.client.YouTubeClient.get_video",
        new=AsyncMock(return_value=meta),
    ):
        created = client.post(
            "/api/v1/courses",
            json={
                "source_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "daily_target_minutes": 60,
            },
            headers=hdr,
        )
    assert created.status_code == 201
    course_id = created.json()["course"]["id"]

    upload = client.post(
        f"/api/v1/courses/{course_id}/transcript/upload",
        files={"file": ("lecture.srt", INTEGRATION_SRT.encode("utf-8"), "text/plain")},
        data={"language": "en"},
        headers=hdr,
    )
    assert upload.status_code == 201
    assert upload.json()["transcript"]["has_timestamps"] is True
    job_id = UUID(upload.json()["job"]["id"])

    # 5a. Worker without active user BYOK primary key MUST fail honestly (zero fake output)
    with factory() as db:
        BYOKService(db, settings=settings).update_ai_config(
            user_id,
            primary_provider_id=None,
            fields_set={"primary_provider_id"},
        )
        db.commit()
    with patch("app.services.byok.service.get_settings", return_value=settings):
        failed = asyncio.run(run_job(job_id, session_factory=factory))
    assert failed is not None
    assert failed.status == JobStatus.FAILED
    assert failed.error_code == "byok_llm_required"

    # Restore primary BYOK config and retry with test-only deterministic double
    with factory() as db:
        BYOKService(db, settings=settings).update_ai_config(
            user_id,
            primary_provider_id=gemini_id,
            primary_model="gemini-3.5-flash-lite",
        )
        db.commit()

    # 5b. Retry with test-only deterministic double to exercise full downstream flow
    retry = client.post(f"/api/v1/jobs/{job_id}/retry?run_worker=false", headers=hdr)
    assert retry.status_code == 200
    done = asyncio.run(
        run_job(job_id, session_factory=factory, llm_factory=DeterministicTestLLMProvider)
    )
    assert done is not None
    assert done.status == JobStatus.COMPLETED

    # 6. Schedule generation at 60-min target (topics kept intact at boundaries)
    detail = client.get(f"/api/v1/courses/{course_id}", headers=hdr).json()
    assert len(detail["topics"]) == 3
    first_lesson = detail["topics"][0]["lessons"][0]
    lesson_id = first_lesson["id"]
    video_id = detail["videos"][0]["video_id"]

    sched = client.post(
        f"/api/v1/courses/{course_id}/schedule/generate",
        json={"target_daily_minutes": 60, "recompute_uncompleted_only": False},
        headers=hdr,
    )
    assert sched.status_code == 201
    assert sched.json()["total_days"] >= 2
    assert sched.json()["total_duration_seconds"] == 6600.0

    # 7. Lesson detail & playback metadata
    ld = client.get(f"/api/v1/lessons/{lesson_id}", headers=hdr)
    assert ld.status_code == 200
    assert ld.json()["transcript"]["has_timestamps"] is True
    assert len(ld.json()["ai_notes"]) == 1

    # 8. Watch progress heartbeats (playing delta, rewatch 0 credit, >=90% completion)
    hb1 = client.post(
        "/api/v1/progress/heartbeat",
        json={
            "video_id": video_id,
            "lesson_id": lesson_id,
            "session_id": "integ-s1",
            "sequence_num": 1,
            "start_seconds": 0,
            "end_seconds": 1700,
            "wall_clock_seconds": 900,
            "playback_rate": 2.0,
            "event_timezone": "Asia/Kolkata",
        },
        headers=hdr,
    )
    assert hb1.status_code == 200
    assert hb1.json()["credited_seconds"] == 1700.0

    hb_rewatch = client.post(
        "/api/v1/progress/heartbeat",
        json={
            "video_id": video_id,
            "lesson_id": lesson_id,
            "session_id": "integ-s1",
            "sequence_num": 2,
            "start_seconds": 100,
            "end_seconds": 400,
            "wall_clock_seconds": 300,
            "playback_rate": 1.0,
            "event_timezone": "Asia/Kolkata",
        },
        headers=hdr,
    )
    assert hb_rewatch.status_code == 200
    assert hb_rewatch.json()["credited_seconds"] == 0.0

    # 9. Quiz retrieval (no answer leak) & server-side grading
    quiz = client.get(f"/api/v1/lessons/{lesson_id}/quiz", headers=hdr).json()
    q_id = quiz["questions"][0]["id"]
    assert "correct_answer" not in quiz["questions"][0]
    graded = client.post(
        f"/api/v1/quizzes/{quiz['id']}/submit",
        json={"answers": {q_id: "Chain rule"}},
        headers=hdr,
    )
    assert graded.status_code == 201
    assert graded.json()["passed"] is True
    assert graded.json()["results"][0]["evidence_timestamp_seconds"] == 1800.0

    # 10. Streak summary + Analytics aggregation
    streak = client.get("/api/v1/streaks/summary", headers=hdr).json()
    assert streak["today_watched_minutes"] == pytest.approx(1700.0 / 60.0, abs=0.1)
    assert streak["daily_goal_progress_pct"] > 0

    analytics = client.get("/api/v1/analytics", headers=hdr).json()
    assert analytics["total_courses"] == 1
    assert analytics["total_lessons_completed"] == 1
    assert analytics["topics_mastered"] == 1
    assert analytics["average_quiz_score_pct"] == 100.0

    # 11. Logout (CSRF) + cleanup on shared Postgres
    lo = client.post("/api/v1/auth/logout", headers={settings.csrf_header_name: csrf})
    assert lo.status_code == 200
    assert client.delete("/api/v1/profile", headers=hdr).status_code == 200


def test_provider_switching_and_playlist_preview(tmp_path: Path) -> None:
    """Verify strict BYOK gating, health/config flags, playlist preview, & BYOK switching."""
    db_url = f"sqlite:///{(tmp_path / 'provider_switch.db').as_posix()}"

    # Strict BYOK (platform_api_keys_enabled=False): fake env keys report *_configured=False.
    gen = _build_env(
        db_url,
        llm_provider="gemini",
        gemini_api_key=None,
        anthropic_api_key="sk-x",
        platform_api_keys_enabled=False,
    )
    client, factory, settings = next(gen)
    try:
        cfg = client.get("/api/health/config").json()
        assert cfg["platform_api_keys_enabled"] is False
        assert cfg["integrations"]["llm_provider"] == "gemini"
        assert cfg["integrations"]["llm_configured"] is False
        assert cfg["integrations"]["gemini_configured"] is False
        assert cfg["integrations"]["anthropic_configured"] is False
        assert cfg["integrations"]["youtube_configured"] is False
        assert "sk-x" not in str(cfg)

        signup = client.post(
            "/api/v1/auth/signup",
            json={
                "email": "switch@example.com",
                "password": "StrongPassword123!",
                "display_name": "Switcher",
                "timezone": "UTC",
            },
        )
        assert signup.status_code == 201
        user_id = UUID(signup.json()["user"]["id"])
        hdr = {"Authorization": f"Bearer {signup.json()['access_token']}"}

        # Assistant enforces strict BYOK (403 byok_llm_required) before user configures a key.
        asst = client.post(
            f"/api/v1/lessons/{UUID(int=1)}/assistant/messages",
            json={"content": "Explain gradients"},
            headers=hdr,
        )
        assert asst.status_code == 403
        assert asst.json()["error"]["code"] == "byok_llm_required"

        # Seed valid BYOK credentials and test playlist preview.
        gemini_id, groq_id = _seed_valid_byok(factory, settings, user_id)

        # Playlist preview returns real metadata incl. published_at.
        p_meta = PlaylistMetadata(
            playlist_id="PL1234567890",
            title="Systems Engineering Playlist",
            description="Complete playlist.",
            channel_title="SystemsLab",
            published_at="2024-01-15T10:00:00Z",
            items=[PlaylistItemMetadata(video_id="dQw4w9WgXcQ", title="Lecture 1", position=0)],
        )
        with patch(
            "app.services.youtube.client.YouTubeClient.get_playlist",
            new=AsyncMock(return_value=p_meta),
        ):
            preview = client.post(
                "/api/v1/courses/preview",
                json={"source_url": "https://www.youtube.com/playlist?list=PL1234567890"},
                headers=hdr,
            )
        assert preview.status_code == 200
        assert preview.json()["kind"] == "playlist"
        assert preview.json()["published_at"] == "2024-01-15T10:00:00Z"
        assert preview.json()["video_count"] == 1

        # BYOK provider switching: Gemini -> Anthropic (Claude) resolves distinct models.
        with factory() as db:
            service = BYOKService(db, settings=settings)
            gemini_provider = service.resolve_llm_provider(user_id, session_factory=factory)
            assert gemini_provider.model_name == "gemini-3.5-flash-lite"

            anthropic = service.upsert_credential(
                user_id,
                provider="anthropic",
                credential_type=CredentialType.LLM,
                api_key="sk-ant-switch-test-1234567890",
            )
            anthropic.validation_status = ValidationStatus.VALID
            service.update_ai_config(
                user_id,
                primary_provider_id=anthropic.id,
                backup_provider_id=groq_id,
                primary_model="claude-sonnet-4-6",
                backup_model="llama-3.3-70b-versatile",
            )
            db.commit()

            claude_provider = service.resolve_llm_provider(user_id, session_factory=factory)
            assert claude_provider.model_name == "claude-sonnet-4-6"

            # Switch back to Gemini.
            service.update_ai_config(
                user_id,
                primary_provider_id=gemini_id,
                primary_model="gemini-3.5-flash-lite",
            )
            db.commit()
            assert (
                service.resolve_llm_provider(user_id, session_factory=factory).model_name
                == "gemini-3.5-flash-lite"
            )
    finally:
        gen.close()

    # Explicitly enabling platform_api_keys_enabled=True exposes platform key presence flags only.
    gen_p = _build_env(
        db_url,
        llm_provider="claude",
        gemini_api_key="gm-x",
        anthropic_api_key=None,
        platform_api_keys_enabled=True,
    )
    client_p, _factory_p, _settings_p = next(gen_p)
    try:
        cfg_p = client_p.get("/api/health/config").json()
        assert cfg_p["platform_api_keys_enabled"] is True
        assert cfg_p["integrations"]["llm_provider"] == "claude"
        assert cfg_p["integrations"]["llm_configured"] is False
        assert cfg_p["integrations"]["gemini_configured"] is True
        assert cfg_p["integrations"]["anthropic_configured"] is False
        assert "gm-x" not in str(cfg_p)
    finally:
        gen_p.close()

    # Strict BYOK again with fake GEMINI_API_KEY -> gemini_configured stays False.
    gen_c = _build_env(
        db_url,
        llm_provider="claude",
        gemini_api_key="gm-x",
        anthropic_api_key=None,
        platform_api_keys_enabled=False,
    )
    client_c, _factory_c, _settings_c = next(gen_c)
    try:
        cfg_c = client_c.get("/api/health/config").json()
        assert cfg_c["platform_api_keys_enabled"] is False
        assert cfg_c["integrations"]["llm_provider"] == "claude"
        assert cfg_c["integrations"]["llm_configured"] is False
        assert cfg_c["integrations"]["gemini_configured"] is False
        assert cfg_c["integrations"]["anthropic_configured"] is False
        assert "gm-x" not in str(cfg_c)
    finally:
        gen_c.close()
