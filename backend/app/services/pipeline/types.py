"""Pydantic contracts for the resumable multi-pass course pipeline."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

PipelineStage = Literal[
    "segmenting",
    "outlining",
    "reconciling",
    "validating",
    "generating_notes",
    "generating_quizzes",
    "completed",
]


class RawSubtopic(BaseModel):
    title: str
    summary: str = ""
    start_seconds: float | None = None
    end_seconds: float | None = None


class RawTopic(BaseModel):
    title: str
    summary: str = ""
    start_seconds: float | None = None
    end_seconds: float | None = None
    prerequisites: list[str] = Field(default_factory=list)
    subtopics: list[RawSubtopic] = Field(default_factory=list)


class ChunkOutline(BaseModel):
    chunk_index: int = 0
    topics: list[RawTopic] = Field(default_factory=list)


class ReconciledOutline(BaseModel):
    course_summary: str = ""
    topics: list[RawTopic] = Field(default_factory=list)


class ValidatedSubtopic(BaseModel):
    id: str
    title: str
    summary: str = ""
    start_seconds: float | None = None
    end_seconds: float | None = None


class ValidatedTopic(BaseModel):
    id: str
    title: str
    summary: str = ""
    order_index: int
    start_seconds: float | None = None
    end_seconds: float | None = None
    prerequisite_ids: list[str] = Field(default_factory=list)
    subtopics: list[ValidatedSubtopic] = Field(default_factory=list)


class ValidationIssue(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    message: str
    topic_title: str | None = None


class ValidationResult(BaseModel):
    is_valid: bool
    has_timestamps: bool
    topics: list[ValidatedTopic] = Field(default_factory=list)
    issues: list[ValidationIssue] = Field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]


class NoteKeyTerm(BaseModel):
    term: str
    definition: str
    timestamp_seconds: float | None = None


class LessonNote(BaseModel):
    topic_id: str = ""
    title: str
    summary: str
    key_points: list[str] = Field(default_factory=list)
    key_terms: list[NoteKeyTerm] = Field(default_factory=list)
    recap: str = ""


class QuizQuestionCandidate(BaseModel):
    question: str
    options: list[str] = Field(min_length=2, max_length=6)
    correct_index: int = Field(ge=0)
    explanation: str
    evidence_quote: str
    evidence_timestamp: float | None = None


class QuizDraft(BaseModel):
    questions: list[QuizQuestionCandidate] = Field(default_factory=list)


class VerifiedQuizQuestion(BaseModel):
    question: str
    options: list[str]
    correct_index: int
    explanation: str
    evidence_quote: str
    evidence_timestamp: float | None = None
    verified: bool
    verification_issues: list[str] = Field(default_factory=list)


class LessonQuiz(BaseModel):
    topic_id: str
    questions: list[VerifiedQuizQuestion] = Field(default_factory=list)


class PipelineCheckpoint(BaseModel):
    cache_key: str
    video_id: str
    transcript_hash: str
    prompt_version: str
    model: str
    course_id: str | None = None
    job_id: str | None = None
    current_stage: PipelineStage = "segmenting"
    completed_stages: list[PipelineStage] = Field(default_factory=list)
    chunk_count: int = 0
    chunk_outlines: dict[int, ChunkOutline] = Field(default_factory=dict)
    reconciled_outline: ReconciledOutline | None = None
    validation: ValidationResult | None = None
    notes_by_topic: dict[str, LessonNote] = Field(default_factory=dict)
    quizzes_by_topic: dict[str, LessonQuiz] = Field(default_factory=dict)
    current_topic_index: int = 0
    current_lesson_index: int = 0
    completed_topics: list[str] = Field(default_factory=list)
    completed_lessons: list[str] = Field(default_factory=list)
    pending_units: list[str] = Field(default_factory=list)
    active_provider: str | None = None
    provider_by_unit: dict[str, str] = Field(default_factory=dict)
    last_successful_checkpoint: str | None = None
    last_failure_reason: str | None = None
    retry_count: int = 0
    provider_events: list[dict[str, str]] = Field(default_factory=list)
    repair_attempts: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


class PipelineResult(BaseModel):
    cache_key: str
    prompt_version: str
    model: str
    outline: ReconciledOutline
    validation: ValidationResult
    notes: list[LessonNote]
    quizzes: list[LessonQuiz]
    stages_completed: list[PipelineStage]
    input_tokens: int = 0
    output_tokens: int = 0
    analysis_mode: str = "transcript"
