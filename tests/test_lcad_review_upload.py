import base64
from dataclasses import replace
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from app import active_p_reference as ref
from app.comptroller import lcad_review_upload as upload
from backend import main
from tests.test_lcad_1111 import excel,card
from tests.test_lcad_review import inputs
from tests.test_backend_intelligence_queue import make_district


def classify(data,accounts=None,parcels=None):
    rows,excluded=upload.parse(excel(data));j,_,roster=inputs()
    return upload.classify(rows,accounts or {},j,{k:{'id':k,'real_account_number':k,**v} for k,v in (parcels or {}).items()},roster),excluded


def test_file_workflow_classifies_exact_possible_and_new_without_printing():
    accounts={'P1':{'names':['LEMONS LLC'],'sites':['81 FIRST ST STE 5, LUBBOCK TX 79401']}}
    rows,excluded=classify([card(SIC='2222'),card(SIC='2222',OP_ADDRESS='81 FIRST ST STE 9'),card(SIC='3333',OPERATING_NAME='NEW BUSINESS',OWNER_NAME='NEW OWNER',OP_ADDRESS='7 TEST ST'),card()],accounts)
    assert excluded==1
    assert [r['status'] for r in rows]==['Already Exists',upload.REVIEW,upload.REVIEW]
    assert rows[1]['duplicate_status']=='Possible Existing Account' and rows[1]['p_accounts']==['P1']
    assert rows[2]['duplicate_status']=='No Active P Match'
    assert all(r['status']!='Ready to Print' for r in rows)


def test_missing_sic_incomplete_address_and_repeated_rows_are_explicitly_flagged():
    data={'OPERATING_NAME':'NEW SHOP','OP_ADDRESS':'','OP_CITY':'','OP_STATE':'TX'}
    rows,_=classify([data,data])
    assert all(r['batch_duplicate'] and r['sic'] is None and r['status']==upload.REVIEW for r in rows)
    assert any('incomplete' in w for w in rows[0]['warnings'])
    assert any('SIC needs review' in w for w in rows[0]['warnings'])
    with pytest.raises(ValueError,match='No non-1111'):upload.parse(excel([card()]))


def test_only_current_linked_parcel_matching_situs_supplies_bp_and_codes():
    prop={'tax_year':2027,'situs_address_raw':'81 FIRST ST STE 5','situs_city':'LUBBOCK','situs_zip':'79401','tug':'4','neighborhood':'0018CND1','map_id':'M1'}
    rows,_=classify([card(SIC='2222')],parcels={'R123':prop})
    assert (rows[0]['bp_code'],rows[0]['appraiser_initials'],rows[0]['target_user_id'])==('BP1','JPS','james')
    assert rows[0]['map_id']=='M1'
    for change in [{'tax_year':2026},{'situs_address_raw':'900 OTHER ST'},{'situs_city':'DALLAS'}]:
        rows,_=classify([card(SIC='2222',Appraiser='BP4')],parcels={'R123':{**prop,**change}})
        assert rows[0]['bp_code'] is None and rows[0]['tug'] is None


def test_check_scopes_reads_preserves_reference_and_rejects_stale_snapshot(monkeypatch):
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id='fdf2ea0d-8a01-4d54-a325-878eddc694bc');j,_,roster=inputs()
    monkeypatch.setattr(upload.lcad_review,'get_jurisdiction_by_district_id',lambda _:j)
    monkeypatch.setattr(ref,'for_1111',lambda *a,**k:{'version':'v1','accounts':{},'metrics':{'accounts':10}})
    monkeypatch.setattr(ref,'is_current',lambda *a:True)
    monkeypatch.setattr(upload.bpp_assignments,'eligible_roster',lambda _:roster)
    calls=[]
    def request(method,table,params):
        calls.append((method,table,params));return []
    monkeypatch.setattr(upload.lcad_review,'_request',request)
    data=upload.check(context,excel([card(SIC='2222')]))
    assert data['counts']=={upload.REVIEW:1} and 'data' not in data['rows'][0]
    assert all(m=='GET' and p['jurisdiction_id']=='eq.'+j.id for m,t,p in calls)
    assert all(p['tax_year']=='eq.2027' for m,t,p in calls if t=='real_property_records')
    assert all(p['district_id']=='eq.'+ref.LCAD_ID and p['active']=='eq.true' for m,t,p in calls if t=='lcad_parcel_address_links')
    monkeypatch.setattr(ref,'is_current',lambda *a:False)
    with pytest.raises(ValueError,match='changed'):upload.check(context,excel([card(SIC='2222')]))
    with pytest.raises(ValueError,match='LCAD'):upload.check(replace(context,district_id='other'),b'')


