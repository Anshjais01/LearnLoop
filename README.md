# Kramet Learn

Kramet Learn turns long-form YouTube lectures and playlists into structured, topic-boundary daily study plans—complete with timestamped notes, evidence-verified quizzes, a grounded course assistant, and timezone-aware streaks.

- **Frontend:** React 18, TypeScript (strict), Vite 6, Tailwind CSS v3, TanStack Query, Zustand, Recharts (`frontend/`)
- **Backend:** Python 3.12+ (FastAPI, SQLAlchemy 2.0, Alembic, Pydantic v2, Argon2id + JWT + rotating HTTP-only refresh cookies) inside a virtual environment (`backend/.venv`)
- **Database & Cache:** PostgreSQL 16 + Redis 7 via `docker-compose.yml` (SQLite is supported for fast local tests)
- **Design System:** "Paper & Ink" (`frontend/src/styles/tokens.css`) — warm paper light mode and warm charcoal dark mode, Fraunces + Geist + Geist Mono

---

## Repository Layout

```text
.
├── docker-compose.yml        # Postgres 16 + Redis 7 with healthchecks
├── .env.example              # Environment variable template (no real secrets)
├── backend/
│   ├── pyproject.toml        # uv / Python 3.12+ dependencies & tool config
│   ├── alembic.ini           # Database migrations config
│   ├── alembic/              # Initial 27-table schema migration
│   ├── app/
│   │   ├── core/             # Settings, SQLAlchemy DB, Argon2/JWT/CSRF, errors
│   │   ├── models/           # 27 SQLAlchemy 2.x models with strict FKs & checks
│   │   ├── schemas/          # Pydantic v2 request/response contracts
│   │   ├── repositories/     # user_id-scoped data access layer
│   │   ├── services/         # YouTube, transcripts, LLM, pipeline, scheduler, progress, assistant
│   │   ├── workers/          # Resumable DB-backed job worker (processing_jobs)
│   │   └── api/              # FastAPI routers & dependencies (/api/v1, /api/health)
│   └── tests/                # pytest + Hypothesis unit, API, and isolation tests
└── frontend/
    ├── src/styles/           # Paper & Ink CSS tokens & base styles
    ├── src/components/ui/    # Button, Input, Card, Chip, Tabs, Dialog, BrandLogo, ThemeToggle
    ├── src/components/learn/ # LectureTape, DayCard, TimestampChip, MarkerNote, LoopProgressRing, StreakHeatmap, GoalCelebration
    ├── src/features/         # Modular page features (incl. landing/)
    ├── src/pages/            # Landing, StaticPage, auth, dashboard, course, player, analytics, settings
    └── src/test/             # Vitest + React Testing Library tests
```

---

## Prerequisites

