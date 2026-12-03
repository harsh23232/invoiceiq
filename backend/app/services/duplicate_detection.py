"""Phase 7a: layered duplicate detection (read-only), following ap_policy.duplicate_detection.

Layers
  1. document hash    sha256 of the PDF equal to a consuming (APPROVED/PAID) ledger row
                      -> EXACT_DOCUMENT_DUPLICATE (DUPLICATE_INVOICE) regardless of extracted fields
  2. invoice number   same RESOLVED vendor + policy-normalised number ('ACME/26-27/0451' ==
                      'ACME-26-27-451'); different vendors never collide. Rows within window_days.
       consuming row, same date and |grand total diff| <= rounding -> CONFIRMED_DUPLICATE (DUPLICATE_INVOICE)
       consuming row, date or amount differ                          -> POTENTIAL_DUPLICATE (SUSPECTED_DUPLICATE)
       only HOLD / REJECTED rows                                     -> CORRECTED_RESUBMISSION (note; validated
                                                                        afresh, prior rows linked as superseded)
       nothing                                                       -> SEPARATE_INVOICE
Supporting evidence for every candidate: dates, Indian financial year, totals, currency, PO.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import InvoiceRecord
from app.schemas.validation import RuleFactory, RuleResult, s2
from app.services.policy import LoadedPolicy
from app.utils.invoice_numbers import normalize_invoice_number


def financial_year(d: date | None) -> str | None:
    """Indian financial year (April-March): 2026-11-04 -> 'FY2026-27'."""
    if d is None:
        return None
    start = d.year if d.month >= 4 else d.year - 1
    return f"FY{start}-{str(start + 1)[-2:]}"


class DuplicateCandidate(BaseModel):
    invoice_id: str
    vendor_id: str | None
    invoice_number_raw: str | None
    invoice_number_normalized: str | None
    status: str
    consumes_authorisation: bool
    invoice_date: str | None
    financial_year: str | None
    total_amount: str | None
    currency: str | None
    po_id: str | None
    superseded_by: str | None
    match_basis: list[str]
    same_date: bool | None = None
    total_difference: str | None = None


class DuplicateResult(BaseModel):
    classification: str   # EXACT_DOCUMENT_DUPLICATE | CONFIRMED_DUPLICATE | POTENTIAL_DUPLICATE |
                          # CORRECTED_RESUBMISSION | SEPARATE_INVOICE | NOT_EVALUATED
    invoice_number_normalized: str | None
    matches: list[DuplicateCandidate] = Field(default_factory=list)
    other_vendor_same_number: list[dict] = Field(default_factory=list)
    supersedes: list[str] = Field(default_factory=list)   # HOLD/REJECTED rows a resubmission replaces
    rules: list[RuleResult] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)


class DuplicateDetector:
    def __init__(self, policy: LoadedPolicy):
        self.policy = policy
        self.rf = RuleFactory(policy)
        self.consuming = set(policy.consuming_statuses)
        cfg = policy.raw().get("duplicate_detection", {})
        self.window_days = int(cfg.get("window_days", 365))
        self.rounding = policy.model.tolerances.arithmetic_rounding_inr

    def _cand(self, r: InvoiceRecord, basis: list[str]) -> DuplicateCandidate:
        return DuplicateCandidate(
            invoice_id=r.invoice_id, vendor_id=r.vendor_id, invoice_number_raw=r.invoice_number_raw,
            invoice_number_normalized=r.invoice_number_normalized, status=r.status,
            consumes_authorisation=r.status in self.consuming,
            invoice_date=r.invoice_date.isoformat() if r.invoice_date else None,
            financial_year=financial_year(r.invoice_date), total_amount=s2(r.total_amount), currency=r.currency,
            po_id=r.po_id, superseded_by=r.superseded_by, match_basis=basis)

    def check(self, session: Session, *, vendor_id: str | None, invoice_number_raw: str | None,
              invoice_date: date | None, grand_total: Decimal | None, document_sha256: str | None,
              exclude_invoice_id: str | None = None) -> DuplicateResult:
        rf = self.rf
        number = normalize_invoice_number(invoice_number_raw)
        out = DuplicateResult(classification="SEPARATE_INVOICE", invoice_number_normalized=number)
        found: dict[str, DuplicateCandidate] = {}

        # ------------------------------------------------------------ layer 1: document hash
        name = "Document hash not already approved/paid"
        hash_hits = []
        if document_sha256:
            rows = session.scalars(select(InvoiceRecord).where(InvoiceRecord.document_hash == document_sha256)
                                   .order_by(InvoiceRecord.created_at)).all()
            for r in rows:
                if r.invoice_id == exclude_invoice_id:
                    continue
                c = found.setdefault(r.invoice_id, self._cand(r, []))
                c.match_basis.append("DOCUMENT_HASH")
                if r.status in self.consuming:
                    hash_hits.append(c)
            if hash_hits:
                out.rules.append(rf.failed(
                    "R-DUP-01", name, "DUPLICATE", "DUPLICATE_INVOICE",
                    f"Identical document (sha256 {document_sha256[:12]}...) already {hash_hits[0].status} as "
                    f"{hash_hits[0].invoice_id}", observed=document_sha256,
                    expected="no consuming ledger row with this hash",
                    evidence=[f"{c.invoice_id} {c.status} {c.invoice_number_raw} {c.invoice_date}" for c in hash_hits]))
            else:
                prior = [c for c in found.values() if "DOCUMENT_HASH" in c.match_basis]
                out.rules.append(rf.passed(
                    "R-DUP-01", name, "DUPLICATE",
                    "No approved/paid invoice has identical document bytes" +
                    (f" (identical bytes seen on non-consuming {', '.join(c.invoice_id for c in prior)})" if prior else ""),
                    observed=document_sha256))
        else:
            out.rules.append(rf.not_applicable("R-DUP-01", name, "DUPLICATE",
                                               "No source document (structured input); hash layer not applicable"))

        # ------------------------------------------------------------ layer 2: vendor + number
        name = "Vendor-specific invoice number not already billed"
        num_class = None
        if not number:
            out.rules.append(rf.not_evaluated("R-DUP-02", name, "DUPLICATE",
                                              "Invoice number missing: number-based check impossible, only the "
                                              "document-hash layer ran (policy duplicate_detection.missing_invoice_number)",
                                              depends_on=["invoice_number"]))
        elif not vendor_id:
            out.rules.append(rf.not_evaluated("R-DUP-02", name, "DUPLICATE",
                                              "Vendor not resolved: duplicate scope is the resolved vendor only",
                                              depends_on=["vendor"]))
        else:
            same_num = session.scalars(select(InvoiceRecord).where(
                InvoiceRecord.invoice_number_normalized == number).order_by(InvoiceRecord.created_at)).all()
            rows, outside = [], []
            for r in same_num:
                if r.invoice_id == exclude_invoice_id:
                    continue
                if r.vendor_id != vendor_id:
                    out.other_vendor_same_number.append({"invoice_id": r.invoice_id, "vendor_id": r.vendor_id,
                                                         "invoice_number_raw": r.invoice_number_raw,
                                                         "status": r.status})
                    continue
                if invoice_date and r.invoice_date and abs((invoice_date - r.invoice_date).days) > self.window_days:
                    outside.append(r.invoice_id)
                    continue
                rows.append(r)
            consuming = [r for r in rows if r.status in self.consuming]
            ev = [f"normalised number {number} (raw {invoice_number_raw!r}); scope vendor {vendor_id}; "
                  f"window {self.window_days} days; invoice {financial_year(invoice_date) or 'date unknown'}"]
            if out.other_vendor_same_number:
                ev.append("Same number used by other vendor(s) "
                          + ", ".join(f"{o['vendor_id']}:{o['invoice_id']}" for o in out.other_vendor_same_number)
                          + " - not a duplicate (different vendor)")
            if outside:
                ev.append(f"Rows outside the {self.window_days}-day window ignored: {outside}")
            for r in rows:
                c = found.setdefault(r.invoice_id, self._cand(r, []))
                c.match_basis.append("VENDOR_INVOICE_NUMBER")
                c.same_date = (invoice_date == r.invoice_date) if invoice_date and r.invoice_date else None
                if grand_total is not None and r.total_amount is not None:
                    c.total_difference = s2(grand_total - r.total_amount)
                ev.append(f"{r.invoice_id} {r.status}: number {r.invoice_number_raw}, date {r.invoice_date} "
                          f"({financial_year(r.invoice_date)}), total {s2(r.total_amount)} {r.currency}, PO {r.po_id}")
            confirmed = [r for r in consuming if invoice_date and r.invoice_date == invoice_date
                         and grand_total is not None and r.total_amount is not None
                         and abs(grand_total - r.total_amount) <= self.rounding]
            if confirmed:
                num_class = "CONFIRMED_DUPLICATE"
                out.rules.append(rf.failed(
                    "R-DUP-02", name, "DUPLICATE", "DUPLICATE_INVOICE",
                    f"{number} already {confirmed[0].status} as {confirmed[0].invoice_id} with the same date and total",
                    observed={"number": number, "date": str(invoice_date), "total": s2(grand_total)},
                    expected="no approved/paid invoice with the same vendor and number",
                    threshold={"total_difference_inr": s2(self.rounding)}, evidence=ev))
            elif consuming:
                num_class = "POTENTIAL_DUPLICATE"
                r = consuming[0]
                out.rules.append(rf.failed(
                    "R-DUP-02", name, "DUPLICATE", "SUSPECTED_DUPLICATE",
                    f"{number} matches {r.status} {r.invoice_id} but the date or amount differs "
                    f"({r.invoice_date} / {s2(r.total_amount)} vs {invoice_date} / {s2(grand_total)})",
                    observed={"number": number, "date": str(invoice_date), "total": s2(grand_total)},
                    expected={"invoice_id": r.invoice_id, "date": str(r.invoice_date), "total": s2(r.total_amount)},
                    evidence=ev))
            elif rows:
                num_class = "CORRECTED_RESUBMISSION"
                out.supersedes = [r.invoice_id for r in rows if r.superseded_by is None]
                out.rules.append(rf.warning(
                    "R-DUP-02", name, "DUPLICATE", "CORRECTED_RESUBMISSION",
                    f"{number} was previously {'/'.join(sorted({r.status for r in rows}))} "
                    f"({', '.join(r.invoice_id for r in rows)}) and never approved: validated afresh as a "
                    "resubmission; prior row(s) will be linked as superseded",
                    observed=number, evidence=ev))
            else:
                out.rules.append(rf.passed("R-DUP-02", name, "DUPLICATE",
                                           f"No earlier invoice {number} from {vendor_id}", observed=number,
                                           evidence=ev))

        out.matches = list(found.values())
        if hash_hits:
            out.classification = "EXACT_DOCUMENT_DUPLICATE"
        elif num_class:
            out.classification = num_class
        elif not number or not vendor_id:
            out.classification = "NOT_EVALUATED" if not document_sha256 else "SEPARATE_INVOICE_BY_HASH_ONLY"
        out.evidence = [e for r in out.rules for e in r.evidence]
        return out
