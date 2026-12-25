"""Shared public YouTube transcript cache model (cross-user, no PII/secrets)."""

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import JSONType, TimestampMixin, UUIDPrimaryKeyMixin


class YouTubeTranscriptCache(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Caches validated public YouTube captions and whole-video negative outcomes."""

    __tablename__ = "youtube_transcript_cache"
    __table_args__ = (
        UniqueConstraint(
            "youtube_video_id",
            "language",
            name="uq_yt_transcript_cache_video_lang",
        ),
        Index("ix_yt_transcript_cache_video_lang", "youtube_video_id", "language"),
        Index("ix_yt_transcript_cache_expires_at", "expires_at"),
    )

    youtube_video_id: Mapped[str] = mapped_column(String(32), nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # available|partial|unavailable
    failure_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    extraction_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    transcript_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    author: Mapped[str | None] = mapped_column(String(200), nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chapters: Mapped[list[dict[str, object]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    transcript_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    segments: Mapped[list[dict[str, object]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    segment_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    quality: Mapped[dict[str, object]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    provider_outcomes: Mapped[dict[str, object]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    extractor_version: Mapped[str] = mapped_column(String(16), nullable=False, default="1")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
