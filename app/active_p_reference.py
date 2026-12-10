"""LCAD's versioned, advisory-only active P-account reference export.

No calls into matching, account cards, CRS writes, or queue processing.
"""
from __future__ import annotations
import csv
import hashlib
import re
from collections import Counter
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from uuid import uuid4

from app.comptroller.property_import import file_to_csv, PropertyImportError
from app.comptroller.cad_review import _request

LCAD_ID = 'eaf6d75a-6225-4a34-9d32-f372888c0470'
COLUMNS = ('PropertyID','AdHocTaxYear','QuickRefID','PropertyStatusCode','PropertyAddress','DBA','SitusAddress','PartyName','PrimaryOwner')


def parse_export(data: bytes, filename: str) -> dict:
    if not filename.lower().endswith(('.xlsx', '.xls')):
        raise ValueError('Choose the CRS Excel export (.xlsx or .xls).')
    reader = csv.DictReader(StringIO(file_to_csv(data, filename)))
    columns = reader.fieldnames or []
    if len(columns) != len(set(columns)) or any(c not in columns for c in COLUMNS):
        raise ValueError('The first worksheet must have distinct headers including: '+', '.join(COLUMNS))
    accounts = {}; counts = Counter(); statuses = set()
    for line, raw in enumerate(reader, 2):
        if not any(str(v or '').strip() for v in raw.values()):
            continue
        if None in raw:
            raise ValueError(f'Row {line}: inconsistent column count.')
        row = {c: str(raw.get(c) or '').strip() for c in COLUMNS}
        account = row['QuickRefID'].upper()
        if not re.fullmatch(r'P\d+', account):
            raise ValueError(f'Row {line}: QuickRefID must be a P account number.')
        if row['AdHocTaxYear'] != '2027':
            raise ValueError(f'Row {line}: this refresh requires tax year 2027 throughout.')
        # Reject ambiguous status codes rather than silently importing inactive accounts.
        if row['PropertyStatusCode'].upper() not in {'A', 'ACTIVE'}:
            raise ValueError(f'Row {line}: expected active status A or ACTIVE; found {row["PropertyStatusCode"]!r}.')
        if not row['PropertyID']:
            raise ValueError(f'Row {line}: PropertyID is required.')
        statuses.add(row['PropertyStatusCode']); counts[account] += 1
        group = accounts.setdefault(account, {'account_number':account, 'rows':[]})
        # Retain every source row: no first/last-row wins for names or addresses.
        group['rows'].append(row)
        if line > 150001:
            raise ValueError('Export exceeds 150,000 rows.')
    if not accounts:
        raise ValueError('No active P accounts found. The current reference list was not changed.')
    missing_names = [a for a,g in accounts.items() if not any(r['DBA'] or r['PartyName'] or r['PrimaryOwner'] for r in g['rows'])]
    missing_situs = [a for a,g in accounts.items() if not any(r['SitusAddress'] for r in g['rows'])]
    repeated = {a:n for a,n in counts.items() if n>1}
    return {'accounts':list(accounts.values()), 'summary':{
        'tax_year':2027, 'unique_accounts':len(accounts), 'source_rows':sum(counts.values()),
        'repeated_p_count':len(repeated), 'repeated_p_numbers':repeated,
        'missing_dba_and_owner_count':len(missing_names), 'missing_dba_and_owner':missing_names,
        'missing_situs_count':len(missing_situs), 'missing_situs':missing_situs,
        'status_codes':sorted(statuses)}}


def current(district_id: str) -> dict | None:
    heads = _request('GET','active_p_reference_current',params={'district_id':f'eq.{district_id}','select':'batch_id'})
    if not heads:return None
    rows = _request('GET','active_p_reference_batches',params={'district_id':f'eq.{district_id}','id':f'eq.{heads[0]["batch_id"]}', 'select':'id,filename,created_at,activated_at,summary'})
    return rows[0] if rows else None


def preview(district, data: bytes, filename: str) -> dict:
    parsed = parse_export(data, filename)
    previous = current(district.district_id)
    summary = parsed['summary']
    summary.update(previous_unique_accounts=previous['summary']['unique_accounts'] if previous else None,
                   unique_count_change=summary['unique_accounts']-previous['summary']['unique_accounts'] if previous else None)
    batch_id = str(uuid4())
    stamp = datetime.now(timezone.utc).isoformat()
    _request('POST','active_p_reference_batches',payload={'id':batch_id,'district_id':district.district_id,
        'filename':Path(filename).name,'sha256':hashlib.sha256(data).hexdigest(),'created_at':stamp,
        'created_by':district.user_id,'summary':summary,'previous_batch_id':previous['id'] if previous else None})
    # Until all chunks and READY succeed, this batch is unreachable as current.
    for start in range(0,len(parsed['accounts']),250):
        _request('POST','active_p_reference_accounts',payload=[dict(a,batch_id=batch_id,district_id=district.district_id) for a in parsed['accounts'][start:start+250]])
    _request('PATCH','active_p_reference_batches',params={'id':f'eq.{batch_id}','district_id':f'eq.{district.district_id}'},payload={'status':'READY'})
    return {'batch_id':batch_id,'import_date':stamp,'summary':summary,'sample_accounts':parsed['accounts'][:5], 'previous':previous}


def activate(district, batch_id: str):
    return _request('POST','rpc/activate_active_p_reference',payload={'p_district':district.district_id,'p_batch':batch_id,'p_actor':district.user_id})
