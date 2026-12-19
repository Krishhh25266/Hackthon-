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

## Phase 6: intelligence engine (implemented)

**SDK.** `openai 3.72.0`, checked against its installed source. `AsyncOpenAI.responses.parse`
with `text_format=<Pydantic model>` sends a strict JSON-schema Structured Output and returns
`output_parsed`. Calls use `store=False`, so the provider does not keep responses.
`app/integrations/openai_client.py` adapts it to the `LLMProvider` protocol. It maps every
SDK error to `LLMError` with a fixed, safe message:
- auth/permission → bad credentials,
- 429 → rate limited (retryable),
- 5xx, timeout, connection → unavailable (retryable),
- 400 → refused,
- output cut off, filtered, incomplete, or a refusal/empty parse → reported as such.

Provider messages are never returned. Without `OPENAI_API_KEY` **and** `OPENAI_MODEL` the
analysis endpoint returns 503. No model name is hard-coded.

**Pipeline** (`app/agents/analysis_agent.py`, background task, service-role session). It
runs on the evidence of one research run, by default the latest completed one:
1. **Evidence pack.** Up to `ANALYSIS_MAX_EVIDENCE_ITEMS` excerpts, balanced round-robin
   across the company and each competitor, highest confidence first. The model sees aliases
   only: `E1…` for evidence, `SELF` for the company, `C1…` for competitors. Database IDs
   never reach it.
2. **Benchmark extraction:** one call per subject that has evidence, three at a time.
   Accepted values become `competitor_snapshots`. Dimensions the model reports as unsupported
   are stored as `is_available = false` with `value = NULL`. A missing value is never a zero.
3. **Gap analysis:** comparisons, gaps, opportunities and explicitly unavailable data.
4. **Strategy:** up to `max_recommendations` (1–10) recommendations, each scored.
5. **Memory.** Before the run, earlier profile, notes, run summaries, analyses and
   recommendations are recalled as *historical context*: flagged `may_be_outdated` after 90
   days, and not citable as evidence. After the run, the summary, gaps and recommendations are
   retained as `analysis_summary` / `recommendation` (provenance `ai_interpretation`).

**Grounding: the model's output is checked, not trusted** (`app/intelligence/grounding.py`):
- An extracted value needs a `supporting_quote`, found verbatim (case/space-insensitive,
  at least 6 characters) in a cited excerpt *about the same subject*. Any number it states
  must appear in that quote. Otherwise it is rejected and counted in
  `stats.extraction.rejections`.
- Unknown evidence or competitor aliases are dropped.
- A gap or opportunity left with no valid evidence is relabelled `hypothesis`
  (`evidence_backed: false`).
- Values are stored with `verification: unverified`. Normalized scores exist only for
  unambiguous units (ratings out of 5 or 10, percentages).

**Priority** = 0.4 × Impact + 0.3 × Feasibility + 0.2 × Evidence Confidence + 0.1 × Strategic Fit.
- Impact, feasibility and strategic fit are the model's 0–100 estimates, clamped, with their
  reasoning stored in `scoring_weights`.
- **Evidence confidence is computed, not asked for.** It is 100 × the mean confidence of the
  cited evidence (including that of the linked gaps), × 0.75 if every item comes from one
  source host, and 0 with no evidence. Unsupported ideas therefore rank lower.
- `priority_score` is computed by the trigger `recommendations_priority` on insert and update.
  Values supplied by clients are overwritten, and any missing factor gives NULL. The Python
  `priority()` mirrors it, and the tests check that both agree.

**Writes.** `authenticated` has no INSERT/UPDATE on `gap_analyses`,
`competitor_snapshots` or `recommendations`: analysis output is written only by the backend
through the service role. Members still read their own rows under RLS. A partial unique
index allows one queued/running analysis per company (409). There is a daily cap per company
(429). Runs left queued or running past `ANALYSIS_STALE_RUN_MINUTES` are marked failed at
startup and before each new analysis.

**Statuses.**
- `failed`: no evidence, gap analysis failed, or an internal error.
- `partially_completed`: an extraction call or the strategy step failed. Gaps are kept.
- `completed`.

`stats` records evidence counts, validation results, per-stage errors, LLM calls and tokens,
and the memory outcome.

