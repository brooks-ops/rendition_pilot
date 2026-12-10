"""LCAD's CRS reference snapshot and residential card batch."""
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

from lxml import etree
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .address_normalizer import normalize_address
from .matching import normalize_name

YEAR = 2027
INITIALS = {'BP1': 'JPS', 'BP2': 'CWT', 'BP3': 'LRP', 'BP4': 'LBF'}
P_COLUMNS = set('PropertyID AdHocTaxYear QuickRefID PropertyStatusCode DBA SitusAddress PartyName PrimaryOwner'.split())
CARD_COLUMNS = set('OWNER_NAME OPERATING_NAME OP_ADDRESS OP_CITY OP_STATE OP_ZIP LINK_ tug map_id NBHD Appraiser Nwyr SIC'.split())
TEMPLATE = Path(__file__).with_name('templates') / 'lcad_residential_1111.docx'
EXISTS = 'Already Exists'
REVIEW = 'Needs Review'
READY = 'Ready to Print'


def _text(value):
    return '' if value is None else str(value).strip()


def _tables(content, required, *, single=False):
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(x.file_size for x in archive.infolist()) > 180 * 1024 * 1024:
                raise ValueError('The Excel workbook is too large to process.')
        book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError, etree.XMLSyntaxError) as exc:
        raise ValueError('Upload a valid .xlsx workbook.') from exc
    found = False
    try:
        for sheet in book:
            iterator = sheet.values
            headers = tuple(map(_text, next(iterator, ())))
            if not required <= set(headers):
                continue
            if len(set(headers) - {''}) != sum(bool(h) for h in headers):
                raise ValueError(f'Duplicate headers in {sheet.title}.')
            if single and found:
                raise ValueError('The CRS export must contain one account worksheet.')
            found = True
            for number, row in enumerate(iterator, 2):
                if any(v is not None for v in row):
                    yield sheet.title, number, dict(zip(headers, map(_text, row)))
        if not found:
            raise ValueError('No worksheet contains the required columns: ' + ', '.join(sorted(required)))
    finally:
        book.close()


def parse_snapshot(content):
    accounts = {}
    counts = Counter()
    for _, number, row in _tables(content, P_COLUMNS, single=True):
        ref = row['QuickRefID'].upper()
        if not re.fullmatch(r'P\d+', ref) or row['AdHocTaxYear'] != str(YEAR) or row['PropertyStatusCode'].upper() != 'A' or not row['PropertyID']:
            raise ValueError(f'Row {number} must be an active {YEAR} P account with a PropertyID.')
        record = accounts.setdefault(ref, {'id': row['PropertyID'], 'names': set(), 'sites': set()})
        if record['id'] != row['PropertyID']:
            raise ValueError(f'{ref} has conflicting CRS PropertyIDs.')
        counts[ref] += 1
        record['names'].update(filter(None, (row['DBA'], row['PartyName'])))
        record['sites'].update(filter(None, (row['SitusAddress'], row.get('PropertyAddress'))))
    if not accounts:
        raise ValueError('The CRS export contains no active P accounts.')
    metrics = {
        'accounts': len(accounts), 'rows': sum(counts.values()),
        'repeated_accounts': sum(n > 1 for n in counts.values()),
        'missing_names': sum(not a['names'] for a in accounts.values()),
        'missing_situs': sum(not any(_location(site)[0].base_address[:1].isdigit() for site in a['sites']) for a in accounts.values()),
    }
    for account in accounts.values():
        account.update(names=sorted(account['names']), sites=sorted(account['sites']))
    return accounts, metrics


