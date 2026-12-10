from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from time import perf_counter
import base64,json
import fitz
import pytest
from fastapi import HTTPException
from app.comptroller.account_card_pdf import render_many,TEMPLATE
from app.comptroller.account_card_form import form
from tests.test_new_account_enrichment import make_item,make_jurisdiction
from tests.test_backend_intelligence_queue import make_district

DATA={'business_name':'Sample Shop','mailing_name':'Sample Owner','situs_address':'100 MAIN ST','property_link':'R123456','tug':'1','map_id':'509','neighborhood':'0313','appraiser':'JPS','appraiser_code':'BP1','tax_year':'2027','legal_description':'Business personal property at the listed situs.','sic':'1111','segments':[{'flat_value':'15000','valuation_method':'C','type_code':'F'}]}


def test_pdf_uses_exact_1111_template_vectors_and_all_entered_codes():
    source=json.loads(TEMPLATE.with_suffix('.source.json').read_text())
    assert sha256(TEMPLATE.with_name(source['source']).read_bytes()).hexdigest()==source['source_sha256']
    blank=fitz.open(TEMPLATE)
    assert '2500' not in blank[0].get_text() and 'JPS' not in blank[0].get_text()
    result=fitz.open(stream=render_many([(DATA,False)]),filetype='pdf')
    assert len(result)==1
    # Every original rule/border is painted unchanged through the original PDF page.
    assert result[0].get_drawings()==blank[0].get_drawings()
    text=result[0].get_text()
    for value in ('Sample Shop','Sample Owner','R123456','509','0313','JPS','BP1','1111','15000.00'):assert value in text
    assert 'DRAFT' not in text


def test_long_fields_and_more_than_four_values_are_never_clipped_or_lost():
    data={**DATA,'comments':'Long note. '*350,'segments':[{'flat_value':str(n),'valuation_method':'C','type_code':'F'} for n in range(1,7)]}
    result=fitz.open(stream=render_many([(data,False)]),filetype='pdf')
    assert len(result)>=3
    text=''.join(p.get_text() for p in result)
    assert 'Valuation page 1 of 2' in text and 'Valuation page 2 of 2' in text
    assert text.count('Long note.')==350
    assert '21.00' in text


def test_pdf_batch_preserves_each_business_and_draft_label():
    result=fitz.open(stream=render_many([(DATA,True),({**DATA,'business_name':'Second shop'},False)]),filetype='pdf')
    assert len(result)==2
    assert 'Sample Shop' in result[0].get_text() and 'DRAFT' in result[0].get_text()
    assert 'Second shop' in result[1].get_text() and 'DRAFT' not in result[1].get_text()


def setup_api(monkeypatch):
    from backend import main
    context=replace(make_district(role='member'),district_slug='lubbock-cad')
    item=make_item(raw={'account_card_draft':DATA,'account_card_version':2})
    monkeypatch.setattr(main,'require_bpp_access',lambda _:context)
    monkeypatch.setattr(main,'_require_own_district_item',lambda *a:item)
    return main,context,item


def test_saved_pdf_is_versioned_and_never_reloads_or_changes_account_data(monkeypatch):
    main,_,_=setup_api(monkeypatch)
    monkeypatch.setattr(main.comptroller_new_account_enrichment,'generate_account_card',lambda *a:pytest.fail('No enrichment needed for saved PDF'))
    result=main.intelligence_account_card_pdf(main.AccountCardPdfRequest(access_token='x',source_table='bpp_intelligence_items',item_id='intel-1',version=2))
    doc=fitz.open(stream=base64.b64decode(result['pdf_base64']),filetype='pdf');assert 'R123456' in doc[0].get_text()
    with pytest.raises(HTTPException) as conflict:main.intelligence_account_card_pdf(main.AccountCardPdfRequest(access_token='x',source_table='bpp_intelligence_items',item_id='intel-1',version=1))
    assert conflict.value.status_code==409


def test_pdf_batch_enforces_district_completer_and_saved_version(monkeypatch):
    main,context,_=setup_api(monkeypatch)
    identifier='00000000-0000-0000-0000-000000000001'
    def request(method,table,params):
        assert params['district_id']=='eq.'+context.district_id
        assert params['reviewed_by']=='eq.'+context.user_id
        assert params['status']=='eq.RESOLVED'
        return [{'id':identifier,'account_card_draft':DATA,'account_card_version':2}]
    monkeypatch.setattr(main.comptroller_cad_review,'_request',request)
    assert main.completed_account_cards_pdf(main.AccountCardsPdfRequest(access_token='x',cards=[{'id':identifier,'version':2}]))['pdf_base64']
    with pytest.raises(HTTPException) as conflict:main.completed_account_cards_pdf(main.AccountCardsPdfRequest(access_token='x',cards=[{'id':identifier,'version':1}]))
    assert conflict.value.status_code==409


