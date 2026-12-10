create table public.lcad_1111_p_account_reference (
    district_id uuid primary key references public.districts(id) on delete cascade,
    tax_year integer not null,
    source_as_of date not null,
    imported_at timestamptz not null default now(),
    imported_by uuid not null,
    version uuid not null,
    metrics jsonb not null,
    accounts jsonb not null
);

alter table public.lcad_1111_p_account_reference enable row level security;
revoke all on public.lcad_1111_p_account_reference from public, anon, authenticated;
grant select, insert, update on public.lcad_1111_p_account_reference to service_role;
