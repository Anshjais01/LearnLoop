"""Study schedule, day, day item, and processing job schemas."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.models.enums import (
    JobStage,
    JobStatus,
    ScheduleDayStatus,
    ScheduleItemType,
    ScheduleStatus,
)
from app.schemas.common import BaseSchema, TimestampedSchema


class ScheduleDayItemRead(TimestampedSchema):
    schedule_day_id: UUID
    topic_id: UUID
    subtopic_id: UUID | None = None
    lesson_id: UUID | None = None
    item_type: ScheduleItemType
    title: str
    part_label: str | None = None
    order_index: int
    start_seconds: float
    end_seconds: float
    duration_seconds: float
    is_completed: bool
    is_pinned: bool


class ScheduleDayRead(TimestampedSchema):
    schedule_id: UUID
    day_number: int
    scheduled_date: date | None = None
    title: str
    total_duration_seconds: float
    is_overflow: bool
    overflow_seconds: float
    reason_code: str | None = None
    explanation: str | None = None
    status: ScheduleDayStatus
    completed_at: datetime | None = None
    items: list[ScheduleDayItemRead] = Field(default_factory=list)


class StudyScheduleRead(TimestampedSchema):
    user_id: UUID
    course_id: UUID
    version: int
    status: ScheduleStatus
    target_daily_minutes: int
    tolerance_pct: int
    start_date: date | None = None
    total_days: int
    total_duration_seconds: float
    algorithm_version: str
    days: list[ScheduleDayRead] = Field(default_factory=list)


class ScheduleGenerateRequest(BaseSchema):
    target_daily_minutes: int = Field(ge=5, le=600)
    tolerance_pct: int = Field(default=35, ge=0, le=100)
    start_date: date | None = None
    recompute_uncompleted_only: bool = True


class ScheduleMoveItemRequest(BaseSchema):
    item_id: UUID
    target_day_number: int = Field(ge=1)
    target_order_index: int = Field(default=0, ge=0)


class ProcessingJobRead(TimestampedSchema):
    user_id: UUID
    course_id: UUID
    stage: JobStage
    status: JobStatus
    progress_pct: int
    message: str | None = None
    error_code: str | None = None
    error_detail: str | None = None
    attempts: int
    cache_key: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    checkpoint: dict[str, Any] | None = None
