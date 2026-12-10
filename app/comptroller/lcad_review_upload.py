"""Read-only non-1111 workbook checks against the shared LCAD P reference."""
from collections import Counter, defaultdict
import re
import json
from hashlib import sha256
from dataclasses import replace
from app import active_p_reference, bpp_assignments
from app.comptroller import lcad_1111 as shared, lcad_review
from app.comptroller.lcad_access import require_import_owner

REVIEW = 'Needs Appraiser Review'


def parse(content):
    rows=[];excluded=0
    for sheet,number,data in shared._tables(content,set()):
        if 'OP_ADDRESS' not in data or not {'OWNER_NAME','OPERATING_NAME'} & data.keys():
            continue
        row={k:shared._text(v) for k,v in data.items()}
        if row.get('SIC')=='1111':
            excluded+=1;continue
        if len(rows)>=5000:raise ValueError('Check no more than 5,000 non-1111 rows at a time.')
        rows.append({'sheet':sheet,'row':number,'data':row})
    if not rows:raise ValueError('No non-1111 rows found. Use the same workbook layout as 1111: OP_ADDRESS and OWNER_NAME or OPERATING_NAME, with OP_CITY, OP_STATE, OP_ZIP and SIC when available.')
    return rows,excluded



def parcel_location(raw,city='',zip_code=''):
    """R accounts identify the parent parcel, not a tenant's suite/building label.

    Keep the shared P-account normalizer unchanged. Peel chained unit markers
    only for the R lookup (e.g. BLDG A STE 200 -> the main street address).
    """
    address,city=shared._location(raw,city,zip_code)
    base=address.base_address
    while base:
        parent=shared.normalize_address(base).base_address
        if parent==base:break
        base=parent
    return replace(address,base_address=base,unit=None),city


def parcel_search_bases(row):
    address,_=parcel_location(row.get('OP_ADDRESS',''))
    bases={address.base_address}
    # CAD stores ordinal streets, while the duplicate matcher intentionally
    # strips ordinals. Search both forms before comparing canonical bases.
    tokens=address.base_address.split()
    for index,token in enumerate(tokens[1:],1):
        if token.isdigit() and index+1<len(tokens) and tokens[index+1] in {'STREET','AVENUE','PLACE','ROAD','DRIVE','COURT','LANE','WAY'}:
            number=int(token);tail='TH' if 10<number%100<14 else {1:'ST',2:'ND',3:'RD'}.get(number%10,'TH')
            ordinal=tokens.copy();ordinal[index]=token+tail;bases.add(' '.join(ordinal))
    return {base for base in bases if re.match(r'^\d+\s+\S',base)}


def parcel_matches(row,prop):
    address,city=parcel_location(row.get('OP_ADDRESS',''),row.get('OP_CITY',''),row.get('OP_ZIP',''))
    pa,pc=parcel_location(prop.get('situs_address_raw') or prop.get('situs_address_normalized') or '',prop.get('situs_city') or '',prop.get('situs_zip') or '')
    # Positive city/ZIP agreement is helpful evidence, not a prerequisite:
    # a unique exact main address within this county still identifies a parcel
    # when one source omitted locality fields. Contradictions remain a hold.
    return bool(prop.get('tax_year')==shared.YEAR and address.base_address[:1].isdigit() and address.base_address==pa.base_address
        and not(city and pc and city!=pc) and not(address.zip5 and pa.zip5 and address.zip5!=pa.zip5))