- **Python 3.12+** (or [`uv`](https://docs.astral.sh/uv/), which installs and manages Python and `backend/.venv` automatically)
- **Node.js 20+** and `npm`
- **Docker** (for Postgres 16 and Redis 7)

---

## Environment Variables

Copy `.env.example` to `.env` at the repo root (never commit `.env`):

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

| Variable | Default / Example | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://learnloop:learnloop@localhost:5432/learnloop` | SQLAlchemy connection string (Postgres 16 in production, `sqlite:///./dev.db` for quick local runs) |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis 7 URL for rate limiting / caching infrastructure |
| `JWT_SECRET` | *(change in prod, 32+ random chars)* | Signing secret for JWT access tokens |
| `FRONTEND_ORIGIN` | `http://localhost:5173` | Allowed CORS origin for the Vite frontend |
| `ANTHROPIC_API_KEY` | *(empty)* | Required for live AI outline extraction, notes, quizzes, and assistant. Returns an explicit `503` error when unset—never fakes output |
| `ANTHROPIC_MODEL` | `claude-sonnet-4-5` | Anthropic Claude model identifier |
| `YOUTUBE_API_KEY` | *(empty)* | Required for fetching live YouTube Data API v3 metadata (title, duration, description chapters). Returns a clear error when unset |
| `ENABLE_UNOFFICIAL_TRANSCRIPTS` | `false` | Disabled by default to respect YouTube ToS (see compliance section below) |

---

## Quick Start

### 1. Start PostgreSQL 16 and Redis 7

```powershell
docker compose up -d
docker compose ps
```

Wait until both `learnloop-postgres` and `learnloop-redis` report `healthy`.

### 2. Backend Setup (`backend/.venv` and `uv run`)

#### Windows PowerShell

```powershell
cd backend

# Option A: Using uv (creates backend\.venv automatically)
uv sync
. .\.venv\Scripts\Activate.ps1

# Verify virtualenv Python
python --version
```

> If `uv` is installed at `%USERPROFILE%\.local\bin\uv.exe` and not on your `PATH`, invoke it directly (e.g. `$env:USERPROFILE\.local\bin\uv.exe sync`).

#### macOS / Linux

```bash
cd backend
uv sync
source .venv/bin/activate
python --version
```

### 3. Run Alembic Migrations

From `backend/` (using activated `.venv` or `uv run`):

```powershell
# Postgres (uses DATABASE_URL from .env / environment)
uv run alembic upgrade head

# Or quick SQLite local database without Docker
uv run alembic -x db_url=sqlite:///./dev.db upgrade head
```

### 4. Start the Backend API Server

From `backend/`:

```powershell
# With activated virtualenv
uvicorn app.main:app --reload --port 8000

# Or via uv run
uv run uvicorn app.main:app --reload --port 8000
```

Health checks:
- `GET http://localhost:8000/api/health`
- `GET http://localhost:8000/api/health/config` (reports which integrations are configured without exposing secret values)

### 5. Run the Background Job Worker

Course processing jobs live in the `processing_jobs` table so runs are resumable across restarts. Run the standalone polling worker in a second terminal from `backend/` (press `Ctrl+C` for graceful shutdown):

#### Windows PowerShell

```powershell
cd backend
. .\.venv\Scripts\Activate.ps1
python -m app.workers.job_worker
```

#### macOS / Linux

```bash
cd backend
uv run python -m app.workers.job_worker
```

### 6. Start the Frontend Dev Server

In a separate terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`.

---

## YouTube Terms of Service & Transcript Compliance

Kramet Learn is built to respect YouTube's Terms of Service:

- **Playback:** Uses the official YouTube IFrame Player API embed. Kramet Learn never downloads, caches, or redistributes video/audio streams.
- **Metadata:** Uses the official YouTube Data API v3 (`YOUTUBE_API_KEY`). Private, deleted, region-blocked, live, and age-restricted videos return distinct, recoverable error messages.
- **Transcripts:** Unofficial multi-strategy transcript extraction (`youtubei.js` → `youtube-transcript` → Python `youtube-transcript-api`, with oEmbed metadata fallback and Gemini direct-video fallback) is **disabled by default** (`ENABLE_UNOFFICIAL_TRANSCRIPTS=false`). See [docs/TRANSCRIPT_EXTRACTION.md](docs/TRANSCRIPT_EXTRACTION.md) for setup, Node.js requirements, Azure deployment, and limitations.
- **User-supplied transcripts:** When captions are unavailable, users can upload **SRT** or **VTT** files or paste **plain text**. When plain text has no timestamps, Kramet Learn sets `has_timestamps=False` explicitly and never fabricates seek positions.

---

## Testing, Linting & Type Checking

### Backend (from `backend/`)

```powershell
# Using activated venv
pytest
ruff check .
mypy app

# Or via uv run
uv run pytest
uv run ruff check .
uv run mypy app
```

Note: `backend/pyproject.toml` requires Python `>=3.12`. In this environment `uv sync` installs dependencies into `backend/.venv` (e.g. Python 3.14.11).

### Frontend (from `frontend/`)

```powershell
npm test
npm run lint
npm run typecheck
npm run build
```

To run only the landing-page test suite:

```powershell
npm test -- landing
```

---

## Known Limitations

- **Live AI & metadata require keys:** Without `ANTHROPIC_API_KEY` and `YOUTUBE_API_KEY`, course creation returns explicit HTTP `503` / configuration errors instead of synthetic results.
- **Official YouTube caption downloads:** YouTube's official Data API only allows downloading caption tracks for videos owned by the authenticated channel. For third-party lectures, users should upload an SRT/VTT file or paste a transcript they have permission to use.
- **Plain-text transcripts:** Pasted text without timecodes supports outlines, summaries, and Q&A, but disables fabricated timestamp seeking (`has_timestamps=False`).
- **Landing page preview:** The marketing preview on `/` uses an explicitly labeled static **Sample course** so visitors can explore the Paper & Ink components before signing up; authenticated app views never display sample or fake data.
- **Single-process local worker:** The default job worker polls `processing_jobs` directly in SQLite/Postgres rather than dispatching to a separate distributed broker (e.g. Celery/RQ). Redis 7 is provisioned for rate limiting and future queue/cache expansion.
