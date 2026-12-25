"""Regression tests for Security Remediation Phase 1."""

from __future__ import annotations

import json
import socket
from collections.abc import AsyncIterator, Generator
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from app.core.config import Settings, get_settings
from app.core.crypto import generate_encryption_key
from app.core.db import Base, create_db_engine, get_db, get_sessionmaker
from app.core.errors import ValidationError
from app.core.rate_limit import limiter
from app.main import create_app
from app.models.course import Course, CourseVideo, Video
from app.models.curriculum import Lesson, Topic
from app.models.enums import CourseSourceType, CourseStatus
from app.providers.llm.openai_compatible import OpenAICompatibleBYOKProvider
from app.providers.registry import validate_custom_base_url
from app.services.llm.provider import LLMProviderError
from fastapi.testclient import TestClient
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.orm import Session, sessionmaker

_TEST_KEY = generate_encryption_key()


def _make_app_env(
    tmp_path: Path,
    *,
    environment: str = "test",
    cookie_secure: bool = False,
) -> tuple[TestClient, sessionmaker[Session], Settings]:
    db_path = tmp_path / f"sec_{environment}.db"
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment=environment,  # type: ignore[arg-type]
        debug=False,
        cookie_secure=cookie_secure,
        database_url=f"sqlite:///{db_path.as_posix()}",
        jwt_secret="security-phase1-test-secret-at-least-32-chars!",
        byok_encryption_key=_TEST_KEY,
        rate_limit_auth="100/minute",
        rate_limit_ai="100/minute",
        rate_limit_default="500/minute",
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
    return TestClient(app), factory, settings


def _signup(client: TestClient, email: str) -> tuple[dict[str, str], str]:
    resp = client.post(
        "/api/v1/auth/signup",
        json={
            "email": email,
            "password": "StrongPassword123!",
            "display_name": "Sec Tester",
            "timezone": "UTC",
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return {"Authorization": f"Bearer {data['access_token']}"}, str(data["user"]["id"])


# ---------------------------------------------------------------------------
# 1. BYOK SSRF protections (DNS resolution, IPv6 mapped, redirects, bodies)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://api.public.example/v1",
        "https://localhost/v1",
        "https://sub.localhost/v1",
        "https://service.internal/v1",
        "https://printer.local/v1",
        "https://127.0.0.1/v1",
        "https://10.0.0.5/v1",
        "https://172.16.0.1/v1",
        "https://192.168.1.1/v1",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/v1",
        "https://[::ffff:127.0.0.1]/v1",
        "https://[::ffff:169.254.169.254]/v1",
        "https://100.64.0.1/v1",
        "https://user:pass@api.public.example/v1",
        "https://api.public.example/v1#frag",
        "https://metadata.google.internal/computeMetadata/v1",
    ],
)
def test_ssrf_blocks_forbidden_urls_in_prod_and_staging(bad_url: str) -> None:
    with pytest.raises(ValidationError):
        validate_custom_base_url(bad_url, is_production=True)


def test_ssrf_blocks_dns_resolving_to_private_or_mixed_ips() -> None:
    private_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.30.40", 443))]
    with (
        patch("app.providers.registry.socket.getaddrinfo", return_value=private_dns),
        pytest.raises(ValidationError) as exc_priv,
    ):
        validate_custom_base_url("https://evil.example/v1", is_production=True)
    assert exc_priv.value.code == "forbidden_base_url"

    mixed_dns = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443)),
    ]
    with (
        patch("app.providers.registry.socket.getaddrinfo", return_value=mixed_dns),
        pytest.raises(ValidationError) as exc_mix,
    ):
        validate_custom_base_url("https://dual.example/v1", is_production=True)
    assert exc_mix.value.code == "forbidden_base_url"

    with (
        patch(
            "app.providers.registry.socket.getaddrinfo",
            side_effect=socket.gaierror("NXDOMAIN"),
        ),
        pytest.raises(ValidationError) as exc_dns,
    ):
        validate_custom_base_url("https://missing.example/v1", is_production=True)
    assert exc_dns.value.code == "base_url_dns_failed"

    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with patch("app.providers.registry.socket.getaddrinfo", return_value=public_dns):
        norm, host = validate_custom_base_url("https://api.openai.com/v1/", is_production=True)
    assert norm == "https://api.openai.com/v1"
    assert host == "https://api.openai.com"


