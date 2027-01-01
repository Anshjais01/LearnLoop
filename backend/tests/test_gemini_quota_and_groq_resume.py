"""Comprehensive tests for Gemini quota classification, Valkey cooldowns, exact-point Groq
fallback, durable checkpoints, context preservation, and concurrent worker safety.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import TypeVar
from uuid import UUID, uuid4

import pytest
from app.core.db import Base, create_db_engine, get_sessionmaker
from app.models.auth import User
from app.models.course import Course, CourseVideo, Transcript, Video
from app.models.curriculum import Lesson, Topic
from app.models.enums import CourseSourceType, CourseStatus, JobStage, JobStatus, TranscriptSource
from app.models.learning import Note, Quiz
from app.models.schedule import ProcessingJob
from app.providers.base import BaseBYOKLLMProvider, ModelInfo, ProviderValidationResult
from app.providers.factory import FallbackBYOKLLMProvider
from app.services.llm.gemini import GeminiLLMProvider, _classify_429_quota, _map_gemini_error
from app.services.llm.provider import LLMError, LLMProviderError, LLMResult, TokenUsage
from app.services.pipeline.runner import PipelineRunner
from app.services.pipeline.types import (
    ChunkOutline,
    LessonNote,
    NoteKeyTerm,
    PipelineCheckpoint,
    QuizDraft,
    QuizQuestionCandidate,
    RawSubtopic,
    RawTopic,
    ReconciledOutline,
)
from app.services.transcripts.provider import (
    TranscriptData,
    TranscriptSegment,
    compute_transcript_hash,
)
from app.workers.job_worker import run_job
from google.genai import errors as genai_errors
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

T = TypeVar("T", bound=BaseModel)


class _FakeCooldownCoordinator:
    def __init__(self) -> None:
        self.cooldowns: dict[str, tuple[str, int]] = {}
        self.locks: dict[str, str] = {}

    async def is_llm_in_cooldown(self, scope_key: str) -> tuple[bool, str | None]:
        entry = self.cooldowns.get(scope_key)
        if entry is None:
            return False, None
        return True, entry[0]

    async def set_llm_cooldown(self, scope_key: str, *, reason: str, ttl_seconds: int) -> None:
        self.cooldowns[scope_key] = (reason, ttl_seconds)

    async def clear_llm_cooldown(self, scope_key: str) -> None:
        self.cooldowns.pop(scope_key, None)

    async def acquire_job_lock(
        self, job_id: str, ttl_seconds: int = 300
    ) -> tuple[bool, str | None]:
        if job_id in self.locks:
            return False, None
        token = f"tok-{uuid4().hex[:8]}"
        self.locks[job_id] = token
        return True, token

    async def release_job_lock(self, job_id: str, token: str | None) -> None:
        if token and self.locks.get(job_id) == token:
            self.locks.pop(job_id, None)


def _make_transcript(topic_count: int = 4) -> TranscriptData:
    segs: list[TranscriptSegment] = []
    idx = 0
    for t in range(topic_count):
        base = float(t * 100)
        for s in range(3):
            segs.append(
                TranscriptSegment(
                    index=idx,
                    text=f"topic {t + 1} concept {s} explains key term alpha{t}",
                    start_seconds=base + s * 30.0,
                    end_seconds=base + (s + 1) * 30.0,
                )
            )
            idx += 1
    full = " ".join(s.text for s in segs)
    return TranscriptData(
        segments=segs,
        full_text=full,
        has_timestamps=True,
        language="en",
        source="uploaded",
        transcript_hash=compute_transcript_hash(full),
        duration_seconds=float(topic_count * 100),
    )


def _build_outline(topic_count: int = 4) -> ReconciledOutline:
    return ReconciledOutline(
        course_summary="Comprehensive ML fundamentals course.",
        topics=[
            RawTopic(
                title=f"Topic {t + 1}",
                summary=f"Summary of topic {t + 1}",
                start_seconds=float(t * 100),
                end_seconds=float((t + 1) * 100),
                subtopics=[
                    RawSubtopic(
                        title=f"Lesson {t + 1}.1",
                        start_seconds=float(t * 100),
                        end_seconds=float(t * 100 + 50),
                    ),
                    RawSubtopic(
                        title=f"Lesson {t + 1}.2",
                        start_seconds=float(t * 100 + 50),
                        end_seconds=float((t + 1) * 100),
                    ),
                ],
            )
            for t in range(topic_count)
        ],
    )


def _structured_response[T: BaseModel](schema: type[T], prompt: str, topic_count: int = 4) -> T:
    if schema is ChunkOutline:
        val: BaseModel = ChunkOutline(chunk_index=0, topics=_build_outline(topic_count).topics)
    elif schema is ReconciledOutline:
        val = _build_outline(topic_count)
    elif schema is LessonNote:
        title = "Note"
        for t in range(topic_count):
            if f"Topic {t + 1}" in prompt:
                title = f"Notes for Topic {t + 1}"
                if "Current lesson topic: Topic " in prompt:
                    marker = prompt.split("Current lesson topic: ", 1)[1].splitlines()[0].strip()
                    title = f"Notes for {marker}"
                break
        val = LessonNote(
            title=title,
            summary="Grounded notes.",
            key_points=["Point A"],
            key_terms=[NoteKeyTerm(term="Term", definition="Def", timestamp_seconds=5.0)],
            recap="Recap.",
        )
    elif schema is QuizDraft:
        quote = "topic 1 concept 0 explains key term alpha0"
        ts = 0.0
        for t in range(topic_count):
            if f"Lesson topic: Topic {t + 1}" in prompt:
                quote = f"topic {t + 1} concept 0 explains key term alpha{t}"
                ts = float(t * 100)
                break
        val = QuizDraft(
            questions=[
                QuizQuestionCandidate(
                    question="What is explained?",
                    options=["Key term", "Nothing"],
                    correct_index=0,
                    explanation="Directly stated.",
                    evidence_quote=quote,
                    evidence_timestamp=ts,
                )
            ]
        )
    else:
        raise AssertionError(f"Unexpected schema {schema}")
    return schema.model_validate(val.model_dump())


class _ScriptedBYOKLLM(BaseBYOKLLMProvider):
    def __init__(
        self,
        slug: str,
        model: str,
        *,
        fail_on_call: dict[int, LLMError] | None = None,
        always_fail: LLMError | None = None,
        topic_count: int = 4,
    ) -> None:
        self.provider_slug = slug
        self._model = model
        self._fail_on_call = fail_on_call or {}
        self._always_fail = always_fail
        self._topic_count = topic_count
        self.calls: int = 0
        self.prompts: list[str] = []
        self.schemas: list[str] = []

    @property
    def model_name(self) -> str:
        return self._model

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
        self.calls += 1
        self.prompts.append(prompt)
        if self._always_fail is not None:
            raise self._always_fail
        if self.calls in self._fail_on_call:
            raise self._fail_on_call[self.calls]
        return LLMResult(value=f"ok-from-{self.provider_slug}", model=self._model)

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
        self.prompts.append(prompt)
        self.schemas.append(schema.__name__)
        if self._always_fail is not None:
            raise self._always_fail
        if self.calls in self._fail_on_call:
            raise self._fail_on_call[self.calls]
        return LLMResult(
            value=_structured_response(schema, prompt, self._topic_count),
            model=self._model,
            usage=TokenUsage(input_tokens=10, output_tokens=5),
        )

    async def stream_text(
        self,
        prompt: str,
        system: str | None = None,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        yield "delta"


def _seed_transcript_job(
    tmp_path: Path,
    topic_count: int = 4,
) -> tuple[sessionmaker[Session], UUID, UUID, UUID, TranscriptData]:
    db_file = tmp_path / f"resume_{uuid4().hex[:6]}.db"
    engine = create_db_engine(f"sqlite+pysqlite:///{db_file}")
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(engine)
    tx = _make_transcript(topic_count)
    with factory() as db:
        user = User(email="resume@example.com", password_hash="x", display_name="Resume")
        db.add(user)
        db.flush()
        video = Video(
            user_id=user.id,
            youtube_video_id="aircAruvnKk",
            source_url="https://www.youtube.com/watch?v=aircAruvnKk",
            title="ML Fundamentals",
            duration_seconds=topic_count * 100,
        )
        db.add(video)
        db.flush()
        db.add(
            Transcript(
                user_id=user.id,
                video_id=video.id,
                source=TranscriptSource.UPLOAD_SRT,
                language="en",
                has_timestamps=True,
                content_hash=tx.transcript_hash,
                raw_text=tx.full_text,
                segments=[
                    {
                        "index": s.index,
                        "text": s.text,
                        "start_seconds": s.start_seconds,
                        "end_seconds": s.end_seconds,
                    }
                    for s in tx.segments
                ],
                word_count=len(tx.full_text.split()),
            )
        )
        course = Course(
            user_id=user.id,
            source_type=CourseSourceType.VIDEO,
            source_url=video.source_url,
            title="ML Fundamentals",
            status=CourseStatus.PENDING,
            total_duration_seconds=topic_count * 100,
            daily_target_minutes=30,
        )
        db.add(course)
        db.flush()
        db.add(CourseVideo(user_id=user.id, course_id=course.id, video_id=video.id, position=0))
        job = ProcessingJob(
            user_id=user.id,
            course_id=course.id,
            stage=JobStage.QUEUED,
            status=JobStatus.QUEUED,
            progress_pct=0,
            message="Queued.",
            checkpoint_data={"daily_target_minutes": 30},
        )
        db.add(job)
        db.commit()
        return factory, user.id, course.id, job.id, tx


def _make_api_error(code: int, status: str, message: str) -> genai_errors.APIError:
    err = genai_errors.APIError(code, {"error": {"status": status, "message": message}})
    return err


def _make_llm_err(code: str, msg: str, *, scope: str | None = None, http_status: int = 429):
    e = LLMProviderError(msg, quota_scope=scope)
    e.code = code
    e.http_status = http_status
    return e


def test_quota_429_classification() -> None:
    """Tests 2, 3, 4: Distinguish RPM, TPM, RPD, and unknown from Gemini 429 messages."""
    c_rpd, s_rpd, ra_rpd = _classify_429_quota(
        "Quota exceeded for metric: GenerateRequestsPerDayPerProjectPerModel-FreeTier, limit: 0"
    )
    assert (c_rpd, s_rpd) == ("llm_daily_quota_exceeded", "rpd")
    assert ra_rpd is None

    c_tpm, s_tpm, ra_tpm = _classify_429_quota(
        "Quota exceeded for tokens per minute (TPM). Please retry in 12s."
    )
    assert (c_tpm, s_tpm, ra_tpm) == ("llm_token_quota_exceeded", "tpm", 12.0)

    c_rpm, s_rpm, ra_rpm = _classify_429_quota(
        "Requests per minute rate limit reached. Please retry in 3.5s."
    )
    assert (c_rpm, s_rpm, ra_rpm) == ("llm_rate_limited", "rpm", 3.5)

    c_unk, s_unk, ra_unk = _classify_429_quota("Resource exhausted. Please retry in 3.5s.")
    assert (c_unk, s_unk, ra_unk) == ("llm_rate_limited", "unknown", 3.5)


def test_structured_quota_conflict_and_conservative_unknown() -> None:
    """Verify structured QuotaFailure/RetryInfo precedence and conservative unknown handling."""
    # 1. Conflicting short retryDelay (13s) + explicit RPD evidence (matches live gemini-4-helium)
    rpd_details = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {
                            "quotaMetric": (
                                "generativelanguage.googleapis.com/"
                                "generate_content_free_tier_requests"
                            ),
                            "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                            "quotaValue": "20",
                        }
                    ],
                },
                {
                    "@type": "type.googleapis.com/google.rpc.RetryInfo",
                    "retryDelay": "13s",
                },
            ],
        }
    }
    err_rpd = genai_errors.APIError(
        429,
        {
            "error": {
                "status": "RESOURCE_EXHAUSTED",
                "message": "Generate content requests per day limit exceeded on Free Tier.",
                "details": rpd_details["error"]["details"],
            }
        },
    )
    mapped_rpd = _map_gemini_error(err_rpd, "secret")
    assert mapped_rpd.code == "llm_daily_quota_exceeded"
    assert mapped_rpd.quota_scope == "rpd"
    assert mapped_rpd.retry_after_seconds == 13.0

    # 2. Structured RPM QuotaFailure
    rpm_err = genai_errors.APIError(
        429,
        {
            "error": {
                "status": "RESOURCE_EXHAUSTED",
                "message": "Quota exceeded",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [
                            {
                                "quotaMetric": "generativelanguage.googleapis.com/requests",
                                "quotaId": "GenerateRequestsPerMinutePerProjectPerModel",
                                "quotaValue": "15",
                            }
                        ],
                    },
                    {
                        "@type": "type.googleapis.com/google.rpc.RetryInfo",
                        "retryDelay": "5s",
                    },
                ],
            }
        },
    )
    mapped_rpm = _map_gemini_error(rpm_err, "secret")
    assert mapped_rpm.code == "llm_rate_limited"
    assert mapped_rpm.quota_scope == "rpm"
    assert mapped_rpm.retry_after_seconds == 5.0

    # 3. Structured TPM QuotaFailure
    tpm_err = genai_errors.APIError(
        429,
        {
            "error": {
                "status": "RESOURCE_EXHAUSTED",
                "message": "Quota exceeded",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [
                            {
                                "quotaMetric": "generativelanguage.googleapis.com/input_tokens",
                                "quotaId": "GenerateContentInputTokensPerModelPerMinute",
                                "quotaValue": "250000",
                            }
                        ],
                    },
                    {
                        "@type": "type.googleapis.com/google.rpc.RetryInfo",
                        "retryDelay": "12s",
                    },
                ],
            }
        },
    )
    mapped_tpm = _map_gemini_error(tpm_err, "secret")
    assert mapped_tpm.code == "llm_token_quota_exceeded"
    assert mapped_tpm.quota_scope == "tpm"
    assert mapped_tpm.retry_after_seconds == 12.0

    # 4. quotaValue == "0" + short retryDelay (4s) -> RPD (0-quota project/model)
    zero_err = genai_errors.APIError(
        429,
        {
            "error": {
                "status": "RESOURCE_EXHAUSTED",
                "message": "Quota exceeded",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [
                            {
                                "quotaMetric": "generativelanguage.googleapis.com/requests",
                                "quotaId": "GenerateContentRequests",
                                "quotaValue": "0",
                            }
                        ],
                    },
                    {
                        "@type": "type.googleapis.com/google.rpc.RetryInfo",
                        "retryDelay": "4s",
                    },
                ],
            }
        },
    )
    mapped_zero = _map_gemini_error(zero_err, "secret")
    assert mapped_zero.code == "llm_daily_quota_exceeded"
    assert mapped_zero.quota_scope == "rpd"
    assert mapped_zero.retry_after_seconds == 4.0

    # 5. Ambiguous 429 without metric or window text -> conservatively unknown (NOT rpd)
    ambiguous_err = genai_errors.APIError(
        429,
        {
            "error": {
                "status": "RESOURCE_EXHAUSTED",
                "message": "You exceeded your current quota, please try again later.",
            }
        },
    )
    mapped_ambig = _map_gemini_error(ambiguous_err, "secret")
    assert mapped_ambig.code == "llm_rate_limited"
    assert mapped_ambig.quota_scope == "unknown"


@pytest.mark.asyncio
async def test_gemini_retry_policies_for_rpm_rpd_401_403_503_timeout() -> None:
    """Tests 1, 2, 3, 5, 6, 7, 8: Verify bounded retries and non-retryable fail-fast."""
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    def _client_returning(outcomes: list[object]):
        calls = {"n": 0}

        async def generate_content(**_kwargs):
            idx = calls["n"]
            calls["n"] += 1
            item = outcomes[idx]
            if isinstance(item, Exception):
                raise item
            return item

        client = SimpleNamespace(
            aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        )
        return client, calls

    ok_resp = SimpleNamespace(text="hello", model_version="gemini-2.5-flash", usage_metadata=None)

    # 1. Success
    c_ok, n_ok = _client_returning([ok_resp])
    p_ok = GeminiLLMProvider(api_key="k", sleep_fn=fake_sleep, client=c_ok)
    assert (await p_ok.generate_text("hi")).value == "hello"
    assert n_ok["n"] == 1

    # 2. Temporary RPM 429 -> retries with retry-after then succeeds
    slept.clear()
    c_rpm, n_rpm = _client_returning(
        [_make_api_error(429, "RESOURCE_EXHAUSTED", "Rate limit, retry in 2s"), ok_resp]
    )
    p_rpm = GeminiLLMProvider(
        api_key="k", max_transient_retries=2, sleep_fn=fake_sleep, client=c_rpm
    )
    assert (await p_rpm.generate_text("hi")).value == "hello"
    assert n_rpm["n"] == 2
    assert len(slept) == 1 and 2.0 <= slept[0] <= 5.0

    # 3. Daily quota exhausted (RPD) -> 0 retries!
    slept.clear()
    c_rpd, n_rpd = _client_returning(
        [_make_api_error(429, "RESOURCE_EXHAUSTED", "GenerateRequestsPerDay limit: 0")]
    )
    p_rpd = GeminiLLMProvider(
        api_key="k", max_transient_retries=2, sleep_fn=fake_sleep, client=c_rpd
    )
    with pytest.raises(LLMProviderError) as exc_rpd:
        await p_rpd.generate_text("hi")
    assert exc_rpd.value.code == "llm_daily_quota_exceeded"
    assert n_rpd["n"] == 1 and slept == []

    # 5 & 6. 401 and 403 -> 0 retries!
    for code, status in ((401, "UNAUTHENTICATED"), (403, "PERMISSION_DENIED")):
        c_auth, n_auth = _client_returning([_make_api_error(code, status, "Denied")])
        p_auth = GeminiLLMProvider(
            api_key="k", max_transient_retries=2, sleep_fn=fake_sleep, client=c_auth
        )
        with pytest.raises(LLMProviderError) as exc_auth:
            await p_auth.generate_text("hi")
        assert exc_auth.value.code == "llm_auth_failed"
        assert n_auth["n"] == 1

    # 7. 500/503 -> bounded retry then fail
    c_503, n_503 = _client_returning(
        [
            _make_api_error(500, "INTERNAL", "Server error"),
            _make_api_error(503, "UNAVAILABLE", "Busy"),
            _make_api_error(503, "UNAVAILABLE", "Busy"),
        ]
    )
    p_503 = GeminiLLMProvider(
        api_key="k",
        max_transient_retries=2,
        retry_base_delay=0.0,
        sleep_fn=fake_sleep,
        client=c_503,
    )
    with pytest.raises(LLMProviderError) as exc_503:
        await p_503.generate_text("hi")
    assert exc_503.value.code == "llm_high_demand"
    assert n_503["n"] == 3  # 1 initial + 2 retries

    # 8. Timeout mapping
    mapped_to = _map_gemini_error(TimeoutError("timed out"), "k")
    assert mapped_to.code == "llm_timeout"


@pytest.mark.asyncio
async def test_gemini_daily_quota_switches_sticky_to_groq_with_cooldown() -> None:
    """Tests 3, 11, 12: RPD sets Valkey cooldown and routes subsequent calls straight to Groq."""
    coord = _FakeCooldownCoordinator()
    gemini = _ScriptedBYOKLLM(
        "gemini",
        "gemini-2.5-flash",
        always_fail=_make_llm_err("llm_daily_quota_exceeded", "Daily quota hit", scope="rpd"),
    )
    groq = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile")
    switches: list[tuple[str, str, str]] = []
    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=groq,
        fallback_enabled=True,
        coordinator=coord,  # type: ignore[arg-type]
        cooldown_scope="u1:gemini:gemini-2.5-flash",
        on_provider_switch=lambda a, b, r: switches.append((a, b, r)),
    )

    r1 = await wrapped.generate_text("Call 1")
    r2 = await wrapped.generate_text("Call 2")
    assert r1.value == "ok-from-groq"
    assert r2.value == "ok-from-groq"
    assert gemini.calls == 1  # NEVER retried after RPD; Call 2 skipped Gemini!
    assert groq.calls == 2
    assert switches == [("gemini", "groq", "llm_daily_quota_exceeded")]
    in_cd, reason = await coord.is_llm_in_cooldown("u1:gemini:gemini-2.5-flash")
    assert in_cd is True and reason == "llm_daily_quota_exceeded"


@pytest.mark.asyncio
async def test_exact_point_fallback_mid_lesson_preserves_context_and_avoids_duplication(
    tmp_path: Path,
) -> None:
    """Tests 9, 10, 11, 12, 13, 18: Gemini finishes Topics 1 & 2, fails on Topic 3 note;
    Groq resumes ONLY from Topic 3 note, preserves context, and creates zero duplicates.
    """
    factory, user_id, course_id, job_id, _tx = _seed_transcript_job(tmp_path, topic_count=4)
    # Calls 1..4 on Gemini: chunk:0 (1), reconcile (2), note:Topic 1 (3), note:Topic 2 (4)
    # Call 5 (note:Topic 3) fails with daily quota -> Groq takes over seamlessly from note:Topic 3!
    gemini = _ScriptedBYOKLLM(
        "gemini",
        "gemini-2.5-flash",
        fail_on_call={
            5: _make_llm_err("llm_daily_quota_exceeded", "RPD exhausted", scope="rpd"),
        },
        topic_count=4,
    )
    groq = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile", topic_count=4)
    coord = _FakeCooldownCoordinator()
    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=groq,
        fallback_enabled=True,
        coordinator=coord,  # type: ignore[arg-type]
        cooldown_scope=f"{user_id}:gemini:gemini-2.5-flash",
    )

    finished = await run_job(
        job_id,
        session_factory=factory,
        llm_factory=lambda: wrapped,
        coordinator=coord,  # type: ignore[arg-type]
    )
    assert finished is not None
    assert finished.status == JobStatus.COMPLETED

    # Verify Groq ONLY handled remaining units (Topic 3 note, Topic 4 note, Quizzes 1..4 = 6 calls)
    assert gemini.calls == 5  # 4 succeeded + 1 RPD failure on Topic 3
    assert groq.calls == 6
    # Verify Groq's first prompt was Topic 3 with course summary and completed lessons context!
    first_groq_prompt = groq.prompts[0]
    assert "Current lesson topic: Topic 3" in first_groq_prompt
    assert "Course summary: Comprehensive ML fundamentals course." in first_groq_prompt
    assert "Topic 1, Topic 2" in first_groq_prompt

    # Verify provider_by_unit tracks exact provider per unit
    cp = PipelineCheckpoint.model_validate(finished.checkpoint_data)
    assert cp.provider_by_unit["chunk:0"] == "gemini"
    assert cp.provider_by_unit["reconcile"] == "gemini"
    assert len(cp.completed_lessons) == 4
    assert len(cp.completed_topics) == 4
    assert cp.pending_units == []
    assert any(v == "gemini" for k, v in cp.provider_by_unit.items() if k.startswith("note:"))
    assert any(v == "groq" for k, v in cp.provider_by_unit.items() if k.startswith("note:"))

    # Verify zero duplicate DB records and course marked READY
    with factory() as db:
        course = db.scalar(select(Course).where(Course.id == course_id))
        assert course is not None and course.status == CourseStatus.READY
        assert len(db.scalars(select(Topic).where(Topic.course_id == course_id)).all()) == 4
        assert len(db.scalars(select(Lesson).where(Lesson.course_id == course_id)).all()) == 4
        assert len(db.scalars(select(Note).where(Note.course_id == course_id)).all()) == 4
        assert len(db.scalars(select(Quiz).where(Quiz.course_id == course_id)).all()) == 4


def _seed_video_only_job(
    tmp_path: Path, name: str
) -> tuple[sessionmaker[Session], UUID, UUID, UUID, UUID]:
    db_file = tmp_path / f"{name}.db"
    engine = create_db_engine(f"sqlite+pysqlite:///{db_file}")
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(engine)
    with factory() as db:
        user = User(email=f"{name}@example.com", password_hash="x", display_name=name)
        db.add(user)
        db.flush()
        video = Video(
            user_id=user.id,
            youtube_video_id="aircAruvnKk",
            source_url="https://www.youtube.com/watch?v=aircAruvnKk",
            title="ML Lecture",
            duration_seconds=400,
        )
        db.add(video)
        db.flush()
        course = Course(
            user_id=user.id,
            source_type=CourseSourceType.VIDEO,
            source_url=video.source_url,
            title="ML Lecture",
            status=CourseStatus.PROCESSING,
            total_duration_seconds=400,
            daily_target_minutes=30,
        )
        db.add(course)
        db.flush()
        db.add(CourseVideo(user_id=user.id, course_id=course.id, video_id=video.id, position=0))
        job = ProcessingJob(
            user_id=user.id,
            course_id=course.id,
            stage=JobStage.QUEUED,
            status=JobStatus.RUNNING,
            progress_pct=0,
            message="Running.",
            checkpoint_data={},
        )
        db.add(job)
        db.commit()
        return factory, user.id, course.id, job.id, video.id


@pytest.mark.asyncio
async def test_video_mode_gemini_direct_video_succeeds_without_fallback(tmp_path: Path) -> None:
    """When Gemini direct-video succeeds, Groq is never invoked and fallback_count stays 0."""
    from app.repositories.byok import AIUsageLogRepository
    from app.services.byok.service import record_usage_log
    from app.services.transcripts.extraction import ExtractionError
    from app.workers.video_mode import run_gemini_video_course

    factory, user_id, course_id, job_id, video_id = _seed_video_only_job(tmp_path, "dv_ok")

    def _recorder(provider_slug, model_name, op_name, usage, status, used_fallback, error_code):
        record_usage_log(
            factory,
            user_id=user_id,
            job_id=job_id,
            provider=provider_slug,
            model=model_name,
            operation=op_name,
            usage=usage,
            status=status,
            used_fallback=used_fallback,
            error_code=error_code,
        )

    class _WorkingVideoGemini(_ScriptedBYOKLLM):
        async def generate_structured_from_video(
            self, schema: type[T], video_url: str, prompt: str, *args: object, **kwargs: object
        ) -> LLMResult[T]:
            return await self.generate_structured(schema, prompt)

    class _NoTranscriptExtractor:
        async def get_transcript(self, *_args: object, **_kwargs: object) -> object:
            raise ExtractionError("captions_unavailable", "No captions")

    gemini = _WorkingVideoGemini("gemini", "gemini-2.5-flash", topic_count=2)
    groq = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile", topic_count=2)
    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=groq,
        fallback_enabled=True,
        usage_recorder=_recorder,
        coordinator=_FakeCooldownCoordinator(),  # type: ignore[arg-type]
        cooldown_scope=f"{user_id}:gemini:gemini-2.5-flash",
    )

    results = await run_gemini_video_course(
        factory=factory,
        job_id=job_id,
        user_id=user_id,
        course_id=course_id,
        video_ids=[video_id],
        initial_checkpoint={},
        daily_target_minutes=30,
        study_weekdays=None,
        llm=wrapped,  # type: ignore[arg-type]
        transcript_extractor=_NoTranscriptExtractor(),  # type: ignore[arg-type]
    )
    assert len(results) == 1
    assert results[0][1].analysis_mode == "gemini_video"
    assert groq.calls == 0
    with factory() as db:
        summary = {r["provider"]: r for r in AIUsageLogRepository(db).summarize_for_user(user_id)}
    assert set(summary.keys()) == {"gemini"}
    assert summary["gemini"]["fallback_count"] == 0


@pytest.mark.asyncio
async def test_video_mode_gemini_fails_without_transcript_fails_clearly(tmp_path: Path) -> None:
    """When direct-video hits RPD with no transcript available, fail clearly without Groq stub."""
    from app.repositories.byok import AIUsageLogRepository
    from app.services.byok.service import record_usage_log
    from app.services.transcripts.extraction import ExtractionError
    from app.workers.video_mode import run_gemini_video_course

    factory, user_id, course_id, job_id, video_id = _seed_video_only_job(tmp_path, "dv_fail")

    def _recorder(provider_slug, model_name, op_name, usage, status, used_fallback, error_code):
        record_usage_log(
            factory,
            user_id=user_id,
            job_id=job_id,
            provider=provider_slug,
            model=model_name,
            operation=op_name,
            usage=usage,
            status=status,
            used_fallback=used_fallback,
            error_code=error_code,
        )

    class _QuotaVideoGemini(_ScriptedBYOKLLM):
        async def generate_structured_from_video(self, *_args: object, **_kwargs: object):
            self.calls += 1
            raise _make_llm_err("llm_daily_quota_exceeded", "RPD hit", scope="rpd")

    class _NoTranscriptExtractor:
        async def get_transcript(self, *_args: object, **_kwargs: object) -> object:
            raise ExtractionError("captions_unavailable", "No captions")

    gemini = _QuotaVideoGemini("gemini", "gemini-4-helium", topic_count=2)
    groq = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile", topic_count=2)
    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=groq,
        fallback_enabled=True,
        usage_recorder=_recorder,
        coordinator=_FakeCooldownCoordinator(),  # type: ignore[arg-type]
        cooldown_scope=f"{user_id}:gemini:gemini-4-helium",
    )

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
            llm=wrapped,  # type: ignore[arg-type]
            transcript_extractor=_NoTranscriptExtractor(),  # type: ignore[arg-type]
        )
    assert exc_info.value.code == "llm_daily_quota_exceeded"
    assert groq.calls == 0
    with factory() as db:
        summary = {r["provider"]: r for r in AIUsageLogRepository(db).summarize_for_user(user_id)}
    assert set(summary.keys()) == {"gemini"}
    assert summary["gemini"]["fallback_count"] == 0


@pytest.mark.asyncio
async def test_usage_summary_records_successful_and_failed_fallbacks(tmp_path: Path) -> None:
    """Verify ai_usage_logs & summarize_for_user count both successful and failed fallbacks."""
    from app.repositories.byok import AIUsageLogRepository
    from app.services.byok.service import record_usage_log

    factory, user_id, _course_id, job_id, _tx = _seed_transcript_job(tmp_path, topic_count=2)

    def _recorder(provider_slug, model_name, op_name, usage, status, used_fallback, error_code):
        record_usage_log(
            factory,
            user_id=user_id,
            job_id=job_id,
            provider=provider_slug,
            model=model_name,
            operation=op_name,
            usage=usage,
            status=status,
            used_fallback=used_fallback,
            error_code=error_code,
        )

    # 1. Gemini RPD failure -> Groq succeeds (used_fallback=True)
    w_ok = FallbackBYOKLLMProvider(
        _ScriptedBYOKLLM(
            "gemini",
            "gemini-4-helium",
            always_fail=_make_llm_err("llm_daily_quota_exceeded", "RPD hit", scope="rpd"),
        ),
        backup=_ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile"),
        fallback_enabled=True,
        usage_recorder=_recorder,
    )
    res = await w_ok.generate_structured(ReconciledOutline, "Outline")
    assert res.value.topics

    # 2. Gemini RPD failure -> Groq ALSO fails (both logged; backup has used_fallback=True)
    w_fail = FallbackBYOKLLMProvider(
        _ScriptedBYOKLLM(
            "gemini",
            "gemini-4-helium",
            always_fail=_make_llm_err("llm_daily_quota_exceeded", "RPD hit", scope="rpd"),
        ),
        backup=_ScriptedBYOKLLM(
            "groq",
            "llama-3.3-70b-versatile",
            always_fail=_make_llm_err("llm_high_demand", "Groq down", http_status=503),
        ),
        fallback_enabled=True,
        usage_recorder=_recorder,
    )
    with pytest.raises(LLMError) as exc:
        await w_fail.generate_structured(ReconciledOutline, "Outline")
    assert exc.value.code == "llm_high_demand"

    with factory() as db:
        repo = AIUsageLogRepository(db)
        summary = {r["provider"]: r for r in repo.summarize_for_user(user_id)}
        recent = repo.list_recent(user_id, limit=10)

    assert len(recent) == 4
    assert summary["gemini"]["model"] == "gemini-4-helium"
    assert summary["gemini"]["request_count"] == 2
    assert summary["gemini"]["fallback_count"] == 0
    assert summary["groq"]["model"] == "llama-3.3-70b-versatile"
    assert summary["groq"]["request_count"] == 2
    assert summary["groq"]["fallback_count"] == 2
    assert summary["groq"]["input_tokens"] == 10
    assert summary["groq"]["output_tokens"] == 5


@pytest.mark.asyncio
async def test_video_mode_quota_failure_falls_back_to_deferred_partial_transcript_on_backup(
    tmp_path: Path,
) -> None:
    """Video quota failure sets cooldown and routes deferred partial transcript to Groq."""
    from app.models.enums import CourseSourceType, CourseStatus, JobStage, JobStatus
    from app.repositories.byok import AIUsageLogRepository
    from app.services.byok.service import record_usage_log
    from app.services.transcripts.extraction import ExtractedSegment, ExtractedVideo
    from app.services.transcripts.extraction.models import TranscriptQuality
    from app.workers.video_mode import run_gemini_video_course

    db_file = tmp_path / "video_partial_fb.db"
    engine = create_db_engine(f"sqlite+pysqlite:///{db_file}")
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(engine)
    with factory() as db:
        user = User(email="vfb@example.com", password_hash="x", display_name="VFB")
        db.add(user)
        db.flush()
        video = Video(
            user_id=user.id,
            youtube_video_id="aircAruvnKk",
            source_url="https://www.youtube.com/watch?v=aircAruvnKk",
            title="ML Lecture",
            duration_seconds=400,
        )
        db.add(video)
        db.flush()
        course = Course(
            user_id=user.id,
            source_type=CourseSourceType.VIDEO,
            source_url=video.source_url,
            title="ML Lecture",
            status=CourseStatus.PROCESSING,
            total_duration_seconds=400,
            daily_target_minutes=30,
        )
        db.add(course)
        db.flush()
        db.add(CourseVideo(user_id=user.id, course_id=course.id, video_id=video.id, position=0))
        job = ProcessingJob(
            user_id=user.id,
            course_id=course.id,
            stage=JobStage.QUEUED,
            status=JobStatus.RUNNING,
            progress_pct=0,
            message="Running.",
            checkpoint_data={},
        )
        db.add(job)
        db.commit()
        user_id, course_id, job_id, video_id = user.id, course.id, job.id, video.id

    def _recorder(provider_slug, model_name, op_name, usage, status, used_fallback, error_code):
        record_usage_log(
            factory,
            user_id=user_id,
            job_id=job_id,
            provider=provider_slug,
            model=model_name,
            operation=op_name,
            usage=usage,
            status=status,
            used_fallback=used_fallback,
            error_code=error_code,
        )

    class _VideoGemini(_ScriptedBYOKLLM):
        async def generate_structured_from_video(self, *_args, **_kwargs):
            self.calls += 1
            raise _make_llm_err("llm_daily_quota_exceeded", "RPD hit", scope="rpd")

    coord = _FakeCooldownCoordinator()
    gemini = _VideoGemini("gemini", "gemini-4-helium")
    groq = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile", topic_count=4)
    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=groq,
        fallback_enabled=True,
        usage_recorder=_recorder,
        coordinator=coord,  # type: ignore[arg-type]
        cooldown_scope=f"{user_id}:gemini:gemini-4-helium",
    )

    tx = _make_transcript(topic_count=4)
    extracted = ExtractedVideo(
        video_id="aircAruvnKk",
        title="ML Lecture",
        author="ML Channel",
        thumbnail_url=None,
        duration_seconds=400,
        transcript_text=tx.full_text,
        transcript_segments=[
            ExtractedSegment(
                text=s.text,
                start_time=s.start_seconds or 0.0,
                duration=(s.end_seconds or 0.0) - (s.start_seconds or 0.0),
            )
            for s in tx.segments
        ],
        chapters=[],
        extraction_provider="youtubei_js",
        language="en",
        transcript_available=True,
        quality=TranscriptQuality(
            classification="incomplete",
            word_count=40,
            segment_count=len(tx.segments),
            valid_timestamp_ratio=1.0,
            duplicate_ratio=0.0,
            reasons=["low_cov"],
        ),
    )

    class _FakeExtractor:
        async def get_transcript(self, *_args, **_kwargs):
            return extracted

    results = await run_gemini_video_course(
        factory=factory,
        job_id=job_id,
        user_id=user_id,
        course_id=course_id,
        video_ids=[video_id],
        initial_checkpoint={},
        daily_target_minutes=30,
        study_weekdays=None,
        llm=wrapped,  # type: ignore[arg-type]
        transcript_extractor=_FakeExtractor(),  # type: ignore[arg-type]
    )
    assert len(results) == 1
    assert results[0][1].analysis_mode == "transcript_fallback"
    in_cd, reason = await coord.is_llm_in_cooldown(f"{user_id}:gemini:gemini-4-helium")
    assert in_cd is True and reason == "llm_daily_quota_exceeded"
    with factory() as db:
        summary = {r["provider"]: r for r in AIUsageLogRepository(db).summarize_for_user(user_id)}
    assert summary["gemini"]["fallback_count"] == 0
    assert summary["groq"]["fallback_count"] > 0
    engine.dispose()


@pytest.mark.asyncio
async def test_missing_groq_preserves_checkpoint_then_worker_restart_resumes(
    tmp_path: Path,
) -> None:
    """Tests 14, 15, 16: Fail without backup preserves checkpoint; restart with Groq resumes."""
    factory, _user_id, _course_id, job_id, _tx = _seed_transcript_job(tmp_path, topic_count=4)
    # First attempt: Gemini only (no Groq), fails on Topic 3 note (call 5)
    gemini_only = FallbackBYOKLLMProvider(
        _ScriptedBYOKLLM(
            "gemini",
            "gemini-2.5-flash",
            fail_on_call={
                5: _make_llm_err("llm_daily_quota_exceeded", "RPD exhausted", scope="rpd")
            },
            topic_count=4,
        ),
        backup=None,
        fallback_enabled=True,
    )
    failed = await run_job(
        job_id,
        session_factory=factory,
        llm_factory=lambda: gemini_only,
        coordinator=_FakeCooldownCoordinator(),  # type: ignore[arg-type]
    )
    assert failed is not None
    assert failed.status == JobStatus.FAILED
    assert failed.error_code == "llm_daily_quota_exceeded"
    assert failed.error_detail is not None
    assert "Settings -> API Providers" in failed.error_detail
    # Checkpoint durably saved Topics 1 & 2 notes!
    saved_cp = PipelineCheckpoint.model_validate(failed.checkpoint_data)
    assert len(saved_cp.notes_by_topic) == 2
    assert saved_cp.last_failure_reason == "llm_daily_quota_exceeded"

    # Re-queue job (simulating user adding Groq and clicking Retry / worker restart)
    with factory() as db:
        j = db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
        assert j is not None
        j.status = JobStatus.QUEUED
        db.commit()

    groq_resume = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile", topic_count=4)
    resumed = await run_job(
        job_id,
        session_factory=factory,
        llm_factory=lambda: groq_resume,
        coordinator=_FakeCooldownCoordinator(),  # type: ignore[arg-type]
    )
    assert resumed is not None
    assert resumed.status == JobStatus.COMPLETED
    # Groq ONLY ran Topic 3 note, Topic 4 note, and Quizzes 1..4 (6 calls, NO regeneration!)
    assert groq_resume.calls == 6
    assert "Current lesson topic: Topic 3" in groq_resume.prompts[0]


@pytest.mark.asyncio
async def test_both_providers_failing_preserves_checkpoint_cleanly(tmp_path: Path) -> None:
    """Test 15: Both Gemini and Groq fail -> job marked FAILED with checkpoint preserved."""
    factory, _user_id, _course_id, job_id, _tx = _seed_transcript_job(tmp_path, topic_count=2)
    gemini = _ScriptedBYOKLLM(
        "gemini",
        "gemini-2.5-flash",
        fail_on_call={3: _make_llm_err("llm_daily_quota_exceeded", "RPD hit", scope="rpd")},
        topic_count=2,
    )
    groq = _ScriptedBYOKLLM(
        "groq",
        "llama-3.3-70b-versatile",
        always_fail=_make_llm_err("llm_high_demand", "Groq down", http_status=503),
        topic_count=2,
    )
    wrapped = FallbackBYOKLLMProvider(gemini, backup=groq, fallback_enabled=True)
    failed = await run_job(
        job_id,
        session_factory=factory,
        llm_factory=lambda: wrapped,
        coordinator=_FakeCooldownCoordinator(),  # type: ignore[arg-type]
    )
    assert failed is not None
    assert failed.status == JobStatus.FAILED
    saved_cp = PipelineCheckpoint.model_validate(failed.checkpoint_data)
    assert 0 in saved_cp.chunk_outlines
    assert saved_cp.reconciled_outline is not None


@pytest.mark.asyncio
async def test_multiple_workers_locked_out_from_duplicate_execution(tmp_path: Path) -> None:
    """Test 17: Concurrent workers attempting the same job run it exactly once."""
    factory, _user_id, course_id, job_id, _tx = _seed_transcript_job(tmp_path, topic_count=2)
    coord = _FakeCooldownCoordinator()
    counter = {"runs": 0}

    def _make_llm() -> _ScriptedBYOKLLM:
        counter["runs"] += 1
        return _ScriptedBYOKLLM("gemini", "gemini-2.5-flash", topic_count=2)

    results = await asyncio.gather(
        run_job(job_id, session_factory=factory, llm_factory=_make_llm, coordinator=coord),  # type: ignore[arg-type]
        run_job(job_id, session_factory=factory, llm_factory=_make_llm, coordinator=coord),  # type: ignore[arg-type]
        run_job(job_id, session_factory=factory, llm_factory=_make_llm, coordinator=coord),  # type: ignore[arg-type]
    )
    assert counter["runs"] == 1
    assert any(r is not None and r.status == JobStatus.COMPLETED for r in results)
    with factory() as db:
        assert len(db.scalars(select(Topic).where(Topic.course_id == course_id)).all()) == 2


@pytest.mark.asyncio
async def test_chunk_outline_failure_preserves_earlier_chunks_on_resume() -> None:
    """Test 9: Chunk 2 failure preserves Chunk 1; resume only processes Chunk 2+."""
    tx = _make_transcript(topic_count=4)
    emitted: list[PipelineCheckpoint] = []

    class _ChunkFailLLM(_ScriptedBYOKLLM):
        async def generate_structured(
            self, schema: type[T], prompt: str, system: str | None = None, **kwargs: object
        ) -> LLMResult[T]:
            if schema is ChunkOutline and self.calls == 1:
                self.calls += 1
                raise _make_llm_err("llm_daily_quota_exceeded", "RPD hit", scope="rpd")
            return await super().generate_structured(schema, prompt, system=system, **kwargs)

    # Force multiple chunks with tiny target/max tokens
    gemini = _ChunkFailLLM("gemini", "gemini-2.5-flash", topic_count=4)
    runner = PipelineRunner(
        gemini,
        target_chunk_tokens=20,
        max_chunk_tokens=25,
        overlap_ratio=0.05,
        on_stage_complete=lambda cp: emitted.append(cp.model_copy(deep=True)),
    )
    with pytest.raises(LLMError) as exc:
        await runner.run("aircAruvnKk", "ML", tx)
    assert exc.value.code == "llm_daily_quota_exceeded"
    last_cp = emitted[-1]
    assert 0 in last_cp.chunk_outlines

    # Resume with Groq — chunk 0 must NOT be regenerated!
    groq = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile", topic_count=4)
    resumed_runner = PipelineRunner(
        groq,
        target_chunk_tokens=20,
        max_chunk_tokens=25,
        overlap_ratio=0.05,
    )
    res = await resumed_runner.run("aircAruvnKk", "ML", tx, checkpoint=last_cp)
    assert "completed" in res.stages_completed
    # Chunk 0 was already done -> groq chunk calls == total chunks - 1
    assert groq.schemas.count("ChunkOutline") == last_cp.chunk_count - 1


@pytest.mark.asyncio
async def test_groq_provider_clamps_max_tokens_and_parses_structured_json() -> None:
    """Verify GroqBYOKProvider clamps max_tokens=16384 to 8192 and parses course schemas."""
    import json

    import httpx
    from app.providers.llm.groq import GroqBYOKProvider

    seen_max_tokens: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_max_tokens.append(int(body["max_tokens"]))
        sys_msg = body["messages"][0]["content"]
        if "for ReconciledOutline" in sys_msg:
            content = _build_outline(2).model_dump_json()
        elif "for LessonNote" in sys_msg:
            content = LessonNote(
                title="Groq Lesson Note",
                summary="Summary",
                key_points=["Point 1"],
                key_terms=[NoteKeyTerm(term="Term", definition="Def", timestamp_seconds=5.0)],
                recap="Recap",
            ).model_dump_json()
        else:
            content = QuizDraft(
                questions=[
                    QuizQuestionCandidate(
                        question="What is explained?",
                        options=["Term", "Other"],
                        correct_index=0,
                        explanation="Grounded.",
                        evidence_quote="topic 1 concept 0 explains key term alpha0",
                        evidence_timestamp=0.0,
                    )
                ]
            ).model_dump_json()
        return httpx.Response(
            200,
            json={
                "model": "llama-3.3-70b-versatile",
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 25, "completion_tokens": 15},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        groq = GroqBYOKProvider("fake-groq-test-key", http_client=hc)
        outline = await groq.generate_structured(ReconciledOutline, "Outline", max_tokens=16384)
        note = await groq.generate_structured(LessonNote, "Note", max_tokens=4096)
        quiz = await groq.generate_structured(QuizDraft, "Quiz", max_tokens=4096)

    assert seen_max_tokens == [8192, 4096, 4096]
    assert len(outline.value.topics) == 2
    assert note.value.title == "Groq Lesson Note"
    assert len(quiz.value.questions) == 1


@pytest.mark.asyncio
async def test_worker_crash_after_checkpoint_recovers_after_valkey_reset(
    tmp_path: Path,
) -> None:
    """Abrupt worker crash after Topic 2 + Valkey reset recovers from Postgres checkpoint."""
    from datetime import UTC, datetime, timedelta

    from app.workers.job_worker import WorkerConfig, recover_stale_jobs

    factory, _user_id, course_id, job_id, _tx = _seed_transcript_job(tmp_path, topic_count=4)

    # First worker finishes chunk:0, reconcile, Topic 1 note, Topic 2 note, then crashes
    gemini = _ScriptedBYOKLLM(
        "gemini",
        "gemini-2.5-flash",
        fail_on_call={5: _make_llm_err("llm_daily_quota_exceeded", "RPD hit", scope="rpd")},
        topic_count=4,
    )
    first_res = await run_job(
        job_id,
        session_factory=factory,
        llm_factory=lambda: gemini,
        coordinator=_FakeCooldownCoordinator(),  # type: ignore[arg-type]
    )
    assert first_res is not None and first_res.status == JobStatus.FAILED

    # Simulate an abrupt mid-run worker crash: job left RUNNING with stale updated_at
    with factory() as db:
        job = db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
        assert job is not None
        job.status = JobStatus.RUNNING
        job.updated_at = datetime.now(UTC) - timedelta(seconds=600)
        db.commit()

    recovered = recover_stale_jobs(factory, config=WorkerConfig(stale_after_seconds=300))
    assert recovered == 1

    # Fresh empty Valkey coordinator (simulating Valkey restart!) + Groq resumes from Postgres
    fresh_valkey = _FakeCooldownCoordinator()
    groq = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile", topic_count=4)
    finished = await run_job(
        job_id,
        session_factory=factory,
        llm_factory=lambda: groq,
        coordinator=fresh_valkey,  # type: ignore[arg-type]
    )
    assert finished is not None and finished.status == JobStatus.COMPLETED
    # Only Topic 3 note, Topic 4 note, and Quizzes 1..4 (6 calls, zero regeneration)
    assert groq.calls == 6
    with factory() as db:
        course = db.scalar(select(Course).where(Course.id == course_id))
        assert course is not None and course.status == CourseStatus.READY
        assert len(db.scalars(select(Topic).where(Topic.course_id == course_id)).all()) == 4
        assert len(db.scalars(select(Lesson).where(Lesson.course_id == course_id)).all()) == 4
        assert len(db.scalars(select(Note).where(Note.course_id == course_id)).all()) == 4
        assert len(db.scalars(select(Quiz).where(Quiz.course_id == course_id)).all()) == 4


def _make_partial_extracted_video(tx: TranscriptData, *, video_id: str = "aircAruvnKk"):
    from app.services.transcripts.extraction import ExtractedSegment, ExtractedVideo
    from app.services.transcripts.extraction.models import TranscriptQuality

    return ExtractedVideo(
        video_id=video_id,
        title="ML Lecture",
        author="ML Channel",
        thumbnail_url=None,
        duration_seconds=400,
        transcript_text=tx.full_text,
        transcript_segments=[
            ExtractedSegment(
                text=s.text,
                start_time=s.start_seconds or 0.0,
                duration=(s.end_seconds or 0.0) - (s.start_seconds or 0.0),
            )
            for s in tx.segments
        ],
        chapters=[],
        extraction_provider="youtubei_js",
        language="en",
        transcript_available=True,
        quality=TranscriptQuality(
            classification="incomplete",
            word_count=40,
            segment_count=len(tx.segments),
            valid_timestamp_ratio=1.0,
            duplicate_ratio=0.0,
            reasons=["low_cov"],
        ),
    )


def _make_usage_recorder(factory: sessionmaker[Session], user_id: UUID, job_id: UUID):
    from app.services.byok.service import record_usage_log

    def _recorder(provider_slug, model_name, op_name, usage, status, used_fallback, error_code):
        record_usage_log(
            factory,
            user_id=user_id,
            job_id=job_id,
            provider=provider_slug,
            model=model_name,
            operation=op_name,
            usage=usage,
            status=status,
            used_fallback=used_fallback,
            error_code=error_code,
        )

    return _recorder


@pytest.mark.asyncio
async def test_gemini_503_ordinary_structured_switches_to_backup_and_preserves_event(
    tmp_path: Path,
) -> None:
    """Regression 1: Gemini HTTP 503 during ordinary structured generation -> backup succeeds."""
    from app.repositories.byok import AIUsageLogRepository
    from app.workers.job_worker import _record_provider_switch

    factory, user_id, _course_id, job_id, _tx = _seed_transcript_job(tmp_path, topic_count=2)
    gemini = _ScriptedBYOKLLM(
        "gemini",
        "gemini-3.8-flash",
        always_fail=_make_llm_err("llm_high_demand", "Service unavailable (503)", http_status=503),
    )
    backup = _ScriptedBYOKLLM("openai_compatible", "auto/coding:free", topic_count=2)
    switches: list[tuple[str, str, str]] = []

    def _on_switch(from_p: str, to_p: str, reason: str) -> None:
        switches.append((from_p, to_p, reason))
        _record_provider_switch(factory, job_id, from_p, to_p, reason)

    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=backup,
        fallback_enabled=True,
        max_primary_attempts=2,
        usage_recorder=_make_usage_recorder(factory, user_id, job_id),
        on_provider_switch=_on_switch,
    )

    res = await wrapped.generate_structured(ReconciledOutline, "Outline prompt")
    assert len(res.value.topics) == 2
    assert gemini.calls == 2  # bounded retries on primary, then automatic switch
    assert backup.calls == 1
    assert wrapped.last_provider_used == "openai_compatible"
    assert wrapped.last_model_used == "auto/coding:free"
    assert wrapped.last_used_fallback is True
    assert switches == [("gemini", "openai_compatible", "llm_high_demand")]

    # Subsequent call stays sticky on backup without re-calling Gemini 503.
    res2 = await wrapped.generate_structured(ReconciledOutline, "Outline prompt 2")
    assert len(res2.value.topics) == 2
    assert gemini.calls == 2
    assert backup.calls == 2

    with factory() as db:
        job = db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
        assert job is not None
        cp = job.checkpoint_data or {}
        assert cp.get("used_fallback") is True
        assert cp.get("active_provider") == "openai_compatible"
        events = cp.get("provider_events") or []
        assert len(events) == 1
        assert events[0]["from_provider"] == "gemini"
        assert events[0]["to_provider"] == "openai_compatible"
        assert events[0]["reason"] == "llm_high_demand"

        repo = AIUsageLogRepository(db)
        summary = {r["provider"]: r for r in repo.summarize_for_user(user_id)}
        recent = repo.list_recent(user_id, limit=10)

    assert len(recent) == 4  # 2 Gemini 503 errors + 2 backup successes
    assert summary["gemini"]["model"] == "gemini-3.8-flash"
    assert summary["gemini"]["fallback_count"] == 0
    assert all(r.error_code == "llm_high_demand" for r in recent if r.provider == "gemini")
    assert summary["openai_compatible"]["model"] == "auto/coding:free"
    assert summary["openai_compatible"]["request_count"] == 2
    assert summary["openai_compatible"]["fallback_count"] == 2
    assert summary["openai_compatible"]["input_tokens"] == 20
    assert summary["openai_compatible"]["output_tokens"] == 10


@pytest.mark.asyncio
async def test_gemini_503_direct_video_with_partial_transcript_uses_backup(
    tmp_path: Path,
) -> None:
    """Regression 2: Gemini 503 direct-video + partial transcript -> transcript-based backup."""
    from app.repositories.byok import AIUsageLogRepository
    from app.workers.job_worker import _record_provider_switch
    from app.workers.video_mode import run_gemini_video_course

    factory, user_id, course_id, job_id, video_id = _seed_video_only_job(tmp_path, "dv_503_pt")

    class _BusyVideoGemini(_ScriptedBYOKLLM):
        async def generate_structured_from_video(self, *_args: object, **_kwargs: object):
            self.calls += 1
            raise _make_llm_err("llm_high_demand", "HTTP 503 unavailable", http_status=503)

    extracted = _make_partial_extracted_video(_make_transcript(topic_count=2))

    class _PartialExtractor:
        async def get_transcript(self, *_args: object, **_kwargs: object):
            return extracted

    gemini = _BusyVideoGemini("gemini", "gemini-3.8-flash", topic_count=2)
    backup = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile", topic_count=2)
    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=backup,
        fallback_enabled=True,
        usage_recorder=_make_usage_recorder(factory, user_id, job_id),
        on_provider_switch=lambda a, b, r: _record_provider_switch(factory, job_id, a, b, r),
    )

    results = await run_gemini_video_course(
        factory=factory,
        job_id=job_id,
        user_id=user_id,
        course_id=course_id,
        video_ids=[video_id],
        initial_checkpoint={},
        daily_target_minutes=30,
        study_weekdays=None,
        llm=wrapped,  # type: ignore[arg-type]
        transcript_extractor=_PartialExtractor(),  # type: ignore[arg-type]
    )
    assert len(results) == 1
    assert results[0][1].analysis_mode == "transcript_fallback"
    assert gemini.calls == 1  # video failed once, NEVER retried on transcript path
    assert backup.calls > 0

    with factory() as db:
        job = db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
        assert job is not None
        cp = job.checkpoint_data or {}
        # Original Gemini 503 error MUST be preserved even after _persist_state() runs.
        events = cp.get("provider_events") or []
        assert len(events) == 1
        assert events[0]["from_provider"] == "gemini"
        assert events[0]["to_provider"] == "groq"
        assert events[0]["reason"] == "llm_high_demand"
        assert cp.get("used_fallback") is True

        repo = AIUsageLogRepository(db)
        summary = {r["provider"]: r for r in repo.summarize_for_user(user_id)}
        recent = repo.list_recent(user_id, limit=20)

    assert summary["gemini"]["fallback_count"] == 0
    assert any(
        r.provider == "gemini" and r.error_code == "llm_high_demand" and not r.used_fallback
        for r in recent
    )
    assert summary["groq"]["model"] == "llama-3.3-70b-versatile"
    assert summary["groq"]["fallback_count"] == backup.calls


@pytest.mark.asyncio
async def test_gemini_503_direct_video_without_transcript_fails_clearly_no_fake_fallback(
    tmp_path: Path,
) -> None:
    """Regression 3: Gemini 503 direct-video without transcript -> clear failure, no fake switch."""
    from unittest.mock import patch

    from app.repositories.byok import AIUsageLogRepository
    from app.services.transcripts.extraction import ExtractionError
    from app.workers.job_worker import _record_provider_switch

    factory, user_id, _course_id, job_id, _video_id = _seed_video_only_job(tmp_path, "dv_503_notx")
    with factory() as db:
        job = db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id))
        assert job is not None
        job.status = JobStatus.QUEUED
        db.commit()

    class _BusyVideoGemini(_ScriptedBYOKLLM):
        async def generate_structured_from_video(self, *_args: object, **_kwargs: object):
            self.calls += 1
            raise _make_llm_err("llm_high_demand", "HTTP 503 UNAVAILABLE", http_status=503)

    class _AgeRestrictedExtractor:
        async def get_transcript(self, *_args: object, **_kwargs: object):
            raise ExtractionError("age_restricted", "Video is age restricted")

    gemini = _BusyVideoGemini("gemini", "gemini-3.8-flash", topic_count=2)
    backup = _ScriptedBYOKLLM("openai_compatible", "auto/coding:free", topic_count=2)
    switches: list[tuple[str, str, str]] = []

    def _on_switch(from_p: str, to_p: str, reason: str) -> None:
        switches.append((from_p, to_p, reason))
        _record_provider_switch(factory, job_id, from_p, to_p, reason)

    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=backup,
        fallback_enabled=True,
        usage_recorder=_make_usage_recorder(factory, user_id, job_id),
        on_provider_switch=_on_switch,
    )

    with patch(
        "app.workers.video_mode.build_default_transcript_extractor",
        return_value=_AgeRestrictedExtractor(),
    ):
        failed = await run_job(
            job_id,
            session_factory=factory,
            llm_factory=lambda: wrapped,
            coordinator=_FakeCooldownCoordinator(),  # type: ignore[arg-type]
        )

    assert failed is not None
    assert failed.status == JobStatus.FAILED
    assert failed.error_code == "llm_high_demand"
    assert failed.error_detail is not None
    assert "No transcript was available" in failed.error_detail
    assert "openai_compatible" in failed.error_detail
    assert backup.calls == 0
    assert switches == []
    assert wrapped.last_used_fallback is False
    cp = failed.checkpoint_data or {}
    assert cp.get("used_fallback") is False
    assert cp.get("provider_events") in (None, [])

    with factory() as db:
        summary = {r["provider"]: r for r in AIUsageLogRepository(db).summarize_for_user(user_id)}
    assert set(summary.keys()) == {"gemini"}
    assert summary["gemini"]["fallback_count"] == 0


@pytest.mark.asyncio
async def test_gemini_503_after_completed_units_resumes_at_exact_checkpoint(
    tmp_path: Path,
) -> None:
    """Regression 4: Gemini 503 after completed units -> backup resumes without duplicates."""
    from app.repositories.byok import AIUsageLogRepository
    from app.workers.job_worker import _record_provider_switch

    factory, user_id, course_id, job_id, _tx = _seed_transcript_job(tmp_path, topic_count=4)
    # Calls 1..4 on Gemini: chunk:0, reconcile, note:Topic 1, note:Topic 2
    # Calls 5 & 6 (note:Topic 3, bounded retry) fail with 503 -> backup resumes at Topic 3 note.
    gemini = _ScriptedBYOKLLM(
        "gemini",
        "gemini-3.8-flash",
        fail_on_call={
            5: _make_llm_err("llm_high_demand", "HTTP 503 high demand", http_status=503),
            6: _make_llm_err("llm_high_demand", "HTTP 503 high demand", http_status=503),
        },
        topic_count=4,
    )
    backup = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile", topic_count=4)
    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=backup,
        fallback_enabled=True,
        max_primary_attempts=2,
        usage_recorder=_make_usage_recorder(factory, user_id, job_id),
        on_provider_switch=lambda a, b, r: _record_provider_switch(factory, job_id, a, b, r),
    )

    finished = await run_job(
        job_id,
        session_factory=factory,
        llm_factory=lambda: wrapped,
        coordinator=_FakeCooldownCoordinator(),  # type: ignore[arg-type]
    )
    assert finished is not None
    assert finished.status == JobStatus.COMPLETED
    assert gemini.calls == 6  # 4 successes + 2 bounded 503 failures on Topic 3
    assert backup.calls == 6  # Topic 3 note, Topic 4 note, Quizzes 1..4 (NO regeneration)
    assert "Current lesson topic: Topic 3" in backup.prompts[0]

    cp_dict = finished.checkpoint_data or {}
    events = cp_dict.get("provider_events") or []
    assert len(events) == 1
    assert events[0]["reason"] == "llm_high_demand"
    assert cp_dict.get("used_fallback") is True
    assert cp_dict.get("provider_used") == "groq"

    cp = PipelineCheckpoint.model_validate(cp_dict)
    assert cp.provider_by_unit["chunk:0"] == "gemini"
    assert cp.provider_by_unit["reconcile"] == "gemini"
    assert cp.provider_by_unit["note:topic-1"] == "gemini"
    assert cp.provider_by_unit["note:topic-2"] == "gemini"
    assert cp.provider_by_unit["note:topic-3"] == "groq"
    assert cp.provider_by_unit["note:topic-4"] == "groq"

    with factory() as db:
        course = db.scalar(select(Course).where(Course.id == course_id))
        assert course is not None and course.status == CourseStatus.READY
        assert len(db.scalars(select(Topic).where(Topic.course_id == course_id)).all()) == 4
        assert len(db.scalars(select(Lesson).where(Lesson.course_id == course_id)).all()) == 4
        assert len(db.scalars(select(Note).where(Note.course_id == course_id)).all()) == 4
        assert len(db.scalars(select(Quiz).where(Quiz.course_id == course_id)).all()) == 4
        summary = {r["provider"]: r for r in AIUsageLogRepository(db).summarize_for_user(user_id)}

    assert summary["gemini"]["request_count"] == 6
    assert summary["gemini"]["fallback_count"] == 0
    assert summary["groq"]["request_count"] == 6
    assert summary["groq"]["fallback_count"] == 6


@pytest.mark.asyncio
async def test_gemini_503_backup_provider_failure_logs_both_and_preserves_checkpoint(
    tmp_path: Path,
) -> None:
    """Regression 5: Backup provider failure -> accurate error, usage logs, and checkpoint."""
    from app.repositories.byok import AIUsageLogRepository
    from app.workers.job_worker import _record_provider_switch

    factory, user_id, _course_id, job_id, _tx = _seed_transcript_job(tmp_path, topic_count=2)
    gemini = _ScriptedBYOKLLM(
        "gemini",
        "gemini-3.8-flash",
        fail_on_call={
            3: _make_llm_err("llm_high_demand", "Gemini 503", http_status=503),
            4: _make_llm_err("llm_high_demand", "Gemini 503", http_status=503),
        },
        topic_count=2,
    )
    backup = _ScriptedBYOKLLM(
        "groq",
        "llama-3.3-70b-versatile",
        always_fail=_make_llm_err("llm_rate_limited", "Groq 429", scope="rpm", http_status=429),
        topic_count=2,
    )
    wrapped = FallbackBYOKLLMProvider(
        gemini,
        backup=backup,
        fallback_enabled=True,
        max_primary_attempts=2,
        usage_recorder=_make_usage_recorder(factory, user_id, job_id),
        on_provider_switch=lambda a, b, r: _record_provider_switch(factory, job_id, a, b, r),
    )

    failed = await run_job(
        job_id,
        session_factory=factory,
        llm_factory=lambda: wrapped,
        coordinator=_FakeCooldownCoordinator(),  # type: ignore[arg-type]
    )
    assert failed is not None
    assert failed.status == JobStatus.FAILED
    assert failed.error_code == "llm_rate_limited"
    assert wrapped.last_provider_used == "groq"
    assert wrapped.last_model_used == "llama-3.3-70b-versatile"
    assert wrapped.last_used_fallback is True

    cp_dict = failed.checkpoint_data or {}
    assert cp_dict.get("used_fallback") is True
    assert cp_dict.get("last_failure_reason") == "llm_rate_limited"
    events = cp_dict.get("provider_events") or []
    assert len(events) == 1
    assert events[0]["reason"] == "llm_high_demand"

    saved_cp = PipelineCheckpoint.model_validate(cp_dict)
    assert 0 in saved_cp.chunk_outlines
    assert saved_cp.reconciled_outline is not None

    with factory() as db:
        repo = AIUsageLogRepository(db)
        summary = {r["provider"]: r for r in repo.summarize_for_user(user_id)}
        recent = repo.list_recent(user_id, limit=20)

    assert summary["gemini"]["request_count"] == 4
    assert summary["gemini"]["fallback_count"] == 0
    assert summary["groq"]["request_count"] == 1
    assert summary["groq"]["fallback_count"] == 1
    assert any(
        r.provider == "groq"
        and r.model == "llama-3.3-70b-versatile"
        and r.used_fallback
        and r.error_code == "llm_rate_limited"
        for r in recent
    )


@pytest.mark.asyncio
async def test_gemini_503_fallback_disabled_or_backup_missing_clear_error(
    tmp_path: Path,
) -> None:
    """Regression 6: Fallback disabled or backup missing -> clear actionable user-facing error."""
    from app.workers.video_mode import run_gemini_video_course

    err_503 = _make_llm_err("llm_high_demand", "Gemini HTTP 503", http_status=503)

    # 1. Ordinary structured generation: backup missing
    wrapped_missing = FallbackBYOKLLMProvider(
        _ScriptedBYOKLLM("gemini", "gemini-3.8-flash", always_fail=err_503),
        backup=None,
        fallback_enabled=True,
        max_primary_attempts=2,
    )
    with pytest.raises(LLMError) as exc_missing:
        await wrapped_missing.generate_structured(ReconciledOutline, "Outline")
    assert exc_missing.value.code == "llm_high_demand"
    assert "Settings -> API Providers" in exc_missing.value.message
    assert "Configure a backup AI provider" in exc_missing.value.message

    # 2. Ordinary structured generation: backup configured, fallback disabled
    backup_unused = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile")
    wrapped_disabled = FallbackBYOKLLMProvider(
        _ScriptedBYOKLLM("gemini", "gemini-3.8-flash", always_fail=err_503),
        backup=backup_unused,
        fallback_enabled=False,
        max_primary_attempts=2,
    )
    with pytest.raises(LLMError) as exc_disabled:
        await wrapped_disabled.generate_structured(ReconciledOutline, "Outline")
    assert exc_disabled.value.code == "llm_high_demand"
    assert backup_unused.calls == 0
    assert "Settings -> API Providers" in exc_disabled.value.message
    assert "Automatic fallback is disabled" in exc_disabled.value.message

    # 3. Direct-video with partial transcript: fallback disabled -> clear error, no fake switch
    factory, user_id, course_id, job_id, video_id = _seed_video_only_job(tmp_path, "dv_503_dis")

    class _BusyVideoGemini(_ScriptedBYOKLLM):
        async def generate_structured_from_video(self, *_args: object, **_kwargs: object):
            self.calls += 1
            raise _make_llm_err("llm_high_demand", "HTTP 503", http_status=503)

    extracted = _make_partial_extracted_video(_make_transcript(topic_count=2))

    class _PartialExtractor:
        async def get_transcript(self, *_args: object, **_kwargs: object):
            return extracted

    backup_video_unused = _ScriptedBYOKLLM("groq", "llama-3.3-70b-versatile")
    wrapped_video_disabled = FallbackBYOKLLMProvider(
        _BusyVideoGemini("gemini", "gemini-3.8-flash"),
        backup=backup_video_unused,
        fallback_enabled=False,
    )
    with pytest.raises(LLMError) as exc_vdis:
        await run_gemini_video_course(
            factory=factory,
            job_id=job_id,
            user_id=user_id,
            course_id=course_id,
            video_ids=[video_id],
            initial_checkpoint={},
            daily_target_minutes=30,
            study_weekdays=None,
            llm=wrapped_video_disabled,  # type: ignore[arg-type]
            transcript_extractor=_PartialExtractor(),  # type: ignore[arg-type]
        )
    assert exc_vdis.value.code == "llm_high_demand"
    assert backup_video_unused.calls == 0
    assert "Settings -> API Providers" in exc_vdis.value.message
    assert wrapped_video_disabled.last_used_fallback is False
