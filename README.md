# BusinessEdge AI

AI-powered competitive intelligence and business growth platform.

> Tell us about your business. We'll show you who is outperforming you, why they're winning,
> where the opportunity is, and what to do next.

## Repository layout

```
backend/            FastAPI service (Python 3.12+)
  app/
    api/            HTTP layer: health + versioned /api/v1 routers
    core/           config, logging, middleware, errors (security in Phase 2)
    db/             SQLAlchemy models + repositories (Phase 2)
    schemas/        Pydantic request/response models
    services/       business logic (kept out of route handlers)
    agents/         research and analysis orchestration (background jobs)
    integrations/   provider clients: Tavily, Firecrawl, Hindsight, OpenAI
    intelligence/   structured-output schemas, prompts, grounding validators, priority scoring
    execution/      recommendation and action lifecycle rules, outcome arithmetic
    memory/         per-company memory: bank naming, records, isolation gateway
  tests/
frontend/           React + Vite web app (Supabase sign-in, calls the backend API)
supabase/migrations SQL migrations incl. RLS policies (Phase 2)
docs/               architecture and roadmap
```

## Local development

```bash
cd backend
uv venv -p 3.12 .venv            # or: python3.12 -m venv .venv
uv pip install -p .venv/bin/python -r requirements-dev.txt
cp .env.example .env             # then fill in values; .env is git-ignored
.venv/bin/uvicorn app.main:app --reload
```

- Liveness: `GET /health`
- Readiness (database reachable, roles and migrations in place; booleans only): `GET /health/ready`
- Current user and memberships: `GET /api/v1/me` (Supabase access token required)
- OpenAPI docs (disabled in production): `http://localhost:8000/docs`

Tests and lint (coverage floor 90%, configured in `pyproject.toml`):

```bash
cd backend && .venv/bin/python -m pytest --cov && .venv/bin/ruff check . && .venv/bin/ruff format --check .
```

Database integration tests (RLS, tenant isolation, auth end to end) need a disposable
Postgres 15+ and are skipped without one:

```bash
cd backend && scripts/local_test_db.sh start
TEST_DATABASE_ADMIN_URL=postgresql://postgres@localhost:54329/postgres .venv/bin/python -m pytest
```

Apply the schema to Supabase in filename order, as described in
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) (Supabase CLI `db push`, or the SQL editor).

### Frontend

```bash
cd frontend
npm install
cp .env.example .env             # VITE_API_URL, VITE_SUPABASE_URL, VITE_SUPABASE_PUBLISHABLE_KEY
npm run dev                      # http://localhost:5173
```

Run the backend alongside it, with `http://localhost:5173` in its `CORS_ALLOWED_ORIGINS`
(the default in `backend/.env.example`). Users sign in with Supabase email and password;
the app sends their access token to the backend on every request. Only the Supabase
publishable (anon) key goes in `frontend/.env`, never the secret key.

## Docker and deployment

```bash
cd backend && docker build -t businessedge-backend . && \
  docker run -p 8000:8000 --env-file .env businessedge-backend
```

The image runs as a non-root user with `APP_ENV=production` and JSON logs by default; in
production it refuses to start without Supabase, the database (with TLS) and Hindsight
configured. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the Supabase setup, health
checks, scaling notes and the release checklist. CI: `.github/workflows/backend.yml`.
