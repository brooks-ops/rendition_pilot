begin;
create table public.lcad_bpp_review_runs (
 id uuid primary key,
 district_id uuid not null references public.districts(id),
 actor_id uuid not null,
 reference_version uuid not null,
 status text not null check(status in ('RUNNING','COMPLETED','FAILED')),
 started_at timestamptz not null default now(),
 finished_at timestamptz,
 counts jsonb not null default '{}',
 error text,
 foreign key(district_id,reference_version) references public.active_p_reference_batches(district_id,id),
 check(district_id='eaf6d75a-6225-4a34-9d32-f372888c0470'::uuid)
);
create unique index lcad_bpp_review_one_run on public.lcad_bpp_review_runs(district_id) where status='RUNNING';
alter table public.lcad_bpp_review_runs enable row level security;
revoke all on public.lcad_bpp_review_runs from public,anon,authenticated;
grant select,insert,update on public.lcad_bpp_review_runs to service_role;
create policy lcad_bpp_review_backend on public.lcad_bpp_review_runs to service_role using(true) with check(true);
commit;