def test_card_open_does_not_download_or_scan_whole_active_reference(monkeypatch):
    from backend import main
    from app import active_p_reference
    from app.comptroller import lcad_review
    context=replace(make_district(),district_id=active_p_reference.LCAD_ID)
    item=make_item(district_id=context.district_id,raw={'evidence':{'candidate_p_accounts':['P12'],'warnings':['Verify candidate'],'lcad_non1111_upload':True,'card_defaults':{'tug':'1','map_id':'509','neighborhood':'0313'}}})
    monkeypatch.setattr(main,'require_bpp_access',lambda _:context)
    monkeypatch.setattr(main,'_require_own_district_item',lambda *a:item)
    monkeypatch.setattr(main.comptroller_jurisdictions,'get_jurisdiction',lambda _:make_jurisdiction())
    monkeypatch.setattr(main.comptroller_new_account_enrichment,'generate_account_card',lambda *a:object())
    monkeypatch.setattr(main.comptroller_new_account_enrichment,'account_card_to_dict',lambda _:dict(appraiser={},exceptions=[],personal_property_accounts=[]))
    monkeypatch.setattr(main.activity_analytics,'record_activity',lambda *a:None)
    monkeypatch.setattr(lcad_review,'prepare',lambda *a,**k:pytest.fail('Whole-reference scan must not run on card open'))
    monkeypatch.setattr(active_p_reference,'for_1111',lambda *a,**k:pytest.fail('Whole reference must not load'))
    result=main.intelligence_account_card(main.IntelligenceItemRequest(access_token='x',source_table='bpp_intelligence_items',item_id='intel-1'))
    assert result['card']['data']['map_id']=='509'
    assert result['card']['personal_property_accounts']==['P12']
    assert 'Verify candidate' in result['card']['checks']


def test_fresh_parcel_codes_win_over_import_defaults_but_saved_edits_win_over_both():
    item=make_item(raw={'evidence':{'lcad_non1111_upload':True,'card_defaults':{'tug':'old','map_id':'old','neighborhood':'old'}}})
    summary={'appraiser':{},'parcel_refreshed':True,'tug':'2','map_id':'509','neighborhood':'0313','personal_property_accounts':[],'exceptions':[]}
    assert form(item,make_jurisdiction(),summary)['data']['tug']=='2'
    item=replace(item,raw={**item.raw,'account_card_draft':{'tug':'edited'}})
    assert form(item,make_jurisdiction(),summary)['data']['tug']=='edited'


def test_pdf_rejects_other_districts_before_rendering(monkeypatch):
    from backend import main
    context=replace(make_district(role='member'),district_slug='lubbock-cad')
    monkeypatch.setattr(main,'require_bpp_access',lambda _:context)
    monkeypatch.setattr(main.comptroller_intelligence,'get_intelligence_item',lambda *a:make_item(district_id='other-district'))
    monkeypatch.setattr(main,'_card_pdf_response',lambda *a:pytest.fail('Unauthorized PDF must not render'))
    with pytest.raises(HTTPException) as denied:main.intelligence_account_card_pdf(main.AccountCardPdfRequest(access_token='x',source_table='bpp_intelligence_items',item_id='intel-1',version=0))
    assert denied.value.status_code==403


def test_batch_rejects_a_missing_or_unavailable_card_as_a_whole(monkeypatch):
    main,_,_=setup_api(monkeypatch)
    monkeypatch.setattr(main.comptroller_cad_review,'_request',lambda *a,**k:[])
    monkeypatch.setattr(main,'_card_pdf_response',lambda *a:pytest.fail('Incomplete batch must not render'))
    with pytest.raises(HTTPException) as denied:main.completed_account_cards_pdf(main.AccountCardsPdfRequest(access_token='x',cards=[{'id':'00000000-0000-0000-0000-000000000001','version':2}]))
    assert denied.value.status_code==409


def test_retired_duplicate_permit_date_in_old_saved_cards_does_not_break_output():
    result=fitz.open(stream=render_many([({**DATA,'additional_permit_date':'2026-01-01'},False)]),filetype='pdf')
    assert 'R123456' in result[0].get_text()
