begin;
-- Backend-only atomic delivery into the existing queue, ownership and audit tables.
create or replace function public.lcad_send_workbook_reviews(
 p_district uuid,p_actor uuid,p_reference uuid,p_jurisdiction uuid,p_rows jsonb)
returns jsonb language plpgsql security invoker set search_path=public,pg_temp as $$
declare r jsonb;existing public.bpp_intelligence_items;v_item_id uuid;target uuid;key text;
 created_count integer:=0;reused_count integer:=0;preserved_count integer:=0;assigned_count integer:=0;
begin
 if p_actor is distinct from 'fdf2ea0d-8a01-4d54-a325-878eddc694bc'::uuid or p_district is distinct from 'eaf6d75a-6225-4a34-9d32-f372888c0470'::uuid or
 not exists(select 1 from district_users where district_id=p_district and user_id=p_actor and role='admin') then raise exception 'LCAD admin required';end if;
 if jsonb_typeof(p_rows) is distinct from 'array' or jsonb_array_length(p_rows)>5000 then raise exception 'Invalid workbook delivery';end if;
 perform pg_advisory_xact_lock(hashtextextended('active-p:'||p_district::text,0));
 perform pg_advisory_xact_lock(hashtextextended(p_district::text,0));
 if not exists(select 1 from active_p_reference_current where district_id=p_district and batch_id=p_reference) then raise exception 'Active P reference changed; check workbook again';end if;
 if not exists(select 1 from jurisdictions where id=p_jurisdiction and district_id=p_district) then raise exception 'Invalid district jurisdiction';end if;
 for r in select value from jsonb_array_elements(p_rows) loop
  target=(r->>'target')::uuid;
  if not exists(select 1 from district_users where district_id=p_district and user_id=target and lower(email)=
   case r->'evidence'->'card_defaults'->>'appraiser_code'
    when 'BP1' then 'jshannon@lubbockcad.org' when 'BP2' then 'ctrimble@lubbockcad.org'
    when 'BP3' then 'lpinedo@lubbockcad.org' when 'BP4' then 'lflores@lubbockcad.org' else '' end)
  then raise exception 'BP appraiser is no longer eligible';end if;
  if not exists(select 1 from real_property_records where id=(r->>'property_id')::uuid and jurisdiction_id=p_jurisdiction and tax_year=2027 and real_account_number=r->>'r_account'
    and tug is not distinct from r->>'tug' and neighborhood is not distinct from r->>'neighborhood' and map_id is not distinct from r->>'map_id')
  then raise exception 'Linked parcel changed; check workbook again';end if;
  if r->'evidence'->>'duplicate_status'='Already Exists' or r->>'key' not like p_district::text||':%' then raise exception 'Invalid review row';end if;
  existing=null;
  if nullif(r->>'existing_item_id','') is not null then
   select * into existing from bpp_intelligence_items where id=(r->>'existing_item_id')::uuid and district_id=p_district and signal_type='new_business' for update;
   if not found then raise exception 'Existing review changed; check workbook again';end if;
  else
   select * into existing from bpp_intelligence_items where signal_type='new_business' and source='lcad_non1111_workbook' and source_record_id=r->>'key' and district_id=p_district for update;
  end if;
  if existing.id is not null then
   key=case when nullif(trim(existing.matched_account_number),'') is not null then 'account:'||upper(trim(existing.matched_account_number)) else 'item:bpp_intelligence_items:'||existing.id end;
   if existing.status<>'NEW' or existing.account_card_draft is not null or
    (existing.property_record_id is not null and existing.property_record_id<>(r->>'property_id')::uuid) or
    exists(select 1 from bpp_work_claims where district_id=p_district and (work_key=key or (source_table='bpp_intelligence_items' and item_id=existing.id::text))) or
    exists(select 1 from bpp_active_assignment_work where district_id=p_district and work_key=key and busy)
   then preserved_count=preserved_count+1;continue;end if;
   if existing.assigned_to is distinct from target then
    perform bpp_reassign_account(p_district,p_actor,key,target);
    assigned_count=assigned_count+1;
   end if;
   update bpp_intelligence_items set evidence=coalesce(evidence,'{}'::jsonb)||(r->'evidence'),
    property_record_id=(r->>'property_id')::uuid,property_match_status='EXACT_PROPERTY_MATCH',
    property_account_number=r->>'r_account',matched_address=r->>'source_address',
    tug=r->>'tug',map_id=r->>'map_id',neighborhood=r->>'neighborhood' where id=existing.id;
   reused_count=reused_count+1;continue;
  end if;
  insert into bpp_intelligence_items(jurisdiction_id,district_id,signal_type,source,source_record_id,status,
   classification,priority,confidence,is_ambiguous,business_name,legal_name,source_address,source_city,source_state,source_zip,
   assigned_to,assigned_at,property_record_id,property_match_status,property_account_number,matched_address,tug,map_id,neighborhood,
   match_reason,recommended_action,evidence,first_detected_at)
  values(p_jurisdiction,p_district,'new_business','lcad_non1111_workbook',r->>'key','NEW',
   case when r->'evidence'->>'duplicate_status'='Possible Existing Account' then 'POSSIBLE_EXISTING_ACCOUNT' else 'NO_ACCOUNT_FOUND' end,
   'MEDIUM','UNMATCHED',r->'evidence'->>'duplicate_status'='Possible Existing Account',r->>'business_name',r->>'legal_name',r->>'source_address',r->>'source_city',r->>'source_state',r->>'source_zip',
   target,clock_timestamp(),(r->>'property_id')::uuid,'EXACT_PROPERTY_MATCH',r->>'r_account',r->>'source_address',r->>'tug',r->>'map_id',r->>'neighborhood',
   'Workbook checked against active P accounts. Linked R parcel verified; business account identity still requires appraiser review.',
   'New account review: verify possible P accounts and enter value, valuation method, legal description, type code and SIC.',r->'evidence',clock_timestamp())
  on conflict(jurisdiction_id,signal_type,source,source_record_id) do nothing returning id into v_item_id;
  if v_item_id is not null then
   insert into bpp_assignment_events(district_id,source_table,item_id,work_key,assigned_to,actor_id,reason)
   values(p_district,'bpp_intelligence_items',v_item_id,'item:bpp_intelligence_items:'||v_item_id,target,p_actor,'LCAD non-1111 workbook delivery by verified BP code');
   created_count=created_count+1;assigned_count=assigned_count+1;
  else reused_count=reused_count+1;end if;
 end loop;
 insert into lcad_bpp_review_runs(id,district_id,actor_id,reference_version,status,finished_at,counts)
 values(gen_random_uuid(),p_district,p_actor,p_reference,'COMPLETED',clock_timestamp(),jsonb_build_object('workbook_created',created_count,'workbook_reused',reused_count,'workbook_preserved',preserved_count,'workbook_assigned',assigned_count));
 return jsonb_build_object('created',created_count,'reused',reused_count,'preserved_started_or_completed',preserved_count,'assigned',assigned_count);
end $$;
revoke all on function public.lcad_send_workbook_reviews(uuid,uuid,uuid,uuid,jsonb) from public,anon,authenticated;
grant execute on function public.lcad_send_workbook_reviews(uuid,uuid,uuid,uuid,jsonb) to service_role;
notify pgrst,'reload schema';
commit;
