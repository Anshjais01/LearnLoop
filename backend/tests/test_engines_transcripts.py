"""Tests for SRT, VTT, plain text parsers, hashing, and unofficial stub."""

from __future__ import annotations

import pytest
from app.services.transcripts import (
    ClearDisabledError,
    TranscriptParseError,
    UnofficialTranscriptProvider,
    compute_transcript_hash,
    detect_and_parse,
    parse_plain_text,
    parse_srt,
    parse_vtt,
)


def test_parse_srt_extracts_timestamps_and_strips_tags() -> None:
    srt = """1
00:00:00,500 --> 00:00:04,250
<i>Welcome</i> to LearnLoop.

2
00:00:04,250 --> 00:00:09,000
Today we study
dynamic programming.
"""
    data = parse_srt(srt)
    assert data.has_timestamps is True
    assert data.source == "srt"
    assert len(data.segments) == 2
    assert data.segments[0].start_seconds == 0.5
    assert data.segments[0].end_seconds == 4.25
    assert data.segments[0].text == "Welcome to LearnLoop."
    assert data.segments[1].text == "Today we study dynamic programming."
    assert data.duration_seconds == 9.0
    assert data.transcript_hash == compute_transcript_hash(data.full_text)


def test_parse_vtt_handles_header_notes_and_cue_settings() -> None:
    vtt = """WEBVTT

NOTE This is a comment block

00:00.000 --> 00:05.500 align:start position:0%
First <c>caption</c> line.

00:05.000 --> 00:08.000
First caption line.

00:08.000 --> 00:12.000
Second caption line.
"""
    data = parse_vtt(vtt)
    assert data.has_timestamps is True
    assert data.source == "vtt"
    assert len(data.segments) == 2
    assert data.segments[0].text == "First caption line."
    assert data.segments[0].end_seconds == 8.0
    assert data.segments[1].start_seconds == 8.0
    assert data.duration_seconds == 12.0


def test_parse_plain_text_never_fabricates_timestamps() -> None:
    text = """First paragraph explaining gradient descent.

Second paragraph covering learning rates.
"""
    data = parse_plain_text(text)
    assert data.has_timestamps is False
    assert data.duration_seconds is None
    assert data.source == "plain_text"
    assert len(data.segments) == 2
    for seg in data.segments:
        assert seg.start_seconds is None
        assert seg.end_seconds is None


def test_detect_and_parse_routes_correctly() -> None:
    plain = detect_and_parse("Just a plain lecture transcript.", filename="notes.txt")
    assert plain.has_timestamps is False

    vtt = detect_and_parse(
        "WEBVTT\n\n00:00.000 --> 00:02.000\nHello world.",
        filename="captions.vtt",
    )
    assert vtt.has_timestamps is True
    assert vtt.source == "vtt"


def test_empty_transcript_raises() -> None:
    with pytest.raises(TranscriptParseError):
        parse_srt("   ")
    with pytest.raises(TranscriptParseError):
        parse_vtt("")
    with pytest.raises(TranscriptParseError):
        parse_plain_text("\n\n")


def test_compute_transcript_hash_normalizes_whitespace() -> None:
    assert compute_transcript_hash("hello   world\n") == compute_transcript_hash("hello world")


@pytest.mark.asyncio
async def test_unofficial_provider_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENABLE_UNOFFICIAL_TRANSCRIPTS", "false")
    provider = UnofficialTranscriptProvider()
    with pytest.raises(ClearDisabledError) as exc_info:
        await provider.fetch("dQw4w9WgXcQ")
    assert "Terms of Service" in str(exc_info.value)
