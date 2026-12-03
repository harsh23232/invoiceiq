"""Phase 6: deterministic financial validation (arithmetic, tax, price/amount tolerances).

All arithmetic is Decimal. Printed values are never corrected: the service keeps three views
of the money side by side -
    printed     what the invoice says
    calculated  what the invoice's own numbers add up to (qty x price, subtotal + GST, ...)
    authorised  what the PO allows for the quantities billed (billed qty x PO price, PO GST rate)
Limits come from ap_policy.json (tolerances.*, tax.*); none are hard-coded.

Rules
  R-ARI-01 line amount         qty x unit price vs line amount (rounding tolerance)    LINE_AMOUNT_MISMATCH
  R-ARI-02 lines vs header     sum(lines) vs subtotal (grand total when GST-inclusive) INVOICE_TOTAL_MISMATCH
  R-ARI-03 grand total         subtotal + GST vs printed grand total                   INVOICE_TOTAL_MISMATCH
  R-TAX-01 tax treatment       exclusive / inclusive (normalised) / unresolved        TAX_UNRESOLVED, TAX_INCLUSIVE_NORMALIZED
  R-TAX-02 tax type            CGST+SGST intra-state vs IGST inter-state              TAX_TYPE_MISMATCH
  R-TAX-03 tax amounts         component = rate x taxable value; total vs PO rates    TAX_AMOUNT_MISMATCH
  R-TOL-01 unit price          per matched line, pct AND absolute impact              UNIT_PRICE_MISMATCH
  R-TOL-02 invoice amount      subtotal ex-GST vs billed qty x PO price               AMOUNT_VARIANCE_EXCEEDED
Tax-inclusive prices are normalised to ex-GST with the PO line's GST rate (or, without a PO
line, the rate printed on the invoice); a missing rate is never assumed -> TAX_UNRESOLVED.
Cumulative quantity / authorisation checks are Phase 7 (cumulative_billing.py).
"""
from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field

from app.schemas.validation import RuleFactory, RuleResult, q2, s2, sq
from app.services.policy import LoadedPolicy
from app.services.validation_context import ValidationContext

HUNDRED = Decimal(100)
ZERO = Decimal(0)
INTRA_TYPES = {"CGST", "SGST"}
INTER_TYPES = {"IGST"}


def _d(v) -> Decimal | None:
    return Decimal(v) if v not in (None, "") else None


class NormalizedLine(BaseModel):
    invoice_line_no: int
    po_line_id: str | None
    description: str | None
    quantity: str | None
    uom_compatible: bool | None = None
    unit_price_printed: str | None
    gst_rate_used: str | None = None
    gst_rate_source: str | None = None        # PO_LINE | INVOICE_COMPONENTS | NOT_NEEDED
    unit_price_ex_gst: str | None = None
    amount_printed: str | None
    taxable_amount: str | None = None
    po_unit_price: str | None = None
    expected_amount: str | None = None        # billed qty x PO unit price
    unit_price_variance_pct: str | None = None
    unit_price_impact: str | None = None
    within_tolerance: bool | None = None
    notes: list[str] = Field(default_factory=list)


class FinancialValidation(BaseModel):
    rules: list[RuleResult]
    tax_basis: dict
    lines: list[NormalizedLine]
    amounts: dict
    subtotal_ex_gst: str | None               # basis for every authorisation comparison
    subtotal_ex_gst_source: str | None
    expected_subtotal: str | None
    metrics: dict


