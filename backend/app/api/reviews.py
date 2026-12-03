"""Phase 9 manual-review API. LOCAL DEVELOPMENT ONLY (no authentication: `actor` is self-declared).

There is no approve action. Reviewers can add evidence, confirm a PO, request / upload a corrected
invoice, revalidate or reject with a reason; any approval comes from a fresh deterministic run.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app.api.deps import SessionDep
from app.api.errors import AppError, NotFoundError
from app.api.workflow import run_summary
from app.models import Decision, ProcessingRun, Review
from app.schemas.common import Page
from app.schemas.workflow import ReviewActionOut, ReviewActionResult, ReviewDetail, ReviewOut
from app.services.reviews import ACTIVE, PO_CONFIRMABLE, ReviewError

router = APIRouter(prefix="/api/reviews", tags=["reviews"])


def review_out(r: Review) -> ReviewOut:
    return ReviewOut(review_id=r.review_id, status=r.status, category=r.category,
                     primary_reason_code=r.primary_reason_code, reason_codes=r.reason_codes or [],
                     invoice_id=r.invoice_id, run_id=r.run_id, document_id=r.document_id, vendor_id=r.vendor_id,
                     vendor_name=r.vendor_name, invoice_number=r.invoice_number, po_id=r.po_id,
                     suggested_po_id=r.suggested_po_id, candidate_po_ids=r.candidate_po_ids or [],
                     grand_total=r.grand_total, currency=r.currency, recommended_action=r.recommended_action,
                     resolution=r.resolution, resolution_notes=r.resolution_notes, superseded_by=r.superseded_by,
                     created_at=r.created_at, updated_at=r.updated_at, resolved_at=r.resolved_at)


def allowed_actions(r: Review) -> list[str]:
    if r.status not in ACTIVE:
        return ["NOTE"]
    acts = ["NOTE", "REQUEST_CORRECTION", "REJECT"]
    if r.document_id:
        acts += ["REVALIDATE", "CORRECTED_INVOICE"]
        if set(r.reason_codes or []) & PO_CONFIRMABLE:
            acts.append("CONFIRM_PO")
    if "BANK_DETAILS_CHANGED" in (r.reason_codes or []):
        acts.append("EXTERNAL_VERIFICATION")
    return acts


@router.get("", response_model=Page[ReviewOut])
def list_reviews(session: SessionDep,
                 status_: Literal["OPEN", "AWAITING_CORRECTION", "RESOLVED", "SUPERSEDED", "ACTIVE"] | None =
                 Query(None, alias="status", description="ACTIVE = OPEN + AWAITING_CORRECTION"),
                 category: str | None = None, vendor_id: str | None = None, reason_code: str | None = None,
                 q: str | None = Query(None, max_length=100, description="Search invoice number, vendor, review id"),
                 sort: Literal["created_at", "grand_total", "updated_at"] = "created_at",
                 order: Literal["asc", "desc"] = "desc",
                 limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
    where = []
    if status_ == "ACTIVE":
        where.append(Review.status.in_(ACTIVE))
    elif status_:
        where.append(Review.status == status_)
    for col, val in ((Review.category, category), (Review.vendor_id, vendor_id)):
        if val:
            where.append(col == val)
    if q:
        like = f"%{q}%"
        where.append(or_(Review.invoice_number.ilike(like), Review.vendor_name.ilike(like),
                         Review.review_id.ilike(like), Review.invoice_id.ilike(like)))
    rows = list(session.scalars(select(Review).where(*where)))
    if reason_code:
        rows = [r for r in rows if reason_code in (r.reason_codes or [])]
    rows.sort(key=lambda r: (getattr(r, sort) is None, getattr(r, sort) or 0), reverse=order == "desc")
    return Page[ReviewOut](items=[review_out(r) for r in rows[offset:offset + limit]], total=len(rows),
                           limit=limit, offset=offset)


@router.get("/{review_id}", response_model=ReviewDetail)
def get_review(review_id: str, session: SessionDep):
    r = session.get(Review, review_id)
    if r is None:
        raise NotFoundError(f"Review '{review_id}' not found")
    runs = list(session.scalars(select(ProcessingRun).where(or_(ProcessingRun.review_id == review_id,
                                                                ProcessingRun.run_id == r.run_id))
                                .order_by(ProcessingRun.created_at)))
    d = session.get(Decision, r.decision_id) if r.decision_id else None
    return ReviewDetail(**review_out(r).model_dump(),
                        actions=[ReviewActionOut(id=a.id, action=a.action, actor=a.actor, notes=a.notes,
                                                 details=a.details, run_id=a.run_id, created_at=a.created_at)
                                 for a in r.actions],
                        runs=[run_summary(x) for x in runs], decision=d.payload if d else None,
                        allowed_actions=allowed_actions(r))


class Verification(BaseModel):
    method: Literal["PHONE_CALLBACK", "VIDEO_CALL", "IN_PERSON", "OTHER"]
    outcome: Literal["CONFIRMED_MASTER_DETAILS", "CONFIRMED_NEW_DETAILS", "UNABLE_TO_VERIFY"]
    reference: str | None = Field(None, max_length=200, description="e.g. call reference, contact on file")


class ResolveIn(BaseModel):
    action: Literal["NOTE", "REQUEST_CORRECTION", "EXTERNAL_VERIFICATION", "CONFIRM_PO", "REJECT"]
    notes: str | None = Field(None, max_length=4000)
    reason: str | None = Field(None, max_length=4000, description="Required for REJECT")
    po_id: str | None = Field(None, max_length=16, description="Required for CONFIRM_PO")
    verification: Verification | None = None
    actor: str = Field("reviewer", max_length=64)


class RevalidateIn(BaseModel):
    notes: str | None = Field(None, max_length=4000)
    confirmed_po_id: str | None = Field(None, max_length=16)
    actor: str = Field("reviewer", max_length=64)


def _result(request: Request, review_id: str, run_id: str | None, message: str, code: int = 200):
    with request.app.state.session_factory() as s:
        body = ReviewActionResult(review=review_out(s.get(Review, review_id)), run_id=run_id, message=message)
    return JSONResponse(body.model_dump(mode="json"), status_code=code)


@router.post("/{review_id}/resolve", response_model=ReviewActionResult)
def resolve_review(review_id: str, body: ResolveIn, request: Request):
    """Record a reviewer action. CONFIRM_PO starts a new run (202) in which every check re-runs on the
    confirmed PO. There is intentionally no APPROVE action."""
    svc = request.app.state.review_service
    try:
        if body.action == "NOTE":
            svc.add_note(review_id, body.notes or "", body.actor)
            return _result(request, review_id, None, "Note recorded")
        if body.action == "REQUEST_CORRECTION":
            svc.request_correction(review_id, body.notes, body.actor)
            return _result(request, review_id, None, "Marked as awaiting a corrected invoice. No e-mail was sent "
                                                     "(no mail integration); contact the vendor manually and upload "
                                                     "the corrected PDF with this review_id.")
        if body.action == "EXTERNAL_VERIFICATION":
            if body.verification is None:
                raise AppError("verification {method, outcome} is required", status_code=422, code="VALIDATION_ERROR")
            svc.record_external_verification(review_id, method=body.verification.method,
                                             outcome=body.verification.outcome,
                                             reference=body.verification.reference, notes=body.notes, actor=body.actor)
            return _result(request, review_id, None, "Verification recorded as reported. The hold is not cleared "
                                                     "and vendor master bank details are unchanged.")
        if body.action == "CONFIRM_PO":
            if not body.po_id:
                raise AppError("po_id is required for CONFIRM_PO", status_code=422, code="VALIDATION_ERROR")
            run_id = svc.confirm_po(review_id, body.po_id, body.notes, body.actor)
            request.app.state.run_executor.submit(run_id)
            return _result(request, review_id, run_id, f"PO {body.po_id} confirmed; revalidation run started",
                           status.HTTP_202_ACCEPTED)
        svc.reject(review_id, body.reason or "", body.actor)
        return _result(request, review_id, None, "Rejected with the documented reason; no PO authorisation consumed")
    except ReviewError as exc:
        raise AppError(exc.message, status_code=exc.status_code, code=exc.code) from exc


@router.post("/{review_id}/revalidate", response_model=ReviewActionResult, status_code=status.HTTP_202_ACCEPTED)
def revalidate_review(review_id: str, body: RevalidateIn, request: Request):
    """Re-run the full workflow on the review's document (optionally with a confirmed PO). The new run's
    decision resolves the review (or supersedes it with a new review if still held)."""
    svc = request.app.state.review_service
    try:
        run_id = svc.revalidate(review_id, body.notes, body.actor, confirmed_po_id=body.confirmed_po_id)
    except ReviewError as exc:
        raise AppError(exc.message, status_code=exc.status_code, code=exc.code) from exc
    request.app.state.run_executor.submit(run_id)
    return _result(request, review_id, run_id, "Revalidation run started", status.HTTP_202_ACCEPTED)
