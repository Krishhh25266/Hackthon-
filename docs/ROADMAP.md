# Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Foundation: app factory, config, logging, errors, CORS, health, tests, Dockerfile | ✅ done |
| 2 | Supabase: JWT auth, schema migrations, RLS policies, membership authorization, isolation tests | ✅ done (local Postgres; not yet applied to a Supabase project) |
| 3 | Onboarding: companies, members, competitors, business metrics | ✅ done |
| 4 | Research: provider interfaces, Tavily + Firecrawl, research runs, evidence with provenance | next |
| 5 | Hindsight: per-company banks, retain / recall / reflect, wired into workflows | |
| 6 | Intelligence: benchmarking, gap analysis, strategy generation, priority scoring | |
| 7 | Execution + outcomes: lifecycle, actions, outcomes, memory feedback loop | |
| 8 | Quality + deployment: coverage, auth tests, deployment docs and config | |

## Phase 2: remaining steps on the real project

- [ ] Apply `supabase/migrations/20261216190000_initial_schema.sql` to the Supabase project
- [ ] Run the Security and Performance Advisors
- [ ] Smoke test `GET /api/v1/me` with a real user access token

## Phase 3 follow-ups

- [ ] Email invitations for new members (needs Supabase's admin API and `SUPABASE_SECRET_KEY`).
      For now, members are added by the user ID of an existing account.
- [ ] Provision the company's Hindsight bank on creation (Phase 5).

## Phase 4 checklist

- [ ] Check current Tavily and Firecrawl SDK docs; add provider interfaces and clients
- [ ] `POST /companies/{id}/research` creates a `research_runs` row and runs in the background
- [ ] Store evidence with full provenance; mark unavailable data as unavailable
- [ ] Block private and internal addresses before fetching any competitor URL (SSRF)
- [ ] Rate-limit research per company
