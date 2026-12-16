-- =============================================================================
-- BusinessEdge AI — initial schema
--
-- Multi-tenant model: every tenant-owned row carries company_id. Access is
-- granted through public.company_members. RLS is enabled on every table in the
-- exposed `public` schema, with membership-based policies (no USING (true)).
--
-- Roles (lowest → highest): viewer < analyst < admin < owner
--   viewer  read everything in the company
--   analyst + create/update research, competitors, analyses, recommendations…
--   admin   + update company profile, manage non-owner members, delete records
--   owner   + delete company, manage owners
--
-- Tenant integrity: child tables reference parents through composite foreign
-- keys (id, company_id), so a row can never point at another company's data,
-- even through a backend bug.
-- =============================================================================

-- gen_random_uuid() is built into Postgres 13+; no extension needed.

-- Private schema: never exposed through the Data API. Holds RLS helpers and
-- trigger functions.
create schema if not exists private;
revoke all on schema private from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- Enumerations
-- -----------------------------------------------------------------------------
create type public.member_role as enum ('viewer', 'analyst', 'admin', 'owner');

create type public.competitor_relationship as enum (
  'direct', 'indirect', 'substitute', 'market_leader',
  'aspirational_benchmark', 'platform_ecosystem'
);

create type public.run_status as enum (
  'queued', 'running', 'completed', 'partially_completed', 'failed', 'cancelled'
);

-- What kind of statement a piece of evidence is.
create type public.claim_type as enum ('fact', 'estimate', 'interpretation', 'hypothesis');

create type public.verification_status as enum (
  'unverified', 'verified', 'disputed', 'unavailable'
);

create type public.recommendation_status as enum (
  'proposed', 'accepted', 'planned', 'in_progress', 'completed', 'rejected', 'paused'
);

create type public.action_status as enum (
  'planned', 'in_progress', 'completed', 'blocked', 'cancelled'
);

-- How confidently an outcome can be attributed to an action.
create type public.attribution_level as enum (
  'unknown', 'correlation', 'demonstrated_causation'
);

create type public.memory_operation as enum ('provision', 'retain', 'recall', 'reflect');

-- -----------------------------------------------------------------------------
-- Shared trigger: updated_at
-- -----------------------------------------------------------------------------
create or replace function private.set_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at := now();
  return new;
end;
$$;

-- -----------------------------------------------------------------------------
-- profiles — app profile linked 1:1 to auth.users
-- -----------------------------------------------------------------------------
create table public.profiles (
  id          uuid primary key references auth.users (id) on delete cascade,
  email       text,
  full_name   text check (char_length(full_name) <= 200),
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);

create trigger profiles_updated_at before update on public.profiles
  for each row execute function private.set_updated_at();

-- Create a profile whenever an auth user is created.
create or replace function private.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  insert into public.profiles (id, email) values (new.id, new.email)
  on conflict (id) do nothing;
  return new;
end;
$$;

create trigger on_auth_user_created after insert on auth.users
  for each row execute function private.handle_new_user();

-- -----------------------------------------------------------------------------
-- companies
-- -----------------------------------------------------------------------------
create table public.companies (
  id                 uuid primary key default gen_random_uuid(),
  name               text not null check (char_length(name) between 1 and 200),
  industry           text not null check (char_length(industry) between 1 and 120),
  description        text check (char_length(description) <= 5000),
  website            text check (char_length(website) <= 2048),
  country            text check (char_length(country) <= 120),
  operating_regions  text[] not null default '{}',
  business_model     text check (char_length(business_model) <= 500),
  value_proposition  text check (char_length(value_proposition) <= 2000),
  target_customers   jsonb not null default '[]'::jsonb,
  products_services  jsonb not null default '[]'::jsonb,
  strategic_goals    jsonb not null default '[]'::jsonb,
  -- Hindsight memory bank for this company. One bank per company, never shared.
  memory_bank_id     text unique,
  created_by         uuid default auth.uid() references auth.users (id) on delete set null,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now()
);

create index companies_created_by_idx on public.companies (created_by);

create trigger companies_updated_at before update on public.companies
  for each row execute function private.set_updated_at();

-- -----------------------------------------------------------------------------
-- company_members — who can access which company
-- -----------------------------------------------------------------------------
create table public.company_members (
  id          uuid primary key default gen_random_uuid(),
  company_id  uuid not null references public.companies (id) on delete cascade,
  user_id     uuid not null references auth.users (id) on delete cascade,
  role        public.member_role not null default 'viewer',
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  unique (company_id, user_id)
);