def _location(raw, city='', zip_code=''):
    # Retain embedded suite segments before passing the street to the shared
    # normalizer, which otherwise drops everything after the first comma.
    raw = raw.upper().strip(' ,')
    ending = re.search(r'[, ]+TX(?:[, ]+(\d{5})(?:-\d{4})?)?$', raw)
    if ending:
        zip_code = zip_code or ending[1] or ''
        raw = raw[:ending.start()].rstrip(' ,')
    pieces = raw.split(',')
    if len(pieces) > 1 and re.fullmatch(r'[A-Z ]+', pieces[-1].strip()) and not re.match(
        r'^(?:APT|STE|SUITE|UNIT|LOT|BLDG|BUILDING|SPC|SPACE)\b', pieces[-1].strip()
    ):
        city = city or pieces.pop().strip()
    raw = ' '.join(pieces)
    raw = re.sub(r'\b(\d+)(?:ST|ND|RD|TH)\b', r'\1', raw)
    raw = re.sub(r'\b(?:CO RD|COUNTY ROAD)\b', 'CR', raw)
    return normalize_address(raw, zip_code=zip_code), city.upper()


def _identity(names):
    return {value for name in names if len(value := normalize_name(name)) >= 3 and value not in {'UNKNOWN', 'N A'}}


def _name_tokens(names):
    return {tuple(sorted(name.split())) for name in names if len(name.split()) >= 2 and ' AND ' not in name}


def reference_index(accounts):
    by_street = defaultdict(list)
    by_name = defaultdict(set)
    by_tokens = defaultdict(set)
    for ref, account in accounts.items():
        names = _identity(account['names'])
        for name in names:
            by_name[name].add(ref)
        for tokens in _name_tokens(names):
            by_tokens[tokens].add(ref)
        for site in account['sites']:
            address, city = _location(site)
            if address.base_address[:1].isdigit():
                by_street[address.base_address].append((ref, names, address, city))

    return by_street, by_name, by_tokens


def match_existing(index, *, names, address, city):
    by_street, by_name, by_tokens = index
    names = _identity(names)
    tokens = _name_tokens(names)
    candidates = set().union(*(by_name[name] for name in names), *(by_tokens[key] for key in tokens))
    exact = set()
    for ref, existing_names, situs, existing_city in by_street[address.base_address]:
        zip_conflict = address.zip5 and situs.zip5 and address.zip5 != situs.zip5
        city_conflict = city and existing_city and city != existing_city
        if city_conflict and zip_conflict:
            continue
        candidates.add(ref)
        same_location = (city and city == existing_city) or (address.zip5 and address.zip5 == situs.zip5)
        if (names & existing_names or tokens & _name_tokens(existing_names)) and same_location and not zip_conflict and not city_conflict and address.unit == situs.unit:
            exact.add(ref)
    return names, exact, candidates


def check_batch(content, accounts):
    index = reference_index(accounts)
    results = []
    # A workbook with an audit copy of the same data is held as a repeat.
    seen = defaultdict(list)
    for sheet, number, row in _tables(content, CARD_COLUMNS):
        if row['SIC'] != '1111':
            continue
        if len(results) >= 5000:
            raise ValueError('Check no more than 5,000 residential cards at a time.')
        address, city = _location(row['OP_ADDRESS'], row['OP_CITY'], row['OP_ZIP'])
        names = _identity((row['OWNER_NAME'], row['OPERATING_NAME']))
        names, exact, candidates = match_existing(index,names=(row['OWNER_NAME'],row['OPERATING_NAME']),address=address,city=city)
        reasons = []
        if len(exact) == 1:
            status = EXISTS
            reasons.append('Matching owner or DBA and situs.')
        elif candidates:
            status = REVIEW
            reasons.append('Verify the existing P references, name, or unit.')
        else:
            status = READY
            if not re.match(r"^\d+\s+\S", address.base_address) or not city or row['OP_STATE'].upper() != 'TX' or not names:
                reasons.append('Operating situs or business identity is incomplete.')
            if row['Nwyr'] != str(YEAR) or not re.fullmatch('R[0-9]+', row['LINK_']) or not all(
                row[k] for k in ('tug', 'map_id', 'NBHD')
            ) or row['Appraiser'].upper() not in INITIALS:
                reasons.append('Verify the 2027 value year, linked parcel data, or BP section.')
            if reasons:
                status = REVIEW
        result = dict(sheet=sheet, row=number, name=row['OPERATING_NAME'] or row['OWNER_NAME'],
                      situs=row['OP_ADDRESS'], status=status, p_accounts=sorted(exact or candidates),
                      reason=' '.join(reasons), data=row)
        if status == READY:
            peers = {id(peer): peer for name in names for peer in seen[address.base_address, address.unit, city, name]}
            if peers:
                result.update(status=REVIEW, reason='Same name and situs appears more than once in this batch.')
                for peer in peers.values():
                    peer.update(status=REVIEW, reason='Same name and situs appears more than once in this batch.')
            for name in names:
                seen[address.base_address, address.unit, city, name].append(result)
        results.append(result)
    if not results:
        raise ValueError('No SIC 1111 rows were found.')
    return results


