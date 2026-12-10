"""Assigned new-account work over the existing Intelligence Queue."""
from dataclasses import asdict
from app import bpp_work_claims,bpp_visibility
from app.comptroller import intelligence


def load(context,requested_assignee=None):
    assigned=bpp_visibility.assignment_filter(context,requested_assignee)
    items=intelligence.list_intelligence_queue(context.district_id,signal_type='new_business',**({'assigned_to':assigned} if assigned else {}))
    items=[i for i in items if i.signal_type=='new_business' and i.status in {'NEW','IN_REVIEW'} and bpp_visibility.can_view_item(context,i)]
    labels=intelligence.reviewer_labels(context.district_id,items)
    rows=[]
    for item in items:
        evidence=item.raw.get('evidence') or {}
        sic=str((item.raw.get('account_card_draft') or {}).get('sic') or '').strip()
        kind='1111' if evidence.get('workbook_review_kind')=='1111' or item.source=='lcad_1111_workbook' or sic=='1111' else 'new'
        assignee=item.raw.get('assigned_to')
        rows.append({**asdict(item),'new_account_kind':kind,'r_account_research':evidence.get('assignment_mode')=='BALANCED_R_RESEARCH',
            'assigned_to':assignee,'assignee_label':labels.get(assignee) or (context.email if assignee==context.user_id else None),
            'has_saved_card':bool(item.raw.get('account_card_draft'))})
    people={r['assigned_to']:r['assignee_label'] or r['assigned_to'] for r in rows if r['assigned_to']}
    return {'items':bpp_work_claims.attach(rows,context),'is_admin':context.role=='admin',
        'assignees':[{'id':key,'label':value} for key,value in sorted(people.items(),key=lambda p:p[1])],
        'own_assignments_only':context.role!='admin'}
