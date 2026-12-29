"""Concrete extraction strategies: youtubei.js, youtube-transcript, Python API, and oEmbed."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import inspect
import logging
import threading
from collections.abc import Mapping
from typing import Protocol

import httpx

from app.services.transcripts.extraction.errors import KNOWN_ERROR_CODES, ExtractionError
from app.services.transcripts.extraction.models import (
    ExtractedSegment,
    ExtractedVideo,
    TranscriptStatus,
    VideoMetadataLite,
)
from app.services.transcripts.extraction.node_runner import NodeExtractorRunner
from app.services.transcripts.provider import TranscriptData, TranscriptError
from app.services.transcripts.unofficial import (
    _build_timeout_session,
    _fetch_via_youtube_transcript_api,
)

logger = logging.getLogger(__name__)

_OEMBED_ENDPOINT = "https://www.youtube.com/oembed"


class ExtractionStrategy(Protocol):
    """Unified interface for a single transcript extraction strategy."""

    name: str

    async def extract(self, video_id: str, language: str = "en") -> ExtractedVideo: ...


class ExternalTranscriptStrategy(Protocol):
    """Extension hook for future external transcript providers (disabled by default)."""

    name: str

    async def extract(
        self,
        video_id: str,
        language: str = "en",
        *,
        timeout_seconds: float | None = None,
    ) -> ExtractedVideo: ...


class YoutubeiJsStrategy:
    """Primary strategy using youtubei.js via isolated Node subprocess."""

    name = "youtubei_js"

    def __init__(self, runner: NodeExtractorRunner) -> None:
        self._runner = runner

    async def extract(
        self,
        video_id: str,
        language: str = "en",
        *,
        timeout_seconds: float | None = None,
    ) -> ExtractedVideo:
        data = await self._runner.run(
            video_id=video_id,
            strategy="youtubei",
            language=language,
            timeout_seconds=timeout_seconds,
        )
        segments = [
            ExtractedSegment(
                text=str(s["text"]),
                start_time=float(s["start_time"]),
                duration=float(s["duration"]),
            )
            for s in data.get("segments") or []
        ]
        full_text = " ".join(s.text for s in segments)
        return ExtractedVideo(
            video_id=str(data.get("video_id") or video_id),
            title=data.get("title"),
            author=data.get("author"),
            thumbnail_url=data.get("thumbnail_url"),
            duration_seconds=data.get("duration_seconds"),
            transcript_text=full_text,
            transcript_segments=segments,
            chapters=list(data.get("chapters") or []),
            extraction_provider=self.name,
            language=str(data.get("language") or language),
            transcript_available=bool(segments),
            status=TranscriptStatus.TRANSCRIPT_AVAILABLE,
        )


class YoutubeTranscriptStrategy:
    """Secondary strategy using youtube-transcript via isolated Node subprocess."""

    name = "youtube_transcript"

    def __init__(self, runner: NodeExtractorRunner) -> None:
        self._runner = runner

    async def extract(
        self,
        video_id: str,
        language: str = "en",
        *,
        timeout_seconds: float | None = None,
    ) -> ExtractedVideo:
        data = await self._runner.run(
            video_id=video_id,
            strategy="youtube_transcript",
            language=language,
            timeout_seconds=timeout_seconds,
        )
        segments = [
            ExtractedSegment(
                text=str(s["text"]),
                start_time=float(s["start_time"]),
                duration=float(s["duration"]),
            )
            for s in data.get("segments") or []
        ]
        full_text = " ".join(s.text for s in segments)
        return ExtractedVideo(
            video_id=str(data.get("video_id") or video_id),
            title=data.get("title"),
            author=data.get("author"),
            thumbnail_url=data.get("thumbnail_url"),
            duration_seconds=data.get("duration_seconds"),
            transcript_text=full_text,
            transcript_segments=segments,
            chapters=list(data.get("chapters") or []),
            extraction_provider=self.name,
            language=str(data.get("language") or language),
            transcript_available=bool(segments),
            status=TranscriptStatus.TRANSCRIPT_AVAILABLE,
        )


class PythonTranscriptApiStrategy:
    """Third strategy wrapping Python youtube-transcript-api with strict timeout/concurrency."""

    name = "youtube_transcript_api"

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        max_concurrency: int = 4,
    ) -> None:
        self._timeout_seconds = max(1.0, float(timeout_seconds))
        self._max_concurrency = max(1, int(max_concurrency))
        self._semaphore = threading.BoundedSemaphore(self._max_concurrency)
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self._max_concurrency,
            thread_name_prefix="yt-tx-py",
        )

    @staticmethod
    def _call_adapter(
        video_id: str,
        language: str,
        *,
        session: object | None,
        timeout_seconds: float,
    ) -> TranscriptData:
        fn = _fetch_via_youtube_transcript_api
        params: Mapping[str, inspect.Parameter]
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        kwargs: dict[str, object] = {}
        if "http_client" in params:
            kwargs["http_client"] = session
        if "timeout_seconds" in params:
            kwargs["timeout_seconds"] = timeout_seconds
        return fn(video_id, language, **kwargs)  # type: ignore[arg-type]

    async def extract(
        self,
        video_id: str,
        language: str = "en",
        *,
        timeout_seconds: float | None = None,
    ) -> ExtractedVideo:
        # Fail fast when all bounded worker slots are occupied.
        if not self._semaphore.acquire(blocking=False):
            raise ExtractionError(
                "provider_unavailable",
                "Python transcript extractor is at concurrency capacity.",
                retryable=True,
                permanent=False,
            )

        effective_timeout = (
            min(max(1.0, float(timeout_seconds)), self._timeout_seconds)
            if timeout_seconds is not None
            else self._timeout_seconds
        )
        session = _build_timeout_session(effective_timeout)
        loop = asyncio.get_running_loop()
        result_future: asyncio.Future[TranscriptData] = loop.create_future()

        def _resolve_success(value: TranscriptData) -> None:
            if not result_future.done():
                result_future.set_result(value)

        def _resolve_error(exc: BaseException) -> None:
            if not result_future.done():
                result_future.set_exception(exc)

        def _worker() -> None:
            try:
                data = self._call_adapter(
                    video_id,
                    language,
                    session=session,
                    timeout_seconds=effective_timeout,
                )
            except BaseException as exc:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(_resolve_error, exc)
            else:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(_resolve_success, data)
            finally:
                if session is not None:
                    with contextlib.suppress(Exception):
                        session.close()
                # Released ONLY by the worker thread after exit — never on caller TimeoutError!
                self._semaphore.release()

        try:
            self._executor.submit(_worker)
        except Exception as exc:
            if session is not None:
                with contextlib.suppress(Exception):
                    session.close()
            self._semaphore.release()
            raise ExtractionError(
                "provider_unavailable",
                f"Python transcript extractor failed to schedule work: {type(exc).__name__}",
                retryable=True,
                permanent=False,
            ) from exc

        try:
            tx = await asyncio.wait_for(result_future, timeout=effective_timeout)
        except TimeoutError as exc:
            if session is not None:
                with contextlib.suppress(Exception):
                    session.close()
            raise ExtractionError(
                "timeout",
                f"Python transcript extractor timed out after {effective_timeout:.0f}s.",
                retryable=True,
                permanent=False,
            ) from exc
        except asyncio.CancelledError:
            if session is not None:
                with contextlib.suppress(Exception):
                    session.close()
            raise
        except TranscriptError as exc:
            raw_code = getattr(exc, "code", None)
            code = raw_code if isinstance(raw_code, str) and raw_code in KNOWN_ERROR_CODES else (
                "provider_unavailable"
            )
            raise ExtractionError(code, exc.message) from exc
        except Exception as exc:
            raise ExtractionError(
                "provider_unavailable",
                f"Python transcript extractor failed: {type(exc).__name__}",
                retryable=True,
                permanent=False,
            ) from exc

        segments: list[ExtractedSegment] = []
        for seg in tx.segments:
            start = seg.start_seconds if seg.start_seconds is not None else 0.0
            end = seg.end_seconds if seg.end_seconds is not None else start
            dur = max(0.0, end - start)
            segments.append(ExtractedSegment(text=seg.text, start_time=start, duration=dur))

        return ExtractedVideo(
            video_id=video_id,
            title=None,
            author=None,
            thumbnail_url=None,
            duration_seconds=int(tx.duration_seconds) if tx.duration_seconds else None,
            transcript_text=tx.full_text,
            transcript_segments=segments,
            chapters=[],
            extraction_provider=self.name,
            language=tx.language or language,
            transcript_available=bool(segments),
            status=TranscriptStatus.TRANSCRIPT_AVAILABLE,
        )


class OEmbedClient:
    """Lightweight YouTube oEmbed metadata fallback (NEVER provides transcripts)."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    async def fetch_metadata(self, video_id: str) -> tuple[VideoMetadataLite | None, int | None]:
        """Return (metadata, http_status). Never treats oEmbed as transcript data."""
        params = {
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "format": "json",
        }
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(
                    _OEMBED_ENDPOINT,
                    params=params,
                    follow_redirects=False,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=self._timeout_seconds,
                    follow_redirects=False,
                ) as client:
                    resp = await client.get(_OEMBED_ENDPOINT, params=params)
        except httpx.HTTPError as exc:
            logger.warning("oEmbed metadata lookup failed for %s: %s", video_id, type(exc).__name__)
            return None, None

        if resp.status_code == 200:
            try:
                body = resp.json()
            except Exception:
                return None, resp.status_code
            if not isinstance(body, dict):
                return None, resp.status_code
            return (
                VideoMetadataLite(
                    video_id=video_id,
                    title=str(body["title"]).strip()[:300] if body.get("title") else None,
                    author=str(body["author_name"]).strip()[:200]
                    if body.get("author_name")
                    else None,
                    thumbnail_url=str(body["thumbnail_url"]).strip()[:1024]
                    if body.get("thumbnail_url")
                    else None,
                ),
                200,
            )

        return None, resp.status_code
