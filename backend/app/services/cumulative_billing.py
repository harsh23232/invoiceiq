"""Phase 7b: partial billing and cumulative authorisation (read-only projection).

All figures come from the ledger (APPROVED/PAID rows consume; HOLD/REJECTED never do, and a row
moving APPROVED -> PAID is one row, so it is never counted twice):
    authorised_subtotal      PO subtotal (excl. GST - policy authorization_basis)
    committed_before         sum of consuming ledger rows on the PO
    available_before         authorised - committed (0 for CLOSED / CANCELLED)
    current_invoice          this invoice's ex-GST taxable value
    projected_commitment     committed_before + current_invoice
    projected_remaining      authorised - projected_commitment
Same per PO line for quantities.

Rules
  R-BIL-01 partial billing     a PO line left under-billed after this invoice -> partial;
                               needs partial_billing_allowed                   PARTIAL_BILLING_NOT_ALLOWED
  R-BIL-02 cumulative quantity previously billed + billed <= ordered x (1 + qty tolerance)  QUANTITY_EXCEEDED
  R-BIL-03 cumulative amount   committed + invoice <= PO subtotal + min(pct x PO, abs)       PO_BALANCE_EXCEEDED
The cumulative band is one band per PO lifetime, so repeated small deviations cannot add up past
it. Nothing here writes: `allocation` and `projected` are applied only by the Phase 8 recorder
after an APPROVE / APPROVE_WITH_NOTE decision.

Bundled invoices: the only allocation used is the policy's bundled rule - the invoice subtotal
equals the remaining PO subtotal, so each remaining PO line is billed its remaining quantity at
the PO price. No other split is ever invented; header-level invoices without lines get no
allocation (and therefore cannot be approved).
"""
from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field

from app.schemas.validation import RuleFactory, RuleResult, s2, sq
from app.services.financial_validation import FinancialValidation
from app.services.policy import LoadedPolicy
from app.services.validation_context import ValidationContext

HUNDRED = Decimal(100)
ZERO = Decimal(0)


class LineAllocation(BaseModel):
    po_line_id: str
    invoice_line_no: int | None
    description: str
    billed_quantity: str
    unit_price_ex_gst: str
    subtotal: str
    gst_rate: str
    method: str                     # LINE_MATCH | BUNDLED_FULL_REMAINING_SCOPE


class LineProjection(BaseModel):
    po_line_id: str
    ordered_quantity: str
    committed_quantity_before: str
    billed_quantity: str
    projected_quantity: str
    quantity_cap: str
    remaining_quantity_after: str
    overage_percent: str
    within_limit: bool


class BillingResult(BaseModel):
    evaluated: bool
    rules: list[RuleResult] = Field(default_factory=list)
    po_id: str | None = None
    partial_billing_allowed: bool | None = None
    is_partial: bool | None = None
    amounts: dict = Field(default_factory=dict)
    lines: list[LineProjection] = Field(default_factory=list)
    allocation: list[LineAllocation] = Field(default_factory=list)
    allocation_method: str | None = None
    projected_po_status: str | None = None
    metrics: dict = Field(default_factory=dict)
    evidence: list[str] = Field(default_factory=list)


