"""Phase 8: centralised, deterministic, policy-driven decision engine (read-only).

Inputs are the outputs of Phases 3-7 (structured invoice, vendor verification, PO matching) plus
the ledger. Every rule that can safely run is evaluated even when an earlier rule already decides
the outcome, and every result is returned in the standard RuleResult shape.

Decision
  codes            = reason codes of every FAIL / WARNING rule (deduplicated, policy order)
  final decision   = highest severity present, priority from ap_policy.decision_priority
                     (REJECT > HOLD > APPROVE_WITH_NOTE > APPROVE)
  primary reason   = first code, in the policy's reason_codes order, among those of that severity
  pass codes       = ALL_CHECKS_PASSED / VALID_PARTIAL_INVOICE only when no other code is present
  completeness     = a rule required for approval that is NOT_EVALUATED never passes silently: when
                     nothing else holds the invoice, VALIDATION_INCOMPLETE (HOLD) is added
An LLM never takes part here: extraction output is data, and only these rules decide.
Technical failures (OCR / provider / timeouts) never reach this engine - the pipeline records
them as a failed run, not as a business REJECT.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import PurchaseOrder, Vendor
from app.schemas.invoice import StructuredInvoice
from app.schemas.validation import RuleFactory, RuleResult, s2, sq
from app.services.balances import BalanceService
from app.services.cumulative_billing import BillingResult, CumulativeBillingValidator
from app.services.duplicate_detection import DuplicateDetector, DuplicateResult
from app.services.financial_validation import FinancialValidation, FinancialValidator
from app.services.po_matching import POMatchResult
from app.services.policy import LoadedPolicy
from app.services.reason_codes import SEVERITY_RANK, sort_codes, summarize
from app.services.validation_context import ValidationContext
from app.services.vendor_verification import VendorVerificationResult
from app.utils.security import mask_account
from app.utils.timeutil import utcnow

@contextmanager
def _no_hook(name):
    yield {}


POLICY_FIELD_NAMES = {"gstin": "vendor_gstin", "tax_amount": "tax_total"}
APPROVING = ("APPROVE", "APPROVE_WITH_NOTE")
TOLERANCE_RULES = ("R-TOL-01", "R-TOL-02", "R-BIL-02", "R-BIL-03")

# deterministic next-action templates, keyed by reason code
ACTIONS = {
    "DUPLICATE_INVOICE": "Do not pay. Tell the vendor this invoice was already approved ({dup_ref}).",
    "VENDOR_BLOCKED": "Do not pay: the vendor is BLOCKED in the vendor master. Refer to Procurement / Compliance.",
    "UNKNOWN_VENDOR": "Do not pay. Route to Procurement for vendor onboarding if the supplier is genuine.",
    "PO_NOT_FOUND": "Ask the vendor for the correct PO number; no other PO is substituted automatically.",
    "PO_CANCELLED": "No authorisation exists on the cancelled PO; the requester must raise a new PO if the supply is genuine.",
    "PO_CLOSED": "No authorisation remains on the closed PO; the requester must raise a new PO if the supply is genuine.",
    "LOW_EXTRACTION_CONFIDENCE": "AP must verify {uncertain} against the document before re-processing.",
    "MISSING_INVOICE_NUMBER": "Ask the vendor to reissue the invoice with an invoice number.",
    "MISSING_INVOICE_DATE": "Ask the vendor to reissue the invoice with an invoice date.",
    "MISSING_GRAND_TOTAL": "Ask the vendor to reissue the invoice with a grand total.",
    "MISSING_CURRENCY": "Confirm the invoice currency with the vendor.",
    "MISSING_VENDOR_IDENTITY": "Identify the vendor (name or GSTIN) before processing.",
    "SUSPECTED_DUPLICATE": "Compare with {dup_ref}; confirm with the vendor whether this is a new bill before paying.",
    "BANK_DETAILS_CHANGED": "Independently verify the bank details by calling the vendor contact already on file. "
                            "Do not use the details printed on the invoice; the vendor master is not changed.",
    "VENDOR_IDENTITY_CONFLICT": "Confirm the vendor's identity (GSTIN vs name) with Procurement before processing.",
    "VENDOR_MATCH_UNCONFIRMED": "Confirm which master vendor issued the invoice (name only resembles one).",
    "INVALID_GSTIN": "Ask the vendor to confirm the GSTIN (possible typo / OCR error).",
    "PO_VENDOR_MISMATCH": "Confirm the correct PO with the requester; the cited PO belongs to another vendor.",
    "PO_ON_HOLD": "Wait until the PO hold is released ({po_reason}), then re-process.",
    "AMBIGUOUS_PO_MATCH": "Ask the vendor or requester which PO applies: {candidates}.",
    "MISSING_PO_REFERENCE": "Confirm the PO with the requester{suggestion}, or ask the vendor to cite it.",
    "CURRENCY_MISMATCH": "Request an invoice in the PO currency or a PO amendment.",
    "INVOICE_TOTAL_MISMATCH": "Request a corrected invoice: the printed totals do not add up.",
    "LINE_AMOUNT_MISMATCH": "Request a corrected invoice: a line amount is not quantity x unit price.",
    "TAX_TYPE_MISMATCH": "Request a corrected invoice with the GST type for the place of supply.",
    "TAX_AMOUNT_MISMATCH": "Request a corrected invoice: GST does not equal rate x taxable value.",
    "TAX_UNRESOLVED": "Ask the vendor to state the GST treatment (rate, or that prices include GST).",
    "LINE_NOT_ON_PO": "Confirm with the requester whether the line was ordered; obtain a PO amendment or a corrected invoice.",
    "UNIT_PRICE_MISMATCH": "Route to the requester for price acceptance (authorised procurement approval) or request a credit note.",
    "PO_BALANCE_EXCEEDED": "Obtain authorised procurement approval for a PO amendment, or request a corrected invoice.",
    "QUANTITY_EXCEEDED": "Obtain authorised procurement approval for the extra quantity, or request a corrected invoice.",
    "AMOUNT_VARIANCE_EXCEEDED": "Route to the requester for amount acceptance or request a corrected invoice / credit note.",
    "PARTIAL_BILLING_NOT_ALLOWED": "Ask the vendor to bill the full PO, or obtain approval to allow partial billing.",
    "BUNDLED_SCOPE_UNVERIFIED": "Ask the vendor for an itemised invoice matching the PO lines.",
    "APPROVAL_LIMIT_EXCEEDED": "Route to the Finance Controller for approval above the auto-approval limit.",
    "VALIDATION_INCOMPLETE": "AP must review the checks that could not be evaluated: {incomplete}.",
    "EXTRACTION_FAILED": "Re-process the document or enter the invoice manually.",
}
NOTES = {
    "TAX_INCLUSIVE_NORMALIZED": "Book the taxable value {taxable}, not the GST-inclusive gross.",
    "WITHIN_TOLERANCE": "Variances are within tolerance; inform the budget owner.",
    "BUNDLED_SCOPE_MATCH": "Approved on a header-level bundled match; allocation to PO lines recorded.",
    "CORRECTED_RESUBMISSION": "Corrected resubmission; earlier HOLD/REJECTED record(s) {superseded} superseded.",
}


class DecisionOutcome(BaseModel):
    outcome_type: str = "BUSINESS_DECISION"
    decision: str
    primary_reason_code: str
    reason_codes: list[str]
    invoice: dict
    vendor: dict
    purchase_order: dict
    validation_results: list[RuleResult]
    failed_rules: list[str]
    not_evaluated_rules: list[str]
    financial_comparison: dict
    duplicate: dict
    cumulative_billing: dict
    extraction: dict
    po_balance: dict
    metrics: dict
    explanation: str
    recommended_actions: list[str]
    next_action: str
    policy: dict
    processed_at: str
    persisted: bool = False
    ledger_invoice_id: str | None = None
    notes: list[str] = Field(default_factory=list)
    review_id: str | None = None            # manual-review case opened for a HOLD


class DecisionEngine:
    def __init__(self, policy: LoadedPolicy, balances: BalanceService):
        self.policy = policy
        self.balances = balances
        self.rf = RuleFactory(policy)
        self.financial = FinancialValidator(policy)
        self.duplicates = DuplicateDetector(policy)
        self.billing = CumulativeBillingValidator(policy)

    # ================================================================== context
    def build_context(self, session: Session, inv: StructuredInvoice, vres: VendorVerificationResult,
                      pres: POMatchResult, document_sha256: str | None) -> ValidationContext:
        vendor = session.get(Vendor, vres.vendor_id) if vres.identity_status == "VERIFIED" and vres.vendor_id else None
        po = session.get(PurchaseOrder, pres.po_id) if pres.status == "MATCHED" and pres.po_id else None
        ctx = ValidationContext(inv=inv, vendor_result=vres, vendor=vendor, po_result=pres, po=po,
                                document_sha256=document_sha256)
        if po is not None:
            ctx.po_balance = self.balances.po_balance(session, po)
            ctx.line_balances = self.balances.line_balances(session, po)
        return ctx

    # ================================================================== rule groups
    def _extraction_rules(self, inv: StructuredInvoice) -> list[RuleResult]:
        rf = self.rf
        crit = self.policy.raw().get("extraction", {}).get("critical_fields", [])
        uncertain = []
        for name in crit:
            if name == "line_items":
                if any(li.source_verified is False or "LOW_SOURCE_QUALITY" in li.warnings for li in inv.line_items):
                    uncertain.append("line_items")
            elif POLICY_FIELD_NAMES.get(name, name) in inv.uncertain_fields:
                uncertain.append(name)
        name = "Critical fields extracted with confidence"
        thr = {"min_field_confidence": s2(self.policy.model.extraction.min_field_confidence),
               "basis": "source verification of each value against the document text (not model self-confidence)"}
        if uncertain:
            return [rf.failed("R-EXT-01", name, "EXTRACTION", "LOW_EXTRACTION_CONFIDENCE",
                              f"Critical field(s) {uncertain} could not be confirmed against the document",
                              observed=uncertain, threshold=thr, evidence=inv.warnings)]
        return [rf.passed("R-EXT-01", name, "EXTRACTION", "Every critical field present was confirmed",
                          threshold=thr, evidence=[w for w in inv.warnings if w.startswith("FIELD_MISSING")])]

    def _mandatory_rules(self, inv: StructuredInvoice) -> list[RuleResult]:
        rf, out = self.rf, []
        mf = self.policy.raw().get("mandatory_fields", {})
        codes = mf.get("codes", {})
        for i, field in enumerate(mf.get("fields", []), 1):
            rid, name = f"R-MAN-{i:02d}", f"Mandatory field: {field}"
            code = codes.get(field)
            if field == "vendor_identity":
                present = bool(inv.fields["vendor_name"].raw or inv.fields["vendor_gstin"].raw)
                out.append(rf.passed(rid, name, "MANDATORY", "Vendor name or GSTIN present",
                                     observed={"vendor_name": inv.v("vendor_name"), "gstin": inv.v("vendor_gstin")})
                           if present else
                           rf.failed(rid, name, "MANDATORY", code, "Neither vendor name nor GSTIN is present"))
                continue
            f = inv.fields.get(field)
            if f is None or f.status == "MISSING":
                out.append(rf.failed(rid, name, "MANDATORY", code, f"{field} is absent from the invoice"))
            elif f.status == "UNPARSEABLE":
                out.append(rf.not_evaluated(rid, name, "MANDATORY",
                                            f"{field} is present but unreadable ({f.raw!r}); see R-EXT-01",
                                            observed=f.raw))
            else:
                out.append(rf.passed(rid, name, "MANDATORY", f"{field} present", observed=f.value))
        return out

    def _vendor_rules(self, ctx: ValidationContext) -> list[RuleResult]:
        rf, vres, out = self.rf, ctx.vendor_result, []
        status_code = {"CONFLICT": "VENDOR_IDENTITY_CONFLICT", "AMBIGUOUS": "VENDOR_MATCH_UNCONFIRMED",
                       "UNKNOWN": "UNKNOWN_VENDOR", "INSUFFICIENT_DATA": "MISSING_VENDOR_IDENTITY"}
        name = "Vendor identity resolved in vendor master"
        if vres.identity_status == "VERIFIED":
            out.append(rf.passed("R-VEN-01", name, "VENDOR",
                                 f"{vres.vendor_id} ({vres.legal_name}) via {vres.match_method}",
                                 observed={"vendor_id": vres.vendor_id, "method": vres.match_method},
                                 evidence=vres.evidence))
        else:
            out.append(rf.failed("R-VEN-01", name, "VENDOR", status_code.get(vres.identity_status, "UNKNOWN_VENDOR"),
                                 f"Vendor identity {vres.identity_status}",
                                 observed={"name": vres.name.get("raw"), "gstin": vres.gstin.get("normalized")},
                                 expected=[c.vendor_id for c in vres.candidates] or None, evidence=vres.evidence))
        used = {out[0].reason_code, "INVALID_GSTIN", "VENDOR_BLOCKED"}
        for code in vres.reason_codes:
            if code not in used:
                out.append(rf.failed("R-VEN-05", "Vendor is not the buyer / identity consistent", "VENDOR", code,
                                     "; ".join(vres.evidence[-1:]) or code, evidence=vres.evidence))
        name = "GSTIN structurally valid"
        g = vres.gstin
        if not g.get("present"):
            out.append(rf.not_applicable("R-VEN-02", name, "VENDOR", "No GSTIN printed; identity rests on the name",
                                         required_for_approval=False))
        elif "INVALID_GSTIN" in vres.reason_codes:
            out.append(rf.failed("R-VEN-02", name, "VENDOR", "INVALID_GSTIN",
                                 f"GSTIN {g.get('normalized')} fails "
                                 f"{'format' if not g.get('format_valid') else 'check-character'} validation",
                                 observed=g.get("normalized")))
        else:
            out.append(rf.passed("R-VEN-02", name, "VENDOR", "GSTIN format and check character valid",
                                 observed=g.get("normalized"),
                                 evidence=["Structural check only - not proof of live GST registration"]))
        name = "Vendor status allows payment"
        if not ctx.vendor_resolved:
            out.append(rf.not_evaluated("R-VEN-03", name, "VENDOR", f"Not evaluated: {ctx.blocked_reason('vendor')}",
                                        depends_on=["vendor"]))
        elif ctx.vendor.vendor_status == "BLOCKED":
            out.append(rf.failed("R-VEN-03", name, "VENDOR", "VENDOR_BLOCKED",
                                 f"{ctx.vendor.vendor_id} is BLOCKED: {ctx.vendor.status_reason}",
                                 observed="BLOCKED", expected="ACTIVE"))
        else:
            out.append(rf.passed("R-VEN-03", name, "VENDOR", f"{ctx.vendor.vendor_id} is {ctx.vendor.vendor_status}",
                                 observed=ctx.vendor.vendor_status, expected="ACTIVE"))
        out.append(self._bank_rule(ctx))
        return out

    def _bank_rule(self, ctx: ValidationContext) -> RuleResult:
        rf, name = self.rf, "Bank details match the verified vendor master"
        if not ctx.vendor_resolved:
            return rf.not_evaluated("R-VEN-04", name, "VENDOR", f"Skipped by policy: {ctx.blocked_reason('vendor')}",
                                    depends_on=["vendor"])
        v, inv = ctx.vendor, ctx.inv
        acct, ifsc = inv.v("bank_account_number"), inv.v("bank_ifsc")
        master = {"account_masked": mask_account(v.bank_account_number), "ifsc": v.bank_ifsc,
                  "account_holder": v.bank_account_holder, "bank_name": v.bank_name,
                  "last_verified_at": v.bank_last_verified_at.isoformat()}
        observed = {"account_masked": mask_account(acct), "ifsc": ifsc}
        ev = ["Account holder name is not extracted from invoices; payment would use the master account holder "
              f"'{v.bank_account_holder}'", "The vendor master is never updated from an invoice"]
        if not acct and not ifsc:
            return rf.passed("R-VEN-04", name, "VENDOR", "Invoice shows no bank details; master details apply",
                             observed=observed, expected=master, evidence=ev)
        diffs = []
        if acct and acct != v.bank_account_number:
            diffs.append("account number")
        if ifsc and ifsc != v.bank_ifsc:
            diffs.append("IFSC")
        if diffs:
            return rf.failed("R-VEN-04", name, "VENDOR", "BANK_DETAILS_CHANGED",
                             f"Invoice {' and '.join(diffs)} differ from the verified master "
                             f"(master {master['account_masked']} / {v.bank_ifsc}); verify by call-back",
                             observed=observed, expected=master, evidence=ev)
        missing = [k for k, val in (("account number", acct), ("IFSC", ifsc)) if not val]
        return rf.passed("R-VEN-04", name, "VENDOR",
                         "Bank details match the master" + (f" ({', '.join(missing)} not printed)" if missing else ""),
                         observed=observed, expected=master, evidence=ev)

    def _po_rules(self, ctx: ValidationContext) -> list[RuleResult]:
        rf, pres, out = self.rf, ctx.po_result, []
        po = ctx.po
        name = "PO reference present and exists"
        if pres.status == "MATCHED":
            out.append(rf.passed("R-PO-01", name, "PO", f"{pres.po_id} exists", observed=pres.po_reference_raw,
                                 expected=pres.po_id, evidence=[e for e in pres.evidence if "Bare PO" in e]))
        elif pres.status == "NOT_FOUND":
            out.append(rf.failed("R-PO-01", name, "PO", "PO_NOT_FOUND",
                                 f"Invoice cites {pres.po_reference_normalized}, which does not exist; no other PO is "
                                 "substituted", observed=pres.po_reference_raw))
        else:
            sugg = pres.suggested_po_id
            out.append(rf.failed("R-PO-01", name, "PO", "MISSING_PO_REFERENCE",
                                 "No PO reference on the invoice" + (f"; suggested {sugg} awaits human confirmation"
                                                                     if sugg else ""),
                                 observed=None, expected=pres.candidate_po_ids or None,
                                 evidence=[f"{c.po_id}: score {c.score} plausible={c.plausible} {c.components}"
                                           for c in pres.candidates]))
        name = "Unique PO candidate"
        if pres.status == "AMBIGUOUS":
            out.append(rf.failed("R-PO-06", name, "PO", "AMBIGUOUS_PO_MATCH",
                                 f"{len(pres.candidate_po_ids)} equally plausible POs: {', '.join(pres.candidate_po_ids)}; "
                                 "none selected", observed=pres.candidate_po_ids))
        else:
            out.append(rf.not_applicable("R-PO-06", name, "PO", "PO cited or a single candidate",
                                         required_for_approval=False))
        if po is None:
            for rid, n in (("R-PO-02", "PO owned by the vendor"), ("R-PO-03", "PO status allows billing"),
                           ("R-PO-04", "Invoice currency equals PO currency"), ("R-PO-05", "Invoice lines match PO lines")):
                out.append(rf.not_applicable(rid, n, "PO", "No confirmed PO (see R-PO-01)"))
            return out
        name = "PO owned by the vendor"
        if not ctx.vendor_resolved:
            out.append(rf.not_evaluated("R-PO-02", name, "PO", f"Skipped by policy: {ctx.blocked_reason('vendor')}",
                                        depends_on=["vendor"]))
        elif po.vendor_id != ctx.vendor.vendor_id:
            out.append(rf.failed("R-PO-02", name, "PO", "PO_VENDOR_MISMATCH",
                                 f"{po.po_id} belongs to {po.vendor_id}, not {ctx.vendor.vendor_id}",
                                 observed=po.vendor_id, expected=ctx.vendor.vendor_id))
        else:
            out.append(rf.passed("R-PO-02", name, "PO", f"{po.po_id} belongs to {po.vendor_id}"))
        name = "PO status allows billing"
        code = {"CLOSED": "PO_CLOSED", "CANCELLED": "PO_CANCELLED", "ON_HOLD": "PO_ON_HOLD"}.get(po.po_status)
        if code:
            out.append(rf.failed("R-PO-03", name, "PO", code, f"{po.po_id} is {po.po_status}"
                                 + (f": {po.status_reason}" if po.status_reason else ""), observed=po.po_status,
                                 expected=["OPEN", "PARTIALLY_BILLED"]))
        else:
            out.append(rf.passed("R-PO-03", name, "PO", f"{po.po_id} is {po.po_status}", observed=po.po_status))
        name = "Invoice currency equals PO currency"
        cur = ctx.inv.v("currency")
        if cur is None:
            out.append(rf.not_evaluated("R-PO-04", name, "PO", "Invoice currency missing", expected=po.currency))
        elif cur != po.currency:
            out.append(rf.failed("R-PO-04", name, "PO", "CURRENCY_MISMATCH",
                                 f"Invoice in {cur}, PO in {po.currency}; amount checks not evaluated",
                                 observed=cur, expected=po.currency))
        else:
            out.append(rf.passed("R-PO-04", name, "PO", f"Both in {cur}", observed=cur, expected=po.currency))
        out.append(self._line_rule(ctx))
        return out

    def _line_rule(self, ctx: ValidationContext) -> RuleResult:
        rf, pres, name = self.rf, ctx.po_result, "Invoice lines match PO lines"
        if not ctx.po_owned:
            return rf.not_evaluated("R-PO-05", name, "PO", f"Not evaluated: {ctx.blocked_reason('lines')}",
                                    depends_on=["vendor", "po"])
        ev = list(pres.evidence) + [f"line {m.invoice_line_no} -> {m.po_line_id} ({m.method}, {m.score})"
                                    for m in pres.line_matches if m.po_line_id]
        ev += [w for w in pres.warnings if "UOM" in w]
        mode = pres.matching_mode
        if mode == "BUNDLED_SCOPE":
            return rf.warning("R-PO-05", name, "PO", "BUNDLED_SCOPE_MATCH",
                              "Single bundled line matched at header level: scope alias, service period, HSN/SAC "
                              "and amount (= remaining PO subtotal) all agree", observed=pres.bundled_scope,
                              evidence=ev)
        if "BUNDLED_SCOPE_UNVERIFIED" in pres.reason_codes:
            failed = [k for k in ("scope_covers_all_remaining_lines", "period_matches", "hsn_matches",
                                  "amount_equals_remaining") if not (pres.bundled_scope or {}).get(k)]
            return rf.failed("R-PO-05", name, "PO", "BUNDLED_SCOPE_UNVERIFIED",
                             f"Bundled line cannot be tied to the PO scope (failed: {', '.join(failed)}); matching "
                             "totals alone is not enough", observed=pres.bundled_scope, evidence=ev)
        if mode == "HEADER_LEVEL":
            return rf.not_evaluated("R-PO-05", name, "PO", "No line items extracted; lines cannot be matched",
                                    evidence=ev)
        if pres.unmatched_invoice_lines or mode == "UNRESOLVED":
            return rf.failed("R-PO-05", name, "PO", "LINE_NOT_ON_PO",
                             f"Invoice line(s) {pres.unmatched_invoice_lines} match no PO line",
                             observed=pres.unmatched_invoice_lines, evidence=ev)
        return rf.passed("R-PO-05", name, "PO",
                         f"All {len(pres.line_matches)} invoice line(s) matched one-to-one to PO lines",
                         observed=len(pres.line_matches), evidence=ev)

    def _approval_rule(self, inv: StructuredInvoice) -> RuleResult:
        rf, name = self.rf, "Grand total within auto-approval limit"
        limit = self.policy.model.approval_limits.auto_approve_max_grand_total_inr
        g = inv.money("grand_total")
        if g is None:
            return rf.not_evaluated("R-APR-01", name, "APPROVAL", "Grand total missing", threshold=s2(limit))
        if g > limit:
            return rf.failed("R-APR-01", name, "APPROVAL", "APPROVAL_LIMIT_EXCEEDED",
                             f"Grand total {s2(g)} exceeds the auto-approval limit {s2(limit)}; Finance Controller "
                             "approval required", observed=s2(g), threshold=s2(limit))
        return rf.passed("R-APR-01", name, "APPROVAL", f"Grand total {s2(g)} <= {s2(limit)}", observed=s2(g),
                         threshold=s2(limit))

    def _within_tolerance_rule(self, rules: list[RuleResult], fin: FinancialValidation,
                               bill: BillingResult) -> RuleResult:
        rf, name = self.rf, "Variance summary"
        tol = [r for r in rules if r.rule_id in TOLERANCE_RULES]
        if any(r.status == "FAIL" for r in tol):
            return rf.not_applicable("R-TOL-05", name, "TOLERANCE", "Tolerance failures present",
                                     required_for_approval=False)
        if not any(r.status == "PASS" for r in tol):
            return rf.not_applicable("R-TOL-05", name, "TOLERANCE", "No tolerance check could run",
                                     required_for_approval=False)
        def nz(v):
            return v is not None and Decimal(v) != 0
        variances = {"unit_price_variance_percent": fin.metrics.get("unit_price_variance_percent"),
                     "amount_variance_percent": fin.metrics.get("amount_variance_percent"),
                     "quantity_variance_percent": bill.metrics.get("quantity_variance_percent"),
                     "authorization_overrun_percent": bill.metrics.get("authorization_overrun_percent")}
        nonzero = {k: v for k, v in variances.items() if nz(v)}
        if nonzero:
            return rf.warning("R-TOL-05", name, "TOLERANCE", "WITHIN_TOLERANCE",
                              f"Non-zero variance(s) {nonzero}, all within tolerance", observed=variances,
                              required_for_approval=False)
        return rf.passed("R-TOL-05", name, "TOLERANCE", "Zero variance on every evaluated check", observed=variances,
                         required_for_approval=False)

    # ================================================================== evaluate
    def field_rules(self, inv: StructuredInvoice) -> list[RuleResult]:
        """Extraction-confidence and mandatory-field rules (need only the extracted invoice)."""
        return self._extraction_rules(inv) + self._mandatory_rules(inv)

    def evaluate(self, session: Session, inv: StructuredInvoice, vres: VendorVerificationResult,
                 pres: POMatchResult, *, document_sha256: str | None = None, document_id: str | None = None,
                 extraction: dict | None = None, stage_hook=None) -> tuple[DecisionOutcome, ValidationContext,
                                                                         BillingResult, DuplicateResult]:
        """stage_hook(name) -> context manager yielding a dict; the engine stores what that stage produced
        under 'rules' / 'data'. It lets the workflow time and report each real stage; it cannot change
        any result (the dict is written by the engine, never read back)."""
        hook = stage_hook or _no_hook
        ctx = self.build_context(session, inv, vres, pres, document_sha256)
        rules: list[RuleResult] = self.field_rules(inv)
        with hook("FINANCIAL_VALIDATION") as h:
            fin = self.financial.validate(ctx)
            rules += fin.rules
            h.update(rules=fin.rules, data={"amounts": fin.amounts, "metrics": fin.metrics,
                                            "tax_basis": fin.tax_basis})
        with hook("DUPLICATE_DETECTION") as h:
            d = inv.v("invoice_date")
            dup = self.duplicates.check(session, vendor_id=ctx.vendor.vendor_id if ctx.vendor_resolved else None,
                                        invoice_number_raw=inv.v("invoice_number"),
                                        invoice_date=date.fromisoformat(d) if d else None,
                                        grand_total=inv.money("grand_total"), document_sha256=document_sha256)
            rules += dup.rules
            h.update(rules=dup.rules, data={"classification": dup.classification,
                                            "matches": [m.invoice_id for m in dup.matches],
                                            "other_vendor_same_number": dup.other_vendor_same_number,
                                            "supersedes": dup.supersedes})
        with hook("CUMULATIVE_BILLING") as h:
            bill = self.billing.validate(ctx, fin)
            rules += bill.rules
            h.update(rules=bill.rules, data={"amounts": bill.amounts, "is_partial": bill.is_partial,
                                             "projected_po_status": bill.projected_po_status,
                                             "allocation_method": bill.allocation_method, "metrics": bill.metrics})
        with hook("POLICY_CHECKS") as h:
            policy_rules = self._vendor_rules(ctx) + self._po_rules(ctx) + [self._approval_rule(inv)]
            rules += policy_rules
            rules.append(self._within_tolerance_rule(rules, fin, bill))
            h.update(rules=policy_rules + rules[-1:], data={})
        with hook("DECISION") as h:
            codes = sort_codes([r.reason_code for r in rules if r.status in ("FAIL", "WARNING") and r.reason_code],
                               self.policy)
            severity, _ = summarize(codes, self.policy)
            incomplete = [r.rule_id for r in rules if r.status == "NOT_EVALUATED" and r.required_for_approval]
            gate = "Every check required for approval was evaluated"
            if SEVERITY_RANK[severity] < SEVERITY_RANK["HOLD"] and incomplete:
                rules.append(self.rf.failed("R-GATE-01", "Validation completeness", "GATE", "VALIDATION_INCOMPLETE",
                                            f"Rule(s) {incomplete} could not be evaluated; an invoice is never "
                                            "approved on unchecked data", observed=incomplete))
                codes = sort_codes(codes + ["VALIDATION_INCOMPLETE"], self.policy)
            else:
                rules.append(self.rf.passed("R-GATE-01", "Validation completeness", "GATE",
                                            gate if not incomplete else
                                            f"Not-evaluated rule(s) {incomplete} are explained by other findings",
                                            observed=incomplete))
            if not codes:
                codes = ["VALID_PARTIAL_INVOICE" if bill.is_partial else "ALL_CHECKS_PASSED"]
            decision, primary = summarize(codes, self.policy)
            outcome = self._outcome(ctx, inv, rules, codes, decision, primary, fin, dup, bill, document_id,
                                    extraction or {})
            h.update(rules=rules[-1:], data={"decision": decision, "primary_reason_code": primary,
                                             "reason_codes": codes})
        return outcome, ctx, bill, dup

    # ================================================================== explainable output
    def _outcome(self, ctx, inv, rules, codes, decision, primary, fin, dup, bill, document_id,
                 extraction) -> DecisionOutcome:
        vres, pres, po = ctx.vendor_result, ctx.po_result, ctx.po
        failed = [r for r in rules if r.status == "FAIL"]
        notes = [r for r in rules if r.status == "WARNING"]
        bal = ctx.po_balance
        approving = decision in APPROVING
        before = None if bal is None else {
            "po_id": bal.po_id, "po_status": bal.po_status, "authorised_subtotal": s2(bal.authorized_subtotal),
            "committed": s2(bal.committed_amount), "remaining_authorisation": s2(bal.remaining_authorization),
            "available_balance": s2(bal.available_balance),
            "line_quantities": {k: {"ordered": sq(lb.ordered_quantity),
                                    "committed": sq(lb.committed_quantity),
                                    "remaining": sq(lb.remaining_quantity)}
                                for k, lb in ctx.line_balances.items()}}
        proposed = None
        if before is not None:
            if approving and bill.evaluated:
                proposed = {"committed": bill.amounts.get("projected_commitment"),
                            "remaining_authorisation": bill.amounts.get("projected_remaining"),
                            "po_status": bill.projected_po_status,
                            "line_quantities": {lp.po_line_id: {"committed": lp.projected_quantity,
                                                                "remaining": lp.remaining_quantity_after}
                                                for lp in bill.lines},
                            "note": "Applied only when the decision is persisted"}
            else:
                proposed = {"committed": before["committed"], "remaining_authorisation": before["remaining_authorisation"],
                            "po_status": before["po_status"], "note": f"No change: {decision} does not consume "
                                                                      "PO authorisation"}
        dup_ref = ", ".join(f"{m.invoice_id} ({m.status}, {m.invoice_number_raw}, {m.invoice_date})"
                            for m in dup.matches if m.consumes_authorisation) or "earlier invoice"
        fmt = {"dup_ref": dup_ref, "uncertain": next((r.observed for r in rules if r.rule_id == "R-EXT-01"
                                                       and r.status == "FAIL"), []),
               "po_reason": po.status_reason if po is not None else "", "candidates": ", ".join(pres.candidate_po_ids),
               "suggestion": f" (suggested {pres.suggested_po_id})" if pres.suggested_po_id else "",
               "incomplete": [r.rule_id for r in rules if r.status == "NOT_EVALUATED" and r.required_for_approval],
               "taxable": fin.subtotal_ex_gst, "superseded": dup.supersedes}
        actions = [ACTIONS[c].format(**fmt) for c in codes if c in ACTIONS]
        note_lines = [NOTES[c].format(**fmt) for c in codes if c in NOTES]
        if approving:
            next_action = ("Eligible for the payment workflow (approval is not payment execution)."
                           + (" " + " ".join(note_lines) if note_lines else ""))
        else:
            next_action = actions[0] if actions else "Manual review."

        who = f"{vres.vendor_id} ({vres.legal_name}) via {vres.match_method}" if vres.vendor_id else \
            f"not resolved ({vres.identity_status})"
        po_txt = (f"{pres.po_id} ({pres.matching_mode})" if pres.status == "MATCHED" else
                  {"SUGGESTED": f"none cited; suggested {pres.suggested_po_id} (unconfirmed)",
                   "AMBIGUOUS": f"none cited; ambiguous between {', '.join(pres.candidate_po_ids)}",
                   "NOT_FOUND": f"{pres.po_reference_normalized} does not exist"}.get(pres.status, "none"))
        parts = [f"Decision {decision} (primary reason {primary}).", f"Vendor: {who}.", f"PO: {po_txt}."]
        if failed:
            parts.append("Failed checks: " + " | ".join(f"{r.rule_id} {r.reason_code}: {r.message}" for r in failed) + ".")
        if notes:
            parts.append("Notes: " + " | ".join(f"{r.reason_code}: {r.message}" for r in notes) + ".")
        ne = [r for r in rules if r.status == "NOT_EVALUATED"]
        if ne:
            parts.append("Not evaluated: " + ", ".join(f"{r.rule_id} ({r.message})" for r in ne) + ".")
        if before:
            parts.append(f"PO balance before: available {before['available_balance']} of {before['authorised_subtotal']}"
                         f"; proposed after: {proposed['remaining_authorisation']} ({proposed['po_status']}).")
        if not failed:
            parts.append("All evaluated checks passed.")

        metrics = {**fin.metrics, **bill.metrics,
                   "balance_before": before["available_balance"] if before else None}
        return DecisionOutcome(
            decision=decision, primary_reason_code=primary, reason_codes=codes,
            invoice={"invoice_number_raw": inv.v("invoice_number"),
                     "invoice_number_normalized": inv.invoice_number_normalized, "invoice_date": inv.v("invoice_date"),
                     "currency": inv.v("currency"), "subtotal_printed": inv.v("subtotal"),
                     "subtotal_ex_gst": fin.subtotal_ex_gst, "gst_total": inv.v("tax_total"),
                     "grand_total": inv.v("grand_total"), "po_reference_raw": inv.fields["po_reference"].raw,
                     "document_id": document_id, "document_sha256": ctx.document_sha256},
            vendor={"identity_status": vres.identity_status, "vendor_id": vres.vendor_id,
                    "legal_name": vres.legal_name, "vendor_status": vres.vendor_status,
                    "match_method": vres.match_method, "printed_name": vres.name.get("raw"),
                    "gstin": vres.gstin.get("normalized")},
            purchase_order={"status": pres.status, "po_id": pres.po_id, "suggested_po_id": pres.suggested_po_id,
                            "candidate_po_ids": pres.candidate_po_ids, "matching_mode": pres.matching_mode,
                            "po_status": po.po_status if po is not None else None},
            validation_results=rules, failed_rules=[r.rule_id for r in failed],
            not_evaluated_rules=[r.rule_id for r in ne],
            financial_comparison={**fin.amounts, "lines": [nl.model_dump() for nl in fin.lines],
                                  "tax_basis": fin.tax_basis},
            duplicate=dup.model_dump(exclude={"rules"}),
            cumulative_billing=bill.model_dump(exclude={"rules"}),
            extraction={"warnings": inv.warnings, "uncertain_fields": inv.uncertain_fields, **extraction},
            po_balance={"before": before, "proposed_after": proposed, "actual_after": None},
            metrics=metrics, explanation=" ".join(parts), recommended_actions=actions or note_lines,
            next_action=next_action,
            policy={"version": self.policy.version, "sha256": self.policy.sha256},
            processed_at=utcnow().isoformat(), notes=note_lines)
