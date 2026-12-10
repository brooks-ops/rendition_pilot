"""Read-only review preparation on existing BPP items, with audited BP allocation.

SIC is never derived from NAICS. Strong P matches are held, never resolved or
closed automatically. Parcel codes require a current unique R match.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor,as_completed
from dataclasses import asdict
from datetime import datetime, timezone
from uuid import uuid4
import requests
import time

from app import active_p_reference, bpp_assignments, bpp_work_claims, bpp_visibility
from app.comptroller import intelligence, lcad_1111
from app.comptroller.cad_review import _request as _database_request
from app.comptroller.jurisdictions import get_jurisdiction_by_district_id
from app.comptroller.new_account_enrichment import assign_appraiser
from app.comptroller.service import ComptrollerServiceError

BP_EMAILS = {'BP1':'jshannon@lubbockcad.org','BP2':'ctrimble@lubbockcad.org',
            'BP3':'lpinedo@lubbockcad.org','BP4':'lflores@lubbockcad.org'}
ACCEPTED_PARCELS = {'EXACT_PROPERTY_MATCH','STRONG_PROPERTY_MATCH'}


def _retry(operation):
    # GET/PATCH and assigning an existing account to the same target are
    # idempotent. Retry network failures, never permission or matching failures.
    for attempt in range(3):
        try:return operation()
        except requests.RequestException:
            if attempt==2:raise
            time.sleep(attempt+1)


def _request(method,table,**kwargs):
    return _retry(lambda:_database_request(method,table,**kwargs))


def _related(table, field, ids, *, scope, select):
    result = {}
    ids = sorted({str(v) for v in ids if v})
    for start in range(0,len(ids),100):
        rows = _request('GET',table,params={**scope,field:'in.('+','.join(ids[start:start+100])+')','select':select,'limit':1000})
        result.update({row[field]:row for row in rows})
    return result


def sic_for(item):
    # SIC is the CAD field. Comptroller NAICS codes have different meanings.
    return str((item.raw.get('account_card_draft') or {}).get('sic') or
               (item.raw.get('evidence') or {}).get('sic') or '').strip()


def row_for(item, jurisdiction, index, parcels, permits, roster):
    sic = sic_for(item)
    if sic=='1111':return None
    address,city=lcad_1111._location(item.source_address or '',item.source_city or '',item.source_zip or '')
    _,exact,candidates=lcad_1111.match_existing(index,names=(item.business_name,item.legal_name),address=address,city=city)
    duplicate='Already Exists' if len(exact)==1 else 'Possible Existing Account' if candidates else 'No Active P Match'
    warnings=[]
    if not sic:warnings.append('SIC needs review; NAICS has not been converted to SIC.')
    if duplicate=='Already Exists':warnings.append('Strong existing P-account match; verify before any new account.')
    elif candidates:warnings.append('Possible active P-account duplicate; investigate the candidate accounts.')
    prop=parcels.get(item.raw.get('property_record_id'))
    reliable=bool(prop and prop.get('tax_year')==2027 and
        str(prop.get('real_account_number') or '').startswith('R') and item.property_match_status in ACCEPTED_PARCELS)
    group=(item.raw.get('evidence') or {}).get('r_account_candidates') or []
    group_members=[parcels.get(c.get('property_id')) for c in group if isinstance(c,dict)]
    if group:
        reliable=bool(reliable and len(group_members)==len(group) and all(p and p.get('tax_year')==2027 and
            (p.get('tug'),p.get('neighborhood'),p.get('map_id'))==(prop.get('tug'),prop.get('neighborhood'),prop.get('map_id')) for p in group_members))
    r_accounts=sorted({p['real_account_number'] for p in group_members if p}) if group else ([prop['real_account_number']] if prop else [])
    if not reliable:warnings.append('Parcel is missing, ambiguous, tentative, or not a current 2027 R account; codes are not auto-filled.')
    tug,nbhd,map_id=(prop.get('tug'),prop.get('neighborhood'),prop.get('map_id')) if reliable else (None,None,None)
    assignment=assign_appraiser(jurisdiction,tug=tug,neighborhood=nbhd) if reliable else None
    code=assignment.appraiser if assignment and assignment.appraiser in lcad_1111.INITIALS else None
    if not code:warnings.append('BP code needs review; no reliable configured neighborhood/TUG assignment.')
    if reliable and not all((tug,nbhd,map_id)):warnings.append('Parcel codes are incomplete; verify TUG, map and neighborhood.')
    target=next((p for p in roster if code and p['email'].lower()==BP_EMAILS[code]),None)
    if code and not target:warnings.append('The mapped BP appraiser does not currently have an eligible BPP login.')
    permit=permits.get(item.raw.get('source_permit_location_id'),{})
    naics=str((permit.get('source_row_raw') or {}).get('naics') or '').strip()
    return {'id':item.id,'source_table':item.source_table,'business_name':item.business_name,'owner_name':item.legal_name,
        'situs':item.source_address,'sic':sic or None,'sic_status':'KNOWN_NON_1111' if sic else 'NEEDS_SIC_REVIEW',
        'naics':naics or None,'duplicate_status':duplicate,'p_accounts':sorted(exact or candidates),
        'property_match_status':item.property_match_status,'property_id':prop['id'] if reliable else None,
        'r_account':prop['real_account_number'] if reliable else None,'r_accounts':r_accounts,'tug':tug,'map_id':map_id,'neighborhood':nbhd,
        'bp_code':code,'appraiser_initials':lcad_1111.INITIALS.get(code),
        'appraiser_label':target['label'] if target else None,'target_user_id':target['id'] if target else None,
        'assignment_basis':assignment.basis if assignment else 'unassigned',
        'assignment_reason':assignment.reason if assignment else 'No reliable parcel match.',
        'assigned_to':item.raw.get('assigned_to'),'assigned_label':next((p['label'] for p in roster if p['id']==item.raw.get('assigned_to')),None),'status':item.status,
        'started':item.status!='NEW' or bool(item.raw.get('account_card_draft')),
        'warnings':warnings,'work_key':bpp_work_claims.work_key(item)}


def prepare(context, *, items=None):
    if context.district_id!=active_p_reference.LCAD_ID:raise ValueError('LCAD review only.')
    jurisdiction=get_jurisdiction_by_district_id(context.district_id)
    if not jurisdiction:raise ValueError('LCAD jurisdiction is not configured.')
    snapshot=active_p_reference.for_1111(context.district_id,include_accounts=True)
    if not snapshot:raise ValueError('Refresh Active P Accounts in Admin first.')
    if items is None:
        items=intelligence.list_intelligence_queue(context.district_id,signal_type='new_business',assigned_to=bpp_visibility.assignment_filter(context))
        items=[i for i in items if (i.raw.get('evidence') or {}).get('workbook_review_kind')!='1111']
    items=[i for i in items if i.district_id==context.district_id and i.signal_type=='new_business' and i.status in {'NEW','IN_REVIEW'} and sic_for(i)!='1111' and bpp_visibility.can_view_item(context,i)]
    parcels=_related('real_property_records','id',[i.raw.get('property_record_id') for i in items]+[c.get('property_id') for i in items for c in ((i.raw.get('evidence') or {}).get('r_account_candidates') or []) if isinstance(c,dict)],
        scope={'jurisdiction_id':f'eq.{jurisdiction.id}'},select='id,tax_year,real_account_number,tug,neighborhood,map_id,source_import_id,source_updated_at')
    permits=_related('comptroller_permit_locations','id',[i.raw.get('source_permit_location_id') for i in items],
        scope={'district_id':f'eq.{context.district_id}'},select='id,source_row_raw')
    roster=bpp_assignments.eligible_roster(context.district_id)
    index=lcad_1111.reference_index(snapshot['accounts'])
    rows=[row_for(i,jurisdiction,index,parcels,permits,roster) for i in items]
    if not active_p_reference.is_current(context.district_id,snapshot['version']):raise ValueError('The active P reference changed. Reload this review.')
    reference={k:v for k,v in snapshot.items() if k!='accounts'}
    return {'reference':reference,'rows':rows,'counts':dict(Counter(r['duplicate_status'] for r in rows)),
        'unknown_sic':sum(not r['sic'] for r in rows),'can_assign':context.role=='admin',
        'items':bpp_work_claims.attach([asdict(i) for i in items],context)}


def latest_run(context):
    if context.role!='admin':return None
    rows=_request('GET','lcad_bpp_review_runs',params={'district_id':f'eq.{context.district_id}','select':'id,status,started_at,finished_at,counts,error','order':'started_at.desc','limit':1})
    return rows[0] if rows else None


def start_run(context):
    if context.role!='admin' or not context.user_id or context.district_id!=active_p_reference.LCAD_ID:raise ValueError('LCAD admin required.')
    previous=latest_run(context)
    if previous and previous['status']=='RUNNING':
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(previous['started_at'].replace('Z','+00:00'))).total_seconds()
        if age<900:return previous,False
        _request('PATCH','lcad_bpp_review_runs',params={'id':f'eq.{previous["id"]}','district_id':f'eq.{context.district_id}','status':'eq.RUNNING'},payload={'status':'FAILED','finished_at':datetime.now(timezone.utc).isoformat(),'error':'Interrupted run; rerun requested.'})
    active=active_p_reference.current(context.district_id)
    if not active:raise ValueError('Refresh Active P Accounts first.')
    run={'reference_version':active['id'],'id':str(uuid4()),'district_id':context.district_id,'actor_id':context.user_id,'status':'RUNNING','counts':{}}
    try:_request('POST','lcad_bpp_review_runs',payload=run)
    except (requests.RequestException,ComptrollerServiceError):
        saved=_request('GET','lcad_bpp_review_runs',params={'id':f'eq.{run["id"]}','district_id':f'eq.{context.district_id}','actor_id':f'eq.{context.user_id}','select':'id,status'})
        if not saved or saved[0]['status']!='RUNNING':raise
    return run,True


def assign_run(context,run_id):
    """Uses existing audited reassignment RPC; never resets review state or drafts."""
    counts=Counter();errors=[]
    def progress(status='RUNNING',error=None):
        _request('PATCH','lcad_bpp_review_runs',params={'id':f'eq.{run_id}','district_id':f'eq.{context.district_id}'},payload={
            'status':status,'counts':dict(counts),'error':error,
            **({'finished_at':datetime.now(timezone.utc).isoformat()} if status!='RUNNING' else {})})
    try:
        plan=_retry(lambda:prepare(context))
        run=_request('GET','lcad_bpp_review_runs',params={'id':f'eq.{run_id}','district_id':f'eq.{context.district_id}','select':'reference_version'})
        if not run or run[0]['reference_version']!=plan['reference']['version']:raise ValueError('Reference changed after assignment was requested.')
        claims=set(_retry(lambda:bpp_work_claims.claims(context.district_id)))
        busy=_request('GET','bpp_active_assignment_work',params={'district_id':f'eq.{context.district_id}','busy':'eq.true','select':'work_key','limit':1000})
        claims.update(r['work_key'] for r in busy)
        conflicts={}
        for r in plan['rows']:
            if r['target_user_id']:conflicts.setdefault(r['work_key'],set()).add(r['target_user_id'])
        pending=[]
        for row in plan['rows']:
            counts['examined']+=1
            if row['duplicate_status']=='Already Exists':counts['held_existing']+=1
            elif row['started'] or row['work_key'] in claims:counts['preserved_started']+=1
            elif not row['target_user_id'] or len(conflicts.get(row['work_key'],set()))!=1:counts['needs_assignment_review']+=1
            elif row['assigned_to']==row['target_user_id']:counts['already_assigned']+=1
            else:pending.append(row)
        progress()
        def apply_one(row):
            try:
                if not _retry(lambda:active_p_reference.is_current(context.district_id,plan['reference']['version'])):return 'reference_changed'
                fresh=_retry(lambda:intelligence.get_intelligence_item(row['source_table'],row['id']))
            except (requests.RequestException,ComptrollerServiceError):return 'assignment_blocked'
            if not fresh or fresh.district_id!=context.district_id:return 'assignment_blocked'
            if fresh.status!='NEW' or fresh.raw.get('account_card_draft'):return 'preserved_started'
            if sic_for(fresh)=='1111' or fresh.raw.get('property_record_id')!=row['property_id'] or fresh.property_match_status not in ACCEPTED_PARCELS:return 'needs_assignment_review'
            try:
                changed=_retry(lambda:bpp_assignments.reassign(context,fresh,row['target_user_id']))
                return 'assigned' if changed else 'already_assigned'
            except (ComptrollerServiceError,ValueError,requests.RequestException):return 'assignment_blocked'
        # Independent account checks overlap network waits. The existing RPC
        # serializes writes and protects reservations with its district lock.
        with ThreadPoolExecutor(max_workers=4) as pool:
            tasks={pool.submit(apply_one,row):row for row in pending}
            for index,task in enumerate(as_completed(tasks)):
                outcome=task.result();counts[outcome]+=1
                if outcome=='assignment_blocked':errors.append({'item_id':tasks[task]['id'],'reason':'Ownership, eligibility, or connection changed; review or retry.'})
                if index%10==0:progress()
        if counts.get('reference_changed'):raise ValueError('Active P reference changed; reload and rerun.')
        progress('COMPLETED',str(errors)[:2000] if errors else None)
    except Exception:
        progress('FAILED','Review preparation or assignment failed. Existing progress is retained; reload and rerun.')
        raise
