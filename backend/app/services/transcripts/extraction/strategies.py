"""Concrete extraction strategies: youtubei.js, youtube-transcript, Python API, and oEmbed."""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

import httpx

from app.services.transcripts.extraction.errors import ExtractionError
from app.services.transcripts.extraction.models import (
    ExtractedSegment,
    ExtractedVideo,
    VideoMetadataLite,
)
from app.services.transcripts.extraction.node_runner import NodeExtractorRunner
from app.services.transcripts.provider import TranscriptError
from app.services.transcripts.unofficial import _fetch_via_youtube_transcript_api

logger = logging.getLogger(__name__)

_OEMBED_ENDPOINT = "https://www.youtube.com/oembed"


class ExtractionStrategy(Protocol):
    """Unified interface for a single transcript extraction strategy."""

    name: str

    async def extract(self, video_id: str, language: str = "en") -> ExtractedVideo: ...


class YoutubeiJsStrategy:
    """Primary strategy using youtubei.js via isolated Node subprocess."""

    name = "youtubei_js"

    def __init__(self, runner: NodeExtractorRunner) -> None:
        self._runner = runner

    async def extract(self, video_id: str, language: str = "en") -> ExtractedVideo:
        data = await self._runner.run(
            video_id=video_id,
            strategy="youtubei",
            language=language,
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
        )


class YoutubeTranscriptStrategy:
    """Secondary strategy using youtube-transcript via isolated Node subprocess."""

    name = "youtube_transcript"

    def __init__(self, runner: NodeExtractorRunner) -> None:
        self._runner = runner

    async def extract(self, video_id: str, language: str = "en") -> ExtractedVideo:
        data = await self._runner.run(
            video_id=video_id,
            strategy="youtube_transcript",
            language=language,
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
        )


class PythonTranscriptApiStrategy:
    """Third strategy wrapping the existing Python youtube-transcript-api adapter."""

    name = "youtube_transcript_api"

    async def extract(self, video_id: str, language: str = "en") -> ExtractedVideo:
        try:
            tx = await asyncio.to_thread(_fetch_via_youtube_transcript_api, video_id, language)
        except TranscriptError as exc:
            msg_lower = (exc.message or "").lower()
            if "not installed" in msg_lower or "does not expose" in msg_lower:
                code = "extractor_unavailable"
            elif "empty" in msg_lower:
                code = "transcript_empty"
            elif "too many requests" in msg_lower or "429" in msg_lower:
                code = "rate_limited"
            elif "ip" in msg_lower and "block" in msg_lower:
                code = "bot_check"
            elif "private" in msg_lower or "unavailable" in msg_lower:
                code = "video_unavailable"
            elif "age" in msg_lower:
                code = "age_restricted"
            elif "region" in msg_lower or "country" in msg_lower:
                code = "region_restricted"
            else:
                code = "captions_unavailable"
            raise ExtractionError(code, exc.message) from exc
        except Exception as exc:
            raise ExtractionError(
                "network_error",
                f"Python transcript extractor failed: {type(exc).__name__}",
                retryable=True,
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
