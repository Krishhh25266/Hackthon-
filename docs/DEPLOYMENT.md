# Deploying the BusinessEdge AI backend

The backend is one stateless container (FastAPI on uvicorn). It depends on:

| Dependency | Needed for | If missing |
|---|---|---|
| Supabase Auth | verifying user access tokens (JWKS) | production refuses to start |
| Postgres (Supabase) | all data, RLS, job state | production refuses to start; readiness 503 |
| Hindsight | per-company memory | production refuses to start |
| OpenAI | analysis (Phase 6) | analysis endpoints return 503 |
| Tavily, Firecrawl | research (Phase 4) | research endpoints return 503 |

Nothing in this guide has yet been run against a hosted Supabase project, a live
Hindsight server or OpenAI. See "Verified so far" at the end.

## 1. Supabase project

1. **Auth signing keys.** Use asymmetric JWT signing keys (ES256/RS256): tokens are then
   verified against the public JWKS and the backend needs no Auth secret. Set
   `SUPABASE_JWT_SECRET` only for a legacy project that still signs with HS256.
2. **Apply the migrations** in `supabase/migrations/` in filename order, before deploying
   the code that needs them. Use `supabase link` and then `supabase db push`, checking
   `supabase db push --help` for your CLI version's flag that targets the hosted project.
   You can also run each file in the SQL editor. Migrations are forward-only and
   additive, so older code keeps working against a newer schema.
   **If the repository is connected to Supabase's GitHub integration** (a "Supabase
   Preview" check appears on pull requests), merging into the production branch can apply
   `supabase/migrations/` to the linked project automatically. Check its settings
   (Dashboard › Integrations › GitHub) before merging.
3. **Run the Security and Performance Advisors** (Dashboard › Advisors, or
   `supabase db advisors`). The one `SECURITY DEFINER` function,
   `private.record_recommendation_transition`, is intentional. It is a trigger function
   in the unexposed `private` schema and only writes status history.
4. **Data API.** The schema relies on the `public` schema being exposed and `private` not.
   RLS is enabled on every table. Users have read access plus the specific write columns
   described in `docs/ARCHITECTURE.md`; analysis output and history are backend-only.
5. **Enforce SSL** (Database Settings › SSL Configuration) and download the CA
   certificate for `DATABASE_SSL_MODE=verify-full`.
6. **Database login role.** Every request switches into `authenticated` (so RLS applies)
   and background jobs switch into `service_role`, so the login role must be allowed to
   assume both. There are two options:
   - Use the project's `postgres` user, as shown on the Connect page.
   - Use a dedicated least-privilege role, which is recommended:

     ```sql
     create role app_backend login noinherit password '<generated, stored in your secret manager>';
     grant authenticated, service_role to app_backend;
     ```

     Connect with it directly or through the pooler. With Supavisor the username carries
     the project ref, as in the Connect page's `postgres.<project-ref>`.

   Either way, `GET /health/ready` reports `database_roles: failed` if the switch is not
   allowed, so a wrong choice is caught before traffic arrives.
7. **Pooler mode.**
   - Session pooler or direct connection (port 5432): `DATABASE_POOLER_MODE=session`.
   - Transaction pooler (6543): `DATABASE_POOLER_MODE=transaction`. This disables
     prepared-statement caching; all tenant settings are already transaction-local.
   - Size the pool so that `WEB_CONCURRENCY × (DATABASE_POOL_SIZE + DATABASE_MAX_OVERFLOW)`
     stays within the pooler's limit.

## 2. Configuration

All settings are environment variables (`backend/.env.example` documents each). In
production:

- **Store secrets in the platform's secret manager**, never in the image or the repository:
  - `DATABASE_URL`
  - `OPENAI_API_KEY`
  - `TAVILY_API_KEY`
  - `FIRECRAWL_API_KEY`
  - `HINDSIGHT_API_KEY`
  - `SUPABASE_JWT_SECRET` / `SUPABASE_SECRET_KEY` if used

  Rotate any key that has been pasted into a chat, ticket or log.
