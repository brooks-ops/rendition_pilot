"""Synthetic whole-route checks; no production users or taxpayer records written."""
import base64
import fitz
import pytest
from fastapi.testclient import TestClient
from backend import main
from app.district_service import DistrictContext
from app.review_workflow import get_recommended_value


def pdf(text='Business Personal Property Rendition\nAccount Number P12345\nTax Year 2026\nSchedule B\nInventory $0.00',encrypted=False):
    with fitz.open() as doc:
        page=doc.new_page()
        for n,line in enumerate(text.splitlines()):page.insert_text((55,70+30*n),line,fontsize=14)
        return doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256,user_pw='password',owner_pw='owner') if encrypted else doc.tobytes()

@pytest.fixture
def client(monkeypatch):
    contexts={token:DistrictContext(district_id='district-'+token,district_slug='test-'+token,district_name='Test '+token,email=token+'@example.invalid',user_id=token,role='admin' if token=='admin' else 'member') for token in ('admin','bpp-only','both')}
    monkeypatch.setattr(main,'get_authenticated_district_context',lambda token:contexts[token])
    monkeypatch.setattr(main,'require_access',lambda district,workspace:district)
    monkeypatch.setattr(main.activity_analytics,'record_activity',lambda *a,**kw:None)
    writes=[];monkeypatch.setattr(main,'persist_locked_review',lambda **kw:writes.append(kw))
    return TestClient(main.app),writes

@pytest.mark.parametrize('role',['admin','bpp-only','both'])
@pytest.mark.parametrize('amount',[0,4200])
def test_rendition_run_lock_download_across_appraiser_roles(client,role,amount):
    c,writes=client
    # Generate a fresh PDF rather than altering its compressed stream.
    encoded=base64.b64encode(pdf(f'Business Personal Property Rendition\nAccount Number P12345\nTax Year 2026\nSchedule B\nInventory ${amount}.00')).decode()
    headers={'Authorization':'Bearer '+role}
    response=c.post('/api/review/run',headers=headers,json={'file_name':'rendition.pdf','file_base64':encoded,'fast_review':True})
    assert response.status_code==200,response.text
    result=response.json()['result']
    assert result['assessment_summary']['recommended_value']==amount
    locked=c.post('/api/review/lock',headers=headers,json={'file_name':'rendition.pdf','result':result,'final_value':amount,'final_source':'manual_review','appraiser_initials':'QA','account_number':'P12345','appraiser_notes':'Synthetic audit','decision':'accepted','district_context':{'district_id':'FORGED','district_name':'Wrong district'}})
    assert locked.status_code==200,locked.text
    payload=locked.json();assert payload['persisted'] is True
    record=payload['final_record'];assert record['pipeline_recommended_value']==amount
    assert record['district']['id']=='district-'+role
    assert writes[-1]['district_id']=='district-'+role and writes[-1]['created_by']==role
    downloaded=c.post('/api/review/save',headers=headers,json={'file_name':'rendition.pdf','file_base64':encoded,'result':result,'final_record':record})
    assert downloaded.status_code==200 and downloaded.headers['content-disposition']=='attachment; filename="P12345.pdf"'
    with fitz.open(stream=downloaded.content,filetype='pdf') as stamped:
        text='\n'.join(p.get_text() for p in stamped)
        assert f'VALUE: ${amount:,.2f}' in text and 'QA' in text

@pytest.mark.parametrize('content,message',[(b'garbage','valid PDF'),(b'%PDF-1.7 broken','damaged'),(None,'password protected')])
def test_invalid_uploads_fail_with_actionable_messages(client,content,message):
    c,_=client;content=pdf(encrypted=True) if content is None else content
    r=c.post('/api/review/run',headers={'Authorization':'Bearer bpp-only'},json={'file_name':'bad.pdf','file_base64':base64.b64encode(content).decode()})
    assert r.status_code==400 and message in r.json()['detail']

@pytest.mark.parametrize('value',[-1,float('inf'),float('nan')])
def test_final_values_must_be_finite_and_nonnegative(value):
    from tests.test_backend_review_lock import make_request
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:main.review_lock(make_request(final_value=value))
    assert error.value.status_code==400


def test_zero_remains_first_recommendation():
    assert get_recommended_value({'assessment_summary':{'recommended_value':0,'recommended_market_value':4102}})==0


def test_parallel_uploads_use_separate_temporary_files_and_clean_up(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from pathlib import Path
    barrier=Barrier(2);seen=[]
    monkeypatch.setattr(main,'hydrate_analysis_env',lambda:None)
    def pipeline(pdf_path,**kw):
        path=Path(pdf_path);seen.append(path);barrier.wait(timeout=5)
        return {'source':path.read_bytes().decode()}
    monkeypatch.setattr('app.pipeline.run_rendition_pipeline',pipeline)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(main.run_pipeline_from_upload,'same-name.pdf',data,fast_review=True) for data in (b'appraiser-one',b'appraiser-two')]
        results=[f.result() for f in futures]
    assert [r['source'] for r in results]==['appraiser-one','appraiser-two']
    assert len(set(seen))==2 and not any(p.exists() for p in seen)


def test_bad_base64_is_rejected_before_review(client):
    c,_=client
    r=c.post('/api/review/run',headers={'Authorization':'Bearer bpp-only'},json={'file_name':'bad.pdf','file_base64':'%%%%not-base64%%%%'})
    assert r.status_code==400 and 'Choose the PDF again' in r.json()['detail']
