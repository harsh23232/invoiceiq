"""Manual review of HOLD decisions (Phase 9).

A review is opened automatically, in the same transaction as every HOLD decision. Reviewers can:
  NOTE                   add a note (any time)
  REQUEST_CORRECTION     mark the case as waiting for a corrected invoice (NO e-mail is sent - there is
                         no mail integration; contacting the vendor is a manual step)
  EXTERNAL_VERIFICATION  record the result of an out-of-band check the policy calls for (call-back for
                         changed bank details). It is stored as reported by the reviewer; it does not
                         clear the hold and never changes vendor master bank data.
  CONFIRM_PO             confirm which PO applies -> a NEW deterministic run with that PO (all checks re-run)
  REVALIDATE             re-run the whole pipeline on the same document
  CORRECTED_INVOICE      a corrected PDF uploaded with review_id -> a NEW run linked to the review
  REJECT                 reject with a documented reason (ledger row HOLD -> REJECTED; never consumes)
There is deliberately NO approve action: approval only ever comes from a run whose rules all pass,
so financial controls cannot be bypassed. Every action writes a ReviewAction and an AuditEvent.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import write_transaction
from app.models import AuditEvent, Document, InvoiceRecord, ProcessingRun, PurchaseOrder, Review, ReviewAction
from app.utils.timeutil import utcnow

ACTIVE = ("OPEN", "AWAITING_CORRECTION")
CATEGORIES = {
    "DATA_QUALITY": ("LOW_EXTRACTION_CONFIDENCE", "MISSING_INVOICE_NUMBER", "MISSING_INVOICE_DATE",
                     "MISSING_GRAND_TOTAL", "MISSING_CURRENCY", "EXTRACTION_FAILED"),
    "VENDOR": ("UNKNOWN_VENDOR", "VENDOR_BLOCKED", "INVALID_GSTIN", "VENDOR_IDENTITY_CONFLICT",
               "VENDOR_MATCH_UNCONFIRMED", "MISSING_VENDOR_IDENTITY"),
    "BANK_DETAILS": ("BANK_DETAILS_CHANGED",),
    "PURCHASE_ORDER": ("PO_NOT_FOUND", "PO_CLOSED", "PO_CANCELLED", "PO_ON_HOLD", "PO_VENDOR_MISMATCH",
                       "AMBIGUOUS_PO_MATCH", "MISSING_PO_REFERENCE", "CURRENCY_MISMATCH", "LINE_NOT_ON_PO",
                       "BUNDLED_SCOPE_UNVERIFIED"),
    "PRICE_VARIANCE": ("UNIT_PRICE_MISMATCH", "AMOUNT_VARIANCE_EXCEEDED"),
    "PO_AUTHORISATION": ("PO_BALANCE_EXCEEDED", "QUANTITY_EXCEEDED", "PARTIAL_BILLING_NOT_ALLOWED"),
    "ARITHMETIC_TAX": ("INVOICE_TOTAL_MISMATCH", "LINE_AMOUNT_MISMATCH", "TAX_TYPE_MISMATCH", "TAX_AMOUNT_MISMATCH",
                       "TAX_UNRESOLVED"),
    "DUPLICATE": ("DUPLICATE_INVOICE", "SUSPECTED_DUPLICATE"),
    "APPROVAL_LIMIT": ("APPROVAL_LIMIT_EXCEEDED",),
    "INCOMPLETE_VALIDATION": ("VALIDATION_INCOMPLETE",),
}
CODE_CATEGORY = {code: cat for cat, codes in CATEGORIES.items() for code in codes}
PO_CONFIRMABLE = {"MISSING_PO_REFERENCE", "AMBIGUOUS_PO_MATCH", "PO_NOT_FOUND"}


def category_for(code: str | None) -> str:
    return CODE_CATEGORY.get(code or "", "OTHER")


class ReviewError(Exception):
    status_code, code = 400, "REVIEW_ERROR"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ReviewNotFoundError(ReviewError):
    status_code, code = 404, "NOT_FOUND"


class ReviewStateError(ReviewError):
    status_code, code = 409, "REVIEW_STATE_CONFLICT"


class ReviewInputError(ReviewError):
    status_code, code = 422, "VALIDATION_ERROR"


def _action(s: Session, review: Review, action: str, *, actor: str, notes: str | None = None,
            details: dict | None = None, run_id: str | None = None):
    s.add(ReviewAction(review_id=review.review_id, action=action, actor=actor, notes=notes, details=details,
                       run_id=run_id))
    s.add(AuditEvent(entity_type="review", entity_id=review.review_id, action=f"REVIEW_{action}", actor=actor,
                     run_id=run_id or review.run_id,
                     details={"invoice_id": review.invoice_id, "status": review.status, **(details or {}),
                              **({"notes": notes} if notes else {})}))
    review.updated_at = utcnow()


# ============================================================================ called by the recorder
def open_review_for_hold(s: Session, outcome, rec: InvoiceRecord, *, run_id: str | None,
                         document_id: str | None) -> Review:
    """Inside the decision transaction: every HOLD gets a review case."""
    po = outcome.purchase_order
    review = Review(review_id=f"RV-{uuid.uuid4().hex[:10].upper()}", invoice_id=rec.invoice_id, run_id=run_id,
                    document_id=document_id, status="OPEN", category=category_for(outcome.primary_reason_code),
                    primary_reason_code=outcome.primary_reason_code, reason_codes=outcome.reason_codes,
                    vendor_id=outcome.vendor.get("vendor_id"),
                    vendor_name=outcome.vendor.get("legal_name") or outcome.vendor.get("printed_name"),
                    invoice_number=outcome.invoice.get("invoice_number_raw"), po_id=po.get("po_id"),
                    suggested_po_id=po.get("suggested_po_id"), candidate_po_ids=po.get("candidate_po_ids") or [],
                    grand_total=rec.total_amount, currency=rec.currency, recommended_action=outcome.next_action)
    s.add(review)
    _action(s, review, "CREATED", actor="system", details={"decision": outcome.decision,
                                                           "reason_codes": outcome.reason_codes})
    return review


def link_run_outcome(s: Session, review_id: str, outcome, *, new_review: Review | None, run_id: str | None):
    """A run started from a review (revalidation / confirmed PO / corrected invoice) has decided."""
    review = s.get(Review, review_id)
    if review is None or review.status not in ACTIVE:
        return
    details = {"decision": outcome.decision, "reason_codes": outcome.reason_codes,
               "ledger_invoice_id": outcome.ledger_invoice_id}
    if new_review is not None:                       # still held -> the new case replaces this one
        review.status, review.superseded_by = "SUPERSEDED", new_review.review_id
        details["superseded_by"] = new_review.review_id
        _action(s, review, "SUPERSEDED", actor="system", details=details, run_id=run_id)
    else:
        review.status, review.resolved_at = "RESOLVED", utcnow()
        review.resolution = f"RUN_{outcome.decision}"
        review.resolution_notes = f"Run {run_id} decided {outcome.decision} ({outcome.primary_reason_code})"
        _action(s, review, "RUN_DECIDED", actor="system", details=details, run_id=run_id)


# ============================================================================ reviewer actions
class ReviewService:
    def __init__(self, factory, workflow):
        self.factory, self.workflow = factory, workflow

    def _get_active(self, s: Session, review_id: str, *, allow_closed: bool = False) -> Review:
        review = s.get(Review, review_id)
        if review is None:
            raise ReviewNotFoundError(f"Review '{review_id}' not found")
        if not allow_closed and review.status not in ACTIVE:
            raise ReviewStateError(f"Review {review_id} is {review.status}; no further actions are possible")
        return review

    def _no_active_run(self, s: Session, review: Review):
        busy = s.scalars(select(ProcessingRun.run_id).where(ProcessingRun.review_id == review.review_id,
                                                            ProcessingRun.status.in_(("QUEUED", "RUNNING")))).first()
        if busy:
            raise ReviewStateError(f"Run {busy} for this review is still in progress")

    def add_note(self, review_id: str, notes: str, actor: str) -> None:
        if not notes or not notes.strip():
            raise ReviewInputError("notes are required")
        with write_transaction(self.factory) as s:
            _action(s, self._get_active(s, review_id, allow_closed=True), "NOTE", actor=actor, notes=notes.strip())

    def request_correction(self, review_id: str, notes: str | None, actor: str) -> None:
        with write_transaction(self.factory) as s:
            review = self._get_active(s, review_id)
            review.status = "AWAITING_CORRECTION"
            _action(s, review, "REQUEST_CORRECTION", actor=actor, notes=notes,
                    details={"notification": "NOT_SENT: no e-mail integration exists; contact the vendor manually",
                             "next_step": "upload the corrected PDF with this review_id"})

    def record_external_verification(self, review_id: str, *, method: str, outcome: str, reference: str | None,
                                     notes: str | None, actor: str) -> None:
        with write_transaction(self.factory) as s:
            review = self._get_active(s, review_id)
            if "BANK_DETAILS_CHANGED" not in (review.reason_codes or []):
                raise ReviewStateError("Policy defines external (call-back) verification only for changed bank "
                                       "details; this review has no BANK_DETAILS_CHANGED finding")
            _action(s, review, "EXTERNAL_VERIFICATION", actor=actor, notes=notes,
                    details={"method": method, "outcome": outcome, "reference": reference,
                             "recorded_as_reported": "The system did not perform this verification; it records "
                                                     "what the reviewer reports.",
                             "effect": "Hold NOT cleared. Vendor master bank details are never changed from an "
                                       "invoice; a genuine change must go through the vendor-master process, "
                                       "after which the invoice can be revalidated."})

    def reject(self, review_id: str, reason: str, actor: str) -> None:
        if not reason or not reason.strip():
            raise ReviewInputError("A documented reason is required to reject")
        with write_transaction(self.factory) as s:
            review = self._get_active(s, review_id)
            self._no_active_run(s, review)
            rec = s.get(InvoiceRecord, review.invoice_id) if review.invoice_id else None
            if rec is not None and rec.status == "HOLD":      # non-consuming -> non-consuming; balances unaffected
                rec.status = "REJECTED"
                s.add(AuditEvent(entity_type="invoice", entity_id=rec.invoice_id, action="LEDGER_STATUS_CHANGED",
                                 actor=actor, run_id=review.run_id,
                                 details={"from": "HOLD", "to": "REJECTED", "review_id": review.review_id,
                                          "consumes_authorisation": False}))
            review.status, review.resolved_at = "RESOLVED", utcnow()
            review.resolution, review.resolution_notes = "REJECTED_BY_REVIEWER", reason.strip()
            _action(s, review, "REJECT", actor=actor, notes=reason.strip())

    def _start_run(self, review_id: str, *, action: str, actor: str, notes: str | None,
                   confirmed_po_id: str | None = None, document_id: str | None = None,
                   trigger: str = "REVALIDATION") -> str:
        with write_transaction(self.factory) as s:
            review = self._get_active(s, review_id)
            self._no_active_run(s, review)
            doc_id = document_id or review.document_id
            if doc_id is None or s.get(Document, doc_id) is None:
                raise ReviewStateError("This review came from structured input (no document); submit corrected "
                                       "data through POST /api/invoices/submit instead")
            details = {"document_id": doc_id}
            if confirmed_po_id:
                po = s.get(PurchaseOrder, confirmed_po_id)
                if po is None:
                    raise ReviewInputError(f"PO '{confirmed_po_id}' does not exist")
                if not set(review.reason_codes or []) & PO_CONFIRMABLE:
                    raise ReviewStateError("PO confirmation applies only to missing / ambiguous / unknown PO findings")
                details.update(confirmed_po_id=po.po_id, was_suggested=po.po_id == review.suggested_po_id
                               or po.po_id in (review.candidate_po_ids or []),
                               note="Every check (ownership, status, lines, tolerances, balance) re-runs on this PO")
            if action == "CORRECTED_INVOICE":
                review.status = "AWAITING_CORRECTION"
            _action(s, review, action, actor=actor, notes=notes, details=details)
        run_id = self.workflow.create_run(doc_id, trigger=trigger, review_id=review_id,
                                          options={"confirmed_po_id": confirmed_po_id} if confirmed_po_id
                                          else None).run_id
        with write_transaction(self.factory) as s:
            act = s.scalars(select(ReviewAction).where(ReviewAction.review_id == review_id)
                            .order_by(ReviewAction.id.desc())).first()
            act.run_id = run_id
        return run_id

    def confirm_po(self, review_id: str, po_id: str, notes: str | None, actor: str) -> str:
        return self._start_run(review_id, action="CONFIRM_PO", actor=actor, notes=notes, confirmed_po_id=po_id)

    def revalidate(self, review_id: str, notes: str | None, actor: str, confirmed_po_id: str | None = None) -> str:
        return self._start_run(review_id, action="CONFIRM_PO" if confirmed_po_id else "REVALIDATE", actor=actor,
                               notes=notes, confirmed_po_id=confirmed_po_id)

    def corrected_invoice(self, review_id: str, document_id: str, actor: str) -> str:
        return self._start_run(review_id, action="CORRECTED_INVOICE", actor=actor, notes=None,
                               document_id=document_id, trigger="CORRECTED_INVOICE")
