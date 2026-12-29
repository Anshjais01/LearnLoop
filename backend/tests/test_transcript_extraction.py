"""Comprehensive mocked tests for multi-strategy YouTube transcript extraction."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from app.core.db import Base, create_db_engine, get_sessionmaker
from app.core.valkey import ValkeyCoordinator
from app.services.transcripts.extraction import (
    ExtractedSegment,
    ExtractedVideo,
    ExtractionError,
    NodeExtractorRunner,
    OEmbedClient,
    TranscriptCacheRepository,
    TranscriptExtractionService,
    ValidationThresholds,
    validate_extracted,
)
from sqlalchemy.orm import Session, sessionmaker

_SAMPLE_VIDEO_ID = "0sOvCWFmrtA"


def _make_factory(tmp_path: Path, name: str = "tx_cache.db") -> sessionmaker[Session]:
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    Base.metadata.create_all(engine)
    return get_sessionmaker(engine)


def _long_words(count: int = 45) -> str:
    return " ".join(f"concept{i}" for i in range(count))


def _make_video(
    *,
    video_id: str = _SAMPLE_VIDEO_ID,
    provider: str = "youtubei_js",
    language: str = "en",
    duration_seconds: int | None = 120,
    segments: list[ExtractedSegment] | None = None,
    title: str | None = "Sample Lecture",
    author: str | None = "Sample Author",
    thumbnail_url: str | None = "https://i.ytimg.com/vi/0sOvCWFmrtA/hqdefault.jpg",
    chapters: list[dict[str, object]] | None = None,
) -> ExtractedVideo:
    segs = segments if segments is not None else [
        ExtractedSegment(text=_long_words(25), start_time=0.0, duration=55.0),
        ExtractedSegment(text=_long_words(25), start_time=55.0, duration=60.0),
    ]
    return ExtractedVideo(
        video_id=video_id,
        title=title,
        author=author,
        thumbnail_url=thumbnail_url,
        duration_seconds=duration_seconds,
        transcript_text=" ".join(s.text for s in segs),
        transcript_segments=segs,
        chapters=chapters if chapters is not None else [{"title": "Intro", "start_seconds": 0}],
        extraction_provider=provider,
        language=language,
        transcript_available=bool(segs),
    )


class _FakeStrategy:
    def __init__(self, name: str, behaviors: list[ExtractedVideo | Exception]) -> None:
        self.name = name
        self._behaviors = list(behaviors)
        self.calls: list[tuple[str, str]] = []

    async def extract(self, video_id: str, language: str = "en") -> ExtractedVideo:
        self.calls.append((video_id, language))
        if not self._behaviors:
            raise ExtractionError("captions_unavailable", "No more fake behaviors.")
        outcome = self._behaviors.pop(0) if len(self._behaviors) > 1 else self._behaviors[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _FakeCoordinator(ValkeyCoordinator):
    def __init__(self) -> None:
        super().__init__(None)
        self.cooldowns: dict[str, datetime] = {}
        self.broken_counts: dict[str, int] = {}
        self.locked_keys: set[str] = set()
        self.lock_attempts = 0

    async def acquire_lock(self, key: str, ttl_seconds: int = 150) -> tuple[bool, str | None]:
        self.lock_attempts += 1
        if key in self.locked_keys:
            return False, None
        self.locked_keys.add(key)
        return True, "tok"

    async def release_lock(self, key: str, token: str | None) -> None:
        self.locked_keys.discard(key)

    async def get_provider_cooldown_reason(self, provider: str) -> str | None:
        exp = self.cooldowns.get(provider)
        if exp is None:
            return None
        if exp <= datetime.now(UTC):
            del self.cooldowns[provider]
            return None
        return "rate_limited"

    async def is_provider_in_cooldown(self, provider: str) -> bool:
        return (await self.get_provider_cooldown_reason(provider)) is not None

    async def trip_rate_limit_cooldown(
        self,
        provider: str,
        *,
        reason: str = "rate_limited",
    ) -> int:
        _ = reason
        self.cooldowns[provider] = datetime.now(UTC) + timedelta(minutes=15)
        return 900

    async def record_provider_broken(self, provider: str) -> bool:
        count = self.broken_counts.get(provider, 0) + 1
        self.broken_counts[provider] = count
        if count >= 3:
            self.cooldowns[provider] = datetime.now(UTC) + timedelta(minutes=5)
            return True
        return False

    async def reset_provider_health(self, provider: str) -> None:
        self.broken_counts.pop(provider, None)


def _mock_oembed(status: int = 200, body: dict[str, Any] | None = None) -> OEmbedClient:
    payload = body if body is not None else {
        "title": "oEmbed Title",
        "author_name": "oEmbed Channel",
        "thumbnail_url": "https://i.ytimg.com/vi/0sOvCWFmrtA/mqdefault.jpg",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if status == 200:
            return httpx.Response(200, json=payload)
        return httpx.Response(status, json={"error": "not found"})

    return OEmbedClient(http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.mark.asyncio
async def test_youtubei_success_and_cache_hit(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    cache = TranscriptCacheRepository(factory)
    s1 = _FakeStrategy("youtubei_js", [_make_video(provider="youtubei_js")])
    s2 = _FakeStrategy("youtube_transcript", [])
    service = TranscriptExtractionService(
        strategies=[s1, s2],
        cache_repo=cache,
        oembed_client=_mock_oembed(),
    )

    first = await service.get_transcript(_SAMPLE_VIDEO_ID, language="en")
    assert first.extraction_provider == "youtubei_js"
    assert first.title == "Sample Lecture"
    assert first.transcript_available is True
    assert len(s1.calls) == 1
    assert len(s2.calls) == 0

    second = await service.get_transcript(_SAMPLE_VIDEO_ID, language="EN")
    assert second.extraction_provider == "cache:youtubei_js"
    assert len(s1.calls) == 1  # Cache hit without external extraction.


@pytest.mark.asyncio
async def test_language_isolation_in_cache(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    cache = TranscriptCacheRepository(factory)
    s1 = _FakeStrategy(
        "youtubei_js",
        [
            _make_video(language="en", title="English Lecture"),
            _make_video(language="es", title="Clase en Espanol"),
        ],
    )
    service = TranscriptExtractionService(
        strategies=[s1],
        cache_repo=cache,
        oembed_client=_mock_oembed(),
    )

    en = await service.get_transcript(_SAMPLE_VIDEO_ID, language="en")
    es = await service.get_transcript(_SAMPLE_VIDEO_ID, language="es")
    assert en.language == "en"
    assert en.title == "English Lecture"
    assert es.language == "es"
    assert es.title == "Clase en Espanol"
    assert len(s1.calls) == 2


@pytest.mark.asyncio
async def test_timeout_retries_bounded_then_falls_back_to_secondary(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    s1 = _FakeStrategy(
        "youtubei_js",
        [
            ExtractionError("timeout", "Timed out 1", retryable=True),
            ExtractionError("timeout", "Timed out 2", retryable=True),
        ],
    )
    s2 = _FakeStrategy("youtube_transcript", [_make_video(provider="youtube_transcript")])
    service = TranscriptExtractionService(
        strategies=[s1, s2],
        cache_repo=TranscriptCacheRepository(factory),
        oembed_client=_mock_oembed(),
        sleep_fn=fake_sleep,
    )

    res = await service.get_transcript(_SAMPLE_VIDEO_ID)
    assert res.extraction_provider == "youtube_transcript"
    assert len(s1.calls) == 2
    assert len(sleeps) == 1
    assert 1.0 <= sleeps[0] <= 1.25


@pytest.mark.asyncio
async def test_all_providers_fail_attaches_oembed_metadata_and_caches_no_captions(
    tmp_path: Path,
) -> None:
    factory = _make_factory(tmp_path)
    cache = TranscriptCacheRepository(factory)
    s1 = _FakeStrategy("youtubei_js", [ExtractionError("captions_unavailable", "No panel")])
    s2 = _FakeStrategy("youtube_transcript", [ExtractionError("captions_unavailable", "No track")])
    service = TranscriptExtractionService(
        strategies=[s1, s2],
        cache_repo=cache,
        oembed_client=_mock_oembed(status=200),
    )

    with pytest.raises(ExtractionError) as exc_info:
        await service.get_transcript(_SAMPLE_VIDEO_ID)

    assert exc_info.value.code == "captions_unavailable"
    assert exc_info.value.category == "no_captions"
    assert exc_info.value.metadata is not None
    assert exc_info.value.metadata.title == "oEmbed Title"
    assert exc_info.value.metadata.author == "oEmbed Channel"

    # Second call hits negative cache without invoking providers again.
    with pytest.raises(ExtractionError) as second_exc:
        await service.get_transcript(_SAMPLE_VIDEO_ID)
    assert second_exc.value.code == "captions_unavailable"
    assert len(s1.calls) == 1
    assert len(s2.calls) == 1


@pytest.mark.asyncio
async def test_single_provider_or_transient_failure_does_not_negative_cache(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    cache = TranscriptCacheRepository(factory)
    s1 = _FakeStrategy("youtubei_js", [ExtractionError("captions_unavailable", "No panel")])
    s2 = _FakeStrategy(
        "youtube_transcript",
        [ExtractionError("network_error", "Temporary DNS failure", retryable=True)],
    )

    async def noop_sleep(_: float) -> None:
        return None

    service = TranscriptExtractionService(
        strategies=[s1, s2],
        cache_repo=cache,
        oembed_client=_mock_oembed(status=200),
        sleep_fn=noop_sleep,
    )

    with pytest.raises(ExtractionError):
        await service.get_transcript(_SAMPLE_VIDEO_ID)
    row = cache.get(_SAMPLE_VIDEO_ID, "en")
    # Temporary infra failure cached only briefly as temp_failed, never permanent unavailable.
    assert row is not None
    assert row.status == "temp_failed"
    assert row.status != "unavailable"
    assert row.failure_category == "NETWORK_ERROR"


@pytest.mark.asyncio
async def test_permanent_video_unavailable_requires_oembed_confirmation_to_cache(
    tmp_path: Path,
) -> None:
    factory = _make_factory(tmp_path)
    cache = TranscriptCacheRepository(factory)
    s1 = _FakeStrategy("youtubei_js", [ExtractionError("video_unavailable", "Private")])
    s2 = _FakeStrategy("youtube_transcript", [ExtractionError("video_unavailable", "Private")])
    service = TranscriptExtractionService(
        strategies=[s1, s2],
        cache_repo=cache,
        oembed_client=_mock_oembed(status=404),
    )

    with pytest.raises(ExtractionError) as exc_info:
        await service.get_transcript(_SAMPLE_VIDEO_ID)
    assert exc_info.value.code == "video_unavailable"
    row = cache.get(_SAMPLE_VIDEO_ID, "en")
    assert row is not None
    assert row.failure_category == "video_permanent"


def test_validation_multi_signal_and_timestamp_preservation() -> None:
    # Empty transcript rejected.
    with pytest.raises(ExtractionError) as empty_exc:
        validate_extracted(_make_video(segments=[]))
    assert empty_exc.value.code == "transcript_empty"

    # Too few words (<30) rejected.
    with pytest.raises(ExtractionError) as short_exc:
        validate_extracted(
            _make_video(
                segments=[
                    ExtractedSegment(
                        text="Only five short words here",
                        start_time=0.0,
                        duration=5.0,
                    )
                ]
            )
        )
    assert short_exc.value.code == "invalid_quality"

    # Coverage < 50% alone is INCOMPLETE, NEVER rejected!
    partial_video = _make_video(
        duration_seconds=600,
        segments=[
            ExtractedSegment(text=_long_words(25), start_time=10.125, duration=30.25),
            ExtractedSegment(text=_long_words(25), start_time=40.375, duration=40.5),
        ],
    )
    validated, quality = validate_extracted(partial_video, known_duration_seconds=600)
    assert quality.classification == "incomplete"
    assert quality.coverage_ratio is not None and quality.coverage_ratio < 0.5
    tx_data = validated.to_transcript_data()
    assert tx_data.segments[0].start_seconds == 10.125
    assert tx_data.segments[0].end_seconds == 40.375

    # Unsorted input is sorted deterministically.
    unsorted = _make_video(
        duration_seconds=120,
        segments=[
            ExtractedSegment(text=_long_words(20), start_time=60.0, duration=50.0),
            ExtractedSegment(text=_long_words(20), start_time=0.0, duration=55.0),
        ],
    )
    sorted_vid, q2 = validate_extracted(unsorted, known_duration_seconds=120)
    assert q2.classification == "valid"
    assert sorted_vid.transcript_segments[0].start_time == 0.0
    assert sorted_vid.transcript_segments[1].start_time == 60.0

    # High duplicate ratio rejected.
    dups = _make_video(
        duration_seconds=100,
        segments=[
            ExtractedSegment(
                text="repeated phrase with enough words to pass length check",
                start_time=float(i * 10),
                duration=8.0,
            )
            for i in range(6)
        ],
    )
    with pytest.raises(ExtractionError):
        validate_extracted(dups, thresholds=ValidationThresholds(max_duplicate_ratio=0.5))


@pytest.mark.asyncio
async def test_concurrent_requests_extract_only_once(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    cache = TranscriptCacheRepository(factory)
    gate = asyncio.Event()
    call_count = 0

    class _SlowStrategy:
        name = "youtubei_js"

        async def extract(self, video_id: str, language: str = "en") -> ExtractedVideo:
            nonlocal call_count
            call_count += 1
            await gate.wait()
            return _make_video(provider=self.name)

    service = TranscriptExtractionService(
        strategies=[_SlowStrategy()],
        cache_repo=cache,
        oembed_client=_mock_oembed(),
    )

    tasks = [asyncio.create_task(service.get_transcript(_SAMPLE_VIDEO_ID)) for _ in range(5)]
    await asyncio.sleep(0.05)
    gate.set()
    results = await asyncio.gather(*tasks)
    assert call_count == 1
    assert len(results) == 5
    providers = [r.extraction_provider for r in results]
    assert providers.count("youtubei_js") == 1
    assert providers.count("cache:youtubei_js") == 4


@pytest.mark.asyncio
async def test_rate_limit_cooldown_skips_provider_then_allows_retry_after_expiry(
    tmp_path: Path,
) -> None:
    factory = _make_factory(tmp_path)
    coord = _FakeCoordinator()
    s1 = _FakeStrategy(
        "youtubei_js",
        [
            ExtractionError("rate_limited", "429"),
            _make_video(provider="youtubei_js"),
        ],
    )
    s2 = _FakeStrategy("youtube_transcript", [ExtractionError("captions_unavailable", "Missing")])
    service = TranscriptExtractionService(
        strategies=[s1, s2],
        cache_repo=TranscriptCacheRepository(factory),
        oembed_client=_mock_oembed(),
        coordinator=coord,
    )

    with pytest.raises(ExtractionError):
        await service.get_transcript(_SAMPLE_VIDEO_ID)
    assert "youtubei_js" in coord.cooldowns

    # While cooldown active, s1 is skipped.
    with pytest.raises(ExtractionError):
        await service.get_transcript("abcdefghijk")
    assert len(s1.calls) == 1

    # After cooldown expires, s1 is retried and succeeds (bypass 3m temp_failed cache).
    coord.cooldowns["youtubei_js"] = datetime.now(UTC) - timedelta(seconds=1)
    res = await service.get_transcript(_SAMPLE_VIDEO_ID, force_refresh=True)
    assert res.extraction_provider == "youtubei_js"
    assert len(s1.calls) == 2


@pytest.mark.asyncio
async def test_malformed_response_trips_circuit_breaker(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    coord = _FakeCoordinator()
    s1 = _FakeStrategy("youtubei_js", [ExtractionError("malformed_response", "Bad JSON")])
    service = TranscriptExtractionService(
        strategies=[s1],
        cache_repo=TranscriptCacheRepository(factory),
        oembed_client=_mock_oembed(),
        coordinator=coord,
    )
    for idx in range(3):
        with pytest.raises(ExtractionError):
            await service.get_transcript(f"vid0000000{idx}")
    assert "youtubei_js" in coord.cooldowns


@pytest.mark.asyncio
async def test_missing_cache_table_degrades_gracefully(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'empty.db').as_posix()}")
    factory = get_sessionmaker(engine)  # No create_all — table does not exist.
    cache = TranscriptCacheRepository(factory)
    s1 = _FakeStrategy("youtubei_js", [_make_video(provider="youtubei_js")])
    service = TranscriptExtractionService(
        strategies=[s1],
        cache_repo=cache,
        oembed_client=_mock_oembed(),
    )
    res = await service.get_transcript(_SAMPLE_VIDEO_ID)
    assert res.extraction_provider == "youtubei_js"
    assert cache._disabled is True


@pytest.mark.asyncio
async def test_oembed_401_and_404_handling() -> None:
    meta401, status401 = await _mock_oembed(status=401).fetch_metadata(_SAMPLE_VIDEO_ID)
    assert meta401 is None and status401 == 401
    meta404, status404 = await _mock_oembed(status=404).fetch_metadata(_SAMPLE_VIDEO_ID)
    assert meta404 is None and status404 == 404
    meta200, status200 = await _mock_oembed(status=200).fetch_metadata(_SAMPLE_VIDEO_ID)
    assert status200 == 200 and meta200 is not None and meta200.title == "oEmbed Title"


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
async def test_node_runner_subprocess_stdin_env_scrub_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_val = f"SUPER_SECRET_{uuid4().hex}"
    monkeypatch.setenv("GEMINI_API_KEY", secret_val)

    stub = tmp_path / "stub_extract.mjs"
    stub.write_text(
        """
