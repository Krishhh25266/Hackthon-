# Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Foundation: app factory, config, logging, errors, CORS, health, tests, Dockerfile | ✅ done |
| 2 | Supabase: JWT auth, schema migrations, RLS policies, membership authorization, isolation tests | ✅ done (local Postgres; not yet applied to a Supabase project) |
| 3 | Onboarding: companies, members, competitors CRUD | next |
| 4 | Research: provider interfaces, Tavily + Firecrawl, research runs, evidence with provenance | |
| 5 | Hindsight: per-company banks, retain / recall / reflect, wired into workflows | |
| 6 | Intelligence: benchmarking, gap analysis, strategy generation, priority scoring | |
| 7 | Execution + outcomes: lifecycle, actions, outcomes, memory feedback loop | |
| 8 | Quality + deployment: coverage, auth tests, deployment docs and config | |

## Phase 2: remaining steps on the real project

- [ ] Apply `supabase/migrations/20261216190000_initial_schema.sql` to the Supabase project
- [ ] Run the Security and Performance Advisors
- [ ] Smoke test `GET /api/v1/me` with a real user access token

## Phase 3 checklist

- [ ] Company CRUD (`POST/GET/PATCH/DELETE /api/v1/companies…`) via services and repositories
- [ ] Competitor CRUD with relationship types
- [ ] Member management (owner/admin), business metrics
- [ ] Inserts that use RETURNING rely on the `company_is_unclaimed` select clause; keep it tested
- [ ] Pagination helpers, and request/response schemas for every endpoint
