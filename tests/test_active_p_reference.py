import base64
import copy
from dataclasses import replace
from io import BytesIO
from unittest.mock import Mock

import openpyxl
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app import active_p_reference as ref
from backend import main
from tests.test_backend_intelligence_queue import make_district


def workbook(rows=None):
    wb=openpyxl.Workbook(); ws=wb.active; ws.append(ref.COLUMNS)
    for row in rows if rows is not None else [
        ['1',2027,'P100','A','100 MAIN','First DBA','100 MAIN','Owner One','Owner One'],
        ['1',2027,'P100','A','200 MAIN','Second DBA','200 MAIN','Owner Two','Owner Two'],
        ['2',2027,'P200','ACTIVE','','','','',''],
    ]:ws.append(row)
    data=BytesIO();wb.save(data);return data.getvalue()


class Store:
    def __init__(self):self.batches={};self.accounts=[];self.head=None;self.fail=False
    def request(self,method,table,params=None,payload=None):
        if method=='GET' and table=='active_p_reference_current':return [{'batch_id':self.head}] if self.head else []
        if method=='GET' and table=='active_p_reference_batches':return [copy.deepcopy(self.batches[params['id'][3:]])]
        if method=='GET' and table=='active_p_reference_accounts':return [a for a in self.accounts if a['batch_id']==params['batch_id'][3:]]
        if method=='POST' and table=='active_p_reference_batches':self.batches[payload['id']]={**payload,'status':'STAGING'};return []
        if method=='POST' and table=='active_p_reference_accounts':
            if self.fail:raise RuntimeError('simulated upload failure')
            self.accounts.extend(copy.deepcopy(payload));return []
        if method=='PATCH':self.batches[params['id'][3:]].update(payload);return []
        if table=='rpc/activate_active_p_reference':
            batch=self.batches[payload['p_batch']]
            assert batch['district_id']==payload['p_district']
            assert batch['status']=='READY' and batch['previous_batch_id']==self.head
            self.head=batch['id'];batch['status']='ACTIVE';return {'status':'ACTIVE','batch_id':self.head}
        raise AssertionError((method,table))


@pytest.fixture
def api(monkeypatch):
    store=Store();monkeypatch.setattr(ref,'_request',store.request)
    district=replace(make_district(),district_id=ref.LCAD_ID)
    monkeypatch.setattr(main,'require_district_admin',lambda _:district)
    monkeypatch.setattr(main,'require_bpp_access',lambda _:district)
    return TestClient(main.app,raise_server_exceptions=False),store,district


def test_excel_groups_repeated_accounts_preserves_names_addresses_and_reports_gaps():
    parsed=ref.parse_export(workbook(),'accounts.xlsx');q=parsed['summary']
    assert q['unique_accounts']==2 and q['source_rows']==3 and q['repeated_p_numbers']=={'P100':2}
    assert q['missing_dba_and_owner']==['P200'] and q['missing_situs']==['P200']
    assert [r['DBA'] for r in parsed['accounts'][0]['rows']]==['First DBA','Second DBA']
    assert [r['SitusAddress'] for r in parsed['accounts'][0]['rows']]==['100 MAIN','200 MAIN']


@pytest.mark.parametrize('column,value',[(1,2026),(2,'R100'),(3,'I'),(0,'')])
def test_invalid_scope_rejected(column,value):
    row=['1',2027,'P1','A','','DBA','','Owner','Owner'];row[column]=value
    with pytest.raises(ValueError):ref.parse_export(workbook([row]),'accounts.xlsx')


def test_missing_headers_empty_and_corrupt_workbooks_rejected():
    with pytest.raises(ValueError):ref.parse_export(workbook([]),'accounts.xlsx')
    with pytest.raises(ref.PropertyImportError):ref.parse_export(b'broken','accounts.xlsx')
    wb=openpyxl.Workbook();wb.active.append(['QuickRefID']);data=BytesIO();wb.save(data)
    with pytest.raises(ValueError,match='headers'):ref.parse_export(data.getvalue(),'accounts.xlsx')