def test_ssrf_applies_equally_to_staging_environment(tmp_path: Path) -> None:
    client, _factory, _settings = _make_app_env(tmp_path, environment="staging")
    with client:
        hdr, _uid = _signup(client, "staging@example.com")
        resp = client.post(
            "/api/v1/byok/credentials",
            json={
                "provider": "openai_compatible",
                "credential_type": "llm",
                "api_key": "sk-test-staging-value-123456",
                "base_url": "https://10.0.0.1/v1",
            },
            headers=hdr,
        )
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "forbidden_base_url"


@pytest.mark.asyncio
async def test_openai_compatible_blocks_redirects_and_hides_upstream_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                302,
                headers={"Location": "http://169.254.169.254/latest/meta-data"},
            )
        return httpx.Response(500, text="INTERNAL_STACK_TRACE_SECRET_LEAK")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        provider = OpenAICompatibleBYOKProvider(
            "sk-test-key-1234567890",
            base_url="https://api.provider.example/v1",
            model="test-model",
            http_client=hc,
            enforce_ssrf=True,
        )
        val = await provider.validate_connection()
        assert val.ok is False
        assert val.error_code == "llm_redirect_blocked"
        assert "169.254.169.254" not in val.message

        with pytest.raises(LLMProviderError) as exc:
            await provider.generate_text("hello")
        assert "INTERNAL_STACK_TRACE_SECRET_LEAK" not in exc.value.message


