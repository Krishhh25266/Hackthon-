-- =============================================================================
-- Research engine: raw source documents and run concurrency.
--
-- source_documents keeps what was actually retrieved (search excerpt or
-- extracted page), with provenance. Evidence rows point at the document they
-- came from, so every claim can be traced back to retrieved text.
-- =============================================================================

create table public.source_documents (
  id                 uuid primary key default gen_random_uuid(),
  company_id         uuid not null references public.companies (id) on delete cascade,
  research_run_id    uuid,
  competitor_id      uuid,           -- null = about the company itself / the market
  url                text not null check (char_length(url) between 1 and 4096),
  title              text check (char_length(title) <= 1000),
  source_type        text not null check (char_length(source_type) between 1 and 100),
  provider           text not null check (provider in ('tavily', 'firecrawl', 'mock')),
  retrieval_method   text not null check (retrieval_method in ('search', 'extraction')),
  content            text check (char_length(content) <= 200000),
  content_sha256     text check (content_sha256 ~ '^[0-9a-f]{64}$'),
  content_truncated  boolean not null default false,
  publication_date   date,
  fetched_at         timestamptz not null default now(),
  metadata           jsonb not null default '{}'::jsonb,
  created_at         timestamptz not null default now(),
  unique (id, company_id),
  foreign key (research_run_id, company_id)
    references public.research_runs (id, company_id) on delete set null (research_run_id),
  foreign key (competitor_id, company_id)
    references public.competitors (id, company_id) on delete cascade
);

create index source_documents_company_idx on public.source_documents (company_id, fetched_at desc);
create index source_documents_run_idx on public.source_documents (research_run_id);
create index source_documents_competitor_idx on public.source_documents (competitor_id);
create index source_documents_url_idx on public.source_documents (company_id, url);

alter table public.evidence add column source_document_id uuid;
alter table public.evidence
  add constraint evidence_source_document_fk
  foreign key (source_document_id, company_id)
  references public.source_documents (id, company_id) on delete set null (source_document_id);
create index evidence_source_document_idx on public.evidence (source_document_id);

-- At most one active research run per company (concurrency guard + cost control).
create unique index research_runs_one_active_per_company
  on public.research_runs (company_id) where status in ('queued', 'running');

-- Privileges and RLS, same model as other tenant tables.
revoke all on public.source_documents from anon;
grant select, insert, update, delete on public.source_documents to authenticated;
grant all on public.source_documents to service_role;
alter table public.source_documents enable row level security;

create policy source_documents_select on public.source_documents for select to authenticated
  using (company_id in (select private.member_company_ids()));
create policy source_documents_insert on public.source_documents for insert to authenticated
  with check (company_id in (select private.member_company_ids('analyst')));
create policy source_documents_update on public.source_documents for update to authenticated
  using (company_id in (select private.member_company_ids('analyst')))
  with check (company_id in (select private.member_company_ids('analyst')));
create policy source_documents_delete on public.source_documents for delete to authenticated
  using (company_id in (select private.member_company_ids('admin')));
