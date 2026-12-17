-- =============================================================================
-- Phase 6: intelligence engine (benchmarks, gap analysis, recommendations)
-- =============================================================================

-- Analysis run bookkeeping.
alter table public.gap_analyses
  add column stats      jsonb not null default '{}'::jsonb,
  add column started_at timestamptz;

-- Supporting detail for a recommendation: related gaps, factor reasoning, labels.
alter table public.recommendations
  add column metadata jsonb not null default '{}'::jsonb;

-- At most one queued/running analysis per company.
create unique index gap_analyses_one_active_per_company
  on public.gap_analyses (company_id) where status in ('queued', 'running');

-- -----------------------------------------------------------------------------
-- Priority is computed by the database, never accepted from a client:
--   priority = 0.4 × impact + 0.3 × feasibility + 0.2 × evidence confidence
--              + 0.1 × strategic fit           (each factor 0–100)
-- A missing factor means no priority (null), not a guessed one.
-- -----------------------------------------------------------------------------
create or replace function private.compute_recommendation_priority()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.expected_impact is null or new.feasibility is null
     or new.evidence_confidence is null or new.strategic_fit is null then
    new.priority_score := null;
  else
    new.priority_score := round(
      0.4 * new.expected_impact + 0.3 * new.feasibility
      + 0.2 * new.evidence_confidence + 0.1 * new.strategic_fit, 2);
  end if;
  new.scoring_weights := coalesce(new.scoring_weights, '{}'::jsonb) || jsonb_build_object(
    'weights', jsonb_build_object(
      'expected_impact', 0.4, 'feasibility', 0.3,
      'evidence_confidence', 0.2, 'strategic_fit', 0.1),
    'formula',
    'priority = 0.4*expected_impact + 0.3*feasibility + 0.2*evidence_confidence + 0.1*strategic_fit'
  );
  return new;
end;
$$;

revoke all on function private.compute_recommendation_priority() from public;

create trigger recommendations_priority
  before insert or update of expected_impact, feasibility, evidence_confidence,
                             strategic_fit, priority_score, scoring_weights
  on public.recommendations
  for each row execute function private.compute_recommendation_priority();

-- -----------------------------------------------------------------------------
-- Analysis output is written only by the backend (service_role), after it has
-- authorized the request. Members keep read access (RLS select policies) and
-- admins keep delete; nobody can forge an "AI" analysis, benchmark or score
-- through the Data API. Phase 7 re-grants the recommendation columns users
-- may change (status).
-- -----------------------------------------------------------------------------
revoke insert, update on public.gap_analyses        from authenticated;
revoke insert, update on public.competitor_snapshots from authenticated;
revoke insert, update on public.recommendations      from authenticated;
