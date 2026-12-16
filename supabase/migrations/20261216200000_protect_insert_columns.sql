-- Users must not choose server-controlled values on INSERT either.
-- companies.memory_bank_id is assigned by the backend (service_role) when the
-- company's Hindsight bank is provisioned; letting a user pre-set it would let
-- them claim another company's bank identifier.
-- As with UPDATE, a table-level grant overrides column revokes, so revoke
-- INSERT entirely and re-grant the allowed columns.
do $$
declare
  cols text;
begin
  select string_agg(quote_ident(column_name), ', ' order by ordinal_position)
    into cols
    from information_schema.columns
   where table_schema = 'public' and table_name = 'companies'
     and column_name <> all (array['memory_bank_id', 'created_at', 'updated_at']);
  revoke insert on public.companies from authenticated;
  execute format('grant insert (%s) on public.companies to authenticated', cols);
end;
$$;
