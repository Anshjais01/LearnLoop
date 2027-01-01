"""Comprehensive mocked reliability tests for transcript extraction and regional fallback."""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import threading
import time
import types
from collections.abc import AsyncIterator, Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeVar
from uuid import UUID, uuid4

import httpx
import pytest
from app.api.routers.jobs import sanitize_public_checkpoint, serialize_job_with_checkpoint
from app.core.config import Settings, get_settings
from app.core.crypto import generate_encryption_key
from app.core.db import Base, create_db_engine, get_db, get_sessionmaker
from app.core.rate_limit import limiter
from app.core.valkey import ValkeyCoordinator
from app.main import create_app
from app.models.auth import User
from app.models.course import Course, CourseVideo, Transcript, Video
from app.models.enums import (
    CourseStatus,
    CredentialType,
    JobStage,
    JobStatus,
    TranscriptSource,
    ValidationStatus,
)
from app.models.schedule import ProcessingJob
from app.services.byok.service import BYOKService
from app.services.llm.gemini import GeminiLLMProvider, _map_gemini_error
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
from app.services.transcripts.extraction import (
    ExtractedSegment,
    ExtractedVideo,
    ExtractionError,
    NodeExtractorRunner,
    OEmbedClient,
    PythonTranscriptApiStrategy,
    TranscriptCacheRepository,
    TranscriptExtractionService,
    TranscriptStatus,
    YoutubeiJsStrategy,
    YoutubeTranscriptStrategy,
    select_dominant_failure,
)
from app.services.transcripts.fallback import attempt_video_content_fallback
from app.services.transcripts.provider import (
    TranscriptData,
    TranscriptError,
    TranscriptSegment,
    compute_transcript_hash,
)
from app.services.transcripts.unofficial import _classify_yt_api_exception
from app.workers.job_worker import run_job
from app.workers.video_mode import run_gemini_video_course
from fastapi.testclient import TestClient
from google.genai import errors as genai_errors
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

T = TypeVar("T", bound=BaseModel)

_VID_A = "relVid00001"
_VID_B = "relVid00002"
_VID_C = "relVid00003"


def _words(count: int = 45) -> str:
    return " ".join(f"term{i}" for i in range(count))


def _make_factory(tmp_path: Path, name: str = "rel.db") -> sessionmaker[Session]:
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    Base.metadata.create_all(engine)
    return get_sessionmaker(engine)


def _make_extracted(
    video_id: str = _VID_A,
    *,
    provider: str = "youtubei_js",
    duration_seconds: int = 120,
) -> ExtractedVideo:
    segs = [
        ExtractedSegment(text=_words(25), start_time=0.0, duration=55.0),
        ExtractedSegment(text=_words(25), start_time=55.0, duration=60.0),
    ]
    return ExtractedVideo(
        video_id=video_id,
        title="Reliability Lecture",
        author="Channel",
        thumbnail_url="https://i.ytimg.com/vi/relVid00001/hqdefault.jpg",
        duration_seconds=duration_seconds,
        transcript_text=" ".join(s.text for s in segs),
        transcript_segments=segs,
        chapters=[{"title": "Intro", "start_seconds": 0}],
        extraction_provider=provider,
        language="en",
        transcript_available=True,
    )


