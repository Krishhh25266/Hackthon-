# Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Foundation: app factory, config, logging, errors, CORS, health, tests, Dockerfile | ✅ done |
| 2 | Supabase: JWT auth, schema migrations, RLS policies, membership authorization, isolation tests | ✅ done (local Postgres; not yet applied to a Supabase project) |
| 3 | Onboarding: companies, members, competitors, business metrics | ✅ done |
| 4 | Research: provider interfaces, Tavily + Firecrawl, research runs, evidence with provenance | ✅ done (fake providers in tests; one live run with real Tavily + Firecrawl) |
| 5 | Hindsight: per-company banks, retain / recall / reflect, wired into workflows | ✅ done (tested against a protocol-level fake; not yet against a live Hindsight server) |
| 6 | Intelligence: benchmarking, gap analysis, strategy generation, priority scoring | ✅ done (scripted model in tests; no live OpenAI call yet) |
| 7 | Execution + outcomes: lifecycle, actions, outcomes, memory feedback loop | ✅ done |
| 8 | Quality + deployment: coverage, auth tests, deployment docs and config | ✅ done (image and CI steps run locally; not yet deployed) |

## Phase 2: remaining steps on the real project

- [ ] Apply `supabase/migrations/20261216190000_initial_schema.sql` to the Supabase project
- [ ] Run the Security and Performance Advisors
- [ ] Smoke test `GET /api/v1/me` with a real user access token

## Phase 3 follow-ups

- [ ] Email invitations for new members (needs Supabase's admin API and `SUPABASE_SECRET_KEY`).
      For now, members are added by the user ID of an existing account.
- [x] Provision the company's Hindsight bank on creation (Phase 5).

## Phase 4 follow-ups

- [x] Run one live research run with real Tavily + Firecrawl keys (done in development;
      result quality on real companies still to be reviewed).
- [ ] Apply `20261216210000_research_sources.sql` to the Supabase project.
- [ ] Move the agent to a worker queue if runs outgrow in-process background tasks.
- [ ] Claim verification (cross-source corroboration) is not implemented: all evidence is stored as
      `unverified` and consumers must treat it that way.

## Phase 5 follow-ups

- [ ] Run against a real Hindsight server (self-hosted `hindsight-api` with an LLM key, or a
      hosted instance): set `HINDSIGHT_BASE_URL` / `HINDSIGHT_API_KEY`, then check retain,
      recall and reflect quality on real research.
- [ ] Use a distinct `HINDSIGHT_BANK_PREFIX` per environment.
- [x] Phase 6: recall memory as context for analysis (flagged `may_be_outdated` after 90 days,
      never citable as evidence).
- [x] Phase 7: retain decisions, action updates and outcomes.

## Phase 6 follow-ups

- [ ] Live model run: add an `OPENAI_API_KEY` network secret for `api.openai.com` (or set the key
      in the deployment environment), set `OPENAI_MODEL` to a current model with Structured
      Outputs, then review extraction rejections, gap quality and scores on real research.
- [ ] Apply `20261217100000_intelligence_engine.sql` to the Supabase project.
- [x] Phase 7: column-level `UPDATE (status)` on `recommendations`, guarded by transition
      and history triggers.
- [ ] Move analysis to a worker queue alongside research if runs outgrow background tasks.

## Phase 7 follow-ups

- [ ] Apply `20261217120000_execution_outcomes.sql` to the Supabase project, then run the
      Security Advisor. If it flags the `SECURITY DEFINER` history trigger function, that is
      intended: it only writes history and, as a trigger function in `private`, is not callable as an RPC.
- [ ] Manual recommendations (`source = 'manual'`) created by users: needs an insert path
      that leaves the score factors to the backend.
- [ ] Notifications or reminders for overdue actions (needs a scheduler; see `monitoring_jobs`).
- [ ] Metric definitions shared across outcomes, so the same metric is measured the same way.

## Phase 8 follow-ups

- [ ] First deployment: apply all migrations to the Supabase project, run the advisors,
      choose the database login role (readiness `database_roles` must be `ok`), deploy,
      and work through the release checklist in `docs/DEPLOYMENT.md`.
- [x] Push the branch and confirm the GitHub Actions workflow passes on GitHub.
- [ ] Gateway rate limiting per IP and per user.
- [ ] Pin the base image by digest and refresh it on a schedule (e.g. Dependabot or Renovate).
- [ ] Move background jobs to a worker queue if deploy-time interruptions become a problem.

## Pre-merge review follow-ups

- [ ] Account deletion: Supabase Auth cannot delete a user who is a company's sole owner
      (the last-owner rule blocks the cascade). Add a flow: transfer ownership or delete
      the company first.
- [ ] Per-company caps for memory recall, reflect and notes (reflect runs Hindsight's LLM).
- [ ] Email invitations and a profile endpoint for the frontend (members are added by user ID).
- [x] CI runs the migrations and tests on Postgres 17, the Supabase project's version.