let buf = '';
for await (const c of process.stdin) buf += c;
const req = JSON.parse(buf);
if (req.video_id === 'timeout1234') {
  await new Promise((r) => setTimeout(r, 5000));
}
if (req.video_id === 'badjson1234') {
  process.stdout.write('not-json');
  process.exit(0);
}
if (req.video_id === 'toobig12345') {
  process.stdout.write('x'.repeat(2048));
  process.exit(0);
}
const leaked = Boolean(process.env.GEMINI_API_KEY);
process.stdout.write(JSON.stringify({
  ok: true,
  data: {
    video_id: req.video_id,
    title: leaked ? 'LEAKED' : 'CLEAN',
    language: req.language,
    chapters: [],
    segments: [{ text: 'hello world', start_time: 1.5, duration: 2.0 }]
  }
}) + '\\n');
""",
        encoding="utf-8",
    )

    runner = NodeExtractorRunner(
        extractor_dir=tmp_path,
        script_path=stub,
        timeout_seconds=1.0,
        max_stdout_bytes=1024,
        require_node_modules=False,
    )

    # Normal run + secret env scrub verified.
    ok_data = await runner.run(video_id=_SAMPLE_VIDEO_ID, strategy="youtubei", language="en")
    assert ok_data["title"] == "CLEAN"
    assert ok_data["segments"][0]["start_time"] == 1.5

    # Malformed JSON rejected.
    with pytest.raises(ExtractionError) as bad_exc:
        await runner.run(video_id="badjson1234", strategy="youtubei", language="en")
    assert bad_exc.value.code == "malformed_response"

    # Oversized stdout killed & rejected.
    with pytest.raises(ExtractionError) as big_exc:
        await runner.run(video_id="toobig12345", strategy="youtubei", language="en")
    assert big_exc.value.code == "malformed_response"

    # Timeout kills child cleanly.
    with pytest.raises(ExtractionError) as timeout_exc:
        await runner.run(video_id="timeout1234", strategy="youtubei", language="en")
    assert timeout_exc.value.code == "timeout"

    # Ensure invalid JSON is strictly rejected without executing subprocess.
    with pytest.raises(ExtractionError) as id_exc:
        await runner.run(video_id="bad;id", strategy="youtubei", language="en")
    assert id_exc.value.code == "invalid_video_id"
    assert json.dumps(ok_data)  # sanity