class CumulativeBillingValidator:
    def __init__(self, policy: LoadedPolicy):
        self.policy = policy
        self.rf = RuleFactory(policy)
        t = policy.model.tolerances
        self.qty_pct = t.quantity.max_cumulative_overage_pct
        # policy cumulative_po_amount: "po_subtotal + min(2% of po_subtotal, 10000.00)" - the same limits as
        # tolerances.invoice_amount, read from there rather than hard-coded
        self.band_pct, self.band_abs = t.invoice_amount.max_pct, t.invoice_amount.max_abs_inr

    def validate(self, ctx: ValidationContext, fin: FinancialValidation) -> BillingResult:
        rf = self.rf
        blocked = ctx.blocked_reason("balance")
        names = {"R-BIL-01": "Partial billing permitted", "R-BIL-02": "Cumulative quantity within authorisation",
                 "R-BIL-03": "Cumulative amount within PO authorisation"}
        if blocked:
            return BillingResult(evaluated=False, po_id=ctx.po.po_id if ctx.po else None, rules=[
                rf.not_evaluated(rid, n, "BILLING", f"Not evaluated: {blocked}", depends_on=["po", "vendor"])
                for rid, n in names.items()])
        po, bal, lbal = ctx.po, ctx.po_balance, ctx.line_balances
        mode = ctx.po_result.matching_mode
        out = BillingResult(evaluated=True, po_id=po.po_id, partial_billing_allowed=po.partial_billing_allowed)
        po_lines = {pl.po_line_id: pl for pl in po.lines}

        # ------------------------------------------------------------ allocation (what this invoice bills)
        alloc: list[LineAllocation] = []
        if mode == "LINE_LEVEL":
            matched = [nl for nl in fin.lines if nl.po_line_id]
            if matched and all(nl.quantity and nl.unit_price_ex_gst and nl.taxable_amount for nl in matched):
                for nl in matched:
                    pl = po_lines[nl.po_line_id]
                    alloc.append(LineAllocation(po_line_id=pl.po_line_id, invoice_line_no=nl.invoice_line_no,
                                                description=nl.description or pl.description,
                                                billed_quantity=nl.quantity, unit_price_ex_gst=nl.unit_price_ex_gst,
                                                subtotal=nl.taxable_amount, gst_rate=s2(pl.tax_rate),
                                                method="LINE_MATCH"))
                out.allocation_method = "LINE_MATCH"
        elif mode == "BUNDLED_SCOPE" and ctx.po_result.bundled_scope and ctx.po_result.bundled_scope.get("passed"):
            desc = ctx.inv.line_items[0].description if ctx.inv.line_items else po.description
            for pl in po.lines:
                lb = lbal[pl.po_line_id]
                if lb.remaining_quantity > 0:
                    alloc.append(LineAllocation(po_line_id=pl.po_line_id, invoice_line_no=1, description=desc or "",
                                                billed_quantity=sq(lb.remaining_quantity),
                                                unit_price_ex_gst=s2(pl.unit_price),
                                                subtotal=s2(lb.remaining_quantity * pl.unit_price),
                                                gst_rate=s2(pl.tax_rate), method="BUNDLED_FULL_REMAINING_SCOPE"))
            out.allocation_method = "BUNDLED_FULL_REMAINING_SCOPE"
            out.evidence.append("Bundled line allocated to every remaining PO line at its remaining quantity and PO "
                                "price - valid only because the invoice subtotal equals the remaining PO subtotal "
                                "and the scope/period/HSN checks passed")
        out.allocation = alloc
        billed_qty = {a.po_line_id: Decimal(a.billed_quantity) for a in alloc}

        # ------------------------------------------------------------ R-BIL-02 cumulative quantity
        qmax = None
        if not alloc:
            out.rules.append(rf.not_evaluated("R-BIL-02", names["R-BIL-02"], "BILLING",
                                              f"No supported allocation of invoice quantities to PO lines (mode {mode})",
                                              threshold={"max_cumulative_overage_pct": s2(self.qty_pct)}))
        else:
            bad, ev = [], []
            for pl in po.lines:
                lb = lbal[pl.po_line_id]
                billed = billed_qty.get(pl.po_line_id, ZERO)
                proj = lb.committed_quantity + billed
                cap = pl.ordered_quantity * (1 + self.qty_pct / HUNDRED)
                over = max(ZERO, proj - pl.ordered_quantity) / pl.ordered_quantity * HUNDRED
                ok = proj <= cap
                out.lines.append(LineProjection(
                    po_line_id=pl.po_line_id, ordered_quantity=sq(pl.ordered_quantity),
                    committed_quantity_before=sq(lb.committed_quantity), billed_quantity=sq(billed),
                    projected_quantity=sq(proj), quantity_cap=sq(cap),
                    remaining_quantity_after=sq(pl.ordered_quantity - proj), overage_percent=s2(over), within_limit=ok))
                if pl.po_line_id in billed_qty:
                    qmax = over if qmax is None else max(qmax, over)
                    ev.append(f"{pl.po_line_id}: {sq(lb.committed_quantity)} billed before + {sq(billed)} now = "
                              f"{sq(proj)} vs ordered {sq(pl.ordered_quantity)} (cap {sq(cap)}; overage {s2(over)}%)")
                    if not ok:
                        bad.append(pl.po_line_id)
            thr = {"max_cumulative_overage_pct": s2(self.qty_pct)}
            if bad:
                out.rules.append(rf.failed("R-BIL-02", names["R-BIL-02"], "BILLING", "QUANTITY_EXCEEDED",
                                           f"Cumulative quantity on {bad} exceeds ordered quantity + {s2(self.qty_pct)}%",
                                           observed=s2(qmax), expected="0.00", threshold=thr, evidence=ev))
            else:
                out.rules.append(rf.passed("R-BIL-02", names["R-BIL-02"], "BILLING",
                                           f"Cumulative quantities within limits (max overage {s2(qmax)}%)",
                                           observed=s2(qmax), threshold=thr, evidence=ev))

        # ------------------------------------------------------------ R-BIL-03 cumulative amount
        cur = Decimal(fin.subtotal_ex_gst) if fin.subtotal_ex_gst else None
        auth = bal.authorized_subtotal
        band = min(auth * self.band_pct / HUNDRED, self.band_abs)
        cap = auth + band
        overrun_pct = None
        out.amounts = {"authorised_subtotal": s2(auth), "committed_before": s2(bal.committed_amount),
                       "remaining_authorisation_before": s2(bal.remaining_authorization),
                       "available_balance_before": s2(bal.available_balance), "cumulative_band": s2(band),
                       "cumulative_cap": s2(cap), "current_invoice_ex_gst": s2(cur)}
        if cur is None:
            out.rules.append(rf.not_evaluated("R-BIL-03", names["R-BIL-03"], "BILLING",
                                              "Invoice ex-GST subtotal could not be determined",
                                              threshold={"cumulative_cap": s2(cap)}))
        else:
            proj = bal.committed_amount + cur
            overrun = max(ZERO, proj - auth)
            overrun_pct = overrun / auth * HUNDRED if auth else ZERO
            out.amounts.update({"projected_commitment": s2(proj), "projected_remaining": s2(auth - proj),
                                "authorisation_overrun": s2(overrun), "authorisation_overrun_percent": s2(overrun_pct),
                                "band_used_after": s2(overrun), "band_remaining_after": s2(max(ZERO, band - overrun))})
            thr = {"cumulative_cap": s2(cap), "band": s2(band), "band_rule": f"min({s2(self.band_pct)}% of PO, "
                   f"{s2(self.band_abs)}) once per PO lifetime"}
            ev = [f"committed {s2(bal.committed_amount)} + this invoice {s2(cur)} = {s2(proj)} vs authorised "
                  f"{s2(auth)} + band {s2(band)} = cap {s2(cap)}"]
            if proj > cap:
                out.rules.append(rf.failed("R-BIL-03", names["R-BIL-03"], "BILLING", "PO_BALANCE_EXCEEDED",
                                           f"Cumulative billing {s2(proj)} would exceed the PO cap {s2(cap)} "
                                           f"(available before: {s2(bal.available_balance)})",
                                           observed=s2(proj), expected=s2(auth), threshold=thr, evidence=ev))
            else:
                out.rules.append(rf.passed("R-BIL-03", names["R-BIL-03"], "BILLING",
                                           f"Cumulative billing {s2(proj)} within cap {s2(cap)}"
                                           + (f" (uses {s2(overrun)} of the {s2(band)} band)" if overrun else ""),
                                           observed=s2(proj), expected=s2(auth), threshold=thr, evidence=ev))

        # ------------------------------------------------------------ R-BIL-01 partial billing
        if not alloc:
            out.rules.append(rf.not_evaluated("R-BIL-01", names["R-BIL-01"], "BILLING",
                                              "Without a line allocation it cannot be determined whether the PO "
                                              "remains under-billed"))
        else:
            under = [lp.po_line_id for lp in out.lines if Decimal(lp.projected_quantity) < Decimal(lp.ordered_quantity)]
            out.is_partial = bool(under)
            out.projected_po_status = "PARTIALLY_BILLED" if under else "CLOSED"
            ev = [f"after this invoice, under-billed PO lines: {under or 'none'}; partial_billing_allowed="
                  f"{po.partial_billing_allowed}"]
            if under and not po.partial_billing_allowed:
                out.rules.append(rf.failed("R-BIL-01", names["R-BIL-01"], "BILLING", "PARTIAL_BILLING_NOT_ALLOWED",
                                           f"Invoice leaves {under} under-billed but {po.po_id} does not allow "
                                           "partial billing", observed=under, expected="every PO line fully billed",
                                           evidence=ev))
            else:
                out.rules.append(rf.passed("R-BIL-01", names["R-BIL-01"], "BILLING",
                                           ("Partial invoice on a PO that allows partial billing" if under
                                            else "Invoice completes the PO"), observed=under, evidence=ev))
        out.metrics = {"quantity_variance_percent": s2(qmax), "authorization_overrun_percent": s2(overrun_pct),
                       "cumulative_after": out.amounts.get("projected_commitment"),
                       "cumulative_cap": out.amounts.get("cumulative_cap")}
        return out