**API** (`/api/v1`):
| Endpoint | Role | Purpose |
|---|---|---|
| `POST /companies/{id}/analyses` | analyst | start (202); `research_run_id` must belong to the company |
| `GET /companies/{id}/analyses` | viewer | list |
| `GET /analyses/{id}` | viewer | summary, comparisons, gaps, opportunities, memory context, stats |
| `GET /companies/{id}/recommendations` | viewer | highest priority first; filter by `status`, `gap_analysis_id` |
| `GET /recommendations/{id}` | viewer | one recommendation with its factors and evidence IDs |
| `GET /companies/{id}/benchmarks` | viewer | latest snapshot per competitor × dimension × metric |

Records of other companies return 404.

**Testing.**
- `tests/test_intelligence_units.py`: formula, confidence, normalization, and every grounding
  rule. It also runs the OpenAI adapter on the real SDK over an `httpx2.MockTransport`,
  checking the request shape (strict schema, `store: false`), error sanitising, refusals,
  incomplete output and connection failure.
- `tests/test_api_intelligence.py`: end to end with a scripted model that also tries to
  fabricate. It covers:
  - rejected fabrications,
  - hypothesis downgrade,
  - DB priority equal to the Python formula,
  - benchmarks with unavailable cells,
  - memory recall and retain,
  - no other tenant's data in model inputs,
  - each failure stage,
  - 409/422/429/503,
  - roles and 404 isolation,
  - Data API write lock-down.

A mutation check confirmed that disabling the quote check makes the suite fail. **No live
model call was made here:** no OpenAI key is configured and `api.openai.com` is not reachable
from this environment.

## Phase 7: execution and outcomes (implemented)

**Recommendation lifecycle.**
- **Transitions** (`app/execution/lifecycle.py`, mirrored by
  `private.recommendation_transition_allowed`):
  - proposed → accepted | rejected
  - accepted → planned | in_progress | paused | rejected
  - planned → in_progress | paused | rejected
  - in_progress → completed | paused
  - paused → planned | in_progress | rejected
  - rejected → proposed (reopen)
  - completed is final.
- **Enforced twice.** The backend checks first (409, listing the allowed targets), and a
  `BEFORE UPDATE` trigger rejects any other change, including through the Data API.
- **Rules:**
  - rejecting needs a note (422);
  - completing or rejecting is refused while actions are open (409).
- **History.** Every status change is written to `recommendation_events` by an
  `AFTER UPDATE` trigger. It records the actor (`auth.uid()`), actor kind (user or system)
  and the note, which the backend passes as a transaction-local setting.
  - The trigger is `SECURITY DEFINER` only to write that row. Users have SELECT only on
    the table, so history can be neither skipped nor forged.
  - Analysts get column-level `UPDATE (status)` on `recommendations`; every other column
    stays backend-only.
- **Automatic moves** (recorded as `system`):
  - accepted → planned when the first action is added;
  - accepted or planned → in_progress when an action starts.

**Business actions.**
- **Transitions:**
  - planned → in_progress | blocked | cancelled
  - in_progress → completed | blocked | cancelled
  - blocked → planned | in_progress | cancelled
  - cancelled → planned
  - completed is final.
- **When they can be added and started.** Actions can be added only to accepted, planned,
  in-progress or paused recommendations. They can be started or re-planned only while the
  recommendation is accepted, planned or in progress.
- **Validation:**
  - the owner must be a company member;
  - dates must be ordered;
  - `actual_completion_date` exists only on completed actions (defaults to today) and is
    never in the future;
  - starting sets `start_date` if missing.
- **Fixed after creation.** The company and recommendation are fixed (column grants), and
  the transitions and date rules are also database constraints and triggers.
- **Overdue** means open and past the target date.

**Outcomes (measurements, not conclusions).**
- **Immutable values.** A recorded value cannot be edited; only `attribution` and `notes`
  can change (column grants). Errors are deleted by an admin and recorded again.
- **`recorded_by`** is set by the database to the inserting user.
- **Validation:**
  - periods are ordered and do not end in the future;
  - a baseline needs its own period, ending before the measured period starts;
  - an outcome linked to an action cannot end before the action started;
  - links must belong to the company, and an action implies its recommendation.
- **Attribution** defaults to `unknown`. `correlation` and `demonstrated_causation` need
  at least 20 characters of notes explaining the basis (validation plus a check
  constraint).
