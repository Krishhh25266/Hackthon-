# Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Foundation: app factory, config, logging, errors, CORS, health, tests, Dockerfile | ✅ done |
| 2 | Supabase: JWT auth, schema migrations, RLS policies, membership authorization, isolation tests | next |
| 3 | Onboarding: companies, members, competitors CRUD | |
| 4 | Research: provider interfaces, Tavily + Firecrawl, research runs, evidence with provenance | |
| 5 | Hindsight: per-company banks, retain / recall / reflect, wired into workflows | |
| 6 | Intelligence: benchmarking, gap analysis, strategy generation, priority scoring | |
| 7 | Execution + outcomes: lifecycle, actions, outcomes, memory feedback loop | |
| 8 | Quality + deployment: coverage, auth tests, deployment docs and config | |

## Phase 2 checklist

- [ ] Verify current Supabase docs: Python SDK, JWT signing keys/JWKS, RLS patterns
- [ ] `supabase/migrations/0001_initial_schema.sql`: all tables, UUID PKs, FKs, indexes, cascades
- [ ] Enable RLS on every tenant table; membership-based policies (no `USING (true)`)
- [ ] `app/core/security.py`: verify bearer JWT → `CurrentUser`
- [ ] `require_company_role(...)` dependency: checks `company_members` before any company access
- [ ] `app/db/database.py`: async engine/session; repositories always scoped by `company_id`
- [ ] Tests: missing/invalid/expired token → 401; non-member → 404/403; cross-tenant reads blocked
