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
| Raw evidence with source URLs | ✅ source of truth | highest-confidence excerpts per run, labelled unverified, with source URL and evidence ID |
| Analyses, recommendations, actions, outcomes | ✅ queryable records | decisions, rationale, results, lessons |
| Live research | ❌ (Tavily/Firecrawl) | ❌ — memory is history, not current fact |

Historical memories are to be re-checked against fresh research before being treated as current
(Phase 6, when analysis consumes memory).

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

## Phase 4: research engine (implemented)

**Flow.** `POST /companies/{id}/research` (analyst+) validates the request, then inserts a
`research_runs` row (`queued`) and returns **202**. A FastAPI background task runs
`ResearchAgent.run`, which moves the run to `running`, plans the search tasks, runs them with
bounded concurrency, and stores each result in its own short transaction. It then sets the final
status. Clients poll `GET /research/{run_id}` and read results from `GET /companies/{id}/evidence`.
The agent only takes run and company IDs and opens its own (service-role) sessions, so it can move
to a worker queue unchanged.

**Providers.** `SearchProvider` and `ExtractionProvider` protocols live in `app/integrations/research/`.
- **Tavily** (`AsyncTavilyClient.search`) handles search, with `topic="news"` and a time range for news.
- **Firecrawl** (`AsyncFirecrawl.scrape`, markdown, main content only) handles extraction of the
  company and competitor websites the user supplied.

The SDK calls and exception classes were checked against the installed `tavily-python 0.8.5` and
`firecrawl-py 4.62.0` source. Their docs sites are not reachable from this environment. SDK errors
become `ResearchProviderError`, with a fixed, user-safe message and a `retryable` flag. Raw SDK
messages are never stored.

**Planning.** Categories depend on the competitor relationship (e.g. market leaders also get
financials and delivery). Industry keywords add categories such as delivery for e-commerce. The
user's own company gets a smaller set. Queries quote the subject's name and add the market.

**Provenance.**
- Every search hit and extracted page is stored in `source_documents`: URL, provider, retrieval
  method, content, SHA-256, publication date, fetched_at.
- Each evidence row links to its source document via `source_document_id` and records the query,
  category and provider.
- All evidence is stored as `claim_type=fact`, `verification_status=unverified`. It is source text,
  not a verified conclusion.
- Website content is flagged `self_reported`.
- Confidence is a heuristic: source-type weight × (0.5 + 0.5 × provider relevance).

**Unavailable data is never filled in.** A query with no results stores nothing and counts in
`stats.searches_empty`. Provider failures are counted and listed in `stats.errors`. The run ends as:
- `completed` when nothing failed,
- `partially_completed` when some calls failed,
- `failed` when all calls failed.

An unexpected exception marks the run `failed` with a generic message, and details go only to the
logs.

**Mock mode** (`RESEARCH_PROVIDER_MODE=mock`, refused in production) uses fake providers. Their
output is labelled `[MOCK DATA — not real research]`, uses `.invalid` URLs and `source_type=mock`,
and has confidence 0. The run records `provider_mode: mock`.

**Safety and limits.**
- Only public http(s) URLs on default ports are fetched or stored. Private, loopback, link-local
  and metadata IPs and internal hostnames are rejected (`app/research/url_safety.py`). Duplicates
  per subject are skipped.
- One active run per company is enforced by a partial unique index, giving 409.
- There is a daily run cap per company (429) and a per-run competitor cap.
- Runs stuck in `queued`/`running` longer than `RESEARCH_STALE_RUN_MINUTES` are marked failed on
  startup and before each new run.
- Without a configured Tavily key (or a Firecrawl key when extraction is requested) the endpoint
  returns **503**. It never falls back to mock data.

**Migration `20261216210000_research_sources.sql`** adds `source_documents` with RLS (members
read, analysts write), `evidence.source_document_id`, and the one-active-run index.

## Phase 5: persistent memory with Hindsight (implemented)