def test_admin_preview_apply_read_and_failure_preserves_prior_list(api):
    client,store,_=api
    payload={'access_token':'admin','filename':'accounts.xlsx','file_base64':base64.b64encode(workbook()).decode()}
    response=client.post('/api/admin/intelligence/active-p-preview',json=payload)
    assert response.status_code==200,response.text
    first=response.json();assert first['summary']['previous_unique_accounts'] is None and store.head is None
    assert client.post('/api/admin/intelligence/active-p-apply',json={'access_token':'admin','batch_id':first['batch_id']}).status_code==200
    before=copy.deepcopy(store.accounts)
    assert client.post('/api/admin/intelligence/active-p-current',json={'access_token':'admin'}).json()['current']['id']==first['batch_id']
    next_preview=client.post('/api/admin/intelligence/active-p-preview',json=payload).json()
    assert next_preview['summary']['previous_unique_accounts']==2 and next_preview['summary']['unique_count_change']==0
    store.fail=True
    assert client.post('/api/admin/intelligence/active-p-preview',json=payload).status_code==500
    assert store.head==first['batch_id'] and store.accounts[:len(before)]==before
    bad=client.post('/api/admin/intelligence/active-p-preview',json={**payload,'file_base64':'bad'})
    assert bad.status_code==400 and store.head==first['batch_id']


@pytest.mark.parametrize('path,payload',[('current',{}),('preview',{'filename':'test.xlsx','file_base64':''}),('apply',{'batch_id':'00000000-0000-0000-0000-000000000001'})])
def test_other_district_blocked_before_any_storage_access(api,monkeypatch,path,payload):
    client,_,district=api
    other=replace(district,district_id='00000000-0000-0000-0000-000000000002')
    monkeypatch.setattr(main,'require_district_admin',lambda _:other);monkeypatch.setattr(main,'require_bpp_access',lambda _:other)
    storage=Mock(side_effect=AssertionError('must not read LCAD storage'));monkeypatch.setattr(ref,'_request',storage)
    response=client.post('/api/admin/intelligence/active-p-'+path,json={'access_token':'other',**payload})
    assert response.status_code==403;storage.assert_not_called()


def test_regular_lcad_user_can_read_but_not_refresh(api,monkeypatch):
    client,_,_=api
    def denied(_):raise HTTPException(403,'Admin only')
    monkeypatch.setattr(main,'require_district_admin',denied)
    assert client.post('/api/admin/intelligence/active-p-current',json={'access_token':'staff'}).status_code==200
    assert client.post('/api/admin/intelligence/active-p-preview',json={'access_token':'staff','filename':'test.xlsx','file_base64':''}).status_code==403
    assert client.post('/api/admin/intelligence/active-p-apply',json={'access_token':'staff','batch_id':'00000000-0000-0000-0000-000000000001'}).status_code==403


def test_shared_1111_adapter_pages_complete_snapshot_and_preserves_duplicate_values(monkeypatch):
    batch={'id':'version','filename':'full.xlsx','created_at':'2026-12-10T17:00:00Z','activated_at':'2026-12-10T17:01:00Z',
           'summary':{'tax_year':2027,'unique_accounts':3,'source_rows':4}}
    groups=[{'account_number':'P1','rows':[{'DBA':'One','PartyName':'Owner One','SitusAddress':'1 Main','PrimaryOwner':'Yes'},
                                        {'DBA':'Two','PartyName':'Owner Two','PropertyAddress':'2 Main'}]},
            {'account_number':'P2','rows':[{'DBA':'Other'}]}, {'account_number':'P3','rows':[{'PrimaryOwner':'Yes'}]}]
    offsets=[]
    monkeypatch.setattr(ref,'current',lambda _:batch)
    def read(method,table,params):
        assert method=='GET' and table=='active_p_reference_accounts'
        assert params['district_id']=='eq.'+ref.LCAD_ID and params['batch_id']=='eq.version'
        offsets.append(params['offset'])
        return groups[params['offset']:params['offset']+2]  # server cap below requested page size
    monkeypatch.setattr(ref,'_request',read)
    current=ref.for_1111(ref.LCAD_ID,include_accounts=True)
    assert offsets==[0,2]
    assert current['version']=='version' and current['source_as_of'] is None
    assert current['accounts']['P1']['names']==['One','Owner One','Owner Two','Two']
    assert current['accounts']['P1']['sites']==['1 Main','2 Main']
    assert current['accounts']['P3']['names']==[]  # PrimaryOwner yes/no flag is not a name
    assert current['metrics']['accounts']==3


def test_shared_1111_adapter_refuses_incomplete_download_and_foreign_district(monkeypatch):
    monkeypatch.setattr(ref,'current',lambda _:dict(id='v',filename='x',created_at='date',activated_at='date',
        summary={'tax_year':2027,'unique_accounts':2,'source_rows':2}))
    read=Mock(return_value=[]);monkeypatch.setattr(ref,'_request',read)
    with pytest.raises(ValueError,match='complete'):ref.for_1111(ref.LCAD_ID,include_accounts=True)
    read.reset_mock()
    with pytest.raises(ValueError,match='only to LCAD'):ref.for_1111('other',include_accounts=True)
    read.assert_not_called()
