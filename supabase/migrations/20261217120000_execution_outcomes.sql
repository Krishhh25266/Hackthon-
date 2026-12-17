-- Phase 7: execution and outcomes.
--
-- * Recommendation lifecycle: allowed status transitions are enforced here (and in the
--   backend), and every change is recorded in recommendation_events by a trigger, so
--   history cannot be skipped or forged through the Data API.
-- * Business actions: transitions enforced, date ordering checked, owning
--   recommendation and company fixed after creation.
-- * Outcomes: measured values are immutable once recorded (only the attribution and its
--   explanation can change); any attribution other than 'unknown' must be explained;
--   recorded_by is always the inserting user.

-- -----------------------------------------------------------------------------
-- Transition rules (single source of truth; mirrored and tested in the backend)
-- -----------------------------------------------------------------------------
create function private.recommendation_transition_allowed(
  from_status public.recommendation_status, to_status public.recommendation_status
) returns boolean
language sql immutable
set search_path = ''
as $$
  select (from_status, to_status) in (
    ('proposed'::public.recommendation_status,   'accepted'::public.recommendation_status),
    ('proposed',    'rejected'),
    ('accepted',    'planned'),
    ('accepted',    'in_progress'),
    ('accepted',    'paused'),
    ('accepted',    'rejected'),
    ('planned',     'in_progress'),
    ('planned',     'paused'),
    ('planned',     'rejected'),
    ('in_progress', 'completed'),
    ('in_progress', 'paused'),
    ('paused',      'planned'),
    ('paused',      'in_progress'),
    ('paused',      'rejected'),
    ('rejected',    'proposed')
  );
$$;

create function private.action_transition_allowed(
  from_status public.action_status, to_status public.action_status
) returns boolean
language sql immutable
set search_path = ''
as $$
  select (from_status, to_status) in (
    ('planned'::public.action_status, 'in_progress'::public.action_status),
    ('planned',     'blocked'),
    ('planned',     'cancelled'),
    ('in_progress', 'completed'),
    ('in_progress', 'blocked'),
    ('in_progress', 'cancelled'),
    ('blocked',     'planned'),
    ('blocked',     'in_progress'),
    ('blocked',     'cancelled'),
    ('cancelled',   'planned')
  );
$$;

-- The backend's service role also changes statuses (and fires these triggers), so it
-- needs to resolve functions in the private schema.
grant usage on schema private to service_role;
grant execute on function private.recommendation_transition_allowed(
  public.recommendation_status, public.recommendation_status) to authenticated, service_role;
grant execute on function private.action_transition_allowed(
  public.action_status, public.action_status) to authenticated, service_role;

-- -----------------------------------------------------------------------------
-- recommendation_events: lifecycle history, written only by the trigger below
-- -----------------------------------------------------------------------------
create table public.recommendation_events (
  id                uuid primary key default gen_random_uuid(),
  company_id        uuid not null references public.companies (id) on delete cascade,
  recommendation_id uuid not null,
  from_status       public.recommendation_status not null,
  to_status         public.recommendation_status not null,
  note              text check (char_length(note) <= 2000),
  actor_id          uuid references auth.users (id) on delete set null,
  actor_kind        text not null check (actor_kind in ('user', 'system')),
  created_at        timestamptz not null default now(),
  foreign key (recommendation_id, company_id)
    references public.recommendations (id, company_id) on delete cascade
);

create index recommendation_events_recommendation_idx
  on public.recommendation_events (recommendation_id, created_at);
create index recommendation_events_company_idx
  on public.recommendation_events (company_id, created_at desc);
create index recommendation_events_actor_idx on public.recommendation_events (actor_id);

revoke all on public.recommendation_events from anon, authenticated;
grant select on public.recommendation_events to authenticated;
grant all on public.recommendation_events to service_role;
alter table public.recommendation_events enable row level security;
create policy recommendation_events_select on public.recommendation_events
  for select to authenticated
  using (company_id in (select private.member_company_ids()));

-- -----------------------------------------------------------------------------
-- Recommendation status: validate, then record
-- -----------------------------------------------------------------------------
create function private.check_recommendation_transition() returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.status is distinct from old.status
     and not private.recommendation_transition_allowed(old.status, new.status) then
    raise exception 'recommendation status cannot change from % to %', old.status, new.status
      using errcode = 'check_violation';
  end if;
  return new;
