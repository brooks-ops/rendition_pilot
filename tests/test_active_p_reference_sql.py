"""Real transaction/privilege checks. Only an explicit local disposable DB."""
import json
import os
import re
import subprocess
from pathlib import Path
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
import pytest

DB=os.getenv('ACTIVE_P_TEST_DATABASE','')
pytestmark=pytest.mark.skipif(not re.fullmatch(r'rp_active_p_reference_test_[a-zA-Z0-9_]+',DB),reason='Requires explicit local disposable active P database')
DISTRICT='eaf6d75a-6225-4a34-9d32-f372888c0470'
ACTOR='00000000-0000-0000-0000-000000000001'


def sql(statement):
    return subprocess.run(['psql','-h','/tmp','-d',DB,'-Atq','-v','ON_ERROR_STOP=1'],input=statement,text=True,capture_output=True,check=True).stdout.strip()


@pytest.fixture
def batches():
    tables='active_p_reference_current,active_p_reference_accounts,active_p_reference_batches'
    if sql("select to_regclass('public.lcad_bpp_review_runs')"):
        tables+=',lcad_bpp_review_runs'
    sql('truncate '+tables+';')
    def add(previous=None,ready=True,count=1):
        bid=str(uuid4());prev=f"'{previous}'" if previous else 'null'
        sql(f"""insert into active_p_reference_batches(id,district_id,filename,sha256,created_by,summary,previous_batch_id,status)
        values('{bid}','{DISTRICT}','test.xlsx','sha','{ACTOR}','{{"unique_accounts":{count}}}',{prev},'{"READY" if ready else "STAGING"}');
        insert into active_p_reference_accounts values('{DISTRICT}','{bid}','P1','[{{"DBA":"One"}},{{"DBA":"Two"}}]');""")
        return bid
    yield add
    sql('truncate '+tables+';')


def apply(bid,district=DISTRICT):
    return json.loads(sql(f"set role service_role;select activate_active_p_reference('{district}','{bid}','{ACTOR}');"))


def test_atomic_activation_failure_keeps_previous_and_retains_source_rows(batches):
    first=batches();assert apply(first)['status']=='ACTIVE'
    assert apply(first)['status']=='ACTIVE'  # safe response retry
    incomplete=batches(previous=first,count=2)
    with pytest.raises(subprocess.CalledProcessError):apply(incomplete)
    staged=batches(previous=first,ready=False)
    with pytest.raises(subprocess.CalledProcessError):apply(staged)
    assert sql('select batch_id from active_p_reference_current')==first
    assert sql(f"select status from active_p_reference_batches where id='{first}'")=='ACTIVE'
    assert sql(f"select jsonb_array_length(rows) from active_p_reference_accounts where batch_id='{first}'")=='2'
    second=batches(previous=first);apply(second)
    assert sql('select batch_id from active_p_reference_current')==second
    assert sql(f"select status from active_p_reference_batches where id='{first}'")=='SUPERSEDED'


def test_simultaneous_previews_require_fresh_baseline(batches):
    first=batches();apply(first)
    pending=[batches(previous=first),batches(previous=first)]
    def attempt(bid):
        try:apply(bid);return 'ok'
        except subprocess.CalledProcessError:return 'stale'
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(attempt,pending))
    assert sorted(results)==['ok','stale']


def test_other_district_cannot_activate_lcad_batch_and_direct_roles_cannot_read(batches):
    first=batches();apply(first)
    with pytest.raises(subprocess.CalledProcessError):apply(first,str(uuid4()))
    assert sql('select batch_id from active_p_reference_current')==first
    for role in ['anon','authenticated']:
        for table in ['active_p_reference_batches','active_p_reference_accounts','active_p_reference_current']:
            assert sql(f"select has_table_privilege('{role}','{table}','SELECT')")=='f'
        assert sql(f"select has_function_privilege('{role}','activate_active_p_reference(uuid,uuid,uuid)','EXECUTE')")=='f'
    assert sql("select count(*) from pg_class where relname like 'active_p_reference_%' and relkind='r' and relrowsecurity")=='3'


def test_failure_during_pointer_write_rolls_back_old_status_and_new_activation(batches):
    first=batches();apply(first);second=batches(previous=first)
    sql("""create function active_p_test_failure() returns trigger language plpgsql as $$begin raise exception 'simulated final write failure';end$$;
        create trigger active_p_test_failure before update on active_p_reference_current for each row execute function active_p_test_failure();""")
    try:
        with pytest.raises(subprocess.CalledProcessError):apply(second)
        assert sql('select batch_id from active_p_reference_current')==first
        assert sql(f"select status from active_p_reference_batches where id='{first}'")=='ACTIVE'
        assert sql(f"select status from active_p_reference_batches where id='{second}'")=='READY'
        assert sql(f"select activated_at is null from active_p_reference_batches where id='{second}'")=='t'
    finally:sql('drop trigger active_p_test_failure on active_p_reference_current;drop function active_p_test_failure();')


def test_review_assignment_run_ledger_is_private_and_one_run_per_district(batches):
    if not sql("select to_regclass('public.lcad_bpp_review_runs')"):pytest.skip('Review-run migration not installed locally')
    batch=batches();apply(batch);run=str(uuid4())
    statement=f"set role service_role;insert into lcad_bpp_review_runs(id,district_id,actor_id,reference_version,status) values('{run}','{DISTRICT}','{ACTOR}','{batch}','RUNNING');"
    sql(statement)
    with pytest.raises(subprocess.CalledProcessError):sql(statement.replace(run,str(uuid4())))
    assert sql("select relrowsecurity from pg_class where relname='lcad_bpp_review_runs'")=='t'
    for role in ['anon','authenticated']:assert sql(f"select has_table_privilege('{role}','lcad_bpp_review_runs','SELECT')")=='f'