def classify(rows, accounts, jurisdiction, parcels, roster):
    index=shared.reference_index(accounts);seen=defaultdict(list)
    for result in rows:
        row=result['data'];address,city=shared._location(row.get('OP_ADDRESS',''),row.get('OP_CITY',''),row.get('OP_ZIP',''))
        names,exact,candidates=shared.match_existing(index,names=(row.get('OWNER_NAME',''),row.get('OPERATING_NAME','')),address=address,city=city)
        warnings=[]
        duplicate=shared.EXISTS if len(exact)==1 else 'Possible Existing Account' if candidates else 'No Active P Match'
        if not row.get('SIC'):warnings.append('SIC needs review; this row has not been confirmed non-1111.')
        if not names or not re.match(r'^\d+\s+\S',address.base_address) or not city or row.get('OP_STATE','').upper()!='TX':warnings.append('Business identity or operating situs is incomplete; investigate before creating an account.')
        reasons=['Matching owner or DBA and situs.' if len(exact)==1 else 'Verify candidate P accounts, name and unit.' if candidates else 'No active P-account match found; appraiser review is required.']
        link=result.get('derived_link') or row.get('LINK_','').upper();prop=parcels.get(link)
        reliable=bool(prop and re.fullmatch(r'R\d+',link) and parcel_matches(row,prop))
        if not reliable:warnings.append('Linked R parcel is missing, ambiguous or does not match this situs. Verify parcel and codes.')
        tug,nbhd,map_id=(prop.get('tug'),prop.get('neighborhood'),prop.get('map_id')) if reliable else (None,None,None)
        assignment=lcad_review.assign_appraiser(jurisdiction,tug=tug,neighborhood=nbhd) if reliable else None
        code=assignment.appraiser if assignment and assignment.appraiser in shared.INITIALS else None
        target=next((p for p in roster if code and p['email'].lower()==lcad_review.BP_EMAILS[code]),None)
        if not code:warnings.append('BP appraiser assignment needs review.')
        elif not target:warnings.append('Mapped appraiser has no eligible BPP login.')
        if reliable and not all((tug,nbhd,map_id)):warnings.append('Parcel codes are incomplete.')
        result.update(name=row.get('OPERATING_NAME') or row.get('OWNER_NAME'),business_name=row.get('OPERATING_NAME'),owner_name=row.get('OWNER_NAME'),
            situs=row.get('OP_ADDRESS'),sic=row.get('SIC') or None,status=shared.EXISTS if len(exact)==1 else REVIEW,
            duplicate_status=duplicate,p_accounts=sorted(exact or candidates),reason=' '.join(reasons),warnings=warnings,
            r_account=link if reliable else None,parcel_match_basis=('MAIN_BUILDING_ADDRESS' if result.get('derived_link') else 'WORKBOOK_R_ACCOUNT_MAIN_ADDRESS') if reliable else None,provided_r_account=row.get('LINK_') or None,property_id=prop.get('id') if reliable else None,tug=tug,map_id=map_id,neighborhood=nbhd,bp_code=code,
            appraiser_initials=shared.INITIALS.get(code),appraiser_label=target['label'] if target else None,
            target_user_id=target['id'] if target else None,assignment_basis=assignment.reason if assignment else 'Needs parcel review',
            batch_duplicate=False)
        for name in names:seen[address.base_address,address.unit,city,name].append(result)
    for peers in seen.values():
        if len(peers)>1:
            for result in peers:
                if not result['batch_duplicate']:result['warnings'].append('Repeated name and situs in this workbook; review once and reconcile repeated rows.')
                result['batch_duplicate']=True
    return rows