- **Startup refuses unsafe configuration:**
  - `APP_DEBUG` on;
  - a `*` CORS origin;
  - mock research;
  - a missing `SUPABASE_URL`, `DATABASE_URL` or `HINDSIGHT_BASE_URL`;
  - `DATABASE_SSL_MODE` other than `require` or `verify-full`.

  Validation errors never echo configuration values.
- **Required:**
  - `APP_ENV=production` (the image default);
  - `CORS_ALLOWED_ORIGINS` set to the exact frontend origins;
  - `OPENAI_MODEL` set to a current model that supports Structured Outputs;
  - a distinct `HINDSIGHT_BANK_PREFIX` per environment (e.g. `be-prod`, `be-staging`).

## 3. Build and run

```bash
cd backend
docker build -t businessedge-backend:$(git rev-parse --short HEAD) .
# Behind a TLS-inspecting proxy, give pip its CA as a build secret (never stored in the image):
#   docker build --secret id=pip_ca,src=/path/to/proxy-ca.pem -t businessedge-backend .
docker run -p 8000:8000 --env-file /secure/path/backend.env businessedge-backend:<tag>
```

**The image:**
- uses a multi-stage build, so no compilers or caches reach the runtime image;
- runs as a non-root user, with the code read-only;
- logs JSON;
- defaults to `APP_ENV=production`.

**uvicorn** is configured through the environment:
- `WEB_CONCURRENCY` sets the worker processes (default 2);
- `FORWARDED_ALLOW_IPS` lists the proxy addresses allowed to set `X-Forwarded-*`; set it
  to your load balancer's range;
- it runs with `--no-server-header` and a 30 s graceful shutdown.

**Health checks:**
- **Liveness:** `GET /health`. It touches no dependency, so a database outage does not get
  instances killed. The image's Docker `HEALTHCHECK` uses it.
- **Readiness:** `GET /health/ready`. It answers **503 `unavailable`** when any of these
  fails:
  - the database does not answer;
  - the login role cannot switch roles;
  - the newest migrations are missing (`SCHEMA_SENTINELS` in `app/db/database.py`);
  - a core integration is unconfigured.

  It answers **200 `degraded`** when only optional integrations (OpenAI, Tavily,
  Firecrawl) are missing, and **200 `ready`** when everything is configured. It reports
  booleans and check results only.

Terminate TLS at the load balancer. The API sends HSTS in production, plus
`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` and `Cache-Control:
no-store` on every response. Request bodies over `MAX_REQUEST_BODY_BYTES` (1 MiB) get 413,
with or without Content-Length.

## 4. Background work and scaling

Research runs and analyses execute as in-process background tasks after the request
returns.

- **Scaling out.** Instances are stateless, so adding instances is safe. A partial unique
  index allows one active analysis per company, and daily caps per company are enforced in
  the database.
- **Restarts.** A restart or deploy interrupts running jobs. Jobs left queued or running
  past `RESEARCH_STALE_RUN_MINUTES` / `ANALYSIS_STALE_RUN_MINUTES` are marked failed at
  startup and before new runs, so users can start again.
- **Deploys.** Deploy while jobs are idle, or accept that in-flight jobs fail. If job
  volume grows, move them to a worker queue (see `docs/ROADMAP.md`).
- **Rate limits.** The per-company daily caps protect paid APIs. Add per-IP and per-user
  request rate limiting at the gateway or load balancer; the app has no global limiter.

## 5. Hindsight