create index company_members_user_id_idx on public.company_members (user_id);

create trigger company_members_updated_at before update on public.company_members
  for each row execute function private.set_updated_at();

-- The creator of a company becomes its owner automatically.
create or replace function private.handle_new_company()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if new.created_by is not null then
    insert into public.company_members (company_id, user_id, role)
    values (new.id, new.created_by, 'owner');
  end if;
  return new;
end;
$$;

create trigger on_company_created after insert on public.companies
  for each row execute function private.handle_new_company();

-- A company must always keep at least one owner.
create or replace function private.protect_last_owner()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if old.role = 'owner'
     and (tg_op = 'DELETE' or new.role <> 'owner')
     -- Cascading delete of the whole company is fine.
     and exists (select 1 from public.companies c where c.id = old.company_id)
     and not exists (
       select 1 from public.company_members m
       where m.company_id = old.company_id and m.role = 'owner' and m.id <> old.id
     )
  then
    raise exception 'A company must have at least one owner'
      using errcode = 'check_violation';
  end if;
  return coalesce(new, old);
end;
$$;

create trigger company_members_protect_last_owner
  before update or delete on public.company_members
  for each row execute function private.protect_last_owner();

-- -----------------------------------------------------------------------------
-- RLS helpers. SECURITY DEFINER so policies on company_members don't recurse;
-- they live in the unexposed `private` schema and always key off auth.uid().
-- -----------------------------------------------------------------------------
create or replace function private.member_company_ids(min_role public.member_role default 'viewer')
returns setof uuid
language sql
stable
security definer
set search_path = ''
as $$
  select m.company_id
  from public.company_members m
  where m.user_id = (select auth.uid())
    and m.role >= min_role;
$$;