- **Change.** Responses include `change`: absolute, percent and direction. This is
  arithmetic only. Whether a change is good depends on the metric, and it is not evidence
  of cause.

**Feedback loop.**
1. *Memory:* user decisions (`recommendation_decision`), finished, blocked or cancelled
   actions (`action_update`) and outcomes (`outcome`, with their attribution in words) are
   retained after commit, labelled `user_provided`. A memory failure never undoes the
   recorded change. Analysis recall includes these kinds.
2. *Database:* each strategy step receives `previous_recommendations` straight from the
   tables, so it works without memory. It covers the last 30 recommendations with status,
   latest decision note, actions and measured outcomes. The prompt says:
   - don't repeat a rejected idea unless new evidence answers the stated reason;
   - don't re-propose work already under way;
   - don't claim causation unless the attribution is `demonstrated_causation`.

**API** (`/api/v1`):
| Endpoint | Role | Purpose |
|---|---|---|
| `PATCH /recommendations/{id}` | analyst | change status (`{status, note}`) |
| `GET /recommendations/{id}/history` | viewer | status changes, oldest first |
| `POST /recommendations/{id}/actions` | analyst | plan an action (201) |
| `GET /companies/{id}/actions` | viewer | filter by `status`, `recommendation_id`, `overdue` |
| `GET` / `PATCH` / `DELETE /actions/{id}` | viewer / analyst / admin | read, update, delete |
| `POST /companies/{id}/outcomes` | analyst | record a measurement (201) |
| `GET /companies/{id}/outcomes` | viewer | filter by `recommendation_id`, `action_id` |
| `GET` / `PATCH` / `DELETE /outcomes/{id}` | viewer / analyst / admin | read, revise attribution and notes, delete |
| `GET /companies/{id}/execution-summary` | viewer | counts by status, overdue actions, outcomes by attribution, completed recommendations with no outcome yet |

**Testing.**
- `tests/test_execution_units.py`: rules, arithmetic, input validation, memory labels.
- `tests/test_api_execution.py`, end to end:
  - lifecycle with history and actors;
  - automatic moves;
  - open-action guards;
  - paused recommendations;
  - dates and overdue;
  - outcome validation, immutability and attribution;
  - roles and 404 isolation;
  - memory retain and outage;
  - feedback into the next analysis.
- Data API tests run as `authenticated`:
  - invalid transitions blocked;
  - direct changes still recorded;
  - forged history, protected columns and edits to values all refused;
  - nothing visible to other tenants;
  - the SQL and Python rule tables compared pair by pair.
- Mutation checks: removing the open-action guard or the history trigger makes the
  suite fail.

## Phase 8: quality and deployment (implemented)

**Access matrix** (`tests/test_api_access_matrix.py`). Instead of a list of routes kept by
hand, the test enumerates every operation in the OpenAPI document and seeds a real record
of every kind for one company. A new endpoint is therefore covered automatically, and an
unknown write without a test body fails the test until one is added. It asserts:
- every non-health route answers 401 with no token, a token signed by another key, a
  non-Bearer scheme, or an expired token;
- a member of another company gets 404 on every route naming this company's records. It
  never gets 403, which would confirm the record exists, and the company's data is
  unchanged afterwards;
- a viewer gets 403 on every write that needs analyst or above, can read every resource,
  and changes nothing.

A mutation check (an action update downgraded to viewer) fails it.

**Coverage.**
- `pytest --cov` reports branch coverage, with `concurrency = ["greenlet", "thread"]`.
  Without that, code run inside SQLAlchemy's async greenlets and TestClient's thread was
  reported as missed (46% shown for the fully exercised execution service).
- Coverage is 95.5%, with a 90% floor.
- Tests were added for the remaining gaps:
  - mapping database errors to HTTP without leaking SQL or values;
  - Firecrawl error mapping;
  - provider factories;
  - the analysis crash path.

**Hardening.**
- **Production startup** also requires `SUPABASE_URL`, `DATABASE_URL` and an encrypted
  database connection (`DATABASE_SSL_MODE` `require`, or `verify-full` with a CA file).
- **Configuration errors leak nothing.** Pydantic used to print the raw input, including
  the database URL and API keys, when startup validation failed. `hide_input_in_errors`
  now stops that, and no validator echoes a value.