def test_ambiguous_duplicate_r_parcels_are_not_silently_overwritten(monkeypatch):
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id='fdf2ea0d-8a01-4d54-a325-878eddc694bc');j,_,roster=inputs()
    monkeypatch.setattr(upload.lcad_review,'get_jurisdiction_by_district_id',lambda _:j)
    monkeypatch.setattr(ref,'for_1111',lambda *a,**k:{'version':'v','accounts':{}})
    monkeypatch.setattr(ref,'is_current',lambda *a:True)
    monkeypatch.setattr(upload.bpp_assignments,'eligible_roster',lambda _:roster)
    prop={'id':'prop','real_account_number':'R123','tax_year':2027,'situs_address_raw':'81 FIRST ST STE 5','situs_city':'LUBBOCK','situs_zip':'79401','tug':'4','neighborhood':'0018','map_id':'M'}
    monkeypatch.setattr(upload.lcad_review,'_request',lambda *a,**k:[prop,{**prop,'id':'other-prop','real_account_number':'R123'}])
    result=upload.check(context,excel([card(SIC='2222')]))
    assert result['rows'][0]['bp_code'] is None


def test_upload_endpoint_validates_auth_encoding_and_count_without_writes(monkeypatch):
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id='fdf2ea0d-8a01-4d54-a325-878eddc694bc')
    monkeypatch.setattr(main,'require_bpp_access',lambda _:context)
    check=Mock(return_value={'rows':[]});monkeypatch.setattr(upload,'check',check)
    main.lcad_review_upload_check(main.Lcad1111Request(access_token='x',file_base64=base64.b64encode(b'workbook').decode()))
    check.assert_called_once_with(context,b'workbook')
    with pytest.raises(HTTPException) as error:main.lcad_review_upload_check(main.Lcad1111Request(access_token='x',file_base64='!!invalid!!'))
    assert error.value.status_code==400
    monkeypatch.setattr(main,'require_bpp_access',lambda _:replace(context,district_id='foreign'))
    with pytest.raises(HTTPException) as denied:main.lcad_review_upload_check(main.Lcad1111Request(access_token='x',file_base64='eA=='))
    assert denied.value.status_code==403


def test_only_brooks_can_run_either_workbook_tool_even_if_another_user_is_admin(monkeypatch):
    from app.comptroller.lcad_access import OWNER_USER_ID
    owner=replace(make_district(),district_id=ref.LCAD_ID,user_id=OWNER_USER_ID)
    for context in [replace(owner,user_id=str(__import__('uuid').uuid4())),replace(owner,role='member'),replace(owner,district_id='foreign')]:
        monkeypatch.setattr(main,'require_bpp_access',lambda _,ctx=context:ctx)
        for call in [lambda:main.lcad_review_upload_check(main.Lcad1111Request(access_token='x')),lambda:main.lcad_1111_workspace('status',main.Lcad1111Request(access_token='x'))]:
            with pytest.raises(HTTPException) as denied:call()
            assert denied.value.status_code==403