end;
$$;

-- SECURITY DEFINER so that the history row is written even though users have no
-- INSERT on recommendation_events. It inserts only values taken from the updated row,
-- the caller's auth.uid(), and an optional transaction-local note set by the backend.
create function private.record_recommendation_transition() returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if new.status is distinct from old.status then
    insert into public.recommendation_events
      (company_id, recommendation_id, from_status, to_status, note, actor_id, actor_kind)
    values (
      new.company_id, new.id, old.status, new.status,
      left(nullif(current_setting('businessedge.status_note', true), ''), 2000),
      auth.uid(),
      case when current_setting('businessedge.status_actor', true) = 'system'
           then 'system' else 'user' end
    );
  end if;
  return null;
end;
$$;

revoke all on function private.check_recommendation_transition() from public;
revoke all on function private.record_recommendation_transition() from public;

create trigger recommendations_status_check
  before update of status on public.recommendations
  for each row execute function private.check_recommendation_transition();
create trigger recommendations_status_history
  after update of status on public.recommendations
  for each row execute function private.record_recommendation_transition();

-- Analysts may change a recommendation's status (the only user-editable column; the
-- trigger above checks the transition and RLS checks the role).
grant update (status) on public.recommendations to authenticated;

-- -----------------------------------------------------------------------------
-- business_actions
-- -----------------------------------------------------------------------------
alter table public.business_actions
  add constraint business_actions_target_after_start
    check (target_completion_date is null or start_date is null
           or target_completion_date >= start_date),
  add constraint business_actions_actual_after_start
    check (actual_completion_date is null or start_date is null
           or actual_completion_date >= start_date),
  add constraint business_actions_actual_only_when_completed
    check (actual_completion_date is null or status = 'completed');

create function private.check_action_transition() returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.status is distinct from old.status
     and not private.action_transition_allowed(old.status, new.status) then
    raise exception 'action status cannot change from % to %', old.status, new.status
      using errcode = 'check_violation';
  end if;
  return new;
end;
$$;
revoke all on function private.check_action_transition() from public;

create trigger business_actions_status_check
  before update of status on public.business_actions
  for each row execute function private.check_action_transition();

-- The owning company and recommendation are fixed once created.
do $$
declare
  cols text;
begin
  select string_agg(quote_ident(column_name), ', ' order by ordinal_position)
    into cols
    from information_schema.columns
   where table_schema = 'public' and table_name = 'business_actions'
     and column_name <> all (array['id', 'company_id', 'recommendation_id', 'created_at',
                                   'updated_at']);
  revoke update on public.business_actions from authenticated;
  execute format('grant update (%s) on public.business_actions to authenticated', cols);
end;
$$;

-- -----------------------------------------------------------------------------
-- outcomes
-- -----------------------------------------------------------------------------
alter table public.outcomes
  alter column recorded_by set default auth.uid(),
  add column updated_at timestamptz not null default now(),
  add constraint outcomes_attribution_explained
    check (attribution = 'unknown' or char_length(coalesce(notes, '')) >= 20),
  add constraint outcomes_baseline_has_period
    check (baseline_value is null
           or (baseline_period_start is not null and baseline_period_end is not null)),
  add constraint outcomes_baseline_before_period
    check (baseline_period_end is null or baseline_period_end <= period_start);

create trigger outcomes_updated_at before update on public.outcomes
  for each row execute function private.set_updated_at();

-- Users cannot choose who recorded an outcome or backdate its creation.
do $$
declare
  cols text;
begin
  select string_agg(quote_ident(column_name), ', ' order by ordinal_position)
    into cols
    from information_schema.columns
   where table_schema = 'public' and table_name = 'outcomes'
     and column_name <> all (array['recorded_by', 'created_at', 'updated_at']);
  revoke insert on public.outcomes from authenticated;
  execute format('grant insert (%s) on public.outcomes to authenticated', cols);
end;
$$;

-- Measured values are immutable; only the attribution judgement and notes may change.
revoke update on public.outcomes from authenticated;
grant update (attribution, notes) on public.outcomes to authenticated;