@pytest.mark.asyncio
async def test_openai_compatible_response_format_retry_without_leaking_body() -> None:
    class _Tiny(BaseModel):
        answer: str

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = json.loads(request.content.decode("utf-8"))
        if calls == 1:
            assert "response_format" in body
            return httpx.Response(400, text="Unsupported field: response_format INTERNAL_TOKEN")
        assert "response_format" not in body
        return httpx.Response(
            200,
            json={
                "model": "test-model",
                "choices": [{"message": {"content": '{"answer": "ok"}'}, "finish_reason": "stop"}],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        provider = OpenAICompatibleBYOKProvider(
            "sk-test-key-1234567890",
            base_url="https://api.provider.example/v1",
            model="test-model",
            http_client=hc,
        )
        res = await provider.generate_structured(_Tiny, "hi")
        assert res.value.answer == "ok"
        assert calls == 2


# ---------------------------------------------------------------------------
# 2. Transcript payload limits (paste & upload)
# ---------------------------------------------------------------------------


def test_transcript_paste_and_upload_limits_enforced(tmp_path: Path) -> None:
    client, factory, _settings = _make_app_env(tmp_path)
    with client:
        hdr, uid_str = _signup(client, "limits@example.com")
        from uuid import UUID

        uid = UUID(uid_str)
        with factory() as db:
            video = Video(
                user_id=uid,
                youtube_video_id="vidlim12345",
                source_url="https://www.youtube.com/watch?v=vidlim12345",
                title="Limit test",
                duration_seconds=300,
            )
            db.add(video)
            db.flush()
            course = Course(
                user_id=uid,
                source_type=CourseSourceType.VIDEO,
                source_url=video.source_url,
                title="Limit Course",
                status=CourseStatus.NEEDS_TRANSCRIPT,
                total_duration_seconds=300,
            )
            db.add(course)
            db.flush()
            db.add(CourseVideo(user_id=uid, course_id=course.id, video_id=video.id, position=0))
            db.commit()
            course_id = str(course.id)

        # Oversized ASCII paste rejected (422 from Pydantic max_length)
        oversized_ascii = "a" * (5 * 1024 * 1024 + 1)
        r_ascii = client.post(
            f"/api/v1/courses/{course_id}/transcript",
            json={"content": oversized_ascii, "format": "plain_text"},
            headers=hdr,
        )
        assert r_ascii.status_code == 422

        # Oversized multi-byte UTF-8 paste (<5M chars, >5M bytes) rejected with 413
        oversized_utf8 = "é" * (3 * 1024 * 1024)  # 6 MB UTF-8 bytes
        r_utf8 = client.post(
            f"/api/v1/courses/{course_id}/transcript",
            json={"content": oversized_utf8, "format": "plain_text"},
            headers=hdr,
        )
        assert r_utf8.status_code == 413
        assert r_utf8.json()["error"]["code"] == "transcript_too_large"

        # Oversized file upload returns 413
        r_upload = client.post(
            f"/api/v1/courses/{course_id}/transcript/upload",
            files={"file": ("big.txt", b"x" * (5 * 1024 * 1024 + 1), "text/plain")},
            headers=hdr,
        )
        assert r_upload.status_code == 413
        assert r_upload.json()["error"]["code"] == "file_too_large"


# ---------------------------------------------------------------------------
# 3. Assistant SSE error sanitization
# ---------------------------------------------------------------------------


def test_assistant_sse_sanitizes_unexpected_and_llm_errors(tmp_path: Path) -> None:
    client, factory, _settings = _make_app_env(tmp_path)
    with client:
        hdr, uid_str = _signup(client, "sse@example.com")
        from uuid import UUID

        uid = UUID(uid_str)
        with factory() as db:
            video = Video(
                user_id=uid,
                youtube_video_id="vidsse12345",
                source_url="https://www.youtube.com/watch?v=vidsse12345",
                title="SSE test",
                duration_seconds=300,
            )
            db.add(video)
            db.flush()
            course = Course(
                user_id=uid,
                source_type=CourseSourceType.VIDEO,
                source_url=video.source_url,
                title="SSE Course",
                status=CourseStatus.READY,
                total_duration_seconds=300,
            )
            db.add(course)
            db.flush()
            db.add(CourseVideo(user_id=uid, course_id=course.id, video_id=video.id, position=0))
            topic = Topic(
                user_id=uid,
                course_id=course.id,
                video_id=video.id,
                title="Topic 1",
                order_index=0,
                start_seconds=0,
                end_seconds=300,
                duration_seconds=300,
            )
            db.add(topic)
            db.flush()
            lesson = Lesson(
                user_id=uid,
                course_id=course.id,
                video_id=video.id,
                topic_id=topic.id,
                title="Lesson 1",
                order_index=0,
                start_seconds=0,
                end_seconds=300,
                duration_seconds=300,
            )
            db.add(lesson)
            db.commit()
            lesson_id = str(lesson.id)

        class _ExplodingService:
            def __init__(self, _llm: object) -> None:
                pass

            async def stream_answer(self, _q: str, _ctx: object) -> AsyncIterator[str]:
                if False:
                    yield ""
                raise RuntimeError("DB_PASSWORD=supersecret connection failed")

        class _LLMErrorService:
            def __init__(self, _llm: object) -> None:
                pass

            async def stream_answer(self, _q: str, _ctx: object) -> AsyncIterator[str]:
                if False:
                    yield ""
                raise LLMProviderError("Provider rejected sk-secret-provider-leak-12345")

        with (
            patch(
                "app.api.routers.assistant.BYOKService.resolve_llm_provider",
                return_value=object(),
            ),
            patch("app.api.routers.assistant.CourseAssistantService", _ExplodingService),
        ):
            resp = client.post(
                f"/api/v1/lessons/{lesson_id}/assistant/messages",
                json={"content": "Explain this lesson"},
                headers=hdr,
            )
        assert resp.status_code == 200
        assert "DB_PASSWORD" not in resp.text
        assert "supersecret" not in resp.text
        assert "An unexpected error occurred while generating the reply." in resp.text

        with (
            patch(
                "app.api.routers.assistant.BYOKService.resolve_llm_provider",
                return_value=object(),
            ),
            patch("app.api.routers.assistant.CourseAssistantService", _LLMErrorService),
        ):
            llm_resp = client.post(
                f"/api/v1/lessons/{lesson_id}/assistant/messages",
                json={"content": "Explain this lesson"},
                headers=hdr,
            )
        assert llm_resp.status_code == 200
        assert "sk-secret-provider-leak-12345" not in llm_resp.text
        assert "The AI provider could not complete this request." in llm_resp.text


# ---------------------------------------------------------------------------
# 4. Production hardening: Redis fail-fast, DB TLS, HSTS, CSP, health/config
# ---------------------------------------------------------------------------


def test_production_settings_enforce_redis_and_postgres_tls() -> None:
    # Missing/localhost Redis on production Postgres fails fast
    with pytest.raises(PydanticValidationError):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            environment="production",
            debug=False,
            cookie_secure=True,
            jwt_secret="prod-secret-value-at-least-32-chars-long!",
            database_url="postgresql+psycopg://user:pw@db.aiven.example:5432/app?sslmode=require",
            redis_url="redis://localhost:6379/0",
        )

    # Non-local Postgres without sslmode fails fast in production and staging
    for env_name in ("production", "staging"):
        with pytest.raises(PydanticValidationError):
            Settings(
                _env_file=None,  # type: ignore[call-arg]
                environment=env_name,  # type: ignore[arg-type]
                debug=False,
                cookie_secure=True,
                jwt_secret="prod-secret-value-at-least-32-chars-long!",
                database_url="postgresql+psycopg://user:pw@db.aiven.example:5432/app",
                redis_url="rediss://valkey.aiven.example:6379/0",
            )

    # Valid production Postgres + Valkey passes, and 48h JWT expiry stays unchanged
    valid = Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment="production",
        debug=False,
        cookie_secure=True,
        jwt_secret="prod-secret-value-at-least-32-chars-long!",
        database_url="postgresql+psycopg://user:pw@db.aiven.example:5432/app?sslmode=require",
        redis_url="rediss://valkey.aiven.example:6379/0",
    )
    assert valid.access_token_expire_minutes == 2880