def test_dispatch_rechecks_file_and_reference_and_routes_only_eligible_rows(monkeypatch):
    from app.comptroller.lcad_access import OWNER_USER_ID
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id=OWNER_USER_ID)
    j,_,_=inputs()
    base=dict(property_id='prop',target_user_id='james',status=upload.REVIEW,business_name='New Business',owner_name='Owner',data=card(SIC='2222'),
        r_account='R123',tug='4',map_id='M1',neighborhood='0018',bp_code='BP1',appraiser_initials='JPS',sheet='Review',row=2,duplicate_status='No Active P Match',p_accounts=[],warnings=[])
    prepared={'reference':{'version':'v1'},'upload_digest':'hash','rows':[base,{**base,'status':'Already Exists'},{**base,'target_user_id':None},{**base,'row':5}]}
    monkeypatch.setattr(upload,'check',lambda *a,**k:prepared)
    monkeypatch.setattr(upload.lcad_review,'get_jurisdiction_by_district_id',lambda _:j)
    calls=[]
    def request(method,table,**kwargs):
        calls.append((method,table,kwargs));return [] if method=='GET' else {'created':1,'assigned':1}
    monkeypatch.setattr(upload.lcad_review,'_request',request)
    with pytest.raises(ValueError,match='changed'):upload.dispatch(context,b'x',reference_version='old',upload_digest='hash')
    assert not calls
    result=upload.dispatch(context,b'x',reference_version='v1',upload_digest='hash')
    assert result['counts']=={'held_duplicates':1,'needs_assignment_review':1,'repeated_rows_skipped':1,'created':1,'assigned':1}
    planned=calls[-1][2]['payload']['p_rows'];assert len(planned)==1 and planned[0]['target']=='james'
    defaults=planned[0]['evidence']['card_defaults']
    assert all(k not in defaults for k in ['sic','legal_description','segments'])
    assert defaults['appraiser']=='JPS' and defaults['property_link']=='R123'


def test_uploaded_card_prefills_source_facts_but_appraisal_decisions_are_manual_and_saved_edits_win():
    from app.comptroller.account_card_form import form,require_appraiser_completion
    from app.comptroller.new_account_enrichment import NewAccountEnrichmentError
    from tests.test_lcad_review import item
    j,_,_=inputs();summary={'appraiser':{},'personal_property_accounts':[],'exceptions':[]}
    i=item(raw={'evidence':{'lcad_non1111_upload':True,'card_defaults':{'business_name':'Uploaded Shop','mailing_address':'PO BOX 10','appraiser':'JPS','sic':'9999','legal_description':'Do not import'}}})
    data=form(i,j,summary)
    assert data['appraiser_entry_required'] and data['data']['business_name']=='Uploaded Shop'
    assert data['data']['mailing_address']=='PO BOX 10'
    assert data['data']['sic']==data['data']['legal_description']==''
    assert all(not any(s.values()) for s in data['data']['segments'])
    with pytest.raises(NewAccountEnrichmentError,match='SIC'):require_appraiser_completion(i)
    draft={'sic':'2222','legal_description':'Appraiser legal','segments':[{'flat_value':'0','valuation_method':'Cost','type_code':'BPP','appraisal_method':''}]}
    saved=replace(i,raw={**i.raw,'account_card_draft':draft})
    require_appraiser_completion(saved)
    assert form(saved,j,summary)['data']['sic']=='2222'


def test_missing_link_can_resolve_from_unique_current_situs_without_trusting_uploaded_bp(monkeypatch):
    from app.comptroller.lcad_access import OWNER_USER_ID
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id=OWNER_USER_ID);j,_,roster=inputs()
    monkeypatch.setattr(upload.lcad_review,'get_jurisdiction_by_district_id',lambda _:j)
    monkeypatch.setattr(ref,'for_1111',lambda *a,**k:{'version':'v','accounts':{}})
    monkeypatch.setattr(ref,'is_current',lambda *a:True)
    monkeypatch.setattr(upload.bpp_assignments,'eligible_roster',lambda _:roster)
    prop={'id':'prop','real_account_number':'R123','tax_year':2027,'situs_address_raw':'81 FIRST ST STE 5','situs_city':'LUBBOCK','situs_zip':'79401','tug':'4','neighborhood':'0018','map_id':'M'}
    monkeypatch.setattr(upload.lcad_review,'_request',lambda *a,**k:[prop])
    result=upload.check(context,excel([card(SIC='2222',LINK_='',Appraiser='BP4')]))
    assert result['rows'][0]['r_account']=='R123' and result['rows'][0]['bp_code']=='BP1'


