"""Fallback chain for Gemini YouTube video analysis: transcript -> audio transcription."""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Protocol

from app.services.transcripts.extraction.errors import (
    ExtractionError,
    format_user_facing_extraction_error,
)
from app.services.transcripts.provider import (
    ClearDisabledError,
    TranscriptData,
    TranscriptError,
    TranscriptProvider,
    compute_transcript_hash,
)
from app.services.transcripts.unofficial import UnofficialTranscriptProvider, is_unofficial_enabled

logger = logging.getLogger(__name__)

FALLBACK_ELIGIBLE_CODES = frozenset(
    {
        "llm_video_unsupported",
        "llm_video_offset_exceeded",
        "llm_video_region_unsupported",
    }
)


class AudioTranscriber(Protocol):
    """Optional audio extraction + transcription fallback interface."""

    async def transcribe(self, video_url: str, video_id: str) -> TranscriptData: ...


def slice_transcript_from_start(
    transcript: TranscriptData,
    start_time_seconds: int,
) -> TranscriptData:
    """Slice a timestamped transcript to keep only unwatched segments from start_time_seconds."""
    start_s = max(0, int(start_time_seconds))
    if start_s == 0 or not transcript.has_timestamps:
        return transcript

    kept = [
        seg
        for seg in transcript.segments
        if (seg.end_seconds if seg.end_seconds is not None else (seg.start_seconds or 0.0))
        > float(start_s)
    ]
    if not kept:
        raise TranscriptError(
            f"Transcript contains no content after the requested starting point ({start_s}s)."
        )
    full_text = " ".join(s.text for s in kept)
    last_end = max((s.end_seconds for s in kept if s.end_seconds is not None), default=None)
    return TranscriptData(
        segments=kept,
        full_text=full_text,
        has_timestamps=True,
        language=transcript.language,
        source=transcript.source,
        transcript_hash=compute_transcript_hash(full_text),
        duration_seconds=last_end,
    )


class DefaultAudioTranscriptionFallback:
    """Policy-gated yt-dlp/ffmpeg audio extraction + Gemini transcription fallback."""

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        gemini_api_key: str | None = None,
        gemini_model: str | None = None,
    ) -> None:
        self._enabled = enabled
        self._gemini_api_key = gemini_api_key or ""
        self._gemini_model = gemini_model or ""

    async def transcribe(self, video_url: str, video_id: str) -> TranscriptData:
        if not is_unofficial_enabled(self._enabled):
            raise ClearDisabledError(
                "Audio extraction fallback is disabled by default "
                "(ENABLE_UNOFFICIAL_TRANSCRIPTS!=true) to respect YouTube's Terms of Service."
            )
        yt_dlp = shutil.which("yt-dlp")
        ffmpeg = shutil.which("ffmpeg")
        missing = [name for name, path in (("yt-dlp", yt_dlp), ("ffmpeg", ffmpeg)) if not path]
        if missing:
            raise TranscriptError(
                f"Audio extraction fallback unavailable: missing required tool(s): "
                f"{', '.join(missing)}."
            )
        if not self._gemini_api_key:
            raise TranscriptError(
                "Audio transcription fallback requires GEMINI_API_KEY to transcribe extracted "
                "audio."
            )
        assert yt_dlp is not None
        return await asyncio.to_thread(
            self._extract_and_transcribe_sync, yt_dlp, video_url, video_id
        )

    def _extract_and_transcribe_sync(
        self, yt_dlp_bin: str, video_url: str, video_id: str
    ) -> TranscriptData:
        from google import genai

        with tempfile.TemporaryDirectory(prefix="learnloop_audio_") as tmp_dir:
            out_tpl = str(Path(tmp_dir) / f"{video_id}.%(ext)s")
            cmd = [
                yt_dlp_bin,
                "-x",
                "--audio-format",
                "mp3",
                "--audio-quality",
                "5",
                "-o",
                out_tpl,
                video_url,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=False)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()[:300]
                raise TranscriptError(
                    f"Audio extraction failed for video '{video_id}': {detail}"
                )
            audio_files = list(Path(tmp_dir).glob(f"{video_id}.*"))
            if not audio_files:
                raise TranscriptError(f"No audio file extracted for video '{video_id}'.")

            client = genai.Client(api_key=self._gemini_api_key)
            uploaded = client.files.upload(file=str(audio_files[0]))
            try:
                resp = client.models.generate_content(
                    model=self._gemini_model,
                    contents=[
                        uploaded,
                        "Transcribe the spoken audio faithfully as plain text paragraphs.",
                    ],
                )
                text = (getattr(resp, "text", None) or "").strip()
            finally:
                try:
                    uploaded_name = getattr(uploaded, "name", None)
                    if isinstance(uploaded_name, str) and uploaded_name:
                        client.files.delete(name=uploaded_name)
                except Exception:
                    logger.warning("Failed to delete temporary Gemini uploaded audio file.")

            if not text:
                raise TranscriptError(
                    f"Audio transcription returned empty text for video '{video_id}'."
                )
            from app.services.transcripts.parsers import parse_plain_text

            parsed = parse_plain_text(text)
            return TranscriptData(
                segments=parsed.segments,
                full_text=parsed.full_text,
                has_timestamps=False,
                language="en",
                source="audio_transcription",
                transcript_hash=parsed.transcript_hash,
                duration_seconds=None,
            )


