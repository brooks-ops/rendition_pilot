"""Fixed principal authorized to run LCAD's workbook tools (not all admins)."""
from app.active_p_reference import LCAD_ID
OWNER_USER_ID='fdf2ea0d-8a01-4d54-a325-878eddc694bc'


def can_import(context):
    return context.district_id==LCAD_ID and context.user_id==OWNER_USER_ID and context.role=='admin'


def require_import_owner(context):
    if not can_import(context):raise ValueError('Only Brooks can run LCAD workbook imports.')