def _mock_oembed(status: int = 200) -> OEmbedClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        if status == 200:
            return httpx.Response(
                200,
                json={
                    "title": "oEmbed Video",
                    "author_name": "oEmbed Author",
                    "thumbnail_url": "https://i.ytimg.com/vi/relVid00001/hqdefault.jpg",
                },
            )
        return httpx.Response(status, json={"error": "not found"})

    return OEmbedClient(http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


class _ScriptedStrategy:
    def __init__(
        self,
        name: str,
        outcomes: list[ExtractedVideo | Exception],
        *,
        delay_seconds: float = 0.0,
    ) -> None:
        self.name = name
        self._outcomes = list(outcomes)
        self._delay_seconds = delay_seconds
        self.calls: list[str] = []

    async def extract(
        self,
        video_id: str,
        language: str = "en",
        *,
        timeout_seconds: float | None = None,
    ) -> ExtractedVideo:
        _ = (language, timeout_seconds)
        self.calls.append(video_id)
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)
        outcome = self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _FakeRedis:
    """Minimal async Redis/Valkey mock supporting get/set/incr/expire/delete/eval."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = str(value)
        if ex is not None:
            self.ttls[key] = ex
        return True

    async def incr(self, key: str) -> int:
        val = int(self.store.get(key, "0")) + 1
        self.store[key] = str(val)
        return val

    async def expire(self, key: str, ttl: int) -> bool:
        self.ttls[key] = ttl
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                removed += 1
        return removed

    async def eval(self, _script: str, _numkeys: int, key: str, token: str) -> int:
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0


def _fake_structured[T: BaseModel](schema: type[T]) -> T:
    if schema is ChunkOutline:
        val: BaseModel = ChunkOutline(
            chunk_index=0,
            topics=[
                RawTopic(
                    title="Topic 1",
                    summary="Overview",
                    start_seconds=0.0,
                    end_seconds=120.0,
                    subtopics=[
                        RawSubtopic(title="Sub 1", start_seconds=0.0, end_seconds=120.0)
                    ],
                )
            ],
        )
    elif schema is ReconciledOutline:
        val = ReconciledOutline(
            course_summary="Course summary",
            topics=[
                RawTopic(
                    title="Topic 1",
                    summary="Overview",
                    start_seconds=0.0,
                    end_seconds=120.0,
                    subtopics=[
                        RawSubtopic(title="Sub 1", start_seconds=0.0, end_seconds=120.0)
                    ],
                )
            ],
        )
    elif schema is LessonNote:
        val = LessonNote(
            title="Notes",
            summary="Summary",
            key_points=["Point A"],
            key_terms=[NoteKeyTerm(term="Term", definition="Def", timestamp_seconds=5.0)],
            recap="Recap",
        )
    elif schema is QuizDraft:
        val = QuizDraft(
            questions=[
                QuizQuestionCandidate(
                    question="What is covered?",
                    options=["Topic 1", "Other"],
                    correct_index=0,
                    explanation="Intro",
                    evidence_quote="term0 term1 term2",
                    evidence_timestamp=5.0,
                )
            ]
        )
    else:
        raise AssertionError(f"Unexpected schema: {schema}")
    return schema.model_validate(val.model_dump())


class _FakeVideoLLM:
    provider_slug = "gemini"
    model_name = "gemini-2.5-flash"
    supports_video_url = True

    def __init__(self, *, video_error: LLMError | None = None) -> None:
        self._video_error = video_error
        self.video_calls = 0
        self.structured_calls = 0

    async def generate_text(self, *_args: object, **_kwargs: object) -> LLMResult[str]:
        return LLMResult(value="ok", model=self.model_name, usage=TokenUsage())

    async def generate_structured(
        self,
        schema: type[T],
        *_args: object,
        **_kwargs: object,
    ) -> LLMResult[T]:
        self.structured_calls += 1
        return LLMResult(value=_fake_structured(schema), model=self.model_name, usage=TokenUsage())

    async def generate_structured_from_video(
        self,
        schema: type[T],
        *_args: object,
        **_kwargs: object,
    ) -> LLMResult[T]:
        self.video_calls += 1
        if self._video_error is not None:
            raise self._video_error
        return LLMResult(value=_fake_structured(schema), model=self.model_name, usage=TokenUsage())

    async def stream_text(self, *_args: object, **_kwargs: object) -> AsyncIterator[str]:
        yield "ok"


def _seed_course_job(
    tmp_path: Path,
    yt_ids: list[str],
    *,
    durations: list[int] | None = None,
    checkpoint_data: dict[str, Any] | None = None,
) -> tuple[sessionmaker[Session], UUID, UUID, UUID, list[UUID]]:
    factory = _make_factory(tmp_path, f"course_{uuid4().hex[:6]}.db")
    durs = durations or [120] * len(yt_ids)
    with factory() as db:
        user = User(
            email=f"rel-{uuid4().hex[:6]}@example.com",
            password_hash="hash",
            display_name="Rel User",
        )
        db.add(user)
        db.flush()
        course = Course(
            user_id=user.id,
            source_url=f"https://www.youtube.com/watch?v={yt_ids[0]}",
            title="Reliability Course",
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
            checkpoint_data=checkpoint_data or {},
        )
        db.add(job)
        db.commit()
        return factory, user.id, course.id, job.id, vid_ids


# ---------------------------------------------------------------------------
# 1. Successful extraction from each provider
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_each_provider_extracts_successfully(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeNodeRunner:
        async def run(
            self,
            *,
            video_id: str,
            strategy: str,
            language: str = "en",
            timeout_seconds: float | None = None,
        ) -> dict[str, Any]:
            _ = timeout_seconds
            return {
                "video_id": video_id,
                "title": f"From {strategy}",
                "language": language,
                "duration_seconds": 120,
                "chapters": [],
                "segments": [{"text": _words(40), "start_time": 0.0, "duration": 60.0}],
            }

    runner = _FakeNodeRunner()
    v1 = await YoutubeiJsStrategy(runner).extract(_VID_A, "en")  # type: ignore[arg-type]
    assert v1.extraction_provider == "youtubei_js"
    assert v1.status == TranscriptStatus.TRANSCRIPT_AVAILABLE

    v2 = await YoutubeTranscriptStrategy(runner).extract(_VID_A, "en")  # type: ignore[arg-type]
    assert v2.extraction_provider == "youtube_transcript"
    assert v2.status == TranscriptStatus.TRANSCRIPT_AVAILABLE

    def _fake_py_fetch(
        video_id: str,
        language: str,
        *,
        http_client: Any = None,
        timeout_seconds: float | None = None,
    ) -> TranscriptData:
        _ = (video_id, http_client, timeout_seconds)
        txt = _words(40)
        return TranscriptData(
            segments=[TranscriptSegment(0, txt, 0.0, 60.0)],
            full_text=txt,
            has_timestamps=True,
            language=language,
            source="unofficial",
            transcript_hash=compute_transcript_hash(txt),
            duration_seconds=60.0,
        )

    monkeypatch.setattr(
        "app.services.transcripts.extraction.strategies._fetch_via_youtube_transcript_api",
        _fake_py_fetch,
    )
    v3 = await PythonTranscriptApiStrategy(timeout_seconds=5.0, max_concurrency=2).extract(
        _VID_A, "en"
    )
    assert v3.extraction_provider == "youtube_transcript_api"
    assert v3.status == TranscriptStatus.TRANSCRIPT_AVAILABLE


# ---------------------------------------------------------------------------
# 2. Python provider error taxonomy classification
# ---------------------------------------------------------------------------


def test_python_provider_exception_classification(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_errors = types.ModuleType("youtube_transcript_api._errors")

    class IpBlocked(Exception):
        pass

    class RequestBlocked(Exception):
        pass

    class PoTokenRequired(Exception):
        pass

    class TranscriptsDisabled(Exception):
        pass

    class NoTranscriptFound(Exception):
        pass

    class VideoUnplayable(Exception):
        def __init__(self, msg: str, reason: str = "") -> None:
            super().__init__(msg)
            self.reason = reason

    class YouTubeRequestFailed(Exception):
        def __init__(self, msg: str, status_code: int | None = None) -> None:
            super().__init__(msg)
            self.status_code = status_code

    for cls in (
        IpBlocked,
        RequestBlocked,
        PoTokenRequired,
        TranscriptsDisabled,
        NoTranscriptFound,
        VideoUnplayable,
        YouTubeRequestFailed,
    ):
        setattr(fake_errors, cls.__name__, cls)

    monkeypatch.setitem(sys.modules, "youtube_transcript_api._errors", fake_errors)

    assert _classify_yt_api_exception(IpBlocked("blocked"), _VID_A)[0] == "ip_blocked"
    assert _classify_yt_api_exception(
        RequestBlocked("IP blocked by cloud provider"), _VID_A
    )[0] in ("ip_blocked", "bot_check")
    assert _classify_yt_api_exception(RequestBlocked("Sign in to confirm"), _VID_A)[0] == (
        "bot_check"
    )
    assert _classify_yt_api_exception(PoTokenRequired("po token needed"), _VID_A)[0] == "bot_check"
    assert _classify_yt_api_exception(TranscriptsDisabled("disabled"), _VID_A)[0] == (
        "captions_disabled"
    )
    no_tx_code, _ = _classify_yt_api_exception(
        NoTranscriptFound("Requested language not available for age-check message"), _VID_A
    )
    assert no_tx_code == "captions_unavailable"
    assert no_tx_code != "age_restricted"
    assert _classify_yt_api_exception(
        VideoUnplayable("blocked", reason="Not available in your country"), _VID_A
    )[0] == "geo_restricted"
    assert _classify_yt_api_exception(
        VideoUnplayable("live", reason="Live stream event"), _VID_A
    )[0] == "unsupported_video"
    assert _classify_yt_api_exception(
        VideoUnplayable("members", reason="Members-only content"), _VID_A
    )[0] == "unsupported_video"
    assert _classify_yt_api_exception(
        YouTubeRequestFailed("too many requests", status_code=429), _VID_A
    )[0] == "rate_limited"
    assert _classify_yt_api_exception(TimeoutError("timed out"), _VID_A)[0] == "timeout"
    unknown_code, _ = _classify_yt_api_exception(RuntimeError("totally unexpected boom"), _VID_A)
    assert unknown_code == "provider_unavailable"
    assert unknown_code != "captions_unavailable"


# ---------------------------------------------------------------------------
# 3. Node provider runner error allowlist
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
@pytest.mark.parametrize(
    ("raw_code", "expected_code"),
    [
        ("bot_check", "bot_check"),
        ("ip_blocked", "ip_blocked"),
        ("rate_limited", "rate_limited"),
        ("captions_disabled", "captions_disabled"),
        ("captions_unavailable", "captions_unavailable"),
        ("made_up_weird_code", "provider_unavailable"),
    ],
)
async def test_node_runner_error_code_allowlist(
    tmp_path: Path,
    raw_code: str,
    expected_code: str,
) -> None:
    stub = tmp_path / f"stub_{raw_code}.mjs"
    stub.write_text(
        f"""