@pytest.mark.parametrize('situs',[
    '2807 42ND ST STE 200','2807 42 ST SUITE #200','2807 42ND ST BLDG A STE 200',
    '2807 42ND ST, BUILDING A, SUITE 200','2807 42ND ST #200',
])
def test_parent_building_r_match_ignores_tenant_units_but_p_duplicate_check_does_not(situs):
    parcel={'id':'live-example','tax_year':2027,'real_account_number':'R100000',
        'situs_address_raw':'2807 42ND ST, LUBBOCK, TX 79413','situs_city':None,'situs_zip':'79413',
        'tug':'TUG1','map_id':'137','neighborhood':'0309'}
    rows,_=classify([card(SIC='2222',OP_ADDRESS=situs,OP_ZIP='79413',LINK_='R100000')],parcels={'R100000':parcel})
    assert rows[0]['r_account']=='R100000' and rows[0]['map_id']=='137'
    accounts={'P1':{'names':['LEMONS LLC'],'sites':['2807 42ND ST STE 300, LUBBOCK TX 79413']}}
    rows,_=classify([card(SIC='2222',OP_ADDRESS=situs,OP_ZIP='79413',LINK_='R100000')],accounts,{'R100000':parcel})
    assert rows[0]['status']!=upload.shared.EXISTS


def test_numbered_street_search_includes_the_actual_cad_ordinal_spelling():
    assert {'2807 42 STREET','2807 42ND STREET','2807 42'} <= upload.parcel_search_bases({'OP_ADDRESS':'2807 42 ST BLDG A STE 200'})
    assert '123 EAST 11TH STREET' in upload.parcel_search_bases({'OP_ADDRESS':'123 E 11 ST SUITE 2'})
    assert '123 21ST STREET' in upload.parcel_search_bases({'OP_ADDRESS':'123 21 ST'})


def test_blank_locality_does_not_discard_unique_main_building_but_conflicts_still_do():
    row=card(SIC='2222',OP_ADDRESS='100 MAIN ST STE 200',OP_CITY='',OP_ZIP='')
    prop={'tax_year':2027,'situs_address_normalized':'100 MAIN STREET','situs_city':None,'situs_zip':None}
    assert upload.parcel_matches(row,prop)
    assert not upload.parcel_matches({**row,'OP_CITY':'LUBBOCK'},{**prop,'situs_city':'SLATON'})
    assert not upload.parcel_matches(row,{**prop,'tax_year':2026})


def test_failed_provided_link_is_researched_by_main_address_and_alias_pages_are_deduplicated(monkeypatch):
    from app.comptroller.lcad_access import OWNER_USER_ID
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id=OWNER_USER_ID);j,_,roster=inputs()
    monkeypatch.setattr(upload.lcad_review,'get_jurisdiction_by_district_id',lambda _:j)
    monkeypatch.setattr(ref,'for_1111',lambda *a,**k:{'version':'v','accounts':{}})
    monkeypatch.setattr(ref,'is_current',lambda *a:True)
    monkeypatch.setattr(upload.bpp_assignments,'eligible_roster',lambda _:roster)
    prop={'id':'actual','real_account_number':'R100000','tax_year':2027,'situs_address_raw':'2807 42ND ST, LUBBOCK, TX 79413',
        'situs_city':None,'situs_zip':'79413','tug':'TUG1','neighborhood':'0018','map_id':'137'}
    calls=[]
    def request(*a,params):
        calls.append(params)
        if 'or' not in params:return []
        assert '2807 42ND STREET' in params['or']
        return [prop,prop]
    monkeypatch.setattr(upload.lcad_review,'_request',request)
    result=upload.check(context,excel([card(SIC='2222',LINK_='R999999',OP_ADDRESS='2807 42ND ST BLDG A STE 200',OP_ZIP='79413')]))
    row=result['rows'][0]
    assert row['r_account']=='R100000' and row['provided_r_account']=='R999999'
    assert row['parcel_match_basis']=='MAIN_BUILDING_ADDRESS'
    assert row['bp_code']=='BP1' and row['appraiser_initials']=='JPS'


