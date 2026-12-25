"""Standalone live smoke test for multi-strategy YouTube transcript extraction.

Makes NO database writes and prints NO transcript text or secrets — only provider,
counts, quality classification, and first/last timestamps.

Usage:
    python scripts/smoke_transcript_extraction.py <youtube_video_id>
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.transcripts.extraction import (  # noqa: E402
    ExtractionError,
    NodeExtractorRunner,
    OEmbedClient,
    PythonTranscriptApiStrategy,
    YoutubeiJsStrategy,
    YoutubeTranscriptStrategy,
    validate_extracted,
)


async def _main(video_id: str) -> int:
    runner = NodeExtractorRunner()
    strategies = [
        YoutubeiJsStrategy(runner),
        YoutubeTranscriptStrategy(runner),
        PythonTranscriptApiStrategy(),
    ]
    for strat in strategies:
        try:
            raw = await strat.extract(video_id, language="en")
            validated, quality = validate_extracted(raw, expected_video_id=video_id)
            first_ts = validated.transcript_segments[0].start_time
            last_seg = validated.transcript_segments[-1]
            last_ts = round(last_seg.start_time + last_seg.duration, 3)
            print(
                f"[OK] {strat.name}: lang={validated.language} "
                f"quality={quality.classification} segments={quality.segment_count} "
                f"words={quality.word_count} first={first_ts}s last={last_ts}s "
                f"chapters={len(validated.chapters)} duration={validated.duration_seconds}"
            )
        except ExtractionError as exc:
            print(
                f"[FAIL] {strat.name}: code={exc.code} category={exc.category} "
                f"msg={exc.message[:160]}"
            )

    meta, status = await OEmbedClient().fetch_metadata(video_id)
    if meta:
        print(f"[OK] oembed: status={status} title={meta.title!r} author={meta.author!r}")
    else:
        print(f"[FAIL] oembed: status={status}")
    return 0


if __name__ == "__main__":
    vid = sys.argv[1] if len(sys.argv) > 1 else "dQw4w9WgXcQ"
    raise SystemExit(asyncio.run(_main(vid)))
