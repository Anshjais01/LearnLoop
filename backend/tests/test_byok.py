"""Comprehensive security, functional, fallback, worker, and migration tests for BYOK."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Generator
from pathlib import Path
from typing import TypeVar
from unittest.mock import AsyncMock, patch
from uuid import UUID

import app.models  # noqa: F401
import httpx
import pytest
from alembic import command
from alembic.config import Config
from app.core.config import Settings, get_settings
from app.core.crypto import (
    EncryptionError,
    build_aad,
    decrypt_secret,
    encrypt_secret,
    generate_encryption_key,
    mask_api_key,
    sanitize_secret_text,
)
from app.core.db import Base, create_db_engine, get_db, get_sessionmaker
from app.core.errors import ServiceDisabledError, ValidationError
from app.core.rate_limit import limiter
from app.main import create_app
from app.models.byok import AIUsageLog, UserProviderCredential
from app.models.course import Course, CourseVideo, Transcript, Video
from app.models.enums import (
    CourseSourceType,
    CourseStatus,
    CredentialType,
    JobStage,
    JobStatus,
    TranscriptSource,
    ValidationStatus,
)
from app.models.schedule import ProcessingJob
from app.providers.base import BaseBYOKLLMProvider, ModelInfo, ProviderValidationResult
from app.providers.factory import FallbackBYOKLLMProvider, create_byok_llm_provider
from app.providers.registry import validate_custom_base_url
from app.providers.youtube import YouTubeProvider
from app.services.byok.service import BYOKService
from app.services.llm.provider import LLMError, LLMProviderError, LLMResult, TokenUsage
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
from app.workers.job_worker import run_job
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

T = TypeVar("T", bound=BaseModel)

TEST_MASTER_KEY = generate_encryption_key()
FAKE_YT_KEY = "AIzaSyFakeYouTubeKeyValue1234567890"
FAKE_GEMINI_KEY = "AIzaSyFakeGeminiKeyValue0987654321"
FAKE_GROQ_KEY = "gsk_FakeGroqSecretKeyValue1122334455"
FAKE_OPENAI_KEY = "sk-FakeOpenAISecretKeyValue6677889900"
FAKE_DEVELOPER_KEY = "fake-developer-platform-key-not-used"


class _StubBYOKLLM(BaseBYOKLLMProvider):
    def __init__(
        self,
        slug: str,
        model: str,
        *,
        fail_with: LLMError | None = None,
        response_text: str = "stub-ok",
    ) -> None:
        self.provider_slug = slug
        self._model = model
        self._fail_with = fail_with
        self._response_text = response_text
        self.calls: int = 0

    @property
    def model_name(self) -> str:
        return self._model

    async def validate_connection(self) -> ProviderValidationResult:
        return ProviderValidationResult(
            ok=True,
            status=ValidationStatus.VALID,
            message=f"Connected to {self.provider_slug}",
            available_models=[ModelInfo(id=self._model, display_name=self._model)],
        )

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo(id=self._model, display_name=self._model)]

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        return await self.generate_text(
            prompt, system=system, max_tokens=max_tokens, temperature=temperature
        )

    async def generate_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResult[str]:
        self.calls += 1
        if self._fail_with is not None:
            raise self._fail_with
        return LLMResult(
            value=self._response_text,
            model=self._model,
            usage=TokenUsage(input_tokens=12, output_tokens=8),
        )

    async def generate_structured(
        self,
        schema: type[T],
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> LLMResult[T]:
        self.calls += 1
        if self._fail_with is not None:
            raise self._fail_with
        usage = TokenUsage(input_tokens=15, output_tokens=25)
        if schema is ChunkOutline:
            val: BaseModel = ChunkOutline(
                chunk_index=0,
                topics=[
                    RawTopic(
                        title="Vectors",
                        summary="Intro to vectors.",
                        start_seconds=0.0,
                        end_seconds=300.0,
                        subtopics=[
                            RawSubtopic(title="Basics", start_seconds=0.0, end_seconds=300.0)
                        ],
                    )
                ],
            )
        elif schema is ReconciledOutline:
            val = ReconciledOutline(
                course_summary="Linear algebra intro.",
                topics=[
                    RawTopic(
                        title="Vectors",
                        summary="Intro to vectors.",
                        start_seconds=0.0,
                        end_seconds=300.0,
                        subtopics=[
                            RawSubtopic(title="Basics", start_seconds=0.0, end_seconds=300.0)
                        ],
                    )
                ],
            )
        elif schema is LessonNote:
            val = LessonNote(
                title="Vectors notes",
                summary="Vectors have magnitude and direction.",
                key_points=["Vectors have magnitude and direction."],
                key_terms=[
                    NoteKeyTerm(
                        term="Vector",
                        definition="Directed quantity.",
                        timestamp_seconds=0.0,
                    )
                ],
                recap="Review vector fundamentals.",
            )
        elif schema is QuizDraft:
            val = QuizDraft(
                questions=[
                    QuizQuestionCandidate(
                        question="What describes a vector?",
                        options=["Magnitude and direction", "Color", "Mass", "Time"],
                        correct_index=0,
                        explanation="Vectors carry magnitude and direction.",
                        evidence_quote="Vectors have magnitude and direction",
                        evidence_timestamp=0.0,
                    )
                ]
            )
        else:
            raise AssertionError(f"Unexpected schema {schema}")
        return LLMResult(value=schema.model_validate(val), model=self._model, usage=usage)

    async def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        self.calls += 1
        if self._fail_with is not None:
            raise self._fail_with
        yield self._response_text


def _make_settings(db_path: Path, *, encryption_key: str | None = TEST_MASTER_KEY) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        jwt_secret="byok-test-jwt-secret-at-least-32-chars-long!",
        byok_encryption_key=encryption_key,
        byok_enforce_setup=True,
        # Intentionally set fake developer/platform keys to prove they are NEVER used!
        gemini_api_key=FAKE_DEVELOPER_KEY,
        anthropic_api_key="sk-ant-DeveloperPlatformKeyMUSTNOTBEUSED",
        youtube_api_key=FAKE_DEVELOPER_KEY,
        rate_limit_auth="100/minute",
        rate_limit_ai="100/minute",
        rate_limit_default="500/minute",
    )


@pytest.fixture()
def env(tmp_path: Path) -> Generator[tuple[TestClient, sessionmaker[Session], Settings]]:
    db_path = tmp_path / "byok.db"
    settings = _make_settings(db_path)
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


def _signup(client: TestClient, email: str) -> tuple[dict[str, str], str]:
    resp = client.post(
        "/api/v1/auth/signup",
        json={
            "email": email,
            "password": "StrongPassword123!",
            "display_name": email.split("@")[0],
            "timezone": "UTC",
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return {"Authorization": f"Bearer {data['access_token']}"}, str(data["user"]["id"])


def test_aes_256_gcm_roundtrip_aad_binding_and_redaction() -> None:
    aad_a = build_aad("user-a", "gemini", "llm")
    aad_b = build_aad("user-b", "gemini", "llm")

    ct1 = encrypt_secret(FAKE_GEMINI_KEY, aad=aad_a, master_key=TEST_MASTER_KEY)
    ct2 = encrypt_secret(FAKE_GEMINI_KEY, aad=aad_a, master_key=TEST_MASTER_KEY)
    assert ct1 != ct2  # unique random nonce per encryption
    assert FAKE_GEMINI_KEY not in ct1
    assert decrypt_secret(ct1, aad=aad_a, master_key=TEST_MASTER_KEY) == FAKE_GEMINI_KEY

    # Ciphertext copied from User A cannot be decrypted under User B's AAD
    with pytest.raises(EncryptionError):
        decrypt_secret(ct1, aad=aad_b, master_key=TEST_MASTER_KEY)

    # Wrong master key fails decryption
    with pytest.raises(EncryptionError):
        decrypt_secret(ct1, aad=aad_a, master_key=generate_encryption_key())

    # Missing master key fails cleanly
    with pytest.raises(ServiceDisabledError) as exc_info:
        encrypt_secret(FAKE_GEMINI_KEY, aad=aad_a, master_key="")
    assert exc_info.value.code == "byok_encryption_key_missing"

    # Masking & redaction never leak full secret
    hint = mask_api_key(FAKE_GEMINI_KEY)
    assert FAKE_GEMINI_KEY not in hint
    assert hint.startswith("AIza") and hint.endswith("4321")

    scrubbed = sanitize_secret_text(
        f"Error using key={FAKE_GROQ_KEY} and {FAKE_OPENAI_KEY} Bearer {FAKE_GEMINI_KEY}",
        (FAKE_GROQ_KEY, FAKE_OPENAI_KEY, FAKE_GEMINI_KEY),
    )
    assert FAKE_GROQ_KEY not in scrubbed
    assert FAKE_OPENAI_KEY not in scrubbed
    assert FAKE_GEMINI_KEY not in scrubbed


def test_custom_base_url_ssrf_guard() -> None:
    public_addr = [(2, 1, 6, "", ("93.184.216.34", 443))]
    with patch("app.providers.registry.socket.getaddrinfo", return_value=public_addr):
        norm, host = validate_custom_base_url("https://api.example.com/v1/", is_production=True)
    assert norm == "https://api.example.com/v1"
    assert host == "https://api.example.com"

    with pytest.raises(ValidationError):
        validate_custom_base_url("http://api.example.com/v1", is_production=True)
    with pytest.raises(ValidationError):
        validate_custom_base_url("https://169.254.169.254/latest", is_production=True)
    with pytest.raises(ValidationError):
        validate_custom_base_url("https://10.0.0.1/v1", is_production=True)
    with pytest.raises(ValidationError):
        validate_custom_base_url("https://localhost:8080/v1", is_production=True)


def test_byok_endpoints_auth_isolation_and_no_key_leakage(
    env: tuple[TestClient, sessionmaker[Session], Settings],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, factory, _settings = env
    caplog.set_level(logging.DEBUG)

    # Unauthenticated access rejected
    assert client.get("/api/v1/byok/providers").status_code == 401
    assert client.get("/api/v1/byok/credentials").status_code == 401
    assert client.get("/api/v1/byok/status").status_code == 401

    hdr_a, user_a_id = _signup(client, "alice@example.com")
    hdr_b, _user_b_id = _signup(client, "bob@example.com")

    # Alice saves Gemini key; response NEVER contains plaintext key
    save_resp = client.post(
        "/api/v1/byok/credentials",
        json={
            "provider": "gemini",
            "credential_type": "llm",
            "api_key": FAKE_GEMINI_KEY,
        },
        headers=hdr_a,
    )
    assert save_resp.status_code == 201, save_resp.text
    cred_id = save_resp.json()["id"]
    assert FAKE_GEMINI_KEY not in save_resp.text
    assert save_resp.json()["key_hint"].startswith("AIza")

    # Confirm ciphertext (not plaintext) is stored in DB
    with factory() as db:
        row = db.scalar(
            select(UserProviderCredential).where(UserProviderCredential.id == UUID(cred_id))
        )
        assert row is not None
        assert row.encrypted_api_key.startswith("v1:")
        assert FAKE_GEMINI_KEY not in row.encrypted_api_key

    # Listing credentials never exposes raw key
    list_a = client.get("/api/v1/byok/credentials", headers=hdr_a)
    assert list_a.status_code == 200
    assert FAKE_GEMINI_KEY not in list_a.text

    # Bob cannot see, update, delete, test, or list models for Alice's credential
    assert client.get("/api/v1/byok/credentials", headers=hdr_b).json() == []
    assert (
        client.patch(
            f"/api/v1/byok/credentials/{cred_id}",
            json={"display_label": "stolen"},
            headers=hdr_b,
        ).status_code
        == 404
    )
    assert client.delete(f"/api/v1/byok/credentials/{cred_id}", headers=hdr_b).status_code == 404
    assert client.post(f"/api/v1/byok/credentials/{cred_id}/test", headers=hdr_b).status_code == 404
    assert (
        client.get(f"/api/v1/byok/credentials/{cred_id}/models", headers=hdr_b).status_code == 404
    )

    # Confirm logs never captured Alice's raw key
    assert FAKE_GEMINI_KEY not in caplog.text

    # Existing course owned by Alice remains readable even when BYOK is incomplete
    with factory() as db:
        db.add(
            Course(
                user_id=UUID(user_a_id),
                source_type=CourseSourceType.VIDEO,
                source_url="https://www.youtube.com/watch?v=existing123",
                title="Pre-BYOK Course",
                status=CourseStatus.READY,
                total_duration_seconds=600,
            )
        )
        db.commit()
    assert len(client.get("/api/v1/courses", headers=hdr_a).json()) == 1

    # Preview works via oEmbed without a YouTube key, but course creation still requires
    # the user's primary AI key (developer platform env keys are NOT used).
    from app.services.transcripts.extraction.models import VideoMetadataLite

    with patch(
        "app.services.transcripts.extraction.strategies.OEmbedClient.fetch_metadata",
        new=AsyncMock(
            return_value=(
                VideoMetadataLite(
                    video_id="aircAruvnKk",
                    title="Public Preview",
                    author="3Blue1Brown",
                ),
                200,
            )
        ),
    ):
        preview = client.post(
            "/api/v1/courses/preview",
            json={"source_url": "https://www.youtube.com/watch?v=aircAruvnKk"},
            headers=hdr_a,
        )
    assert preview.status_code == 200
    assert preview.json()["title"] == "Public Preview"

    create = client.post(
        "/api/v1/courses",
        json={"source_url": "https://www.youtube.com/watch?v=aircAruvnKk"},
        headers=hdr_a,
    )
    assert create.status_code == 403
    assert create.json()["error"]["code"] == "byok_setup_incomplete"


@pytest.mark.asyncio
async def test_youtube_and_llm_validation_mocked() -> None:
    def yt_handler(request: httpx.Request) -> httpx.Response:
        key = request.url.params.get("key")
        if key == "disabled":
            return httpx.Response(
                403,
                json={"error": {"errors": [{"reason": "accessNotConfigured"}], "message": "Off"}},
            )
        if key == "quota":
            return httpx.Response(
                403,
                json={"error": {"errors": [{"reason": "quotaExceeded"}], "message": "Quota"}},
            )
        if key == "bad":
            return httpx.Response(
                400,
                json={"error": {"errors": [{"reason": "keyInvalid"}], "message": "Bad key"}},
            )
        return httpx.Response(200, json={"items": [{"id": "dQw4w9WgXcQ"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(yt_handler)) as hc:
        assert (await YouTubeProvider("good", http_client=hc).validate_connection()).ok is True
        assert (
            await YouTubeProvider("bad", http_client=hc).validate_connection()
        ).status == ValidationStatus.INVALID
        assert (
            await YouTubeProvider("disabled", http_client=hc).validate_connection()
        ).status == ValidationStatus.API_NOT_ENABLED
        assert (
            await YouTubeProvider("quota", http_client=hc).validate_connection()
        ).status == ValidationStatus.QUOTA_EXCEEDED

    def groq_handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization", "")
        if "invalid" in auth:
            return httpx.Response(401, json={"error": {"message": "Invalid API Key"}})
        if "quota" in auth:
            return httpx.Response(
                429,
                json={"error": {"message": "insufficient_quota: billing limit reached"}},
            )
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "llama-3.3-70b-versatile"}]})
        return httpx.Response(
            200,
            json={
                "model": "llama-3.3-70b-versatile",
                "choices": [{"message": {"content": "Hello from Groq"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(groq_handler)) as hc:
        groq = create_byok_llm_provider(
            "groq", api_key=FAKE_GROQ_KEY, model="llama-3.3-70b-versatile", http_client=hc
        )
        res_v = await groq.validate_connection()
        assert res_v.ok is True
        assert [m.id for m in res_v.available_models] == ["llama-3.3-70b-versatile"]
        gen = await groq.generate("Say hi")
        assert gen.value == "Hello from Groq"
        assert gen.usage.input_tokens == 5

        groq_bad = create_byok_llm_provider(
            "groq", api_key="invalid-key", model="llama-3.3-70b-versatile", http_client=hc
        )
        assert (await groq_bad.validate_connection()).status == ValidationStatus.INVALID

        groq_quota = create_byok_llm_provider(
            "groq", api_key="quota-key", model="llama-3.3-70b-versatile", http_client=hc
        )
        assert (await groq_quota.validate_connection()).status == ValidationStatus.QUOTA_EXCEEDED


@pytest.mark.asyncio
async def test_fallback_rules_and_usage_recording() -> None:
    recorded: list[tuple[str, str, bool, str | None]] = []

    def _rec(
        prov: str,
        model: str,
        _op: str,
        _usage: TokenUsage | None,
        status: str,
        fb: bool,
        code: str | None,
    ) -> None:
        recorded.append((prov, status, fb, code))

    # 1. Transient 503 -> bounded retries on primary -> falls back to Groq backup
    err_503 = LLMProviderError("Overloaded")
    err_503.code = "llm_high_demand"
    primary_503 = _StubBYOKLLM("gemini", "gemini-2.5-flash", fail_with=err_503)
    backup_ok = _StubBYOKLLM("groq", "llama-3.3-70b-versatile", response_text="from-groq")
    wrapped = FallbackBYOKLLMProvider(
        primary_503,
        backup=backup_ok,
        fallback_enabled=True,
        max_primary_attempts=2,
        usage_recorder=_rec,
    )
    out = await wrapped.generate_text("Hi")
    assert out.value == "from-groq"
    assert primary_503.calls == 2  # bounded retries
    assert backup_ok.calls == 1
    assert wrapped.last_provider_used == "groq"
    assert wrapped.last_used_fallback is True
    assert recorded[-1] == ("groq", "success", True, None)

    # 2. Invalid credentials -> skip primary retries, switch immediately to user's backup
    err_auth = LLMProviderError("Invalid key")
    err_auth.code = "llm_auth_failed"
    primary_auth = _StubBYOKLLM("gemini", "gemini-2.5-flash", fail_with=err_auth)
    backup_auth = _StubBYOKLLM("groq", "llama-3.3-70b-versatile", response_text="from-groq-auth")
    wrapped_auth = FallbackBYOKLLMProvider(
        primary_auth, backup=backup_auth, fallback_enabled=True
    )
    out_auth = await wrapped_auth.generate_text("Hi")
    assert out_auth.value == "from-groq-auth"
    assert primary_auth.calls == 1
    assert backup_auth.calls == 1
    assert wrapped_auth.last_used_fallback is True

    # 3. Quota/billing exhaustion -> skip primary retries, switch immediately to user's backup
    err_quota = LLMProviderError("Billing quota exceeded")
    err_quota.code = "llm_quota_exceeded"
    primary_quota = _StubBYOKLLM("gemini", "gemini-2.5-flash", fail_with=err_quota)
    backup_quota = _StubBYOKLLM("groq", "llama-3.3-70b-versatile", response_text="from-groq-quota")
    wrapped_quota = FallbackBYOKLLMProvider(
        primary_quota, backup=backup_quota, fallback_enabled=True
    )
    out_quota = await wrapped_quota.generate_text("Hi")
    assert out_quota.value == "from-groq-quota"
    assert primary_quota.calls == 1
    assert backup_quota.calls == 1
    assert wrapped_quota.last_used_fallback is True

    # 3b. Quota exhaustion without backup -> raises with actionable Settings hint
    primary_no_bk = _StubBYOKLLM("gemini", "gemini-2.5-flash", fail_with=err_quota)
    wrapped_no_bk = FallbackBYOKLLMProvider(primary_no_bk, backup=None, fallback_enabled=True)
    with pytest.raises(LLMError) as exc_nb:
        await wrapped_no_bk.generate_text("Hi")
    assert exc_nb.value.code == "llm_quota_exceeded"
    assert "Settings -> API Providers" in exc_nb.value.message

    # 4. Fallback disabled -> does not switch even on 503
    backup_unused = _StubBYOKLLM("groq", "llama-3.3-70b-versatile")
    wrapped_disabled = FallbackBYOKLLMProvider(
        _StubBYOKLLM("gemini", "gemini-2.5-flash", fail_with=err_503),
        backup=backup_unused,
        fallback_enabled=False,
    )
    with pytest.raises(LLMError) as exc_d:
        await wrapped_disabled.generate_text("Hi")
    assert exc_d.value.code == "llm_high_demand"
    assert backup_unused.calls == 0


@pytest.mark.asyncio
async def test_worker_loads_user_credentials_fresh_survives_restart_and_respects_delete(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "worker_byok.db"
    settings = _make_settings(db_path)
    engine = create_db_engine(settings.database_url)
    Base.metadata.create_all(engine)
    factory_1 = get_sessionmaker(engine)

    # Create user, credentials, course, transcript, and queued job in factory_1
    from app.models.auth import User

    with factory_1() as db:
        user = User(
            email="worker@example.com",
            password_hash="hash",
            display_name="Worker User",
        )
        db.add(user)
        db.flush()
        svc = BYOKService(db, settings=settings)
        yt = svc.upsert_credential(
            user.id,
            provider="youtube",
            credential_type=CredentialType.YOUTUBE,
            api_key=FAKE_YT_KEY,
        )
        yt.validation_status = ValidationStatus.VALID
        prim = svc.upsert_credential(
            user.id,
            provider="gemini",
            credential_type=CredentialType.LLM,
            api_key=FAKE_GEMINI_KEY,
        )
        prim.validation_status = ValidationStatus.VALID
        bak = svc.upsert_credential(
            user.id,
            provider="groq",
            credential_type=CredentialType.LLM,
            api_key=FAKE_GROQ_KEY,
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
        assert svc.get_setup_status(user.id).setup_complete is True

        v = Video(
            user_id=user.id,
            youtube_video_id="vid12345678",
            source_url="https://www.youtube.com/watch?v=vid12345678",
            title="Vectors 101",
            duration_seconds=300,
        )
        db.add(v)
        db.flush()
        c = Course(
            user_id=user.id,
            source_type=CourseSourceType.VIDEO,
            source_url=v.source_url,
            title="Vectors 101",
            status=CourseStatus.PENDING,
            total_duration_seconds=300,
        )
        db.add(c)
        db.flush()
        db.add(CourseVideo(user_id=user.id, course_id=c.id, video_id=v.id, position=0))
        db.add(
            Transcript(
                user_id=user.id,
                video_id=v.id,
                source=TranscriptSource.UPLOAD_SRT,
                language="en",
                has_timestamps=True,
                content_hash="abc123",
                raw_text="Vectors have magnitude and direction.",
                segments=[
                    {
                        "index": 0,
                        "text": "Vectors have magnitude and direction.",
                        "start_seconds": 0.0,
                        "end_seconds": 300.0,
                    }
                ],
                word_count=5,
            )
        )
        job = ProcessingJob(
            user_id=user.id,
            course_id=c.id,
            stage=JobStage.QUEUED,
            status=JobStatus.QUEUED,
        )
        db.add(job)
        db.commit()
        job_id = job.id
        user_id = user.id
        course_id = c.id
        prim_id = prim.id

    # Simulate worker restart with a brand-new engine & sessionmaker
    engine_restarted = create_db_engine(settings.database_url)
    factory_2 = get_sessionmaker(engine_restarted)
    stub_gemini = _StubBYOKLLM("gemini", "gemini-2.5-flash")

    with (
        patch("app.services.byok.service.get_settings", return_value=settings),
        patch("app.services.byok.service.create_byok_llm_provider", return_value=stub_gemini),
    ):
        done = await run_job(job_id, session_factory=factory_2)
        assert done is not None
        assert done.status == JobStatus.COMPLETED, done.error_detail
        assert (done.checkpoint_data or {}).get("provider_used") == "gemini"
        assert stub_gemini.calls >= 3

    # Verify usage logs persisted
    with factory_2() as db:
        logs = list(db.scalars(select(AIUsageLog).where(AIUsageLog.user_id == user_id)).all())
        assert len(logs) >= 3
        assert all(log.provider == "gemini" for log in logs)
        # Ensure deleted primary credential blocks subsequent jobs (no platform key fallback!)
        BYOKService(db, settings=settings).delete_credential(user_id, prim_id)
        job2 = ProcessingJob(
            user_id=user_id,
            course_id=course_id,
            stage=JobStage.QUEUED,
            status=JobStatus.QUEUED,
        )
        db.add(job2)
        db.commit()
        job2_id = job2.id

    with patch("app.services.byok.service.get_settings", return_value=settings):
        failed = await run_job(job2_id, session_factory=factory_2)
        assert failed is not None
        assert failed.status == JobStatus.FAILED
        assert failed.error_code == "byok_llm_required"

    engine_restarted.dispose()
    engine.dispose()


def test_alembic_byok_migration_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "alembic_byok.db"
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.cmd_opts = type("Opts", (), {"x": [f"db_url=sqlite:///{db_path.as_posix()}"]})()

    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "0001_initial_schema")
    command.upgrade(alembic_cfg, "head")

    # Verify health endpoint reports byok_only cleanly
    settings = _make_settings(db_path)
    app = create_app(settings)
    with TestClient(app) as client:
        assert json.loads(client.get("/api/health").text)["status"] == "ok"


@pytest.mark.asyncio
async def test_end_to_end_definition_of_done_with_groq_fallback(
    env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """New user configures & validates YouTube + Gemini + Groq, creates course, falls back."""
    client, factory, settings = env
    hdr, user_id_str = _signup(client, "dod@example.com")
    user_id = UUID(user_id_str)

    # 1. Save YouTube, Gemini (primary), and Groq (backup) keys via HTTP API
    yt_id = client.post(
        "/api/v1/byok/credentials",
        json={"provider": "youtube", "credential_type": "youtube", "api_key": FAKE_YT_KEY},
        headers=hdr,
    ).json()["id"]
    gem_id = client.post(
        "/api/v1/byok/credentials",
        json={"provider": "gemini", "credential_type": "llm", "api_key": FAKE_GEMINI_KEY},
        headers=hdr,
    ).json()["id"]
    groq_id = client.post(
        "/api/v1/byok/credentials",
        json={"provider": "groq", "credential_type": "llm", "api_key": FAKE_GROQ_KEY},
        headers=hdr,
    ).json()["id"]

    # Configure primary Gemini + backup Groq
    cfg_resp = client.patch(
        "/api/v1/byok/config",
        json={
            "primary_provider_id": gem_id,
            "backup_provider_id": groq_id,
            "primary_model": "gemini-2.5-flash",
            "backup_model": "llama-3.3-70b-versatile",
            "fallback_enabled": True,
        },
        headers=hdr,
    )
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["primary_provider"] == "gemini"
    assert cfg_resp.json()["backup_provider"] == "groq"

    # Not complete until validated
    assert client.get("/api/v1/byok/status", headers=hdr).json()["setup_complete"] is False

    # Validate all three using mocked HTTP transports
    def _mock_transport(request: httpx.Request) -> httpx.Response:
        if "googleapis.com/youtube" in str(request.url):
            return httpx.Response(200, json={"items": [{"id": "dQw4w9WgXcQ"}]})
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "models/gemini-2.5-flash",
                            "displayName": "Gemini 2.5 Flash",
                            "supportedGenerationMethods": ["generateContent"],
                        }
                    ]
                },
            )
        if "api.groq.com" in str(request.url):
            return httpx.Response(200, json={"data": [{"id": "llama-3.3-70b-versatile"}]})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_transport)) as hc:
        with factory() as db:
            svc = BYOKService(db, settings=settings, http_client=hc)
            for cid in (yt_id, gem_id, groq_id):
                _, res = await svc.validate_credential(user_id, UUID(cid))
                assert res.ok is True
            db.commit()

    # Now BYOK setup is complete
    status = client.get("/api/v1/byok/status", headers=hdr).json()
    assert status["setup_complete"] is True
    assert status["missing_steps"] == []

    # 2. Create YouTube course (mocking metadata fetch via YouTubeProvider)
    from app.services.youtube.client import VideoMetadata

    fake_meta = VideoMetadata(
        video_id="dQw4w9WgXcQ",
        title="BYOK Vectors",
        description="Linear algebra vectors",
        channel_title="Math",
        duration_seconds=300,
    )
    with patch("app.services.youtube.client.YouTubeClient.get_video", return_value=fake_meta):
        created = client.post(
            "/api/v1/courses",
            json={"source_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
            headers=hdr,
        )
        assert created.status_code == 201, created.text
        course_id = created.json()["course"]["id"]
        job_id = UUID(created.json()["job"]["id"])

    # Attach transcript and run worker where Gemini fails with 503 -> falls back to Groq!
    tx = client.post(
        f"/api/v1/courses/{course_id}/transcript",
        json={
            "content": "1\n00:00:00,000 --> 00:05:00,000\nVectors have magnitude and direction.\n",
            "format": "srt",
        },
        headers=hdr,
    )
    assert tx.status_code == 201, tx.text
    job_tx_id = UUID(tx.json()["job"]["id"])
    assert job_tx_id != job_id

    err_503 = LLMProviderError("Gemini overloaded")
    err_503.code = "llm_high_demand"
    gem_stub = _StubBYOKLLM("gemini", "gemini-2.5-flash", fail_with=err_503)
    groq_stub = _StubBYOKLLM("groq", "llama-3.3-70b-versatile")

    def _stub_factory(slug: str, **kwargs: object) -> BaseBYOKLLMProvider:
        return gem_stub if slug == "gemini" else groq_stub

    with (
        patch("app.services.byok.service.get_settings", return_value=settings),
        patch("app.services.byok.service.create_byok_llm_provider", side_effect=_stub_factory),
    ):
        done = await run_job(job_tx_id, session_factory=factory)
        assert done is not None
        assert done.status == JobStatus.COMPLETED, done.error_detail
        assert (done.checkpoint_data or {}).get("provider_used") == "groq"
        assert (done.checkpoint_data or {}).get("used_fallback") is True

    # 3. Verify usage API reports BOTH primary errors and Groq fallback successes
    usage = client.get("/api/v1/byok/usage", headers=hdr)
    assert usage.status_code == 200
    assert FAKE_GEMINI_KEY not in usage.text
    assert FAKE_GROQ_KEY not in usage.text
    assert any(
        r["provider"] == "groq" and r["fallback_count"] > 0 for r in usage.json()["summary"]
    )
    assert any(
        r["provider"] == "gemini" and r["status"] == "error" for r in usage.json()["recent"]
    )


def test_backup_ai_provider_is_optional_for_setup_and_course_creation(
    env: tuple[TestClient, sessionmaker[Session], Settings],
) -> None:
    """YouTube + primary AI validated is sufficient; backup AI is optional."""
    from app.services.youtube.client import VideoMetadata

    client, factory, settings = env
    hdr, user_id_str = _signup(client, "nobackup@example.com")
    user_id = UUID(user_id_str)

    with factory() as db:
        svc = BYOKService(db, settings=settings)
        yt = svc.upsert_credential(
            user_id,
            provider="youtube",
            credential_type=CredentialType.YOUTUBE,
            api_key=FAKE_YT_KEY,
        )
        yt.validation_status = ValidationStatus.VALID
        prim = svc.upsert_credential(
            user_id,
            provider="gemini",
            credential_type=CredentialType.LLM,
            api_key=FAKE_GEMINI_KEY,
        )
        prim.validation_status = ValidationStatus.VALID
        svc.update_ai_config(
            user_id,
            primary_provider_id=prim.id,
            primary_model="gemini-2.5-flash",
            fallback_enabled=True,
        )
        db.commit()

    status = client.get("/api/v1/byok/status", headers=hdr).json()
    assert status["setup_complete"] is True
    assert status["backup_configured"] is False
    assert status["backup_validated"] is False
    assert status["missing_steps"] == []

    # Course creation succeeds without any backup provider configured.
    fake_meta = VideoMetadata(
        video_id="dQw4w9WgXcQ",
        title="No Backup Needed",
        description="Works with primary alone",
        channel_title="Channel",
        duration_seconds=300,
    )
    with patch("app.services.youtube.client.YouTubeClient.get_video", return_value=fake_meta):
        created = client.post(
            "/api/v1/courses",
            json={"source_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
            headers=hdr,
        )
    assert created.status_code == 201, created.text

    # Runtime provider resolves cleanly with no backup LLM.
    with factory() as db:
        resolved = BYOKService(db, settings=settings).resolve_llm_provider(user_id)
        assert resolved._backup is None

