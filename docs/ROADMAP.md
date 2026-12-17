# Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Foundation: app factory, config, logging, errors, CORS, health, tests, Dockerfile | ✅ done |
| 2 | Supabase: JWT auth, schema migrations, RLS policies, membership authorization, isolation tests | ✅ done (local Postgres; not yet applied to a Supabase project) |
| 3 | Onboarding: companies, members, competitors, business metrics | ✅ done |
| 4 | Research: provider interfaces, Tavily + Firecrawl, research runs, evidence with provenance | ✅ done (fake providers in tests; no live API calls yet) |
| 5 | Hindsight: per-company banks, retain / recall / reflect, wired into workflows | ✅ done (tested against a protocol-level fake; not yet against a live Hindsight server) |
| 6 | Intelligence: benchmarking, gap analysis, strategy generation, priority scoring | ✅ done (scripted model in tests; no live OpenAI call yet) |
| 7 | Execution + outcomes: lifecycle, actions, outcomes, memory feedback loop | |
| 8 | Quality + deployment: coverage, auth tests, deployment docs and config | |

## Phase 2: remaining steps on the real project

- [ ] Apply `supabase/migrations/20261216190000_initial_schema.sql` to the Supabase project
- [ ] Run the Security and Performance Advisors
- [ ] Smoke test `GET /api/v1/me` with a real user access token

## Phase 3 follow-ups

- [ ] Email invitations for new members (needs Supabase's admin API and `SUPABASE_SECRET_KEY`).
      For now, members are added by the user ID of an existing account.
- [x] Provision the company's Hindsight bank on creation (Phase 5).

## Phase 4 follow-ups

- [ ] Add `TAVILY_API_KEY` / `FIRECRAWL_API_KEY` and run one live research run; check result quality
      and per-category queries against real output.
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
- [ ] Phase 7: retain recommendations, actions and outcomes (decisions, results, lessons).

## Phase 6 follow-ups

- [ ] Live model run: add an `OPENAI_API_KEY` network secret for `api.openai.com` (or set the key
      in the deployment environment), set `OPENAI_MODEL` to a current model with Structured
      Outputs, then review extraction rejections, gap quality and scores on real research.
- [ ] Apply `20261217100000_intelligence_engine.sql` to the Supabase project.
- [ ] Phase 7: re-grant column-level `UPDATE (status)` on `recommendations` (or route status
      changes through the backend) for the execution lifecycle.
- [ ] Move analysis to a worker queue alongside research if runs outgrow background tasks.