class FinancialValidator:
    def __init__(self, policy: LoadedPolicy):
        self.policy = policy
        self.rf = RuleFactory(policy)
        t = policy.model.tolerances
        self.rounding = t.arithmetic_rounding_inr
        self.price_pct, self.price_abs = t.unit_price.max_pct, t.unit_price.max_abs_impact_inr
        self.amt_pct, self.amt_abs = t.invoice_amount.max_pct, t.invoice_amount.max_abs_inr

    # ------------------------------------------------------------------ helpers
    def _components(self, inv):
        out = []
        for c in inv.tax_components:
            typ = (c.type or "").upper().strip() or None
            out.append((typ, _d(c.rate), _d(c.amount)))
        return out

    def _printed_rate(self, comps) -> Decimal | None:
        """Combined GST rate printed on the invoice (CGST 9 + SGST 9 = 18), if every component has one."""
        if comps and all(r is not None for _, r, _ in comps):
            return sum((r for _, r, _ in comps), ZERO)
        return None

    # ------------------------------------------------------------------ main
    def validate(self, ctx: ValidationContext) -> FinancialValidation:
        inv, rf, rnd = ctx.inv, self.rf, self.rounding
        rules: list[RuleResult] = []
        lines = inv.line_items
        sub, grand = inv.money("subtotal"), inv.money("grand_total")
        tax_field = inv.fields.get("tax_total")
        tax_printed = inv.money("tax_total") if tax_field and tax_field.status == "FOUND" else None
        comps = self._components(inv)
        comp_amounts = [a for _, _, a in comps]
        comp_sum = sum(comp_amounts, ZERO) if comps and all(a is not None for a in comp_amounts) else None
        inclusive = inv.tax_inclusive is True
        printed_rate = self._printed_rate(comps)
        matches = {m.invoice_line_no: m for m in ctx.po_result.line_matches if m.po_line_id} \
            if ctx.po_owned else {}
        po_lines = {pl.po_line_id: pl for pl in ctx.po.lines} if ctx.po is not None else {}

        # ---------------------------------------------------------- normalised lines
        norm: list[NormalizedLine] = []
        for li in lines:
            m = matches.get(li.line_no)
            pl = po_lines.get(m.po_line_id) if m else None
            nl = NormalizedLine(invoice_line_no=li.line_no, po_line_id=pl.po_line_id if pl else None,
                                description=li.description, quantity=li.quantity,
                                uom_compatible=m.uom_compatible if m else None,
                                unit_price_printed=li.unit_price, amount_printed=li.amount,
                                po_unit_price=s2(pl.unit_price) if pl else None)
            price, amount, qty = _d(li.unit_price), _d(li.amount), _d(li.quantity)
            rate, src = None, None
            if inclusive:
                if pl is not None:
                    rate, src = pl.tax_rate, "PO_LINE"
                elif printed_rate is not None:
                    rate, src = printed_rate, "INVOICE_COMPONENTS"
            else:
                src = "NOT_NEEDED"
            nl.gst_rate_used, nl.gst_rate_source = s2(rate), src
            if not inclusive:
                nl.unit_price_ex_gst = s2(price) if price is not None else None
                nl.taxable_amount = s2(amount) if amount is not None else None
            elif rate is not None:
                div = 1 + rate / HUNDRED
                nl.unit_price_ex_gst = s2(price / div) if price is not None else None
                nl.taxable_amount = s2(amount / div) if amount is not None else None
                nl.notes.append(f"GST-inclusive price {li.unit_price} / {1 + rate / HUNDRED} = {nl.unit_price_ex_gst}")
            else:
                nl.notes.append("GST-inclusive price but no GST rate available: not normalised")
            if pl is not None and qty is not None:
                nl.expected_amount = s2(qty * pl.unit_price)
            norm.append(nl)

        # ---------------------------------------------------------- taxable value (ex-GST subtotal)
        sum_lines = sum((_d(li.amount) for li in lines), ZERO) if lines and all(
            li.amount is not None for li in lines) else None
        taxable, taxable_src = None, None
        if not inclusive:
            if sub is not None:
                taxable, taxable_src = sub, "PRINTED_SUBTOTAL"
            elif sum_lines is not None:
                taxable, taxable_src = sum_lines, "SUM_OF_LINE_AMOUNTS"
        else:
            groups: dict[Decimal, Decimal] = {}
            ok = bool(lines)
            for li, nl in zip(lines, norm):
                if nl.gst_rate_used is None or li.amount is None:
                    ok = False
                    break
                r = Decimal(nl.gst_rate_used)
                groups[r] = groups.get(r, ZERO) + Decimal(li.amount)
            if ok:
                # policy tax.inclusive: taxable value = gross / (1 + rate), rounded half-up to paise (per rate)
                taxable = sum((q2(g / (1 + r / HUNDRED)) for r, g in groups.items()), ZERO)
                taxable_src = "NORMALISED_FROM_GST_INCLUSIVE_LINES"
            elif not lines and printed_rate is not None and grand is not None:
                taxable, taxable_src = q2(grand / (1 + printed_rate / HUNDRED)), "NORMALISED_FROM_GRAND_TOTAL"

        # ---------------------------------------------------------- R-ARI-01 line arithmetic
        name = "Line amount = quantity x unit price"
        if not lines:
            rules.append(rf.not_evaluated("R-ARI-01", name, "ARITHMETIC", "No line items were extracted",
                                          depends_on=["line_items"]))
        else:
            bad, incomplete, ev = [], [], []
            for li in lines:
                q, p, a = _d(li.quantity), _d(li.unit_price), _d(li.amount)
                if None in (q, p, a):
                    incomplete.append(li.line_no)
                    continue
                diff = q * p - a
                ev.append(f"line {li.line_no}: {sq(q)} x {li.unit_price} = {s2(q * p)} vs printed {li.amount} "
                          f"(diff {s2(diff)})")
                if abs(diff) > rnd:
                    bad.append(li.line_no)
            if bad:
                rules.append(rf.failed("R-ARI-01", name, "ARITHMETIC", "LINE_AMOUNT_MISMATCH",
                                       f"Line(s) {bad} do not equal quantity x unit price within Rs {rnd}",
                                       observed=bad, threshold=s2(rnd), evidence=ev))
            elif incomplete:
                rules.append(rf.not_evaluated("R-ARI-01", name, "ARITHMETIC",
                                              f"Line(s) {incomplete} lack quantity, unit price or amount",
                                              evidence=ev))
            else:
                rules.append(rf.passed("R-ARI-01", name, "ARITHMETIC",
                                       f"All {len(lines)} line amounts equal quantity x unit price",
                                       threshold=s2(rnd), evidence=ev))

        # ---------------------------------------------------------- R-ARI-02 lines vs header
        name = "Sum of lines vs " + ("grand total (GST-inclusive)" if inclusive else "subtotal")
        target = grand if inclusive else sub
        if sum_lines is None or target is None:
            rules.append(rf.not_evaluated("R-ARI-02", name, "ARITHMETIC",
                                          "Line amounts or the header total are missing", depends_on=["line_items"]))
        else:
            diff = sum_lines - target
            ev = [f"sum of line amounts {s2(sum_lines)} vs printed {'grand total' if inclusive else 'subtotal'} "
                  f"{s2(target)} (diff {s2(diff)})"]
            fail = abs(diff) > rnd
            if inclusive and sub is not None and taxable is not None:
                d2 = sub - taxable
                ev.append(f"printed taxable subtotal {s2(sub)} vs normalised taxable value {s2(taxable)} (diff {s2(d2)})")
                fail = fail or abs(d2) > rnd
            if fail:
                rules.append(rf.failed("R-ARI-02", name, "ARITHMETIC", "INVOICE_TOTAL_MISMATCH",
                                       "Line amounts do not reconcile with the invoice header",
                                       observed=s2(sum_lines), expected=s2(target), threshold=s2(rnd), evidence=ev))
            else:
                rules.append(rf.passed("R-ARI-02", name, "ARITHMETIC", "Line amounts reconcile with the header",
                                       observed=s2(sum_lines), expected=s2(target), threshold=s2(rnd), evidence=ev))

        # ---------------------------------------------------------- R-ARI-03 subtotal + GST vs grand total
        name = "Subtotal + GST = grand total"
        base = sub if sub is not None else taxable
        if tax_printed is not None:
            tax_used, tax_src = tax_printed, "printed GST total"
        elif comp_sum is not None:
            tax_used, tax_src = comp_sum, "sum of GST components"
        elif not comps and not inclusive:
            tax_used, tax_src = ZERO, "no GST shown (see R-TAX-01)"
        else:
            tax_used, tax_src = None, None
        calc_grand = base + tax_used if base is not None and tax_used is not None else None
        add_note = ("No additional charges were extracted; any amount between subtotal + GST and the grand total "
                    "is unexplained and fails this check.")
        if calc_grand is None or grand is None:
            rules.append(rf.not_evaluated("R-ARI-03", name, "ARITHMETIC",
                                          "Grand total, subtotal or GST amount is missing", evidence=[add_note]))
        else:
            diff = grand - calc_grand
            ev = [f"{s2(base)} + {s2(tax_used)} ({tax_src}) = {s2(calc_grand)} vs printed grand total {s2(grand)} "
                  f"(diff {s2(diff)})", add_note]
            if abs(diff) > rnd:
                rules.append(rf.failed("R-ARI-03", name, "ARITHMETIC", "INVOICE_TOTAL_MISMATCH",
                                       f"Printed grand total {s2(grand)} differs from computed {s2(calc_grand)} by "
                                       f"{s2(abs(diff))} (> Rs {rnd}); the printed total is NOT corrected",
                                       observed=s2(grand), expected=s2(calc_grand), threshold=s2(rnd), evidence=ev))
            else:
                rules.append(rf.passed("R-ARI-03", name, "ARITHMETIC",
                                       "Grand total reconciles" + (f" (rounding difference {s2(abs(diff))})"
                                                                   if diff else ""),
                                       observed=s2(grand), expected=s2(calc_grand), threshold=s2(rnd), evidence=ev))

        # ---------------------------------------------------------- R-TAX-01 treatment
        name = "Tax treatment determinable"
        tax_unresolved = False
        if inclusive:
            missing = [nl.invoice_line_no for nl in norm if nl.gst_rate_used is None]
            if taxable is None or missing:
                tax_unresolved = True
                rules.append(rf.failed("R-TAX-01", name, "TAX", "TAX_UNRESOLVED",
                                       "Prices are stated GST-inclusive but the GST rate cannot be determined from "
                                       "the PO or the invoice; no rate is assumed",
                                       observed={"tax_inclusive": True, "lines_without_rate": missing},
                                       evidence=[inv.tax_inclusive_evidence or "inclusive statement"]))
            else:
                rules.append(rf.warning("R-TAX-01", name, "TAX", "TAX_INCLUSIVE_NORMALIZED",
                                        f"Prices printed GST-inclusive; normalised to taxable value {s2(taxable)} "
                                        "before matching. Book the taxable value, not the gross.",
                                        observed={"gross": s2(sum_lines) if sum_lines is not None else s2(grand)},
                                        expected={"taxable_value": s2(taxable)},
                                        evidence=[inv.tax_inclusive_evidence or "inclusive statement"] +
                                        [n for nl in norm for n in nl.notes]))
        elif comps or (tax_printed is not None and tax_printed > 0):
            rules.append(rf.passed("R-TAX-01", name, "TAX", "GST-exclusive prices; GST shown below the subtotal",
                                   observed={"components": [c for c, _, _ in comps]}))
        else:
            tax_unresolved = True
            rules.append(rf.failed("R-TAX-01", name, "TAX", "TAX_UNRESOLVED",
                                   "No GST shown and no statement that prices include GST",
                                   observed={"tax_components": [], "tax_inclusive": inv.tax_inclusive}))

        # ---------------------------------------------------------- R-TAX-02 type
        name = "GST type matches place of supply"
        types = {"SGST" if t == "UTGST" else t for t, _, _ in comps if t}
        if not comps:
            rules.append(rf.not_applicable("R-TAX-02", name, "TAX", "No GST components shown (see R-TAX-01)")
                         if tax_unresolved else
                         rf.not_evaluated("R-TAX-02", name, "TAX", "No GST components were extracted"))
        elif not ctx.vendor_resolved:
            rules.append(rf.not_evaluated("R-TAX-02", name, "TAX",
                                          f"Skipped by policy: {ctx.blocked_reason('vendor')}", depends_on=["vendor"]))
        else:
            buyer_state = self.policy.model.buyer.state_code
            intra = ctx.vendor.state_code == buyer_state
            expected = INTRA_TYPES if intra else INTER_TYPES
            ev = [f"vendor state {ctx.vendor.state_code} vs buyer state {buyer_state} -> "
                  f"{'intra-state CGST+SGST' if intra else 'inter-state IGST'}"]
            types.discard("CESS")
            if types != expected:
                rules.append(rf.failed("R-TAX-02", name, "TAX", "TAX_TYPE_MISMATCH",
                                       f"Invoice charges {'+'.join(sorted(types))}; place of supply requires "
                                       f"{'+'.join(sorted(expected))}", observed=sorted(types),
                                       expected=sorted(expected), evidence=ev))
            else:
                rules.append(rf.passed("R-TAX-02", name, "TAX", f"{'+'.join(sorted(types))} is correct",
                                       observed=sorted(types), expected=sorted(expected), evidence=ev))

        # ---------------------------------------------------------- R-TAX-03 amounts
        name = "GST amounts = rate x taxable value"
        auth_gst, auth_ev = None, []
        if ctx.po_owned and ctx.po_result.matching_mode == "LINE_LEVEL" and norm and all(
                nl.po_line_id and nl.taxable_amount for nl in norm):
            auth_gst = sum((Decimal(nl.taxable_amount) * po_lines[nl.po_line_id].tax_rate / HUNDRED for nl in norm), ZERO)
            auth_ev = [f"PO GST rates: " + ", ".join(f"{nl.po_line_id} {s2(po_lines[nl.po_line_id].tax_rate)}%"
                                                      for nl in norm)]
        elif ctx.po_owned and ctx.po_result.matching_mode == "BUNDLED_SCOPE" and taxable is not None:
            rates = {pl.tax_rate for pl in ctx.po.lines}
            if len(rates) == 1:
                r = rates.pop()
                auth_gst = taxable * r / HUNDRED
                auth_ev = [f"all PO lines carry GST {s2(r)}%"]
        if not comps:
            rules.append(rf.not_applicable("R-TAX-03", name, "TAX", "No GST components shown (see R-TAX-01)")
                         if tax_unresolved else
                         rf.not_evaluated("R-TAX-03", name, "TAX", "No GST components were extracted"))
        elif taxable is None:
            rules.append(rf.not_evaluated("R-TAX-03", name, "TAX", "Taxable value could not be determined"))
        else:
            ev, fails, unknown = [], [], []
            for typ, rate, amt in comps:
                if amt is None:
                    unknown.append(typ)
                    continue
                if rate is not None:
                    exp = q2(taxable * rate / HUNDRED)
                    ev.append(f"{typ} {s2(rate)}% x {s2(taxable)} = {s2(exp)} vs printed {s2(amt)}")
                    if abs(amt - exp) > rnd:
                        fails.append(f"{typ} printed {s2(amt)} vs {s2(exp)}")
                elif auth_gst is None:
                    unknown.append(typ)
            if comp_sum is not None and tax_printed is not None:
                ev.append(f"sum of components {s2(comp_sum)} vs printed GST total {s2(tax_printed)}")
                if abs(comp_sum - tax_printed) > rnd:
                    fails.append(f"components {s2(comp_sum)} vs GST total {s2(tax_printed)}")
            if auth_gst is not None and comp_sum is not None:
                ev.append(f"GST at PO-authorised rates {s2(auth_gst)} vs charged {s2(comp_sum)}")
                ev += auth_ev
                if abs(comp_sum - q2(auth_gst)) > rnd:
                    fails.append(f"charged GST {s2(comp_sum)} vs PO-rate GST {s2(auth_gst)}")
            if fails:
                rules.append(rf.failed("R-TAX-03", name, "TAX", "TAX_AMOUNT_MISMATCH",
                                       "GST amount differs from rate x taxable value: " + "; ".join(fails),
                                       observed=s2(comp_sum), expected=s2(auth_gst) if auth_gst is not None else None,
                                       threshold=s2(rnd), evidence=ev))
            elif unknown:
                rules.append(rf.not_evaluated("R-TAX-03", name, "TAX",
                                              f"GST component(s) {unknown} have no rate or amount to check",
                                              evidence=ev))
            else:
                rules.append(rf.passed("R-TAX-03", name, "TAX", "GST components are consistent", threshold=s2(rnd),
                                       observed=s2(comp_sum), expected=s2(auth_gst) if auth_gst is not None else None,
                                       evidence=ev))

        # ---------------------------------------------------------- R-TOL-01 unit price
        name = "Unit price within tolerance"
        thr_price = {"max_pct": s2(self.price_pct), "max_abs_impact_inr": s2(self.price_abs)}
        mode = ctx.po_result.matching_mode
        max_pct = None
        blocked = ctx.blocked_reason("balance")
        if blocked:
            rules.append(rf.not_evaluated("R-TOL-01", name, "TOLERANCE", f"Not evaluated: {blocked}",
                                          threshold=thr_price, depends_on=["po", "vendor"]))
        elif mode == "BUNDLED_SCOPE":
            rules.append(rf.not_applicable("R-TOL-01", name, "TOLERANCE",
                                           "Single bundled line: no unit price to compare; the amount must equal the "
                                           "remaining PO subtotal (R-TOL-02)", threshold=thr_price))
        elif mode != "LINE_LEVEL" or not matches:
            rules.append(rf.not_evaluated("R-TOL-01", name, "TOLERANCE",
                                          f"No line-level match (mode {mode})", threshold=thr_price))
        else:
            bad, skipped, ev = [], [], []
            for nl in norm:
                if not nl.po_line_id:
                    continue
                pl = po_lines[nl.po_line_id]
                q = _d(nl.quantity)
                price = _d(nl.unit_price_ex_gst)
                if nl.uom_compatible is False:
                    skipped.append(nl.invoice_line_no)
                    nl.notes.append("unit of measure differs from the PO line: price not comparable")
                    continue
                if q is None or price is None:
                    skipped.append(nl.invoice_line_no)
                    continue
                diff = abs(price - pl.unit_price)
                pct = diff / pl.unit_price * HUNDRED
                impact = diff * q
                ok = pct <= self.price_pct and impact <= self.price_abs
                nl.unit_price_variance_pct, nl.unit_price_impact, nl.within_tolerance = s2(pct), s2(impact), ok
                max_pct = pct if max_pct is None else max(max_pct, pct)
                ev.append(f"line {nl.invoice_line_no} -> {pl.po_line_id}: {nl.unit_price_ex_gst} vs PO "
                          f"{s2(pl.unit_price)} = {s2(pct)}%, impact {s2(impact)} on {sq(q)}")
                if not ok:
                    bad.append(nl.invoice_line_no)
            if bad:
                rules.append(rf.failed("R-TOL-01", name, "TOLERANCE", "UNIT_PRICE_MISMATCH",
                                       f"Unit price variance on line(s) {bad} exceeds {s2(self.price_pct)}% or "
                                       f"Rs {s2(self.price_abs)} impact (both must pass)",
                                       observed=s2(max_pct), expected="PO unit price", threshold=thr_price, evidence=ev))
            elif skipped:
                rules.append(rf.not_evaluated("R-TOL-01", name, "TOLERANCE",
                                              f"Line(s) {skipped} could not be compared (missing values or unit of "
                                              "measure differs)", threshold=thr_price, evidence=ev))
            else:
                rules.append(rf.passed("R-TOL-01", name, "TOLERANCE",
                                       f"All matched unit prices within tolerance (max {s2(max_pct)}%)",
                                       observed=s2(max_pct), threshold=thr_price, evidence=ev))

        # ---------------------------------------------------------- R-TOL-02 invoice amount
        name = "Invoice amount vs billed quantity x PO price"
        expected_sub, amt_var_pct, allowed_amt = None, None, None
        if blocked:
            rules.append(rf.not_evaluated("R-TOL-02", name, "TOLERANCE", f"Not evaluated: {blocked}",
                                          depends_on=["po", "vendor"]))
        else:
            if mode == "BUNDLED_SCOPE":
                expected_sub = sum((lb.remaining_quantity * po_lines[pid].unit_price
                                    for pid, lb in ctx.line_balances.items() if lb.remaining_quantity > 0), ZERO)
                basis = "remaining PO subtotal (bundled header-level match)"
            elif mode == "LINE_LEVEL" and matches and all(nl.expected_amount for nl in norm if nl.po_line_id):
                expected_sub = sum((Decimal(nl.expected_amount) for nl in norm if nl.po_line_id), ZERO)
                basis = "sum of billed quantity x PO unit price over matched lines"
            if expected_sub is None or taxable is None or expected_sub == 0:
                rules.append(rf.not_evaluated("R-TOL-02", name, "TOLERANCE",
                                              f"Expected amount or ex-GST subtotal unavailable (mode {mode})"))
            else:
                variance = taxable - expected_sub
                allowed = min(expected_sub * self.amt_pct / HUNDRED, self.amt_abs)
                amt_var_pct = variance / expected_sub * HUNDRED
                if mode == "BUNDLED_SCOPE":
                    allowed = min(allowed, rnd)   # policy: bundled amount must equal remaining (no price tolerance)
                allowed_amt = allowed
                thr = {"max_pct": s2(self.amt_pct), "max_abs_inr": s2(self.amt_abs), "allowed_inr": s2(allowed)}
                ev = [f"ex-GST subtotal {s2(taxable)} ({taxable_src}) vs expected {s2(expected_sub)} ({basis}): "
                      f"variance {s2(variance)} = {s2(amt_var_pct)}%; allowed min({s2(self.amt_pct)}% = "
                      f"{s2(expected_sub * self.amt_pct / HUNDRED)}, {s2(self.amt_abs)})"
                      + (f" capped at rounding {s2(rnd)} for a bundled invoice" if mode == "BUNDLED_SCOPE" else "")]
                if abs(variance) > allowed:
                    rules.append(rf.failed("R-TOL-02", name, "TOLERANCE", "AMOUNT_VARIANCE_EXCEEDED",
                                           f"Subtotal differs from the authorised amount by {s2(variance)} "
                                           f"({s2(amt_var_pct)}%), above the allowed {s2(allowed)}",
                                           observed=s2(taxable), expected=s2(expected_sub), threshold=thr, evidence=ev))
                else:
                    rules.append(rf.passed("R-TOL-02", name, "TOLERANCE",
                                           f"Amount variance {s2(variance)} ({s2(amt_var_pct)}%) within {s2(allowed)}",
                                           observed=s2(taxable), expected=s2(expected_sub), threshold=thr, evidence=ev))

        calc_gst = None
        if taxable is not None and comps and all(r is not None for _, r, _ in comps):
            calc_gst = sum((q2(taxable * r / HUNDRED) for _, r, _ in comps), ZERO)
        amounts = {
            "printed": {"subtotal": s2(sub), "gst_total": s2(tax_printed), "gst_components_sum": s2(comp_sum),
                        "grand_total": s2(grand), "sum_of_line_amounts": s2(sum_lines),
                        "prices_include_gst": inclusive},
            "calculated": {"taxable_value": s2(taxable), "taxable_value_source": taxable_src,
                           "gst_at_printed_rates": s2(calc_gst), "grand_total": s2(calc_grand)},
            "authorised": {"expected_subtotal": s2(expected_sub), "gst_at_po_rates": s2(auth_gst),
                           "expected_total": s2(expected_sub + q2(auth_gst)) if expected_sub is not None
                           and auth_gst is not None else None},
            "note": "Printed values are preserved; nothing is corrected automatically.",
        }
        return FinancialValidation(
            rules=rules, lines=norm, amounts=amounts, subtotal_ex_gst=s2(taxable), subtotal_ex_gst_source=taxable_src,
            expected_subtotal=s2(expected_sub),
            tax_basis={"prices_include_gst": inclusive, "printed_combined_rate": s2(printed_rate),
                       "components": [{"type": t, "rate": s2(r), "amount": s2(a)} for t, r, a in comps],
                       "unresolved": tax_unresolved},
            metrics={"unit_price_variance_percent": s2(max_pct), "amount_variance_percent": s2(amt_var_pct),
                     "amount_tolerance_inr": s2(allowed_amt)})
