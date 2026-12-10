"""Real atomic delivery checks in an explicitly named disposable local database."""
import json,os,re,subprocess
from pathlib import Path
from uuid import uuid4
import pytest
DB=os.getenv('LCAD_WORKBOOK_TEST_DATABASE','')
pytestmark=pytest.mark.skipif(not re.fullmatch(r'rp_lcad_workbook_test_[a-zA-Z0-9_]+',DB),reason='Explicit disposable local workbook DB required')
D='eaf6d75a-6225-4a34-9d32-f372888c0470';A='fdf2ea0d-8a01-4d54-a325-878eddc694bc';T='882ff71b-1782-411b-8418-5fb8d6fa005f'

def sql(s):
    result=subprocess.run(['psql','-h','/tmp','-d',DB,'-Atq','-v','ON_ERROR_STOP=1'],input=s,text=True,capture_output=True)
    if result.returncode:
        print(result.stderr)
        raise subprocess.CalledProcessError(result.returncode,result.args,output=result.stdout,stderr=result.stderr)
    return result.stdout.strip()

@pytest.fixture
def data():
    # The existing local mailing fixture uses minimal table stubs. Fill only
    # missing production columns in this disposable copy, not on a hosted DB.
    sql('alter table real_property_records '+','.join('add column if not exists '+c for c in ['tax_year integer','real_account_number text','tug text','neighborhood text','map_id text'])+';')
    sql('alter table bpp_intelligence_items '+','.join('add column if not exists '+c for c in ['source_address text','source_city text','source_state text','source_zip text','property_record_id uuid','property_match_status text','property_account_number text','matched_address text','tug text','neighborhood text','map_id text','account_card_draft jsonb','account_card_version integer default 0'])+';')
    sql(Path('supabase/migrations/20261210184525_lcad_non1111_workbook_reviews.sql').read_text())
    sql(Path('supabase/migrations/20261210201900_lcad_1111_review_and_research_assignments.sql').read_text())
    sql("""do $$declare t text;begin foreach t in array array['active_p_reference_current','active_p_reference_batches','active_p_reference_accounts','bpp_intelligence_items','bpp_assignment_events'] loop if not exists(select 1 from pg_policies where tablename=t and policyname='workbook_test_backend') then execute format('create policy workbook_test_backend on %I to service_role using(true) with check(true)',t);end if;end loop;end$$;""")
    sql('grant select on district_users,jurisdictions,real_property_records,bpp_work_claims to service_role;')
    sql('truncate bpp_intelligence_items,bpp_assignment_events,bpp_work_claims,lcad_bpp_review_runs,active_p_reference_current,active_p_reference_accounts,active_p_reference_batches cascade;')
    j,p,b=[str(uuid4()) for _ in range(3)]
    sql(f"""insert into districts(id,name,slug) values('{D}','LCAD','test-lcad') on conflict(id) do nothing;
    insert into jurisdictions(id,district_id,name,slug,county_name) values('{j}','{D}','LCAD','test-{j}','Lubbock');
    delete from district_users where district_id='{D}';
    insert into district_users(district_id,user_id,email,role) values('{D}','{A}','bbarrett@lubbockcad.org','admin'),('{D}','{T}','jshannon@lubbockcad.org','member');
    insert into bpp_assignment_settings(district_id,enabled,roster) values('{D}',true,'[{{"id":"{T}"}}]') on conflict(district_id) do update set roster=excluded.roster;
    insert into real_property_records(id,jurisdiction_id,source_property_id,tax_year,real_account_number,tug,neighborhood,map_id) values('{p}','{j}','R123',2027,'R123','4','0018','M1');
    insert into active_p_reference_batches(id,district_id,filename,sha256,created_by,summary,status) values('{b}','{D}','active.xlsx','hash','{A}','{{"unique_accounts":1}}','ACTIVE');
    insert into active_p_reference_current values('{D}','{b}');""")
    row={'key':D+':test','target':T,'business_name':'Test Business','legal_name':'Owner','source_address':'1 Main St','source_city':'LUBBOCK','source_state':'TX','source_zip':'79401','property_id':p,'r_account':'R123','tug':'4','map_id':'M1','neighborhood':'0018','evidence':{'lcad_non1111_upload':True,'duplicate_status':'No Active P Match','card_defaults':{'appraiser_code':'BP1'}}}
    return j,p,b,row


def send(data,rows=None,actor=A,reference=None):
    j,p,b,row=data;payload=json.dumps([row] if rows is None else rows).replace("'","''")
    return json.loads(sql(f"set role service_role;select lcad_send_workbook_reviews('{D}','{actor}','{reference or b}','{j}','{payload}'::jsonb);"))


def test_delivery_assigns_existing_queue_and_retry_preserves_finished_cards(data):
    result=send(data);assert result['created']==1 and result['assigned']==1
    assert sql(f"select assigned_to from bpp_intelligence_items where source='lcad_non1111_workbook'")==T
    assert sql('select count(*) from bpp_assignment_events')=='1'
    assert send(data)['reused']==1
    sql("update bpp_intelligence_items set status='RESOLVED',resolution='NEW_ACCOUNT_NEEDED',account_card_draft='{\"sic\":\"2222\"}',account_card_version=7;")
    assert send(data)['preserved_started_or_completed']==1
    assert sql("select status||':'||account_card_version from bpp_intelligence_items")=='RESOLVED:7'


