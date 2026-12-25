"""Add shared youtube_transcript_cache table for multi-strategy extraction."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_youtube_transcript_cache"
down_revision: str | None = "0003_byok_rotation_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "youtube_transcript_cache",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("youtube_video_id", sa.String(length=32), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False, server_default="en"),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("failure_category", sa.String(length=32), nullable=True),
        sa.Column("extraction_provider", sa.String(length=32), nullable=True),
        sa.Column("transcript_language", sa.String(length=16), nullable=True),
        sa.Column("title", sa.String(length=300), nullable=True),
        sa.Column("author", sa.String(length=200), nullable=True),
        sa.Column("thumbnail_url", sa.String(length=1024), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("chapters", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("transcript_text", sa.Text(), nullable=True),
        sa.Column("segments", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("segment_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("word_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("quality", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("provider_outcomes", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("extractor_version", sa.String(length=16), nullable=False, server_default="1"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_youtube_transcript_cache")),
        sa.UniqueConstraint(
            "youtube_video_id",
            "language",
            name="uq_yt_transcript_cache_video_lang",
        ),
    )
    op.create_index(
        "ix_yt_transcript_cache_video_lang",
        "youtube_transcript_cache",
        ["youtube_video_id", "language"],
        unique=False,
    )
    op.create_index(
        "ix_yt_transcript_cache_expires_at",
        "youtube_transcript_cache",
        ["expires_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_yt_transcript_cache_expires_at", table_name="youtube_transcript_cache")
    op.drop_index("ix_yt_transcript_cache_video_lang", table_name="youtube_transcript_cache")
    op.drop_table("youtube_transcript_cache")