def check(context,content, *, include_data=False):
    require_import_owner(context)
    # Upload checks expose no other appraiser's saved queue items and never write ownership.
    rows,excluded=parse(content)
    snapshot=active_p_reference.for_1111(context.district_id,include_accounts=True)
    if not snapshot:raise ValueError('Refresh Active P Accounts in Admin first.')
    jurisdiction=lcad_review.get_jurisdiction_by_district_id(context.district_id)
    if not jurisdiction:raise ValueError('LCAD jurisdiction is not configured.')
    links=sorted({r['data'].get('LINK_','').upper() for r in rows if re.fullmatch(r'R\d+',r['data'].get('LINK_','').upper())})
    grouped=defaultdict(list)
    for start in range(0,len(links),100):
        found=lcad_review._request('GET','real_property_records',params={'jurisdiction_id':'eq.'+jurisdiction.id,'tax_year':'eq.'+str(shared.YEAR),'real_account_number':'in.('+','.join(links[start:start+100])+')',
            'select':'id,real_account_number,tax_year,situs_address_raw,situs_address_normalized,situs_city,situs_zip,tug,neighborhood,map_id','limit':1000})
        if len(found)>=1000:raise ValueError('Parcel results are incomplete. Check a smaller workbook.')
        for prop in found:grouped[prop['real_account_number']].append(prop)
    parcels={key:values[0] for key,values in grouped.items() if len(values)==1}
    # Resolve all failed links against the main building address, not just blanks.
    missing=[r for r in rows if not (parcels.get(r['data'].get('LINK_','').upper()) and parcel_matches(r['data'],parcels[r['data'].get('LINK_','').upper()]))]
    bases=sorted(set().union(*(parcel_search_bases(r['data']) for r in missing)))
    address_candidates=defaultdict(list)
    for start in range(0,len(bases),25):
        predicates=','.join('situs_address_normalized.ilike.'+json.dumps(base+'*') for base in bases[start:start+25])
        offset=0
        while True:
            found=lcad_review._request('GET','real_property_records',params={'jurisdiction_id':'eq.'+jurisdiction.id,'tax_year':'eq.'+str(shared.YEAR),
                'real_account_number':'like.R*','or':'('+predicates+')',
                'select':'id,real_account_number,tax_year,situs_address_raw,situs_address_normalized,situs_city,situs_zip,tug,neighborhood,map_id','order':'id','limit':1000,'offset':offset})
            for prop in found:
                pa,_=parcel_location(prop.get('situs_address_raw') or prop.get('situs_address_normalized') or '')
                address_candidates[pa.base_address].append(prop)
            offset+=len(found)
            if len(found)<1000:break
    for row in missing:
        base=parcel_location(row['data'].get('OP_ADDRESS',''))[0].base_address
        matches=list({p['id']:p for p in address_candidates[base] if re.fullmatch(r'R\d+',p.get('real_account_number') or '') and parcel_matches(row['data'],p)}.values())
        if len(matches)==1:
            row['derived_link']=matches[0]['real_account_number'];parcels[row['derived_link']]=matches[0]
    rows=classify(rows,snapshot['accounts'],jurisdiction,parcels,bpp_assignments.eligible_roster(context.district_id))
    if not active_p_reference.is_current(context.district_id,snapshot['version']):raise ValueError('The active P reference changed. Run the workbook check again.')
    return {'reference':{k:v for k,v in snapshot.items() if k!='accounts'},'rows':rows if include_data else [{k:v for k,v in r.items() if k!='data'} for r in rows],
        'counts':dict(Counter(r['status'] for r in rows)),'excluded_1111':excluded,'unknown_sic':sum(not r['sic'] for r in rows),
        'repeated_rows':sum(r['batch_duplicate'] for r in rows),'upload_digest':shared.upload_digest(content)}


