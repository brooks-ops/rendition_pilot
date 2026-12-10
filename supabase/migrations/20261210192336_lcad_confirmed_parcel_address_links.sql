begin;
-- Approved business-address -> real-parcel relationships, including alternate
-- frontage addresses. Original approvals are retained when a link is revoked.
create table public.lcad_parcel_address_links (
 id uuid primary key default gen_random_uuid(),
 district_id uuid not null references public.districts(id),
 jurisdiction_id uuid not null references public.jurisdictions(id),
 address_key text not null check(length(address_key) between 3 and 300),
 source_address text not null,
 city text,zip text,
 r_account text not null check(r_account ~ '^R[0-9]+$'),
 approved_by uuid not null check(approved_by='fdf2ea0d-8a01-4d54-a325-878eddc694bc'::uuid),approved_at timestamptz not null default now(),
 approval_reason text not null check(length(approval_reason)>10),
 active boolean not null default true,revoked_by uuid,revoked_at timestamptz,
 check(district_id='eaf6d75a-6225-4a34-9d32-f372888c0470'::uuid),
 unique(district_id,jurisdiction_id,address_key,r_account,approved_at)
);
create index lcad_parcel_address_key on public.lcad_parcel_address_links(district_id,jurisdiction_id,address_key) where active;
alter table public.lcad_parcel_address_links enable row level security;
revoke all on public.lcad_parcel_address_links from public,anon,authenticated;
grant select,insert,update on public.lcad_parcel_address_links to service_role;
create policy lcad_parcel_links_backend on public.lcad_parcel_address_links to service_role using(true) with check(true);
notify pgrst,'reload schema';
commit;
