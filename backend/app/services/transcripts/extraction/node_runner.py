"""Hardened, isolated Node.js subprocess runner for transcript extraction."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import weakref
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from app.core.crypto import sanitize_secret_text
from app.services.transcripts.extraction.errors import KNOWN_ERROR_CODES, ExtractionError

logger = logging.getLogger(__name__)

NodeStrategy = Literal["youtubei", "youtube_transcript"]

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{2,128}$")
_LANGUAGE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")
_ALLOWED_STRATEGIES = frozenset({"youtubei", "youtube_transcript"})
_MAX_STDOUT_BYTES = 16 * 1024 * 1024  # 16 MB hard cap
_MAX_STDERR_LOG_CHARS = 500
_READ_CHUNK_BYTES = 65_536
_ALLOWED_ENV_KEYS = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "PATHEXT", "COMSPEC")


class _SegmentPayload(BaseModel):
    text: str
    start_time: float = Field(ge=0)
    duration: float = Field(ge=0)


class _ChapterPayload(BaseModel):
    title: str
    start_seconds: int = Field(ge=0)


class _SuccessData(BaseModel):
    video_id: str
    title: str | None = None
    author: str | None = None
    thumbnail_url: str | None = None
    duration_seconds: int | None = None
    language: str = "en"
    chapters: list[_ChapterPayload] = Field(default_factory=list)
    segments: list[_SegmentPayload] = Field(default_factory=list)


class _PlaylistItemPayload(BaseModel):
    video_id: str
    title: str
    position: int = Field(ge=0)
    thumbnail_url: str | None = None


class _PlaylistSuccessData(BaseModel):
    playlist_id: str
    title: str
    description: str = ""
    channel_title: str = ""
    items: list[_PlaylistItemPayload] = Field(default_factory=list)


class _ErrorData(BaseModel):
    code: str
    message: str
    retryable: bool = False


class _ExtractorEnvelope(BaseModel):
    ok: bool
    data: _SuccessData | None = None
    error: _ErrorData | None = None


class _PlaylistEnvelope(BaseModel):
    ok: bool
    data: _PlaylistSuccessData | None = None
    error: _ErrorData | None = None


def _build_minimal_env() -> dict[str, str]:
    """Return a stripped environment so API keys and DB URLs never reach Node."""
    env: dict[str, str] = {"NODE_ENV": "production"}
    for key in _ALLOWED_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


def default_extractor_dir() -> Path:
    return Path(__file__).resolve().parents[4] / "extractor"


class NodeExtractorRunner:
    """Runs backend/extractor/extract.mjs as a short-lived, isolated subprocess."""

    def __init__(
        self,
        *,
        node_binary: str = "node",
        extractor_dir: str | Path | None = None,
        timeout_seconds: float = 45.0,
        max_stdout_bytes: int = _MAX_STDOUT_BYTES,
        max_concurrency: int = 4,
        script_path: str | Path | None = None,
        require_node_modules: bool = True,
    ) -> None:
        self._node_binary = node_binary
        self._extractor_dir = Path(extractor_dir) if extractor_dir else default_extractor_dir()
        self._script_path = (
            Path(script_path) if script_path else (self._extractor_dir / "extract.mjs")
        )
        self._timeout_seconds = max(1.0, float(timeout_seconds))
        self._max_stdout_bytes = max_stdout_bytes
        self._max_concurrency = max(1, int(max_concurrency))
        self._semaphores: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Semaphore
        ] = weakref.WeakKeyDictionary()
        self._require_node_modules = require_node_modules
        self._missing_logged = False

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._semaphores.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(self._max_concurrency)
            self._semaphores[loop] = sem
        return sem

    def _resolve_node_executable(self) -> str:
        node_path = shutil.which(self._node_binary)
        if node_path:
            return node_path
        candidate = Path(self._node_binary)
        if candidate.is_file():
            return str(candidate)
        if not self._missing_logged:
            logger.warning(
                "Node.js binary %r not found; Node transcript extractors unavailable.",
                self._node_binary,
            )
            self._missing_logged = True
        raise ExtractionError(
            "extractor_unavailable",
            f"Node.js executable '{self._node_binary}' not found.",
            retryable=False,
            permanent=False,
            category="provider_broken",
        )

    def _validate_runtime_files(self) -> None:
        if not self._script_path.is_file():
            if not self._missing_logged:
                logger.warning("Extractor script missing at %s.", self._script_path)
                self._missing_logged = True
            raise ExtractionError(
                "extractor_unavailable",
                "Node transcript extractor script is not installed.",
                retryable=False,
                permanent=False,
                category="provider_broken",
            )
        if self._require_node_modules and not (self._extractor_dir / "node_modules").is_dir():
            if not self._missing_logged:
                logger.warning("Extractor node_modules missing in %s.", self._extractor_dir)
                self._missing_logged = True
            raise ExtractionError(
                "extractor_unavailable",
                "Node transcript extractor dependencies are not installed (run npm ci).",
                retryable=False,
                permanent=False,
                category="provider_broken",
            )

    @staticmethod
    def _validate_inputs(video_id: str, strategy: str, language: str) -> str:
        if not _VIDEO_ID_RE.match(video_id):
            raise ExtractionError(
                "invalid_video_id",
                "Invalid YouTube video ID.",
                retryable=False,
                permanent=True,
                category="video_permanent",
            )
        if strategy not in _ALLOWED_STRATEGIES:
            raise ExtractionError(
                "invalid_strategy",
                f"Unsupported extraction strategy: {strategy}.",
                retryable=False,
                permanent=False,
                category="provider_broken",
            )
        norm_lang = (language or "en").strip().lower()
        if not _LANGUAGE_RE.match(norm_lang):
            raise ExtractionError(
                "invalid_language",
                f"Invalid language code: {language}.",
                retryable=False,
                permanent=False,
                category="provider_broken",
            )
        return norm_lang

    async def _read_stdout_limited(self, stream: asyncio.StreamReader) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await stream.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > self._max_stdout_bytes:
                raise ExtractionError(
                    "malformed_response",
                    f"Node extractor output exceeded {self._max_stdout_bytes} byte limit.",
                    retryable=False,
                    permanent=False,
                    category="provider_broken",
                )
            chunks.append(chunk)
        return b"".join(chunks)

    async def _read_stderr_limited(self, stream: asyncio.StreamReader) -> str:
        data = await stream.read(4096)
        return data.decode("utf-8", errors="replace")[:_MAX_STDERR_LOG_CHARS]

    async def _terminate_proc(self, proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=5.0)

    def _run_subprocess_sync(
        self,
        *,
        node_bin: str,
        payload_bytes: bytes,
        timeout_seconds: float,
    ) -> tuple[bytes, bytes, int]:
        """Bounded fallback for event loops without async subprocess support (Windows Selector)."""
        proc = subprocess.Popen(
            [node_bin, "--max-old-space-size=256", str(self._script_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(self._extractor_dir),
            env=_build_minimal_env(),
        )
        timed_out = threading.Event()

        def _kill_on_timeout() -> None:
            timed_out.set()
            with contextlib.suppress(Exception):
                proc.kill()

        timer = threading.Timer(timeout_seconds, _kill_on_timeout)
        timer.daemon = True
        timer.start()

        stderr_chunks: list[bytes] = []

        def _drain_stderr() -> None:
            if proc.stderr is None:
                return
            remaining = 4096
            with contextlib.suppress(Exception):
                while True:
                    chunk = proc.stderr.read(_READ_CHUNK_BYTES)
                    if not chunk:
                        break
                    if remaining > 0:
                        take = chunk[:remaining]
                        stderr_chunks.append(take)
                        remaining -= len(take)

        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stderr_thread.start()

        chunks: list[bytes] = []
        total = 0
        try:
            if proc.stdin is not None:
                with contextlib.suppress(BrokenPipeError, OSError):
                    proc.stdin.write(payload_bytes)
                    proc.stdin.flush()
                with contextlib.suppress(Exception):
                    proc.stdin.close()

            if proc.stdout is not None:
                limit = self._max_stdout_bytes + 1
                while True:
                    to_read = min(_READ_CHUNK_BYTES, max(1, limit - total))
                    chunk = proc.stdout.read(to_read)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self._max_stdout_bytes:
                        timer.cancel()
                        with contextlib.suppress(Exception):
                            proc.kill()
                        with contextlib.suppress(Exception):
                            proc.wait(timeout=5.0)
                        raise ExtractionError(
                            "malformed_response",
                            f"Node extractor output exceeded {self._max_stdout_bytes} byte limit.",
                            retryable=False,
                            permanent=False,
                            category="provider_broken",
                        )
                    chunks.append(chunk)

            returncode = proc.wait(timeout=max(1.0, timeout_seconds))
        except subprocess.TimeoutExpired:
            with contextlib.suppress(Exception):
                proc.kill()
            with contextlib.suppress(Exception):
                proc.wait(timeout=5.0)
            raise
        finally:
            timer.cancel()
            with contextlib.suppress(Exception):
                if proc.stdout is not None:
                    proc.stdout.close()
            with contextlib.suppress(Exception):
                if proc.stderr is not None:
                    proc.stderr.close()
            stderr_thread.join(timeout=1.0)

        if timed_out.is_set():
            raise subprocess.TimeoutExpired(
                cmd=[node_bin, str(self._script_path)],
                timeout=timeout_seconds,
            )

        return b"".join(chunks), b"".join(stderr_chunks)[:4096], returncode

    async def _run_raw(
        self,
        *,
        payload: dict[str, Any],
        log_target: str,
        strategy: str,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Execute extractor subprocess via stdin JSON and return decoded JSON envelope."""
        effective_timeout = (
            min(max(1.0, float(timeout_seconds)), self._timeout_seconds)
            if timeout_seconds is not None
            else self._timeout_seconds
        )
        node_bin = self._resolve_node_executable()
        self._validate_runtime_files()
        payload_bytes = json.dumps(payload).encode("utf-8")

        async with self._get_semaphore():
            returncode: int | None
            try:
                proc = await asyncio.create_subprocess_exec(
                    node_bin,
                    "--max-old-space-size=256",
                    str(self._script_path),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(self._extractor_dir),
                    env=_build_minimal_env(),
                )
            except NotImplementedError:
                try:
                    stdout_bytes, stderr_bytes, returncode = await asyncio.to_thread(
                        self._run_subprocess_sync,
                        node_bin=node_bin,
                        payload_bytes=payload_bytes,
                        timeout_seconds=effective_timeout,
                    )
                except subprocess.TimeoutExpired as exc:
                    logger.warning(
                        "Node extractor timed out (%s, strategy=%s, timeout=%.1fs)",
                        log_target,
                        strategy,
                        effective_timeout,
                    )
                    raise ExtractionError(
                        "timeout",
                        f"Node extractor timed out after {effective_timeout:.0f}s.",
                        retryable=True,
                        permanent=False,
                        category="transient",
                    ) from exc
                except ExtractionError:
                    raise
                except FileNotFoundError as exc:
                    raise ExtractionError(
                        "extractor_unavailable",
                        f"Failed to launch Node.js executable '{self._node_binary}'.",
                        retryable=False,
                        permanent=False,
                        category="provider_broken",
                    ) from exc
                except OSError as exc:
                    raise ExtractionError(
                        "extractor_unavailable",
                        f"Could not start Node extractor subprocess: {exc}",
                        retryable=False,
                        permanent=False,
                        category="provider_broken",
                    ) from exc
                except Exception as exc:
                    raise ExtractionError(
                        "provider_crash",
                        f"Node extractor subprocess failed unexpectedly: {type(exc).__name__}",
                        retryable=False,
                        permanent=False,
                        category="provider_broken",
                    ) from exc
                stderr_text = stderr_bytes.decode("utf-8", errors="replace")[:_MAX_STDERR_LOG_CHARS]
            except FileNotFoundError as exc:
                raise ExtractionError(
                    "extractor_unavailable",
                    f"Failed to launch Node.js executable '{self._node_binary}'.",
                    retryable=False,
                    permanent=False,
                    category="provider_broken",
                ) from exc
            except OSError as exc:
                raise ExtractionError(
                    "extractor_unavailable",
                    f"Could not start Node extractor subprocess: {exc}",
                    retryable=False,
                    permanent=False,
                    category="provider_broken",
                ) from exc
            else:
                assert proc.stdin is not None
                assert proc.stdout is not None
                assert proc.stderr is not None
                stderr_text = ""
                try:
                    proc.stdin.write(payload_bytes)
                    await proc.stdin.drain()
                    proc.stdin.close()

                    stdout_bytes, stderr_text, _ = await asyncio.wait_for(
                        asyncio.gather(
                            self._read_stdout_limited(proc.stdout),
                            self._read_stderr_limited(proc.stderr),
                            proc.wait(),
                        ),
                        timeout=effective_timeout,
                    )
                except TimeoutError as exc:
                    await self._terminate_proc(proc)
                    logger.warning(
                        "Node extractor timed out (%s, strategy=%s, timeout=%.1fs)",
                        log_target,
                        strategy,
                        effective_timeout,
                    )
                    raise ExtractionError(
                        "timeout",
                        f"Node extractor timed out after {effective_timeout:.0f}s.",
                        retryable=True,
                        permanent=False,
                        category="transient",
                    ) from exc
                except ExtractionError:
                    await self._terminate_proc(proc)
                    raise
                except Exception as exc:
                    await self._terminate_proc(proc)
                    raise ExtractionError(
                        "provider_crash",
                        f"Node extractor subprocess failed unexpectedly: {type(exc).__name__}",
                        retryable=False,
                        permanent=False,
                        category="provider_broken",
                    ) from exc
                returncode = proc.returncode

        if stderr_text.strip():
            safe_stderr = sanitize_secret_text(stderr_text.strip(), ())
            logger.warning(
                "Node extractor stderr (%s, strategy=%s): %s",
                log_target,
                strategy,
                safe_stderr[:_MAX_STDERR_LOG_CHARS],
            )

        raw_line = stdout_bytes.decode("utf-8", errors="replace").strip()
        if not raw_line:
            raise ExtractionError(
                "provider_crash" if returncode else "malformed_response",
                "Node extractor returned empty output.",
                retryable=False,
                permanent=False,
                category="provider_broken",
            )

        json_candidate = raw_line.splitlines()[-1].strip()
        try:
            decoded = json.loads(json_candidate)
        except json.JSONDecodeError as exc:
            raise ExtractionError(
                "malformed_response",
                f"Node extractor returned invalid JSON schema: {type(exc).__name__}",
                retryable=False,
                permanent=False,
                category="provider_broken",
            ) from exc
        if not isinstance(decoded, dict):
            raise ExtractionError(
                "malformed_response",
                "Node extractor returned non-object JSON payload.",
                retryable=False,
                permanent=False,
                category="provider_broken",
            )
        return decoded

    async def run(
        self,
        *,
        video_id: str,
        strategy: NodeStrategy,
        language: str = "en",
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Execute extractor subprocess via stdin JSON and return validated data dict."""
        norm_lang = self._validate_inputs(video_id, strategy, language)
        decoded = await self._run_raw(
            payload={"video_id": video_id, "strategy": strategy, "language": norm_lang},
            log_target=f"video={video_id}",
            strategy=strategy,
            timeout_seconds=timeout_seconds,
        )
        try:
            envelope = _ExtractorEnvelope.model_validate(decoded)
        except ValidationError as exc:
            raise ExtractionError(
                "malformed_response",
                f"Node extractor returned invalid JSON schema: {type(exc).__name__}",
                retryable=False,
                permanent=False,
                category="provider_broken",
            ) from exc

        if not envelope.ok:
            err = envelope.error or _ErrorData(code="provider_crash", message="Unknown error")
            safe_code = err.code if err.code in KNOWN_ERROR_CODES else "provider_unavailable"
            raise ExtractionError(
                safe_code,
                err.message,
                retryable=err.retryable if safe_code == err.code else False,
            )

        if envelope.data is None:
            raise ExtractionError(
                "malformed_response",
                "Node extractor returned ok=true without data payload.",
                retryable=False,
                permanent=False,
                category="provider_broken",
            )

        return envelope.data.model_dump()

    async def run_playlist(
        self,
        *,
        playlist_id: str,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Fetch public playlist metadata and items via youtubei.js subprocess."""
        cleaned = (playlist_id or "").strip()
        if not _PLAYLIST_ID_RE.match(cleaned):
            raise ExtractionError(
                "invalid_playlist_id",
                "playlist_id must be a valid YouTube playlist identifier.",
                retryable=False,
                permanent=True,
                category="video_permanent",
            )
        decoded = await self._run_raw(
            payload={"playlist_id": cleaned, "strategy": "youtubei_playlist"},
            log_target=f"playlist={cleaned}",
            strategy="youtubei_playlist",
            timeout_seconds=timeout_seconds,
        )
        try:
            envelope = _PlaylistEnvelope.model_validate(decoded)
        except ValidationError as exc:
            raise ExtractionError(
                "malformed_response",
                f"Node extractor returned invalid playlist schema: {type(exc).__name__}",
                retryable=False,
                permanent=False,
                category="provider_broken",
            ) from exc

        if not envelope.ok:
            err = envelope.error or _ErrorData(code="provider_crash", message="Unknown error")
            safe_code = err.code if err.code in KNOWN_ERROR_CODES else "provider_unavailable"
            raise ExtractionError(
                safe_code,
                err.message,
                retryable=err.retryable if safe_code == err.code else False,
            )

        if envelope.data is None:
            raise ExtractionError(
                "malformed_response",
                "Node extractor returned ok=true without playlist data payload.",
                retryable=False,
                permanent=False,
                category="provider_broken",
            )

        return envelope.data.model_dump()
