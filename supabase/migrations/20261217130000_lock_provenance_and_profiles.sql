-- Pre-merge review fixes.
--
-- 1. Research provenance and the memory audit log are backend records. Members could
--    still write them directly through the Data API (e.g. insert "verified" evidence,
--    rewrite a research run's stats, add memory audit rows), bypassing the backend
--    that alone collects and labels them. Writes now come only from the backend's
--    service role; members keep read access, and admins keep delete (data removal).
-- 2. profiles.email is shown in member lists, so it must come from Supabase Auth and
--    not be user-editable; it is now kept in sync with auth.users.

-- -----------------------------------------------------------------------------
-- 1. Backend-only writes for research and memory audit records
-- -----------------------------------------------------------------------------
drop policy evidence_insert on public.evidence;
drop policy evidence_update on public.evidence;
drop policy research_runs_insert on public.research_runs;
drop policy research_runs_update on public.research_runs;
drop policy source_documents_insert on public.source_documents;
drop policy source_documents_update on public.source_documents;
drop policy memory_events_insert on public.memory_events;

revoke insert, update on public.evidence         from authenticated;
revoke insert, update on public.research_runs    from authenticated;
revoke insert, update on public.source_documents from authenticated;
revoke insert         on public.memory_events    from authenticated;

-- -----------------------------------------------------------------------------
-- 2. Profiles: users may edit their display name only; email follows Supabase Auth
-- -----------------------------------------------------------------------------
revoke insert, update on public.profiles from authenticated;
grant update (full_name) on public.profiles to authenticated;

-- SECURITY DEFINER: runs on auth.users changes (as Supabase Auth's role) and writes only
-- the changed user's own profile row, from values in the auth row.
create function private.sync_profile_email()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  update public.profiles set email = new.email where id = new.id;
  return new;
end;
$$;
revoke all on function private.sync_profile_email() from public;

create trigger on_auth_user_email_changed
  after update of email on auth.users
  for each row
  when (old.email is distinct from new.email)
  execute function private.sync_profile_email();

-- Correct any profile emails changed before this migration.
update public.profiles p
   set email = u.email
  from auth.users u
 where u.id = p.id and p.email is distinct from u.email;
