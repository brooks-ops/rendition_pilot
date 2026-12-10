from __future__ import annotations
from app import bpp_work_claims, bpp_assignments
from app.login_aliases import resolve_login_identifier, DEMO_AUTH_EMAIL, DEMO_DISTRICT_ID
from app import security
from app.password_policy import validate_password

import base64
import gc
import json
import math
import os
import re
import secrets
import sys
import tempfile
from dataclasses import asdict, replace
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.arb.arb_analyzer import analyze_arb_evidence, build_summary_text, infer_case_info
from app.arb.arb_models import ARBPacketUpdateRequest, ARBReviewRequest
from app.arb.arb_packet import build_updated_evidence_packet
from app.arb.arb_parser import decode_upload_base64, parse_evidence_packet
from app.arb.arb_ui import arb_page_path
from app.district_service import (
    DistrictContext,
    DistrictServiceError,
    create_or_update_district,
    find_district_by_domain,
    get_invited_district_user,
    infer_domain_from_email,
    link_user_to_district,
    list_district_users,
    remove_district_user,
    normalize_email,
    resolve_district_for_user,
    slugify_district_name,
    slugify_district_slug,
    verify_supabase_district_setup,
)
from app.review_workflow import (
    build_final_review_record,
    get_decision_label,
    get_recommended_value,
    safe_stem,
    stamp_reviewed_pdf_bytes,
)
from app.comptroller import cad_review as comptroller_cad_review
from app.comptroller import property_import as comptroller_property_import
from app.comptroller import admin as comptroller_admin
from app.comptroller import export as comptroller_export
from app.comptroller import intelligence as comptroller_intelligence
from app.comptroller import jurisdictions as comptroller_jurisdictions
from app.comptroller import new_account_enrichment as comptroller_new_account_enrichment
from app.comptroller import property_adapter as comptroller_property_adapter
from app.comptroller import property_enrichment as comptroller_property_enrichment
from app.comptroller import readiness as comptroller_readiness
from app.comptroller.service import ComptrollerServiceError
from app.rendition_persistence import RenditionPersistenceError, persist_locked_review
from app import activity_analytics
from app.commercial.api import commercial_router
from app.workspace_access import access_for, read_access, require_access, save_access
PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")
load_dotenv(PROJECT_ROOT / "app" / ".env", override=True)
DEFAULT_SUPABASE_URL = "https://pzawjgckzcgnfsfuylqy.supabase.co"
DEFAULT_SUPABASE_ANON_KEY = "sb_publishable_q6lNn59Y-kz8lG0cYfJkYw_lL7xElsA"
UNLINKED_DISTRICT_MESSAGE = "Your account is not currently linked to an appraisal district. Please contact an administrator."
ARB_UNAUTHORIZED_MESSAGE = "This email is not authorized for ARB Pilot. Contact the ARB Pilot administrator."
ARB_ALLOWED_EMAILS = {
    "bbarrett@lubbockcar.org",
    "bbarrett@lubbockcad.org",
    "hstewart@lubbockcad.org",
    "evaldez@lubbockcad.org",
    "lcantrell@lubbockcad.org",
    "lsloan@lubbockcad.org",
    "bmilner@lubbockcad.org",
}
TABLE_METADATA = {
    "5_year": {"label": "5 year", "life_years": 5},
    "8_year": {"label": "8 year", "life_years": 8},
    "9_year": {"label": "9 year", "life_years": 9},
    "12_year": {"label": "12 year", "life_years": 12},
}
SECTION_PRESETS = {
    "schedule_a_furniture": {
        "label": "Schedule A - Furniture & Fixtures",
        "schedule": "A",
        "category": "Furniture & Fixtures",
        "default_table": "9_year",
        "entry_mode": "depreciation",
    },
    "schedule_a_machinery": {
        "label": "Schedule A - Machinery & Equipment",
        "schedule": "A",
        "category": "Machinery & Equipment",
        "default_table": "9_year",
        "entry_mode": "depreciation",
    },
    "schedule_b_inventory": {
        "label": "Schedule B - Inventory",
        "schedule": "B",
        "category": "Inventory",
        "default_table": "flat",
        "entry_mode": "flat",
    },
    "freeport_exemption": {
        "label": "Freeport",
        "schedule": "Freeport",
        "category": "Freeport Exemption",
        "default_table": "freeport",
        "entry_mode": "freeport",
    },
    "schedule_c_supplies": {
        "label": "Schedule C - Supplies",
        "schedule": "C",
        "category": "Supplies",
        "default_table": "flat",
        "entry_mode": "flat",
    },
    "schedule_d_vehicles": {
        "label": "Schedule D - Vehicles",
        "schedule": "D",
        "category": "Vehicles",
        "default_table": "9_year",
        "entry_mode": "depreciation",
        "supplemental_flat_label": "Auto Roll Value",
    },
    "schedule_e_computers": {
        "label": "Schedule E - Computers",
        "schedule": "E",
        "category": "Computers",
        "default_table": "5_year",
        "entry_mode": "depreciation",
    },
    "allocation_calculator": {
        "label": "Allocation Calculator",
        "schedule": "Allocation",
        "category": "Allocated Value",
        "default_table": "allocation",
        "entry_mode": "allocation",
    },
    "custom": {
        "label": "Custom",
        "schedule": "Custom",
        "category": "Custom",
        "default_table": "8_year",
        "entry_mode": "depreciation",
    },
}
DEPRECIATION_SCHEDULE_MAP = {
    "5": "5_year",
    "8": "8_year",
    "9": "9_year",
    "12": "12_year",
}


def calculate_combined_total(saved_calculators: list[dict[str, Any]]) -> float:
    return round(sum(float(item.get("section_total", 0.0) or 0.0) for item in saved_calculators), 2)
REVIEW_DECISION_LABELS = {
    "Accepted Recommended Value": "accepted",
    "Adjusted Value": "adjusted",
    "Closed": "closed",
    "No Assets": "no_assets",
}


app = FastAPI(title="Appraisal District Copilot API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if origin.strip()],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["Content-Disposition"],
)

FRONTEND_DIR = PROJECT_ROOT / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/frontend", StaticFiles(directory=str(FRONTEND_DIR)), name="frontend")


class CalculateRequest(BaseModel):
    schedule_type: str
    rows: list[dict[str, Any]]
    depreciation_schedule: str
    district_id: str | None = None


class PdfRequest(BaseModel):
    file_name: str = Field(min_length=1, max_length=255)
    file_base64: str = Field(min_length=1, max_length=24_000_000)


class ManualOverrideRequest(BaseModel):
    attachment_total: float | None = None
    good_faith_value: float | None = None
    historical_cost: float | None = None
    acquisition_year: int | None = None
    life_years: int | None = None
    notes: str = ""


class ReviewRunRequest(PdfRequest):
    manual_override: ManualOverrideRequest | None = None
    include_pdf_pages: bool = False
    fast_review: bool = True


class SessionRequest(BaseModel):
    access_token: str


class RefreshSessionRequest(BaseModel):
    refresh_token: str | None = Field(default=None, min_length=1, max_length=10000)


class LoginRequest(BaseModel):
    email: str
    password: str


class SignupRequest(LoginRequest):
    confirm_password: str


class DistrictSetupRequest(SignupRequest):
    district_name: str
    district_slug: str = ""
    admin_email: str


class DistrictInviteRequest(SessionRequest):
    email: str
    role: Literal["admin", "member"] = "member"
    bpp_access: bool = True
    commercial_access: bool = True


class WorkspaceAccessRequest(SessionRequest):
    email: str
    bpp_access: bool
    commercial_access: bool


class DistrictUserActionRequest(SessionRequest):
    membership_id: str


class AcceptInvitationRequest(SessionRequest):
    password: str
    confirm_password: str


class CadDistrictInfoRequest(BaseModel):
    cad_name: str
    display_name: str = ""
    email: str = ""
    phone: str = ""
    address: str = ""
    website: str = ""


class CadUserRequest(BaseModel):
    first_name: str = ""
    last_name: str = ""
    email: str
    role_title: str = ""


class CadAdminRequest(CadUserRequest):
    pass


class CadScheduleRowRequest(BaseModel):
    year_number: int
    depreciation_percent: float


class CadScheduleRequest(BaseModel):
    schedule_name: str
    schedule_type: str = ""
    schedule_years: int
    rows: list[CadScheduleRowRequest]


class CadOnboardingRequest(BaseModel):
    district: CadDistrictInfoRequest
    admin: CadAdminRequest
    users: list[CadUserRequest] = Field(default_factory=list)
    schedules: list[CadScheduleRequest]
    admin_password: str = ""
    admin_confirm_password: str = ""
    district_slug: str = ""


class CadScheduleSaveRequest(BaseModel):
    access_token: str
    schedule: CadScheduleRequest


class ComptrollerStatusRequest(BaseModel):
    access_token: str


class ComptrollerReviewQueueRequest(BaseModel):
    access_token: str
    review_month: str | None = None
    workflow_status: str | None = None


class ComptrollerReviewUpdateRequest(BaseModel):
    access_token: str
    review_id: str
    workflow_status: str
    reviewer_notes: str | None = None


class ComptrollerReviewExportRequest(BaseModel):
    access_token: str
    review_month: str


class IntelligenceQueueRequest(BaseModel):
    access_token: str
    folder: Literal["active", "resolved", "all"] = "all"
    signal_type: str | None = None
    status: str | None = None
    confidence: str | None = None
    city: str | None = None
    filing_from: date | None = None
    filing_to: date | None = None
    filing_type: Literal["ASSUMED NAME","ASSUMED NAME ABANDONMENT"] | None = None
    assigned_to: str | None = None


class IntelligenceItemRequest(BaseModel):
    access_token: str
    source_table: Literal["bpp_intelligence_items", "comptroller_closure_reviews"]
    item_id: str


class PrintedCardRef(BaseModel):
    id: UUID
    version: int = Field(gt=0)


class ConfirmPrintedCardsRequest(BaseModel):
    access_token: str
    cards: list[PrintedCardRef] = Field(min_length=1, max_length=1000)


class CompletedCardsRequest(BaseModel):
    access_token: str
    appraiser_id: UUID | None = None
    print_status: Literal["all","printed","unprinted"] = "all"
    offset: int = Field(default=0, ge=0, le=100000)


class AccountCardSaveRequest(IntelligenceItemRequest):
    version: int = Field(ge=0)
    data: dict[str, Any]


class AccountCardPdfRequest(IntelligenceItemRequest):
    version: int = Field(ge=0)
    data: dict[str, Any] | None = None


class AccountCardsPdfRequest(BaseModel):
    access_token: str
    cards: list[PrintedCardRef] = Field(min_length=1,max_length=1000)


class CadCandidatesRequest(IntelligenceItemRequest):
    account_number: str | None = Field(default=None, max_length=80)
    offset: int = Field(default=0, ge=0, le=500)


class CadDecisionRequest(IntelligenceItemRequest):
    property_record_id: str
    decision: Literal["CONFIRMED", "REJECTED"]
    notes: str | None = Field(default=None, max_length=4000)


class CadImportRequest(BaseModel):
    access_token: str
    filename: str = Field(max_length=255)
    file_base64: str = Field(max_length=46000000)
    bpp_only: bool = False
    mapping: dict[str, str] | None = None
    source_as_of_date: str | None = None


class IntelligenceInvestigateRequest(IntelligenceItemRequest):
    pass


class IntelligenceResolveRequest(IntelligenceItemRequest):
    resolution: str
    resolution_notes: str | None = None


class IntelligenceDismissRequest(IntelligenceItemRequest):
    resolution_notes: str | None = None


class PropertyLookupRequest(BaseModel):
    access_token: str
    address: str | None = None
    zip: str | None = None
    account_number: str | None = None


class ProductionReadinessRequest(BaseModel):
    access_token: str


class ARBAuthRequest(BaseModel):
    access_token: str


class ARBReviewRunRequest(ARBReviewRequest):
    access_token: str


class LockReviewRequest(BaseModel):
    file_name: str
    result: dict[str, Any]
    final_value: float | None
    final_source: str
    appraiser_notes: str = ""
    appraiser_initials: str = ""
    account_number: str = ""
    decision: str = "accepted"
    district_context: dict[str, Any] | None = None
    saved_calculators: list[dict[str, Any]] = Field(default_factory=list)
    # Optional: when present and valid, the locked review is durably persisted
    # to parsed_rendition_results under the SERVER-VERIFIED district it
    # resolves to -- never the client-supplied district_context above, which
    # is display-only and was never re-validated against the caller's
    # session. Omitted/invalid tokens still lock successfully; they just
    # don't persist (see backend/main.py::review_lock and
    # app/rendition_persistence.py).
    access_token: str | None = None


class SaveReviewRequest(BaseModel):
    file_name: str
    file_base64: str
    result: dict[str, Any]
    final_record: dict[str, Any]
    district_context: dict[str, Any] | None = None


def get_secret(name: str, default: str = "") -> str:
    return os.getenv(name, default) or default


def hydrate_analysis_env() -> None:
    secret_names = [
        "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT",
        "AZURE_DOCUMENT_INTELLIGENCE_KEY",
        "AZURE_DOCUMENT_INTELLIGENCE_API_VERSION",
        "AZURE_DOCUMENT_INTELLIGENCE_MODEL_ID",
        "AZURE_DOCUMENT_INTELLIGENCE_TIMEOUT_SECONDS",
        "AZURE_DOCUMENT_INTELLIGENCE_REQUEST_TIMEOUT_SECONDS",
        "AZURE_FORM_RECOGNIZER_ENDPOINT",
        "AZURE_FORM_RECOGNIZER_KEY",
        "GOOGLE_DOCUMENT_AI_PROJECT_ID",
        "GOOGLE_DOCUMENT_AI_LOCATION",
        "GOOGLE_DOCUMENT_AI_PROCESSOR_ID",
        "GOOGLE_DOCUMENT_AI_PROCESSOR_NAME",
        "GOOGLE_DOCUMENT_AI_API_KEY",
        "GOOGLE_DOCUMENT_AI_ACCESS_TOKEN",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "APP_BASE_URL",
        "SUPABASE_EMAIL_REDIRECT_TO",
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "SUPABASE_SERVICE_ROLE_KEY",
    ]
    for name in secret_names:
        value = get_secret(name, "")
        if value and not os.getenv(name):
            os.environ[name] = value


def get_supabase_config() -> tuple[str, str]:
    return (
        get_secret("SUPABASE_URL", DEFAULT_SUPABASE_URL).rstrip("/"),
        get_secret("SUPABASE_ANON_KEY", DEFAULT_SUPABASE_ANON_KEY),
    )


def get_supabase_service_role_key() -> str:
    return get_secret("SUPABASE_SERVICE_ROLE_KEY", "")


def get_supabase_email_redirect_url() -> str | None:
    redirect_url = (
        get_secret("SUPABASE_EMAIL_REDIRECT_TO", "")
        or get_secret("APP_BASE_URL", "")
    ).strip()
    return redirect_url or None


def provider_status_snapshot() -> dict[str, Any]:
    return {
        "google_document_ai": {
            "configured": bool(
                get_secret("GOOGLE_DOCUMENT_AI_PROCESSOR_NAME", "")
                or (
                    get_secret("GOOGLE_DOCUMENT_AI_PROJECT_ID", "")
                    and get_secret("GOOGLE_DOCUMENT_AI_LOCATION", "")
                    and get_secret("GOOGLE_DOCUMENT_AI_PROCESSOR_ID", "")
                )
            )
            and bool(get_secret("GOOGLE_DOCUMENT_AI_API_KEY", "") or get_secret("GOOGLE_DOCUMENT_AI_ACCESS_TOKEN", "")),
            "has_api_key": bool(get_secret("GOOGLE_DOCUMENT_AI_API_KEY", "")),
            "has_access_token": bool(get_secret("GOOGLE_DOCUMENT_AI_ACCESS_TOKEN", "")),
        },
        "google_cloud_vision": {
            "configured": False,
            "disabled": "disabled on local-no-ai branch",
        },
        "openai_vision_ocr": {
            "configured": False,
            "disabled": "disabled on local-no-ai branch",
        },
        "azure_document_intelligence": {
            "configured": bool(
                (get_secret("AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT", "") or get_secret("AZURE_FORM_RECOGNIZER_ENDPOINT", ""))
                and (get_secret("AZURE_DOCUMENT_INTELLIGENCE_KEY", "") or get_secret("AZURE_FORM_RECOGNIZER_KEY", ""))
            ),
        },
        "commercial_sketch_ai": {"configured": bool(os.getenv('COMMERCIAL_SKETCH_API_KEY') or os.getenv('OPENAI_API_KEY'))},
        "openai_review": {
            "configured": False,
            "enabled": False,
            "disabled": "disabled on local-no-ai branch",
        },
    }


