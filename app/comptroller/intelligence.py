"""Unified BPP Intelligence Queue: read-time merge of `bpp_intelligence_items`
(New Business Detection today; future signal types plug in here) with the
existing sales-tax closure monitor's `comptroller_closure_reviews` table.

WHY A READ-TIME MERGE, NOT A SCHEMA MIGRATION: comptroller_closure_reviews is
the live, already-running sales-tax closure monitor's data. Its write path
(app/comptroller/month_end.py) is deliberately left untouched -- migrating it
onto bpp_intelligence_items would mean moving production rows and rewriting
a tested, deployed, cron-scheduled write path for an architectural win, with
real risk to a working feature. Instead: fetch from both tables, normalize
into one `UnifiedIntelligenceItem` shape for display, and route write
actions (investigate/resolve/dismiss) back to whichever table the item
actually lives in via `source_table`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from app.comptroller import admin as comptroller_admin
from app.comptroller.new_business import SOURCE as NEW_BUSINESS_SOURCE
from app.comptroller.service import _request_json, get_supabase_config, postgrest_headers

SOURCE_TABLE_INTELLIGENCE = "bpp_intelligence_items"
SOURCE_TABLE_CLOSURE_REVIEW = "comptroller_closure_reviews"

# Human-readable label for an item's discovery source (spec: "say where it
# was found -- helps with discovery"). Every item today comes from
# `tx_comptroller_open_data` (the same statewide Comptroller sales-tax
# dataset drives both New Business Detection and the closure monitor) --
# this is a lookup table, not a hardcoded string, specifically so a future
# second source (e.g. a county DBA/assumed-name filing feed) is a one-line
# addition here, not a UI change.
SOURCE_LABELS: dict[str, str] = {
    "lcad_non1111_workbook": "LCAD non-1111 workbook",
    "lcad_1111_workbook": "LCAD 1111 — appraiser review",
    "returned_mail_scan": "Returned-mail scan",
    "tx_comptroller_open_data": "Texas Comptroller (Sales Tax)",
    "crs_comptroller_mailing_comparison": "CRS / Texas Comptroller mailing comparison",
    "county_clerk_eagleweb":"County Clerk (EagleWeb DBA filing)",
}


def _source_label(source: str | None) -> str | None:
    if not source:
        return None
    return SOURCE_LABELS.get(source, source)

# comptroller_closure_reviews.workflow_status -> the shared 4-state lifecycle,
# for display/filtering only. The real value is preserved as `resolution`.
_CLOSURE_STATUS_MAP = {
    "PENDING_REVIEW": "NEW",
    "OTHER_NEEDS_RESEARCH": "IN_REVIEW",
    "CONFIRMED_CLOSURE": "RESOLVED",
    "OWNERSHIP_CHANGE": "RESOLVED",
    "RELOCATED": "RESOLVED",
    "NOT_CLOSED": "DISMISSED",
    "DUPLICATE": "DISMISSED",
}

# Resolution (shared vocabulary) -> comptroller_closure_reviews.workflow_status,
# for routing a resolve/dismiss action back onto that table's own vocabulary.
_RESOLUTION_TO_CLOSURE_WORKFLOW = {
    "ACCOUNT_EXISTS": "NOT_CLOSED",
    "BUSINESS_CLOSED": "CONFIRMED_CLOSURE",
    "RELOCATION": "RELOCATED",
    "OWNERSHIP_CHANGE": "OWNERSHIP_CHANGE",
    "DUPLICATE": "DUPLICATE",
    "FALSE_MATCH": "NOT_CLOSED",
    "OTHER": "OTHER_NEEDS_RESEARCH",
}

RESOLUTION_OPTIONS_BY_SIGNAL_TYPE = {
    "county_clerk_dba":["ACCOUNT_EXISTS","NEW_ACCOUNT_NEEDED","BUSINESS_CLOSED","OWNERSHIP_CHANGE","RELOCATION","DUPLICATE","NO_TAXABLE_BPP","FALSE_MATCH","OTHER"],
    "new_business": [
        "ACCOUNT_EXISTS",
        "NEW_ACCOUNT_NEEDED",
        "OWNERSHIP_CHANGE",
        "RELOCATION",
        "DUPLICATE",
        "NO_TAXABLE_BPP",
        "FALSE_MATCH",
        "OTHER",
    ],
    "sales_tax_inactive": [
        "ACCOUNT_EXISTS",
        "BUSINESS_CLOSED",
        "OWNERSHIP_CHANGE",
        "RELOCATION",
        "DUPLICATE",
        "FALSE_MATCH",
        "OTHER",
    ],
    "mailing_address_change": [
        "ADDRESS_UPDATED",
        "CURRENT_ADDRESS_CORRECT",
        "SOURCE_OUTDATED",
        "DUPLICATE_SIGNAL",
        "ACCOUNT_MISMATCH",
        "INSUFFICIENT_EVIDENCE",
        "OTHER",
    ],
}


class IntelligenceQueueError(RuntimeError):
    pass


@dataclass(frozen=True)
class UnifiedIntelligenceItem:
    id: str
    source_table: str
    signal_type: str
    status: str
    classification: str | None
    priority: str
    confidence: str | None
    confidence_score: float | None
    is_ambiguous: bool
    business_name: str | None
    legal_name: str | None
    source_address: str | None
    source_city: str | None
    source_state: str | None
    source_zip: str | None
    permit_start_date: str | None
    permit_end_date: str | None
    first_detected_at: str | None
    matched_account_number: str | None
    matched_owner_name: str | None
    match_reason: str | None
    match_signals: dict[str, Any] | None
    recommended_action: str | None
    resolution: str | None
    resolution_notes: str | None
    reviewed_by: str | None
    reviewed_at: str | None
    district_id: str | None
    jurisdiction_id: str | None
    created_at: str | None
    raw: dict[str, Any]
    # Property Enrichment evidence (see app/comptroller/property_enrichment.py)
    # -- always None for closure-review rows and for jurisdictions with no
    # property data loaded, never fabricated. Defaulted so existing
    # construction sites (tests, callers) don't need updating for an
    # additive field.
    priority_reason: str | None = None
    priority_rank: int = 5
    property_match_status: str | None = None
    matched_address: str | None = None
    property_account_number: str | None = None
    tug: str | None = None
    neighborhood: str | None = None
    map_id: str | None = None
    # Discovery source (spec: "say where it was found -- helps with
    # discovery"). `source` is the raw machine value (e.g.
    # "tx_comptroller_open_data"); `source_label` is SOURCE_LABELS' display
    # form, falling back to the raw value if a source is ever added here
    # before its label is, so it's never blank.
    source: str | None = None
    source_label: str | None = None
    # Mailing Address Intelligence evidence (see
    # app/comptroller/mailing_address_intelligence.py) -- always None for
    # every other signal type.
    mailing_address_current: str | None = None
    mailing_address_observed: str | None = None
    sales_tax_id: str | None = None
    sales_tax_location_number: str | None = None


def _from_intelligence_row(row: dict[str, Any]) -> UnifiedIntelligenceItem:
    if row.get('signal_type') == 'county_clerk_dba':
        row = dict(row)
        filing=(row.get('evidence') or {}).get('filing') or {}
        address=filing.get('business_address') or {}
        row.update(source_address=' '.join(filter(None,[address.get('line1'),address.get('line2')])) or None,
                   source_city=address.get('city'),source_state=address.get('state'),source_zip=address.get('zip'))
    return UnifiedIntelligenceItem(
        id=row["id"],
        sales_tax_id=str(row["source_taxpayer_id"]).strip() if row.get("source_taxpayer_id") is not None else None,
        sales_tax_location_number=str(row["source_location_number"]).strip() if row.get("source_location_number") is not None else None,
        source_table=SOURCE_TABLE_INTELLIGENCE,
        signal_type=row.get("signal_type", "new_business"),
        status=row.get("status", "NEW"),
        classification=row.get("classification"),
        priority=row.get("priority", "MEDIUM"),
        confidence=row.get("confidence"),
        confidence_score=row.get("confidence_score"),
        is_ambiguous=bool(row.get("is_ambiguous")),
        business_name=row.get("business_name"),
        legal_name=row.get("legal_name"),
        source_address=row.get("source_address"),
        source_city=row.get("source_city"),
        source_state=row.get("source_state"),
        source_zip=row.get("source_zip"),
        permit_start_date=row.get("permit_start_date"),
        permit_end_date=row.get("permit_end_date"),
        first_detected_at=row.get("first_detected_at"),
        matched_account_number=row.get("matched_account_number"),
        matched_owner_name=row.get("matched_owner_name"),
        match_reason=row.get("match_reason"),
        match_signals=row.get("match_signals"),
        recommended_action=row.get("recommended_action"),
        resolution=row.get("resolution"),
        resolution_notes=row.get("resolution_notes"),
        reviewed_by=row.get("reviewed_by"),
        reviewed_at=row.get("reviewed_at"),
        district_id=row.get("district_id"),
        jurisdiction_id=row.get("jurisdiction_id"),
        created_at=row.get("created_at"),
        property_match_status=row.get("property_match_status"),
        matched_address=row.get("matched_address"),
        property_account_number=row.get("property_account_number"),
        tug=row.get("tug"),
        neighborhood=row.get("neighborhood"),
        map_id=row.get("map_id"),
        source=row.get("source"),
        source_label=(SOURCE_LABELS["crs_comptroller_mailing_comparison"] if (row.get("evidence") or {}).get("comparison_version")==2 else _source_label(row.get("source"))),
        mailing_address_current=row.get("mailing_address_current"),
        mailing_address_observed=row.get("mailing_address_observed"),
        raw=row,
    )


def _from_closure_review_row(row: dict[str, Any]) -> UnifiedIntelligenceItem:
    workflow_status = row.get("workflow_status", "PENDING_REVIEW")
    return UnifiedIntelligenceItem(
        id=row["id"],
        sales_tax_id=str(row["comptroller_taxpayer_id"]).strip() if row.get("comptroller_taxpayer_id") is not None else None,
        sales_tax_location_number=str(row["comptroller_location_number"]).strip() if row.get("comptroller_location_number") is not None else None,
        source_table=SOURCE_TABLE_CLOSURE_REVIEW,
        signal_type="sales_tax_inactive",
        status=_CLOSURE_STATUS_MAP.get(workflow_status, "NEW"),
        classification=None,
        priority="MEDIUM",
        confidence=row.get("match_confidence"),
        confidence_score=row.get("match_score"),
        is_ambiguous=bool(row.get("match_ambiguous")),
        business_name=row.get("comptroller_business_name"),
        legal_name=row.get("comptroller_legal_name"),
        source_address=row.get("comptroller_address"),
        source_city=row.get("comptroller_city"),
        source_state=row.get("comptroller_state"),
        source_zip=row.get("comptroller_zip"),
        permit_start_date=row.get("comptroller_permit_start_date"),
        permit_end_date=row.get("comptroller_permit_end_date"),
        first_detected_at=row.get("first_detected_at"),
        matched_account_number=row.get("matched_account_number"),
        matched_owner_name=row.get("matched_owner_name"),
        match_reason=row.get("match_reason"),
        match_signals=None,
        recommended_action="Review for possible business closure.",
        resolution=workflow_status,
        resolution_notes=row.get("reviewer_notes"),
        reviewed_by=row.get("reviewed_by"),
        reviewed_at=row.get("reviewed_at"),
        district_id=row.get("district_id"),
        jurisdiction_id=None,
        created_at=row.get("created_at"),
        property_match_status=None,
        matched_address=row.get("matched_situs_address"),
        property_account_number=None,
        tug=None,
        neighborhood=None,
        map_id=None,
        # comptroller_closure_reviews has no `source` column of its own --
        # it has only ever had one source (this same statewide Comptroller
        # feed) for its entire existence, so this is a known constant here,
        # not a lookup.
        source=NEW_BUSINESS_SOURCE,
        source_label=_source_label(NEW_BUSINESS_SOURCE),
        raw=row,
    )


def _fetch_queue_rows(table: str, district_id: str, *, signal_type: str | None = None, assigned_to: str | None = None) -> list[dict[str, Any]]:
    url, key = get_supabase_config()
    params = {"select": "*", "district_id": f"eq.{district_id}", "order": "created_at.desc,id.desc", "limit": 500}
    if signal_type:
        params["signal_type"] = f"eq.{signal_type}"
    if assigned_to:
        params['assigned_to'] = 'is.null' if assigned_to=='UNASSIGNED' else f'eq.{assigned_to}'
    rows = []
    while True:
        page = _request_json("GET", f"{url}/rest/v1/{table}", postgrest_headers(key), params={**params, "offset": len(rows)})
        if not isinstance(page, list):
            raise IntelligenceQueueError("Unexpected response reading intelligence queue.")
        if not page:
            return rows
        rows.extend(page)


def _fetch_intelligence_items(district_id: str, *, signal_type: str | None, assigned_to: str | None = None) -> list[dict[str, Any]]:
    return _fetch_queue_rows("bpp_intelligence_items", district_id, signal_type=signal_type, **({"assigned_to":assigned_to} if assigned_to else {}))


def _fetch_closure_reviews(district_id: str, *, assigned_to: str | None = None) -> list[dict[str, Any]]:
    return _fetch_queue_rows("comptroller_closure_reviews", district_id, **({"assigned_to":assigned_to} if assigned_to else {}))


def reviewer_labels(district_id, items):
    ids={value for i in items for value in (i.reviewed_by,i.raw.get('assigned_to')) if value}
    if not ids:return {}
    try:
        url,key=get_supabase_config()
        rows=_request_json('GET',f'{url}/rest/v1/district_users',postgrest_headers(key),params={'select':'user_id,full_name,email','district_id':f'eq.{district_id}','limit':1000})
        return {r['user_id']:r.get('full_name') or r.get('email') or r['user_id'] for r in rows if r['user_id'] in ids}
    except Exception:return {}


def queue_folder(items, folder):
    """Resolved and dismissed reviews remain in history, outside active work."""
    if folder == 'active':return [i for i in items if i.status not in ('RESOLVED','DISMISSED')]
    if folder == 'resolved':return [i for i in items if i.status in ('RESOLVED','DISMISSED')]
    return items


def list_intelligence_queue(
    district_id: str,
    *,
    signal_type: str | None = None,
    status: str | None = None,
    confidence: str | None = None,
    city: str | None = None,
    filing_from: str | None = None, filing_to: str | None = None, filing_type: str | None = None, assigned_to: str | None = None,
) -> list[UnifiedIntelligenceItem]:
    items: list[UnifiedIntelligenceItem] = []

    if signal_type in (None, "new_business", "mailing_address_change", "county_clerk_dba"):
        items.extend(_from_intelligence_row(row) for row in _fetch_intelligence_items(district_id, signal_type=signal_type, **({"assigned_to":assigned_to} if assigned_to else {})))
    if signal_type in (None, "sales_tax_inactive"):
        items.extend(_from_closure_review_row(row) for row in _fetch_closure_reviews(district_id, **({"assigned_to":assigned_to} if assigned_to else {})))

    from app.comptroller.priority import match_priority
    ranked = []
    for item in items:
        if item.signal_type == 'county_clerk_dba':
            from app.county_clerk.priority import filing_priority
            rank,priority,reason=filing_priority(evidence=item.raw.get('evidence'),account=item.matched_account_number,record_id=item.raw.get('matched_record_id'),ambiguous=item.is_ambiguous)
            item=replace(item,priority=priority,priority_reason=reason,priority_rank=rank)
        elif item.signal_type == 'sales_tax_inactive':
            rank, priority, reason = match_priority(account=item.matched_account_number,
                record_id=item.raw.get('matched_record_id') or item.raw.get('matched_account_id'),
                signals=item.match_signals,reason=item.match_reason,ambiguous=item.is_ambiguous,confidence=item.confidence)
            item = replace(item, priority=priority, priority_reason=reason, priority_rank=rank)
        elif item.signal_type == 'mailing_address_change':
            linked_pid = (item.matched_account_number or item.property_account_number
                or item.raw.get('matched_record_id') or item.raw.get('matched_account_id'))
            if item.raw.get('source') == 'returned_mail_scan':
                if not linked_pid:continue
                item=replace(item,priority='MEDIUM' if item.is_ambiguous else 'HIGH',priority_rank=1 if item.is_ambiguous else 0,
                    priority_reason='Printed account differs from folder; verify scan' if item.is_ambiguous else 'Returned-mail evidence for an existing account')
                ranked.append(item)
                continue
            if (item.raw.get('evidence') or {}).get('comparison_version') == 2:
                if not linked_pid:
                    continue
                discrepant = (item.raw['evidence'].get('comparison_status') == 'DISCREPANCY'
                    and item.confidence == 'HIGH' and not item.is_ambiguous)
                item = replace(item, priority='HIGH' if discrepant else 'MEDIUM', priority_rank=0 if discrepant else 1,
                    priority_reason='Matched account; CRS/source discrepancy requires research' if discrepant else 'Mailing data needs review; no supported correction')
                ranked.append(item)
                continue
            changed = (bool(item.mailing_address_current and item.mailing_address_observed)
                and item.mailing_address_current.strip().upper() != item.mailing_address_observed.strip().upper()
                and item.classification in ('CONFIRMED_MAILING_ADDRESS_CHANGE','LIKELY_MAILING_ADDRESS_CHANGE','POSSIBLE_MAILING_ADDRESS_CHANGE'))
            if not linked_pid or not changed:
                continue
            if linked_pid and changed and item.confidence == 'HIGH' and not item.is_ambiguous and item.classification != 'POSSIBLE_MAILING_ADDRESS_CHANGE':
                item = replace(item, priority='HIGH', priority_rank=0,
                    priority_reason='Matched CAD account + updated mailing address')
            elif linked_pid and changed:
                item = replace(item, priority='MEDIUM', priority_rank=1,
                    priority_reason='Possible account/mail change — verify match')
            else:
                item = replace(item, priority='LOW', priority_rank=2,
                    priority_reason='No matched CAD PID' if not linked_pid else 'Mailing update needs verification')
        ranked.append(item)
    items = ranked

    if status:
        items = [i for i in items if i.status == status]
    if confidence:
        items = [i for i in items if i.confidence == confidence]
    if city:
        items = [i for i in items if (i.source_city or "").strip().upper() == city.strip().upper()]

    if filing_from:items=[i for i in items if i.raw.get("filing_date") and i.raw["filing_date"]>=filing_from]
    if filing_to:items=[i for i in items if i.raw.get("filing_date") and i.raw["filing_date"]<=filing_to]
    if filing_type:items=[i for i in items if i.raw.get("filing_type")==filing_type]
    if assigned_to:items=[i for i in items if (not i.raw.get("assigned_to") if assigned_to=="UNASSIGNED" else i.raw.get("assigned_to")==assigned_to)]
    items.sort(key=lambda i: i.created_at or "", reverse=True)
    # Stable sort: newest first within equal evidence ranks, all High before
    # Medium before Low across every signal type (including new DBA backfills).
    tiers={'HIGH':0,'MEDIUM':1,'LOW':2}
    items.sort(key=lambda i:(tiers.get(i.priority,3),i.priority_rank))
    return items


def get_queue_summary(district_id: str, *, assigned_to: str | None = None) -> dict[str, int]:
    items = list_intelligence_queue(district_id, **({"assigned_to":assigned_to} if assigned_to else {}))
    return {
        "new": sum(1 for i in items if i.status == "NEW"),
        "high_priority": sum(1 for i in items if i.priority == "HIGH" and i.status in ("NEW", "IN_REVIEW")),
        "needs_review": sum(1 for i in items if i.status == "IN_REVIEW"),
        "resolved": sum(1 for i in items if i.status in ("RESOLVED", "DISMISSED")),
        "total": len(items),
    }


def get_intelligence_item(source_table: str, item_id: str) -> UnifiedIntelligenceItem | None:
    supabase_url, service_role_key = get_supabase_config()
    headers = postgrest_headers(service_role_key)
    if source_table == SOURCE_TABLE_INTELLIGENCE:
        rows = _request_json(
            "GET", f"{supabase_url}/rest/v1/bpp_intelligence_items", headers,
            params={"select": "*", "id": f"eq.{item_id}", "limit": "1"},
        )
        return _from_intelligence_row(rows[0]) if rows else None
    if source_table == SOURCE_TABLE_CLOSURE_REVIEW:
        row = comptroller_admin.get_review_by_id(item_id)
        return _from_closure_review_row(row) if row else None
    raise IntelligenceQueueError(f"Unknown source_table '{source_table}'.")


def _update_intelligence_item(item_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    supabase_url, service_role_key = get_supabase_config()
    headers = postgrest_headers(service_role_key, prefer="return=representation")
    rows = _request_json(
        "PATCH", f"{supabase_url}/rest/v1/bpp_intelligence_items", headers,
        params={"id": f"eq.{item_id}"}, json_payload=payload,
    )
    if not rows:
        raise IntelligenceQueueError(f"Intelligence item {item_id} was not found.")
    return rows[0]


def reopen_item(original, actor):
    if original.status not in ('RESOLVED','DISMISSED'):raise IntelligenceQueueError('This review is already active. Refresh the queue.')
    stamp=datetime.now(timezone.utc).isoformat()
    notes=(original.resolution_notes or '')+f"\n\n[Reopened review] {stamp} by {actor}\nPrevious outcome: {original.resolution or original.status}; completed {original.reviewed_at or 'unknown'} by {original.reviewed_by or 'unknown'}."
    table=original.source_table
    payload={'status':'NEW','resolution_notes':notes,'assigned_to':None} if table==SOURCE_TABLE_INTELLIGENCE else {'workflow_status':'PENDING_REVIEW','reviewer_notes':notes}
    params={'id':f'eq.{original.id}','district_id':f'eq.{original.district_id}'}
    params['status' if table==SOURCE_TABLE_INTELLIGENCE else 'workflow_status']='eq.'+(original.status if table==SOURCE_TABLE_INTELLIGENCE else original.raw['workflow_status'])
    url,key=get_supabase_config()
    rows=_request_json('PATCH',f'{url}/rest/v1/{table}',postgrest_headers(key,prefer='return=representation'),params=params,json_payload=payload)
    if not rows:raise IntelligenceQueueError('This review changed in another session. Refresh before reopening.')
    return _from_intelligence_row(rows[0]) if table==SOURCE_TABLE_INTELLIGENCE else _from_closure_review_row(rows[0])


def retain_review_history(original, notes):
    prior=original.resolution_notes or ''
    if '[Reopened review]' in prior and prior not in (notes or ''):
        return prior+'\n\n[Follow-up review]\n'+(notes or '')
    return notes


def investigate_item(source_table: str, item_id: str, *, assigned_to: str | None = None) -> UnifiedIntelligenceItem:
    """Marks an item IN_REVIEW. Never touches official CAD/appraisal data --
    only this queue's own status/assignment fields."""

    if source_table == SOURCE_TABLE_INTELLIGENCE:
        row = _update_intelligence_item(item_id, {"status": "IN_REVIEW", "assigned_to": assigned_to})
        return _from_intelligence_row(row)
    if source_table == SOURCE_TABLE_CLOSURE_REVIEW:
        row = comptroller_admin.update_review_workflow(
            item_id, workflow_status="OTHER_NEEDS_RESEARCH", reviewer_notes=(get_intelligence_item(source_table,item_id).resolution_notes or None), reviewed_by=assigned_to,
        )
        return _from_closure_review_row(row)
    raise IntelligenceQueueError(f"Unknown source_table '{source_table}'.")


