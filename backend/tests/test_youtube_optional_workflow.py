"""Regression tests proving YouTube Data API keys are optional for transcript-first courses."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import TypeVar
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
from app.core.config import Settings, get_settings
from app.core.crypto import build_aad, encrypt_secret, generate_encryption_key
from app.core.db import Base, create_db_engine, get_db, get_sessionmaker
from app.core.rate_limit import limiter
from app.main import create_app
from app.models.byok import UserAIConfig, UserProviderCredential
from app.models.enums import CourseStatus, CredentialType, JobStatus, ValidationStatus
from app.services.llm.provider import LLMResult, TokenUsage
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
from app.services.transcripts.extraction import ExtractionError, VideoMetadataLite
from app.services.youtube.client import VideoMetadata
from app.services.youtube.url_parser import VideoChapter
from app.workers.job_worker import run_job
from app.workers.video_mode import (
    build_default_transcript_extractor as _REAL_BUILD_DEFAULT_EXTRACTOR,
)
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

T = TypeVar("T", bound=BaseModel)

_SAMPLE_SEGMENTS = [
    {
        "text": (
            f"Lecture part {i}: we examine topic {i} covering linear algebra, calculus, "
            f"backpropagation, loss surfaces, momentum updates, and convergence guarantees "
            f"for iteration {i * 17 + 3}."
        ),
        "start_time": float(i * 10),
        "duration": 10.0,
    }
    for i in range(12)
]


def _fake_structured[T: BaseModel](schema: type[T]) -> T:
    if schema is ChunkOutline:
        val: BaseModel = ChunkOutline(
            chunk_index=0,
            topics=[
                RawTopic(
                    title="Gradient Descent",
                    summary="Overview",
                    start_seconds=0.0,
                    end_seconds=120.0,
                    subtopics=[
                        RawSubtopic(title="Step Size", start_seconds=0.0, end_seconds=120.0)
                    ],
                )
            ],
        )
    elif schema is ReconciledOutline:
        val = ReconciledOutline(
            course_summary="Course summary",
            topics=[
                RawTopic(
                    title="Gradient Descent",
                    summary="Overview",
                    start_seconds=0.0,
                    end_seconds=120.0,
                    subtopics=[
                        RawSubtopic(title="Step Size", start_seconds=0.0, end_seconds=120.0)
                    ],
                )
            ],
        )
    elif schema is LessonNote:
        val = LessonNote(
            title="Gradient Descent Notes",
            summary="Grounded notes",
            key_points=["Point 1"],
            key_terms=[
                NoteKeyTerm(term="Learning Rate", definition="Step size", timestamp_seconds=10.0)
            ],
            recap="Recap",
        )
    elif schema is QuizDraft:
        val = QuizDraft(
            questions=[
                QuizQuestionCandidate(
                    question="What does learning rate control?",
                    options=["Step size", "Batch size"],
                    correct_index=0,
                    explanation="Controls step size.",
                    evidence_quote="explaining gradient descent optimization clearly",
                    evidence_timestamp=10.0,
                )
            ]
        )
    else:
        raise AssertionError(f"Unexpected schema: {schema}")
    return schema.model_validate(val.model_dump())


class _FakeGeminiBYOKLLM:
    provider_slug = "gemini"
    model_name = "gemini-2.5-flash"
    supports_video_url = True

    def __init__(self, *, on_video_call: list[str] | None = None) -> None:
        self._on_video_call = on_video_call

    async def generate_structured(
        self,
        schema: type[T],
        prompt: str,
        system: str | None = None,
        *_: object,
        **__: object,
    ) -> LLMResult[T]:
        return LLMResult(
            value=_fake_structured(schema),
            usage=TokenUsage(input_tokens=10, output_tokens=5),
            model=self.model_name,
        )

    async def generate_structured_from_video(
        self,
        schema: type[T],
        video_url: str,
        prompt: str,
        *_: object,
        **__: object,
    ) -> LLMResult[T]:
        if self._on_video_call is not None:
            self._on_video_call.append(video_url)
        return LLMResult(
            value=_fake_structured(schema),
            usage=TokenUsage(input_tokens=20, output_tokens=10),
            model=self.model_name,
        )


@pytest.fixture
def yt_optional_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "app.workers.video_mode.build_default_transcript_extractor",
        _REAL_BUILD_DEFAULT_EXTRACTOR,
    )
    db_file = tmp_path / "yt_optional.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{db_file}",
        byok_encryption_key=generate_encryption_key(),
        byok_enforce_setup=True,
        platform_api_keys_enabled=False,
        enable_unofficial_transcripts=True,
        inline_job_execution=False,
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


def _signup(client: TestClient, email: str = "learner@example.com") -> tuple[dict[str, str], UUID]:
    resp = client.post(
        "/api/v1/auth/signup",
        json={"email": email, "password": "Password123!", "display_name": "Learner"},
    )
    assert resp.status_code == 201
    data = resp.json()
    user_id = UUID(data["user"]["id"])
    csrf = client.cookies.get("ll_csrf", "")
    return {
        "Authorization": f"Bearer {data['access_token']}",
        "X-CSRF-Token": csrf,
    }, user_id


def _seed_ai_only_byok(
    factory: sessionmaker[Session],
    settings: Settings,
    user_id: UUID,
    *,
    provider: str = "gemini",
    model: str = "gemini-2.5-flash",
) -> None:
    """Seed ONLY a validated primary AI key (no YouTube Data API key)."""
    with factory() as db:
        aad = build_aad(str(user_id), provider, CredentialType.LLM.value)
        cred = UserProviderCredential(
            user_id=user_id,
            provider=provider,
            credential_type=CredentialType.LLM,
            encrypted_api_key=encrypt_secret(
                "AIzaFakeUserKey123456789", aad=aad, settings=settings
            ),
            key_hint="...6789",
            is_active=True,
            validation_status=ValidationStatus.VALID,
        )
        db.add(cred)
        db.flush()
        db.add(
            UserAIConfig(
                user_id=user_id,
                primary_provider_id=cred.id,
                primary_model=model,
                fallback_enabled=True,
            )
        )
        db.commit()


def _seed_youtube_key(factory: sessionmaker[Session], settings: Settings, user_id: UUID) -> None:
    with factory() as db:
        aad = build_aad(str(user_id), "youtube", CredentialType.YOUTUBE.value)
        db.add(
            UserProviderCredential(
                user_id=user_id,
                provider="youtube",
                credential_type=CredentialType.YOUTUBE,
                encrypted_api_key=encrypt_secret(
                    "AIzaFakeYouTubeKey12345", aad=aad, settings=settings
                ),
                key_hint="...2345",
                is_active=True,
                validation_status=ValidationStatus.VALID,
            )
        )
        db.commit()


@pytest.mark.asyncio
async def test_public_video_creates_course_and_attempts_youtubei_without_youtube_key(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """1 & 2: Public video with captions creates course without YT key & tries youtubei.js."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client)
    _seed_ai_only_byok(factory, settings, user_id)

    status = client.get("/api/v1/byok/status", headers=hdr).json()
    assert status["setup_complete"] is True
    assert status["youtube_configured"] is False

    attempted_strategies: list[str] = []

    async def fake_node_run(
        self, *, video_id: str, strategy: str, language: str = "en", **_: object
    ):
        attempted_strategies.append(strategy)
        return {
            "video_id": video_id,
            "title": "Gradient Descent Explained",
            "author": "ML Channel",
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "duration_seconds": 120,
            "language": language,
            "chapters": [],
            "segments": _SAMPLE_SEGMENTS,
        }

    with (
        patch(
            "app.services.transcripts.extraction.strategies.OEmbedClient.fetch_metadata",
            new=AsyncMock(
                return_value=(
                    VideoMetadataLite(
                        video_id="aircAruvnKk",
                        title="Gradient Descent Explained",
                        author="ML Channel",
                        thumbnail_url="https://i.ytimg.com/vi/aircAruvnKk/hqdefault.jpg",
                    ),
                    200,
                )
            ),
        ),
        patch(
            "app.services.transcripts.extraction.node_runner.NodeExtractorRunner.run",
            new=fake_node_run,
        ),
        patch("app.workers.job_worker.get_settings", return_value=settings),
    ):
        preview = client.post(
            "/api/v1/courses/preview",
            json={"source_url": "https://www.youtube.com/watch?v=aircAruvnKk"},
            headers=hdr,
        )
        assert preview.status_code == 200
        assert preview.json()["title"] == "Gradient Descent Explained"

        created = client.post(
            "/api/v1/courses",
            json={"source_url": "https://www.youtube.com/watch?v=aircAruvnKk"},
            headers=hdr,
        )
        assert created.status_code == 201
        job_id = UUID(created.json()["job"]["id"])

        finished = await run_job(
            job_id,
            session_factory=factory,
            llm_factory=lambda: _FakeGeminiBYOKLLM(),
        )

    assert finished is not None
    assert finished.status == JobStatus.COMPLETED
    assert attempted_strategies == ["youtubei"]


