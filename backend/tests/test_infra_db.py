"""Smoke tests for infra-db: Alembic migration, schema constraints, repo isolation, security."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.config import Settings
from app.core.db import Base, create_db_engine, get_sessionmaker
from app.core.errors import AuthenticationError, NotFoundError
from app.core.security import (
    create_access_token,
    decode_access_token,
    generate_csrf_token,
    generate_refresh_token,
    hash_password,
    verify_csrf_token,
    verify_password,
    verify_token_hash,
)
from app.models import (
    AssistantConversation,
    AssistantMessage,
    AssistantRole,
    Course,
    CourseSourceType,
    CourseStatus,
    Lesson,
    Note,
    Quiz,
    QuizQuestion,
    Topic,
    User,
    Video,
    WatchInterval,
)
from app.repositories import (
    AssistantConversationRepository,
    AssistantMessageRepository,
    CourseRepository,
    LessonRepository,
    NoteRepository,
    QuizQuestionRepository,
    QuizRepository,
    StreakRepository,
    TopicRepository,
    UserPreferencesRepository,
    UserRepository,
    VideoRepository,
    VideoWatchProgressRepository,
)
from app.schemas import CourseRead, UserRead
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

EXPECTED_TABLES = {
    "users",
    "user_preferences",
    "user_provider_credentials",
    "user_ai_configs",
    "user_notifications",
    "ai_usage_logs",
    "refresh_tokens",
    "password_reset_tokens",
    "courses",
    "playlists",
    "videos",
    "course_videos",
    "transcripts",
    "youtube_transcript_cache",
    "topics",
    "subtopics",
    "lessons",
    "study_schedules",
    "schedule_days",
    "schedule_day_items",
    "processing_jobs",
    "watch_intervals",
    "video_watch_progress",
    "daily_learning_sessions",
    "streaks",
    "streak_freezes",
    "notes",
    "quizzes",
    "quiz_questions",
    "quiz_attempts",
    "assistant_conversations",
    "assistant_messages",
}


@pytest.fixture()
def db_session() -> Session:
    engine = create_db_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(engine)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_all_expected_tables_registered() -> None:
    assert set(Base.metadata.tables.keys()) == EXPECTED_TABLES


def test_alembic_upgrade_and_downgrade_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    backend_dir = Path(__file__).resolve().parent.parent

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.cmd_opts = type("Opts", (), {"x": [f"db_url={db_url}"]})()

    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    tables_after_up = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert tables_after_up == EXPECTED_TABLES
    engine.dispose()

    command.downgrade(cfg, "base")

    engine = create_db_engine(db_url)
    tables_after_down = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert tables_after_down == set()
    engine.dispose()


def test_check_constraints_enforce_start_lt_end(db_session: Session) -> None:
    user = UserRepository(db_session).add(
        User(email="check@example.com", password_hash="hashed", display_name="Checker")
    )
    course = CourseRepository(db_session).add(
        Course(
            user_id=user.id,
            source_type=CourseSourceType.VIDEO,
            source_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            title="Test Course",
            status=CourseStatus.READY,
        )
    )
    video = VideoRepository(db_session).add(
        Video(
            user_id=user.id,
            youtube_video_id="dQw4w9WgXcQ",
            source_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            title="Test Video",
            duration_seconds=600,
        )
    )

    bad_topic = Topic(
        user_id=user.id,
        course_id=course.id,
        video_id=video.id,
        title="Bad Bounds",
        order_index=0,
        start_seconds=120.0,
        end_seconds=60.0,
        duration_seconds=60.0,
    )
    db_session.add(bad_topic)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Recreate valid parent rows after rollback to test WatchInterval check constraint
    user2 = UserRepository(db_session).add(
        User(email="watch@example.com", password_hash="hashed", display_name="Watcher")
    )
    video2 = VideoRepository(db_session).add(
        Video(
            user_id=user2.id,
            youtube_video_id="abc123def45",
            source_url="https://www.youtube.com/watch?v=abc123def45",
            title="Watch Video",
            duration_seconds=600,
        )
    )
    bad_interval = WatchInterval(
        user_id=user2.id,
        video_id=video2.id,
        session_id="sess-1",
        sequence_num=0,
        start_seconds=10.0,
        end_seconds=10.0,
        credited_seconds=0.0,
        playback_rate=1.0,
        local_date=date.today(),
    )
    db_session.add(bad_interval)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_user_scoped_repository_isolation(db_session: Session) -> None:
    users = UserRepository(db_session)
    prefs = UserPreferencesRepository(db_session)
    courses = CourseRepository(db_session)
    videos = VideoRepository(db_session)
    topics = TopicRepository(db_session)
    lessons = LessonRepository(db_session)
    notes = NoteRepository(db_session)
    quizzes = QuizRepository(db_session)
    questions = QuizQuestionRepository(db_session)
    convs = AssistantConversationRepository(db_session)
    msgs = AssistantMessageRepository(db_session)
    progress = VideoWatchProgressRepository(db_session)
    streaks = StreakRepository(db_session)

    alice = users.add(User(email="alice@example.com", password_hash="h", display_name="Alice"))
    bob = users.add(User(email="bob@example.com", password_hash="h", display_name="Bob"))
    prefs.get_or_create(alice.id, timezone="America/New_York")
    prefs.get_or_create(bob.id, timezone="Europe/London")

    alice_course = courses.add(
        Course(
            user_id=alice.id,
            source_type=CourseSourceType.VIDEO,
            source_url="https://www.youtube.com/watch?v=11111111111",
            title="Alice Course",
        )
    )
    alice_video = videos.add(
        Video(
            user_id=alice.id,
            youtube_video_id="11111111111",
            source_url="https://www.youtube.com/watch?v=11111111111",
            title="Alice Video",
            duration_seconds=3600,
        )
    )
    alice_topic = topics.add(
        Topic(
            user_id=alice.id,
            course_id=alice_course.id,
            video_id=alice_video.id,
            title="Intro",
            order_index=0,
            start_seconds=0.0,
            end_seconds=600.0,
            duration_seconds=600.0,
        )
    )
    alice_lesson = lessons.add(
        Lesson(
            user_id=alice.id,
            course_id=alice_course.id,
            video_id=alice_video.id,
            topic_id=alice_topic.id,
            title="Lesson 1",
            order_index=0,
            start_seconds=0.0,
            end_seconds=600.0,
            duration_seconds=600.0,
        )
    )
    alice_note = notes.add(
        Note(
            user_id=alice.id,
            course_id=alice_course.id,
            topic_id=alice_topic.id,
            lesson_id=alice_lesson.id,
            title="My Note",
            content_markdown="Key insight",
        )
    )
    alice_quiz = quizzes.add(
        Quiz(
            user_id=alice.id,
            course_id=alice_course.id,
            topic_id=alice_topic.id,
            title="Intro Quiz",
        )
    )
    questions.add(
        QuizQuestion(
            user_id=alice.id,
            quiz_id=alice_quiz.id,
            order_index=0,
            prompt="What is covered?",
            options=["A", "B"],
            correct_answer="A",
            explanation="Because.",
        )
    )
    alice_conv = convs.add(
        AssistantConversation(
            user_id=alice.id,
            course_id=alice_course.id,
            title="Questions",
        )
    )
    msgs.add(
        AssistantMessage(
            user_id=alice.id,
            conversation_id=alice_conv.id,
            role=AssistantRole.USER,
            content="Explain this part",
        )
    )
    progress.get_or_create(alice.id, alice_video.id)
    streaks.get_or_create(alice.id)

    # Bob cannot see or delete any of Alice's records
    assert courses.get_by_id(bob.id, alice_course.id) is None
    assert courses.list_for_user(bob.id) == []
    assert courses.delete_by_id(bob.id, alice_course.id) is False
    assert topics.list_for_course(bob.id, alice_course.id) == []
    assert lessons.list_for_course(bob.id, alice_course.id) == []
    assert notes.get_by_id(bob.id, alice_note.id) is None
    assert quizzes.list_for_course(bob.id, alice_course.id) == []
    assert questions.list_for_quiz(bob.id, alice_quiz.id) == []
    assert convs.list_for_course(bob.id, alice_course.id) == []
    assert msgs.list_for_conversation(bob.id, alice_conv.id) == []
    assert progress.get_for_video(bob.id, alice_video.id) is None

    with pytest.raises(NotFoundError):
        courses.get_or_raise(bob.id, alice_course.id)

    # Alice still sees her own records and schemas serialize cleanly
    assert courses.count_for_user(alice.id) == 1
    assert CourseRead.model_validate(courses.get_or_raise(alice.id, alice_course.id)).title == (
        "Alice Course"
    )
    db_session.refresh(alice)
    user_read = UserRead.model_validate(alice)
    assert user_read.preferences is not None
    assert user_read.preferences.timezone == "America/New_York"


def test_security_helpers_roundtrip() -> None:
    pw_hash = hash_password("StrongPassword123!")
    assert verify_password("StrongPassword123!", pw_hash) is True
    assert verify_password("WrongPassword!", pw_hash) is False

    raw_refresh, refresh_hash = generate_refresh_token()
    assert verify_token_hash(raw_refresh, refresh_hash) is True
    assert verify_token_hash("tampered", refresh_hash) is False

    csrf = generate_csrf_token()
    assert verify_csrf_token(csrf, csrf) is True
    assert verify_csrf_token(csrf, "other") is False
    assert verify_csrf_token(None, csrf) is False

    settings = Settings(jwt_secret="test-secret-value-at-least-32-chars-long")
    token, expires_at = create_access_token("user-123", settings=settings)
    assert expires_at > datetime.now(UTC)
    payload = decode_access_token(token, settings=settings)
    assert payload["sub"] == "user-123"
    assert payload["type"] == "access"

    expired_token, _ = create_access_token(
        "user-123",
        settings=settings,
        expires_delta=timedelta(seconds=-5),
    )
    with pytest.raises(AuthenticationError) as exc_info:
        decode_access_token(expired_token, settings=settings)
    assert exc_info.value.code == "token_expired"