- **Request bodies over `MAX_REQUEST_BODY_BYTES`** get 413. A body with Content-Length is
  judged by the header; a chunked body is read up to the limit, so no more than the limit
  is ever buffered.
- **Security headers on every response:**
  - `X-Content-Type-Options`, `X-Frame-Options` and `Referrer-Policy`;
  - `Cache-Control: no-store`, because responses carry tenant data;
  - HSTS, in production only.
- **Readiness** probes the database: connection, role switching, and the presence of
  each table-adding migration (a test keeps `SCHEMA_SENTINELS` in step with the
  migrations). It answers 503 when any probe fails.

**Deployment.**
- **Image:** multi-stage, non-root, with read-only code, no `Server` header and a
  graceful shutdown. Workers and trusted proxies come from the environment. An optional
  build secret carries the CA of a TLS-inspecting proxy without storing it.
- **CI:** lint, tests against fresh Postgres with no skips allowed, a coverage floor,
  `pip-audit`, and an image build that must refuse to start unconfigured.
- **Guide:** see `docs/DEPLOYMENT.md`.

## Hindsight Cloud connection

Checked against the Hindsight Cloud docs (docs.hindsight.ai/cloud) and against the live API
at `https://api.hindsight.ai` (API 1.3.0, with the official `hindsight-client` 1.3.2):
- **Same API:** it serves the same REST routes as self-hosted, with `Authorization: Bearer
  hsk_…`.
- **Async retain:** returns operation IDs that go from `pending` to `completed`, in about
  4 s in a probe.
- **Recall** returns the extracted facts with our `company:` and `kind:` tags intact.
- **Free calls:** `/health` is public; listing banks is free and needs a valid key.

**Changes:**
- **Configuration:** `HINDSIGHT_API_URL` is the primary name (`HINDSIGHT_BASE_URL` is still
  accepted).
- **Clearer errors:**
  - 401: bad key;
  - 402: out of credits;
  - 403: key limited to other banks, or not a Cloud API key.
- **Readiness:** `memory` and `memory_auth` checks, which degrade but never fail the
  instance.
- **Research memory:**
  - *Before searching*, a run recalls earlier research and team notes, reported as
    `stats.memory_prior` with provenance and a `may_be_outdated` flag after 90 days. This is
    context only and never becomes new evidence.
  - *After saving*, the run waits for Hindsight to confirm storage
    (`stats.memory.storage`).
- **Attribution:** memories a user causes (notes, research they requested) carry a
  `user:{id}` tag and metadata.

**Isolation model.** Access is decided by company membership, never by tags. Each company
has its own bank, and only that company's members can reach it, through endpoints that
return 404 to everyone else. Within a company, members share its memory: research is team
knowledge, and the `user:` tag records who added what.

`tests/test_live_hindsight.py` exercises this against the real Cloud API: persistence
across two app instances, and a second user who cannot reach the first company's memory.

## Pre-merge review fixes

The pre-merge review (`20261217130000_lock_provenance_and_profiles.sql`) found two gaps
in what users could write directly through the Data API:
- **Research provenance and the memory audit log are backend-only.** Phase 6 had locked
  analysis output, but `evidence`, `research_runs` and `source_documents` were still
  writable by analysts, and analysts could insert into `memory_events`. A member could
  therefore insert "verified" evidence, rewrite run statistics or forge audit rows, and
  that evidence fed analysis scores. The insert and update policies and privileges are
  now gone:
  - the backend writes these rows through the service role (research runs are now
    created that way too, like analyses);
  - members keep read access, and admins keep delete.
- **Profile email follows Supabase Auth.** The member list shows `profiles.email`, which
  users could edit, so a member could appear as someone else. Users may now update
  `full_name` only. A trigger on `auth.users` keeps the email in sync, and the
  migration backfills existing rows.

Tests in `tests/test_rls.py` try each blocked write as an owner. A mutation check
(evidence lock-down removed) fails them.

## Decisions pending (to verify against current docs before implementing)

- **Rate limiting:** research and analysis have database-backed daily caps per company.
  Per-IP and per-user request limits belong at the gateway (see `docs/DEPLOYMENT.md`); the
  app has no global limiter.
- **Band AI Desktop:** a development-workflow tool for coordinating coding agents, not a
  runtime dependency. No programmatic integration is planned unless its documented
  capabilities call for one.