**SDK.** `hindsight-client 1.3.2`, checked against its installed source: `acreate_bank`
(PUT, idempotent), `aretain_batch`, `arecall`, `areflect` and `banks.delete_bank`. The SDK
retries only idempotent reads when the server is at capacity; writes are never retried.
`app/integrations/hindsight_client.py` adapts it to the `MemoryProvider` protocol and maps
errors to `MemoryProviderError` with a fixed, safe message:
- 401/403 → bad credentials,
- 404 → bank missing,
- 429/503 → busy (retryable),
- connection failures → unavailable.

Raw server messages are never returned.

**One bank per company, three layers of isolation** (`app/memory/gateway.py`):
1. Code gets a `CompanyMemory` only for a company it has authorized: through the membership
   check in the API, or as the company that owns the row in background jobs. No request field
   names a bank; unknown fields are rejected.
2. The bank ID is `{HINDSIGHT_BANK_PREFIX}-company-{company_uuid}`. It must equal
   `companies.memory_bank_id` (set only by the backend). On a mismatch the request is
   refused and nothing is sent. Different prefixes keep environments apart on a shared
   server.
3. Every stored memory carries `company:{id}` and `metadata.company_id`:
   - writes without them are refused;
   - recalled memories marked for another company are dropped;
   - a reflection citing one is withheld (`memory_isolation_error`).

   Unmarked memories, such as server-made observations, are judged by their bank.

**What is stored** (`app/memory/records.py`):
| kind | written when | read as |
|---|---|---|
| `company_profile` | onboarding (background) and each research run (`update_mode=replace`) | `user_provided` |
| `research_evidence` | after each non-mock research run: the top `MEMORY_RESEARCH_MAX_ITEMS` by confidence | `unverified_research` |
| `research_run_summary` | with the evidence | `system_record` |
| `user_note` | `POST /memory/notes` | `user_provided` |

Fact type `observation` (consolidated by Hindsight) is labelled `memory_synthesis`.
- Empty profile fields are left out; nothing is filled in.
- Mock research output never enters memory.
- Retain is asynchronous on the server, so runs don't wait on fact extraction.

**API** (`/api/v1/companies/{id}/memory`):
| Endpoint | Role | Purpose |
|---|---|---|
| `GET ""` | viewer | status |
| `POST /recall` | viewer | search memory; can filter by kind, which becomes a tag filter with `any_strict` |
| `POST /reflect` | analyst | answer from memory; labelled `answer_type: interpretation`, with the memories it was based on |
| `POST /notes` | analyst | add a team note (202) |
| `GET /events` | viewer | audit log |

Without `HINDSIGHT_BASE_URL` these return 503; there is no mock memory. Production refuses to
start without it.

**Failure handling.**
- Onboarding never fails because of memory: a failed provision is audited and retried on first
  use.
- A bank missing on the server (for example after a reset) is recreated once, under the same ID,
  and the call retried.
- A memory failure during research is recorded in `stats.memory` and `memory_events`; the
  research status is unchanged.
- Deleting a company deletes its bank (best effort, after commit).

**Audit.** `memory_events` records operation, outcome, latency, counts, operation IDs and
the entity (for example a research run). It never stores memory content or query text.

**Testing.** `tests/fake_hindsight.py` serves the Hindsight REST routes over real HTTP, so
the real SDK runs end to end. Tests cover:
- request shapes,
- error mapping,
- cross-company leakage,
- planted foreign memories,
- mismatched banks and recovery from a missing bank,
- memory during research (retained, outage, mock),
- roles and the audit contents.

A mutation check confirmed that disabling the foreign-memory filter makes the suite fail. No
real Hindsight server was available here: it needs an LLM key and model downloads this
environment cannot reach.

## Decisions pending (to verify against current docs before implementing)

- **Rate limiting:** research has a database-backed daily cap per company. Per-user request
  rate limiting for other expensive endpoints (analysis) is still open.
- **Band AI Desktop:** a development-workflow tool for coordinating coding agents, not a
  runtime dependency. No programmatic integration is planned unless its documented
  capabilities call for one.