def _field(instruction):
    match = re.search(r'MERGEFIELD\s+(?:"([^"]+)"|(\w+))', instruction)
    return (match[1] or match[2]) if match else None


def render_cards(rows, *, sample=False):
    if not rows:
        raise ValueError('There are no Ready to Print cards.')
    with ZipFile(TEMPLATE) as template:
        root = etree.fromstring(template.read('word/document.xml'))
        ns = {'w': root.nsmap['w']}
        w = '{' + ns['w'] + '}'
        body = root.find(w+'body')
        table = body.find(w+'tbl')
        section = body.find(w+'sectPr')
        # Fit the original Word grid to the Letter margins while retaining
        # cell spans, borders, labels, and relative positions.
        grid = table.find(w+'tblGrid')
        widths = [int(col.get(w+'w')) for col in grid]
        bounds = [0]
        for i in range(len(widths)):
            bounds.append(round(11180 * sum(widths[:i+1]) / sum(widths)))
        for i, col in enumerate(grid):
            col.set(w+'w', str(bounds[i+1]-bounds[i]))
        pr = table.find(w+'tblPr')
        pr.find(w+'tblW').set(w+'w', '11180')
        pr.find(w+'tblInd').set(w+'w', '0')
        pr.find(w+'tblLook').addprevious(etree.Element(w+'tblLayout', {w+'type': 'fixed'}))
        for tr in table.findall(w+'tr'):
            cursor = int(tr.xpath('string(w:trPr/w:gridBefore/@w:val)', namespaces=ns) or 0)
            for cell in tr.findall(w+'tc'):
                cp = cell.find(w+'tcPr')
                span = int(cp.xpath('string(w:gridSpan/@w:val)', namespaces=ns) or 1)
                cw = cp.find(w+'tcW')
                if cw is not None and cursor + span < len(bounds):
                    cw.set(w+'type', 'dxa')
                    cw.set(w+'w', str(bounds[cursor+span]-bounds[cursor]))
                cursor += span
                nowrap = cp.find(w+'noWrap')
                if nowrap is not None:
                    cp.remove(nowrap)
        for child in list(body):
            if child is not section:
                body.remove(child)
        # Serialize the outer document once, then stream one table at a time
        # into the ZIP. Keeping hundreds of filled table trees in the body
        # exceeded 1 GB for a 218-card batch on the 512-MB web instance.
        marker=etree.Comment('RENDITION_CARD_STREAM')
        section.addprevious(marker)
        prefix,found,suffix=etree.tostring(root,encoding='UTF-8',xml_declaration=True).partition(b'<!--RENDITION_CARD_STREAM-->')
        if not found:raise ValueError('The Word template cannot be prepared.')
        def card_bytes(source):
            row = {**source, 'Nwyr': str(YEAR), 'SIC': '1111',
                   'Appraiser': source['Appraiser'].upper(),
                   'Appraiser_Initials': INITIALS[source['Appraiser'].upper()]}
            for field in ('PermitIssued', 'FirstSale', 'Ins'):
                raw = row.get(field, '')
                if re.match(r'^\d{4}-\d{2}-\d{2}', raw):
                    y, m, d = raw[:10].split('-')
                    row[field] = f'{int(m)}/{int(d)}/{y}'
                elif re.fullmatch(r'\d{8}', raw):
                    row[field] = f'{int(raw[4:6])}/{int(raw[6:])}/{raw[:4]}'
            card = deepcopy(table)
            _fill_card(card,row,w)
            return etree.tostring(card,encoding='UTF-8',with_tail=False)
        settings = etree.fromstring(template.read('word/settings.xml'))
        for node in settings.findall(w+'mailMerge'):
            settings.remove(node)
        output = BytesIO()
        with ZipFile(output, 'w', compression=8) as file:
            for item in template.infolist():
                if item.filename == 'word/document.xml':
                    with file.open(item,'w',force_zip64=len(rows)*len(template.read('word/document.xml')) > (1 << 31)) as stream:
                        stream.write(prefix)
                        if sample:
                            p=etree.Element(w+'p',nsmap=root.nsmap)
                            etree.SubElement(etree.SubElement(p,w+'r'),w+'t').text='SAMPLE — DO NOT ENTER'
                            stream.write(etree.tostring(p,encoding='UTF-8'))
                        for index,source in enumerate(rows):
                            if index:
                                p=etree.Element(w+'p',nsmap=root.nsmap)
                                etree.SubElement(etree.SubElement(p,w+'r'),w+'br',{w+'type':'page'})
                                stream.write(etree.tostring(p,encoding='UTF-8'))
                            stream.write(card_bytes(source))
                        stream.write(suffix)
                    continue
                elif item.filename == 'word/settings.xml':
                    payload = etree.tostring(settings, encoding='UTF-8', xml_declaration=True)
                elif item.filename == 'word/_rels/settings.xml.rels':
                    rels = etree.fromstring(template.read(item))
                    for rel in list(rels):
                        if rel.get('Type', '').endswith('/mailMergeSource'):
                            rels.remove(rel)
                    payload = etree.tostring(rels, encoding='UTF-8', xml_declaration=True)
                else:
                    payload = template.read(item)
                file.writestr(item.filename, payload)
    return output.getvalue()


