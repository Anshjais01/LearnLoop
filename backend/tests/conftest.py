"""Shared pytest fixtures keeping existing tests hermetic from live YouTube extraction."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _disable_default_transcript_extractor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent local .env ENABLE_UNOFFICIAL_TRANSCRIPTS=true from hitting live YouTube."""
    from app.workers import video_mode

    monkeypatch.setattr(video_mode, "build_default_transcript_extractor", lambda *_a, **_kw: None)