def dispatch(context,content,*,reference_version,upload_digest,filename='review.xlsx'):
    require_import_owner(context)
    result=check(context,content,include_data=True)
    if result['reference']['version']!=str(reference_version) or result['upload_digest']!=upload_digest:
        raise ValueError('The workbook or active reference changed. Run the account check again before sending.')
    jurisdiction=lcad_review.get_jurisdiction_by_district_id(context.district_id)
    existing=[]
    while True:
        page=lcad_review._request('GET','bpp_intelligence_items',params={'district_id':'eq.'+context.district_id,'signal_type':'eq.new_business',
            'select':'id,business_name,legal_name,source_address,source_city,source_zip','order':'id','limit':1000,'offset':len(existing)})
        existing.extend(page)
        if len(page)<1000:break
    existing_index=shared.reference_index({i['id']:{'names':[n for n in (i.get('business_name'),i.get('legal_name')) if n],
        'sites':[', '.join(filter(None,[i.get('source_address'),i.get('source_city'),'TX '+(i.get('source_zip') or '')]))]} for i in existing})
    planned=[];counts=Counter();seen=set()
    for row in result['rows']:
        if row['status']==shared.EXISTS:counts['held_duplicates']+=1;continue
        if row.get('batch_duplicate'):counts['repeated_workbook_rows_held']+=1;continue
        if not row['target_user_id'] or not row['property_id']:counts['needs_assignment_review']+=1;continue
        raw=row['data'];address,city=shared._location(raw.get('OP_ADDRESS',''),raw.get('OP_CITY',''),raw.get('OP_ZIP',''))
        _,exact,_=shared.match_existing(existing_index,names=(row['business_name'] or '',row['owner_name'] or ''),address=address,city=city)
        if len(exact)>1:counts['ambiguous_existing_queue']+=1;continue
        identity=[shared.normalize_name(row['business_name'] or row['owner_name'] or ''),address.base_address,address.unit,city]
        key=context.district_id+':'+sha256(json.dumps(identity,ensure_ascii=True).encode()).hexdigest()
        if key in seen:counts['repeated_rows_skipped']+=1;continue
        seen.add(key)
        # Appraisers supply legal, SIC and all valuation segments themselves.
        defaults={'mailing_name':raw.get('MAIL_NAME') or raw.get('OWNER_NAME') or '',
            'mailing_address':raw.get('MAIL_ADDRESS') or '', 'mailing_city':raw.get('MAIL_CITY') or '',
            'mailing_state':raw.get('MAIL_STATE') or '', 'mailing_zip':raw.get('MAIL_ZIP') or '',
            'business_name':row['business_name'] or '', 'situs_address':raw.get('OP_ADDRESS',''),
            'situs_city':raw.get('OP_CITY',''),'situs_state':raw.get('OP_STATE',''),'situs_zip':raw.get('OP_ZIP',''),
            'owner_contact':row['owner_name'] or '', 'contact_name':raw.get('CONTACT_NAME',''),
            'contact_phone':raw.get('PHONE') or raw.get('CONTACT_PHONE') or '', 'contact_email':raw.get('EMAIL') or '',
            'tax_year':str(shared.YEAR),'new_value_year':str(shared.YEAR),'new_value':'Y',
            'appraiser':row['appraiser_initials'],'appraiser_code':row['bp_code'],'section':row['bp_code'],
            'property_link':row['r_account'],'map_id':row['map_id'] or '', 'neighborhood':row['neighborhood'] or '', 'tug':row['tug'] or ''}
        planned.append({'key':key,'existing_item_id':next(iter(exact),None),'target':row['target_user_id'],
            'business_name':row['business_name'],'legal_name':row['owner_name'],'source_address':raw.get('OP_ADDRESS'),
            'source_city':raw.get('OP_CITY'),'source_state':raw.get('OP_STATE'),'source_zip':raw.get('OP_ZIP'),
            'property_id':row['property_id'],'r_account':row['r_account'],'tug':row['tug'],'map_id':row['map_id'],'neighborhood':row['neighborhood'],
            'evidence':{'lcad_non1111_upload':True,'card_defaults':defaults,'imported_by':context.user_id,
                'filename':filename[:255],'upload_digest':upload_digest,'reference_version':str(reference_version),
                'worksheet':row['sheet'],'worksheet_row':row['row'],'source_row':raw,
                'duplicate_status':row['duplicate_status'],'candidate_p_accounts':row['p_accounts'],'parcel_match_basis':row.get('parcel_match_basis'),'provided_r_account':row.get('provided_r_account'),'warnings':row['warnings']}})
    saved=lcad_review._request('POST','rpc/lcad_send_workbook_reviews',payload={'p_district':context.district_id,'p_actor':context.user_id,
        'p_reference':str(reference_version),'p_jurisdiction':jurisdiction.id,'p_rows':planned})
    return {'counts':{**dict(counts),**saved},'reference_version':str(reference_version)}
