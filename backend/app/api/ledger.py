"""Phase 9 invoice (ledger) and audit APIs. LOCAL DEVELOPMENT ONLY.

/api/invoices lists ledger rows: seed history (origin SEED_HISTORY) and runtime decisions (origin
RUNTIME). Bank account numbers never appear here (the ledger does not store invoice bank details).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from app.api.deps import BalancesDep, SessionDep
from app.api.errors import NotFoundError
from app.api.routes import invoice_fields
from app.api.workflow import run_summary
from app.models import AuditEvent, Decision, InvoiceRecord, ProcessingRun, Review, ValidationResult
from app.schemas.common import Page
from app.schemas.reference import InvoiceDetail, InvoiceLineOut, InvoiceSummary
from app.schemas.workflow import AuditOut, RunSummary

router = APIRouter(prefix="/api", tags=["invoices & audit"])


class InvoiceRow(InvoiceSummary):
    reason_codes: list[str] = []
    review_id: str | None = None
    review_status: str | None = None
    submission_type: str = "SEED_HISTORY"   # SEED_HISTORY | ORIGINAL | CORRECTED_RESUBMISSION | DUPLICATE_ATTEMPT | SUSPECTED_DUPLICATE


def submission_type(origin: str, codes: list[str]) -> str:
    if origin == "SEED_HISTORY":
        return "SEED_HISTORY"
    for code, kind in (("DUPLICATE_INVOICE", "DUPLICATE_ATTEMPT"), ("SUSPECTED_DUPLICATE", "SUSPECTED_DUPLICATE"),
                       ("CORRECTED_RESUBMISSION", "CORRECTED_RESUBMISSION")):
        if code in codes:
            return kind
    return "ORIGINAL"


def invoice_rows(session, invs, consuming) -> list[InvoiceRow]:
    ids = [i.invoice_id for i in invs]
    decisions = {d.invoice_id: d for d in session.scalars(select(Decision).where(Decision.invoice_id.in_(ids)))} if ids else {}
    reviews = {r.invoice_id: r for r in session.scalars(select(Review).where(Review.invoice_id.in_(ids)))} if ids else {}
    rows = []
    for i in invs:
        d, rv = decisions.get(i.invoice_id), reviews.get(i.invoice_id)
        codes = d.reason_codes if d else ([i.decision_reason_code] if i.decision_reason_code else [])
        rows.append(InvoiceRow(**invoice_fields(i, consuming), reason_codes=codes,
                               review_id=rv.review_id if rv else None, review_status=rv.status if rv else None,
                               submission_type=submission_type(i.origin, codes)))
    return rows


class InvoiceFull(InvoiceDetail):
    decision_id: int | None = None
    explanation: str | None = None
    reason_codes: list[str] = []
    recommended_action: str | None = None
    review_id: str | None = None
    review_status: str | None = None
    run: RunSummary | None = None


def audit_out(e: AuditEvent) -> AuditOut:
    return AuditOut(id=e.id, entity_type=e.entity_type, entity_id=e.entity_id, action=e.action, actor=e.actor,
                    run_id=e.run_id, details=e.details, created_at=e.created_at)


@router.get("/invoices", response_model=Page[InvoiceRow])
def list_invoices(session: SessionDep, balances: BalancesDep,
                  origin: Literal["SEED_HISTORY", "RUNTIME"] | None = None,
                  status: Literal["APPROVED", "PAID", "HOLD", "REJECTED"] | None = None,
                  decision: Literal["APPROVE", "APPROVE_WITH_NOTE", "HOLD", "REJECT"] | None = None,
                  vendor_id: str | None = None, po_id: str | None = None,
                  q: str | None = Query(None, max_length=100, description="Search invoice number / id / vendor name"),
                  date_from: date | None = Query(None, description="Processing date from (runtime) / invoice date (seed)"),
                  date_to: date | None = None,
                  sort: Literal["created_at", "invoice_date", "total_amount", "invoice_id"] = "created_at",
                  order: Literal["asc", "desc"] = "desc",
                  limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
    where = []
    for col, val in ((InvoiceRecord.origin, origin), (InvoiceRecord.status, status),
                     (InvoiceRecord.decision, decision), (InvoiceRecord.vendor_id, vendor_id),
                     (InvoiceRecord.po_id, po_id)):
        if val:
            where.append(col == val)
    if date_from:
        where.append(func.coalesce(func.date(InvoiceRecord.processed_at), InvoiceRecord.invoice_date) >= date_from)
    if date_to:
        where.append(func.coalesce(func.date(InvoiceRecord.processed_at), InvoiceRecord.invoice_date) <= date_to)
    if q:
        like = f"%{q}%"
        where.append(or_(InvoiceRecord.invoice_number_raw.ilike(like), InvoiceRecord.invoice_id.ilike(like),
                         InvoiceRecord.invoice_number_normalized.ilike(like), InvoiceRecord.vendor_name_raw.ilike(like)))
    total = session.scalar(select(func.count()).select_from(InvoiceRecord).where(*where)) or 0
    col = getattr(InvoiceRecord, sort)
    stmt = (select(InvoiceRecord).where(*where).options(selectinload(InvoiceRecord.vendor))
            .order_by(col.desc() if order == "desc" else col.asc(), InvoiceRecord.invoice_id).limit(limit).offset(offset))
    return Page[InvoiceRow](items=invoice_rows(session, list(session.scalars(stmt)), balances.consuming),
                            total=total, limit=limit, offset=offset)


def _invoice(session, invoice_id) -> InvoiceRecord:
    inv = session.get(InvoiceRecord, invoice_id)
    if inv is None:
        raise NotFoundError(f"Invoice '{invoice_id}' not found")
    return inv


@router.get("/invoices/{invoice_id}", response_model=InvoiceFull)
def get_invoice(invoice_id: str, session: SessionDep, balances: BalancesDep):
    inv = _invoice(session, invoice_id)
    d = session.scalars(select(Decision).where(Decision.invoice_id == invoice_id)).first()
    review = session.scalars(select(Review).where(Review.invoice_id == invoice_id)).first()
    run = session.get(ProcessingRun, inv.run_id) if inv.run_id else None
    return InvoiceFull(**invoice_fields(inv, balances.consuming),
                       lines=[InvoiceLineOut(invoice_line_id=l.invoice_line_id, po_line_id=l.po_line_id,
                                             description=l.description, billed_quantity=l.billed_quantity,
                                             unit_price=l.unit_price, subtotal=l.subtotal, tax_amount=l.tax_amount,
                                             total_amount=l.total_amount) for l in inv.lines],
                       decision_id=d.id if d else None, explanation=d.explanation if d else None,
                       reason_codes=d.reason_codes if d else ([inv.decision_reason_code] if inv.decision_reason_code else []),
                       recommended_action=d.recommended_action if d else None,
                       review_id=review.review_id if review else None, review_status=review.status if review else None,
                       run=run_summary(run) if run else None)


class ValidationResultsOut(BaseModel):
    invoice_id: str
    origin: str
    decision: str | None
    policy_version: str | None
    results: list[dict[str, Any]]
    stage_checks: list[dict[str, Any]]
    note: str | None = None


@router.get("/invoices/{invoice_id}/validation-results", response_model=ValidationResultsOut)
def invoice_validation_results(invoice_id: str, session: SessionDep):
    inv = _invoice(session, invoice_id)
    d = session.scalars(select(Decision).where(Decision.invoice_id == invoice_id)).first()
    stage_checks = []
    if inv.run_id:
        stage_checks = [{"check": v.check_name, "passed": v.passed, "reason_code": v.reason_code,
                         "severity": v.severity, "status": v.status}
                        for v in session.scalars(select(ValidationResult).where(ValidationResult.run_id == inv.run_id)
                                                 .where(ValidationResult.check_name.in_(("VENDOR_VERIFICATION",
                                                                                         "PO_MATCHING"))))]
    return ValidationResultsOut(
        invoice_id=invoice_id, origin=inv.origin, decision=d.decision if d else None,
        policy_version=d.policy_version if d else None,
        results=(d.payload or {}).get("validation_results", []) if d else [], stage_checks=stage_checks,
        note=None if d else "Seed-history invoice: imported with its historical status; it was never validated "
                            "by this system")


@router.get("/invoices/{invoice_id}/audit", response_model=list[AuditOut])
def invoice_audit(invoice_id: str, session: SessionDep):
    inv = _invoice(session, invoice_id)
    ids = {invoice_id}
    ids |= {r.review_id for r in session.scalars(select(Review).where(Review.invoice_id == invoice_id))}
    conds = [AuditEvent.entity_id.in_(ids)]
    if inv.run_id:
        conds.append(AuditEvent.run_id == inv.run_id)
        if inv.document_id:
            conds.append(AuditEvent.entity_id == inv.document_id)
    stmt = select(AuditEvent).where(or_(*conds)).order_by(AuditEvent.id)
    return [audit_out(e) for e in session.scalars(stmt)]


@router.get("/audit", response_model=Page[AuditOut])
def list_audit(session: SessionDep, entity_type: str | None = None, entity_id: str | None = None,
               action: str | None = None, run_id: str | None = None,
               date_from: date | None = None, date_to: date | None = None,
               order: Literal["asc", "desc"] = "desc",
               limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
    where = []
    for col, val in ((AuditEvent.entity_type, entity_type), (AuditEvent.entity_id, entity_id),
                     (AuditEvent.action, action), (AuditEvent.run_id, run_id)):
        if val:
            where.append(col == val)
    if date_from:
        where.append(AuditEvent.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        where.append(AuditEvent.created_at < datetime.combine(date_to, datetime.min.time()) + timedelta(days=1))
    total = session.scalar(select(func.count()).select_from(AuditEvent).where(*where)) or 0
    stmt = select(AuditEvent).where(*where).order_by(AuditEvent.id.desc() if order == "desc" else AuditEvent.id) \
        .limit(limit).offset(offset)
    return Page[AuditOut](items=[audit_out(e) for e in session.scalars(stmt)], total=total, limit=limit, offset=offset)