async def attempt_video_content_fallback(
    *,
    video_id: str,
    video_url: str,
    primary_error_code: str,
    primary_error_message: str,
    start_time_seconds: int = 0,
    unofficial_enabled: bool | None = None,
    transcript_provider: TranscriptProvider | None = None,
    audio_transcriber: AudioTranscriber | None = None,
    gemini_api_key: str | None = None,
    gemini_model: str | None = None,
    skip_transcript_tier: bool = False,
    prior_extraction_error: ExtractionError | None = None,
) -> tuple[TranscriptData, str]:
    """Try transcript extraction then audio transcription; never fabricate video content."""
    reasons: list[str] = [f"Gemini video ({primary_error_code}): {primary_error_message}"]

    # Tier 2: YouTube transcript extraction (skipped if transcript-first already tried).
    if skip_transcript_tier:
        logger.info("Skipping fallback tier 2 (transcript) for %s; already attempted.", video_id)
        if prior_extraction_error is not None:
            prior_msg = format_user_facing_extraction_error(
                prior_extraction_error.status,
                prior_extraction_error.code,
            )
            reasons.append(
                f"Transcript extraction ({prior_extraction_error.code}/"
                f"{prior_extraction_error.status.value}): {prior_msg}"
            )
        else:
            reasons.append("Transcript fallback: already attempted in transcript-first stage.")
    else:
        tx_provider = transcript_provider or UnofficialTranscriptProvider(
            enabled=unofficial_enabled
        )
        try:
            logger.info("Fallback tier 2 (transcript) starting for video %s", video_id)
            tx = await tx_provider.fetch(video_id)
            sliced = slice_transcript_from_start(tx, start_time_seconds)
            logger.info(
                "Fallback tier 2 (transcript) succeeded for video %s (%d segments, timestamps=%s)",
                video_id,
                len(sliced.segments),
                sliced.has_timestamps,
            )
            return sliced, "transcript_fallback"
        except TranscriptError as exc:
            logger.warning("Fallback tier 2 (transcript) failed for %s: %s", video_id, exc.message)
            reasons.append(f"Transcript fallback: {exc.message}")
        except Exception as exc:
            logger.warning("Fallback tier 2 (transcript) errored for %s: %s", video_id, exc)
            reasons.append(f"Transcript fallback: {exc}")

    # Tier 3: Audio extraction + transcription.
    audio_fb = audio_transcriber or DefaultAudioTranscriptionFallback(
        enabled=unofficial_enabled,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
    )
    try:
        logger.info("Fallback tier 3 (audio transcription) starting for video %s", video_id)
        audio_tx = await audio_fb.transcribe(video_url, video_id)
        logger.info(
            "Fallback tier 3 (audio transcription) succeeded for video %s (%d words)",
            video_id,
            len(audio_tx.full_text.split()),
        )
        return audio_tx, "audio_transcription_fallback"
    except TranscriptError as exc:
        logger.warning("Fallback tier 3 (audio) failed for %s: %s", video_id, exc.message)
        reasons.append(f"Audio fallback: {exc.message}")
    except Exception as exc:
        logger.warning("Fallback tier 3 (audio) errored for %s: %s", video_id, exc)
        reasons.append(f"Audio fallback: {exc}")

    next_step = (
        "Next step: upload an SRT, VTT, or plain-text transcript for this video, "
        "or choose a shorter video under 16:39:59 (59999s)."
        if primary_error_code == "llm_video_offset_exceeded"
        else "Next step: upload an SRT, VTT, or plain-text transcript for this video."
    )
    summary = " | ".join(reasons) + f" | {next_step}"
    err = TranscriptError(summary)
    err.code = primary_error_code
    raise err
