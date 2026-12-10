import base64
from datetime import date
from io import BytesIO
from unittest import TestCase, mock
from uuid import uuid4
from zipfile import ZipFile

from fastapi import HTTPException
from openpyxl import Workbook

from app.comptroller import lcad_1111
from app.district_service import DistrictContext
from backend import main


def excel(rows):
    book = Workbook()
    columns = list(dict.fromkeys(key for row in rows for key in row))
    book.active.append(columns)
    for row in rows:
        book.active.append([row.get(key) for key in columns])
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def input_row(**overrides):
    return dict(QuickRefID='P100', PropertyID='3', AdHocTaxYear=2027,
                PropertyStatusCode='A', DBA="LEMON'S", PartyName='MARY DOE',
                PrimaryOwner='Yes', SitusAddress='81 FIRST ST, STE 5, LUBBOCK, TX 79401', **overrides)


def card(**overrides):
    return dict(dict(OWNER_NAME='DOE MARY', OPERATING_NAME='LEMONS LLC',
                     OP_ADDRESS='81 FIRST STREET SUITE 5',
                     OP_CITY='LUBBOCK', OP_STATE='TX', OP_ZIP='79401',
                     LINK_='R123', tug='TUG3', map_id='01', NBHD='0002',
                     Appraiser='BP1', Nwyr='2027', SIC='1111'), **overrides)


class Lcad1111Test(TestCase):
    def test_grouping_and_duplicate_evidence(self):
        first = input_row()
        second = {**first, 'DBA': 'SECOND NAME'}
        accounts, metrics = lcad_1111.parse_snapshot(excel([first, second]))
        self.assertEqual(metrics['repeated_accounts'], 1)
        self.assertEqual(len(accounts['P100']['names']), 3)
        results = lcad_1111.check_batch(excel([
            card(),
            card(OP_ADDRESS='81 FIRST ST STE 9'),
            card(OWNER_NAME='DIFFERENT OWNER', OPERATING_NAME='DIFFERENT DBA'),
            card(OWNER_NAME='NEW OWNER', OPERATING_NAME='NEW DBA', OP_ADDRESS='7 TEST ST'),
        ]), accounts)
        self.assertEqual([row['status'] for row in results],
                         [lcad_1111.EXISTS, lcad_1111.REVIEW, lcad_1111.REVIEW, lcad_1111.READY])

    def test_repeated_new_rows_are_held(self):
        accounts, _ = lcad_1111.parse_snapshot(excel([input_row()]))
        clean = card(OWNER_NAME='NEW OWNER', OPERATING_NAME='NEW DBA', OP_ADDRESS='7 TEST ST')
        results = lcad_1111.check_batch(excel([clean, clean]), accounts)
        self.assertTrue(all(r['status'] == lcad_1111.REVIEW for r in results))

    def test_shared_reference_route_and_print_gate(self):
        from app import active_p_reference as ref
        district = DistrictContext(ref.LCAD_ID, 'lubbock-cad', 'LCAD', 'admin@example.test', 'fdf2ea0d-8a01-4d54-a325-878eddc694bc', role='admin')
        version = str(uuid4())
        source = input_row()
        batch = {'id':version,'filename':'active.xlsx','created_at':'2026-12-10T17:00:00Z',
                 'activated_at':'2026-12-10T17:01:00Z','summary':{'tax_year':2027,'unique_accounts':1,'source_rows':1}}
        calls = []
        def store(method, table, *, params=None, payload=None):
            calls.append((method,table,params))
            self.assertEqual(method,'GET')
            self.assertEqual(params['district_id'], 'eq.'+ref.LCAD_ID)
            if table=='active_p_reference_current':
                return [{'batch_id':version}] if not params.get('batch_id') or params['batch_id']=='eq.'+version else []
            if table=='active_p_reference_batches':return [batch]
            if table=='active_p_reference_accounts':return [{'account_number':'P100','rows':[source]}]
            self.fail('Unexpected table: '+table)
        def req(data=None, **kwargs):
            return main.Lcad1111Request(access_token='test',
                file_base64=base64.b64encode(data).decode() if data else None, **kwargs)
        with mock.patch.object(main, 'require_bpp_access', return_value=district) as access, \
             mock.patch.object(ref, '_request', side_effect=store) as db:
            status=main.lcad_1111_workspace('status',req())
            self.assertEqual(status['reference']['metrics']['accounts'],1)
            self.assertFalse(status['can_refresh'])
            for action in ['preview','apply']:
                with self.assertRaises(HTTPException) as retired:main.lcad_1111_workspace(action,req())
                self.assertEqual(retired.exception.status_code,410)
            batch_file = excel([card(),card(OWNER_NAME='NEW OWNER',OPERATING_NAME='NEW DBA',OP_ADDRESS='7 TEST ST')])
            checked=main.lcad_1111_workspace('check',req(batch_file))
            self.assertEqual(checked['reference']['version'],version)
            self.assertEqual([r['status'] for r in checked['rows']],[lcad_1111.EXISTS,lcad_1111.READY])
            with self.assertRaises(HTTPException) as stale:
                main.lcad_1111_workspace('print',req(batch_file,reference_version=uuid4(),upload_digest=checked['upload_digest']))
            self.assertEqual(stale.exception.status_code,409)
            with self.assertRaises(HTTPException) as changed_file:
                main.lcad_1111_workspace('print',req(batch_file,reference_version=version,upload_digest='different'))
            self.assertEqual(changed_file.exception.status_code,409)
            printed=main.lcad_1111_workspace('print',req(batch_file,reference_version=version,upload_digest=checked['upload_digest']))
            self.assertEqual(printed['count'],1)
            with ZipFile(BytesIO(base64.b64decode(printed['document_base64']))) as doc:
                xml=doc.read('word/document.xml').decode()
                for value in ['NEW DBA','JPS','BP1','2027','R123','2500']:self.assertIn(value,xml)
                self.assertNotIn('LEMONS LLC',xml);self.assertNotIn('MERGEFIELD',xml)
            with mock.patch.object(ref,'is_current',return_value=False):
                for action in ['check','print']:
                    with self.assertRaises(HTTPException) as refreshed:
                        main.lcad_1111_workspace(action,req(batch_file,reference_version=version,upload_digest=checked['upload_digest']))
                    self.assertEqual(refreshed.exception.status_code,409)
            access.return_value=DistrictContext(str(uuid4()),'lubbock-cad','Other','x@example.test')
            db.reset_mock()
            with self.assertRaises(HTTPException) as denied:main.lcad_1111_workspace('status',req())
            self.assertEqual(denied.exception.status_code,403);db.assert_not_called()


def test_large_card_batch_does_not_keep_all_word_tables_in_memory():
    import json
    import subprocess
    import sys
    import pytest
    if sys.platform not in {'darwin','linux'}:pytest.skip('Uses POSIX peak memory accounting')
    code='''import json,resource,sys
from backend import main
from app.comptroller.lcad_1111 import render_cards
from tests.test_lcad_1111 import card
unit=1024*1024 if sys.platform=='darwin' else 1024
before=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/unit
data=render_cards([card(OPERATING_NAME='BATCH TEST') for _ in range(218)])
after=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/unit
print(json.dumps({'bytes':len(data),'extra_mb':after-before}))
'''
    result=subprocess.run([sys.executable,'-c',code],capture_output=True,text=True,check=True,timeout=45)
    metrics=json.loads(result.stdout.strip().splitlines()[-1])
    assert metrics['bytes']>100000
    assert metrics['extra_mb']<100  # old all-tables DOM added over 1 GB
