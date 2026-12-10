from dataclasses import replace
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from app.comptroller import new_accounts_dashboard as dashboard
from backend import main
from tests.test_backend_intelligence_queue import make_district,make_item


def test_regular_appraiser_dashboard_forces_own_scope_and_only_active_new_accounts(monkeypatch):
    context=make_district(role='member')
    mine=make_item(raw={'assigned_to':context.user_id})
    supplied=[mine,make_item('other',raw={'assigned_to':'someone-else'}),make_item('foreign',district_id='foreign',raw={'assigned_to':context.user_id}),make_item('closed',status='RESOLVED',raw={'assigned_to':context.user_id}),make_item('mail',signal_type='mailing_address_change',raw={'assigned_to':context.user_id})]
    read=Mock(return_value=supplied);monkeypatch.setattr(dashboard.intelligence,'list_intelligence_queue',read)
    monkeypatch.setattr(dashboard.intelligence,'reviewer_labels',lambda district,items:{context.user_id:'Me'})
    monkeypatch.setattr(dashboard.bpp_work_claims,'attach',lambda rows,ctx:rows)
    data=dashboard.load(context,'someone-else')
    assert [r['id'] for r in data['items']]==[mine.id]
    assert data['own_assignments_only'] and not data['is_admin']
    assert data['assignees']==[{'id':context.user_id,'label':'Me'}]
    read.assert_called_once_with(context.district_id,signal_type='new_business',assigned_to=context.user_id)


def test_admin_can_review_all_appraisers_and_1111_research_is_distinct(monkeypatch):
    context=make_district()
    rows=[make_item('first',raw={'assigned_to':'james'}),make_item('1111',source='lcad_1111_workbook',raw={'assigned_to':'liz','evidence':{'workbook_review_kind':'1111','assignment_mode':'BALANCED_R_RESEARCH'}})]
    read=Mock(return_value=rows);monkeypatch.setattr(dashboard.intelligence,'list_intelligence_queue',read)
    monkeypatch.setattr(dashboard.intelligence,'reviewer_labels',lambda *_:{'james':'James','liz':'Liz'})
    monkeypatch.setattr(dashboard.bpp_work_claims,'attach',lambda rows,ctx:rows)
    data=dashboard.load(context)
    assert len(data['items'])==2 and data['is_admin']
    assert data['items'][1]['new_account_kind']=='1111' and data['items'][1]['r_account_research']
    read.assert_called_once_with(context.district_id,signal_type='new_business')


def test_dashboard_endpoint_uses_existing_bpp_permission_and_context(monkeypatch):
    context=make_district(role='member')
    monkeypatch.setattr(main,'require_bpp_access',lambda _:context)
    load=Mock(return_value={'items':[]});monkeypatch.setattr(dashboard,'load',load)
    main.new_accounts_dashboard(main.IntelligenceQueueRequest(access_token='x',assigned_to='other'))
    load.assert_called_once_with(context,'other')
    def denied(_):raise HTTPException(403,'BPP access required')
    monkeypatch.setattr(main,'require_bpp_access',denied)
    with pytest.raises(HTTPException) as error:main.new_accounts_dashboard(main.IntelligenceQueueRequest(access_token='x'))
    assert error.value.status_code==403
