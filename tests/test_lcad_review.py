from dataclasses import replace
from unittest.mock import Mock
from uuid import uuid4
import pytest
from fastapi import BackgroundTasks, HTTPException
from app import active_p_reference as ref
from app.comptroller import lcad_review as review,lcad_1111
from app.comptroller.account_card_form import form
from backend import main
from tests.test_new_account_enrichment import make_item,make_jurisdiction
from tests.test_backend_intelligence_queue import make_district


def item(**kwargs):
    values=dict(district_id=ref.LCAD_ID,status='NEW',business_name='New Business',legal_name='Owner',
        source_address='100 Main St',source_city='LUBBOCK',source_state='TX',source_zip='79401',
        property_match_status='EXACT_PROPERTY_MATCH',raw={'property_record_id':'prop','assigned_to':'old'})
    values.update(kwargs);return make_item(**values)


def inputs():
    j=make_jurisdiction(appraiser_assignment_rules={'by_neighborhood':{'0018':'BP1'}})
    parcels={'prop':{'id':'prop','tax_year':2027,'real_account_number':'R100','tug':'4','neighborhood':'0018CND1','map_id':'M1'}}
    roster=[{'id':'james','email':'jshannon@lubbockcad.org','label':'James'}]
    return j,parcels,roster


def test_current_parcel_codes_and_initials_without_inventing_sic():
    j,parcels,roster=inputs()
    row=review.row_for(item(),j,lcad_1111.reference_index({}),parcels,{},roster)
    assert (row['bp_code'],row['appraiser_initials'],row['target_user_id'])==('BP1','JPS','james')
    assert (row['tug'],row['neighborhood'],row['map_id'])==('4','0018CND1','M1')
    assert row['sic'] is None and row['sic_status']=='NEEDS_SIC_REVIEW'
    assert row['duplicate_status']=='No Active P Match'
    assert review.row_for(item(raw={'account_card_draft':{'sic':'1111'}}),j,lcad_1111.reference_index({}),parcels,{},roster) is None


@pytest.mark.parametrize('match,year',[('AMBIGUOUS_PROPERTY_MATCH',2027),('POSSIBLE_PROPERTY_MATCH',2027),('EXACT_PROPERTY_MATCH',2026)])
def test_tentative_or_old_parcel_cannot_supply_assignment(match,year):
    j,parcels,roster=inputs();parcels['prop']['tax_year']=year
    row=review.row_for(item(property_match_status=match),j,lcad_1111.reference_index({}),parcels,{},roster)
    assert row['bp_code'] is None and row['tug'] is None and row['map_id'] is None and row['r_account'] is None


def test_same_active_p_identity_and_situs_is_held_not_resolved():
    j,parcels,roster=inputs()
    index=lcad_1111.reference_index({'P100':{'names':['New Business'],'sites':['100 MAIN ST, LUBBOCK TX 79401']}})
    i=item();row=review.row_for(i,j,index,parcels,{},roster)
    assert row['duplicate_status']=='Already Exists' and row['p_accounts']==['P100']
    assert i.status=='NEW' and i.resolution is None


def test_saved_card_edits_win_over_suggested_codes_and_initials():
    j,_,_=inputs();summary={'appraiser':{'appraiser':'BP1'},'lcad_review':{'bp_code':'BP1','appraiser_initials':'JPS','tug':'4','map_id':'M1','neighborhood':'0018','r_account':'R100'},'personal_property_accounts':[],'exceptions':[]}
    card=form(item(raw={'account_card_draft':{'appraiser':'MY EDIT','tug':'OTHER'}}),j,summary)
    assert card['data']['appraiser']=='MY EDIT' and card['data']['tug']=='OTHER'
    assert card['data']['appraiser_code']=='BP1' and card['data']['section']=='BP1'
    assert card['data']['new_value_year']=='2027'


def test_assignment_run_preserves_started_existing_and_unmapped_items(monkeypatch):
    context=replace(make_district(),district_id=ref.LCAD_ID)
    rows=[]
    for n,changes in enumerate([{}, {'started':True}, {'duplicate_status':'Already Exists'}, {'target_user_id':None}]):
        rows.append(dict(id=str(n),source_table='bpp_intelligence_items',work_key='item:'+str(n),duplicate_status='No Active P Match',started=False,target_user_id='james',assigned_to='old',property_id='prop'))
        rows[-1].update(changes)
    monkeypatch.setattr(review,'prepare',lambda _:dict(reference={'version':'v'},rows=rows))
    writes=[]
    def store(method,table,params=None,payload=None):
        if method=='GET':return [{'reference_version':'v'}] if table=='lcad_bpp_review_runs' else []
        writes.append(payload);return []
    monkeypatch.setattr(review,'_request',store)
    monkeypatch.setattr(review.bpp_work_claims,'claims',lambda _: {})
    monkeypatch.setattr(ref,'is_current',lambda *_:True)
    monkeypatch.setattr(review.intelligence,'get_intelligence_item',lambda *_:item())
    assign=Mock(return_value=1);monkeypatch.setattr(review.bpp_assignments,'reassign',assign)
    review.assign_run(context,'run')
    assign.assert_called_once()
    assert writes[-1]['status']=='COMPLETED'
    assert writes[-1]['counts']=={'examined':4,'assigned':1,'preserved_started':1,'held_existing':1,'needs_assignment_review':1}