-- True only while a company has no members, i.e. inside the INSERT statement
-- that creates it (the owner membership is added by an AFTER trigger, and the
-- last owner can never be removed). Lets `insert … returning` work for the
-- creator without giving former members lasting access via created_by.
create or replace function private.company_is_unclaimed(target_company_id uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select not exists (
    select 1 from public.company_members m where m.company_id = target_company_id
  );
$$;

revoke all on function private.member_company_ids(public.member_role) from public;
revoke all on function private.company_is_unclaimed(uuid) from public;
grant usage on schema private to authenticated;
grant execute on function private.member_company_ids(public.member_role) to authenticated;
grant execute on function private.company_is_unclaimed(uuid) to authenticated;

-- -----------------------------------------------------------------------------
-- competitors
-- -----------------------------------------------------------------------------
create table public.competitors (
  id                 uuid primary key default gen_random_uuid(),
  company_id         uuid not null references public.companies (id) on delete cascade,
  name               text not null check (char_length(name) between 1 and 200),
  website            text check (char_length(website) <= 2048),
  industry           text check (char_length(industry) <= 120),
  description        text check (char_length(description) <= 5000),
  relationship_type  public.competitor_relationship not null default 'direct',
  geographic_market  text check (char_length(geographic_market) <= 200),
  product_category   text check (char_length(product_category) <= 200),
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now(),
  unique (id, company_id)
);

create index competitors_company_id_idx on public.competitors (company_id, created_at desc);

create trigger competitors_updated_at before update on public.competitors
  for each row execute function private.set_updated_at();

-- -----------------------------------------------------------------------------
-- business_metrics — internal performance data supplied by the business
-- -----------------------------------------------------------------------------
create table public.business_metrics (
  id            uuid primary key default gen_random_uuid(),
  company_id    uuid not null references public.companies (id) on delete cascade,
  metric_name   text not null check (char_length(metric_name) between 1 and 200),
  metric_value  numeric not null,
  unit          text check (char_length(unit) <= 50),
  period_start  date,
  period_end    date,
  source        text check (char_length(source) <= 500),
  metadata      jsonb not null default '{}'::jsonb,
  created_at    timestamptz not null default now(),
  check (period_end is null or period_start is null or period_end >= period_start)
);

create index business_metrics_company_idx
  on public.business_metrics (company_id, metric_name, period_start desc);

-- -----------------------------------------------------------------------------
-- research_runs
-- -----------------------------------------------------------------------------
create table public.research_runs (
  id             uuid primary key default gen_random_uuid(),
  company_id     uuid not null references public.companies (id) on delete cascade,
  status         public.run_status not null default 'queued',
  research_scope jsonb not null default '{}'::jsonb,
  stats          jsonb not null default '{}'::jsonb,
  error_message  text,
  requested_by   uuid references auth.users (id) on delete set null,
  started_at     timestamptz,
  completed_at   timestamptz,
  created_at     timestamptz not null default now(),
  unique (id, company_id)
);

create index research_runs_company_idx on public.research_runs (company_id, created_at desc);
create index research_runs_status_idx on public.research_runs (status)
  where status in ('queued', 'running');

-- -----------------------------------------------------------------------------
-- evidence — raw, provenance-preserving observations
-- -----------------------------------------------------------------------------
create table public.evidence (
  id                   uuid primary key default gen_random_uuid(),
  company_id           uuid not null references public.companies (id) on delete cascade,
  competitor_id        uuid,
  research_run_id      uuid,
  category             text not null check (char_length(category) between 1 and 100),
  claim                text not null check (char_length(claim) between 1 and 10000),
  claim_type           public.claim_type not null default 'fact',
  source_url           text check (char_length(source_url) <= 4096),
  source_title         text check (char_length(source_title) <= 1000),
  source_type          text check (char_length(source_type) <= 100),
  publication_date     date,
  collected_at         timestamptz not null default now(),
  geographic_context   text check (char_length(geographic_context) <= 200),
  confidence           numeric(4, 3) not null check (confidence between 0 and 1),
  verification_status  public.verification_status not null default 'unverified',
  metadata             jsonb not null default '{}'::jsonb,
  created_at           timestamptz not null default now(),
  foreign key (competitor_id, company_id)
    references public.competitors (id, company_id) on delete cascade,
  foreign key (research_run_id, company_id)
    references public.research_runs (id, company_id) on delete set null (research_run_id),
  -- A verified fact must cite a source.
  check (verification_status <> 'verified' or source_url is not null)
);

create index evidence_company_idx on public.evidence (company_id, collected_at desc);
create index evidence_competitor_idx on public.evidence (competitor_id, category);
create index evidence_research_run_idx on public.evidence (research_run_id);

-- -----------------------------------------------------------------------------
-- competitor_snapshots — normalized metrics observed at a point in time
-- -----------------------------------------------------------------------------
create table public.competitor_snapshots (
  id                uuid primary key default gen_random_uuid(),
  company_id        uuid not null references public.companies (id) on delete cascade,
  competitor_id     uuid not null,
  research_run_id   uuid,
  dimension         text not null check (char_length(dimension) between 1 and 100),
  metric_key        text not null check (char_length(metric_key) between 1 and 100),
  value             jsonb,               -- null = unavailable; never invented
  normalized_score  numeric(5, 2) check (normalized_score between 0 and 100),
  is_available      boolean not null default true,
  evidence_ids      uuid[] not null default '{}',
  observed_at       timestamptz not null default now(),
  created_at        timestamptz not null default now(),
  foreign key (competitor_id, company_id)
    references public.competitors (id, company_id) on delete cascade,
  foreign key (research_run_id, company_id)
    references public.research_runs (id, company_id) on delete set null (research_run_id),
  check (is_available or value is null)
);

create index competitor_snapshots_lookup_idx
  on public.competitor_snapshots (company_id, competitor_id, dimension, observed_at desc);
create index competitor_snapshots_research_run_idx on public.competitor_snapshots (research_run_id);

-- -----------------------------------------------------------------------------
-- gap_analyses — comparisons, gaps, opportunities, with evidence references
-- -----------------------------------------------------------------------------
create table public.gap_analyses (
  id               uuid primary key default gen_random_uuid(),
  company_id       uuid not null references public.companies (id) on delete cascade,
  research_run_id  uuid,
  status           public.run_status not null default 'queued',
  framework        jsonb not null default '{}'::jsonb,   -- dimensions + weights used
  comparisons      jsonb not null default '[]'::jsonb,
  gaps             jsonb not null default '[]'::jsonb,
  opportunities    jsonb not null default '[]'::jsonb,
  summary          text,
  evidence_ids     uuid[] not null default '{}',
  -- What Hindsight contributed: recalled memories, detected changes.
  memory_context   jsonb not null default '{}'::jsonb,
  model            text,
  error_message    text,
  requested_by     uuid references auth.users (id) on delete set null,
  completed_at     timestamptz,
  created_at       timestamptz not null default now(),
  unique (id, company_id),
  foreign key (research_run_id, company_id)
    references public.research_runs (id, company_id) on delete set null (research_run_id)
);

create index gap_analyses_company_idx on public.gap_analyses (company_id, created_at desc);
create index gap_analyses_research_run_idx on public.gap_analyses (research_run_id);

-- -----------------------------------------------------------------------------
-- recommendations
-- -----------------------------------------------------------------------------
create table public.recommendations (
  id                        uuid primary key default gen_random_uuid(),
  company_id                uuid not null references public.companies (id) on delete cascade,
  gap_analysis_id           uuid,
  title                     text not null check (char_length(title) between 1 and 300),
  description               text not null check (char_length(description) <= 10000),
  rationale                 text check (char_length(rationale) <= 10000),
  opportunity               text check (char_length(opportunity) <= 5000),
  recommended_actions       jsonb not null default '[]'::jsonb,
  expected_business_impact  text check (char_length(expected_business_impact) <= 5000),
  implementation_difficulty text check (implementation_difficulty in ('low', 'medium', 'high')),
  time_horizon              text check (char_length(time_horizon) <= 100),
  required_resources        jsonb not null default '[]'::jsonb,
  success_metrics           jsonb not null default '[]'::jsonb,
  -- Prioritization factors, 0–100 each.
  expected_impact           numeric(5, 2) check (expected_impact between 0 and 100),
  feasibility               numeric(5, 2) check (feasibility between 0 and 100),
  evidence_confidence       numeric(5, 2) check (evidence_confidence between 0 and 100),
  strategic_fit             numeric(5, 2) check (strategic_fit between 0 and 100),
  priority_score            numeric(5, 2) check (priority_score between 0 and 100),
  scoring_weights           jsonb not null default '{}'::jsonb,
  evidence_ids              uuid[] not null default '{}',
  source                    text not null default 'ai' check (source in ('ai', 'manual')),
  status                    public.recommendation_status not null default 'proposed',
  created_by                uuid references auth.users (id) on delete set null,
  created_at                timestamptz not null default now(),
  updated_at                timestamptz not null default now(),
  unique (id, company_id),
  foreign key (gap_analysis_id, company_id)
    references public.gap_analyses (id, company_id) on delete set null (gap_analysis_id)
);

create index recommendations_company_idx
  on public.recommendations (company_id, status, priority_score desc);
create index recommendations_gap_analysis_idx on public.recommendations (gap_analysis_id);

create trigger recommendations_updated_at before update on public.recommendations
  for each row execute function private.set_updated_at();

-- -----------------------------------------------------------------------------
-- business_actions — execution tracking for a recommendation
-- -----------------------------------------------------------------------------
create table public.business_actions (
  id                     uuid primary key default gen_random_uuid(),
  company_id             uuid not null references public.companies (id) on delete cascade,
  recommendation_id      uuid not null,
  title                  text not null check (char_length(title) between 1 and 300),
  status                 public.action_status not null default 'planned',
  owner_user_id          uuid references auth.users (id) on delete set null,
  owner_name             text check (char_length(owner_name) <= 200),
  start_date             date,
  target_completion_date date,
  actual_completion_date date,
  implementation_notes   text check (char_length(implementation_notes) <= 10000),
  expected_outcome       text check (char_length(expected_outcome) <= 5000),
  actual_outcome         text check (char_length(actual_outcome) <= 5000),
  supporting_metrics     jsonb not null default '{}'::jsonb,
  created_at             timestamptz not null default now(),
  updated_at             timestamptz not null default now(),
  unique (id, company_id),
  foreign key (recommendation_id, company_id)
    references public.recommendations (id, company_id) on delete cascade
);

create index business_actions_company_idx on public.business_actions (company_id, status);
create index business_actions_recommendation_idx on public.business_actions (recommendation_id);
create index business_actions_owner_idx on public.business_actions (owner_user_id);

create trigger business_actions_updated_at before update on public.business_actions
  for each row execute function private.set_updated_at();

-- -----------------------------------------------------------------------------
-- outcomes — measured results compared with a baseline
-- -----------------------------------------------------------------------------
create table public.outcomes (
  id                    uuid primary key default gen_random_uuid(),
  company_id            uuid not null references public.companies (id) on delete cascade,
  recommendation_id     uuid,
  action_id             uuid,
  metric_name           text not null check (char_length(metric_name) between 1 and 200),
  metric_definition     text check (char_length(metric_definition) <= 2000),
  unit                  text check (char_length(unit) <= 50),
  baseline_value        numeric,
  baseline_period_start date,
  baseline_period_end   date,
  observed_value        numeric not null,
  period_start          date not null,
  period_end            date not null,
  source                text not null check (char_length(source) between 1 and 500),
  -- Default 'unknown': an improvement after an action is not proof the action caused it.
  attribution           public.attribution_level not null default 'unknown',
  notes                 text check (char_length(notes) <= 5000),
  recorded_by           uuid references auth.users (id) on delete set null,
  created_at            timestamptz not null default now(),
  foreign key (recommendation_id, company_id)
    references public.recommendations (id, company_id) on delete set null (recommendation_id),
  foreign key (action_id, company_id)
    references public.business_actions (id, company_id) on delete set null (action_id),
  check (period_end >= period_start),
  check (baseline_period_end is null or baseline_period_start is null
         or baseline_period_end >= baseline_period_start)
);

create index outcomes_company_idx on public.outcomes (company_id, period_end desc);
create index outcomes_recommendation_idx on public.outcomes (recommendation_id);
create index outcomes_action_idx on public.outcomes (action_id);

-- -----------------------------------------------------------------------------
-- monitoring_jobs — scheduled competitor monitoring (future)
-- -----------------------------------------------------------------------------
create table public.monitoring_jobs (
  id             uuid primary key default gen_random_uuid(),
  company_id     uuid not null references public.companies (id) on delete cascade,
  competitor_id  uuid,
  schedule       text not null check (char_length(schedule) between 1 and 100),
  research_scope jsonb not null default '{}'::jsonb,
  enabled        boolean not null default true,
  last_run_at    timestamptz,
  next_run_at    timestamptz,
  last_research_run_id uuid,
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now(),
  foreign key (competitor_id, company_id)
    references public.competitors (id, company_id) on delete cascade,
  foreign key (last_research_run_id, company_id)
    references public.research_runs (id, company_id) on delete set null (last_research_run_id)
);

create index monitoring_jobs_company_idx on public.monitoring_jobs (company_id);
create index monitoring_jobs_competitor_idx on public.monitoring_jobs (competitor_id);
create index monitoring_jobs_last_run_idx on public.monitoring_jobs (last_research_run_id);
create index monitoring_jobs_due_idx on public.monitoring_jobs (next_run_at) where enabled;

create trigger monitoring_jobs_updated_at before update on public.monitoring_jobs
  for each row execute function private.set_updated_at();

-- -----------------------------------------------------------------------------
-- memory_events — audit log of Hindsight operations (observability, debugging,
-- and proof of what memory contributed to each analysis). Stores references and
-- outcomes, not memory content.
-- -----------------------------------------------------------------------------
create table public.memory_events (
  id              uuid primary key default gen_random_uuid(),
  company_id      uuid not null references public.companies (id) on delete cascade,
  operation       public.memory_operation not null,
  status          text not null check (status in ('succeeded', 'failed', 'skipped')),
  memory_category text check (char_length(memory_category) <= 100),
  entity_type     text check (char_length(entity_type) <= 100),
  entity_id       uuid,
  latency_ms      integer check (latency_ms >= 0),
  error_message   text,
  metadata        jsonb not null default '{}'::jsonb,
  created_at      timestamptz not null default now()
);

create index memory_events_company_idx on public.memory_events (company_id, created_at desc);
create index memory_events_entity_idx on public.memory_events (entity_type, entity_id);

-- =============================================================================
-- Privileges. anon gets nothing. authenticated gets table privileges, and RLS
-- decides which rows. service_role (backend admin tasks) bypasses RLS.
-- =============================================================================
revoke all on all tables in schema public from anon;
grant select, insert, update, delete on all tables in schema public to authenticated;
grant all on all tables in schema public to service_role;

-- Fields users must never change directly. A table-level UPDATE grant overrides
-- column-level revokes, so revoke UPDATE entirely and re-grant allowed columns.
do $$
declare
  spec record;
  cols text;
begin
  for spec in
    select * from (values
      ('companies',       array['id', 'memory_bank_id', 'created_by', 'created_at']),
      ('company_members', array['id', 'company_id', 'user_id', 'created_at'])
    ) as t(tbl, protected)
  loop
    select string_agg(quote_ident(column_name), ', ' order by ordinal_position)
      into cols
      from information_schema.columns
     where table_schema = 'public' and table_name = spec.tbl
       and column_name <> all (spec.protected);
    execute format('revoke update on public.%I from authenticated', spec.tbl);
    execute format('grant update (%s) on public.%I to authenticated', cols, spec.tbl);
  end loop;
end;
$$;

-- =============================================================================
-- Row Level Security
-- =============================================================================
alter table public.profiles             enable row level security;
alter table public.companies            enable row level security;
alter table public.company_members      enable row level security;
alter table public.competitors          enable row level security;
alter table public.business_metrics     enable row level security;
alter table public.research_runs        enable row level security;
alter table public.evidence             enable row level security;
alter table public.competitor_snapshots enable row level security;
alter table public.gap_analyses         enable row level security;
alter table public.recommendations      enable row level security;
alter table public.business_actions     enable row level security;
alter table public.outcomes             enable row level security;
alter table public.monitoring_jobs      enable row level security;
alter table public.memory_events        enable row level security;

-- profiles: see yourself and people you share a company with; edit only yourself.
create policy profiles_select on public.profiles for select to authenticated
  using (
    id = (select auth.uid())
    or id in (
      select m.user_id from public.company_members m
      where m.company_id in (select private.member_company_ids())
    )
  );
create policy profiles_update on public.profiles for update to authenticated
  using (id = (select auth.uid()))
  with check (id = (select auth.uid()));

-- companies
create policy companies_select on public.companies for select to authenticated
  using (
    id in (select private.member_company_ids())
    or (created_by = (select auth.uid()) and private.company_is_unclaimed(id))
  );
create policy companies_insert on public.companies for insert to authenticated
  with check (created_by = (select auth.uid()));
create policy companies_update on public.companies for update to authenticated
  using (id in (select private.member_company_ids('admin')))
  with check (id in (select private.member_company_ids('admin')));
create policy companies_delete on public.companies for delete to authenticated
  using (id in (select private.member_company_ids('owner')));

-- company_members: members see the roster; admins manage non-owners; owners manage all.
create policy company_members_select on public.company_members for select to authenticated
  using (company_id in (select private.member_company_ids()));
create policy company_members_insert on public.company_members for insert to authenticated
  with check (
    company_id in (select private.member_company_ids('owner'))
    or (company_id in (select private.member_company_ids('admin')) and role <> 'owner')
  );
create policy company_members_update on public.company_members for update to authenticated
  using (
    company_id in (select private.member_company_ids('owner'))
    or (company_id in (select private.member_company_ids('admin')) and role <> 'owner')
  )
  with check (
    company_id in (select private.member_company_ids('owner'))
    or (company_id in (select private.member_company_ids('admin')) and role <> 'owner')
  );
create policy company_members_delete on public.company_members for delete to authenticated
  using (
    user_id = (select auth.uid())  -- anyone may leave (last-owner trigger still applies)
    or company_id in (select private.member_company_ids('owner'))
    or (company_id in (select private.member_company_ids('admin')) and role <> 'owner')
  );

-- Standard tenant tables: viewers read, analysts write, admins delete.
do $$
declare
  t text;
begin
  foreach t in array array[
    'competitors', 'business_metrics', 'research_runs', 'evidence',
    'competitor_snapshots', 'gap_analyses', 'recommendations',
    'business_actions', 'outcomes', 'monitoring_jobs'
  ]
  loop
    execute format(
      'create policy %1$s_select on public.%1$I for select to authenticated
         using (company_id in (select private.member_company_ids()))', t);
    execute format(
      'create policy %1$s_insert on public.%1$I for insert to authenticated
         with check (company_id in (select private.member_company_ids(''analyst'')))', t);
    execute format(
      'create policy %1$s_update on public.%1$I for update to authenticated
         using (company_id in (select private.member_company_ids(''analyst'')))
         with check (company_id in (select private.member_company_ids(''analyst'')))', t);
    execute format(
      'create policy %1$s_delete on public.%1$I for delete to authenticated
         using (company_id in (select private.member_company_ids(''admin'')))', t);
  end loop;
end;
$$;

-- memory_events: read-only audit for members; written by the backend only.
create policy memory_events_select on public.memory_events for select to authenticated
  using (company_id in (select private.member_company_ids()));
create policy memory_events_insert on public.memory_events for insert to authenticated
  with check (company_id in (select private.member_company_ids('analyst')));
revoke update, delete on public.memory_events from authenticated;
