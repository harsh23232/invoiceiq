"""Phase 8: transactional persistence of final decisions.

Everything below runs inside ONE serialised write transaction (database.write_transaction):
  1. idempotency   - a run (or idempotency key) that already has a decision returns it unchanged
  2. re-match      - PO matching is re-run under the lock, so PO status / balances are current
  3. evaluate      - Phases 6-8 rules, including the FINAL duplicate and remaining-authorisation
                     checks, against the ledger as it is inside this transaction
  4. persist       - ledger row (every decision: APPROVED / HOLD / REJECTED), decision, rule results,
                     audit events; on APPROVE / APPROVE_WITH_NOTE only: ledger lines (= PO-line
                     commitments) and the derived PO status (PARTIALLY_BILLED / CLOSED)
  5. verify        - post-write invariants (cumulative amount and quantities within the policy caps,
                     run id unique); any violation raises and the whole transaction rolls back
HOLD / REJECT never consume authorisation. Approval = eligible for the payment workflow; no payment
is executed. Vendor master bank data is never written.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import write_transaction
from app.models import AuditEvent, Decision, InvoiceRecord, InvoiceRecordLine, ValidationResult
from app.models.reference import NO_AUTHORISATION_PO_STATUSES
from app.schemas.invoice import StructuredInvoice
from app.schemas.validation import q2, s2, sq
from app.services.balances import BalanceService
from app.services.decision_engine import DecisionEngine, DecisionOutcome
from app.services.po_matching import POMatcher, POMatchResult
from app.services.policy import LoadedPolicy
from app.services.reviews import link_run_outcome, open_review_for_hold
from app.services.structured_input import structured_from_record
from app.services.vendor_verification import VendorVerificationResult, verify_vendor
from app.utils.invoice_numbers import normalize_invoice_number
from app.utils.timeutil import utcnow

log = logging.getLogger(__name__)
LEDGER_STATUS = {"APPROVE": "APPROVED", "APPROVE_WITH_NOTE": "APPROVED", "HOLD": "HOLD", "REJECT": "REJECTED"}
HUNDRED = Decimal(100)


class CommitmentIntegrityError(RuntimeError):
    """A post-write invariant failed; the transaction is rolled back."""


class DecisionRecorder:
    def __init__(self, settings: Settings, policy: LoadedPolicy, balances: BalanceService,
                 matcher: POMatcher | None = None):
        self.settings, self.policy, self.balances = settings, policy, balances
        self.matcher = matcher or POMatcher(settings, policy, balances)
        self.engine = DecisionEngine(policy, balances)
        self.consuming = set(policy.consuming_statuses)

    # ------------------------------------------------------------------ public
    def existing(self, session: Session, *, run_id: str | None, idempotency_key: str | None) -> Decision | None:
        if run_id:
            d = session.scalars(select(Decision).where(Decision.run_id == run_id)).first()
            if d:
                return d
        if idempotency_key:
            return session.scalars(select(Decision).where(Decision.idempotency_key == idempotency_key)).first()
        return None

    def decide(self, session: Session, *, inv: StructuredInvoice, vres: VendorVerificationResult,
               document_sha256: str | None, document_id: str | None, run_id: str | None,
               idempotency_key: str | None, source: str, extraction: dict | None = None,
               persist: bool = True, review_id: str | None = None,
               stage_hook=None) -> tuple[DecisionOutcome, POMatchResult | None, bool]:
        """Returns (outcome, PO match used, replayed). Call inside write_transaction when persist=True."""
        prior = self.existing(session, run_id=run_id, idempotency_key=idempotency_key)
        if prior is not None and prior.payload:
            out = DecisionOutcome.model_validate(prior.payload)
            return out, None, True
        pres = self.matcher.match(session, inv, vres)          # re-evaluated under the write lock
        outcome, ctx, bill, dup = self.engine.evaluate(session, inv, vres, pres, document_sha256=document_sha256,
                                                       document_id=document_id, extraction=extraction,
                                                       stage_hook=stage_hook)
        if persist:
            self._persist(session, outcome, ctx, bill, dup, run_id=run_id, document_id=document_id,
                          idempotency_key=idempotency_key, source=source, review_id=review_id)
        else:
            outcome.po_balance["actual_after"] = {"note": "dry run: nothing persisted"}
        return outcome, pres, False

    # ------------------------------------------------------------------ persistence
    def _persist(self, s: Session, outcome: DecisionOutcome, ctx, bill, dup, *, run_id, document_id,
                 idempotency_key, source, review_id=None):
        inv, now = ctx.inv, utcnow()
        status = LEDGER_STATUS[outcome.decision]
        approving = status in self.consuming
        d = inv.v("invoice_date")
        sub_ex = Decimal(outcome.invoice["subtotal_ex_gst"]) if outcome.invoice["subtotal_ex_gst"] else inv.money("subtotal")
        tax = inv.money("tax_total")
        if tax is None and inv.tax_components and all(c.amount for c in inv.tax_components):
            tax = sum((Decimal(c.amount) for c in inv.tax_components), Decimal(0))
        rec = InvoiceRecord(
            invoice_id=f"RT-{uuid.uuid4().hex[:12].upper()}", origin="RUNTIME",
            invoice_number_raw=inv.v("invoice_number"), invoice_number_normalized=normalize_invoice_number(
                inv.v("invoice_number")),
            vendor_id=ctx.vendor.vendor_id if ctx.vendor_resolved else None,
            po_id=ctx.po.po_id if ctx.po is not None else None,
            invoice_date=date.fromisoformat(d) if d else None, received_at=now, processed_at=now,
            currency=inv.v("currency"), subtotal=sub_ex, tax_amount=tax, total_amount=inv.money("grand_total"),
            status=status, decision_reason_code=outcome.primary_reason_code, document_hash=ctx.document_sha256,
            run_id=run_id, document_id=document_id, vendor_name_raw=inv.v("vendor_name"), decision=outcome.decision)
        s.add(rec)
        audits = [AuditEvent(entity_type="invoice", entity_id=rec.invoice_id, action="LEDGER_ROW_CREATED",
                             details={"status": status, "decision": outcome.decision, "run_id": run_id,
                                      "reason_codes": outcome.reason_codes, "consumes_authorisation": approving})]

        if approving:
            if not bill.allocation or ctx.po is None:
                raise CommitmentIntegrityError("Approval without a supported PO-line allocation")
            for n, a in enumerate(bill.allocation, 1):
                line_sub = Decimal(a.subtotal)
                line_tax = q2(line_sub * Decimal(a.gst_rate) / HUNDRED)
                rec.lines.append(InvoiceRecordLine(
                    invoice_line_id=f"{rec.invoice_id}-L{n}", po_line_id=a.po_line_id, description=a.description[:300],
                    billed_quantity=Decimal(a.billed_quantity), unit_price=Decimal(a.unit_price_ex_gst),
                    subtotal=line_sub, tax_amount=line_tax, total_amount=line_sub + line_tax))
        s.flush()

        # superseded HOLD / REJECTED rows of a corrected resubmission
        for iid in dup.supersedes:
            old = s.get(InvoiceRecord, iid)
            if old is not None and old.superseded_by is None:
                old.superseded_by = rec.invoice_id
                audits.append(AuditEvent(entity_type="invoice", entity_id=iid, action="INVOICE_SUPERSEDED",
                                         details={"superseded_by": rec.invoice_id, "previous_status": old.status}))

        actual_after = None
        if ctx.po is not None:
            po = ctx.po
            if approving:
                lb = self.balances.line_balances(s, po)
                bal = self.balances.po_balance(s, po)
                cap = Decimal(bill.amounts["cumulative_cap"])
                qty_cap = 1 + self.policy.model.tolerances.quantity.max_cumulative_overage_pct / HUNDRED
                if bal.committed_amount > cap:
                    raise CommitmentIntegrityError(f"{po.po_id} committed {bal.committed_amount} exceeds cap {cap}")
                for pl in po.lines:
                    if lb[pl.po_line_id].committed_quantity > pl.ordered_quantity * qty_cap:
                        raise CommitmentIntegrityError(f"{pl.po_line_id} quantity exceeds its cap")
                new_status = "CLOSED" if all(lb[pl.po_line_id].remaining_quantity <= 0 for pl in po.lines) \
                    else "PARTIALLY_BILLED"
                if po.po_status in NO_AUTHORISATION_PO_STATUSES:
                    raise CommitmentIntegrityError(f"{po.po_id} is {po.po_status}; cannot commit")
                audits.append(AuditEvent(entity_type="purchase_order", entity_id=po.po_id, action="COMMITMENT_RECORDED",
                                         details={"invoice_id": rec.invoice_id, "amount_ex_gst": s2(sub_ex),
                                                  "committed_before": outcome.po_balance["before"]["committed"],
                                                  "committed_after": s2(bal.committed_amount),
                                                  "lines": {a.po_line_id: a.billed_quantity for a in bill.allocation},
                                                  "allocation_method": bill.allocation_method}))
                if po.po_status != new_status:
                    audits.append(AuditEvent(entity_type="purchase_order", entity_id=po.po_id,
                                             action="PO_STATUS_CHANGED",
                                             details={"from": po.po_status, "to": new_status, "invoice_id": rec.invoice_id}))
                    po.po_status = new_status
                s.flush()
            bal = self.balances.po_balance(s, po)
            lb = self.balances.line_balances(s, po)
            actual_after = {"po_id": po.po_id, "po_status": po.po_status, "committed": s2(bal.committed_amount),
                            "remaining_authorisation": s2(bal.remaining_authorization),
                            "available_balance": s2(bal.available_balance),
                            "line_quantities": {k: {"committed": sq(v.committed_quantity),
                                                    "remaining": sq(v.remaining_quantity)}
                                                for k, v in lb.items()}}
        outcome.po_balance["actual_after"] = actual_after
        before = outcome.po_balance["before"]
        if actual_after is not None:
            outcome.metrics["balance_after"] = actual_after["remaining_authorisation"] if approving \
                else before["available_balance"]
        outcome.persisted, outcome.ledger_invoice_id = True, rec.invoice_id

        # manual-review case for every HOLD; a run started from a review closes / supersedes that review
        new_review = open_review_for_hold(s, outcome, rec, run_id=run_id, document_id=document_id) \
            if outcome.decision == "HOLD" else None
        outcome.review_id = new_review.review_id if new_review else None
        if review_id:
            link_run_outcome(s, review_id, outcome, new_review=new_review, run_id=run_id)
        payload = outcome.model_dump(mode="json")
        decision_row = Decision(run_id=run_id, idempotency_key=idempotency_key, source=source, document_id=document_id,
                                decision=outcome.decision, primary_reason_code=outcome.primary_reason_code,
                                reason_codes=outcome.reason_codes, explanation=outcome.explanation,
                                recommended_action=outcome.next_action, policy_version=self.policy.version,
                                policy_sha256=self.policy.sha256, invoice_id=rec.invoice_id, payload=payload)
        s.add(decision_row)
        if new_review is not None:
            s.flush()
            new_review.decision_id = decision_row.id
        if run_id:
            for r in outcome.validation_results:
                s.add(ValidationResult(run_id=run_id, check_name=r.rule_id, passed=r.counts_as_pass,
                                       reason_code=r.reason_code, severity=r.severity, status=r.status,
                                       details=r.model_dump(mode="json")))
        audits.append(AuditEvent(entity_type="invoice", entity_id=rec.invoice_id, action="DECISION_RECORDED",
                                 details={"decision": outcome.decision, "primary_reason_code": outcome.primary_reason_code,
                                          "run_id": run_id, "source": source, "policy_version": self.policy.version,
                                          "review_id": outcome.review_id}))
        for a in audits:
            a.run_id = run_id
        s.add_all(audits)
        s.flush()
        log.info("Decision %s (%s) recorded as %s for run %s", outcome.decision, outcome.primary_reason_code,
                 rec.invoice_id, run_id)


    # ------------------------------------------------------------------ structured-input submissions
    def process_structured(self, factory, record: dict, *, persist: bool,
                           idempotency_key: str | None = None) -> tuple[DecisionOutcome, bool]:
        """Decide an already-extracted invoice record (manual entry / API). persist=False is a
        dry run: evaluated in a read-only session that is rolled back. Returns (outcome, replayed)."""
        inv = structured_from_record(record, self.policy)
        extraction = {"provider": "structured_input", "method": "STRUCTURED_INPUT", "status": "NOT_SOURCE_VERIFIED"}

        def run(s: Session):
            vres = verify_vendor(s, self.policy, self.settings, vendor_name=inv.v("vendor_name"),
                                 gstin=inv.v("vendor_gstin"), bank_account_number=inv.v("bank_account_number"),
                                 bank_ifsc=inv.v("bank_ifsc"), buyer_gstin=inv.v("buyer_gstin"))
            out, _, replayed = self.decide(s, inv=inv, vres=vres, document_sha256=None, document_id=None, run_id=None,
                                           idempotency_key=idempotency_key, source="STRUCTURED_INPUT",
                                           extraction=extraction, persist=persist)
            return out, replayed

        if not persist:
            with factory() as s:
                try:
                    return run(s)
                finally:
                    s.rollback()
        with write_transaction(factory) as s:
            return run(s)
