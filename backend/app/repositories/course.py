"""Repositories for playlists, courses, videos, course_videos, and transcripts."""

from uuid import UUID

from sqlalchemy import desc

from app.models.course import Course, CourseVideo, Playlist, Transcript, Video
from app.models.enums import CourseStatus, TranscriptSource
from app.repositories.base import UserScopedRepository

_USER_SUPPLIED_TRANSCRIPT_SOURCES = (
    TranscriptSource.UPLOAD_SRT,
    TranscriptSource.UPLOAD_VTT,
    TranscriptSource.UPLOAD_TEXT,
    TranscriptSource.MANUAL_PASTE,
)


class PlaylistRepository(UserScopedRepository[Playlist]):
    model = Playlist

    def get_by_youtube_id(self, user_id: UUID, youtube_playlist_id: str) -> Playlist | None:
        stmt = self._base_select(user_id).where(
            Playlist.youtube_playlist_id == youtube_playlist_id
        )
        return self.db.scalar(stmt)


class CourseRepository(UserScopedRepository[Course]):
    model = Course

    def list_by_status(
        self,
        user_id: UUID,
        status: CourseStatus | None = None,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Course]:
        stmt = self._base_select(user_id)
        if status is not None:
            stmt = stmt.where(Course.status == status)
        stmt = stmt.order_by(desc(Course.created_at)).limit(limit).offset(offset)
        return list(self.db.scalars(stmt).all())


class VideoRepository(UserScopedRepository[Video]):
    model = Video

    def get_by_youtube_id(self, user_id: UUID, youtube_video_id: str) -> Video | None:
        stmt = self._base_select(user_id).where(Video.youtube_video_id == youtube_video_id)
        return self.db.scalar(stmt)


class CourseVideoRepository(UserScopedRepository[CourseVideo]):
    model = CourseVideo

    def list_for_course(self, user_id: UUID, course_id: UUID) -> list[CourseVideo]:
        stmt = (
            self._base_select(user_id)
            .where(CourseVideo.course_id == course_id)
            .order_by(CourseVideo.position)
        )
        return list(self.db.scalars(stmt).all())


class TranscriptRepository(UserScopedRepository[Transcript]):
    model = Transcript

    def get_by_video_and_hash(
        self,
        user_id: UUID,
        video_id: UUID,
        content_hash: str,
    ) -> Transcript | None:
        stmt = self._base_select(user_id).where(
            Transcript.video_id == video_id,
            Transcript.content_hash == content_hash,
        )
        return self.db.scalar(stmt)

    def get_latest_for_video(self, user_id: UUID, video_id: UUID) -> Transcript | None:
        stmt = (
            self._base_select(user_id)
            .where(Transcript.video_id == video_id)
            .order_by(desc(Transcript.created_at))
            .limit(1)
        )
        return self.db.scalar(stmt)

    def get_preferred_for_video(self, user_id: UUID, video_id: UUID) -> Transcript | None:
        """Strictly prefer user-uploaded/pasted transcripts over unofficial extracted rows."""
        user_stmt = (
            self._base_select(user_id)
            .where(
                Transcript.video_id == video_id,
                Transcript.source.in_(_USER_SUPPLIED_TRANSCRIPT_SOURCES),
            )
            .order_by(desc(Transcript.created_at))
            .limit(1)
        )
        user_row = self.db.scalar(user_stmt)
        if user_row is not None:
            return user_row
        return self.get_latest_for_video(user_id, video_id)