def resolve_item(
    source_table: str,
    item_id: str,
    *,
    resolution: str,
    resolution_notes: str | None,
    reviewed_by: str | None,
) -> UnifiedIntelligenceItem:
    """Records a human decision. This is the ONLY write path for
    investigate/resolve/dismiss actions, and it only ever writes to this
    queue's own tables (workflow_status/resolution/notes/reviewer) -- never
    to property value, appraisal status, ownership, account status, BPP
    records, or exemption data. Any consequential appraisal action stays a
    human decision made through RenditionPilot's normal appraisal tools."""

    if source_table == SOURCE_TABLE_INTELLIGENCE:
        row = _update_intelligence_item(
            item_id,
            {
                "status": "RESOLVED",
                "resolution": resolution,
                "resolution_notes": resolution_notes,
                "reviewed_by": reviewed_by,
                "reviewed_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        return _from_intelligence_row(row)
    if source_table == SOURCE_TABLE_CLOSURE_REVIEW:
        workflow_status = _RESOLUTION_TO_CLOSURE_WORKFLOW.get(resolution, "OTHER_NEEDS_RESEARCH")
        row = comptroller_admin.update_review_workflow(
            item_id, workflow_status=workflow_status, reviewer_notes=resolution_notes, reviewed_by=reviewed_by,
        )
        return _from_closure_review_row(row)
    raise IntelligenceQueueError(f"Unknown source_table '{source_table}'.")


def dismiss_item(
    source_table: str,
    item_id: str,
    *,
    resolution_notes: str | None,
    reviewed_by: str | None,
) -> UnifiedIntelligenceItem:
    if source_table == SOURCE_TABLE_INTELLIGENCE:
        row = _update_intelligence_item(
            item_id,
            {
                "status": "DISMISSED",
                "resolution": "FALSE_MATCH",
                "resolution_notes": resolution_notes,
                "reviewed_by": reviewed_by,
                "reviewed_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        return _from_intelligence_row(row)
    if source_table == SOURCE_TABLE_CLOSURE_REVIEW:
        row = comptroller_admin.update_review_workflow(
            item_id, workflow_status="NOT_CLOSED", reviewer_notes=resolution_notes, reviewed_by=reviewed_by,
        )
        return _from_closure_review_row(row)
    raise IntelligenceQueueError(f"Unknown source_table '{source_table}'.")