for await (const _ of process.stdin) {{}}
process.stdout.write(JSON.stringify({{
  ok: false,
  error: {{ code: {json.dumps(raw_code)}, message: "err" }}
}}) + '\\n');
""",
        encoding="utf-8",
    )
    runner = NodeExtractorRunner(
        extractor_dir=tmp_path,
        script_path=stub,
        timeout_seconds=5.0,
        require_node_modules=False,
    )
    with pytest.raises(ExtractionError) as exc_info:
        await runner.run(video_id=_VID_A, strategy="youtubei", language="en")
    assert exc_info.value.code == expected_code


# ---------------------------------------------------------------------------
# 4. Cooldowns: Valkey mock AND offline in-process fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ip_block_cooldown_skips_retry_valkey_and_offline(tmp_path: Path) -> None:
    for mode in ("valkey", "offline"):
        coord = ValkeyCoordinator(None)
        if mode == "valkey":
            coord._client = _FakeRedis()
        factory = _make_factory(tmp_path, f"cool_{mode}.db")
        s1 = _ScriptedStrategy(
            "youtubei_js",
            [ExtractionError("ip_blocked", "IP blocked by YouTube")],
        )
        s2 = _ScriptedStrategy(
            "youtube_transcript_api",
            [ExtractionError("captions_unavailable", "Missing")],
        )
        service = TranscriptExtractionService(
            strategies=[s1, s2],
            cache_repo=TranscriptCacheRepository(factory),
            oembed_client=_mock_oembed(200),
            coordinator=coord,
        )
        with pytest.raises(ExtractionError) as exc1:
            await service.get_transcript(_VID_A)
        assert exc1.value.status == TranscriptStatus.IP_BLOCKED
        assert await coord.get_provider_cooldown_reason("youtubei_js") == "ip_blocked"
        assert len(s1.calls) == 1

        # Second video MUST skip s1 while IP-blocked cooldown is active.
        with pytest.raises(ExtractionError) as exc2:
            await service.get_transcript(_VID_B)
        assert len(s1.calls) == 1
        assert exc2.value.status == TranscriptStatus.IP_BLOCKED


# ---------------------------------------------------------------------------
# 5. Python timeout does NOT leak semaphore slots / hang threads
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_python_timeout_does_not_leak_semaphore_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_event = threading.Event()

    def _hanging_fetch(
        video_id: str,
        language: str,
        *,
        http_client: Any = None,
        timeout_seconds: float | None = None,
    ) -> TranscriptData:
        _ = (video_id, http_client, timeout_seconds)
        release_event.wait(timeout=5.0)
        txt = _words(40)
        return TranscriptData(
            segments=[TranscriptSegment(0, txt, 0.0, 60.0)],
            full_text=txt,
            has_timestamps=True,
            language=language,
            source="unofficial",
            transcript_hash=compute_transcript_hash(txt),
            duration_seconds=60.0,
        )

    monkeypatch.setattr(
        "app.services.transcripts.extraction.strategies._fetch_via_youtube_transcript_api",
        _hanging_fetch,
    )
    strat = PythonTranscriptApiStrategy(timeout_seconds=1.0, max_concurrency=1)

    with pytest.raises(ExtractionError) as timeout_exc:
        await strat.extract(_VID_A, "en", timeout_seconds=1.0)
    assert timeout_exc.value.code == "timeout"

    # While worker thread is still blocked, slot is NOT leaked or over-subscribed -> fails fast!
    with pytest.raises(ExtractionError) as cap_exc:
        await strat.extract(_VID_B, "en", timeout_seconds=1.0)
    assert cap_exc.value.code == "provider_unavailable"

    # Once blocked worker exits, its finally releases the slot cleanly and extraction works again!
    release_event.set()
    deadline = time.monotonic() + 2.0
    recovered: ExtractedVideo | None = None
    while time.monotonic() < deadline:
        try:
            recovered = await strat.extract(_VID_C, "en", timeout_seconds=2.0)
            break
        except ExtractionError as exc:
            if exc.code != "provider_unavailable":
                raise
            await asyncio.sleep(0.05)
    assert recovered is not None
    assert recovered.extraction_provider == "youtube_transcript_api"


# ---------------------------------------------------------------------------
# 6. Wall-clock budget enforcement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wall_clock_budget_stops_slow_chain(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path, "budget.db")
    s1 = _ScriptedStrategy(
        "youtubei_js",
        [_make_extracted(provider="youtubei_js")],
        delay_seconds=3.0,
    )
    s2 = _ScriptedStrategy("youtube_transcript", [_make_extracted(provider="youtube_transcript")])
    service = TranscriptExtractionService(
        strategies=[s1, s2],
        cache_repo=TranscriptCacheRepository(factory),
        oembed_client=_mock_oembed(200),
        max_wall_seconds=1.0,
    )
    started = time.monotonic()
    with pytest.raises(ExtractionError) as exc_info:
        await service.get_transcript(_VID_A)
    elapsed = time.monotonic() - started
    assert elapsed < 2.5
    assert exc_info.value.status in (
        TranscriptStatus.NETWORK_ERROR,
        TranscriptStatus.PROVIDER_UNAVAILABLE,
    )
    assert len(s2.calls) == 0


# ---------------------------------------------------------------------------
# 7. Cache semantics: single vs corroborated vs temp_failed vs force_refresh
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cache_rules_for_permanent_vs_temporary_failures(tmp_path: Path) -> None:
    # (a) 1 provider returning captions_unavailable is NOT permanently cached.
    f1 = _make_factory(tmp_path, "cache_single.db")
    c1 = TranscriptCacheRepository(f1)
    svc1 = TranscriptExtractionService(
        strategies=[
            _ScriptedStrategy("youtubei_js", [ExtractionError("captions_unavailable", "no")])
        ],
        cache_repo=c1,
        oembed_client=_mock_oembed(200),
    )
    with pytest.raises(ExtractionError):
        await svc1.get_transcript(_VID_A)
    row1 = c1.get(_VID_A, "en")
    assert row1 is None or row1.status != "unavailable"

    # (b) 2 independent providers corroborating captions_unavailable -> permanent 12h cache.
    f2 = _make_factory(tmp_path, "cache_two.db")
    c2 = TranscriptCacheRepository(f2)
    svc2 = TranscriptExtractionService(
        strategies=[
            _ScriptedStrategy("youtubei_js", [ExtractionError("captions_unavailable", "no")]),
            _ScriptedStrategy("youtube_transcript", [ExtractionError("captions_disabled", "off")]),
        ],
        cache_repo=c2,
        oembed_client=_mock_oembed(200),
    )
    with pytest.raises(ExtractionError):
        await svc2.get_transcript(_VID_A)
    row2 = c2.get(_VID_A, "en")
    assert row2 is not None
    assert row2.status == "unavailable"
    assert row2.expires_at is not None
    exp2 = row2.expires_at if row2.expires_at.tzinfo else row2.expires_at.replace(tzinfo=UTC)
    assert exp2 > datetime.now(UTC) + timedelta(hours=11)

    # (c) video_unavailable corroborated by oEmbed 404 -> permanent 24h cache.
    f3 = _make_factory(tmp_path, "cache_dead.db")
    c3 = TranscriptCacheRepository(f3)
    svc3 = TranscriptExtractionService(
        strategies=[
            _ScriptedStrategy("youtubei_js", [ExtractionError("video_unavailable", "gone")])
        ],
        cache_repo=c3,
        oembed_client=_mock_oembed(404),
    )
    with pytest.raises(ExtractionError):
        await svc3.get_transcript(_VID_A)
    row3 = c3.get(_VID_A, "en")
    assert row3 is not None
    assert row3.status == "unavailable"
    assert row3.failure_category == "video_permanent"
    assert row3.expires_at is not None
    exp3 = row3.expires_at if row3.expires_at.tzinfo else row3.expires_at.replace(tzinfo=UTC)
    assert exp3 > datetime.now(UTC) + timedelta(hours=23)

    # (d) Infra errors cached as temp_failed (3m TTL, permanent=False), bypassed by force_refresh.
    for code, expected_status in (
        ("ip_blocked", TranscriptStatus.IP_BLOCKED),
        ("bot_check", TranscriptStatus.BOT_CHECK),
        ("rate_limited", TranscriptStatus.RATE_LIMITED),
        ("network_error", TranscriptStatus.NETWORK_ERROR),
        ("provider_unavailable", TranscriptStatus.PROVIDER_UNAVAILABLE),
    ):
        fx = _make_factory(tmp_path, f"cache_tmp_{code}.db")
        cx = TranscriptCacheRepository(fx)
        scripted: list[ExtractedVideo | Exception] = (
            [
                ExtractionError(code, f"fail {code}"),
                ExtractionError(code, f"fail {code} retry"),
                _make_extracted(provider="youtubei_js"),
            ]
            if code == "network_error"
            else [ExtractionError(code, f"fail {code}"), _make_extracted(provider="youtubei_js")]
        )
        strat = _ScriptedStrategy("youtubei_js", scripted)

        async def _noop_sleep(_: float) -> None:
            return None

        svc = TranscriptExtractionService(
            strategies=[strat],
            cache_repo=cx,
            oembed_client=_mock_oembed(200),
            coordinator=ValkeyCoordinator(None),
            sleep_fn=_noop_sleep,
        )
        with pytest.raises(ExtractionError) as err:
            await svc.get_transcript(_VID_A)
        assert err.value.permanent is False
        assert err.value.status == expected_status
        rowx = cx.get(_VID_A, "en")
        assert rowx is not None
        assert rowx.status == "temp_failed"
        assert rowx.failure_category == expected_status.value
        assert rowx.failure_category != "no_captions"
        assert rowx.error_code != "captions_unavailable"
        assert rowx.expires_at is not None
        expx = rowx.expires_at if rowx.expires_at.tzinfo else rowx.expires_at.replace(tzinfo=UTC)
        assert expx <= datetime.now(UTC) + timedelta(minutes=5)

        # Reset cooldown so force_refresh tests cache bypass cleanly.
        await svc._coordinator.reset_provider_health("youtubei_js")
        # Wait past retry if network_error consumed both scripted items differently.
        if code == "network_error":
            strat._outcomes = [_make_extracted(provider="youtubei_js")]
        refreshed = await svc.get_transcript(_VID_A, force_refresh=True)
        assert refreshed.extraction_provider == "youtubei_js"


# ---------------------------------------------------------------------------
# 8. Independent fallback & dominance rules
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_independent_node_and_python_fallback(tmp_path: Path) -> None:
    # Node fails -> Python succeeds
    f1 = _make_factory(tmp_path, "ind1.db")
    node_fail = _ScriptedStrategy("youtubei_js", [ExtractionError("provider_unavailable", "down")])
    py_ok = _ScriptedStrategy(
        "youtube_transcript_api", [_make_extracted(provider="youtube_transcript_api")]
    )
    res1 = await TranscriptExtractionService(
        strategies=[node_fail, py_ok],
        cache_repo=TranscriptCacheRepository(f1),
        oembed_client=_mock_oembed(200),
    ).get_transcript(_VID_A)
    assert res1.extraction_provider == "youtube_transcript_api"

    # Python IP-blocked -> Node succeeds
    f2 = _make_factory(tmp_path, "ind2.db")
    py_blk = _ScriptedStrategy("youtube_transcript_api", [ExtractionError("ip_blocked", "403")])
    node_ok = _ScriptedStrategy("youtubei_js", [_make_extracted(provider="youtubei_js")])
    res2 = await TranscriptExtractionService(
        strategies=[py_blk, node_ok],
        cache_repo=TranscriptCacheRepository(f2),
        oembed_client=_mock_oembed(200),
    ).get_transcript(_VID_A)
    assert res2.extraction_provider == "youtubei_js"


def test_select_dominant_failure_precedence() -> None:
    # ip_blocked beats captions_unavailable
    code, status, _, _ = select_dominant_failure(
        [
            ExtractionError("captions_unavailable", "no captions"),
            ExtractionError("ip_blocked", "blocked"),
        ],
        {"a": {"code": "captions_unavailable"}, "b": {"code": "ip_blocked"}},
    )
    assert code == "ip_blocked" and status == TranscriptStatus.IP_BLOCKED

    # bot_check beats captions_unavailable
    code2, status2, _, _ = select_dominant_failure(
        [
            ExtractionError("captions_unavailable", "no captions"),
            ExtractionError("bot_check", "captcha"),
        ],
        {"a": {"code": "captions_unavailable"}, "b": {"code": "bot_check"}},
    )
    assert code2 == "bot_check" and status2 == TranscriptStatus.BOT_CHECK

    # All providers in cooldown -> never captions_unavailable
    code3, status3, _, _ = select_dominant_failure(
        [],
        {
            "a": {"code": "cooldown_active", "cooldown_reason": "ip_blocked"},
            "b": {"code": "cooldown_active", "cooldown_reason": "rate_limited"},
        },
    )
    assert code3 == "ip_blocked" and status3 == TranscriptStatus.IP_BLOCKED


# ---------------------------------------------------------------------------
# 9. Concurrent deduplication (Valkey lock + shared local lock)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_dedup_across_two_service_instances(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path, "dedup.db")
    cache = TranscriptCacheRepository(factory)
    gate = asyncio.Event()
    calls = 0

    class _Slow:
        name = "youtubei_js"

        async def extract(self, video_id: str, language: str = "en") -> ExtractedVideo:
            nonlocal calls
            calls += 1
            await gate.wait()
            return _make_extracted(video_id=video_id, provider=self.name)

    coord = ValkeyCoordinator(None)
    coord._client = _FakeRedis()
    svc_a = TranscriptExtractionService(
        strategies=[_Slow()], cache_repo=cache, oembed_client=_mock_oembed(200), coordinator=coord
    )
    svc_b = TranscriptExtractionService(
        strategies=[_Slow()], cache_repo=cache, oembed_client=_mock_oembed(200), coordinator=coord
    )
    t1 = asyncio.create_task(svc_a.get_transcript(_VID_A))
    t2 = asyncio.create_task(svc_b.get_transcript(_VID_A))
    await asyncio.sleep(0.05)
    gate.set()
    r1, r2 = await asyncio.gather(t1, t2)
    assert calls == 1
    assert {r1.extraction_provider, r2.extraction_provider} == {
        "youtubei_js",
        "cache:youtubei_js",
    }


# ---------------------------------------------------------------------------
# 10. User transcript priority, schedule preservation, and force_refresh
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_force_refresh_only_bypasses_unofficial_never_user_uploaded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor_calls: list[bool] = []

    class _FakeEx:
        async def get_transcript(
            self,
            youtube_video_id: str,
            *,
            language: str = "en",
            known_duration_seconds: int | None = None,
            force_refresh: bool = False,
        ) -> ExtractedVideo:
            _ = (language, known_duration_seconds)
            extractor_calls.append(force_refresh)
            return _make_extracted(video_id=youtube_video_id, provider="youtubei_js")

    monkeypatch.setattr(
        "app.workers.video_mode.build_default_transcript_extractor",
        lambda *_a, **_kw: _FakeEx(),
    )

    # Case A: UNOFFICIAL + transcript_force_refresh=True -> routes to video_mode & refreshes!
    f1, u1, _c1, j1, v1 = _seed_course_job(
        tmp_path, [_VID_A], checkpoint_data={"transcript_force_refresh": True}
    )
    with f1() as db:
        txt = _words(40)
        db.add(
            Transcript(
                user_id=u1,
                video_id=v1[0],
                source=TranscriptSource.UNOFFICIAL,
                language="en",
                has_timestamps=True,
                content_hash=compute_transcript_hash(txt),
                raw_text=txt,
                segments=[{"index": 0, "text": txt, "start_seconds": 0.0, "end_seconds": 60.0}],
                word_count=40,
            )
        )
        db.commit()
    done1 = await run_job(j1, session_factory=f1, llm_factory=lambda: _FakeVideoLLM())  # type: ignore[arg-type,return-value]
    assert done1 is not None and done1.status == JobStatus.COMPLETED
    assert extractor_calls == [True]

    # Case B: UPLOAD_SRT + transcript_force_refresh=True -> STILL bypasses extraction!
    extractor_calls.clear()
    f2, u2, _c2, j2, v2 = _seed_course_job(
        tmp_path, [_VID_B], checkpoint_data={"transcript_force_refresh": True}
    )
    with f2() as db:
        txt = _words(40)
        db.add(
            Transcript(
                user_id=u2,
                video_id=v2[0],
                source=TranscriptSource.UPLOAD_SRT,
                language="en",
                has_timestamps=True,
                content_hash=compute_transcript_hash(txt),
                raw_text=txt,
                segments=[{"index": 0, "text": txt, "start_seconds": 0.0, "end_seconds": 60.0}],
                word_count=40,
            )
        )
        db.commit()
    done2 = await run_job(j2, session_factory=f2, llm_factory=lambda: _FakeVideoLLM())  # type: ignore[arg-type,return-value]
    assert done2 is not None and done2.status == JobStatus.COMPLETED
    assert extractor_calls == []


def test_store_transcript_preserves_weekdays_and_start_time(tmp_path: Path) -> None:
    factory, user_id, course_id, job_id, _vid_ids = _seed_course_job(
        tmp_path,
        [_VID_A],
        checkpoint_data={"study_weekdays": [0, 2, 4], "start_time_seconds": 420},
    )
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{(tmp_path / 'api_tx.db').as_posix()}",
        jwt_secret="api-tx-secret-32-chars-minimum!!!",
        byok_encryption_key=generate_encryption_key(),
        byok_enforce_setup=False,
        inline_job_execution=False,
    )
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

    from app.core.security import create_access_token

    token, _ = create_access_token(str(user_id), settings=settings)
    hdr = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        resp = client.post(
            f"/api/v1/courses/{course_id}/transcript",
            json={"content": _words(40), "format": "plain_text", "language": "en"},
            headers=hdr,
        )
        assert resp.status_code == 201
        new_job_id = UUID(resp.json()["job"]["id"])
        assert new_job_id != job_id
        with factory() as db:
            new_job = db.get(ProcessingJob, new_job_id)
            assert new_job is not None
            assert new_job.checkpoint_data["study_weekdays"] == [0, 2, 4]
            assert new_job.checkpoint_data["start_time_seconds"] == 420
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 11. Gemini regional circuit breaker & true tx_error preservation in API
# ---------------------------------------------------------------------------


def test_gemini_map_error_region_unsupported() -> None:
    err = genai_errors.APIError(
        400,
        {
            "error": {
                "code": 400,
                "status": "FAILED_PRECONDITION",
                "message": "User location is not supported for the API use.",
            }
        },
    )
    mapped = _map_gemini_error(err, "secret", is_video=True)
    assert mapped.code == "llm_video_region_unsupported"
    assert mapped.http_status == 422

    non_region = genai_errors.APIError(
        400,
        {
            "error": {
                "code": 400,
                "status": "INVALID_ARGUMENT",
                "message": "Unsupported video URL format.",
            }
        },
    )
    mapped_other = _map_gemini_error(non_region, "secret", is_video=True)
    assert mapped_other.code == "llm_video_unsupported"
    assert mapped_other.http_status == 422

    unrelated_precondition = genai_errors.APIError(
        400,
        {
            "error": {
                "code": 400,
                "status": "FAILED_PRECONDITION",
                "message": "The requested operation is not allowed.",
            }
        },
    )
    mapped_precondition = _map_gemini_error(unrelated_precondition, "secret", is_video=True)
    assert mapped_precondition.code == "llm_invalid_request"
    assert mapped_precondition.http_status == 400


def _make_mock_gemini_client(outcomes: list[object]) -> tuple[SimpleNamespace, dict[str, int]]:
    calls = {"n": 0}

    async def _generate_content(**_kwargs: Any) -> object:
        idx = calls["n"]
        calls["n"] += 1
        item = outcomes[idx]
        if isinstance(item, Exception):
            raise item
        return item

    client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=_generate_content))
    )
    return client, calls


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_delay_s", [10.0, 45.0])
async def test_gemini_retry_respects_provider_retry_after_within_60s(
    retry_delay_s: float,
) -> None:
    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    ok_resp = SimpleNamespace(
        text="recovered", model_version="gemini-2.5-flash", usage_metadata=None
    )
    rate_err = genai_errors.APIError(
        429,
        {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": (
                    f"Requests per minute limit reached. Please retry in {int(retry_delay_s)}s."
                ),
            }
        },
    )
    client, calls = _make_mock_gemini_client([rate_err, ok_resp])
    provider = GeminiLLMProvider(
        api_key="k",
        max_transient_retries=2,
        sleep_fn=fake_sleep,
        client=client,
    )
    result = await provider.generate_text("hello")
    assert result.value == "recovered"
    assert calls["n"] == 2
    assert len(slept) == 1
    assert slept[0] >= retry_delay_s
    assert slept[0] <= 60.0


@pytest.mark.asyncio
async def test_gemini_retry_fails_fast_when_retry_after_exceeds_60s() -> None:
    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    rate_err = genai_errors.APIError(
        429,
        {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "Requests per minute limit reached. Please retry in 75s.",
            }
        },
    )
    client, calls = _make_mock_gemini_client([rate_err])
    provider = GeminiLLMProvider(
        api_key="k",
        max_transient_retries=3,
        sleep_fn=fake_sleep,
        client=client,
    )
    with pytest.raises(LLMProviderError) as exc_info:
        await provider.generate_text("hello")
    assert calls["n"] == 1
    assert slept == []
    assert exc_info.value.code == "llm_rate_limited"
    assert exc_info.value.http_status == 429
    assert exc_info.value.retry_after_seconds == 75.0
    assert exc_info.value.quota_scope == "rpm"


@pytest.mark.asyncio
async def test_gemini_retry_unknown_scope_daily_quota_and_max_retries() -> None:
    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    # 1. Unknown quota scope retries and preserves scope/status/code on exhaustion.
    ambiguous_429 = genai_errors.APIError(
        429,
        {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "You exceeded your current quota, please try again later.",
            }
        },
    )
    c_unk, n_unk = _make_mock_gemini_client([ambiguous_429, ambiguous_429, ambiguous_429])
    p_unk = GeminiLLMProvider(
        api_key="k",
        max_transient_retries=2,
        retry_base_delay=1.0,
        sleep_fn=fake_sleep,
        client=c_unk,
    )
    with pytest.raises(LLMProviderError) as exc_unk:
        await p_unk.generate_text("hello")
    assert n_unk["n"] == 3
    assert len(slept) == 2
    assert exc_unk.value.code == "llm_rate_limited"
    assert exc_unk.value.http_status == 429
    assert exc_unk.value.quota_scope == "unknown"

    # 2. Daily quota exhaustion fails immediately with 0 retries and 0 sleeps.
    slept.clear()
    daily_429 = genai_errors.APIError(
        429,
        {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "Quota exceeded for GenerateRequestsPerDayPerProjectPerModel, limit: 0",
            }
        },
    )
    c_rpd, n_rpd = _make_mock_gemini_client([daily_429])
    p_rpd = GeminiLLMProvider(
        api_key="k",
        max_transient_retries=3,
        sleep_fn=fake_sleep,
        client=c_rpd,
    )
    with pytest.raises(LLMProviderError) as exc_rpd:
        await p_rpd.generate_text("hello")
    assert n_rpd["n"] == 1
    assert slept == []
    assert exc_rpd.value.code == "llm_daily_quota_exceeded"
    assert exc_rpd.value.http_status == 429
    assert exc_rpd.value.quota_scope == "rpd"

    # 3. Max retry count is strictly capped at 3 retries (4 total attempts) with backoff + jitter.
    slept.clear()
    busy_503 = genai_errors.APIError(
        503,
        {"error": {"code": 503, "status": "UNAVAILABLE", "message": "Service temporarily busy"}},
    )
    c_max, n_max = _make_mock_gemini_client([busy_503] * 6)
    p_max = GeminiLLMProvider(
        api_key="k",
        max_transient_retries=5,
        retry_base_delay=1.0,
        sleep_fn=fake_sleep,
        client=c_max,
    )
    with pytest.raises(LLMProviderError) as exc_max:
        await p_max.generate_text("hello")
    assert n_max["n"] == 4  # 1 initial + max 3 retries
    assert len(slept) == 3
    assert 1.0 <= slept[0] <= 1.25
    assert 2.0 <= slept[1] <= 2.5
    assert 4.0 <= slept[2] <= 5.0
    assert exc_max.value.code == "llm_high_demand"
    assert exc_max.value.http_status == 503


@pytest.mark.asyncio
async def test_gemini_fail_fast_retry_after_triggers_backup_fallback() -> None:
    from app.providers.base import BaseBYOKLLMProvider, ModelInfo, ProviderValidationResult
    from app.providers.factory import FallbackBYOKLLMProvider
    from app.providers.llm.gemini import GeminiBYOKProvider

    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    rate_err = genai_errors.APIError(
        429,
        {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "Requests per minute limit reached. Please retry in 90s.",
            }
        },
    )
    client, calls = _make_mock_gemini_client([rate_err])
    primary = GeminiBYOKProvider(api_key="k", client=client)
    primary._inner = GeminiLLMProvider(
        api_key="k",
        max_transient_retries=3,
        sleep_fn=fake_sleep,
        client=client,
    )

    class _FakeBackup(BaseBYOKLLMProvider):
        provider_slug = "groq"

        def __init__(self) -> None:
            self.calls = 0

        @property
        def model_name(self) -> str:
            return "llama-3.3-70b-versatile"

        async def validate_connection(self) -> ProviderValidationResult:
            raise NotImplementedError

        async def list_models(self) -> list[ModelInfo]:
            return []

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
            _ = (prompt, system, max_tokens, temperature)
            self.calls += 1
            return LLMResult(value="ok-from-backup", model=self.model_name)

        async def generate_structured(
            self,
            schema: type[T],
            prompt: str,
            system: str | None = None,
            *,
            max_tokens: int = 4096,
            temperature: float = 0.0,
        ) -> LLMResult[T]:
            raise NotImplementedError

        async def stream_text(
            self,
            prompt: str,
            system: str | None = None,
            *,
            max_tokens: int = 4096,
            temperature: float = 0.2,
        ) -> AsyncIterator[str]:
            yield "ok"

    backup = _FakeBackup()
    switches: list[tuple[str, str, str]] = []
    wrapped = FallbackBYOKLLMProvider(
        primary,
        backup=backup,
        fallback_enabled=True,
        on_provider_switch=lambda a, b, r: switches.append((a, b, r)),
    )
    res = await wrapped.generate_text("hello")
    assert res.value == "ok-from-backup"
    assert calls["n"] == 1
    assert slept == []
    assert backup.calls == 1
    assert wrapped.retry_count == 0
    assert switches == [("gemini", "groq", "llm_rate_limited")]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["generate_text", "generate_structured"])
async def test_fallback_provider_outer_retry_respects_retry_after_threshold(
    method: str,
) -> None:
    from app.providers.base import BaseBYOKLLMProvider, ModelInfo, ProviderValidationResult
    from app.providers.factory import FallbackBYOKLLMProvider

    class _SimpleSchema(BaseModel):
        answer: str

    class _MockProvider(BaseBYOKLLMProvider):
        def __init__(
            self,
            slug: str,
            *,
            outcomes: list[LLMError | str],
        ) -> None:
            self.provider_slug = slug
            self._outcomes = list(outcomes)
            self.calls = 0

        @property
        def model_name(self) -> str:
            return f"{self.provider_slug}-model"

        async def validate_connection(self) -> ProviderValidationResult:
            raise NotImplementedError

        async def list_models(self) -> list[ModelInfo]:
            return []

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
            _ = (prompt, system, max_tokens, temperature)
            self.calls += 1
            item = self._outcomes.pop(0)
            if isinstance(item, Exception):
                raise item
            return LLMResult(value=item, model=self.model_name)

        async def generate_structured(
            self,
            schema: type[T],
            prompt: str,
            system: str | None = None,
            *,
            max_tokens: int = 4096,
            temperature: float = 0.0,
        ) -> LLMResult[T]:
            _ = (prompt, system, max_tokens, temperature)
            self.calls += 1
            item = self._outcomes.pop(0)
            if isinstance(item, Exception):
                raise item
            return LLMResult(
                value=schema.model_validate({"answer": item}),
                model=self.model_name,
            )

        async def stream_text(
            self,
            prompt: str,
            system: str | None = None,
            *,
            max_tokens: int = 4096,
            temperature: float = 0.2,
        ) -> AsyncIterator[str]:
            yield "ok"

    def _rate_err(retry_after: float | None) -> LLMProviderError:
        err = LLMProviderError(
            "Rate limit reached",
            retry_after_seconds=retry_after,
            quota_scope="rpm",
        )
        err.code = "llm_rate_limited"
        err.http_status = 429
        return err

    async def _invoke(wrapper: FallbackBYOKLLMProvider) -> str:
        if method == "generate_text":
            return (await wrapper.generate_text("hi")).value
        return (await wrapper.generate_structured(_SimpleSchema, "hi")).value.answer

    # 1. retry_after_seconds=75 -> primary called once, backup called immediately.
    primary_75 = _MockProvider("gemini", outcomes=[_rate_err(75.0)])
    backup_75 = _MockProvider("groq", outcomes=["from-backup"])
    switches: list[tuple[str, str, str]] = []
    w_75 = FallbackBYOKLLMProvider(
        primary_75,
        backup=backup_75,
        fallback_enabled=True,
        on_provider_switch=lambda a, b, r: switches.append((a, b, r)),
    )
    assert await _invoke(w_75) == "from-backup"
    assert primary_75.calls == 1
    assert backup_75.calls == 1
    assert w_75.retry_count == 0
    assert switches == [("gemini", "groq", "llm_rate_limited")]

    # 1b. Without backup, original exception metadata is preserved verbatim.
    primary_75_no_fb = _MockProvider("gemini", outcomes=[_rate_err(75.0)])
    w_75_no_fb = FallbackBYOKLLMProvider(primary_75_no_fb, backup=None, fallback_enabled=True)
    with pytest.raises(LLMError) as exc_info:
        await _invoke(w_75_no_fb)
    assert primary_75_no_fb.calls == 1
    assert w_75_no_fb.retry_count == 0
    assert exc_info.value.code == "llm_rate_limited"
    assert exc_info.value.http_status == 429
    assert exc_info.value.retry_after_seconds == 75.0
    assert exc_info.value.quota_scope == "rpm"

    # 2. retry_after_seconds=45 -> existing retry behavior remains intact.
    primary_45 = _MockProvider("gemini", outcomes=[_rate_err(45.0), "recovered-45"])
    backup_45 = _MockProvider("groq", outcomes=["should-not-run"])
    w_45 = FallbackBYOKLLMProvider(primary_45, backup=backup_45, fallback_enabled=True)
    assert await _invoke(w_45) == "recovered-45"
    assert primary_45.calls == 2
    assert backup_45.calls == 0
    assert w_45.retry_count == 1

    # 3. No retry metadata (None) -> existing retry behavior remains intact.
    primary_none = _MockProvider("gemini", outcomes=[_rate_err(None), "recovered-none"])
    backup_none = _MockProvider("groq", outcomes=["should-not-run"])
    w_none = FallbackBYOKLLMProvider(primary_none, backup=backup_none, fallback_enabled=True)
    assert await _invoke(w_none) == "recovered-none"
    assert primary_none.calls == 2
    assert backup_none.calls == 0
    assert w_none.retry_count == 1


@pytest.mark.asyncio
async def test_fallback_does_not_append_offset_hint_for_non_offset_error() -> None:
    tx_err = ExtractionError("ip_blocked", "blocked from IP")
    with pytest.raises(TranscriptError) as exc_info:
        await attempt_video_content_fallback(
            video_id=_VID_A,
            video_url=f"https://www.youtube.com/watch?v={_VID_A}",
            primary_error_code="llm_video_region_unsupported",
            primary_error_message="region blocked",
            skip_transcript_tier=True,
            prior_extraction_error=tx_err,
            unofficial_enabled=False,
        )
    msg = exc_info.value.message
    assert "ip_blocked" in msg
    assert "already attempted in transcript-first stage" not in msg
    assert "59999s" not in msg


@pytest.mark.asyncio
async def test_gemini_region_circuit_breaker_and_api_exposure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coord = ValkeyCoordinator(None)
    region_err = LLMError("User location is not supported")
    region_err.code = "llm_video_region_unsupported"
    region_err.http_status = 422
    llm = _FakeVideoLLM(video_error=region_err)

    class _IpBlockedExtractor:
        async def get_transcript(self, *_a: object, **_kw: object) -> ExtractedVideo:
            raise ExtractionError(
                "ip_blocked",
                "YouTube blocked IP",
                provider_outcomes={"youtubei_js": {"code": "ip_blocked"}},
            )

    f1, u1, c1, j1, v1 = _seed_course_job(tmp_path, [_VID_A], durations=[0])
    with pytest.raises(LLMError) as exc1:
        await run_gemini_video_course(
            factory=f1,
            job_id=j1,
            user_id=u1,
            course_id=c1,
            video_ids=v1,
            initial_checkpoint={},
            daily_target_minutes=45,
            study_weekdays=None,
            llm=llm,
            transcript_extractor=_IpBlockedExtractor(),  # type: ignore[arg-type]
            coordinator=coord,
        )
    # True tx_error preserved (NOT erased as llm_video_region_unsupported or no_captions)!
    assert exc1.value.code == "ip_blocked"
    assert llm.video_calls == 1
    assert await coord.is_gemini_video_region_blocked() is True

    # Simulate worker marking failed and verify public checkpoint exposure via GET /jobs & /courses.
    with f1() as db:
        job = db.get(ProcessingJob, j1)
        assert job is not None
        assert "transcript_extraction" in job.checkpoint_data
        tx_entry = job.checkpoint_data["transcript_extraction"][str(v1[0])]
        assert tx_entry["code"] == "ip_blocked"
        assert tx_entry["status"] == "IP_BLOCKED"
        assert tx_entry["routed_to"] == "failed"
        job.status = JobStatus.FAILED
        job.error_code = exc1.value.code
        job.error_detail = exc1.value.message
        db.commit()
        db.refresh(job)
        pub = serialize_job_with_checkpoint(job)
        assert pub["checkpoint"]["transcript_extraction"][str(v1[0])]["code"] == "ip_blocked"
        assert sanitize_public_checkpoint({"transcript_force_refresh": True}) is None

    # Second job shares coordinator -> skips Gemini immediately without calling it!
    f2, u2, c2, j2, v2 = _seed_course_job(tmp_path, [_VID_B], durations=[0])
    with pytest.raises(LLMError) as exc2:
        await run_gemini_video_course(
            factory=f2,
            job_id=j2,
            user_id=u2,
            course_id=c2,
            video_ids=v2,
            initial_checkpoint={},
            daily_target_minutes=45,
            study_weekdays=None,
            llm=llm,
            transcript_extractor=_IpBlockedExtractor(),  # type: ignore[arg-type]
            coordinator=coord,
        )
    assert exc2.value.code == "ip_blocked"
    assert llm.video_calls == 1  # NOT called again!

    # Verify GET /jobs/{id} and GET /courses/{id} both expose transcript_extraction!
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{(tmp_path / 'api_exp.db').as_posix()}",
        jwt_secret="api-exp-secret-32-chars-minimum!!",
        byok_encryption_key=generate_encryption_key(),
        byok_enforce_setup=False,
        inline_job_execution=False,
    )
    app = create_app(settings)

    def _override_db() -> Generator[Session]:
        db = f1()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    limiter.reset()
    from app.core.security import create_access_token

    token, _ = create_access_token(str(u1), settings=settings)
    hdr = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        job_resp = client.get(f"/api/v1/jobs/{j1}", headers=hdr)
        assert job_resp.status_code == 200
        assert job_resp.json()["checkpoint"]["transcript_extraction"][str(v1[0])]["code"] == (
            "ip_blocked"
        )
        course_resp = client.get(f"/api/v1/courses/{c1}", headers=hdr)
        assert course_resp.status_code == 200
        jobs_list = course_resp.json()["jobs"]
        assert len(jobs_list) == 1
        assert jobs_list[0]["checkpoint"]["transcript_extraction"][str(v1[0])]["code"] == (
            "ip_blocked"
        )
    app.dependency_overrides.clear()
    _ = (monkeypatch, BYOKService, CredentialType, ValidationStatus)


@pytest.mark.asyncio
async def test_run_job_shares_region_cooldown_and_forwards_coordinator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.workers import video_mode

    seen_coordinators: list[ValkeyCoordinator | None] = []
    region_err = LLMError("User location is not supported")
    region_err.code = "llm_video_region_unsupported"
    region_err.http_status = 422
    llm = _FakeVideoLLM(video_error=region_err)

    class _IpBlockedExtractor:
        async def get_transcript(self, *_a: object, **_kw: object) -> ExtractedVideo:
            raise ExtractionError(
                "ip_blocked",
                "YouTube blocked IP",
                provider_outcomes={"youtubei_js": {"code": "ip_blocked"}},
            )

    def _fake_builder(
        _factory: object,
        _settings: object = None,
        *,
        coordinator: ValkeyCoordinator | None = None,
    ) -> _IpBlockedExtractor:
        seen_coordinators.append(coordinator)
        return _IpBlockedExtractor()

    monkeypatch.setattr(video_mode, "build_default_transcript_extractor", _fake_builder)

    shared = video_mode.get_shared_coordinator(get_settings().redis_url)
    await shared.clear_gemini_video_region_cooldown()
    try:
        # 1. Two consecutive run_job() calls with coordinator=None share offline region cooldown.
        f1, _u1, _c1, j1, _v1 = _seed_course_job(tmp_path, [_VID_A], durations=[0])
        done1 = await run_job(j1, session_factory=f1, llm_factory=lambda: llm)  # type: ignore[arg-type,return-value]
        assert done1 is not None and done1.status == JobStatus.FAILED
        assert done1.error_code == "ip_blocked"
        assert llm.video_calls == 1
        assert seen_coordinators[0] is shared

        f2, _u2, _c2, j2, _v2 = _seed_course_job(tmp_path, [_VID_B], durations=[0])
        done2 = await run_job(j2, session_factory=f2, llm_factory=lambda: llm)  # type: ignore[arg-type,return-value]
        assert done2 is not None and done2.status == JobStatus.FAILED
        assert done2.error_code == "ip_blocked"
        assert llm.video_calls == 1  # Second run_job() skipped Gemini via shared cooldown!
        assert seen_coordinators[1] is shared

        # 2. Explicit coordinator passed to run_job() is forwarded to extractor builder.
        custom = ValkeyCoordinator(None)
        await custom.trip_gemini_video_region_cooldown(3600)
        f3, _u3, _c3, j3, _v3 = _seed_course_job(tmp_path, [_VID_C], durations=[0])
        done3 = await run_job(
            j3,
            session_factory=f3,
            llm_factory=lambda: llm,  # type: ignore[arg-type,return-value]
            coordinator=custom,
        )
        assert done3 is not None and done3.status == JobStatus.FAILED
        assert llm.video_calls == 1
        assert seen_coordinators[2] is custom
    finally:
        await shared.clear_gemini_video_region_cooldown()
