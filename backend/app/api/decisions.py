"""Phase 6-8 endpoints: full processing with a final decision, decision history, audit trail and
structured-input evaluation. LOCAL DEVELOPMENT ONLY (no authentication yet): anyone who can reach
the API can trigger decisions and financial commitments.

Approval means "eligible for the payment workflow"; no endpoint executes a payment, and no
endpoint modifies vendor master data or PO amounts.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.api.analysis import AnalysisOut, _analyzer, _doc
from app.api.deps import SessionDep
from app.api.errors import AppError, ConflictError, NotFoundError
from app.models import AuditEvent, Decision
from app.services.invoice_analysis import AnalysisConflictError

router = APIRouter(prefix="/api", tags=["decisions"])


@router.post("/documents/{document_id}/decide", response_model=AnalysisOut)
def decide_document(document_id: str, request: Request, session: SessionDep):
    """Full pipeline: text -> structured extraction -> vendor -> PO/lines -> financial validation ->
    duplicates -> cumulative billing -> policy checks -> FINAL DECISION -> transactional persistence.
    Every call creates a new run and a new ledger row (re-submitting the same PDF is detected as a
    duplicate by the rules, never silently merged). Technical failures return status=FAILED with
    outcome_type=TECHNICAL_FAILURE and change nothing financial."""
    _doc(session, document_id)
    try:
        run_id = _analyzer(request).analyze(document_id, decide=True)
    except AnalysisConflictError as exc:
        raise ConflictError(str(exc)) from exc
    session.expire_all()
    return _analyzer(request).run_view(session, run_id)


# ----------------------------------------------------------------------------- structured input
class TaxComponentIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: str | None = None
    rate: str | None = None
    amount: str | None = None


class LineItemIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    description: str | None = None
    item_code: str | None = None
    hsn_sac: str | None = None
    quantity: str | None = None
    unit_of_measure: str | None = None
    unit_price: str | None = None
    amount: str | None = None
    tax_rate: str | None = None


class StructuredInvoiceIn(BaseModel):
    """An already-extracted invoice (same shape as validation_fixtures.json 'input').
    Amounts and quantities are decimal STRINGS."""
    model_config = ConfigDict(extra="ignore")
    invoice_number_raw: str | None = None
    invoice_date: str | None = None
    vendor_name_raw: str | None = None
    gstin: str | None = None
    buyer_gstin: str | None = None
    po_reference_raw: str | None = None
    currency: str | None = None
    bank_name: str | None = None
    bank_account_number: str | None = None
    bank_ifsc: str | None = None
    tax_inclusive: bool | None = None
    tax_components: list[TaxComponentIn] = Field(default_factory=list)
    subtotal: str | None = None
    tax_amount: str | None = None
    grand_total: str | None = None
    line_items: list[LineItemIn] = Field(default_factory=list)
    field_confidence: dict[str, str] | None = None


def _recorder(request: Request):
    return request.app.state.invoice_analyzer.recorder


@router.post("/invoices/evaluate")
def evaluate_structured(body: StructuredInvoiceIn, request: Request) -> dict[str, Any]:
    """Dry run: full Phase 4-8 rule evaluation of structured input. Nothing is written."""
    out, _ = _recorder(request).process_structured(request.app.state.session_factory, body.model_dump(),
                                                   persist=False)
    return out.model_dump(mode="json")


@router.post("/invoices/submit")
def submit_structured(body: StructuredInvoiceIn, request: Request,
                      idempotency_key: str | None = Header(default=None, max_length=80)) -> dict[str, Any]:
    """Decide AND persist structured input (manual entry). With an Idempotency-Key header a retry
    returns the original decision instead of creating a second ledger row."""
    out, replayed = _recorder(request).process_structured(request.app.state.session_factory, body.model_dump(),
                                                          persist=True, idempotency_key=idempotency_key)
    return {**out.model_dump(mode="json"), "replayed": replayed}


# ----------------------------------------------------------------------------- history
class DecisionSummary(BaseModel):
    id: int
    run_id: str | None
    source: str
    document_id: str | None
    invoice_id: str | None
    decision: str
    primary_reason_code: str
    reason_codes: list[str]
    recommended_action: str | None
    policy_version: str | None
    decided_at: Any


def _summary(d: Decision) -> DecisionSummary:
    return DecisionSummary(id=d.id, run_id=d.run_id, source=d.source, document_id=d.document_id,
                           invoice_id=d.invoice_id, decision=d.decision, primary_reason_code=d.primary_reason_code,
                           reason_codes=d.reason_codes, recommended_action=d.recommended_action,
                           policy_version=d.policy_version, decided_at=d.decided_at)


@router.get("/decisions", response_model=list[DecisionSummary])
def list_decisions(session: SessionDep, decision: Literal["APPROVE", "APPROVE_WITH_NOTE", "HOLD", "REJECT"] | None = None,
                   limit: int = 100):
    if not 1 <= limit <= 500:
        raise AppError("limit must be between 1 and 500", status_code=422, code="VALIDATION_ERROR")
    stmt = select(Decision).order_by(Decision.id.desc()).limit(limit)
    if decision:
        stmt = stmt.where(Decision.decision == decision)
    return [_summary(d) for d in session.scalars(stmt)]


@router.get("/decisions/{decision_id}")
def get_decision(decision_id: int, session: SessionDep) -> dict[str, Any]:
    d = session.get(Decision, decision_id)
    if d is None:
        raise NotFoundError(f"Decision {decision_id} not found")
    return {**_summary(d).model_dump(mode="json"), "explanation": d.explanation, "detail": d.payload}


@router.get("/audit-events")
def audit_events(session: SessionDep, entity_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    if not 1 <= limit <= 1000:
        raise AppError("limit must be between 1 and 1000", status_code=422, code="VALIDATION_ERROR")
    stmt = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
    if entity_id:
        stmt = stmt.where(AuditEvent.entity_id == entity_id)
    return [{"id": e.id, "entity_type": e.entity_type, "entity_id": e.entity_id, "action": e.action,
             "actor": e.actor, "details": e.details, "created_at": e.created_at} for e in session.scalars(stmt)]
