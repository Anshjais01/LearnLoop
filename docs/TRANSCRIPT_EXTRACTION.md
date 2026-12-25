# Multi-Strategy YouTube Transcript Extraction

Kramet Learn uses a **transcript-first** extraction pipeline gated behind `ENABLE_UNOFFICIAL_TRANSCRIPTS` (default `false`). When a validated transcript is available, jobs run through the existing `PipelineRunner` (enabling both Gemini and non-Gemini BYOK providers such as Groq and OpenAI). Whenever extraction fails or returns no usable transcript, jobs fall back transparently to the existing Gemini direct-video pipeline.

> **Product Note:** Flashcards are not currently implemented in the Kramet Learn backend or frontend. This pipeline preserves courses, playlists, topics, subtopics, lessons, notes, quizzes, schedules, and existing API response contracts.

---

## Architecture & Strategy Order

For each video in `run_gemini_video_course`:

1. **User-supplied transcript check (strict priority):** `UPLOAD_SRT`, `UPLOAD_VTT`, `UPLOAD_TEXT`, and `MANUAL_PASTE` rows always take precedence over `UNOFFICIAL` rows.
2. **Existing unofficial per-user transcript row:** Reused if present.
3. **Multi-strategy extraction** (only when `ENABLE_UNOFFICIAL_TRANSCRIPTS=true`):
   - **Shared cache (`youtube_transcript_cache`):** Keyed by `(youtube_video_id, language)`. Positive hits never expire; negative entries expire by failure category.
   - **Distributed lock:** In-process `asyncio.Lock` + Valkey lock (`kl:tx-lock:{video_id}:{language}`, TTL 150s, Lua compare-and-delete). Degrades to in-process lock + DB unique constraint if Valkey is unreachable.
   - **Strategy 1 — `youtubei.js@18.3.0`** (isolated Node subprocess): Retrieves metadata, chapters, and transcript segments (`TranscriptSegment.start_ms`/`end_ms` converted to seconds). Maps requested ISO language codes to display titles via `info.captions.caption_tracks` before calling `selectLanguage()`.
   - **Strategy 2 — `youtube-transcript@1.3.1`** (isolated Node subprocess): Wraps `config.fetch` to (a) detect `srv3` (`<p t="ms">`) vs classic (`<text start="s">`) XML units deterministically and (b) capture HTTP 429 / captcha responses that the library otherwise swallows on its InnerTube path. Supports exact-then-prefix language fallback (`en` → `en-US`).
   - **Strategy 3 — Python `youtube-transcript-api`** (existing fallback adapter): Kept intact as a third fallback.
   - **Metadata fallback — YouTube oEmbed:** Lightweight `GET https://www.youtube.com/oembed` (`follow_redirects=False`). **Never** treated as a transcript.
4. **Gemini direct-video fallback:** If all transcript strategies fail (or under `TRANSCRIPT_PARTIAL_POLICY=prefer_video` for incomplete transcripts when the primary LLM has `supports_video_url=True`), the job proceeds unchanged to `VideoAnalysisRunner`. Non-Gemini providers raise the existing `llm_video_provider_required` error only when no usable transcript exists.

### Subprocess Security
- Executed via `asyncio.create_subprocess_exec(node_bin, "--max-old-space-size=256", extract_mjs)` — **no shell**.
- Request payload passed strictly on **stdin** (max 4 KB), never argv.
- `video_id` validated against `^[A-Za-z0-9_-]{11}$` in both Python and Node.
- Minimal scrubbed environment (`PATH`, `SYSTEMROOT`, `TEMP`, `TMP`, `HOME`, `PATHEXT`, `COMSPEC`, `NODE_ENV=production`) — no API keys or DB URLs reach Node.
- 45s timeout with `proc.kill()` + `wait()`, 16 MB stdout hard cap, stderr sanitized and capped at 500 chars.
- Transcript text is never logged.

---

## Multi-Signal Quality Validation

Coverage below 50% alone **never** rejects a transcript. Real `video.duration_seconds` is passed (`None` when unknown/0 — never the synthetic 600s fallback).

| Classification | Triggers | Behavior |
|---|---|---|
| **invalid** | 0 segments, `video_id` mismatch, words `< TRANSCRIPT_MIN_WORDS` (30), duplicate ratio `> TRANSCRIPT_MAX_DUPLICATE_RATIO` (0.5), valid-timestamp ratio `< TRANSCRIPT_MIN_VALID_TIMESTAMP_RATIO` (0.9) | Rejected; tries next provider |
| **incomplete** | Coverage `< TRANSCRIPT_PARTIAL_COVERAGE` (0.5), max gap `> max(TRANSCRIPT_MAX_GAP_SECONDS (300), 20% duration)`, or WPM `< TRANSCRIPT_MIN_WPM` (20) | Tries remaining providers once; picks best result; routed per `TRANSCRIPT_PARTIAL_POLICY` |
| **valid** | None of the above | Cached and passed to `PipelineRunner` |

---

## Differentiated Failure Caching

Single-provider failures are **never** stored as proof that a video has no transcript.

