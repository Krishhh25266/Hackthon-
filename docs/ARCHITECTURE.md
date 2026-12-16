# Architecture

## Principles

1. **Separation of concerns.** Routes validate and delegate; services hold business logic;
   repositories hold queries; integrations wrap third-party SDKs behind interfaces.
2. **No fabricated data.** An unconfigured integration raises `ConfigurationError`
   (HTTP 503, code `integration_not_configured`). Any mock provider must be explicitly
   labelled and only selectable outside production.
3. **Provenance everywhere.** Raw evidence → normalized metrics → derived assessments are
   stored separately, and every score references the evidence it came from.
4. **Tenant isolation by default.** Every tenant-owned row carries `company_id`; every
   request is authorized against `company_members`; every Hindsight bank is per company.

## Storage responsibilities

| Concern | PostgreSQL (Supabase) | Hindsight |
|---|---|---|
| Companies, members, competitors, metrics | ✅ source of truth | context summary only |
| Raw evidence with source URLs | ✅ | verified, meaningful observations (with provenance) |
| Analyses, recommendations, actions, outcomes | ✅ queryable records | decisions, rationale, results, lessons |
| Live research | ❌ (Tavily/Firecrawl) | ❌ — memory is history, not current fact |

Historical memories are re-verified against fresh research before being treated as current.

## Phase 1 foundation (implemented)

- `app/core/config.py` — Pydantic Settings; secrets are `SecretStr`; blank values mean
  "not configured"; production refuses `APP_DEBUG=true` and wildcard CORS.
- `app/core/exceptions.py` — typed errors and one JSON error envelope
  `{"error": {code, message, details, request_id}}`; unhandled errors never leak internals.
- `app/core/middleware.py` — request IDs (client `X-Request-ID` accepted only if well-formed)
  and structured access logs.
- `app/core/logging.py` — structlog; JSON in deployed environments.
- CORS — explicit allow-list; credentials only when no wildcard is present.

## Decisions pending (to verify against current docs before implementing)

- **DB access (Phase 2):** SQLAlchemy 2.x async + asyncpg directly against Supabase Postgres,
  with SQL migrations in `supabase/migrations/` (RLS policies live in SQL, which Alembic
  handles poorly). The backend's DB role bypasses RLS, so authorization is enforced in the
  service layer *and* RLS protects any direct client access through Supabase's APIs.
- **Auth (Phase 2):** verify Supabase access-token JWTs (signing keys / JWKS) in a FastAPI
  dependency; resolve the user's company role from `company_members` on every
  company-scoped request.
- **Rate limiting:** per-user and per-company limits on expensive endpoints (research,
  analysis); in-process limiter first, Redis-backed when Redis is introduced.
- **Background work:** FastAPI background tasks with a `research_runs.status` state machine,
  written so the task body can move to a Celery/RQ worker unchanged.
- **Band AI Desktop:** a development-workflow tool for coordinating coding agents, not a
  runtime dependency. No programmatic integration is planned unless its documented
  capabilities call for one.
