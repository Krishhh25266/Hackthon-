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

## Phase 2: authentication, schema, tenant isolation (implemented)

### Request path

```
Authorization: Bearer <Supabase access token>
  → SupabaseJWTVerifier (app/core/security.py)
      signature via JWKS {SUPABASE_URL}/auth/v1/.well-known/jwks.json (ES256/RS256),
      HS256 only if SUPABASE_JWT_SECRET is set; exp, iss, aud=authenticated,
      sub is a UUID, role=authenticated, anonymous users rejected by default
  → get_tenant_session (app/api/deps.py)
      BEGIN; set_config('request.jwt.claims', <verified claims>, true);
             set_config('role', 'authenticated', true)
  → require_company_role(min_role)
      membership lookup; non-member → 404, insufficient role → 403
  → handler → repositories (queries also filtered by RLS) → COMMIT
```

### Two layers of tenant isolation

1. **Application:** `require_company_role` runs before any company-scoped handler.
   A `company_id` from the client is never trusted on its own.
2. **Database:** the backend's login role (Supabase: `postgres`) bypasses RLS, so
   user requests do **not** run as that role. Each request transaction switches to
   `authenticated` and carries the verified claims, exactly as Supabase's Data API
   does, so `auth.uid()` and every RLS policy apply to backend queries too. Both
   settings are transaction-local and cannot leak to the next user of a pooled
   connection (a test checks this).
3. **Integrity:** child tables use composite foreign keys `(x_id, company_id)`, so
   a row can never reference another company's data, even under `service_role`.

`Database.service_session()` (role `service_role`, bypasses RLS) is reserved for
background jobs, which must scope by `company_id` themselves.

### Roles

`viewer < analyst < admin < owner`. Viewers read; analysts create and update
research data; admins edit the company profile, manage non-owner members and
delete records; owners delete the company and manage owners. The company creator
becomes its owner (trigger), and the last owner cannot leave or be demoted.

### Schema

`supabase/migrations/20261216190000_initial_schema.sql` holds all tables from the
brief, plus `memory_events` (an audit log of Hindsight operations, kept for
observability and to show what memory contributed). Notable choices:

- `evidence.claim_type` (fact / estimate / interpretation / hypothesis) and
  `verification_status`; a `verified` row must have a `source_url`.
- `competitor_snapshots.value` is null with `is_available = false` when data could
  not be found; it is never invented.
- `outcomes.attribution` defaults to `unknown`; `demonstrated_causation` must be set
  deliberately.
- Recommendation scores (impact, feasibility, evidence confidence, strategic fit,
  priority) are constrained to 0–100, and the weights used are stored with each row.
- `anon` has no table privileges. Protected columns (`companies.memory_bank_id`,
  `created_by`, membership `company_id` / `user_id`) cannot be updated by users.
- RLS helpers live in the unexposed `private` schema (`security definer`,
  `search_path = ''`), following Supabase's RLS performance guidance.
- Requires Postgres 15+ (`on delete set null (column)`). Supabase projects qualify.
- Grants are explicit. Since Supabase's 2026 change, new tables are not exposed to the Data
  API automatically; the explicit `authenticated` grants (with RLS) opt these tables in for
  a future frontend, and `anon` gets nothing.

### Testing

`tests/sql/supabase_stub.sql` recreates, **for tests only**, what a Supabase
project provides (roles, `auth.users`, `auth.uid()`). Integration tests marked
`db` apply the real migration to a fresh database and connect as a non-superuser
role, as production does.

### To verify on the real Supabase project

- That the backend's database role may switch to `authenticated` / `service_role`
  (on Supabase, `postgres` normally can). If not, requests fail loudly with
  `permission denied to set role`; they never fall back to bypassing RLS.
- Run the Security and Performance Advisors after applying the migration.

## Phase 3: onboarding API (implemented)

| Endpoint | Minimum role |
|---|---|
| `POST /api/v1/companies` (with optional `competitors`) | any signed-in user (becomes owner) |
| `GET /api/v1/companies` | own memberships only |
| `GET /api/v1/companies/{id}` | viewer |
| `PATCH /api/v1/companies/{id}` | admin |
| `DELETE /api/v1/companies/{id}` | owner |
| `GET /api/v1/companies/{id}/members` | viewer |
| `POST /api/v1/companies/{id}/members` | admin (owner to add an owner) |
| `PATCH /api/v1/companies/{id}/members/{user_id}` | admin (owner when an owner is involved) |
| `DELETE /api/v1/companies/{id}/members/{user_id}` | admin, or any member removing themselves |
| `POST/GET /api/v1/companies/{id}/competitors` | analyst / viewer |
| `GET/PATCH/DELETE /api/v1/competitors/{id}` | viewer / analyst / admin |
| `POST/GET /api/v1/companies/{id}/metrics` | analyst / viewer |
| `DELETE /api/v1/companies/{id}/metrics/{metric_id}` | admin |

Conventions:

- **Layers.** Routes authorize and delegate; services hold the rules (`app/services/`);
  repositories hold queries, always filtered by `company_id` in addition to RLS.
- **Routes without a company in the path** (`/competitors/{id}`) look up the owning company
  from the record, then run the same `authorize_company` check. An inaccessible record and a
  missing one both return the same 404.
- **Transactions.** One transaction per request, committed **before** the response is sent
  (`Depends(get_tenant_session, scope="function")`). FastAPI's default for `yield`
  dependencies commits after sending, which could report success for a failed write. A test
  checks the ordering.
- **Onboarding is atomic.** The company, its owner membership and its competitors are
  created in one transaction.
- **Input.** Request bodies reject unknown fields (`created_by`, `memory_bank_id`, `id`…).
  In a PATCH, an omitted field is left unchanged, and an explicit `null` on a required field
  is rejected. Websites must be http(s) URLs.
- **Database errors** map to safe responses: duplicate → 409, missing reference → 409,
  violated check → 422, privilege → 403. Constraint names and SQL are logged, never returned.
- **Pagination.** `limit` (1–100, default 50) and `offset`; responses carry `total`.
- **Migration `20261216200000_protect_insert_columns.sql`** stops users setting
  `companies.memory_bank_id` on insert through Supabase's Data API. Only the backend assigns it.

## Decisions pending (to verify against current docs before implementing)

- **Rate limiting:** per-user and per-company limits on expensive endpoints (research,
  analysis); in-process limiter first, Redis-backed when Redis is introduced.
- **Background work:** FastAPI background tasks with a `research_runs.status` state machine,
  written so the task body can move to a Celery/RQ worker unchanged.
- **Band AI Desktop:** a development-workflow tool for coordinating coding agents, not a
  runtime dependency. No programmatic integration is planned unless its documented
  capabilities call for one.