def _fill_card(card, row, w):
    def replace(old, field, style):
        run = etree.Element(w+'r')
        if style is not None:
            run.append(deepcopy(style))
        t = etree.SubElement(run, w+'t', {'{http://www.w3.org/XML/1998/namespace}space':'preserve'})
        t.text = row.get(field, '') + (' ' if field in {'MAIL_CITY', 'MAIL_STATE', 'OP_CITY', 'OP_STATE'} else '')
        old.addprevious(run)

    for field in list(card.iter(w+'fldSimple')):
        name = _field(field.get(w+'instr', ''))
        if name:
            replace(field, name, field.find('.//'+w+'rPr'))
            field.getparent().remove(field)
    for p in card.iter(w+'p'):
        pending = []
        instruction = ''
        style = None
        for run in list(p):
            mark = run.find(w+'fldChar')
            kind = mark.get(w+'fldCharType') if mark is not None else None
            if kind == 'begin':
                pending, instruction, style = [run], '', None
            elif pending:
                pending.append(run)
                instruction += ''.join(t.text or '' for t in run.findall(w+'instrText'))
                if run.find(w+'t') is not None:
                    style = run.find(w+'rPr')
                if kind == 'end':
                    name = _field(instruction)
                    if name:
                        replace(pending[0], name, style)
                        for node in pending:
                            p.remove(node)
                    pending = []
    for t in card.iter(w+'t'):
        if t.text in {'Property ID', 'Appraiser', 'Segments:', 'Appr Method'}:
            run = t.getparent()
            pr = run.find(w+'rPr')
            if pr is None:
                pr = etree.Element(w+'rPr')
                run.insert(0, pr)
            for key in ('sz', 'szCs'):
                size = pr.find(w+key)
                if size is None:
                    size = etree.SubElement(pr, w+key)
                size.set(w+'val', '14')


def upload_digest(content):
    return sha256(content).hexdigest()