def test_other_district_and_staff_cannot_start_assignments(monkeypatch):
    storage=Mock();monkeypatch.setattr(review,'_request',storage)
    for context in [replace(make_district(),district_id='other'),replace(make_district(role='member'),district_id=ref.LCAD_ID)]:
        with pytest.raises(ValueError):review.start_run(context)
    storage.assert_not_called()


def test_review_endpoint_forces_existing_assignment_scope_for_members(monkeypatch):
    context=replace(make_district(role='member'),district_id=ref.LCAD_ID)
    monkeypatch.setattr(main,'require_bpp_access',lambda _:context)
    prepared=Mock(return_value={});monkeypatch.setattr(review,'prepare',prepared)
    main.lcad_review_workspace('list',main.ComptrollerStatusRequest(access_token='x'),BackgroundTasks())
    assert prepared.call_args.args[0].user_id==context.user_id
    with pytest.raises(HTTPException) as denied:main.lcad_review_workspace('assign',main.ComptrollerStatusRequest(access_token='x'),BackgroundTasks())
    assert denied.value.status_code==403


def test_prepare_applies_database_assignment_filter_and_rejects_foreign_rows(monkeypatch):
    context=replace(make_district(role='member'),district_id=ref.LCAD_ID)
    j,_,roster=inputs();j=replace(j,district_id=ref.LCAD_ID)
    monkeypatch.setattr(review,'get_jurisdiction_by_district_id',lambda _:j)
    monkeypatch.setattr(ref,'for_1111',lambda *a,**kw:{'version':'v','accounts':{},'metrics':{'accounts':1}})
    monkeypatch.setattr(ref,'is_current',lambda *_:True)
    foreign=item(district_id='other',raw={'assigned_to':context.user_id})
    mine=item(raw={'assigned_to':context.user_id})
    listing=Mock(return_value=[foreign,mine]);monkeypatch.setattr(review.intelligence,'list_intelligence_queue',listing)
    monkeypatch.setattr(review,'_related',lambda *a,**kw:{})
    monkeypatch.setattr(review.bpp_assignments,'eligible_roster',lambda _:roster)
    monkeypatch.setattr(review.bpp_work_claims,'attach',lambda rows,ctx:rows)
    result=review.prepare(context)
    assert listing.call_args.kwargs['assigned_to']==context.user_id
    assert len(result['rows'])==1 and len(result['items'])==1


def test_transient_network_failure_retries_without_hiding_permission_failures(monkeypatch):
    import requests
    monkeypatch.setattr(review.time,'sleep',lambda _:None)
    op=Mock(side_effect=[requests.ReadTimeout('temporary'),{'ok':True}])
    assert review._retry(op)=={'ok':True} and op.call_count==2
    denied=Mock(side_effect=ValueError('permission'))
    with pytest.raises(ValueError):review._retry(denied)
    assert denied.call_count==1


def test_same_building_account_group_retains_both_links_and_common_codes_on_card():
    j,parcels,roster=inputs()
    first=parcels['prop'];first['real_account_number']='R75148'
    parcels['second']={**first,'id':'second','real_account_number':'R75230'}
    group=[{'property_id':'prop','r_account':'R75148'},{'property_id':'second','r_account':'R75230'}]
    i=item(raw={'property_record_id':'prop','evidence':{'lcad_non1111_upload':True,'r_account_candidates':group},'assigned_to':'james'})
    row=review.row_for(i,j,lcad_1111.reference_index({}),parcels,{},roster)
    assert row['r_accounts']==['R75148','R75230'] and row['bp_code']=='BP1'
    card=form(i,j,{'appraiser':{},'lcad_review':row,'personal_property_accounts':[],'exceptions':[]})
    assert card['data']['property_link']=='R75148, R75230'
    assert card['data']['appraiser']=='JPS' and card['data']['tug']=='4'
    assert card['data']['sic']==card['data']['legal_description']==''
    parcels['second']['map_id']='CHANGED'
    changed=review.row_for(i,j,lcad_1111.reference_index({}),parcels,{},roster)
    assert changed['target_user_id'] is None and changed['r_accounts']==['R75148','R75230']
