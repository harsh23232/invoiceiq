"""Phase 5: purchase-order and line-item matching (deterministic, read-only).

Explicit PO reference
  normalise -> exists? (PO_NOT_FOUND, never substituted) -> owned by the verified vendor?
  (PO_VENDOR_MISMATCH) -> status (PO_CLOSED / PO_CANCELLED / PO_ON_HOLD) -> currency
  (CURRENCY_MISMATCH) -> invoice date vs PO date (warning) -> line matching.
Missing PO reference (needs a verified vendor)
  every OPEN / PARTIALLY_BILLED PO of the vendor is scored:
     0.45 description  (line assignment quality, or bundled-scope coverage)
     0.20 price & qty  (unit price within 2 % of PO and qty within remaining x 1.05)
     0.20 amount       (invoice subtotal vs available balance; exceeding it scores 0)
     0.05 HSN/SAC      (share of matched lines with identical codes)
     0.10 date         (invoice not dated before the PO)
  plausible = every invoice line matched (or bundle scope covered) and amount score > 0.
  Suggest one PO only if score >= po_candidate_min_score and it leads the runner-up by
  po_candidate_margin; otherwise AMBIGUOUS_PO_MATCH listing every plausible candidate.
Line matching
  score matrix invoice-line x PO-line: item code equality, normalised-description equality,
  else RapidFuzz token_set_ratio on stop-word/number/month-stripped descriptions. Greedy
  one-to-one assignment (a PO line is never used twice) above line_match_threshold.
  Modes: LINE_LEVEL | BUNDLED_SCOPE | HEADER_LEVEL (no lines extracted) | UNRESOLVED.
Financial comparison data (committed / remaining) is RETRIEVED here; tolerance, tax and
cumulative-authorisation validation is Phase 6/7. Nothing is written to the database.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field
from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import PurchaseOrder
from app.schemas.invoice import LineItemResult
from app.services.balances import BalanceService
from app.services.normalization import normalize_po_reference, normalize_uom
from app.services.policy import LoadedPolicy
from app.services.reason_codes import summarize

STOP = {"services", "service", "of", "and", "the", "for", "to", "per", "x", "a", "an", "with", "by"}
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"], 1)}
MONTHS.update({m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                           "september", "october", "november", "december"], 1)})
WEIGHTS = {"description": 0.45, "price_quantity": 0.20, "amount": 0.20, "hsn": 0.05, "date": 0.10}
EVALUABLE = ("OPEN", "PARTIALLY_BILLED", "ON_HOLD")
D2 = Decimal("0.01")


def desc_key(s: str | None) -> str:
    toks = re.findall(r"[a-z0-9]+", (s or "").lower())
    return " ".join(t for t in toks if t not in STOP and t not in MONTHS and not t.isdigit())


def period(s: str | None) -> tuple[int, int] | None:
    toks = re.findall(r"[a-z0-9]+", (s or "").lower())
    for i, t in enumerate(toks[:-1]):
        if t in MONTHS and re.fullmatch(r"20\d\d", toks[i + 1]):
            return MONTHS[t], int(toks[i + 1])
    return None


def _dec(x) -> Decimal | None:
    return Decimal(x) if x not in (None, "") else None


def _s(d: Decimal | None) -> str | None:
    return None if d is None else (f"{d:.2f}" if d.as_tuple().exponent >= -2 else format(d.normalize(), "f"))


def _q(d: Decimal | None) -> str | None:
    return None if d is None else format(d.normalize(), "f")


class LineMatch(BaseModel):
    invoice_line_no: int
    po_line_id: str | None
    method: str | None
    score: float | None
    uom_compatible: bool | None = None
    invoice: dict = Field(default_factory=dict)
    po: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class POCandidate(BaseModel):
    po_id: str
    score: float
    components: dict
    plausible: bool
    evidence: list[str] = Field(default_factory=list)


class POMatchResult(BaseModel):
    status: str                       # MATCHED | SUGGESTED | AMBIGUOUS | NOT_FOUND | NO_CANDIDATES | NOT_EVALUATED
    po_reference_raw: str | None = None
    po_reference_normalized: str | None = None
    po_id: str | None = None          # explicit PO that exists (even if closed / other vendor)
    suggested_po_id: str | None = None
    candidate_po_ids: list[str] = Field(default_factory=list)   # what a human should look at
    candidates: list[POCandidate] = Field(default_factory=list)
    po_checks: dict = Field(default_factory=dict)
    matching_mode: str = "UNRESOLVED"
    line_matches: list[LineMatch] = Field(default_factory=list)
    unmatched_invoice_lines: list[int] = Field(default_factory=list)
    unmatched_po_lines: list[str] = Field(default_factory=list)
    bundled_scope: dict | None = None
    financials: dict | None = None
    reason_codes: list[str] = Field(default_factory=list)
    severity: str = "PASS"
    primary_reason_code: str | None = None
    warnings: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    explanation: str = ""


# ============================================================================ line matching
def _line_score(li: LineItemResult, pl) -> tuple[float, str]:
    if li.item_code and pl.item_code and li.item_code.strip().upper() == pl.item_code.upper():
        return 100.0, "ITEM_CODE"
    a, b = desc_key(li.description), desc_key(pl.description)
    if a and a == b:
        return 98.0, "DESCRIPTION_EXACT"
    if not a or not b:
        return 0.0, "NONE"
    return float(fuzz.token_set_ratio(a, b)), "DESCRIPTION_FUZZY"


def match_lines(lines: list[LineItemResult], po: PurchaseOrder, line_bal: dict, threshold: float,
                tax_inclusive: bool | None) -> tuple[list[LineMatch], list[int], list[str]]:
    pairs = []
    for li in lines:
        for pl in po.lines:
            score, method = _line_score(li, pl)
            if li.hsn_sac and li.hsn_sac == pl.hsn_sac:
                score = min(100.0, score + 2)          # weak tie-breaker only
            pairs.append((score, li.line_no, pl.po_line_id, method))
    pairs.sort(key=lambda p: (-p[0], p[1], p[2]))
    used_inv, used_po, chosen = set(), set(), {}
    for score, ln, plid, method in pairs:
        if score < threshold or ln in used_inv or plid in used_po:
            continue
        used_inv.add(ln)
        used_po.add(plid)
        chosen[ln] = (plid, method, score)
    pls = {pl.po_line_id: pl for pl in po.lines}
    out = []
    for li in lines:
        if li.line_no not in chosen:
            out.append(LineMatch(invoice_line_no=li.line_no, po_line_id=None, method=None, score=None,
                                 invoice=_inv_view(li, tax_inclusive), warnings=["NO_MATCHING_PO_LINE"]))
            continue
        plid, method, score = chosen[li.line_no]
        pl, lb = pls[plid], line_bal[plid]
        uom_ok = None if not li.unit_of_measure else normalize_uom(li.unit_of_measure) == normalize_uom(pl.unit_of_measure)
        warns = [] if uom_ok in (True, None) else ["UOM_MISMATCH"]
        out.append(LineMatch(
            invoice_line_no=li.line_no, po_line_id=plid, method=method, score=round(score, 1), uom_compatible=uom_ok,
            invoice=_inv_view(li, tax_inclusive),
            po={"description": pl.description, "item_code": pl.item_code, "hsn_sac": pl.hsn_sac,
                "unit_of_measure": pl.unit_of_measure, "ordered_quantity": _q(pl.ordered_quantity),
                "committed_quantity": _q(lb.committed_quantity), "remaining_quantity": _q(lb.remaining_quantity),
                "unit_price": _s(pl.unit_price), "tax_rate": _s(pl.tax_rate)},
            warnings=warns))
    unmatched_inv = [li.line_no for li in lines if li.line_no not in chosen]
    unmatched_po = [pl.po_line_id for pl in po.lines if pl.po_line_id not in used_po]
    return out, unmatched_inv, unmatched_po


def _inv_view(li: LineItemResult, tax_inclusive: bool | None) -> dict:
    v = {"description": li.description, "hsn_sac": li.hsn_sac, "quantity": li.quantity,
         "unit_of_measure": li.unit_of_measure, "unit_price_as_printed": li.unit_price, "amount": li.amount}
    if tax_inclusive and li.unit_price and li.tax_rate:
        v["unit_price_comparable_ex_tax"] = None  # rate per line unknown -> Phase 6 normalises
    return v


def _comparable_price(li: LineItemResult, tax_inclusive: bool | None, tax_rate: Decimal | None) -> Decimal | None:
    p = _dec(li.unit_price)
    if p is None:
        return None
    if tax_inclusive and tax_rate:
        return (p / (1 + tax_rate / 100)).quantize(D2)   # matching aid only; Phase 6 does formal normalisation
    return p


def bundled_scope(li: LineItemResult, po: PurchaseOrder, line_bal: dict, policy: LoadedPolicy,
                  invoice_subtotal: Decimal | None) -> dict:
    aliases = policy.raw().get("bundled_invoices", {}).get("scope_aliases", {})
    desc = (li.description or "").lower()
    remaining = [pl for pl in po.lines if line_bal[pl.po_line_id].remaining_quantity > 0]
    need = {pl.item_code for pl in remaining}
    covered, alias_hits = set(), []
    for alias, codes in aliases.items():
        if alias.lower() in desc:
            covered |= set(codes)
            alias_hits.append(alias)
    rem_sub = sum((line_bal[pl.po_line_id].remaining_quantity * pl.unit_price for pl in remaining), Decimal(0))
    p_inv = period(li.description)
    checks = {
        "scope_aliases_found": alias_hits,
        "remaining_item_codes": sorted(need),
        "scope_covers_all_remaining_lines": bool(need) and need <= covered,
        "invoice_period": f"{p_inv[1]}-{p_inv[0]:02d}" if p_inv else None,
        "period_matches": bool(p_inv) and all(period(pl.description) == p_inv for pl in remaining),
        "hsn_matches": bool(li.hsn_sac) and all(pl.hsn_sac == li.hsn_sac for pl in remaining),
        "remaining_po_subtotal": f"{rem_sub:.2f}",
        "invoice_subtotal": f"{invoice_subtotal:.2f}" if invoice_subtotal is not None else None,
        "amount_equals_remaining": invoice_subtotal is not None and abs(invoice_subtotal - rem_sub) <= Decimal("1.00"),
        "note": "Matching totals alone is never sufficient: scope, period and HSN must also agree.",
    }
    checks["passed"] = all(checks[k] for k in ("scope_covers_all_remaining_lines", "period_matches", "hsn_matches",
                                               "amount_equals_remaining"))
    return checks


# ============================================================================ main service
class POMatcher:
    def __init__(self, settings: Settings, policy: LoadedPolicy, balances: BalanceService):
        self.settings, self.policy, self.balances = settings, policy, balances

    def _tax_rate(self, inv) -> Decimal | None:
        rates = [Decimal(c.rate) for c in inv.tax_components if c.rate]
        return sum(rates) if rates else None

    def _financials(self, session, po) -> tuple[dict, dict]:
        bal = self.balances.po_balance(session, po)
        line_bal = self.balances.line_balances(session, po)
        fin = {"po_status": po.po_status, "currency": po.currency, "authorized_subtotal": _s(bal.authorized_subtotal),
               "authorized_total": _s(bal.authorized_total), "committed_amount": _s(bal.committed_amount),
               "remaining_authorization": _s(bal.remaining_authorization),
               "available_balance": _s(bal.available_balance), "partial_billing_allowed": po.partial_billing_allowed,
               "note": "Retrieved for comparison only; balances are not changed by matching."}
        return fin, line_bal

    def _line_mode(self, session, inv, po, out: POMatchResult):
        fin, line_bal = self._financials(session, po)
        out.financials = fin
        lines = inv.line_items
        if not lines:
            out.matching_mode = "HEADER_LEVEL"
            out.warnings.append("NO_LINE_ITEMS_EXTRACTED")
            out.evidence.append("No line items extracted; only header totals can be compared later")
            return
        matches, un_inv, un_po = match_lines(lines, po, line_bal, self.settings.line_match_threshold, inv.tax_inclusive)
        if not any(m.po_line_id for m in matches) and len(lines) == 1 and len(po.lines) > 1:
            chk = bundled_scope(lines[0], po, line_bal, self.policy, inv.money("subtotal"))
            out.bundled_scope = chk
            out.line_matches = matches
            if chk["passed"]:
                out.matching_mode = "BUNDLED_SCOPE"
                out.reason_codes.append("BUNDLED_SCOPE_MATCH")
                out.unmatched_po_lines = []
                out.evidence.append(f"Bundled line covers PO scope via {chk['scope_aliases_found']}, "
                                    f"period {chk['invoice_period']}, HSN {lines[0].hsn_sac}, amount = remaining")
            else:
                out.matching_mode = "UNRESOLVED"
                out.reason_codes.append("BUNDLED_SCOPE_UNVERIFIED")
                out.unmatched_invoice_lines, out.unmatched_po_lines = un_inv, un_po
                failed = [k for k in ("scope_covers_all_remaining_lines", "period_matches", "hsn_matches",
                                      "amount_equals_remaining") if not chk[k]]
                out.evidence.append(f"Bundled line could not be tied to PO scope (failed: {', '.join(failed)})")
            return
        out.line_matches, out.unmatched_invoice_lines, out.unmatched_po_lines = matches, un_inv, un_po
        if not any(m.po_line_id for m in matches):
            out.matching_mode = "UNRESOLVED"
            out.reason_codes.append("LINE_NOT_ON_PO")
        else:
            out.matching_mode = "LINE_LEVEL"
            if un_inv:
                out.reason_codes.append("LINE_NOT_ON_PO")
        for m in matches:
            out.warnings += [f"LINE_{m.invoice_line_no}:{w}" for w in m.warnings if w != "NO_MATCHING_PO_LINE"]
        out.evidence.append(f"{sum(1 for m in matches if m.po_line_id)}/{len(lines)} invoice lines matched to "
                            f"{po.po_id} lines; {len(un_po)} PO line(s) not billed on this invoice")

    def _score_candidate(self, session, inv, po) -> POCandidate:
        fin, line_bal = self._financials(session, po)
        lines = inv.line_items
        ev, comp = [], {}
        matches, un_inv, _ = match_lines(lines, po, line_bal, self.settings.line_match_threshold, inv.tax_inclusive) \
            if lines else ([], [], [])
        bundle_ok = False
        if lines and not any(m.po_line_id for m in matches) and len(lines) == 1 and len(po.lines) > 1:
            bundle_ok = bundled_scope(lines[0], po, line_bal, self.policy, inv.money("subtotal"))["passed"]
        matched = [m for m in matches if m.po_line_id]
        if bundle_ok:
            comp["description"] = 1.0
            ev.append("bundled line covers the PO's full remaining scope")
        else:
            comp["description"] = round(sum(m.score for m in matched) / 100 / len(lines), 3) if lines else 0.0
            ev += [f"line {m.invoice_line_no} ~ {m.po_line_id} ({m.score:.0f})" for m in matched]
        rate = self._tax_rate(inv)
        pq = []
        for m in matched:
            li = next(l for l in lines if l.line_no == m.invoice_line_no)
            pl = next(p for p in po.lines if p.po_line_id == m.po_line_id)
            price, qty = _comparable_price(li, inv.tax_inclusive, rate), _dec(li.quantity)
            ok_p = price is not None and abs(price - pl.unit_price) <= pl.unit_price * Decimal("0.02")
            ok_q = qty is not None and qty <= line_bal[pl.po_line_id].remaining_quantity * Decimal("1.05")
            pq.append((ok_p + ok_q) / 2)
        comp["price_quantity"] = round(sum(pq) / len(pq), 3) if pq else (1.0 if bundle_ok else 0.0)
        sub, avail = inv.money("subtotal"), _dec(fin["available_balance"])
        band = min(Decimal(fin["authorized_subtotal"]) * Decimal("0.02"), Decimal("10000"))
        if sub is None or avail is None or avail <= 0 or sub > avail + band:
            comp["amount"] = 0.0
        else:
            comp["amount"] = round(float(1 - min(Decimal(1), abs(avail - sub) / avail) * Decimal("0.5")), 3)
        comp["hsn"] = round(sum(1 for m in matched if m.invoice.get("hsn_sac") and
                                m.invoice["hsn_sac"] == m.po.get("hsn_sac")) / len(matched), 3) if matched else 0.0
        inv_date = inv.v("invoice_date")
        comp["date"] = 0.5 if not inv_date else (1.0 if date.fromisoformat(inv_date) >= po.po_date else 0.0)
        score = round(sum(WEIGHTS[k] * comp[k] for k in WEIGHTS), 3)
        plausible = (bundle_ok or (bool(lines) and not un_inv)) and comp["amount"] > 0
        ev.append(f"available balance {fin['available_balance']} vs invoice subtotal {sub}")
        return POCandidate(po_id=po.po_id, score=score, components=comp, plausible=plausible, evidence=ev)

    def match(self, session: Session, inv, vendor) -> POMatchResult:
        raw = inv.fields["po_reference"].raw
        norm = inv.v("po_reference")
        out = POMatchResult(status="NOT_EVALUATED", po_reference_raw=raw,
                            po_reference_normalized=norm or normalize_po_reference(raw))
        vid = vendor.vendor_id if vendor and vendor.identity_status == "VERIFIED" else None
        inv_cur = inv.v("currency")
        if out.po_reference_normalized:
            po = session.get(PurchaseOrder, out.po_reference_normalized)
            if po is None and out.po_reference_normalized.isdigit():
                # a bare number printed next to a PO label: this buyer's PO ids are "PO-<n>"
                po = session.get(PurchaseOrder, f"PO-{out.po_reference_normalized}")
                if po is not None:
                    out.evidence.append(f"Bare PO number {out.po_reference_normalized} interpreted as {po.po_id}")
            if po is None:
                out.status = "NOT_FOUND"
                out.reason_codes.append("PO_NOT_FOUND")
                out.evidence.append(f"Invoice cites {out.po_reference_normalized}, which does not exist; no other PO "
                                    "is substituted")
            else:
                out.status, out.po_id = "MATCHED", po.po_id
                checks = {"exists": True, "owner_vendor_id": po.vendor_id, "po_status": po.po_status,
                          "po_currency": po.currency, "invoice_currency": inv_cur, "po_date": po.po_date.isoformat()}
                if vid is None:
                    checks["owned_by_vendor"] = None
                    out.warnings.append("PO_OWNERSHIP_NOT_EVALUATED_VENDOR_UNRESOLVED")
                else:
                    checks["owned_by_vendor"] = po.vendor_id == vid
                    if po.vendor_id != vid:
                        out.reason_codes.append("PO_VENDOR_MISMATCH")
                        out.evidence.append(f"{po.po_id} belongs to {po.vendor_id}, not {vid}")
                status_code = {"CLOSED": "PO_CLOSED", "CANCELLED": "PO_CANCELLED", "ON_HOLD": "PO_ON_HOLD"}
                if po.po_status in status_code:
                    out.reason_codes.append(status_code[po.po_status])
                    out.evidence.append(f"{po.po_id} is {po.po_status}" + (f": {po.status_reason}" if po.status_reason else ""))
                checks["currency_matches"] = inv_cur == po.currency if inv_cur else None
                if inv_cur and inv_cur != po.currency:
                    out.reason_codes.append("CURRENCY_MISMATCH")
                inv_date = inv.v("invoice_date")
                checks["invoice_not_before_po"] = None if not inv_date else date.fromisoformat(inv_date) >= po.po_date
                if checks["invoice_not_before_po"] is False:
                    out.warnings.append("INVOICE_PREDATES_PO")
                out.po_checks = checks
                if vid and po.vendor_id == vid:
                    self._line_mode(session, inv, po, out)
                else:
                    out.financials, _ = self._financials(session, po)
                    out.warnings.append("LINE_MATCHING_NOT_EVALUATED")
        else:
            out.reason_codes.append("MISSING_PO_REFERENCE")
            if not vid:
                out.status = "NOT_EVALUATED"
                out.evidence.append("No PO reference and no verified vendor: candidates cannot be searched")
            else:
                pos = session.scalars(select(PurchaseOrder).where(
                    PurchaseOrder.vendor_id == vid, PurchaseOrder.po_status.in_(("OPEN", "PARTIALLY_BILLED")))
                    .order_by(PurchaseOrder.po_id)).all()
                cands = sorted((self._score_candidate(session, inv, po) for po in pos),
                               key=lambda c: (-c.plausible, -c.score, c.po_id))
                out.candidates = cands
                plausible = [c for c in cands if c.plausible]
                s = self.settings
                if not plausible:
                    out.status = "NO_CANDIDATES"
                    out.evidence.append(f"None of {vid}'s {len(pos)} open PO(s) plausibly matches")
                elif plausible[0].score >= s.po_candidate_min_score and (
                        len(plausible) == 1 or plausible[0].score - plausible[1].score >= s.po_candidate_margin):
                    out.status, out.suggested_po_id = "SUGGESTED", plausible[0].po_id
                    out.candidate_po_ids = [plausible[0].po_id]
                    out.evidence.append(f"Suggested {plausible[0].po_id} (score {plausible[0].score}); a human must "
                                        "confirm before it is used")
                    po = session.get(PurchaseOrder, plausible[0].po_id)
                    self._line_mode(session, inv, po, out)
                    out.reason_codes = [c for c in out.reason_codes if c == "MISSING_PO_REFERENCE"] + \
                        [c for c in out.reason_codes if c != "MISSING_PO_REFERENCE"]
                else:
                    out.status = "AMBIGUOUS"
                    out.reason_codes.append("AMBIGUOUS_PO_MATCH")
                    close = [c.po_id for c in plausible if plausible[0].score - c.score < s.po_candidate_margin] \
                        if plausible[0].score >= s.po_candidate_min_score else [c.po_id for c in plausible]
                    out.candidate_po_ids = sorted(close)
                    out.evidence.append(f"{len(close)} equally plausible POs: {', '.join(close)}; none selected")
        out.reason_codes = list(dict.fromkeys(out.reason_codes))
        out.severity, out.primary_reason_code = summarize(out.reason_codes, self.policy)
        target = out.po_id or out.suggested_po_id
        out.explanation = (f"PO {out.status.lower()}" + (f": {target}" if target else "")
                           + f"; matching mode {out.matching_mode}"
                           + (f"; issues {', '.join(out.reason_codes)}" if out.reason_codes else "; no PO issues")
                           + ". Tolerance and authorisation checks are performed later.")
        return out
