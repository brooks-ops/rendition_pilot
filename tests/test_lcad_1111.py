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

    def test_route_refresh_access_and_print_gate(self):
        district = DistrictContext(str(uuid4()), 'lubbock-cad', 'LCAD', 'admin@example.test', str(uuid4()), role='admin')
        stored = {}

        def store(method, table, *, params=None, payload=None):
            if method == 'GET':
                return [dict(stored)] if stored else []
            stored.update(payload)
            return [dict(stored)]

        def req(data=None, **kwargs):
            return main.Lcad1111Request(access_token='test',
                file_base64=base64.b64encode(data).decode() if data else None, **kwargs)

        with mock.patch.object(main, 'require_bpp_access', return_value=district) as access, \
             mock.patch.object(main.comptroller_cad_review, '_request', side_effect=store) as db:
            valid = excel([input_row()])
            preview = main.lcad_1111_workspace('preview', req(valid, source_as_of=date(2026, 12, 1)))
            saved = main.lcad_1111_workspace('apply', req(valid, source_as_of=date(2026, 12, 1),
                upload_digest=preview['upload_digest']))
            self.assertEqual(saved['reference']['metrics']['accounts'], 1)
            before = dict(stored)
            with self.assertRaises(HTTPException):
                main.lcad_1111_workspace('apply', req(b'invalid', source_as_of=date(2026, 12, 1)))
            self.assertEqual(stored, before)
            batch = excel([card(), card(OWNER_NAME='NEW OWNER', OPERATING_NAME='NEW DBA', OP_ADDRESS='7 TEST ST')])
            checked = main.lcad_1111_workspace('check', req(batch))
            with self.assertRaises(HTTPException) as stale:
                main.lcad_1111_workspace('print', req(batch, reference_version=uuid4(), upload_digest=checked['upload_digest']))
            self.assertEqual(stale.exception.status_code, 409)
            printed = main.lcad_1111_workspace('print', req(batch, reference_version=stored['version'],
                upload_digest=checked['upload_digest']))
            self.assertEqual(printed['count'], 1)
            with ZipFile(BytesIO(base64.b64decode(printed['document_base64']))) as doc:
                xml = doc.read('word/document.xml').decode()
                for value in ['NEW DBA', 'JPS', 'BP1', '2027', 'R123', '2500']:
                    self.assertIn(value, xml)
                self.assertNotIn('LEMONS LLC', xml)
                self.assertNotIn('MERGEFIELD', xml)
            access.return_value = DistrictContext(str(uuid4()), 'another-cad', 'Other', 'x@example.test')
            db.reset_mock()
            with self.assertRaises(HTTPException) as denied:
                main.lcad_1111_workspace('status', req())
            self.assertEqual(denied.exception.status_code, 403)
            db.assert_not_called()
