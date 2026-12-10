begin;
create table public.active_p_reference_batches (
 id uuid primary key,
 district_id uuid not null references public.districts(id),
 filename text not null, sha256 text not null,
 created_by uuid not null, created_at timestamptz not null default now(),
 activated_by uuid, activated_at timestamptz,
 status text not null default 'STAGING' check (status in ('STAGING','READY','ACTIVE','SUPERSEDED')),
 summary jsonb not null,
 previous_batch_id uuid,
 unique(district_id,id),
 check (district_id='eaf6d75a-6225-4a34-9d32-f372888c0470'::uuid)
);
create table public.active_p_reference_accounts (
 district_id uuid not null,
 batch_id uuid not null,
 account_number text not null check(account_number ~ '^P[0-9]+$'),
 rows jsonb not null check(jsonb_typeof(rows)='array' and jsonb_array_length(rows)>0),
 primary key(batch_id,account_number),
 foreign key(district_id,batch_id) references public.active_p_reference_batches(district_id,id)
);
create table public.active_p_reference_current (
 district_id uuid primary key references public.districts(id),
 batch_id uuid not null,
 foreign key(district_id,batch_id) references public.active_p_reference_batches(district_id,id)
);
-- Backend-only tables. App membership is rechecked on every request; no user
-- metadata, browser district IDs or browser-held service credentials are trusted.
alter table public.active_p_reference_batches enable row level security;
alter table public.active_p_reference_accounts enable row level security;
alter table public.active_p_reference_current enable row level security;
revoke all on public.active_p_reference_batches,public.active_p_reference_accounts,public.active_p_reference_current from public,anon,authenticated;
grant select,insert,update on public.active_p_reference_batches to service_role;
grant select,insert on public.active_p_reference_accounts to service_role;
grant select,insert,update on public.active_p_reference_current to service_role;
-- Explicit backend policies also support local service roles without BYPASSRLS.
create policy active_p_batches_backend on public.active_p_reference_batches to service_role using(true) with check(true);
create policy active_p_accounts_backend on public.active_p_reference_accounts to service_role using(true) with check(true);
create policy active_p_current_backend on public.active_p_reference_current to service_role using(true) with check(true);
create function public.activate_active_p_reference(p_district uuid,p_batch uuid,p_actor uuid)
returns jsonb language plpgsql security invoker set search_path=public as $$
declare b public.active_p_reference_batches; old_id uuid; n bigint;
begin
 -- Serialize even the first activation, when no current row exists yet.
 perform pg_advisory_xact_lock(hashtextextended('active-p:'||p_district::text,0));
 select * into b from public.active_p_reference_batches where id=p_batch and district_id=p_district for update;
 if not found then raise exception 'Preview not found for this district'; end if;
 select batch_id into old_id from public.active_p_reference_current where district_id=p_district;
 if old_id=p_batch then return jsonb_build_object('batch_id',p_batch,'status','ACTIVE'); end if;
 if b.status<>'READY' then raise exception 'Preview is incomplete or already superseded'; end if;
 if old_id is distinct from b.previous_batch_id then raise exception 'Reference changed since preview. Preview the file again.'; end if;
 select count(*) into n from public.active_p_reference_accounts where batch_id=p_batch and district_id=p_district;
 if n=0 or n<>(b.summary->>'unique_accounts')::bigint then raise exception 'Preview record count is incomplete'; end if;
 update public.active_p_reference_batches set status='SUPERSEDED' where id=old_id and district_id=p_district;
 update public.active_p_reference_batches set status='ACTIVE',activated_at=now(),activated_by=p_actor where id=p_batch and district_id=p_district;
 insert into public.active_p_reference_current(district_id,batch_id) values(p_district,p_batch)
 on conflict(district_id) do update set batch_id=excluded.batch_id;
 return jsonb_build_object('batch_id',p_batch,'status','ACTIVE');
end $$;
revoke all on function public.activate_active_p_reference(uuid,uuid,uuid) from public,anon,authenticated;
grant execute on function public.activate_active_p_reference(uuid,uuid,uuid) to service_role;
commit;