@pytest.mark.asyncio
async def test_youtubei_failure_attempts_next_transcript_provider(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """3: If youtubei.js fails, the next transcript provider (youtube_transcript) is attempted."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client, "fallback_tx@example.com")
    _seed_ai_only_byok(factory, settings, user_id)

    attempted_strategies: list[str] = []

    async def fake_node_run(
        self, *, video_id: str, strategy: str, language: str = "en", **_: object
    ):
        attempted_strategies.append(strategy)
        if strategy == "youtubei":
            raise ExtractionError(
                "captions_unavailable", "No transcript panel in youtubei", retryable=False
            )
        return {
            "video_id": video_id,
            "title": "Fallback Transcript Video",
            "author": "ML Channel",
            "thumbnail_url": None,
            "duration_seconds": 120,
            "language": language,
            "chapters": [],
            "segments": _SAMPLE_SEGMENTS,
        }

    with (
        patch(
            "app.services.transcripts.extraction.strategies.OEmbedClient.fetch_metadata",
            new=AsyncMock(return_value=(None, 404)),
        ),
        patch(
            "app.services.transcripts.extraction.node_runner.NodeExtractorRunner.run",
            new=fake_node_run,
        ),
        patch(
            "app.services.transcripts.extraction.strategies.PythonTranscriptApiStrategy.extract",
            new=AsyncMock(side_effect=ExtractionError("captions_unavailable", "No captions")),
        ),
        patch("app.workers.job_worker.get_settings", return_value=settings),
    ):
        created = client.post(
            "/api/v1/courses",
            json={"source_url": "https://www.youtube.com/watch?v=aircAruvnKk"},
            headers=hdr,
        )
        assert created.status_code == 201
        job_id = UUID(created.json()["job"]["id"])

        finished = await run_job(
            job_id,
            session_factory=factory,
            llm_factory=lambda: _FakeGeminiBYOKLLM(),
        )

    assert finished is not None
    assert finished.status == JobStatus.COMPLETED
    assert attempted_strategies == ["youtubei", "youtube_transcript"]


@pytest.mark.asyncio
async def test_all_transcript_providers_fail_uses_gemini_video_fallback(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """4: If all transcript providers fail, Gemini direct-video fallback still works."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client, "geminifallback@example.com")
    _seed_ai_only_byok(factory, settings, user_id)

    video_calls: list[str] = []

    async def failing_node_run(
        self, *, video_id: str, strategy: str, language: str = "en", **_: object
    ):
        raise ExtractionError("captions_unavailable", "No captions", retryable=False)

    with (
        patch(
            "app.services.transcripts.extraction.strategies.OEmbedClient.fetch_metadata",
            new=AsyncMock(return_value=(None, 404)),
        ),
        patch(
            "app.services.transcripts.extraction.node_runner.NodeExtractorRunner.run",
            new=failing_node_run,
        ),
        patch(
            "app.services.transcripts.extraction.strategies.PythonTranscriptApiStrategy.extract",
            new=AsyncMock(side_effect=ExtractionError("captions_unavailable", "No captions")),
        ),
        patch("app.workers.job_worker.get_settings", return_value=settings),
    ):
        created = client.post(
            "/api/v1/courses",
            json={"source_url": "https://www.youtube.com/watch?v=aircAruvnKk"},
            headers=hdr,
        )
        assert created.status_code == 201
        job_id = UUID(created.json()["job"]["id"])

        finished = await run_job(
            job_id,
            session_factory=factory,
            llm_factory=lambda: _FakeGeminiBYOKLLM(on_video_call=video_calls),
        )

    assert finished is not None
    assert finished.status == JobStatus.COMPLETED
    assert len(video_calls) >= 1
    assert all("aircAruvnKk" in url for url in video_calls)


def test_missing_youtube_key_does_not_bypass_required_ai_key(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """5: Missing YouTube key does not bypass required AI-provider credentials."""
    client, _factory, _settings = yt_optional_env
    hdr, _user_id = _signup(client, "noai@example.com")

    status = client.get("/api/v1/byok/status", headers=hdr).json()
    assert status["setup_complete"] is False

    created = client.post(
        "/api/v1/courses",
        json={"source_url": "https://www.youtube.com/watch?v=aircAruvnKk"},
        headers=hdr,
    )
    assert created.status_code == 403
    assert created.json()["error"]["code"] == "byok_setup_incomplete"


def test_youtube_api_metadata_preserved_when_key_configured(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """6: Existing YouTube Data API metadata lookup still works when a key is configured."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client, "withyt@example.com")
    _seed_ai_only_byok(factory, settings, user_id)
    _seed_youtube_key(factory, settings, user_id)

    yt_meta = VideoMetadata(
        video_id="aircAruvnKk",
        title="Exact YouTube API Title",
        description="Official API description",
        channel_title="3Blue1Brown",
        duration_seconds=1153,
        thumbnail_url="https://i.ytimg.com/vi/aircAruvnKk/maxresdefault.jpg",
        chapters=[VideoChapter(index=0, title="Intro", start_seconds=0, end_seconds=120)],
    )

    with patch(
        "app.services.youtube.client.YouTubeClient.get_video",
        new=AsyncMock(return_value=yt_meta),
    ) as mock_get_video:
        preview = client.post(
            "/api/v1/courses/preview",
            json={"source_url": "https://www.youtube.com/watch?v=aircAruvnKk"},
            headers=hdr,
        )
        assert preview.status_code == 200
        assert preview.json()["title"] == "Exact YouTube API Title"
        assert preview.json()["duration_seconds"] == 1153
        assert preview.json()["chapter_count"] == 1

        created = client.post(
            "/api/v1/courses",
            json={"source_url": "https://www.youtube.com/watch?v=aircAruvnKk"},
            headers=hdr,
        )
        assert created.status_code == 201
        assert created.json()["course"]["total_duration_seconds"] == 1153
        assert mock_get_video.await_count == 2


@pytest.mark.asyncio
async def test_playlist_processing_without_youtube_key(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """7: Playlist preview, creation, and transcript-first processing work without a YT key."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client, "playlist@example.com")
    _seed_ai_only_byok(factory, settings, user_id)

    async def fake_run_playlist(self, *, playlist_id: str):
        return {
            "playlist_id": playlist_id,
            "title": "Public ML Playlist",
            "description": "Two lectures",
            "channel_title": "ML Channel",
            "items": [
                {
                    "video_id": "aircAruvnKk",
                    "title": "Lecture 1",
                    "position": 0,
                    "thumbnail_url": "https://i.ytimg.com/vi/aircAruvnKk/hqdefault.jpg",
                },
                {
                    "video_id": "IHZwWFHWa-w",
                    "title": "Lecture 2",
                    "position": 1,
                    "thumbnail_url": "https://i.ytimg.com/vi/IHZwWFHWa-w/hqdefault.jpg",
                },
            ],
        }

    async def fake_node_run(
        self, *, video_id: str, strategy: str, language: str = "en", **_: object
    ):
        return {
            "video_id": video_id,
            "title": f"Title {video_id}",
            "author": "ML Channel",
            "thumbnail_url": None,
            "duration_seconds": 120,
            "language": language,
            "chapters": [],
            "segments": _SAMPLE_SEGMENTS,
        }

    with (
        patch(
            "app.services.transcripts.extraction.node_runner.NodeExtractorRunner.run_playlist",
            new=fake_run_playlist,
        ),
        patch(
            "app.services.transcripts.extraction.node_runner.NodeExtractorRunner.run",
            new=fake_node_run,
        ),
        patch("app.workers.job_worker.get_settings", return_value=settings),
    ):
        preview = client.post(
            "/api/v1/courses/preview",
            json={"source_url": "https://www.youtube.com/playlist?list=PLZHQObOWTQDNU6R1_67000Dx_ZCJB-3pi"},
            headers=hdr,
        )
        assert preview.status_code == 200
        assert preview.json()["kind"] == "playlist"
        assert preview.json()["video_count"] == 2

        created = client.post(
            "/api/v1/courses",
            json={"source_url": "https://www.youtube.com/playlist?list=PLZHQObOWTQDNU6R1_67000Dx_ZCJB-3pi"},
            headers=hdr,
        )
        assert created.status_code == 201
        course_id = UUID(created.json()["course"]["id"])
        job_id = UUID(created.json()["job"]["id"])

        finished = await run_job(
            job_id,
            session_factory=factory,
            llm_factory=lambda: _FakeGeminiBYOKLLM(),
        )

    assert finished is not None
    assert finished.status == JobStatus.COMPLETED
    with factory() as db:
        from app.models.course import Course

        course = db.scalar(select(Course).where(Course.id == course_id))
        assert course is not None
        assert course.status == CourseStatus.READY


@pytest.mark.asyncio
async def test_unknown_duration_with_45min_start_succeeds_when_youtubei_is_90min(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """Unknown duration defers upper-bound check; 45m start succeeds on 90m youtubei video."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client, "start45_ok@example.com")
    _seed_ai_only_byok(factory, settings, user_id)

    long_segments = [
        {
            "text": (
                f"Segment {i} at {i * 30}s discussing optimization, regularization, "
                f"normalization, batch statistics, learning rates, and generalization bounds "
                f"for iteration {i * 19 + 7}."
            ),
            "start_time": float(i * 30),
            "duration": 30.0,
        }
        for i in range(180)  # 0s..5400s (90 minutes), ~36 WPM
    ]

    async def fake_node_run(
        self, *, video_id: str, strategy: str, language: str = "en", **_: object
    ):
        return {
            "video_id": video_id,
            "title": "90-Minute Deep Learning Lecture",
            "author": "ML Channel",
            "thumbnail_url": None,
            "duration_seconds": 5400,
            "language": language,
            "chapters": [],
            "segments": long_segments,
        }

    with (
        patch(
            "app.services.transcripts.extraction.strategies.OEmbedClient.fetch_metadata",
            new=AsyncMock(return_value=(None, 404)),
        ),
        patch(
            "app.services.transcripts.extraction.node_runner.NodeExtractorRunner.run",
            new=fake_node_run,
        ),
        patch(
            "app.services.transcripts.extraction.strategies.PythonTranscriptApiStrategy.extract",
            new=AsyncMock(side_effect=ExtractionError("captions_unavailable", "No captions")),
        ),
        patch("app.workers.job_worker.get_settings", return_value=settings),
    ):
        created = client.post(
            "/api/v1/courses",
            json={
                "source_url": "https://www.youtube.com/watch?v=aircAruvnKk",
                "start_time_seconds": 2700,  # 45 minutes
            },
            headers=hdr,
        )
        assert created.status_code == 201
        job_id = UUID(created.json()["job"]["id"])

        finished = await run_job(
            job_id,
            session_factory=factory,
            llm_factory=lambda: _FakeGeminiBYOKLLM(),
        )

    assert finished is not None
    assert finished.status == JobStatus.COMPLETED


@pytest.mark.asyncio
async def test_unknown_duration_with_45min_start_fails_when_youtubei_is_10min(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """Unknown duration defers check, then fails clearly once youtubei.js reveals 10m duration."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client, "start45_fail@example.com")
    _seed_ai_only_byok(factory, settings, user_id)

    short_segments = [
        {
            "text": (
                f"Short lecture segment {i} covering vectors, matrices, eigenvalues, "
                f"singular values, orthogonal projections, and linear transforms "
                f"in detail {i * 13 + 5}."
            ),
            "start_time": float(i * 10),
            "duration": 10.0,
        }
        for i in range(60)  # 0s..600s (10 minutes), ~100 WPM
    ]

    async def fake_node_run(
        self, *, video_id: str, strategy: str, language: str = "en", **_: object
    ):
        return {
            "video_id": video_id,
            "title": "10-Minute Lecture",
            "author": "ML Channel",
            "thumbnail_url": None,
            "duration_seconds": 600,
            "language": language,
            "chapters": [],
            "segments": short_segments,
        }

    with (
        patch(
            "app.services.transcripts.extraction.strategies.OEmbedClient.fetch_metadata",
            new=AsyncMock(return_value=(None, 404)),
        ),
        patch(
            "app.services.transcripts.extraction.node_runner.NodeExtractorRunner.run",
            new=fake_node_run,
        ),
        patch(
            "app.services.transcripts.extraction.strategies.PythonTranscriptApiStrategy.extract",
            new=AsyncMock(side_effect=ExtractionError("captions_unavailable", "No captions")),
        ),
        patch("app.workers.job_worker.get_settings", return_value=settings),
    ):
        created = client.post(
            "/api/v1/courses",
            json={
                "source_url": "https://www.youtube.com/watch?v=aircAruvnKk",
                "start_time_seconds": 2700,  # 45 minutes
            },
            headers=hdr,
        )
        assert created.status_code == 201
        job_id = UUID(created.json()["job"]["id"])

        finished = await run_job(
            job_id,
            session_factory=factory,
            llm_factory=lambda: _FakeGeminiBYOKLLM(),
        )

    assert finished is not None
    assert finished.status == JobStatus.FAILED
    assert finished.error_code == "invalid_start_time"
    assert finished.error_detail is not None
    assert "2700s" in finished.error_detail
    assert "600s" in finished.error_detail


def test_known_10min_duration_with_45min_start_rejected_immediately(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """Known 10-minute duration from YouTube API still rejects 45-minute start immediately."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client, "known10m@example.com")
    _seed_ai_only_byok(factory, settings, user_id)
    _seed_youtube_key(factory, settings, user_id)

    yt_meta = VideoMetadata(
        video_id="aircAruvnKk",
        title="10-Minute Video",
        description="Known duration",
        channel_title="3Blue1Brown",
        duration_seconds=600,
    )

    with patch(
        "app.services.youtube.client.YouTubeClient.get_video",
        new=AsyncMock(return_value=yt_meta),
    ):
        created = client.post(
            "/api/v1/courses",
            json={
                "source_url": "https://www.youtube.com/watch?v=aircAruvnKk",
                "start_time_seconds": 2700,
            },
            headers=hdr,
        )
    assert created.status_code == 422
    assert created.json()["error"]["code"] == "invalid_start_time"


@pytest.mark.asyncio
async def test_unknown_duration_with_negative_start_rejected(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """Unknown duration still rejects negative start_time_seconds at API and worker layers."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client, "negstart@example.com")
    _seed_ai_only_byok(factory, settings, user_id)

    with patch(
        "app.services.transcripts.extraction.strategies.OEmbedClient.fetch_metadata",
        new=AsyncMock(return_value=(None, 404)),
    ):
        bad_api = client.post(
            "/api/v1/courses",
            json={
                "source_url": "https://www.youtube.com/watch?v=aircAruvnKk",
                "start_time_seconds": -60,
            },
            headers=hdr,
        )
        assert bad_api.status_code == 422

        created = client.post(
            "/api/v1/courses",
            json={
                "source_url": "https://www.youtube.com/watch?v=aircAruvnKk",
                "start_time_seconds": 0,
            },
            headers=hdr,
        )
        assert created.status_code == 201
        course_id = UUID(created.json()["course"]["id"])
        job_id = UUID(created.json()["job"]["id"])

    from app.models.course import CourseVideo
    from app.services.llm.provider import LLMError
    from app.workers.video_mode import run_gemini_video_course

    with factory() as db:
        cv = db.scalar(select(CourseVideo).where(CourseVideo.course_id == course_id))
        assert cv is not None
        video_id = cv.video_id

    with pytest.raises(LLMError) as exc_info:
        await run_gemini_video_course(
            factory=factory,
            job_id=job_id,
            user_id=user_id,
            course_id=course_id,
            video_ids=[video_id],
            initial_checkpoint={},
            daily_target_minutes=30,
            study_weekdays=None,
            llm=_FakeGeminiBYOKLLM(),  # type: ignore[arg-type]
            start_time_seconds=-60,
        )
    assert exc_info.value.code == "invalid_start_time"


def test_byok_status_matrix_primary_ai_only_and_youtube_never_required(
    yt_optional_env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """Verify BYOK status matrix: YouTube & backup keys are optional; primary AI is required."""
    client, factory, settings = yt_optional_env
    hdr, user_id = _signup(client, "status_matrix@example.com")

    # 1. Missing primary AI key, no YouTube key, no backup key -> incomplete (AI only)
    missing_resp = client.get("/api/v1/byok/status", headers=hdr)
    assert missing_resp.status_code == 200
    missing_data = missing_resp.json()
    assert missing_data["setup_complete"] is False
    assert missing_data["youtube_configured"] is False
    assert missing_data["youtube_validated"] is False
    assert missing_data["backup_configured"] is False
    assert missing_data["backup_validated"] is False
    assert missing_data["missing_steps"] == ["Configure your primary AI provider key"]
    assert all("youtube" not in step.lower() for step in missing_data["missing_steps"])

    # 2. Pending/invalid primary AI key, no YouTube key -> incomplete (validate AI only)
    with factory() as db:
        aad = build_aad(str(user_id), "gemini", CredentialType.LLM.value)
        cred = UserProviderCredential(
            user_id=user_id,
            provider="gemini",
            credential_type=CredentialType.LLM,
            encrypted_api_key=encrypt_secret(
                "AIzaFakePendingKey123456", aad=aad, settings=settings
            ),
            key_hint="...3456",
            is_active=True,
            validation_status=ValidationStatus.PENDING,
        )
        db.add(cred)
        db.flush()
        db.add(
            UserAIConfig(
                user_id=user_id,
                primary_provider_id=cred.id,
                primary_model="gemini-2.5-flash",
                fallback_enabled=True,
            )
        )
        db.commit()

    pending_data = client.get("/api/v1/byok/status", headers=hdr).json()
    assert pending_data["setup_complete"] is False
    assert pending_data["missing_steps"] == ["Validate your primary AI provider key"]
    assert all("youtube" not in step.lower() for step in pending_data["missing_steps"])

    # Invalid primary AI key also remains incomplete and never cites YouTube
    with factory() as db:
        cred_row = db.scalar(
            select(UserProviderCredential).where(UserProviderCredential.user_id == user_id)
        )
        assert cred_row is not None
        cred_row.validation_status = ValidationStatus.INVALID
        db.commit()

    invalid_data = client.get("/api/v1/byok/status", headers=hdr).json()
    assert invalid_data["setup_complete"] is False
    assert invalid_data["missing_steps"] == ["Validate your primary AI provider key"]
    assert all("youtube" not in step.lower() for step in invalid_data["missing_steps"])

    # 3. Valid primary AI key + no YouTube key + no backup key -> setup complete
    with factory() as db:
        cred_row = db.scalar(
            select(UserProviderCredential).where(UserProviderCredential.user_id == user_id)
        )
        assert cred_row is not None
        cred_row.validation_status = ValidationStatus.VALID
        db.commit()

    ready_data = client.get("/api/v1/byok/status", headers=hdr).json()
    assert ready_data["setup_complete"] is True
    assert ready_data["primary_configured"] is True
    assert ready_data["primary_validated"] is True
    assert ready_data["youtube_configured"] is False
    assert ready_data["youtube_validated"] is False
    assert ready_data["backup_configured"] is False
    assert ready_data["backup_validated"] is False
    assert ready_data["missing_steps"] == []


@pytest.mark.asyncio
async def test_node_runner_falls_back_to_sync_subprocess_on_not_implemented(
    tmp_path: Path,
) -> None:
    """Windows SelectorEventLoop raises NotImplementedError; runner falls back to subprocess."""
    import io
    import json

    from app.services.transcripts.extraction.node_runner import NodeExtractorRunner

    fake_script = tmp_path / "extract.mjs"
    fake_script.write_text("// stub", encoding="utf-8")
    runner = NodeExtractorRunner(
        node_binary="node",
        extractor_dir=tmp_path,
        script_path=fake_script,
        require_node_modules=False,
    )
    fake_stdout = json.dumps({"ok": True, "data": {"video_id": "aircAruvnKk"}}).encode("utf-8")

    class _FakePopen:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(fake_stdout)
            self.stderr = io.BytesIO(b"")
            self.returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            _ = timeout
            return 0

        def kill(self) -> None:
            self.returncode = -9

    with (
        patch(
            "app.services.transcripts.extraction.node_runner.asyncio.create_subprocess_exec",
            new=AsyncMock(side_effect=NotImplementedError),
        ),
        patch(
            "app.services.transcripts.extraction.node_runner.subprocess.Popen",
            side_effect=_FakePopen,
        ) as mock_popen,
    ):
        result = await runner._run_raw(
            payload={"video_id": "aircAruvnKk", "strategy": "youtubei", "language": "en"},
            log_target="video=aircAruvnKk",
            strategy="youtubei",
        )

    assert result["ok"] is True
    assert result["data"]["video_id"] == "aircAruvnKk"
    assert mock_popen.call_count == 1