def test_health_config_minimized_and_security_headers_present(tmp_path: Path) -> None:
    client, _factory, _settings = _make_app_env(
        tmp_path, environment="production", cookie_secure=True
    )
    with client:
        resp = client.get("/api/health/config", headers={"X-Forwarded-Proto": "https"})
        assert resp.status_code == 200
        body = resp.json()
        assert set(body.keys()) == {"status", "database"}
        assert "environment" not in body
        assert "integrations" not in body
        assert "database_dialect" not in body

        csp = resp.headers.get("content-security-policy", "")
        assert "https://www.youtube.com" in csp
        assert "https://fonts.googleapis.com" in csp
        assert "max-age=31536000" in resp.headers.get("strict-transport-security", "")


# ---------------------------------------------------------------------------
# 5. Phase 3: Runtime BYOK SSRF paths, staging parity, YouTube redirects
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "env_name,expected_enforce",
    [("production", True), ("staging", True), ("development", False)],
)
async def test_resolve_llm_provider_threads_enforce_ssrf_to_primary_and_backup(
    tmp_path: Path,
    env_name: str,
    expected_enforce: bool,
) -> None:
    from uuid import UUID

    from app.models.enums import CredentialType
    from app.services.byok.service import BYOKService

    client, factory, settings = _make_app_env(
        tmp_path,
        environment=env_name,
        cookie_secure=(env_name == "production"),
    )
    with client:
        _hdr, uid_str = _signup(client, f"rt-{env_name}@example.com")
        uid = UUID(uid_str)

    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with (
        patch("app.providers.registry.socket.getaddrinfo", return_value=public_dns),
        factory() as db,
    ):
        svc = BYOKService(db, settings=settings)
        primary = svc.upsert_credential(
            uid,
            provider="openai_compatible",
            credential_type=CredentialType.LLM,
            api_key="test-primary-placeholder",
            base_url="https://primary.public.example/v1",
        )
        backup = svc.upsert_credential(
            uid,
            provider="openai",
            credential_type=CredentialType.LLM,
            api_key="test-backup-placeholder",
            base_url="https://backup.public.example/v1",
        )
        svc.update_ai_config(
            uid,
            primary_provider_id=primary.id,
            backup_provider_id=backup.id,
            primary_model="gpt-test",
            backup_model="gpt-backup",
            fallback_enabled=True,
        )
        db.commit()

        wrapped = svc.resolve_llm_provider(uid, operation="assistant")
        assert isinstance(wrapped._primary, OpenAICompatibleBYOKProvider)
        assert isinstance(wrapped._backup, OpenAICompatibleBYOKProvider)
        assert wrapped._primary._enforce_ssrf is expected_enforce
        assert wrapped._backup._enforce_ssrf is expected_enforce

    if expected_enforce:
        # Simulate post-save DNS swap to cloud metadata: runtime call MUST fail closed
        meta_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]
        with (
            patch("app.providers.registry.socket.getaddrinfo", return_value=meta_dns),
            patch("httpx.AsyncClient.post") as mock_post,
            pytest.raises(LLMProviderError) as exc_primary,
        ):
            await wrapped._primary.generate_text("hi")
        assert exc_primary.value.code == "forbidden_base_url"
        mock_post.assert_not_called()

        # Simulate DNS resolution failure on backup: MUST also fail closed
        with (
            patch(
                "app.providers.registry.socket.getaddrinfo",
                side_effect=socket.gaierror("NXDOMAIN"),
            ),
            patch("httpx.AsyncClient.post") as mock_post,
            pytest.raises(LLMProviderError) as exc_backup,
        ):
            await wrapped._backup.generate_text("hi")
        assert exc_backup.value.code == "forbidden_base_url"
        mock_post.assert_not_called()