def test_wrong_actor_stale_reference_and_partial_batch_failure_are_atomic(data):
    with pytest.raises(subprocess.CalledProcessError):send(data,actor=T)
    with pytest.raises(subprocess.CalledProcessError):send(data,reference=str(uuid4()))
    row=data[3];bad={**row,'key':D+':bad','target':str(uuid4())}
    with pytest.raises(subprocess.CalledProcessError):send(data,rows=[row,bad])
    assert sql('select count(*) from bpp_intelligence_items')=='0'
    assert sql('select count(*) from bpp_assignment_events')=='0'
    for role in ['anon','authenticated']:
        assert sql(f"select has_function_privilege('{role}','lcad_send_workbook_reviews(uuid,uuid,uuid,uuid,jsonb)','EXECUTE')")=='f'
    assert sql("select prosecdef from pg_proc where proname='lcad_send_workbook_reviews'")=='f'


def test_existing_cross_source_work_is_reused_and_started_work_not_moved(data):
    existing=str(uuid4());row=data[3]
    sql(f"insert into bpp_intelligence_items(id,district_id,jurisdiction_id,signal_type,source,source_record_id,status,classification,business_name,assigned_to) values('{existing}','{D}','{data[0]}','new_business','tx_comptroller_open_data','old','NEW','NO_ACCOUNT_FOUND','Test Business','{T}');")
    row['existing_item_id']=existing
    assert send(data)['reused']==1
    assert sql('select count(*) from bpp_intelligence_items')=='1'
    sql(f"update bpp_intelligence_items set status='IN_REVIEW',account_card_draft='{{\"sic\":\"2222\"}}' where id='{existing}'")
    assert send(data)['preserved_started_or_completed']==1
    assert sql(f"select account_card_draft->>'sic' from bpp_intelligence_items where id='{existing}'")=='2222'


def test_approved_alternate_address_links_are_private_and_county_scoped(data):
    if not sql("select to_regclass('public.lcad_parcel_address_links')"):pytest.skip('Approved address-link migration not installed')
    for role in ['anon','authenticated']:
        assert sql(f"select has_table_privilege('{role}','lcad_parcel_address_links','SELECT')")=='f'
        assert sql(f"select has_table_privilege('{role}','lcad_parcel_address_links','INSERT')")=='f'
    assert sql("select relrowsecurity from pg_class where relname='lcad_parcel_address_links'")=='t'
    statement=f"insert into lcad_parcel_address_links(district_id,jurisdiction_id,address_key,source_address,r_account,approved_by,approval_reason) values('{D}','{data[0]}','11804 UNIVERSITY','11804 UNIVERSITY SUITE A','R151842','{A}','Approved by Brooks for this regression test');"
    # Local-only transaction: don't leave source links behind for other tests.
    sql('begin;set role service_role;'+statement+'rollback;')
    with pytest.raises(subprocess.CalledProcessError):sql('begin;'+statement.replace(D,str(uuid4()))+'rollback;')


def research_rows(data,n,prefix='research'):
    people=[('BP1',T,'jshannon@lubbockcad.org','JPS'),('BP2','956d6296-4fb3-4f3f-92d7-e1e8f154c306','ctrimble@lubbockcad.org','CWT'),('BP3','cb0cbfaf-776d-4db5-9d6a-53d4e788a186','lpinedo@lubbockcad.org','LRP'),('BP4','2193fe69-5b68-4592-ad96-2c4c6027f5bb','lflores@lubbockcad.org','LBF')]
    for code,uid,email,initials in people[1:]:sql(f"insert into district_users(district_id,user_id,email,role) values('{D}','{uid}','{email}','member') on conflict do nothing;")
    roster=[{'code':c,'id':uid,'initials':initials} for c,uid,email,initials in people]
    rows=[]
    for number in range(n):
        r={**data[3],'key':D+':'+prefix+str(number),'target':None,'property_id':None,'r_account':None,'tug':None,'map_id':None,'neighborhood':None,'research_roster':roster,
            'evidence':{'lcad_non1111_upload':True,'workbook_review_kind':'1111','assignment_mode':'BALANCED_R_RESEARCH','duplicate_status':'No Active P Match','card_defaults':{'appraiser_code':'','appraiser':'','section':''}}}
        rows.append(r)
    return rows


def test_unlinked_1111_reviews_are_divided_equally_and_retries_never_shuffle(data):
    rows=research_rows(data,9)
    result=send(data,rows=rows);assert result['created']==9
    assert sorted(result['research_'+c] for c in ['BP1','BP2','BP3','BP4'])==[2,2,2,3]
    before=sql("select string_agg(id||':'||assigned_to,',' order by id) from bpp_intelligence_items")
    retry=send(data,rows=rows);assert retry['created']==0
    assert sql("select string_agg(id||':'||assigned_to,',' order by id) from bpp_intelligence_items")==before
    assert sql("select count(*) from bpp_intelligence_items where source='lcad_1111_workbook' and property_record_id is null and property_match_status='NO_PROPERTY_MATCH' and property_account_number is null and evidence->'card_defaults'->>'appraiser' in ('JPS','CWT','LRP','LBF')")=='9'
    send(data,rows=research_rows(data,7,'more'))
    assert sql("select string_agg(n::text,',' order by n) from (select count(*) n from bpp_intelligence_items group by assigned_to) s")=='4,4,4,4'


def test_concurrent_research_imports_share_the_same_district_balance_lock(data):
    from concurrent.futures import ThreadPoolExecutor
    rows=research_rows(data,8,'concurrent')
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:send(data,rows=rows),range(2)))
    assert sorted(r['created'] for r in results)==[0,8]
    assert sql("select string_agg(n::text,',' order by n) from (select count(*) n from bpp_intelligence_items group by assigned_to) s")=='2,2,2,2'