def test_actual_failed_examples_resolve_suffix_shared_building_and_confirmed_frontage(monkeypatch):
    from app.comptroller.lcad_access import OWNER_USER_ID
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id=OWNER_USER_ID)
    j,_,roster=inputs()
    j=replace(j,appraiser_assignment_rules={'by_neighborhood':{'0313':'BP1','0312':'BP1','0770':'BP1'}})
    monkeypatch.setattr(upload.lcad_review,'get_jurisdiction_by_district_id',lambda _:j)
    monkeypatch.setattr(ref,'for_1111',lambda *a,**k:{'version':'v','accounts':{}})
    monkeypatch.setattr(ref,'is_current',lambda *a:True)
    monkeypatch.setattr(upload.bpp_assignments,'eligible_roster',lambda _:roster)
    def parcel(r,street,nbhd,map_id):
        return {'id':r,'real_account_number':r,'tax_year':2027,'situs_address_raw':street+', LUBBOCK, TX 79413','situs_city':None,'situs_zip':'79413','tug':'TUG1','map_id':map_id,'neighborhood':nbhd}
    indiana=parcel('R132222','6405 INDIANA AVE','0313','509')
    quaker=[parcel(r,'6901 QUAKER AVE','0312','513') for r in ['R75148','R75230']]
    university={**parcel('R151842','11803 UNIVERSITY AVE','0770','522'),'situs_zip':'79423','situs_address_raw':'11803 UNIVERSITY AVE, LUBBOCK, TX 79423','tug':'TUG12'}
    alias={'id':'approval','address_key':'11804 UNIVERSITY','city':'LUBBOCK','zip':'79423','r_account':'R151842','approved_by':OWNER_USER_ID,'approval_reason':'Brooks confirmed this alternate business address.'}
    calls=[]
    delivery=[]
    def request(method,table,params=None,payload=None):
        calls.append((method,table,params))
        if method=='POST':delivery.append(payload);return {'created':len(payload['p_rows']),'assigned':len(payload['p_rows'])}
        if table=='bpp_intelligence_items':return []
        if table=='lcad_parcel_address_links':return [alias]
        if 'or' in params:return [indiana,*quaker]
        return [university] if 'R151842' in params.get('real_account_number','') else []
    monkeypatch.setattr(upload.lcad_review,'_request',request)
    content=excel([card(SIC='2222',LINK_='',OP_ADDRESS='11804 UNIVERSITY SUITE A',OP_ZIP='79423'),card(SIC='2222',LINK_='',OP_ADDRESS='6405 INDIANA',OP_ZIP='79413'),card(SIC='2222',LINK_='',OP_ADDRESS='6901 QUAKER',OP_ZIP='79413')])
    result=upload.check(context,content)
    uni,ind,qua=result['rows']
    assert uni['r_accounts']==['R151842'] and uni['parcel_match_basis']=='CONFIRMED_ADDRESS_LINK'
    assert ind['r_accounts']==['R132222'] and ind['map_id']=='509'
    assert qua['r_accounts']==['R75148','R75230'] and qua['parcel_match_basis']=='SHARED_BUILDING_CODES'
    assert qua['map_id']=='513' and qua['neighborhood']=='0312'
    assert all(r['target_user_id']=='james' and r['property_id'] for r in result['rows'])
    assert all(m=='GET' for m,t,p in calls)
    sent=upload.dispatch(context,content,reference_version='v',upload_digest=upload.shared.upload_digest(content))
    assert sent['counts']['assigned']==3
    plan=delivery[0]['p_rows'];assert len(plan)==3
    assert plan[0]['evidence']['confirmed_address_links'][0]['r_account']=='R151842'
    assert plan[2]['evidence']['card_defaults']['property_link']=='R75148, R75230'
    assert len(plan[2]['evidence']['r_account_candidates'])==2
    # A wrong street type remains a contradiction; omissions alone are accepted.
    assert not upload.parcel_matches(card(OP_ADDRESS='6405 INDIANA CT',OP_ZIP='79413'),indiana)


def test_multiple_real_accounts_with_conflicting_codes_are_shown_without_inventing_assignment():
    rows,_=upload.parse(excel([card(SIC='2222',OP_ADDRESS='6901 QUAKER',LINK_='')]))
    candidates=[{'id':r,'real_account_number':r,'tax_year':2027,'situs_address_raw':'6901 QUAKER AVE, LUBBOCK TX 79401','map_id':m,'tug':'TUG1','neighborhood':'0018'} for r,m in [('R1','1'),('R2','2')]]
    rows[0].update(derived_link='R1',matched_parcels=candidates)
    j,_,roster=inputs();result=upload.classify(rows,{},j,{'R1':candidates[0]},roster)[0]
    assert result['r_accounts']==['R1','R2'] and result['target_user_id'] is None
    assert result['parcel_candidates'][1]['map_id']=='2'
    assert any('conflicting' in w for w in result['warnings'])
