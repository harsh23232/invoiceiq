"""Phase 3-5 endpoints: structured extraction, vendor verification and PO matching
(analysis only - see app.api.decisions for the Phase 6-8 decision endpoints).
LOCAL DEVELOPMENT ONLY (no authentication yet)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import PolicyDep, SessionDep
from app.api.errors import AppError, ConflictError, NotFoundError
from app.models import Document, ProcessingRun
from app.schemas.invoice import FieldResult, LineItemResult, StructuredInvoice
from app.services import normalization as nz
from app.services.invoice_analysis import AnalysisConflictError, AnalysisNotFoundError, vendor_from_id
from app.services.structured_extraction import provider_health
from app.services.vendor_verification import VendorVerificationResult, verify_vendor
from app.utils.file_utils import is_uuid

router = APIRouter(prefix="/api", tags=["analysis"])


class StageOut(BaseModel):
    stage: str
    status: str
    message: str | None
    payload: dict | None
    at: datetime
    sequence: int | None = None
    display_name: str | None = None
    duration_ms: int | None = None
    warnings: list = []
    errors: list = []


class StageSummaryOut(BaseModel):
    stage: str
    display_name: str
    description: str
    status: str            # PENDING | RUNNING | COMPLETED | COMPLETED_WITH_WARNINGS | FAILED | SKIPPED | INTERRUPTED
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int | None
    summary: str | None
    warnings: list
    errors: list
    results: dict | None


class AnalysisOut(BaseModel):
    run_id: str
    document_id: str
    status: str
    policy_sha256: str
    started_at: datetime | None
    finished_at: datetime | None
    error_message: str | None
    stages: list[StageOut]
    structured_extraction: dict[str, Any] | None
    vendor_verification: dict[str, Any] | None
    po_matching: dict[str, Any] | None
    outcome_type: str | None = None          # BUSINESS_DECISION | TECHNICAL_FAILURE | INTERRUPTED | ANALYSIS_ONLY | IN_PROGRESS
    decision: dict[str, Any] | None = None   # full explainable decision (Phase 8), only after it was committed
    # --- Phase 9 run metadata ---
    policy_version: str | None = None
    created_at: datetime | None = None
    error_code: str | None = None
    error_stage: str | None = None
    original_filename: str | None = None
    trigger: str | None = None
    current_stage: str | None = None
    decision_value: str | None = None
    primary_reason_code: str | None = None
    ledger_invoice_id: str | None = None
    duration_ms: int | None = None
    extraction_method: str | None = None
    retry_of: str | None = None
    original_run_id: str | None = None
    attempt_number: int | None = None
    review_id: str | None = None
    options: dict[str, Any] | None = None
    stage_summary: list[StageSummaryOut] = []


def _analyzer(request: Request):
    return request.app.state.invoice_analyzer


def _doc(session, document_id):
    if not is_uuid(document_id) or session.get(Document, document_id) is None:
        raise NotFoundError(f"Document '{document_id}' not found")


@router.post("/documents/{document_id}/analyze", response_model=AnalysisOut)
def analyze_document(document_id: str, request: Request, session: SessionDep):
    """Run text extraction (if needed) -> structured extraction -> vendor verification ->
    PO & line matching. A technical failure is returned as status=FAILED, not an HTTP error.
    No approval decision is made and no balances change."""
    _doc(session, document_id)
    try:
        run_id = _analyzer(request).analyze(document_id)
    except AnalysisConflictError as exc:
        raise ConflictError(str(exc)) from exc
    session.expire_all()
    return _analyzer(request).run_view(session, run_id)


@router.get("/documents/{document_id}/analysis", response_model=AnalysisOut)
def latest_analysis(document_id: str, request: Request, session: SessionDep):
    _doc(session, document_id)
    run = session.scalars(select(ProcessingRun).where(ProcessingRun.document_id == document_id)
                          .order_by(ProcessingRun.created_at.desc())).first()
    if run is None:
        raise NotFoundError("This document has not been analysed yet",
                            details={"see": f"/api/documents/{document_id}/analyze"})
    return _analyzer(request).run_view(session, run.run_id)


@router.get("/documents/{document_id}/analysis-runs")
def list_runs(document_id: str, session: SessionDep):
    _doc(session, document_id)
    return [{"run_id": r.run_id, "status": r.status, "started_at": r.started_at, "finished_at": r.finished_at,
             "error_message": r.error_message}
            for r in session.scalars(select(ProcessingRun).where(ProcessingRun.document_id == document_id)
                                     .order_by(ProcessingRun.created_at))]


@router.get("/analysis-runs/{run_id}", response_model=AnalysisOut)
def get_run(run_id: str, request: Request, session: SessionDep):
    try:
        return _analyzer(request).run_view(session, run_id)
    except AnalysisNotFoundError as exc:
        raise NotFoundError(f"Analysis run '{run_id}' not found") from exc


@router.get("/extraction/provider-health")
def llm_health(request: Request):
    """Which extractor would run. Never returns API keys."""
    return provider_health(request.app.state.settings)


# ----------------------------------------------------------------------------- dry-run utilities
class VendorVerifyIn(BaseModel):
    vendor_name: str | None = None
    gstin: str | None = None
    bank_account_number: str | None = None
    bank_ifsc: str | None = None
    buyer_gstin: str | None = None


@router.post("/vendors/verify", response_model=VendorVerificationResult)
def verify_vendor_endpoint(body: VendorVerifyIn, request: Request, session: SessionDep, policy: PolicyDep):
    """Deterministic vendor verification for ad-hoc input (read-only)."""
    return verify_vendor(session, policy, request.app.state.settings, **body.model_dump())


class LineIn(BaseModel):
    description: str
    quantity: str | None = None
    unit_of_measure: str | None = None
    unit_price: str | None = None
    amount: str | None = None
    hsn_sac: str | None = None
    item_code: str | None = None


class POMatchIn(BaseModel):
    vendor_id: str
    po_reference: str | None = None
    invoice_date: str | None = None
    currency: str | None = "INR"
    subtotal: str | None = None
    tax_inclusive: bool | None = False
    line_items: list[LineIn] = Field(default_factory=list)


@router.post("/purchase-orders/match")
def match_po_endpoint(body: POMatchIn, request: Request, session: SessionDep):
    """Dry-run PO + line matching for a known vendor id and simple invoice data (read-only)."""
    vendor = vendor_from_id(session, body.vendor_id)
    if vendor is None:
        raise NotFoundError(f"Vendor '{body.vendor_id}' not found")
    d, prob = nz.parse_date(body.invoice_date)
    if prob:
        raise AppError(prob, status_code=422, code="VALIDATION_ERROR")
    sub, prob = nz.parse_money(body.subtotal)
    if prob:
        raise AppError(prob, status_code=422, code="VALIDATION_ERROR")
    po_norm = nz.normalize_po_reference(body.po_reference)
    fields = {k: FieldResult() for k in ("invoice_number", "invoice_date", "due_date", "vendor_name", "vendor_gstin",
                                         "buyer_name", "buyer_gstin", "po_reference", "currency", "subtotal",
                                         "tax_total", "grand_total", "bank_name", "bank_account_number", "bank_ifsc")}
    fields["po_reference"] = FieldResult(raw=body.po_reference, value=po_norm, status="FOUND" if po_norm else "MISSING")
    fields["invoice_date"] = FieldResult(value=d.isoformat() if d else None, status="FOUND" if d else "MISSING")
    fields["currency"] = FieldResult(value=nz.normalize_currency(body.currency), status="FOUND")
    fields["subtotal"] = FieldResult(value=nz.money_str(sub), status="FOUND" if sub is not None else "MISSING")
    lines = []
    for i, li in enumerate(body.line_items, 1):
        q, uom, _ = nz.parse_quantity(li.quantity)
        p, _ = nz.parse_money(li.unit_price)
        a, _ = nz.parse_money(li.amount)
        lines.append(LineItemResult(line_no=i, description=li.description, item_code=li.item_code, hsn_sac=li.hsn_sac,
                                    quantity=nz.qty_str(q), quantity_raw=li.quantity,
                                    unit_of_measure=nz.normalize_uom(li.unit_of_measure or uom),
                                    unit_of_measure_raw=li.unit_of_measure, unit_price=nz.money_str(p),
                                    unit_price_raw=li.unit_price, amount=nz.money_str(a), amount_raw=li.amount,
                                    tax_rate=None, page=None, evidence=None, source_verified=None))
    inv = StructuredInvoice(fields=fields, tax_inclusive=body.tax_inclusive, line_items=lines)
    return _analyzer(request).matcher.match(session, inv, vendor).model_dump(mode="json")
