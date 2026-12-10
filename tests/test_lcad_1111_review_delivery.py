import base64
from dataclasses import replace
from uuid import uuid4
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from app import active_p_reference as ref
from app.comptroller import lcad_review_upload as upload,lcad_1111
from app.comptroller.lcad_access import OWNER_USER_ID
from backend import main
from tests.test_backend_intelligence_queue import make_district
from tests.test_lcad_review import inputs,item
from tests.test_lcad_1111 import excel,card
from app.comptroller.account_card_form import form


def test_1111_delivery_excludes_printable_and_existing_rows_and_keeps_original_review_reason(monkeypatch):
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id=OWNER_USER_ID);j,_,roster=inputs()
    accounts={'P1':{'names':['LEMONS LLC'],'sites':['99 OTHER ST, LUBBOCK TX 79401']}}
    monkeypatch.setattr(ref,'for_1111',lambda *a,**k:{'version':'v','accounts':accounts})
    monkeypatch.setattr(ref,'is_current',lambda *a:True)
    monkeypatch.setattr(upload.lcad_review,'get_jurisdiction_by_district_id',lambda _:j)
    monkeypatch.setattr(upload.bpp_assignments,'eligible_roster',lambda _:roster)
    prop={'id':'prop','real_account_number':'R123','tax_year':2027,'situs_address_raw':'81 FIRST ST, LUBBOCK TX 79401','situs_zip':'79401','tug':'4','neighborhood':'0018','map_id':'M1'}
    sent=[]
    def request(method,table,params=None,payload=None):
        if method=='POST':sent.extend(payload['p_rows']);return {'created':len(payload['p_rows']),'assigned':len(payload['p_rows'])}
        if table=='real_property_records':return [prop]
        return []
    monkeypatch.setattr(upload.lcad_review,'_request',request)
    content=excel([card(),card(OP_ADDRESS='99 OTHER ST'),card(OPERATING_NAME='New Shop',OWNER_NAME='Other Owner',OP_ADDRESS='77 NEW ST')])
    result=upload.check(context,content,review_kind='1111')
    assert len(result['rows'])==1 and result['rows'][0]['row']==2
    assert result['rows'][0]['original_1111_reason']
    delivered=upload.dispatch(context,content,reference_version='v',upload_digest=lcad_1111.upload_digest(content),review_kind='1111')
    assert delivered['counts']['created']==1
    assert sent[0]['evidence']['workbook_review_kind']=='1111'
    assert sent[0]['evidence']['assignment_mode']=='GEOGRAPHIC_BP'
    assert sent[0]['target']=='james'


def test_1111_send_endpoint_rechecks_the_snapshot_and_uses_existing_owner_permission(monkeypatch):
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id=OWNER_USER_ID)
    monkeypatch.setattr(main,'require_bpp_access',lambda _:context)
    version=str(uuid4());content=excel([card()])
    monkeypatch.setattr(ref,'for_1111',lambda *a,**k:{'version':version,'accounts':{}})
    dispatch=Mock(return_value={'counts':{'created':1}});monkeypatch.setattr(upload,'dispatch',dispatch)
    request=main.Lcad1111Request(access_token='x',file_base64=base64.b64encode(content).decode(),reference_version=version,upload_digest=lcad_1111.upload_digest(content),filename='1111.xlsx')
    assert main.lcad_1111_workspace('send-review',request)['counts']['created']==1
    assert dispatch.call_args.kwargs['review_kind']=='1111'
    dispatch.reset_mock()
    with pytest.raises(HTTPException) as stale:main.lcad_1111_workspace('send-review',request.model_copy(update={'reference_version':uuid4()}))
    assert stale.value.status_code==409;dispatch.assert_not_called()
    monkeypatch.setattr(main,'require_bpp_access',lambda _:replace(context,user_id=str(uuid4())))
    with pytest.raises(HTTPException) as denied:main.lcad_1111_workspace('send-review',request)
    assert denied.value.status_code==403


def test_balanced_research_card_shows_assigned_initials_without_fabricating_parcel_codes():
    j,_,_=inputs()
    i=item(raw={'evidence':{'lcad_non1111_upload':True,'workbook_review_kind':'1111','assignment_mode':'BALANCED_R_RESEARCH',
        'card_defaults':{'appraiser':'LRP','appraiser_code':'BP3','section':'BP3','situs_address':'Unknown parcel address'}}})
    summary={'appraiser':{},'lcad_review':{'bp_code':None,'r_account':None},'personal_property_accounts':[],'exceptions':[]}
    result=form(i,j,summary)['data']
    assert (result['appraiser'],result['appraiser_code'],result['section'])==('LRP','BP3','BP3')
    assert result['property_link']==result['map_id']==result['neighborhood']==result['tug']==''


def test_research_delivery_requires_all_four_and_keeps_unlinked_records_unmatched(monkeypatch):
    context=replace(make_district(),district_id=ref.LCAD_ID,user_id=OWNER_USER_ID);j,_,_=inputs()
    raw=card(LINK_='',SIC='1111')
    row={'sheet':'1111','row':2,'data':raw,'status':upload.REVIEW,'property_id':None,'target_user_id':None,'business_name':'Research Business','owner_name':'Owner',
        'r_account':None,'r_accounts':[],'tug':None,'map_id':None,'neighborhood':None,'bp_code':None,'appraiser_initials':None,'duplicate_status':'No Active P Match','p_accounts':[],'warnings':[],'batch_duplicate':True}
    prepared={'reference':{'version':'v'},'upload_digest':'hash','rows':[row,{**row,'row':3}]}
    monkeypatch.setattr(upload,'check',lambda *a,**k:prepared)
    monkeypatch.setattr(upload.lcad_review,'get_jurisdiction_by_district_id',lambda _:j)
    roster=[{'id':'person'+str(i),'email':email,'label':code} for i,(code,email) in enumerate(upload.lcad_review.BP_EMAILS.items())]
    monkeypatch.setattr(upload.bpp_assignments,'eligible_roster',lambda _:roster)
    calls=[]
    def request(method,table,params=None,payload=None):
        if method=='GET':return []
        calls.append(payload);return {'created':1,'research_BP1':1}
    monkeypatch.setattr(upload.lcad_review,'_request',request)
    result=upload.dispatch(context,b'x',reference_version='v',upload_digest='hash',review_kind='1111')
    assert result['counts']['created']==1 and result['counts']['repeated_rows_skipped']==1
    r=calls[0]['p_rows'][0]
    assert r['target'] is None and r['property_id'] is None and r['r_account'] is None
    assert len(r['research_roster'])==4 and r['evidence']['assignment_mode']=='BALANCED_R_RESEARCH'
    monkeypatch.setattr(upload.bpp_assignments,'eligible_roster',lambda _:roster[:3])
    with pytest.raises(ValueError,match='All four'):upload.dispatch(context,b'x',reference_version='v',upload_digest='hash',review_kind='1111')