def to_jsonable(data: Any) -> Any:
    return json.loads(json.dumps(data, default=str))


def parse_money_input(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def is_zero_value_decision(decision_code: str) -> bool:
    return decision_code in {"closed", "no_assets"}


def _to_float(value: Any) -> float:
    try:
        return round(float(value or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def _decode_pdf(file_base64: str) -> bytes:
    try:
        encoded = file_base64.split(",", 1)[-1]
        decoded=base64.b64decode(encoded,validate=True)
    except (ValueError,TypeError) as exc:
        raise HTTPException(400,'The PDF upload could not be read. Choose the PDF again.') from exc
    if not decoded or b'%PDF-' not in decoded[:1024]:
        raise HTTPException(400,'Upload a valid PDF document, not an image or an empty file.')
    return decoded


def validate_review_pdf(file_bytes):
    import fitz
    try:
        with fitz.open(stream=file_bytes,filetype='pdf') as doc:
            if doc.needs_pass:raise HTTPException(400,'This PDF is password protected. Upload an unlocked copy.')
            if not doc.page_count:raise HTTPException(400,'The PDF contains no pages.')
            if doc.page_count>40:raise HTTPException(413,'Renditions are limited to 40 pages. Split this document before uploading.')
    except (ValueError,RuntimeError) as exc:
        raise HTTPException(400,'This PDF is damaged or unreadable. Export a fresh PDF and try again.') from exc


def _encode_bytes(payload: bytes) -> str:
    return base64.b64encode(payload).decode("ascii")


def _district_to_dict(district: DistrictContext | None) -> dict[str, Any] | None:
    if not district:
        return None
    return {
        "district_id": district.district_id,
        "district_slug": district.district_slug,
        "district_name": district.district_name,
        "district_domain": district.domain,
        "email": district.email,
        "user_id": district.user_id,
        "role": district.role,
        "workspace_access": access_for(district),
        "must_change_password": getattr(district, "must_change_password", False),
    }


def get_authenticated_district_context(access_token: str) -> DistrictContext:
    user = get_supabase_user(access_token)
    district = build_district_context(user, access_token)
    if not district:
        raise HTTPException(status_code=403, detail=UNLINKED_DISTRICT_MESSAGE)
    if getattr(district, "must_change_password", False):
        raise HTTPException(status_code=403, detail="Change your temporary password before continuing.")
    return district


def get_commercial_context(access_token):
    return require_access(get_authenticated_district_context(access_token),'commercial')

app.include_router(commercial_router(get_commercial_context))


@app.middleware('http')
async def enforce_bpp_workspace(request,call_next):
    path=request.url.path
    protected=path.startswith(('/api/review/','/api/cad-profile/','/api/cad-schedules/')) or path in ('/api/review-queue','/api/calculate','/api/batch/run','/api/pdf/render')
    if protected:
        from fastapi.responses import JSONResponse
        from starlette.concurrency import run_in_threadpool
        token=request.headers.get('authorization','').removeprefix('Bearer ').strip()
        if not token and request.method in ('POST','PUT','PATCH'):
            try:token=(await request.json()).get('access_token','')
            except (ValueError,AttributeError):pass
        try:
            if not token:raise HTTPException(401,'Sign in required.')
            district=await run_in_threadpool(get_authenticated_district_context,token)
            await run_in_threadpool(require_access,district,'bpp')
            request.state.bpp_district=district
            if path.startswith(('/api/cad-profile/','/api/cad-schedules/')):
                identifier=path.rsplit('/',1)[-1]
                if request.method == 'GET':
                    if identifier != district.district_id:raise HTTPException(403,'Cannot read another district profile or schedules.')
                elif request.method in ('PUT','DELETE'):
                    if district.role != 'admin':raise HTTPException(403,'Only district admins can manage schedules.')
                    existing=await run_in_threadpool(fetch_cad_schedule,identifier)
                    profile=await run_in_threadpool(fetch_cad_profile_by_district_id,district.district_id)
                    if not existing or not profile or str(existing.get('district_id'))!=str(profile['id']):
                        raise HTTPException(403,'Cannot manage another district schedule.')
        except HTTPException as exc:return JSONResponse({'detail':exc.detail},status_code=exc.status_code)
    activity_payload = None
    if protected and path in ('/api/review/lock','/api/review/save'):
        try: activity_payload = await request.json()
        except (ValueError, RuntimeError): pass
    response = await call_next(request)
    if protected and isinstance(activity_payload, dict) and response.status_code < 300 and path in ('/api/review/lock','/api/review/save'):
        payload = activity_payload
        record = payload.get('final_record', {}) if path.endswith('/save') else payload
        account = str(record.get('account_number') or '').strip().upper()
        metadata = (payload.get('result') or {}).get('metadata') or {}
        if not isinstance(metadata, dict): metadata = {}
        year = record.get('tax_year') or metadata.get('tax_year') or 'unspecified'
        if account:
            await run_in_threadpool(activity_analytics.record_activity, district,
                'rendition_locked' if path.endswith('/lock') else 'rendition_report_generated',
                'rendition', 'rendition_account_year', f'{year}:{account}', outcome=record.get('decision'))
    return response



def require_bpp_access(access_token: str) -> DistrictContext:
    """Every BPP member can use district-scoped BPP tools; Admin stays separate."""
    return require_access(get_authenticated_district_context(access_token), 'bpp')


def require_district_admin(access_token: str) -> DistrictContext:
    district = get_authenticated_district_context(access_token)
    if district.role != "admin":
        raise HTTPException(status_code=403, detail="Only district admins can manage authorized users.")
    return district


def build_district_context(user: dict[str, Any], access_token: str) -> DistrictContext | None:
    supabase_url, anon_key = get_supabase_config()
    service_role_key = get_supabase_service_role_key()
    email = normalize_email(str(user.get("email") or ""))
    user_id = str(user.get("id") or "").strip() or None
    district = resolve_district_for_user(
        supabase_url=supabase_url,
        anon_key=anon_key,
        access_token=access_token,
        email=email,
        user_id=user_id,
        service_role_key=service_role_key or None,
    )

    if email == DEMO_AUTH_EMAIL and district and district.district_id != DEMO_DISTRICT_ID:
        raise HTTPException(403, "The demo account is restricted to the demonstration district.")
    return replace(district, must_change_password=bool((user.get("app_metadata") or {}).get("must_change_password"))) if district else None


def supabase_auth_request(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    supabase_url, anon_key = get_supabase_config()
    if not anon_key:
        raise HTTPException(status_code=500, detail="SUPABASE_ANON_KEY is not configured.")

    response = requests.post(
        f"{supabase_url}/auth/v1/{path.lstrip('/')}",
        headers={
            "apikey": anon_key,
            "Authorization": f"Bearer {anon_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=20,
    )
    try:
        data = response.json()
    except ValueError:
        data = {"message": response.text}
    if response.status_code >= 400:
        message = data.get("msg") or data.get("message") or data.get("error_description") or "Supabase auth request failed."
        raise HTTPException(status_code=response.status_code, detail=str(message))
    return data


def sign_in_with_supabase(email: str, password: str) -> dict[str, Any]:
    return supabase_auth_request(
        "token?grant_type=password",
        {"email": email, "password": password},
    )


def create_supabase_account(email: str, password: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "email": email,
        "password": password,
        "data": {"role": "appraiser", "allowed_app": "rendition_pilot"},
    }
    redirect_url = get_supabase_email_redirect_url()
    if redirect_url:
        payload["email_redirect_to"] = redirect_url
    return supabase_auth_request("signup", payload)


def create_supabase_account_for_app(email: str, password: str, app_name: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "email": email,
        "password": password,
        "data": {"role": "appraiser", "allowed_app": app_name},
    }
    redirect_url = get_supabase_email_redirect_url()
    if redirect_url:
        payload["email_redirect_to"] = redirect_url
    return supabase_auth_request("signup", payload)


def get_supabase_user(access_token: str) -> dict[str, Any]:
    supabase_url, anon_key = get_supabase_config()
    # Retry this read-only verification once after a dropped TLS connection or
    # temporary upstream outage. Never bypass verification or retry invalid tokens.
    for attempt in range(2):
        try:
            response = requests.get(
                f"{supabase_url}/auth/v1/user",
                headers={"apikey": anon_key, "Authorization": f"Bearer {access_token}"},
                timeout=(5, 10),
            )
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 0:
                continue
            raise HTTPException(503, "Sign-in verification is temporarily unavailable. Please try Run Review again.") from None
        if response.status_code in (502, 503, 504):
            if attempt == 0:
                continue
            raise HTTPException(503, "Sign-in verification is temporarily unavailable. Please try Run Review again.")
        break
    try:
        data = response.json()
    except ValueError:
        data = {"message": response.text}
    if response.status_code >= 400:
        message = data.get("msg") or data.get("message") or "Could not restore Supabase session."
        if re.search(r'jwt.*expired|token.*expired',str(message),re.I):
            raise HTTPException(401,'Your sign-in needs to be renewed.')
        raise HTTPException(status_code=response.status_code, detail=str(message))
    return data


def app_access_headers(prefer: str | None = None) -> dict[str, str]:
    service_role_key = get_supabase_service_role_key()
    if not service_role_key:
        raise HTTPException(status_code=500, detail="SUPABASE_SERVICE_ROLE_KEY is required for ARB Pilot access control.")
    headers = {
        "apikey": service_role_key,
        "Authorization": f"Bearer {service_role_key}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    return headers


def app_access_request(method: str, path: str, *, params: dict[str, Any] | None = None, payload: Any = None) -> Any:
    supabase_url, _anon_key = get_supabase_config()
    prefer = None
    if method.upper() == "POST":
        prefer = "resolution=merge-duplicates,return=representation"
    elif method.upper() == "PATCH":
        prefer = "return=representation"
    response = requests.request(
        method,
        f"{supabase_url.rstrip('/')}/rest/v1/{path.lstrip('/')}",
        headers=app_access_headers(prefer),
        params=params,
        json=payload,
        timeout=20,
    )
    try:
        data = response.json()
    except ValueError:
        data = response.text
    if response.status_code >= 400:
        message = data.get("message") if isinstance(data, dict) else str(data)
        if "app_access" in str(message) and ("does not exist" in str(message).lower() or "schema cache" in str(message).lower()):
            message = "ARB Pilot access table is missing. Run supabase/migrations/20260430_arb_pilot_access.sql in Supabase."
        raise HTTPException(status_code=response.status_code, detail=message or "App access request failed.")
    return data


def cad_data_request(method: str, path: str, *, params: dict[str, Any] | None = None, payload: Any = None) -> Any:
    supabase_url, _anon_key = get_supabase_config()
    service_role_key = get_supabase_service_role_key()
    if not service_role_key:
        raise HTTPException(status_code=500, detail="SUPABASE_SERVICE_ROLE_KEY is required for CAD onboarding.")
    prefer = None
    if method.upper() == "POST":
        prefer = "return=representation"
    elif method.upper() == "PATCH":
        prefer = "return=representation"
    response = requests.request(
        method,
        f"{supabase_url.rstrip('/')}/rest/v1/{path.lstrip('/')}",
        headers={
            "apikey": service_role_key,
            "Authorization": f"Bearer {service_role_key}",
            "Content-Type": "application/json",
            **({"Prefer": prefer} if prefer else {}),
        },
        params=params,
        json=payload,
        timeout=20,
    )
    try:
        data = response.json()
    except ValueError:
        data = response.text
    if response.status_code >= 400:
        message = data.get("message") if isinstance(data, dict) else str(data)
        if "cad_" in str(message) and ("does not exist" in str(message).lower() or "schema cache" in str(message).lower()):
            message = "CAD onboarding tables are missing. Run supabase/migrations/20260501_cad_onboarding.sql in Supabase."
        raise HTTPException(status_code=response.status_code, detail=message or "CAD onboarding request failed.")
    return data


def normalize_depreciation_factor(value: Any) -> float:
    amount = float(value)
    if amount > 1:
        return round(amount / 100, 6)
    return round(amount, 6)


def validate_cad_schedule_payload(schedule: CadScheduleRequest) -> None:
    if not schedule.schedule_name.strip():
        raise HTTPException(status_code=400, detail="Schedule name is required.")
    if int(schedule.schedule_years or 0) <= 0:
        raise HTTPException(status_code=400, detail="Schedule years must be a positive integer.")
    if not schedule.rows:
        raise HTTPException(status_code=400, detail="Each schedule must have at least one year row.")
    seen_years: set[int] = set()
    for row in schedule.rows:
        if int(row.year_number or 0) <= 0:
            raise HTTPException(status_code=400, detail="Year numbers must be positive integers.")
        if row.year_number in seen_years:
            raise HTTPException(status_code=400, detail="Schedule year rows cannot contain duplicate year numbers.")
        seen_years.add(row.year_number)
        try:
            float(row.depreciation_percent)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Depreciation percentages must be numbers.") from exc
        if float(row.depreciation_percent) < 0:
            raise HTTPException(status_code=400, detail="Depreciation percentages cannot be negative.")


def validate_cad_onboarding_payload(request: CadOnboardingRequest) -> None:
    if not request.district.cad_name.strip():
        raise HTTPException(status_code=400, detail="CAD Name is required.")
    if "@" not in normalize_email(request.admin.email):
        raise HTTPException(status_code=400, detail="Admin email is required.")
    if not request.schedules:
        raise HTTPException(status_code=400, detail="Add at least one depreciation schedule.")
    for schedule in request.schedules:
        validate_cad_schedule_payload(schedule)
    if request.admin_password or request.admin_confirm_password:
        validate_password(request.admin_password)
        if request.admin_password != request.admin_confirm_password:
            raise HTTPException(status_code=400, detail="Admin passwords do not match.")


def fetch_cad_profile_by_district_id(district_id: str) -> dict[str, Any] | None:
    rows = cad_data_request(
        "GET",
        "cad_districts",
        params={
            "select": "*",
            "district_id": f"eq.{district_id}",
            "limit": "1",
        },
    )
    return rows[0] if rows else None


def fetch_cad_schedule(schedule_id: str) -> dict[str, Any] | None:
    rows = cad_data_request(
        "GET",
        "cad_depreciation_schedules",
        params={"select": "*", "id": f"eq.{schedule_id}", "limit": "1"},
    )
    return rows[0] if rows else None


def fetch_cad_schedules_for_district(district_id: str) -> list[dict[str, Any]]:
    cad_profile = fetch_cad_profile_by_district_id(district_id)
    if not cad_profile:
        return []
    schedules = cad_data_request(
        "GET",
        "cad_depreciation_schedules",
        params={
            "select": "*",
            "district_id": f"eq.{cad_profile['id']}",
            "is_active": "eq.true",
            "order": "created_at.asc",
        },
    )
    if not schedules:
        return []
    schedule_ids = ",".join(str(item["id"]) for item in schedules)
    rows = cad_data_request(
        "GET",
        "cad_depreciation_schedule_rows",
        params={
            "select": "*",
            "schedule_id": f"in.({schedule_ids})",
            "order": "year_number.asc",
        },
    )
    rows_by_schedule: dict[str, list[dict[str, Any]]] = {}
    for row in rows or []:
        rows_by_schedule.setdefault(str(row.get("schedule_id")), []).append(row)
    return [
        {
            **schedule,
            "cad_district_id": cad_profile["id"],
            "district_id": cad_profile.get("district_id"),
            "rows": rows_by_schedule.get(str(schedule.get("id")), []),
            "factors": [
                normalize_depreciation_factor(row.get("depreciation_percent"))
                for row in rows_by_schedule.get(str(schedule.get("id")), [])
            ],
        }
        for schedule in schedules
    ]


def create_cad_schedule(cad_district_id: str, schedule: CadScheduleRequest) -> dict[str, Any]:
    validate_cad_schedule_payload(schedule)
    created = cad_data_request(
        "POST",
        "cad_depreciation_schedules",
        payload={
            "district_id": cad_district_id,
            "schedule_name": schedule.schedule_name.strip(),
            "schedule_type": schedule.schedule_type.strip() or schedule.schedule_name.strip(),
            "schedule_years": int(schedule.schedule_years),
            "is_active": True,
        },
    )
    schedule_row = created[0] if isinstance(created, list) else created
    schedule_id = schedule_row["id"]
    row_payload = [
        {
            "schedule_id": schedule_id,
            "year_number": int(row.year_number),
            "depreciation_percent": float(row.depreciation_percent),
        }
        for row in sorted(schedule.rows, key=lambda item: item.year_number)
    ]
    if row_payload:
        cad_data_request("POST", "cad_depreciation_schedule_rows", payload=row_payload)
    return {**schedule_row, "rows": row_payload, "factors": [normalize_depreciation_factor(row["depreciation_percent"]) for row in row_payload]}


def replace_cad_schedule(schedule_id: str, schedule: CadScheduleRequest) -> dict[str, Any]:
    validate_cad_schedule_payload(schedule)
    updated = cad_data_request(
        "PATCH",
        "cad_depreciation_schedules",
        params={"id": f"eq.{schedule_id}"},
        payload={
            "schedule_name": schedule.schedule_name.strip(),
            "schedule_type": schedule.schedule_type.strip() or schedule.schedule_name.strip(),
            "schedule_years": int(schedule.schedule_years),
            "is_active": True,
        },
    )
    cad_data_request("DELETE", "cad_depreciation_schedule_rows", params={"schedule_id": f"eq.{schedule_id}"})
    row_payload = [
        {
            "schedule_id": schedule_id,
            "year_number": int(row.year_number),
            "depreciation_percent": float(row.depreciation_percent),
        }
        for row in sorted(schedule.rows, key=lambda item: item.year_number)
    ]
    if row_payload:
        cad_data_request("POST", "cad_depreciation_schedule_rows", payload=row_payload)
    schedule_row = updated[0] if isinstance(updated, list) and updated else fetch_cad_schedule(schedule_id) or {}
    return {**schedule_row, "rows": row_payload, "factors": [normalize_depreciation_factor(row["depreciation_percent"]) for row in row_payload]}


def seed_arb_access_for_district_user(email: str, user_id: str | None = None, role: str = "member") -> None:
    try:
        app_access_request(
            "POST",
            "app_access",
            params={"on_conflict": "email,app_name"},
            payload={
                "email": normalize_email(email),
                "app_name": "arb_pilot",
                "user_id": user_id,
                "role": "admin" if role == "admin" else "member",
            },
        )
    except HTTPException:
        return


def get_app_access(email: str, app_name: str) -> dict[str, Any] | None:
    normalized_email = normalize_email(email)
    rows = app_access_request(
        "GET",
        "app_access",
        params={
            "select": "id,app_name,email,user_id,role,created_at",
            "email": f"eq.{normalized_email}",
            "app_name": f"eq.{app_name}",
            "limit": "1",
        },
    )
    if rows:
        return rows[0]
    if app_name == "arb_pilot" and normalized_email in ARB_ALLOWED_EMAILS:
        seed_arb_access_email(normalized_email)
        rows = app_access_request(
            "GET",
            "app_access",
            params={
                "select": "id,app_name,email,user_id,role,created_at",
                "email": f"eq.{normalized_email}",
                "app_name": "eq.arb_pilot",
                "limit": "1",
            },
        )
        return rows[0] if rows else None
    return None


def seed_arb_access_email(email: str, user_id: str | None = None) -> None:
    normalized_email = normalize_email(email)
    if normalized_email not in ARB_ALLOWED_EMAILS:
        return
    role = "admin" if normalized_email == "bbarrett@lubbockcar.org" else "member"
    app_access_request(
        "POST",
        "app_access",
        params={"on_conflict": "email,app_name"},
        payload={
            "email": normalized_email,
            "app_name": "arb_pilot",
            "user_id": user_id,
            "role": role,
        },
    )


def link_app_access_user(email: str, app_name: str, user_id: str | None) -> None:
    if not user_id:
        return
    access = get_app_access(email, app_name)
    if not access:
        raise HTTPException(status_code=403, detail=ARB_UNAUTHORIZED_MESSAGE)
    app_access_request(
        "PATCH",
        "app_access",
        params={"id": f"eq.{access['id']}"},
        payload={"user_id": user_id},
    )


def require_arb_access(access_token: str) -> dict[str, Any]:
    user = get_supabase_user(access_token)
    if normalize_email(user.get('email','')) == DEMO_AUTH_EMAIL:
        raise HTTPException(403, 'The demonstration account is limited to the demonstration BPP workspace.')
    email = normalize_email(str(user.get("email") or ""))
    user_id = str(user.get("id") or "").strip() or None
    access = get_app_access(email, "arb_pilot")
    if not access:
        district = build_district_context(user, access_token)
        if not district:
            raise HTTPException(status_code=403, detail=ARB_UNAUTHORIZED_MESSAGE)
        return {
            "access_token": access_token,
            "user": to_jsonable(user),
            "app_access": {
                "email": email,
                "app_name": "arb_pilot",
                "user_id": user_id,
                "role": district.role,
                "district_id": district.district_id,
            },
        }
    if user_id and access.get("user_id") != user_id:
        link_app_access_user(email, "arb_pilot", user_id)
        access = {**access, "user_id": user_id}
    return {
        "access_token": access_token,
        "user": to_jsonable(user),
        "app_access": to_jsonable(access),
    }


def run_pipeline_from_upload(
    file_name: str,
    file_bytes: bytes,
    manual_override: dict[str, Any] | None = None,
    *,
    fast_review: bool = False,
) -> dict[str, Any]:
    from app.pipeline import run_rendition_pipeline

    hydrate_analysis_env()
    with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
        tmp.write(file_bytes)
        temp_pdf_path = Path(tmp.name)
    try:
        result = run_rendition_pipeline(pdf_path=str(temp_pdf_path), manual_override=manual_override, fast_review=fast_review)
        return to_jsonable(result)
    finally:
        try:
            temp_pdf_path.unlink(missing_ok=True)
        except Exception:
            pass


def render_pdf_pages(file_bytes: bytes) -> list[str]:
    import fitz  # PyMuPDF

    previews: list[str] = []
    try:
        doc = fitz.open(stream=file_bytes, filetype="pdf")
    except (ValueError, RuntimeError):
        raise HTTPException(400, 'Upload a valid PDF document.') from None
    try:
        if len(doc) > 40:
            raise HTTPException(413, 'PDF previews are limited to 40 pages. Split this document before uploading.')
        for page in doc:
            if page.rect.width <= 0 or page.rect.height <= 0:
                raise HTTPException(400, 'The PDF contains an invalid page size.')
            scale=min(1.35,2000/page.rect.width,2600/page.rect.height,math.sqrt(20_000_000/max(1,len(doc))/(page.rect.width*page.rect.height)))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            previews.append(_encode_bytes(pix.tobytes("png")))
    finally:
        doc.close()
    return previews


def build_batch_row(file_name: str, result: dict[str, Any]) -> dict[str, Any]:
    assessment = result.get("assessment_summary", {}) or {}
    metadata = result.get("metadata", {}) or {}
    review_flags = result.get("review_flags", {}) or {}
    agent_review = result.get("agent_review", {}) or {}
    form_flags = result.get("form_flags", {}) or {}
    schedule_e = result.get("schedule_e", {}) or {}
    schedule_values = result.get("schedule_values", {}) or {}
    attachments = result.get("attachments", {}) or {}
    value = (
        assessment.get("recommended_value")
        or assessment.get("recommended_market_value")
        or assessment.get("recommended_assessed_value")
        or assessment.get("extracted_value")
    )
    issues = assessment.get("issues", []) or []
    return {
        "File Name": file_name,
        "Tax Year": metadata.get("tax_year") or "-",
        "Owner Name": metadata.get("owner_name") or "-",
        "Account Number": metadata.get("account_number") or "-",
        "Recommended Value": value,
        "Extraction Provider": result.get("extraction_provider") or "-",
        "Valuation Path": assessment.get("recommended_path") or "-",
        "Confidence": assessment.get("confidence") or "-",
        "Status": get_status_label(result),
        "Value Source": assessment.get("value_source") or "-",
        "Signature Detected": bool(form_flags.get("signature_block_detected")),
        "SEE ATTACHED": bool(form_flags.get("see_attached")),
        "Schedule E Total": schedule_e.get("total"),
        "Schedule A GFE Total": schedule_values.get("good_faith_total"),
        "Historical Cost Total": schedule_values.get("historical_cost_total"),
        "Attachment Total": attachments.get("best_attachment_total"),
        "Agent Status": agent_review.get("status") or "-",
        "Agent Flags": " | ".join(str(x) for x in agent_review.get("review_flags", []) or []) or "-",
        "Candidates Found": len(result.get("value_candidates", []) or []),
        "Needs Manual Row Review": bool(review_flags.get("needs_manual_row_review")),
        "Needs Attachment Review": bool(review_flags.get("needs_attachment_review")),
        "Issues": " | ".join(issues) if issues else "-",
    }


def get_status_label(result: dict[str, Any]) -> str:
    assessment = result.get("assessment_summary", {}) or {}
    issues = assessment.get("issues", []) or []
    agent_review = result.get("agent_review", {}) or {}
    path = assessment.get("recommended_path")
    if path == "manual_review":
        return "Manual Review"
    if agent_review.get("status") == "fallback":
        return "Review Recommended"
    if issues:
        return "Review Recommended"
    return "Ready"


def _extract_costs(rows: list[dict[str, Any]]) -> dict[str, float]:
    costs: dict[str, float] = {}
    for row in rows:
        bucket = str(row.get("bucket") or "").strip()
        if not bucket or bucket in {"flat_value", "good_faith_value"}:
            continue
        costs[bucket] = _to_float(row.get("cost"))
    return costs


def _extract_good_faith_value(rows: list[dict[str, Any]]) -> float | None:
    for row in rows:
        if str(row.get("bucket") or "").strip() == "good_faith_value":
            return _to_float(row.get("cost", row.get("value")))
    return None


def _extract_flat_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flat_rows: list[dict[str, Any]] = []
    for row in rows:
        if str(row.get("bucket") or "").strip() != "flat_value":
            continue
        amount = _to_float(row.get("cost", row.get("value")))
        flat_rows.append(
            {
                "bucket": "flat_value",
                "display_year": str(row.get("display_year") or "Flat Value"),
                "year_acquired": None,
                "cost": amount,
                "factor": 1.0,
                "value": amount,
            }
        )
    return flat_rows


def _factor_sequence(table_key: str, custom_factors: list[float] | None = None) -> list[float]:
    if custom_factors:
        factors = [round(float(value), 6) for value in custom_factors]
        while len(factors) < 15:
            factors.append(factors[-1])
        return factors
    sequences = {
        "5_year": [0.75, 0.45, 0.20, 0.15, 0.10],
        "8_year": [0.75, 0.60, 0.45, 0.35, 0.25, 0.20, 0.10, 0.05],
        "9_year": [0.90, 0.80, 0.70, 0.60, 0.50, 0.40, 0.30, 0.20, 0.10],
        "12_year": [0.90, 0.80, 0.70, 0.65, 0.60, 0.55, 0.50, 0.45, 0.40, 0.35],
    }
    factors = list(sequences[table_key])
    while len(factors) < 15:
        factors.append(factors[-1])
    return factors


def _build_depreciation_rows(
    tax_year: int,
    table_key: str,
    costs: dict[str, float],
    *,
    good_faith_value: float | None = None,
    custom_factors: list[float] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if good_faith_value is not None:
        amount = round(float(good_faith_value or 0.0), 2)
        rows.append(
            {
                "bucket": "good_faith_value",
                "display_year": "Good Faith Estimate",
                "year_acquired": None,
                "cost": amount,
                "factor": 1.0,
                "value": amount,
            }
        )

    factors = _factor_sequence(table_key, custom_factors)
    base_year = int(tax_year) - 1
    for offset, factor in enumerate(factors):
        year = base_year - offset
        bucket = "prior" if offset == len(factors) - 1 else str(year)
        display_year = f"{year} & Prior" if bucket == "prior" else str(year)
        cost = round(float(costs.get(bucket, 0.0) or 0.0), 2)
        rows.append(
            {
                "bucket": bucket,
                "display_year": display_year,
                "year_acquired": None if bucket == "prior" else year,
                "cost": cost,
                "factor": round(float(factor), 2),
                "value": round(cost * factor, 2),
            }
        )
    return rows


def _infer_tax_year(rows: list[dict[str, Any]]) -> int | None:
    years: list[int] = []
    for row in rows:
        bucket = str(row.get("bucket") or "").strip()
        year_acquired = row.get("year_acquired")
        if bucket in {"flat_value", "good_faith_value", "prior"} or year_acquired in (None, ""):
            continue
        try:
            years.append(int(year_acquired))
        except (TypeError, ValueError):
            continue
    if not years:
        return None
    return max(years) + 1


def _calculate_breakdown(request: CalculateRequest) -> list[dict[str, Any]]:
    if not request.rows:
        raise HTTPException(status_code=400, detail="rows must contain at least one item.")
    for index, row in enumerate(request.rows):
        if not isinstance(row, dict):
            raise HTTPException(status_code=400, detail=f"rows[{index}] must be an object.")
    depreciation_table = DEPRECIATION_SCHEDULE_MAP.get(request.depreciation_schedule, request.depreciation_schedule)
    custom_factors = None
    if str(request.depreciation_schedule).startswith("cad_") and request.district_id:
        schedule_id = str(request.depreciation_schedule).removeprefix("cad_")
        custom_schedule = next(
            (item for item in fetch_cad_schedules_for_district(request.district_id) if str(item.get("id")) == schedule_id),
            None,
        )
        if custom_schedule:
            custom_factors = [float(value) for value in custom_schedule.get("factors", [])]
        else:
            depreciation_table = "9_year"
    if request.schedule_type == "B":
        amount = round(sum(_to_float(row.get("cost", row.get("value"))) for row in request.rows), 2)
        return [{
            "bucket": "flat_value",
            "display_year": "Schedule B - Inventory",
            "year_acquired": None,
            "cost": amount,
            "factor": 1.0,
            "value": amount,
        }]
    if request.schedule_type == "C":
        amount = round(sum(_to_float(row.get("cost", row.get("value"))) for row in request.rows), 2)
        return [{
            "bucket": "flat_value",
            "display_year": "Schedule C - Supplies",
            "year_acquired": None,
            "cost": amount,
            "factor": 1.0,
            "value": amount,
        }]
    tax_year = _infer_tax_year(request.rows)
    if tax_year is None:
        raise HTTPException(status_code=400, detail="Could not infer tax year from rows.")
    costs = _extract_costs(request.rows)
    good_faith_value = _extract_good_faith_value(request.rows)
    if request.schedule_type == "A":
        return _build_depreciation_rows(tax_year, depreciation_table, costs, good_faith_value=good_faith_value, custom_factors=custom_factors)
    if request.schedule_type == "D":
        return _extract_flat_rows(request.rows) + _build_depreciation_rows(tax_year, depreciation_table, costs, good_faith_value=good_faith_value, custom_factors=custom_factors)
    return _build_depreciation_rows(tax_year, depreciation_table, costs, custom_factors=custom_factors)


@app.get("/health")
def health() -> dict[str, Any]:
    from app.pipeline import tesseract_status
    return {"status": "ok", "service": "appraisal-pilot-api", "ocr": tesseract_status()}


@app.get("/")
def root(page: str | None = None) -> FileResponse:
    if str(page or "").strip().lower() == "arb":
        return arb_root()
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="frontend/index.html was not found.")
    return FileResponse(index_path)


@app.get("/ARB")
def arb_root() -> FileResponse:
    page_path = arb_page_path(PROJECT_ROOT)
    if not page_path.exists():
        raise HTTPException(status_code=404, detail="frontend/arb.html was not found.")
    return FileResponse(page_path)


@app.get("/arb")
def arb_root_lowercase() -> FileResponse:
    return arb_root()


@app.get("/cad-onboarding")
def cad_onboarding_root() -> FileResponse:
    page_path = FRONTEND_DIR / "cad-onboarding.html"
    if not page_path.exists():
        raise HTTPException(status_code=404, detail="frontend/cad-onboarding.html was not found.")
    return FileResponse(page_path)


@app.get("/onboarding/cad")
def cad_onboarding_alias() -> FileResponse:
    return cad_onboarding_root()


@app.get("/api/bootstrap")
def bootstrap() -> dict[str, Any]:
    hydrate_analysis_env()
    return {
        "status": "ok",
        "service": "appraisal-pilot-api",
        "version": "v1",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "section_presets": SECTION_PRESETS,
        "table_metadata": TABLE_METADATA,
        "supabase_configured": bool(get_supabase_config()[1]),
        "service_role_configured": bool(get_supabase_service_role_key()),
        "provider_status": provider_status_snapshot(),
    }


@app.get("/api/info")
def info() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "appraisal-pilot-api",
        "version": "v1",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


from app.super_admin import router as super_admin_router
app.include_router(super_admin_router(get_supabase_user))
from app.county_clerk.api import router as county_clerk_router
app.include_router(county_clerk_router(require_bpp_access))


@app.get('/super-admin')
def super_admin_page():
    return FileResponse(FRONTEND_DIR/'super-admin.html')


def session_tokens(result: dict[str, Any]) -> dict[str, Any]:
    """Return renewable session metadata; never persist or log the credentials."""
    tokens=result.get('session') or result
    return {key:tokens[key] for key in ('refresh_token','expires_at','expires_in','token_type') if tokens.get(key) is not None}


@app.post("/api/auth/refresh")
def auth_refresh(request: RefreshSessionRequest, http_request: Request) -> dict[str, Any]:
    credential=security.refresh_cookie(http_request) or request.refresh_token
    if not credential:raise HTTPException(401,'Please sign in again to renew your session.')
    try:
        result=supabase_auth_request('token?grant_type=refresh_token',{'refresh_token':credential})
    except HTTPException as exc:
        if exc.status_code in (400,401,403):raise HTTPException(401,'Please sign in again to renew your session.') from None
        raise
    except (requests.ConnectionError,requests.Timeout):
        raise HTTPException(503,'Session renewal is temporarily unavailable. Please retry.') from None
    token=result.get('access_token')
    if not token:raise HTTPException(502,'Session renewal did not return a login token. Please retry.')
    user=result.get('user') or get_supabase_user(token)
    district=build_district_context(user,token)
    if not district:raise HTTPException(403,UNLINKED_DISTRICT_MESSAGE)
    return {'access_token':token,**session_tokens(result),'user':to_jsonable(user),'district':_district_to_dict(district),'mfa_required':False}


@app.post("/api/auth/login")
def auth_login(request: LoginRequest) -> dict[str, Any]:
    auth_result = sign_in_with_supabase(resolve_login_identifier(request.email), request.password)
    access_token = auth_result.get("access_token")
    if not access_token:
        raise HTTPException(status_code=400, detail="Login did not return a session.")
    user = auth_result.get("user") or get_supabase_user(access_token)
    try:
        district = build_district_context(user, access_token)
    except DistrictServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not district:
        raise HTTPException(status_code=403, detail=UNLINKED_DISTRICT_MESSAGE)
    return {"access_token": access_token, **session_tokens(auth_result), "user": to_jsonable(user), "district": _district_to_dict(district), "mfa_required": False}


@app.post("/api/auth/restore")
def auth_restore(request: SessionRequest) -> dict[str, Any]:
    access_token = request.access_token
    user = get_supabase_user(request.access_token)
    district = build_district_context(user, request.access_token)
    if not district:
        raise HTTPException(status_code=403, detail=UNLINKED_DISTRICT_MESSAGE)
    return {"access_token": request.access_token, "user": to_jsonable(user), "district": _district_to_dict(district), "mfa_required": False}


@app.post("/api/auth/signup")
def auth_signup(request: SignupRequest) -> dict[str, Any]:
    email = request.email.strip().lower()
    validate_password(request.password)
    service_role_key = get_supabase_service_role_key()
    supabase_url, _anon_key = get_supabase_config()
    if not service_role_key:
        raise HTTPException(status_code=500, detail="SUPABASE_SERVICE_ROLE_KEY is required for account invitations.")
    if request.password != request.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")
    try:
        invited_user = get_invited_district_user(
            supabase_url=supabase_url,
            service_role_key=service_role_key,
            email=email,
        )
    except DistrictServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not invited_user:
        raise HTTPException(
            status_code=403,
            detail="This email is not authorized for Rendition Pilot. Ask your CAD admin to add it first.",
        )
    signup_result = create_supabase_account(email, request.password)
    access_token = signup_result.get("access_token") or (signup_result.get("session") or {}).get("access_token")
    user = signup_result.get("user")
    if access_token and not user:
        user = get_supabase_user(access_token)
    if access_token:
        link_user_to_district(
            supabase_url=supabase_url,
            service_role_key=service_role_key,
            district_id=invited_user.district_id,
            email=email,
            user_id=str((user or {}).get("id") or "").strip() or None,
            role=invited_user.role,
        )
        district = build_district_context(user or {"email": email}, access_token)
        if not district:
            raise HTTPException(status_code=403, detail=UNLINKED_DISTRICT_MESSAGE)
        return {"access_token": access_token, **session_tokens(signup_result), "user": to_jsonable(user), "district": _district_to_dict(district), "mfa_required": False}
    return {"message": "Login created. Confirm the email if Supabase requires confirmation, then sign in."}


@app.post("/api/arb/auth/login")
def arb_auth_login(request: LoginRequest) -> dict[str, Any]:
    if resolve_login_identifier(request.email) == DEMO_AUTH_EMAIL:
        raise HTTPException(403, 'Open the demonstration account from the Rendition Pilot sign-in page.')
    auth_result = sign_in_with_supabase(resolve_login_identifier(request.email), request.password)
    access_token = auth_result.get("access_token")
    if not access_token:
        raise HTTPException(status_code=400, detail="Login did not return a session.")
    user = auth_result.get("user") or get_supabase_user(access_token)
    email = normalize_email(str(user.get("email") or request.email))
    user_id = str(user.get("id") or "").strip() or None
    access = get_app_access(email, "arb_pilot")
    if not access:
        district = build_district_context(user, access_token)
        if not district:
            raise HTTPException(status_code=403, detail=ARB_UNAUTHORIZED_MESSAGE)
        return {
            "access_token": access_token,
            "user": to_jsonable(user),
            "app_access": {
                "email": email,
                "app_name": "arb_pilot",
                "user_id": user_id,
                "role": district.role,
                "district_id": district.district_id,
            },
        }
    if user_id and access.get("user_id") != user_id:
        link_app_access_user(email, "arb_pilot", user_id)
        access = {**access, "user_id": user_id}
    return {"access_token": access_token, "user": to_jsonable(user), "app_access": to_jsonable(access)}


@app.post("/api/arb/auth/restore")
def arb_auth_restore(request: ARBAuthRequest) -> dict[str, Any]:
    return require_arb_access(request.access_token)


@app.post("/api/arb/auth/signup")
def arb_auth_signup(request: SignupRequest) -> dict[str, Any]:
    email = request.email.strip().lower()
    validate_password(request.password)
    if request.password != request.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")
    access = get_app_access(email, "arb_pilot")
    if not access:
        raise HTTPException(status_code=403, detail=ARB_UNAUTHORIZED_MESSAGE)
    signup_result = create_supabase_account_for_app(email, request.password, "arb_pilot")
    access_token = signup_result.get("access_token") or (signup_result.get("session") or {}).get("access_token")
    user = signup_result.get("user")
    if access_token and not user:
        user = get_supabase_user(access_token)
    user_id = str((user or {}).get("id") or "").strip() or None
    if user_id:
        link_app_access_user(email, "arb_pilot", user_id)
        access = {**access, "user_id": user_id}
    if access_token:
        return {"access_token": access_token, "user": to_jsonable(user), "app_access": to_jsonable(access)}
    return {"message": "Login created. Confirm the email if Supabase requires confirmation, then sign in."}


@app.post("/api/auth/district-setup")
def auth_district_setup(request: DistrictSetupRequest, http_request: Request) -> dict[str, Any]:
    from app.super_admin import require_super_admin
    require_super_admin(get_supabase_user, http_request.headers.get('authorization','').removeprefix('Bearer ').strip())
    service_role_key = get_supabase_service_role_key()
    supabase_url, _anon_key = get_supabase_config()
    if not service_role_key:
        raise HTTPException(status_code=400, detail="SUPABASE_SERVICE_ROLE_KEY is required for CAD onboarding.")
    verify_supabase_district_setup(supabase_url=supabase_url, service_role_key=service_role_key)
    validate_password(request.password)
    if request.password != request.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")
    district_slug = slugify_district_slug(request.district_slug) or slugify_district_name(request.district_name)
    district_domain = infer_domain_from_email(request.admin_email)
    district = create_or_update_district(
        supabase_url=supabase_url,
        service_role_key=service_role_key,
        name=request.district_name,
        slug=district_slug,
        domain=district_domain,
    )
    signup_result = create_supabase_account(request.admin_email.strip().lower(), request.password)
    access_token = signup_result.get("access_token") or (signup_result.get("session") or {}).get("access_token")
    user = signup_result.get("user")
    if access_token and not user:
        user = get_supabase_user(access_token)
    user_id = str((user or {}).get("id") or "").strip() or None
    link_user_to_district(
        supabase_url=supabase_url,
        service_role_key=service_role_key,
        district_id=district.district_id,
        email=request.admin_email.strip().lower(),
        user_id=user_id,
        role="admin",
    )
    if not access_token:
        return {"message": "District created and user linked. Confirm the email if required, then sign in."}
    linked_district = build_district_context(user or {"email": request.admin_email}, access_token)
    if not linked_district:
        raise HTTPException(status_code=403, detail=UNLINKED_DISTRICT_MESSAGE)
    return {"access_token": access_token, **session_tokens(signup_result), "user": to_jsonable(user), "district": _district_to_dict(linked_district)}


@app.post("/api/cad-onboarding")
def cad_onboarding(request: CadOnboardingRequest, http_request: Request) -> dict[str, Any]:
    from app.super_admin import require_super_admin
    require_super_admin(get_supabase_user, http_request.headers.get('authorization','').removeprefix('Bearer ').strip())
    validate_cad_onboarding_payload(request)
    service_role_key = get_supabase_service_role_key()
    supabase_url, _anon_key = get_supabase_config()
    if not service_role_key:
        raise HTTPException(status_code=500, detail="SUPABASE_SERVICE_ROLE_KEY is required for CAD onboarding.")
    verify_supabase_district_setup(supabase_url=supabase_url, service_role_key=service_role_key)

    admin_email = normalize_email(request.admin.email)
    district_slug = slugify_district_slug(request.district_slug) or slugify_district_name(request.district.cad_name)
    district_domain = infer_domain_from_email(admin_email)
    district = create_or_update_district(
        supabase_url=supabase_url,
        service_role_key=service_role_key,
        name=request.district.display_name.strip() or request.district.cad_name.strip(),
        slug=district_slug,
        domain=district_domain,
    )

    cad_profile_payload = {
        "district_id": district.district_id,
        "cad_name": request.district.cad_name.strip(),
        "display_name": request.district.display_name.strip() or request.district.cad_name.strip(),
        "email": normalize_email(request.district.email),
        "phone": request.district.phone.strip(),
        "address": request.district.address.strip(),
        "website": request.district.website.strip() or None,
        "onboarding_completed": True,
    }
    existing_profile = fetch_cad_profile_by_district_id(district.district_id)
    if existing_profile:
        cad_profile = cad_data_request(
            "PATCH",
            "cad_districts",
            params={"id": f"eq.{existing_profile['id']}"},
            payload=cad_profile_payload,
        )
        cad_profile = cad_profile[0] if isinstance(cad_profile, list) and cad_profile else {**existing_profile, **cad_profile_payload}
    else:
        created_profile = cad_data_request("POST", "cad_districts", payload=cad_profile_payload)
        cad_profile = created_profile[0] if isinstance(created_profile, list) else created_profile

    access_token = None
    user: dict[str, Any] | None = None
    if request.admin_password:
        try:
            signup_result = create_supabase_account(admin_email, request.admin_password)
            access_token = signup_result.get("access_token") or (signup_result.get("session") or {}).get("access_token")
            user = signup_result.get("user")
            if access_token and not user:
                user = get_supabase_user(access_token)
        except HTTPException:
            user = None
            access_token = None
    user_id = str((user or {}).get("id") or "").strip() or None

    all_users: list[tuple[CadUserRequest, bool]] = [(request.admin, True)]
    seen_emails = {admin_email}
    for item in request.users:
        email = normalize_email(item.email)
        if not email or email in seen_emails:
            continue
        seen_emails.add(email)
        all_users.append((item, False))

    linked_users: list[dict[str, Any]] = []
    for item, is_admin in all_users:
        email = normalize_email(item.email)
        if "@" not in email:
            raise HTTPException(status_code=400, detail=f"Enter a valid email address for {item.email or 'CAD user'}.")
        link_user_to_district(
            supabase_url=supabase_url,
            service_role_key=service_role_key,
            district_id=district.district_id,
            email=email,
            user_id=user_id if is_admin else None,
            role="admin" if is_admin else "member",
        )
        seed_arb_access_for_district_user(email, user_id if is_admin else None, role="admin" if is_admin else "member")

    district_users = list_district_users(
        supabase_url=supabase_url,
        service_role_key=service_role_key,
        district_id=district.district_id,
    )
    district_user_by_email = {normalize_email(row.get("email", "")): row for row in district_users}
    for item, is_admin in all_users:
        email = normalize_email(item.email)
        district_user = district_user_by_email.get(email) or {}
        cad_user_payload = {
            "district_id": cad_profile["id"],
            "district_user_id": district_user.get("id"),
            "first_name": item.first_name.strip(),
            "last_name": item.last_name.strip(),
            "email": email,
            "role_title": item.role_title.strip(),
            "is_admin": is_admin,
        }
        existing = cad_data_request(
            "GET",
            "cad_users",
            params={"select": "*", "district_id": f"eq.{cad_profile['id']}", "email": f"eq.{email}", "limit": "1"},
        )
        if existing:
            saved = cad_data_request("PATCH", "cad_users", params={"id": f"eq.{existing[0]['id']}"}, payload=cad_user_payload)
            linked_users.append(saved[0] if isinstance(saved, list) and saved else {**existing[0], **cad_user_payload})
        else:
            saved = cad_data_request("POST", "cad_users", payload=cad_user_payload)
            linked_users.append(saved[0] if isinstance(saved, list) else saved)

    existing_schedules = fetch_cad_schedules_for_district(district.district_id)
    if not existing_schedules:
        for schedule in request.schedules:
            create_cad_schedule(cad_profile["id"], schedule)

    schedules = fetch_cad_schedules_for_district(district.district_id)
    response = {
        "district": _district_to_dict(district),
        "cad_profile": to_jsonable(cad_profile),
        "users": to_jsonable(linked_users),
        "schedules": to_jsonable(schedules),
        "message": "CAD onboarding completed.",
    }
    if access_token:
        linked_district = build_district_context(user or {"email": admin_email}, access_token)
        if linked_district:
            response.update({"access_token": access_token, "user": to_jsonable(user), "district": _district_to_dict(linked_district)})
    return response


@app.get("/api/cad-profile/{district_id}")
def cad_profile(district_id: str) -> dict[str, Any]:
    profile = fetch_cad_profile_by_district_id(district_id)
    if not profile:
        return {"cad_profile": None, "users": [], "schedules": []}
    users = cad_data_request(
        "GET",
        "cad_users",
        params={"select": "*", "district_id": f"eq.{profile['id']}", "order": "created_at.asc"},
    )
    return {
        "cad_profile": to_jsonable(profile),
        "users": to_jsonable(users if isinstance(users, list) else []),
        "schedules": to_jsonable(fetch_cad_schedules_for_district(district_id)),
    }


@app.get("/api/cad-schedules/{district_id}")
def cad_schedules(district_id: str) -> dict[str, Any]:
    return {"schedules": to_jsonable(fetch_cad_schedules_for_district(district_id))}


@app.post("/api/cad-schedules/{district_id}")
def cad_schedule_create(district_id: str, request: CadScheduleSaveRequest) -> dict[str, Any]:
    district = require_district_admin(request.access_token)
    if district.district_id != district_id:
        raise HTTPException(status_code=403, detail="Cannot manage schedules for another district.")
    profile = fetch_cad_profile_by_district_id(district_id)
    if not profile:
        raise HTTPException(status_code=404, detail="CAD onboarding profile was not found for this district.")
    schedule = create_cad_schedule(profile["id"], request.schedule)
    return {"schedule": to_jsonable(schedule), "schedules": to_jsonable(fetch_cad_schedules_for_district(district_id))}


@app.put("/api/cad-schedules/{schedule_id}")
def cad_schedule_update(schedule_id: str, schedule: CadScheduleRequest) -> dict[str, Any]:
    existing = fetch_cad_schedule(schedule_id)
    if not existing:
        raise HTTPException(status_code=404, detail="CAD schedule was not found.")
    updated = replace_cad_schedule(schedule_id, schedule)
    return {"schedule": to_jsonable(updated)}


@app.delete("/api/cad-schedules/{schedule_id}")
def cad_schedule_delete(schedule_id: str) -> dict[str, Any]:
    existing = fetch_cad_schedule(schedule_id)
    if not existing:
        raise HTTPException(status_code=404, detail="CAD schedule was not found.")
    updated = cad_data_request(
        "PATCH",
        "cad_depreciation_schedules",
        params={"id": f"eq.{schedule_id}"},
        payload={"is_active": False},
    )
    return {"schedule": to_jsonable(updated[0] if isinstance(updated, list) and updated else {**existing, "is_active": False})}


def users_with_access(users,district_id):
    from concurrent.futures import ThreadPoolExecutor
    def decorate(user):
        from app.workspace_access import district_access
        return {**user,'workspace_access':district_access(district_id) if user.get('role')=='admin' else read_access(district_id,user['email'])}
    with ThreadPoolExecutor(max_workers=8) as pool:return list(pool.map(decorate,to_jsonable(users)))


@app.post('/api/district/users/access')
def district_user_access(request: WorkspaceAccessRequest):
    district=require_district_admin(request.access_token)
    url,_=get_supabase_config()
    users=list_district_users(supabase_url=url,service_role_key=get_supabase_service_role_key(),district_id=district.district_id)
    target=next((u for u in to_jsonable(users) if normalize_email(u['email'])==normalize_email(request.email)),None)
    if not target:raise HTTPException(404,'User is not a member of your district.')
    if target.get('role')=='admin':raise HTTPException(400,'District admin workspace access is controlled by the district subscription.')
    save_access(district.district_id,target['email'],request.bpp_access,request.commercial_access,district.email)
    return {'users':users_with_access(users,district.district_id)}


@app.post("/api/district/users")
def district_user_list(request: SessionRequest) -> dict[str, Any]:
    service_role_key = get_supabase_service_role_key()
    supabase_url, _anon_key = get_supabase_config()
    if not service_role_key:
        raise HTTPException(status_code=500, detail="SUPABASE_SERVICE_ROLE_KEY is required for district user management.")
    district = require_district_admin(request.access_token)
    try:
        users = list_district_users(
            supabase_url=supabase_url,
            service_role_key=service_role_key,
            district_id=district.district_id,
        )
    except DistrictServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"district": _district_to_dict(district), "users": users_with_access(users,district.district_id)}


@app.middleware("http")
async def protect_session_credentials(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith('/api/auth/') and response.status_code == 200 and 'application/json' in response.headers.get('content-type',''):
        from fastapi.responses import JSONResponse
        body = b''.join([chunk async for chunk in response.body_iterator])
        data = json.loads(body)
        refresh = data.pop('refresh_token', None)
        if refresh or security.refresh_cookie(request):
            data['cookie_session'] = True
        headers = {key:value for key,value in response.headers.items() if key.lower() not in ('content-length','set-cookie')}
        response = JSONResponse(data, headers=headers)
        if refresh:
            security.set_refresh_cookie(response, request, refresh)
        if request.url.path == '/api/auth/logout':
            security.clear_refresh_cookie(response, request)
    return response


@app.post('/api/auth/logout')
def auth_logout(request: Request):
    # Revoke this device's provider session as well as clearing the browser
    # cookie. Other devices and appraisers are unaffected.
    revoked = False
    credential = security.refresh_cookie(request)
    if credential:
        try:
            result=supabase_auth_request('token?grant_type=refresh_token',{'refresh_token':credential})
            token=result.get('access_token')
            if token:
                url,key=get_supabase_config()
                response=requests.post(url+'/auth/v1/logout?scope=local',headers={'apikey':key,'Authorization':'Bearer '+token},timeout=10)
                revoked=response.status_code in (200,204,401,403)
        except (HTTPException,requests.RequestException):
            pass  # Always clear the browser credential, including during outages.
    return {'signed_out': True, 'provider_session_revoked': revoked}


def admin_auth_request(method, path, payload):
    url, _ = get_supabase_config()
    key = get_supabase_service_role_key()
    response = requests.request(method, f"{url}/auth/v1/admin/{path}",
        headers={"apikey":key,"Authorization":f"Bearer {key}"}, json=payload, timeout=20)
    if response.status_code >= 400 and method == "POST" and path == "users" and response.json().get("error_code") in {"email_exists", "user_already_exists"}:
        # Link a pre-existing login without changing its password.
        for page in range(1, 101):
            result = requests.get(f"{url}/auth/v1/admin/users", headers={"apikey":key,"Authorization":f"Bearer {key}"},params={"page":page,"per_page":100},timeout=20)
            result.raise_for_status()
            users = result.json().get("users", [])
            existing = next((u for u in users if normalize_email(u.get("email", "")) == payload["email"]), None)
            if existing:
                return {**existing, "existing_login":True}
            if len(users) < 100:
                break
    if response.status_code >= 400:
        raise HTTPException(status_code=400, detail="Could not create this login. If the email already has an account, use its existing password or contact an administrator.")
    return response.json()


@app.post("/api/district/users/invite")
def district_user_invite(request: DistrictInviteRequest):
    district = require_district_admin(request.access_token)
    url, _ = get_supabase_config(); key = get_supabase_service_role_key()
    email = normalize_email(request.email)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if not (request.bpp_access or request.commercial_access):raise HTTPException(400,'Select BPP, Commercial, or both.')
    try:
        existing = get_invited_district_user(supabase_url=url, service_role_key=key, email=email)
        if existing and existing.district_id != district.district_id:
            raise HTTPException(status_code=400, detail="That email is already linked to a different district.")
        if existing and existing.user_id:
            return {"users":users_with_access(list_district_users(supabase_url=url,service_role_key=key,district_id=district.district_id),district.district_id),"already_authorized":True}
        save_access(district.district_id,email,True if request.role=="admin" else request.bpp_access,True if request.role=="admin" else request.commercial_access,district.email)
        password = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ") for _ in range(12)) + secrets.token_urlsafe(12) + "1!"
        validate_password(password)
        user = admin_auth_request("POST", "users", {"email":email,"password":password,"email_confirm":True,"app_metadata":{"must_change_password":True}})
        link_user_to_district(supabase_url=url,service_role_key=key,district_id=district.district_id,email=email,
            user_id=user["id"],role=existing.role if existing else request.role)
        return {"users":users_with_access(list_district_users(supabase_url=url,service_role_key=key,district_id=district.district_id),district.district_id),"temporary_password":None if user.get("existing_login") else password,"already_authorized":bool(user.get("existing_login")),"email":email}
    except DistrictServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/district/users/remove")
def district_user_remove(request: DistrictUserActionRequest):
    district = require_district_admin(request.access_token)
    user = get_supabase_user(request.access_token)
    url, _ = get_supabase_config(); key = get_supabase_service_role_key()
    try:
        result = remove_district_user(supabase_url=url,service_role_key=key,district_id=district.district_id,
            membership_id=request.membership_id,actor_user_id=str(user['id']),actor_email=str(user.get('email') or district.email))
        users = list_district_users(supabase_url=url,service_role_key=key,district_id=district.district_id)
        return {"users":users_with_access(users,district.district_id),"removed":result}
    except DistrictServiceError as exc:
        raise HTTPException(status_code=400,detail=str(exc)) from exc


@app.post("/api/auth/change-password")
def auth_accept_invitation(request: AcceptInvitationRequest):
    validate_password(request.password)
    if request.password != request.confirm_password:
        raise HTTPException(status_code=400,detail="Passwords do not match.")
    # Restore checks current district authorization before changing a password.
    auth_restore(SessionRequest(access_token=request.access_token))
    url, anon_key = get_supabase_config()
    response = requests.put(f"{url}/auth/v1/user",headers={"apikey":anon_key,"Authorization":f"Bearer {request.access_token}","Content-Type":"application/json"},json={"password":request.password},timeout=20)
    if response.status_code >= 400:
        raise HTTPException(status_code=400,detail="Could not set the password. Choose a different password that meets the password requirements.")
    user = get_supabase_user(request.access_token)
    metadata = dict(user.get("app_metadata") or {})
    metadata["must_change_password"] = False
    admin_auth_request("PUT", f"users/{user['id']}", {"app_metadata":metadata})
    return auth_restore(SessionRequest(access_token=request.access_token))


@app.post("/api/pdf/render")
def pdf_render(request: PdfRequest) -> dict[str, Any]:
    file_bytes = _decode_pdf(request.file_base64)
    return {"pages": render_pdf_pages(file_bytes)}


@app.post("/api/arb/review")
def arb_review(request: ARBReviewRunRequest) -> dict[str, Any]:
    hydrate_analysis_env()
    require_arb_access(request.access_token)
    try:
        cad_bytes = decode_upload_base64(request.cad_packet.file_base64)
        taxpayer_bytes = decode_upload_base64(request.taxpayer_packet.file_base64)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid evidence upload payload: {exc}") from exc

    cad_packet = parse_evidence_packet(
        request.cad_packet.file_name,
        cad_bytes,
        "CAD Evidence Packet",
    )
    taxpayer_packet = parse_evidence_packet(
        request.taxpayer_packet.file_name,
        taxpayer_bytes,
        "Agent / Taxpayer Evidence Packet",
    )
    resolved_case_info = infer_case_info(cad_packet, taxpayer_packet, request.case_info)
    summary = analyze_arb_evidence(cad_packet, taxpayer_packet, resolved_case_info)
    return {
        "case_info": to_jsonable(resolved_case_info.model_dump()),
        "cad_packet": to_jsonable(cad_packet.model_dump()),
        "taxpayer_packet": to_jsonable(taxpayer_packet.model_dump()),
        "summary": to_jsonable(summary.model_dump()),
        "summary_text": build_summary_text(summary, resolved_case_info),
        "provider_status": provider_status_snapshot(),
    }


@app.post("/api/arb/evidence-packet")
def arb_evidence_packet(request: ARBPacketUpdateRequest) -> dict[str, Any]:
    require_arb_access(request.access_token)
    try:
        cad_bytes = decode_upload_base64(request.cad_packet.file_base64)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid CAD evidence packet payload: {exc}") from exc
    try:
        file_name, packet_bytes = build_updated_evidence_packet(
            cad_pdf_bytes=cad_bytes,
            case_info=request.case_info,
            selected_sections=request.selected_sections,
            rebuttal_argument=request.rebuttal_argument,
            hearing_prep=request.hearing_prep,
            copy_ready_rebuttal=request.copy_ready_rebuttal,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "file_name": file_name,
        "pdf_base64": _encode_bytes(packet_bytes),
    }


@app.post("/api/review/run")
def review_run(request: ReviewRunRequest) -> dict[str, Any]:
    from app.cli import build_cli_summary

    file_bytes = _decode_pdf(request.file_base64)
    validate_review_pdf(file_bytes)
    manual_override = to_jsonable(request.manual_override.model_dump()) if request.manual_override else None
    result = run_pipeline_from_upload(
        request.file_name,
        file_bytes,
        manual_override=manual_override,
        fast_review=bool(request.fast_review),
    )
    payload = {
        "file_name": request.file_name,
        "result": result,
        "summary": build_cli_summary(result=result, source_path=request.file_name),
    }
    if request.include_pdf_pages:
        payload["pdf_pages"] = render_pdf_pages(file_bytes)
    return payload


@app.post("/api/batch/run")
def batch_run_disabled() -> dict[str, Any]:
    raise HTTPException(status_code=410, detail="Batch review is disabled. Process one rendition PDF at a time.")


@app.post("/api/calculate")
def calculate(request: CalculateRequest) -> dict[str, Any]:
    breakdown = _calculate_breakdown(request)
    total_value = round(sum(_to_float(row.get("value")) for row in breakdown), 2)
    return {"total_value": total_value, "breakdown": breakdown}


@app.post("/api/review/lock")
def review_lock(request: LockReviewRequest, http_request: Request = None) -> dict[str, Any]:
    decision_code = str(request.decision or "accepted").strip().lower()
    final_value = request.final_value
    if final_value is None and is_zero_value_decision(decision_code):
        final_value = 0.0
    if final_value is None or not math.isfinite(final_value) or final_value<0:
        raise HTTPException(status_code=400, detail="Enter a finite, non-negative final value before locking.")
    if not request.appraiser_initials.strip():
        raise HTTPException(status_code=400, detail="Enter appraiser initials before locking.")
    if not request.account_number.strip():
        raise HTTPException(status_code=400, detail="Enter the appraisal district account / P# before locking.")
    district=getattr(getattr(http_request,'state',None),'bpp_district',None)
    if district is None and request.access_token:
        try:district=get_authenticated_district_context(request.access_token)
        except HTTPException:pass
    record = build_final_review_record(
        file_name=request.file_name,
        result=request.result,
        final_value=final_value,
        final_source=request.final_source,
        appraiser_notes=request.appraiser_notes,
        appraiser_initials=request.appraiser_initials.strip().upper(),
        account_number=request.account_number.strip().upper(),
        decision=decision_code,
        district_context={key:getattr(district,key,None) for key in ("district_id","district_slug","district_name","email","user_id","role")} if district else request.district_context,
    )
    record["saved_calculators"] = request.saved_calculators
    record["calculated_total_value"] = calculate_combined_total(request.saved_calculators)

    persisted = False
    persistence_warning=None
    if district:
        try:
            persist_locked_review(
                district_id=district.district_id,
                file_name=request.file_name,
                result=request.result,
                account_number=record["account_number"],
                final_value=final_value,
                pipeline_confidence=record.get("pipeline_confidence"),
                created_by=district.user_id,
            )
            persisted = True
        except (HTTPException,RenditionPersistenceError, ComptrollerServiceError) as exc:
            # Persistence failure must never block the appraiser from locking
            # a review -- but must not vanish silently either.
            persistence_warning="The value is locked for PDF download, but the district review record could not be saved. Retry Lock Final Value to save it."
            print(f"[review/lock] persistence failed: {type(exc).__name__}", file=sys.stderr)

    return {
        "final_record": to_jsonable(record),
        "decision_label": get_decision_label(record.get("decision")),
        "persisted": persisted,
        "persistence_warning":persistence_warning,
    }


@app.post("/api/review/save")
def review_save(request: SaveReviewRequest) -> Response:
    file_bytes = _decode_pdf(request.file_base64)
    try:
        stamped_pdf_bytes = stamp_reviewed_pdf_bytes(
            file_name=request.file_name,
            file_bytes=file_bytes,
            final_record=request.final_record,
        )
        account_number = str(request.final_record.get("account_number") or "").strip()
        stamped_pdf_name = f"{safe_stem(account_number or request.file_name)}.pdf"
        return Response(
            content=stamped_pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{stamped_pdf_name}"'},
        )
    finally:
        del file_bytes
        gc.collect()


@app.get("/api/review-queue")
def review_queue_disabled() -> dict[str, Any]:
    raise HTTPException(status_code=410, detail="Review queue is disabled.")


# --- Texas Comptroller sales-tax permit closure monitoring -----------------
#
# Read-only observability + a review-queue workflow status endpoint for the
# feature implemented in app/comptroller/. Gated the same way as CAD
# onboarding (require_district_admin): the caller must be an admin of the
# district that owns the permit data being viewed/updated. These endpoints
# never write appraisal/account/BPP/exemption data -- see
# app.comptroller.admin.update_review_workflow.


@app.post("/api/admin/comptroller/status")
def comptroller_status(request: ComptrollerStatusRequest) -> dict[str, Any]:
    require_district_admin(request.access_token)
    try:
        return to_jsonable(comptroller_admin.get_sync_status_summary())
    except (ComptrollerServiceError, ValueError) as exc:
        # ValueError surfaces a misconfigured COMPTROLLER_MONITORED_COUNTIES
        # (see app.comptroller.counties.get_monitored_counties) as a clean
        # 500 with an actionable message, instead of an unhandled 500.
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/admin/comptroller/review-queue")
def comptroller_review_queue(request: ComptrollerReviewQueueRequest) -> dict[str, Any]:
    district = require_district_admin(request.access_token)
    try:
        reviews = comptroller_admin.list_reviews(
            district.district_id,
            review_month=request.review_month,
            workflow_status=request.workflow_status,
        )
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"reviews": to_jsonable(reviews)}


@app.post("/api/admin/comptroller/review-queue/update")
def comptroller_review_queue_update(request: ComptrollerReviewUpdateRequest) -> dict[str, Any]:
    district = require_district_admin(request.access_token)
    try:
        existing = comptroller_admin.get_review_by_id(request.review_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Review item was not found.")
        if existing.get("district_id") != district.district_id:
            raise HTTPException(status_code=403, detail="Cannot manage review items for another district.")
        user = get_supabase_user(request.access_token)
        updated = comptroller_admin.update_review_workflow(
            request.review_id,
            workflow_status=request.workflow_status,
            reviewer_notes=request.reviewer_notes,
            reviewed_by=str(user.get("id") or "").strip() or None,
        )
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"review": to_jsonable(updated)}


@app.post("/api/admin/comptroller/review-queue/export")
def comptroller_review_queue_export(request: ComptrollerReviewExportRequest) -> Response:
    district = require_district_admin(request.access_token)
    try:
        reviews = comptroller_admin.list_all_reviews_for_month(
            request.review_month,
            district_id=district.district_id,
        )
        workbook_bytes = comptroller_export.build_review_queue_workbook(
            reviews,
            month_label=request.review_month,
        )
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    filename = f"comptroller-closures-{request.review_month}.xlsx"
    return Response(
        content=workbook_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# --- BPP Intelligence Queue --------------------------------------------------
#
# Unified read/action surface over app.comptroller.intelligence, which merges
# the new bpp_intelligence_items table (New Business Detection today) with
# the existing comptroller_closure_reviews table (sales-tax closures,
# untouched). Available to members with BPP workspace access in their own district.
# investigate/resolve/dismiss only ever write this queue's own status/
# resolution/notes/reviewer fields -- never property value, appraisal
# status, ownership, account status, BPP records, or exemption data.


class ReturnedMailUploadRequest(BaseModel):
    access_token: str
    relative_path: str = Field(min_length=1,max_length=1000)
    file_base64: str = Field(min_length=1,max_length=16777220)

class ReturnedMailDocumentRequest(BaseModel):
    access_token: str
    document_id: UUID

class ReturnedMailReviewRequest(ReturnedMailDocumentRequest):
    version: int = Field(ge=0)
    review_status: Literal['REVIEWED','DISMISSED']
    return_reason: str = Field(max_length=50)
    return_date: date | None = None
    forwarding_address: str = Field(default='',max_length=1000)
    review_notes: str = Field(default='',max_length=4000)

class ReturnedMailWorkerRequest(BaseModel):
    district_id: UUID

@app.post('/api/internal/returned-mail/research',status_code=202)
def returned_mail_retry_worker(request: ReturnedMailWorkerRequest, http_request: Request, background_tasks: BackgroundTasks):
    import hmac
    from app import returned_mail
    from app.returned_mail_research import process_retry_safely
    _,key=returned_mail.get_supabase_config()
    supplied=http_request.headers.get('authorization','')
    if not hmac.compare_digest(supplied.encode(),('Bearer '+key).encode()):
        raise HTTPException(403,'Service authentication required.')
    background_tasks.add_task(process_retry_safely,str(request.district_id))
    return {'accepted':True}

@app.post('/api/admin/intelligence/returned-mail/import')
def returned_mail_import(request: ReturnedMailUploadRequest, background_tasks: BackgroundTasks):
    from app import returned_mail
    context=require_bpp_access(request.access_token)
    try:
        saved = returned_mail.import_scan(context,request.relative_path,request.file_base64)
        if saved.get("document_id"):
            from app.returned_mail_research import process_safely
            background_tasks.add_task(process_safely,context.district_id,saved["document_id"])
        return saved
    except returned_mail.MailImportError as exc:
        raise HTTPException(400,str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502,'The scan could not be saved. Retry the file; duplicates are detected automatically.') from exc

class ReturnedMailListRequest(IntelligenceItemRequest):
    offset: int = Field(default=0,ge=0,le=100000)

@app.post('/api/admin/intelligence/returned-mail/list')
def returned_mail_list(request: ReturnedMailListRequest):
    from app import returned_mail
    context=require_bpp_access(request.access_token)
    item=_require_own_district_item(context,request.source_table,request.item_id)
    if not item.matched_account_number:return {'documents':[],'reasons':returned_mail.REASONS}
    try:return {**returned_mail.documents(context,item.matched_account_number,request.offset),'reasons':returned_mail.REASONS}
    except ComptrollerServiceError as exc:raise HTTPException(502,'Returned-mail evidence could not be loaded.') from exc

@app.post('/api/admin/intelligence/returned-mail/research')
def returned_mail_research_status(request: ReturnedMailDocumentRequest):
    from app import returned_mail
    context=require_bpp_access(request.access_token)
    try:
        _require_returned_mail_evidence(context,request.document_id)
        rows=returned_mail.request('GET','returned_mail_research',params={
            'select':'document_id,status,attempts,finished_at,result,error','document_id':'eq.'+str(request.document_id),
            'district_id':'eq.'+context.district_id,'limit':1})
        return {'research':rows[0] if rows else None}
    except returned_mail.MailImportError as exc:raise HTTPException(404,str(exc)) from exc
    except ComptrollerServiceError as exc:raise HTTPException(502,'Mailing research could not be loaded.') from exc

@app.post('/api/admin/intelligence/returned-mail/detail')
def returned_mail_detail(request: ReturnedMailDocumentRequest):
    from app import returned_mail
    context=require_bpp_access(request.access_token)
    try:
        doc=_require_returned_mail_evidence(context,request.document_id)
        return {"document":{k:v for k,v in doc.items() if k not in ('storage_path','sha256','district_id')}}
    except returned_mail.MailImportError as exc:raise HTTPException(404,str(exc)) from exc

@app.post('/api/admin/intelligence/returned-mail/download')
def returned_mail_download(request: ReturnedMailDocumentRequest):
    from app import returned_mail
    context=require_bpp_access(request.access_token)
    try:
        doc=_require_returned_mail_evidence(context,request.document_id)
        data=returned_mail.storage('GET',doc['storage_path']).content
        suffix={'application/pdf':'pdf','image/jpeg':'jpg','image/png':'png'}[doc['content_type']]
        return Response(data,media_type=doc['content_type'],headers={'Cache-Control':'no-store',
            'Content-Disposition':f'attachment; filename="returned-mail-{doc["account_number"]}.{suffix}"'})
    except returned_mail.MailImportError as exc:raise HTTPException(404,str(exc)) from exc
    except HTTPException:raise
    except Exception as exc:raise HTTPException(502,'The original returned-mail scan could not be downloaded.') from exc

@app.post('/api/admin/intelligence/returned-mail/review')
def returned_mail_review(request: ReturnedMailReviewRequest):
    from app import returned_mail
    context=require_bpp_access(request.access_token)
    try:doc=returned_mail.document(context,request.document_id)
    except returned_mail.MailImportError as exc:raise HTTPException(404,str(exc)) from exc
    item=_require_own_district_item(context,'bpp_intelligence_items',doc['intelligence_item_id'])
    _claim_bpp_work(context,item)
    if request.return_reason not in returned_mail.REASONS:raise HTTPException(400,'Choose a return reason.')
    if request.return_date and request.return_date>datetime.now(timezone.utc).astimezone(ZoneInfo('America/Chicago')).date():
        raise HTTPException(400,'Return date cannot be in the future.')
    try:
        saved=returned_mail.request('POST','rpc/returned_mail_review',payload={'p_district_id':context.district_id,
            'p_actor_id':context.user_id,'p_document_id':str(request.document_id),'p_version':request.version,
            'p_review':{'review_status':request.review_status,'return_reason':request.return_reason,
                'return_date':request.return_date.isoformat() if request.return_date else None,
                'forwarding_address':request.forwarding_address,'review_notes':request.review_notes}})
        return {'document':saved}
    except ComptrollerServiceError as exc:
        raise HTTPException(409,'The review could not be saved. Reload the scans and check your account reservation before retrying.') from exc


class AssignmentConfigureRequest(SessionRequest):
    enabled: bool

class AssignmentReassignRequest(IntelligenceItemRequest):
    appraiser_id: UUID

@app.post('/api/admin/intelligence/assignments/status')
def intelligence_assignment_status(request: SessionRequest):
    district=require_bpp_access(request.access_token)
    try:return bpp_assignments.status(district)
    except (ComptrollerServiceError,requests.RequestException) as exc:raise HTTPException(503,'Workload totals could not be loaded. Existing assignments remain saved.') from exc

@app.post('/api/admin/intelligence/assignments/configure')
def intelligence_assignment_configure(request: AssignmentConfigureRequest):
    district=require_district_admin(request.access_token)
    require_access(district,'bpp')
    try:return bpp_assignments.configure(district,request.enabled)
    except (ComptrollerServiceError,ValueError) as exc:raise HTTPException(409,'Automatic assignment could not be configured. Check that current BPP users are available.') from exc

@app.post('/api/admin/intelligence/assignments/reassign')
def intelligence_assignment_reassign(request: AssignmentReassignRequest):
    district=require_district_admin(request.access_token)
    require_access(district,'bpp')
    item=_require_own_district_item(district,request.source_table,request.item_id)
    try:return {'updated_items':bpp_assignments.reassign(district,item,str(request.appraiser_id))}
    except (ComptrollerServiceError,ValueError) as exc:raise HTTPException(409,'Reassignment failed. Started or reserved work must be finished or released first; select a current BPP appraiser.') from exc


@app.post("/api/admin/intelligence/summary")
def intelligence_summary(request: ComptrollerStatusRequest) -> dict[str, Any]:
    district = require_bpp_access(request.access_token)
    try:
        summary = comptroller_intelligence.get_queue_summary(district.district_id, **({"assigned_to":_bpp_assignee(district)} if district.role!="admin" else {}))
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return to_jsonable(summary)


@app.post('/api/admin/intelligence/new-accounts')
def new_accounts_dashboard(request: IntelligenceQueueRequest):
    from app.comptroller import new_accounts_dashboard as dashboard
    district=require_bpp_access(request.access_token)
    try:return to_jsonable(dashboard.load(district,request.assigned_to))
    except (ComptrollerServiceError,requests.RequestException) as exc:raise HTTPException(503,'New Accounts could not load. Please refresh.') from exc


@app.post("/api/admin/intelligence/queue")
def intelligence_queue(request: IntelligenceQueueRequest) -> dict[str, Any]:
    district = require_bpp_access(request.access_token)
    try:
        items = comptroller_intelligence.list_intelligence_queue(
            district.district_id,
            signal_type=request.signal_type,
            status=request.status,
            confidence=request.confidence,
            city=request.city,
            **{key:value for key,value in {"filing_from":request.filing_from.isoformat() if request.filing_from else None,"filing_to":request.filing_to.isoformat() if request.filing_to else None,"filing_type":request.filing_type,"assigned_to":_bpp_assignee(district,request.assigned_to)}.items() if value},
        )
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    summary={"new":sum(i.status=="NEW" for i in items),"high_priority":sum(i.priority=="HIGH" and i.status in ("NEW","IN_REVIEW") for i in items),"needs_review":sum(i.status=="IN_REVIEW" for i in items),"resolved":sum(i.status in ("RESOLVED","DISMISSED") for i in items)}
    counts={"active":sum(i.status not in ("RESOLVED","DISMISSED") for i in items),"resolved":summary['resolved']}
    items=comptroller_intelligence.queue_folder(items,request.folder)
    labels=comptroller_intelligence.reviewer_labels(district.district_id,items)
    rows=[{**asdict(item),'reviewer_label':labels.get(item.reviewed_by),'assigned_to':item.raw.get('assigned_to'),'assignee_label':labels.get(item.raw.get('assigned_to'))} for item in items]
    response = {"items": to_jsonable(bpp_work_claims.attach(rows,district)),"summary":summary,"folder_counts":counts}
    if request.signal_type == "mailing_address_change":
        from app.comptroller.mailing_comparisons import latest_run
        try:
            response["mailing_run"] = latest_run(district.district_id)
        except ComptrollerServiceError:
            response["mailing_run_error"] = "Mailing scan status could not be loaded."
    return response


def _bpp_assignee(district, requested=None):
    from app.bpp_visibility import assignment_filter, AssignmentAccessError
    try:return assignment_filter(district,requested)
    except AssignmentAccessError as exc:raise HTTPException(403,str(exc)) from exc


def _require_returned_mail_evidence(district, document_id):
    from app import returned_mail,bpp_visibility
    doc=returned_mail.document(district,document_id)
    if not bpp_visibility.account_evidence_allowed(district,doc['account_number'],doc.get('intelligence_item_id')):
        raise HTTPException(403,'This account is not assigned to you.')
    return doc


def _require_own_district_item(district, source_table: str, item_id: str) -> comptroller_intelligence.UnifiedIntelligenceItem:
    item = comptroller_intelligence.get_intelligence_item(source_table, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Intelligence item was not found.")
    if item.district_id != district.district_id:
        raise HTTPException(status_code=403, detail="Cannot manage intelligence items for another district.")
    from app.bpp_visibility import can_view_item
    if not can_view_item(district,item):
        raise HTTPException(403,'This work is not assigned to you. Ask an admin to reassign it.')
    return item


def _claim_bpp_work(district,item):
    if item.status in ("RESOLVED","DISMISSED"):
        raise HTTPException(status_code=409,detail="This review is already complete. Refresh the queue to see the saved outcome.")
    try:
        return bpp_work_claims.claim(district,item)
    except bpp_work_claims.WorkConflict as exc:
        raise HTTPException(status_code=409,detail=str(exc)) from exc
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=503,detail="Work ownership could not be checked. Try again before changing this account.") from exc


def _release_completed_bpp_work(district,item):
    try:
        bpp_work_claims.release(district,item)
        return None
    except (ComptrollerServiceError,bpp_work_claims.WorkConflict):
        return "Review saved, but the work claim could not be released. Release the account again or ask an admin to clear it."


@app.post("/api/admin/intelligence/work-status")
def intelligence_work_status(request: ComptrollerStatusRequest):
    district=require_bpp_access(request.access_token)
    claims=bpp_work_claims.claims(district.district_id)
    if district.role!='admin':
        owned=comptroller_intelligence.list_intelligence_queue(district.district_id,assigned_to=_bpp_assignee(district))
        allowed={bpp_work_claims.work_key(item) for item in owned}
        claims={key:row for key,row in claims.items() if row['work_key'] in allowed}
    return {"claims":{key:bpp_work_claims.view(row,district) for key,row in claims.items()}}


@app.post("/api/admin/intelligence/release")
def intelligence_release(request: IntelligenceItemRequest):
    district=require_bpp_access(request.access_token)
    item=_require_own_district_item(district,request.source_table,request.item_id)
    try:
        bpp_work_claims.release(district,item,admin=True)
    except bpp_work_claims.WorkConflict as exc:
        raise HTTPException(status_code=403,detail=str(exc)) from exc
    activity_analytics.record_activity(district,'review_released',
        'mailing_changes' if item.signal_type=='mailing_address_change' else 'business_intelligence',request.source_table,item.id)
    return {"released":True}


@app.post("/api/admin/intelligence/item")
def intelligence_item_detail(request: IntelligenceItemRequest) -> dict[str, Any]:
    district = require_bpp_access(request.access_token)
    item = _require_own_district_item(district, request.source_table, request.item_id)
    return {"item": to_jsonable(bpp_work_claims.attach([asdict(item)],district)[0])}


def _cad_item_context(request):
    district = require_bpp_access(request.access_token)
    item = _require_own_district_item(district, request.source_table, request.item_id)
    jurisdiction = comptroller_jurisdictions.get_jurisdiction_by_district_id(district.district_id)
    if not jurisdiction:
        raise HTTPException(status_code=404, detail="No CAD jurisdiction is configured for this district.")
    if item.signal_type not in ("new_business", "sales_tax_inactive", "county_clerk_dba"):
        raise HTTPException(status_code=400, detail="CAD account review applies to business and closure items.")
    return district, item, jurisdiction


@app.post("/api/admin/intelligence/cad-candidates")
def intelligence_cad_candidates(request: CadCandidatesRequest):
    _, item, jurisdiction = _cad_item_context(request)
    try:
        return to_jsonable(comptroller_cad_review.candidate_review(jurisdiction, item, account_number=request.account_number, offset=request.offset))
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/admin/intelligence/cad-decision")
def intelligence_cad_decision(request: CadDecisionRequest):
    district, item, jurisdiction = _cad_item_context(request)
    _claim_bpp_work(district,item)
    if request.decision == 'CONFIRMED':
        prop = comptroller_cad_review.get_property_adapter(jurisdiction).get_property_by_id(jurisdiction,request.property_record_id)
        if prop:
            _claim_bpp_work(district,replace(item,matched_account_number=prop.real_account_number))
    user = get_supabase_user(request.access_token)
    try:
        decision = comptroller_cad_review.save_decision(jurisdiction, item, property_record_id=request.property_record_id,
                    decision=request.decision, notes=request.notes, reviewed_by=str(user.get("id") or ""))
        try:
            comptroller_cad_review.refresh_item_match(item)
            warning = None
        except ComptrollerServiceError:
            warning = "Decision saved. Queue evidence could not refresh; refresh the queue or retry later."
        activity_analytics.record_activity(district, 'cad_match_decided', 'business_intelligence', request.source_table, item.id, outcome=request.decision)
        return {"decision": to_jsonable(decision), "warning": warning}
    except comptroller_cad_review.CadReviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc



def _lcad_import_context(token):
    from app.comptroller.lcad_access import can_import
    district=require_bpp_access(token)
    if not can_import(district):raise HTTPException(403,'Only Brooks can run LCAD workbook imports.')
    return district


@app.post('/api/admin/intelligence/lcad-review/{action}')
def lcad_review_workspace(action: Literal['list','assign','status'], request: ComptrollerStatusRequest, background_tasks: BackgroundTasks):
    from app.comptroller import lcad_review
    district=_active_p_context(request.access_token)
    try:
        if action=='list':
            return lcad_review.prepare(district)
        district=_lcad_import_context(request.access_token)
        if action=='status':return {'run':lcad_review.latest_run(district)}
        run,created=lcad_review.start_run(district)
        if created:background_tasks.add_task(lcad_review.assign_run,district,run['id'])
        return {'run':run,'started':created}
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    except (ComptrollerServiceError,requests.RequestException) as exc:
        raise HTTPException(503,'LCAD review data is unavailable. Reload and retry.') from exc


class Lcad1111Request(ComptrollerStatusRequest):
    filename: str | None = None
    file_base64: str | None = None
    source_as_of: date | None = None
    reference_version: UUID | None = None
    upload_digest: str | None = None
    sample: bool = False


@app.post('/api/admin/intelligence/lcad-review-upload/{action}')
def lcad_review_upload_check(request: Lcad1111Request, action: Literal['check','send']='check'):
    from app.comptroller import lcad_review_upload
    district=_lcad_import_context(request.access_token)
    try:
        if not request.file_base64 or len(request.file_base64)>((32*1024*1024+2)//3)*4:
            raise ValueError('Choose an Excel workbook up to 32 MB.')
        try:content=base64.b64decode(request.file_base64,validate=True)
        except (ValueError,base64.binascii.Error) as exc:raise ValueError('The uploaded Excel file could not be read.') from exc
        if action=='send':
            return lcad_review_upload.dispatch(district,content,reference_version=request.reference_version,upload_digest=request.upload_digest,filename=request.filename or 'review.xlsx')
        return lcad_review_upload.check(district,content)
    except ValueError as exc:raise HTTPException(400,str(exc)) from exc
    except (ComptrollerServiceError,requests.RequestException) as exc:
        raise HTTPException(503,'The active reference or parcel data is unavailable. Retry the workbook check.') from exc


@app.post("/api/admin/intelligence/lcad-1111/{action}")
def lcad_1111_workspace(action: Literal['status', 'preview', 'apply', 'check', 'print','send-review'], request: Lcad1111Request):
    from app import active_p_reference
    from app.comptroller import lcad_1111

    district = _lcad_import_context(request.access_token)
    if district.district_id != active_p_reference.LCAD_ID:
        raise HTTPException(403, 'This workspace is available only to LCAD.')
    if action in {'preview', 'apply'}:
        raise HTTPException(410, 'Use Admin → Refresh Active P Accounts — LCAD. The 1111 cards use that same list automatically.')
    try:
        current = active_p_reference.for_1111(district.district_id, include_accounts=action in {'check','print','send-review'})
        reference = {k:v for k,v in current.items() if k!='accounts'} if current else None
        if action == 'status':
            return {'reference':reference, 'can_refresh':False,
                    'refresh_location':'Admin → Refresh Active P Accounts — LCAD'}
        if not current:
            raise ValueError('Refresh active P accounts in Admin before checking a batch.')
        if not request.file_base64 or len(request.file_base64) > ((32 * 1024 * 1024 + 2) // 3) * 4:
            raise ValueError('Choose an Excel file up to 32 MB.')
        try:
            content = base64.b64decode(request.file_base64, validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise ValueError('The uploaded Excel file could not be read.') from exc
        digest = lcad_1111.upload_digest(content)
        if action in {'print','send-review'} and (str(request.reference_version) != current['version'] or digest != request.upload_digest):
            raise HTTPException(409, 'The workbook or active reference changed. Check the batch again before printing or sending reviews.')
        if action=='send-review':
            from app.comptroller import lcad_review_upload
            return lcad_review_upload.dispatch(district,content,reference_version=request.reference_version,
                upload_digest=request.upload_digest,filename=request.filename or '1111 review.xlsx',review_kind='1111')
        results = lcad_1111.check_batch(content, current['accounts'])
        if action == 'check':
            if not active_p_reference.is_current(district.district_id,current['version']):
                raise HTTPException(409, 'The reference changed. Check the batch again before printing or sending reviews.')
            return {'reference':reference, 'upload_digest':digest,
                    'rows':[{k:v for k,v in row.items() if k!='data'} for row in results]}
        ready = [row['data'] for row in results if row['status']==lcad_1111.READY]
        document = lcad_1111.render_cards(ready[:1] if request.sample else ready, sample=request.sample)
        if not active_p_reference.is_current(district.district_id,current['version']):
            raise HTTPException(409, 'The reference changed. Check the batch again before printing or sending reviews.')
        return {'document_base64':base64.b64encode(document).decode('ascii'),
                'count':min(len(ready),1) if request.sample else len(ready)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (ComptrollerServiceError, requests.RequestException) as exc:
        raise HTTPException(503, 'The active P-account reference could not be read. Try again.') from exc


@app.post("/api/admin/intelligence/cad-health")
def intelligence_cad_health(request: ComptrollerStatusRequest):
    district = require_bpp_access(request.access_token)
    jurisdiction = comptroller_jurisdictions.get_jurisdiction_by_district_id(district.district_id)
    if not jurisdiction:
        return {"configured": False}
    try:
        health = comptroller_cad_review.match_health(jurisdiction, comptroller_intelligence.list_intelligence_queue(district.district_id, **({"assigned_to":_bpp_assignee(district)} if district.role!="admin" else {})))
        return {"configured": True, **to_jsonable(health)}
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/admin/intelligence/cad-refresh")
def intelligence_cad_refresh(request: ComptrollerStatusRequest, background_tasks: BackgroundTasks):
    district = require_bpp_access(request.access_token)
    jurisdiction = comptroller_jurisdictions.get_jurisdiction_by_district_id(district.district_id)
    if not jurisdiction:
        raise HTTPException(status_code=404, detail="No CAD jurisdiction is configured.")
    latest = comptroller_cad_review.latest_completed_import(jurisdiction.id)
    if not latest:
        raise HTTPException(status_code=400, detail="Import CAD records before refreshing matches.")
    quality = latest.get("quality_summary") or {}
    started = quality.get("matching_started_at")
    if quality.get("matching_refresh_status") == "PENDING" and started:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(started.replace("Z", "+00:00"))).total_seconds()
        if age < 900:
            return {"matching_refresh_status":"PENDING", "message":"Match refresh is already running."}
    quality = {**quality, "matching_refresh_status":"PENDING", "matching_started_at":datetime.now(timezone.utc).isoformat()}
    comptroller_cad_review._request("PATCH", "property_source_imports", params={"id":f"eq.{latest['id']}", "jurisdiction_id":f"eq.{jurisdiction.id}"}, payload={"quality_summary":quality})
    background_tasks.add_task(comptroller_cad_review.refresh_after_import,jurisdiction,latest['id'],quality)
    return {"matching_refresh_status":"PENDING", "message":"Refreshing open queue matches from CAD data."}


def _cad_import_context(request):
    district = require_bpp_access(request.access_token)
    jurisdiction = comptroller_jurisdictions.get_jurisdiction_by_district_id(district.district_id)
    if not jurisdiction:
        raise HTTPException(status_code=404, detail="No CAD jurisdiction is configured for this district.")
    try:
        file_bytes = base64.b64decode(request.file_base64, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise HTTPException(status_code=400, detail="The uploaded file could not be read.") from exc
    if len(file_bytes) > 32 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Upload a file smaller than 32 MB.")
    # First-time counties can preview/import before linkage is enabled. Only
    # a successful import persists this capability.
    prefixes=jurisdiction.account_type_prefixes
    if request.bpp_only:
        existing=comptroller_cad_review._request('GET','real_property_records',params={'select':'id','jurisdiction_id':f'eq.{jurisdiction.id}','limit':1}) if prefixes.get('export_scope')!='personal' else []
        if existing:
            raise HTTPException(400,'This district already contains a mixed-property import. Keep its existing account-type rules; contact support before changing the export scope.')
        prefixes={'export_scope':'personal'}
    elif prefixes.get("export_scope")=="personal":
        raise HTTPException(400,"This district uses BPP-only exports. Confirm that this file contains only BPP accounts; mixed land/building exports need separate account-type rules.")
    elif not prefixes:
        raise HTTPException(400,'For an export containing only business personal property, select BPP accounts only. Mixed real-property exports need account-type rules configured first.')
    jurisdiction=replace(jurisdiction,account_type_prefixes=prefixes,capabilities={**jurisdiction.capabilities,'real_property_linkage':True})
    return jurisdiction, file_bytes


# Active P refresh is deliberately separate from the CAD matching importer.
class ActivePApplyRequest(SessionRequest):
    batch_id: UUID


class ActivePReadRequest(SessionRequest):
    offset: int = Field(default=0, ge=0)


def _active_p_context(token, *, admin=False):
    from app.active_p_reference import LCAD_ID
    district = require_district_admin(token) if admin else require_bpp_access(token)
    if district.district_id != LCAD_ID:
        raise HTTPException(403, 'Active P Accounts is available only to authorized LCAD users.')
    return district


@app.post('/api/admin/intelligence/active-p-preview')
def active_p_preview(request: CadImportRequest):
    from app import active_p_reference as reference
    district = _active_p_context(request.access_token, admin=True)
    try:
        data = base64.b64decode(request.file_base64, validate=True)
        if len(data) > 32 * 1024 * 1024:
            raise ValueError('Upload a file smaller than 32 MB.')
        return reference.preview(district, data, request.filename)
    except (ValueError, comptroller_property_import.PropertyImportError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post('/api/admin/intelligence/active-p-apply')
def active_p_apply(request: ActivePApplyRequest):
    from app import active_p_reference as reference
    district = _active_p_context(request.access_token, admin=True)
    try:
        return reference.activate(district, str(request.batch_id))
    except ComptrollerServiceError as exc:
        raise HTTPException(409, 'Refresh could not be confirmed. Reload the current list status; preview again if another admin refreshed it.') from exc


@app.post('/api/admin/intelligence/active-p-current')
def active_p_current(request: ActivePReadRequest):
    from app import active_p_reference as reference
    district = _active_p_context(request.access_token)
    active = reference.current(district.district_id)
    if not active:
        return {'current':None, 'accounts':[]}
    rows = reference._request('GET','active_p_reference_accounts',params={
        'district_id':f'eq.{district.district_id}', 'batch_id':f'eq.{active["id"]}',
        'select':'account_number,rows', 'order':'account_number', 'offset':request.offset, 'limit':100})
    return {'current':active, 'accounts':rows, 'offset':request.offset, 'has_more':len(rows)==100}


@app.post("/api/admin/intelligence/cad-import-preview")
def intelligence_cad_import_preview(request: CadImportRequest):
    jurisdiction, file_bytes = _cad_import_context(request)
    try:
        preview = comptroller_property_import.preview_property_file(jurisdiction, file_bytes, request.filename, mapping=request.mapping)
        return {"columns": preview["columns"], "sample_rows":preview["sample_rows"], "fields": preview["fields"], "mapping": preview["mapping"], "result": to_jsonable(asdict(preview["result"])) if preview["result"] else None, "validation_error": preview["validation_error"]}
    except (comptroller_property_import.PropertyImportError, ValueError, UnicodeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/admin/intelligence/cad-import")
def intelligence_cad_import(request: CadImportRequest, background_tasks: BackgroundTasks):
    jurisdiction, file_bytes = _cad_import_context(request)
    try:
        as_of = date.fromisoformat(request.source_as_of_date or "")
        if as_of > datetime.now(timezone.utc).date():
            raise ValueError("future date")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Enter the CAD export's actual as-of date, today or earlier.") from exc
    if request.mapping is None:
        raise HTTPException(status_code=400, detail="Preview the export and confirm the field mapping first.")
    try:
        preview = comptroller_property_import.preview_property_file(jurisdiction, file_bytes, request.filename, mapping=request.mapping)
        if preview['validation_error']:
            raise comptroller_property_import.PropertyImportError(preview['validation_error'])
        configured = replace(jurisdiction, property_field_mapping=request.mapping)
        result = comptroller_property_import.import_property_csv(configured, preview['csv_text'], source_as_of_date=as_of.isoformat(), notes=f"BPP upload: {Path(request.filename).name}")
        # Keep this district's mappings for the next export; never another district's.
        url, key = comptroller_property_import.get_supabase_config()
        comptroller_property_import._request_json("PATCH", f"{url}/rest/v1/jurisdictions", comptroller_property_import.postgrest_headers(key),
                     params={"id": f"eq.{jurisdiction.id}"}, json_payload={"property_field_mapping": request.mapping,"account_type_prefixes":configured.account_type_prefixes,"capabilities":configured.capabilities})
        quality = {**result.quality_summary, "matching_refresh_status": "PENDING", "matching_started_at":datetime.now(timezone.utc).isoformat()}
        comptroller_cad_review._request("PATCH", "property_source_imports", params={"id": f"eq.{result.import_id}", "jurisdiction_id": f"eq.{jurisdiction.id}"}, payload={"quality_summary": quality})
        background_tasks.add_task(comptroller_cad_review.refresh_after_import, configured, result.import_id, quality)
        return {"result": to_jsonable(asdict(result)), "matching_refresh_status": "PENDING"}
    except (comptroller_property_import.PropertyImportError, ValueError, UnicodeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/admin/intelligence/reopen")
def intelligence_reopen(request: IntelligenceItemRequest):
    district=require_bpp_access(request.access_token)
    original=_require_own_district_item(district,request.source_table,request.item_id)
    active=bpp_work_claims.claims(district.district_id)
    if active.get(bpp_work_claims.work_key(original)) or active.get(f'item:{original.source_table}:{original.id}'):
        raise HTTPException(409,'This account has an active review reservation. Release it before reopening.')
    try:item=comptroller_intelligence.reopen_item(original,district.email)
    except comptroller_intelligence.IntelligenceQueueError as exc:raise HTTPException(409,str(exc)) from exc
    activity_analytics.record_activity(district,'review_reopened','mailing_changes' if item.signal_type=='mailing_address_change' else 'business_intelligence',request.source_table,item.id,outcome=original.resolution)
    return {'item':to_jsonable(asdict(item))}


@app.post("/api/admin/intelligence/investigate")
def intelligence_investigate(request: IntelligenceInvestigateRequest) -> dict[str, Any]:
    district = require_bpp_access(request.access_token)
    original = _require_own_district_item(district, request.source_table, request.item_id)
    _claim_bpp_work(district,original)
    user = get_supabase_user(request.access_token)
    try:
        item = comptroller_intelligence.investigate_item(
            request.source_table, request.item_id, assigned_to=str(user.get("id") or "").strip() or None,
        )
    except comptroller_intelligence.IntelligenceQueueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    activity_analytics.record_activity(district, 'review_started',
        'mailing_changes' if item.signal_type == 'mailing_address_change' else 'business_intelligence',
        request.source_table, item.id, outcome=item.resolution)
    return {"item": to_jsonable(bpp_work_claims.attach([asdict(item)],district)[0])}


@app.post("/api/admin/intelligence/resolve")
def intelligence_resolve(request: IntelligenceResolveRequest) -> dict[str, Any]:
    district = require_bpp_access(request.access_token)
    original = _require_own_district_item(district, request.source_table, request.item_id)
    if request.resolution=='NEW_ACCOUNT_NEEDED':
        from app.comptroller.account_card_form import require_appraiser_completion
        try:require_appraiser_completion(original)
        except comptroller_new_account_enrichment.NewAccountEnrichmentError as exc:raise HTTPException(400,str(exc)) from exc
    if original.signal_type=="county_clerk_dba" and request.resolution in ("BUSINESS_CLOSED","NEW_ACCOUNT_NEEDED") and len((request.resolution_notes or '').strip())<20:
        raise HTTPException(400,'Record independently verified evidence in the notes. A DBA filing or abandonment alone does not prove opening or closure.')
    _claim_bpp_work(district,original)
    user = get_supabase_user(request.access_token)
    try:
        if original.raw.get('source') == 'returned_mail_scan':
            from app import returned_mail
            try:
                row=returned_mail.request('POST','rpc/returned_mail_resolve',payload={'p_district_id':district.district_id,
                    'p_actor_id':district.user_id,'p_item_id':original.id,'p_resolution':request.resolution,
                    'p_notes':comptroller_intelligence.retain_review_history(original,request.resolution_notes)})
                item=comptroller_intelligence._from_intelligence_row(row)
            except ComptrollerServiceError as exc:
                raise HTTPException(409,'Review each pending scan, then retry completion. A new scan or another session may have changed this account.') from exc
        else:
            item = comptroller_intelligence.resolve_item(
                request.source_table,
                request.item_id,
                resolution=request.resolution,
                resolution_notes=comptroller_intelligence.retain_review_history(original,request.resolution_notes),
                reviewed_by=str(user.get("id") or "").strip() or None,
            )
    except comptroller_intelligence.IntelligenceQueueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    warning = _release_completed_bpp_work(district,original)
    activity_analytics.record_activity(district, 'review_completed',
        'mailing_changes' if item.signal_type == 'mailing_address_change' else 'business_intelligence',
        request.source_table, item.id, outcome=item.resolution)
    return {"item": to_jsonable(asdict(item)),"warning":warning}


@app.post("/api/admin/intelligence/account-card")
def intelligence_account_card(request: IntelligenceItemRequest) -> dict[str, Any]:
    """New Account Enrichment: bundles the intelligence item's evidence
    (business identity, Property Enrichment result, appraiser assignment)
    into one staff-facing summary for manually creating the account in the
    CAD's real system. Read-only against RenditionPilot's own data; the one
    write is an audit marker (account_card_generated_at) on the item
    itself -- never a new account, never official CAD data."""

    district = require_bpp_access(request.access_token)
    item = _require_own_district_item(district, request.source_table, request.item_id)
    if not item.jurisdiction_id:
        raise HTTPException(status_code=404, detail="No jurisdiction is configured for this item.")
    try:
        jurisdiction = comptroller_jurisdictions.get_jurisdiction(item.jurisdiction_id)
    except comptroller_jurisdictions.JurisdictionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        card = comptroller_new_account_enrichment.generate_account_card(item, jurisdiction)
    except comptroller_new_account_enrichment.NewAccountEnrichmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    activity_analytics.record_activity(district, 'account_summary_generated', 'business_intelligence', request.source_table, item.id)
    summary=comptroller_new_account_enrichment.account_card_to_dict(card)
    from app.comptroller.account_card_form import form
    evidence=item.raw.get('evidence') or {}
    summary['personal_property_accounts']=sorted(set(summary.get('personal_property_accounts',[]))|set(evidence.get('candidate_p_accounts') or []))
    summary['exceptions']=list(dict.fromkeys(summary.get('exceptions',[])+(evidence.get('warnings') or [])))
    # Duplicate checks belong to ingestion. Fetching all 19k P accounts for each
    # card caused 20+ sequential database calls and added no new appraisal facts.
    return {"card":to_jsonable({**summary,**form(item,jurisdiction,summary)})}


def _card_pdf_response(cards,filename):
    from app.comptroller.account_card_pdf import render_many
    return {'pdf_base64':base64.b64encode(render_many(cards)).decode('ascii'),'filename':filename}


@app.post('/api/admin/intelligence/account-card/pdf')
def intelligence_account_card_pdf(request: AccountCardPdfRequest):
    from app.comptroller.account_card_form import eligible,validate,NewAccountEnrichmentError
    district=require_bpp_access(request.access_token)
    item=_require_own_district_item(district,request.source_table,request.item_id)
    if district.district_slug!='lubbock-cad' or not eligible(item):raise HTTPException(400,'The LCAD card template is available only for LCAD new-account reviews.')
    if request.version!=item.raw.get('account_card_version',0):raise HTTPException(409,'Card changed. Reload the saved card before printing.')
    data=request.data if request.data is not None else item.raw.get('account_card_draft')
    if data is None:raise HTTPException(400,'Save the card before printing.')
    try:clean=validate(data if request.data is not None else {k:v for k,v in data.items() if k!='additional_permit_date'})
    except NewAccountEnrichmentError as exc:raise HTTPException(400,str(exc)) from exc
    return _card_pdf_response([(clean,request.data is not None)],'LCAD-new-account-card.pdf')


@app.post('/api/admin/intelligence/account-cards/pdf')
def completed_account_cards_pdf(request: AccountCardsPdfRequest):
    district=require_bpp_access(request.access_token)
    if district.district_slug!='lubbock-cad':raise HTTPException(400,'LCAD cards only.')
    requested={}
    try:
        for card in request.cards:
            identifier=str(card.id);version=card.version
            if version<1 or identifier in requested:raise ValueError()
            requested[identifier]=version
    except (ValueError,TypeError,KeyError):raise HTTPException(400,'Select saved card versions.')
    rows={}
    try:
        ids=list(requested)
        for start in range(0,len(ids),100):
            result=comptroller_cad_review._request('GET','bpp_intelligence_items',params={
                'district_id':f'eq.{district.district_id}','id':'in.('+','.join(ids[start:start+100])+')',
                'status':'eq.RESOLVED','select':'id,reviewed_by,account_card_draft,account_card_version',
                **({'reviewed_by':f'eq.{district.user_id}'} if district.role!='admin' else {}),'limit':100})
            rows.update({r['id']:r for r in result})
    except ComptrollerServiceError as exc:raise HTTPException(503,'Saved cards are unavailable. Retry.') from exc
    if set(rows)!=set(requested) or any(not rows[i].get('account_card_draft') or rows[i].get('account_card_version')!=v for i,v in requested.items()):
        raise HTTPException(409,'Some cards changed or are unavailable to you. Reload completed cards.')
    return _card_pdf_response([(rows[i]['account_card_draft'],False) for i in requested],'LCAD-completed-account-cards.pdf')


@app.post("/api/admin/intelligence/account-cards/completed")
def completed_account_cards(request: CompletedCardsRequest) -> dict[str, Any]:
    district = require_bpp_access(request.access_token)
    if not district.user_id:raise HTTPException(403,'A signed-in appraiser is required.')
    from app.comptroller.account_card_form import SECTIONS, validate, total, review_duplicate_checked
    is_admin=district.role=='admin'
    if not is_admin and request.appraiser_id and str(request.appraiser_id)!=str(district.user_id):
        raise HTTPException(403,'Appraisers can only view their own completed cards.')
    appraisers=[]
    try:
        if is_admin or request.print_status!='all':
            result=comptroller_cad_review._request('POST','rpc/bpp_completed_account_cards',payload={
                'p_district_id':district.district_id,'p_reviewer':str(request.appraiser_id) if is_admin and request.appraiser_id else (None if is_admin else district.user_id),
                'p_print_status':request.print_status,'p_offset':request.offset})
            rows=result['rows'];appraisers=result.get('appraisers',[]) if is_admin else []
        else:
            rows=comptroller_cad_review._request('GET','bpp_intelligence_items',params={
            'select':'id,business_name,reviewed_at,evidence,account_card_draft,account_card_saved_at,account_card_version,bpp_account_card_prints(version,printed_at,printed_by)',
            'district_id':f'eq.{district.district_id}','reviewed_by':f'eq.{district.user_id}',
            'status':'eq.RESOLVED','account_card_draft':'not.is.null',
            'order':'reviewed_at.desc,id.desc','limit':'101','offset':str(request.offset)})
    except ComptrollerServiceError as exc:
        raise HTTPException(503,'Completed account cards are unavailable. Please retry.') from exc
    cards=[]
    for row in rows[:100]:
        data=validate({k:v for k,v in row['account_card_draft'].items() if k!='additional_permit_date'})
        cards.append({'id':row['id'],'business_name':data.get('business_name') or row.get('business_name'),
            'completed_at':row.get('reviewed_at'),'district_name':district.district_name,'appraiser_id':row.get('reviewed_by'),
            'profile':'lcad' if district.district_slug=='lubbock-cad' else 'county',
            'appraiser_label':next((a['label'] for a in appraisers if a['id']==row.get('reviewed_by')),None),
            'saved_at':row.get('account_card_saved_at'),'version':row.get('account_card_version'),
            'printed_at':row.get('printed_at') or next((p['printed_at'] for p in row.get('bpp_account_card_prints',[]) if p['version']==row.get('account_card_version')),None),
            'data':data,'total_value':total(data),'review_duplicate_checked':review_duplicate_checked(row.get('evidence')),
            'sections':[{'title':title,'fields':[{'name':n,'label':label,'type':kind} for n,label,kind in fields]} for title,fields in SECTIONS]})
    return {'cards':cards,'next_offset':request.offset+100 if len(rows)>100 else None,'appraisers':appraisers,'district_wide':is_admin}


@app.post("/api/admin/intelligence/account-cards/confirm-printed")
def confirm_printed_account_cards(request: ConfirmPrintedCardsRequest) -> dict[str, Any]:
    district=require_bpp_access(request.access_token)
    if not district.user_id:raise HTTPException(403,'A signed-in appraiser is required.')
    try:
        rows=comptroller_cad_review._request('POST','rpc/bpp_confirm_account_card_prints',payload={
            'p_district_id':district.district_id,'p_actor_id':district.user_id,
            'p_cards':[{'id':str(c.id),'version':c.version} for c in request.cards]})
    except ComptrollerServiceError as exc:
        if 'PRINT_CARD_CONFLICT' in str(exc):raise HTTPException(409,'A card is incomplete, belongs to another appraiser, or has changed. Reload your completed cards.') from exc
        raise HTTPException(503,'Print status could not be saved. Please retry confirmation.') from exc
    return {'prints':rows}


@app.post("/api/admin/intelligence/account-card/save")
def intelligence_account_card_save(request: AccountCardSaveRequest) -> dict[str, Any]:
    district=require_bpp_access(request.access_token)
    item=_require_own_district_item(district,request.source_table,request.item_id)
    from app.comptroller.account_card_form import eligible,validate,total
    if not eligible(item):raise HTTPException(400,'This item is not a new-account lead.')
    try:data=validate(request.data)
    except comptroller_new_account_enrichment.NewAccountEnrichmentError as exc:raise HTTPException(400,str(exc)) from exc
    _claim_bpp_work(district,item)
    try:
        saved=comptroller_cad_review._request('POST','rpc/bpp_save_account_card',payload={'p_item_id':item.id,'p_district_id':district.district_id,'p_actor_id':district.user_id,'p_version':request.version,'p_data':data})
    except ComptrollerServiceError as exc:
        if 'CARD_VERSION_CONFLICT' in str(exc):raise HTTPException(409,'Someone saved a newer card. Reopen the account to load it before editing.') from exc
        if 'CARD_WORK_CONFLICT' in str(exc):raise HTTPException(409,'This account is reserved by another appraiser or is already complete.') from exc
        raise HTTPException(503,'The account card could not be saved. Your changes are still on screen.') from exc
    activity_analytics.record_activity(district,'account_card_saved','business_intelligence',request.source_table,item.id,dedup_key=f"{item.id}:{saved['version']}")
    return {**saved,'total_value':total(data)}


# --- Property Lookup ----------------------------------------------------------
#
# Standalone diagnostic tool over app.comptroller.property_enrichment, so
# staff can validate address-to-property matching independently of New
# Business Detection. Read-only against real_property_records; the one
# write is an advisory property_enrichment_results cache row, never
# official CAD data (see property_enrichment.py's module docstring).


@app.post("/api/admin/property/lookup")
def property_lookup(request: PropertyLookupRequest) -> dict[str, Any]:
    district = require_bpp_access(request.access_token)
    jurisdiction = comptroller_jurisdictions.get_jurisdiction_by_district_id(district.district_id)
    if jurisdiction is None:
        raise HTTPException(status_code=404, detail="No jurisdiction is configured for this district yet.")
    account_number = (request.account_number or "").strip()
    address = (request.address or "").strip()
    if not account_number and not address:
        raise HTTPException(status_code=400, detail="Provide an address or an account number to look up.")

    try:
        if account_number:
            # Exact-key lookup -- one indexed equality query, never loads
            # the jurisdiction's full property table (see the address
            # branch below for why that matters).
            result = comptroller_property_enrichment.lookup_property_by_account_number(jurisdiction, account_number)
        else:
            # Deliberately does NOT pre-fetch adapter.search_properties()
            # (every property in the county) -- run_property_enrichment's
            # default (candidates=None) already does a targeted, indexed
            # address search. Loading the whole table per lookup was a real
            # production bug: against Lubbock's real 234k-row table it took
            # over a minute per request and made the tool look hung.
            outcome = comptroller_property_enrichment.run_property_enrichment(
                jurisdiction,
                subject_type="AD_HOC_LOOKUP",
                subject_id=f"lookup:{address}:{request.zip or ''}",
                input_address=address,
                input_zip=request.zip,
            )
            result = outcome.result
    except comptroller_property_enrichment.PropertyEnrichmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ComptrollerServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    matched = result.matched_property
    return to_jsonable({
        "normalized_address": result.normalized_input.normalized if result.normalized_input else None,
        "candidate_count": result.candidate_count,
        "classification": result.classification,
        "confidence": result.confidence,
        "score": result.score,
        "reasons": result.reasons,
        "signals": result.signals,
        "matched_property": {
            "property_id": matched.source_property_id,
            "real_account_number": matched.real_account_number,
            "situs_address": matched.situs_address_raw,
            "tug": matched.tug,
            "neighborhood": matched.neighborhood,
            "map_id": matched.map_id,
        } if matched else None,
        "alternatives": [
            {"property_id": a.source_property_id, "situs_address": a.situs_address_raw}
            for a in result.alternatives
        ],
    })


@app.post("/api/admin/production-readiness")
def production_readiness(request: ProductionReadinessRequest) -> dict[str, Any]:
    """Admin-only diagnostic (spec item 17/24): which pipeline dependencies
    are satisfied for the requester's own jurisdiction. Never exposes
    another district's data -- jurisdiction is resolved from the caller's
    own verified district, same as Property Lookup."""

    district = require_district_admin(request.access_token)
    jurisdiction = comptroller_jurisdictions.get_jurisdiction_by_district_id(district.district_id)
    if jurisdiction is None:
        raise HTTPException(status_code=404, detail="No jurisdiction is configured for this district yet.")
    result = comptroller_readiness.assess_production_readiness(jurisdiction)
    return to_jsonable({
        "jurisdiction_id": result.jurisdiction_id,
        "jurisdiction_name": result.jurisdiction_name,
        "checks": [{"name": c.name, "status": c.status, "detail": c.detail} for c in result.checks],
    })


@app.post("/api/admin/intelligence/dismiss")
def intelligence_dismiss(request: IntelligenceDismissRequest) -> dict[str, Any]:
    district = require_bpp_access(request.access_token)
    original = _require_own_district_item(district, request.source_table, request.item_id)
    _claim_bpp_work(district,original)
    user = get_supabase_user(request.access_token)
    try:
        item = comptroller_intelligence.dismiss_item(
            request.source_table,
            request.item_id,
            resolution_notes=comptroller_intelligence.retain_review_history(original,request.resolution_notes),
            reviewed_by=str(user.get("id") or "").strip() or None,
        )
    except comptroller_intelligence.IntelligenceQueueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    warning = _release_completed_bpp_work(district,original)
    activity_analytics.record_activity(district, 'review_dismissed',
        'mailing_changes' if item.signal_type == 'mailing_address_change' else 'business_intelligence',
        request.source_table, item.id, outcome=item.resolution)
    return {"item": to_jsonable(asdict(item)),"warning":warning}


@app.get("/commercial")
def commercial_workspace():
    return FileResponse(FRONTEND_DIR / "commercial.html")


class ActivityReportRequest(BaseModel):
    workspace: Literal['all', 'bpp', 'commercial'] = 'all'
    access_token: str
    start: str
    end: str
    export: Literal['team', 'sales'] | None = None


@app.post('/api/admin/activity')
def appraiser_activity_report(request: ActivityReportRequest):
    district = require_district_admin(request.access_token)
    try:
        data = activity_analytics.report(district.district_id, request.start, request.end, workspace=request.workspace)
    except ValueError as exc:
        raise HTTPException(400, 'Enter a valid date range of up to 366 days.') from exc
    except ComptrollerServiceError as exc:
        raise HTTPException(503, 'Activity analytics is unavailable. Please retry later.') from exc
    if request.export:
        return Response(activity_analytics.csv_report(data, sales=request.export == 'sales'),
            media_type='text/csv', headers={'Content-Disposition': f'attachment; filename="rendition-pilot-{request.export}-activity.csv"', 'Cache-Control': 'no-store'})
    from fastapi.responses import JSONResponse
    return JSONResponse(data, headers={'Cache-Control': 'no-store'})


# Outermost middleware: enforce body/rate limits before JSON parsing and add browser headers even on rejected requests.
app.add_middleware(security.SecurityMiddleware, frontend=FRONTEND_DIR)