| Category | Scope | TTL | Notes |
|---|---|---|---|
| `video_permanent` | PostgreSQL (`youtube_transcript_cache`) | 24h | Requires provider `video_unavailable` **and** oEmbed `401`/`403`/`404` |
| `restricted` | PostgreSQL | 24h | Age- or region-restricted |
| `no_captions` | PostgreSQL | 12h | Requires attempted providers to agree with zero transient errors |
| `invalid_quality` | PostgreSQL | 6h | Requires attempted providers to agree on invalid quality |
| `rate_limited` / `bot_check` | Valkey (`kl:tx-cooldown:{provider}`) | 15m → 30m → 60m | Skips provider globally, never cached per video |
| `provider_broken` | Valkey circuit breaker | 5m after 3 consecutive | Skips broken provider globally |
| `transient` (`timeout`, `network_error`) | Not cached | — | Up to 2 attempts, backoff 1s → 2s + ≤25% jitter |

User-initiated retries (`POST /api/v1/jobs/{id}/retry`) set private checkpoint flag `transcript_force_refresh: true` (excluded from public responses) to bypass negative cache entries older than 10 minutes once.

---

## Local Setup

Requires **Node.js >= 20** (transitive dependency `meriyah@7.4.7` requires `>=20.0.0`).

```powershell
cd backend/extractor
npm ci --ignore-scripts
npm test
```

Verified npm dependencies (`npm audit --omit=dev` → 0 vulnerabilities; no `preinstall`/`install`/`postinstall` scripts):
- `youtubei.js`: `18.3.0` (`@bufbuild/protobuf@2.17.0`, `fflate@0.8.4`, `meriyah@7.4.7`)
- `youtube-transcript`: `1.3.1` (zero dependencies)

### Database Migration (`0004_youtube_transcript_cache`)
Apply migration `0004` to PostgreSQL/Aiven **only after reviewing the SQL**:

```powershell
cd backend
# Inspect SQL offline first
alembic -x "db_url=postgresql+psycopg://u:p@localhost/db" upgrade 0003_byok_rotation_lifecycle:0004_youtube_transcript_cache --sql
# Apply when explicitly approved
alembic upgrade head
```

If the table does not exist yet, `TranscriptCacheRepository` logs one warning, disables DB caching for that process, and continues without crashing jobs.

---

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_UNOFFICIAL_TRANSCRIPTS` | `false` | Gate for unofficial extraction strategies |
| `INLINE_JOB_EXECUTION` | `true` | Set `false` on Azure API replicas when running a dedicated worker |
| `NODE_BINARY` | `node` | Path to Node.js >= 20 executable |
| `TRANSCRIPT_EXTRACTOR_DIR` | `backend/extractor` | Override extractor directory |
| `TRANSCRIPT_EXTRACTOR_TIMEOUT_SECONDS` | `45` | Subprocess timeout per attempt |
| `TRANSCRIPT_MIN_WORDS` | `30` | Invalid floor |
| `TRANSCRIPT_MAX_DUPLICATE_RATIO` | `0.5` | Invalid ceiling |
| `TRANSCRIPT_MIN_VALID_TIMESTAMP_RATIO` | `0.9` | Invalid floor |
| `TRANSCRIPT_PARTIAL_COVERAGE` | `0.5` | Incomplete signal only |
| `TRANSCRIPT_MAX_GAP_SECONDS` | `300` | Incomplete gap threshold |
| `TRANSCRIPT_MIN_WPM` | `20` | Incomplete WPM threshold |
| `TRANSCRIPT_PARTIAL_POLICY` | `prefer_video` | `prefer_video` or `accept` |

---

## Azure Deployment (Container Apps Recommended)

Use the single pinned Bookworm image (`backend/Dockerfile`: `node:20-bookworm-slim` builder + `python:3.12-slim-bookworm` runtime) deployed as **two separate Azure Container Apps**:

| Container App | Startup Command | Ingress | Replicas | Probes | Env |
|---|---|---|---|---|---|
| `kramet-api` | `uvicorn app.main:app --host 0.0.0.0 --port 8000` | External HTTPS (port 8000) | 1–N | HTTP readiness & liveness on `GET /api/health` | `INLINE_JOB_EXECUTION=false` |
| `kramet-worker` | `python -m app.workers.job_worker` | **Disabled** (no public endpoint) | **`min=1, max=1`** | None | `ENABLE_UNOFFICIAL_TRANSCRIPTS=true` (optional) |

A startup warning is logged if `INLINE_JOB_EXECUTION=true` in `staging` or `production`.

*Alternative (App Service code deploy):* Confirm `node --version` >= 20 over SSH, set `NODE_BINARY`, and run the worker in a separate App Service / WebJob with `WEBSITES_PORT` unset.

---

## Troubleshooting & Known Limitations

- **`extractor_unavailable`:** Ensure `node` >= 20 is installed and `npm ci --ignore-scripts` was run in `backend/extractor`.
- **Cloud IP blocking (high risk):** YouTube frequently blocks datacenter/Azure IPs with HTTP 429 or bot checks. Cooldowns prevent hammering, and Gemini direct-video remains available as fallback.
- **Unofficial API breakage (high risk):** Both `youtubei.js` and `youtube-transcript` use undocumented YouTube endpoints and may break when YouTube changes responses.
- **ToS compliance:** Unofficial extraction stays opt-in via `ENABLE_UNOFFICIAL_TRANSCRIPTS=false` by default.
- **Private / members-only videos:** Never accessible without user cookies/auth (intentionally unsupported).
- **Worker restart during extraction:** A 30s Container Apps shutdown grace period may interrupt a 45s extraction; `recover_stale_jobs` (`stale_after_seconds=300`) and per-video checkpoints safely resume the job.