Use **Hindsight Cloud** (`HINDSIGHT_API_URL=https://api.hindsight.ai`) or a self-hosted
`hindsight-api` on a private network reachable only by the backend.
- **Key:** `HINDSIGHT_API_KEY` must be a Hindsight Cloud API key (`hsk_…`, created by an org
  Owner or Admin under Organization › API Keys; shown once). Two kinds won't work:
  - a **bank-scoped** key: the backend creates a bank per company, and a scoped key gets
    403 on any bank it doesn't cover;
  - an **inference-only** key: Cloud answers 403 "scoped to the inference API".

  Use a separate key per environment with an expiry, and keep it in the secret manager.
- **Banks:** each company gets its own bank (`{prefix}-company-{uuid}`), created at
  onboarding and deleted with the company. Use a distinct `HINDSIGHT_BANK_PREFIX` per
  environment.
- **Costs** are pay-as-you-go credits (docs.hindsight.ai/cloud/billing): retain is billed
  per input token, recall per output token, reflect per call. Creating, reading and deleting
  banks, and checking operation status, are free. With no credits left, calls return
  **402**, reported as "out of credits".
- **Readiness** adds `memory` (Cloud's public `/health`) and `memory_auth` (a free bank
  listing that verifies the key), cached for 30 s. A memory failure reports `degraded`
  (still 200), because the API keeps serving without memory.
- **Research:** retain is asynchronous. Research runs wait up to `MEMORY_CONFIRM_SECONDS`
  for Hindsight to finish, then report `stats.memory.storage` as `stored`, `pending`,
  `failed` or `unknown`.
- **Audit:** every memory operation is recorded in `memory_events`, without memory content.
- **Live test:** `tests/test_live_hindsight.py` runs against the real API, with
  `HINDSIGHT_LIVE_TESTS=1`.

## 6. Observability

- **Logs:** JSON lines with a `request_id` (also returned as `X-Request-ID`), method, path,
  status and duration.
- **Never logged:** secrets, tokens, memory content, query text and provider error bodies.
- **Database errors** reach clients only as fixed messages; details stay in the logs.
- **Job history:** `research_runs.stats`, `gap_analyses.stats` (LLM calls, tokens,
  validation rejections) and `memory_events` record what each job did.

## 7. CI

`.github/workflows/backend.yml` runs on pull requests and on `main`:
- `ruff check` and `ruff format --check`;
- the full test suite against a fresh `postgres:17` service (Supabase's version), with
  every migration and the RLS tests. `REQUIRE_DB_TESTS=1` makes a missing database an
  error, not a skip, and the branch coverage floor is 90%;
- `pip-audit` on the pinned requirements;
- a Docker build, checking that the image refuses to start without configuration.

## 8. Release checklist

1. CI green on the commit.
2. Migrations applied to the target project, and the advisors reviewed.
3. Secrets present in the secret manager. `CORS_ALLOWED_ORIGINS`, `FORWARDED_ALLOW_IPS`
   and `HINDSIGHT_BANK_PREFIX` set for the environment.
4. Deploy, then wait for `GET /health/ready` to answer 200 before routing traffic.
5. Smoke test with a real user token:
   - `GET /api/v1/me`;
   - create a company;
   - run research;
   - run an analysis (needs OpenAI);
   - check `GET /api/v1/companies/{id}/memory`.
6. **Rollback:** redeploy the previous image. The schema is additive, so it keeps working.

## Verified so far

Verified in the development environment:
- the image builds and passes `pip-audit` with no known vulnerabilities;
- it runs with 2 workers against Postgres 16 over TLS (`DATABASE_SSL_MODE=require`, both
  connections encrypted), reports healthy and stops cleanly on SIGTERM;
- production mode disables the docs and sends HSTS;
- 3 MB bodies are refused with 413, both with Content-Length and chunked;
- the test suite (275 tests, 95.5% branch coverage) passes on fresh `postgres:16` and `postgres:17`.

Not yet verified:
- hosted Supabase (migrations, advisors, the `postgres` vs dedicated role choice, pooler
  usernames);
- a live Hindsight server;
- OpenAI calls;
- the GitHub Actions workflow on GitHub itself (its steps were run locally).
