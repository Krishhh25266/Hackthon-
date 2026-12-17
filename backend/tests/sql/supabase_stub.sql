-- TEST ONLY. Minimal stand-in for what a Supabase project already provides
-- (roles, auth schema, auth.uid()/auth.jwt()), so migrations and RLS policies
-- can be exercised against a plain local Postgres. Never apply to Supabase.
-- Roles are cluster-wide, so create them idempotently.
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then
    create role anon nologin noinherit;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then
    create role authenticated nologin noinherit;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then
    create role service_role nologin noinherit bypassrls;
  end if;
  -- The backend's login role. As in Supabase, it can switch into these roles.
  if not exists (select 1 from pg_roles where rolname = 'app_backend') then
    create role app_backend login noinherit;
  end if;
end;
$$;
grant anon, authenticated, service_role to app_backend;

create schema auth;
grant usage on schema auth to anon, authenticated, service_role;
create schema extensions;

create table auth.users (
  id uuid primary key,
  email text,
  raw_app_meta_data jsonb default '{}'::jsonb,
  raw_user_meta_data jsonb default '{}'::jsonb,
  created_at timestamptz default now()
);

-- Same definitions as Supabase's auth helpers.
create function auth.uid() returns uuid language sql stable as $$
  select coalesce(
    nullif(current_setting('request.jwt.claim.sub', true), ''),
    (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub')
  )::uuid
$$;
create function auth.jwt() returns jsonb language sql stable as $$
  select coalesce(
    nullif(current_setting('request.jwt.claim', true), ''),
    nullif(current_setting('request.jwt.claims', true), '')
  )::jsonb
$$;
grant execute on function auth.uid(), auth.jwt() to anon, authenticated, service_role;
grant usage on schema public to anon, authenticated, service_role, app_backend;