def test_staging_security_parity_docs_hsts_and_master_key(tmp_path: Path) -> None:
    from app.core.crypto import validate_master_key_on_startup
    from app.core.errors import ServiceDisabledError

    # Missing master key fails fast in staging just like production
    staging_no_key = Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment="staging",
        debug=False,
        cookie_secure=True,
        database_url=f"sqlite:///{(tmp_path / 'st_nokey.db').as_posix()}",
        jwt_secret="staging-test-secret-at-least-32-chars-long!",
        byok_encryption_key="",
    )
    with pytest.raises(ServiceDisabledError) as exc_info:
        validate_master_key_on_startup(staging_no_key)
    assert exc_info.value.code == "byok_encryption_key_missing"

    # Staging disables docs/openapi and sends HSTS on HTTPS
    st_client, _f, _s = _make_app_env(tmp_path, environment="staging", cookie_secure=True)
    with st_client:
        assert st_client.get("/api/docs").status_code == 404
        assert st_client.get("/openapi.json").status_code == 404
        cfg_resp = st_client.get("/api/health/config", headers={"X-Forwarded-Proto": "https"})
        assert cfg_resp.status_code == 200
        assert set(cfg_resp.json().keys()) == {"status", "database"}
        assert "max-age=31536000" in cfg_resp.headers.get("strict-transport-security", "")

    # Development retains docs/openapi and omits HSTS
    dev_client, _f2, _s2 = _make_app_env(tmp_path, environment="development", cookie_secure=False)
    with dev_client:
        assert dev_client.get("/api/docs").status_code == 200
        assert dev_client.get("/openapi.json").status_code == 200
        dev_resp = dev_client.get("/api/health", headers={"X-Forwarded-Proto": "https"})
        assert "strict-transport-security" not in {k.lower() for k in dev_resp.headers}


@pytest.mark.asyncio
async def test_youtube_client_disables_redirects() -> None:
    from unittest.mock import AsyncMock

    from app.services.youtube.client import YouTubeClient

    # Verify injected http_client branch explicitly passes follow_redirects=False
    mock_response = httpx.Response(
        200,
        json={"items": []},
        request=httpx.Request("GET", "https://www.googleapis.com/youtube/v3/videos"),
    )
    fake_client = AsyncMock(spec=httpx.AsyncClient)
    fake_client.get.return_value = mock_response
    await YouTubeClient("AIzaTestFakeKey1234567890", http_client=fake_client)._get(
        "videos", {"id": "abc"}
    )
    assert fake_client.get.call_args.kwargs.get("follow_redirects") is False

    # Verify default AsyncClient construction sets follow_redirects=False
    seen_kwargs: list[dict[str, object]] = []
    real_init = httpx.AsyncClient.__init__

    def _spy_init(self: httpx.AsyncClient, *args: object, **kwargs: object) -> None:
        seen_kwargs.append(dict(kwargs))
        real_init(self, *args, **kwargs)  # type: ignore[arg-type]

    with (
        patch.object(httpx.AsyncClient, "__init__", _spy_init),
        patch.object(httpx.AsyncClient, "get", AsyncMock(return_value=mock_response)),
    ):
        await YouTubeClient("AIzaTestFakeKey1234567890")._get("videos", {"id": "abc"})
    assert seen_kwargs and seen_kwargs[-1].get("follow_redirects") is False

