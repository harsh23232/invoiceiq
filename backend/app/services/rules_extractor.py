"""Deterministic, NON-AI structured extractor (fallback when no LLM is configured).

Works on Phase 2 `cleaned_text`, where wide horizontal gaps are kept as 2+ spaces so lines
split into column segments. Techniques (all transparent, no learned weights):
  * label -> value on the same line ("Invoice No  ACME/..", "Bill No.  : DPI/1124")
  * header row -> value row ("INVOICE #  DATE  ...  YOUR PO" followed by the values)
  * identifier patterns (GSTIN, PO-nnnn, IFSC, A/c No)
  * amounts by label (Sub Total / Taxable Value / CGST @ 9% / Amount payable / ...)
  * line-item table between a header row and the totals block; wrapped description cells
    (a following line with no amounts) are re-joined.
It returns the same RawInvoice structure an LLM returns, with the source line as evidence.
"""
from __future__ import annotations

import re

from app.schemas.invoice import RawInvoice, RawLineItem, RawTaxComponent, SourcedValue
from app.services.llm_providers import Prompt, ProviderResult
from app.utils.gstin import GSTIN_LOOSE

LABELS = {
    "invoice_number": [r"invoice\s*(?:no\.?|number|#|num\.?)", r"bill\s*no\.?", r"inv\.?\s*no\.?"],
    "invoice_date": [r"invoice\s*date", r"invoice\s*dt\.?", r"bill\s*date", r"inv\.?\s*date", r"date", r"dated"],
    "due_date": [r"due\s*date", r"payment\s*due"],
    "po_reference": [r"po\s*(?:number|no\.?|#|ref\.?)", r"your\s*po", r"order\s*ref\.?", r"p\.\s*o\.\s*no\.?",
                     r"purchase\s*order(?:\s*no\.?)?"],
}
ALL_LABELS = [p for ps in LABELS.values() for p in ps]
TITLE = re.compile(r"^(tax\s+)?invoice$|^bill of supply|^commercial invoice$", re.I)
BUYER = re.compile(r"^(bill(?:ed)?\s*to|to,?|buyer|consignee|ship\s*to|customer)\s*:?$", re.I)
AMOUNT = re.compile(r"^(?:Rs\.?\s*|₹\s*|INR\s*)?(\d{1,3}(?:,\d{2,3})+|\d+)\.\d{2}$")
QTY = re.compile(r"^\d[\d,]*(?:\.\d+)?(?:\s*[A-Za-z][A-Za-z./]*)?$")
SUBTOTAL = re.compile(r"^(sub\s*-?\s*total|taxable\s*(?:value|amount)|net\s*(?:amount|total)|amount\s*before\s*tax)"
                      r"\s*:?$", re.I)
TAXLINE = re.compile(r"^(CGST|SGST|IGST|UTGST|CESS)\s*@?\s*([\d.]+)\s*%\s*:?$", re.I)
TAXTOTAL = re.compile(r"^(total\s*tax|tax\s*amount|total\s*gst|gst\s*amount)\s*:?$", re.I)
GRAND = re.compile(r"^(grand\s*total|total\b.*|amount\s*(?:payable|due)|net\s*payable.*|invoice\s*total.*|balance\s*due)$",
                   re.I)
TABLE_WORDS = {"description", "particulars", "item", "qty", "quantity", "rate", "amount", "value", "hsn", "sac",
               "price", "total", "goods", "service"}
TABLE_STOP = re.compile(r"^(sub\s*-?\s*total|taxable|total|amount in words|\*|against your|gst included|"
                        r"bank details|net payable|net amount|amount payable|amount due|invoice total|grand total)",
                        re.I)
IFSC = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
ACCOUNT = re.compile(r"(?:A/?c|account)\.?\s*(?:No\.?|Number)?\s*:?\s*([0-9][0-9 \-]{4,}[0-9])", re.I)
PO_ANY = re.compile(r"\bPO-\d{3,}\b", re.I)
_AMT = r"(?:Rs\.?\s*|₹\s*)?(?:\d{1,3}(?:,\d{2,3})+|\d+)\.\d{2}"
ROW_RE = re.compile(rf"^(?P<no>\d{{1,3}})\.?\s+(?P<desc>.+?)\s+(?:(?P<hsn>\d{{4,8}})\s+)?"
                    rf"(?P<qty>\d[\d,]*(?:\.\d+)?)\s*(?P<uom>[A-Za-z][A-Za-z./]*)?\s+"
                    rf"(?P<rate>{_AMT})\s+(?P<amount>{_AMT})$")
ROW_RE_NO_SERIAL = re.compile(rf"^(?P<desc>[A-Za-z].*?)\s+(?:(?P<hsn>\d{{4,8}})\s+)?"
                              rf"(?P<qty>\d[\d,]*(?:\.\d+)?)\s*(?P<uom>[A-Za-z][A-Za-z./]*)?\s+"
                              rf"(?P<rate>{_AMT})\s+(?P<amount>{_AMT})$")
INCLUSIVE = re.compile(r"inclusive of (?:gst|tax)|incl\.?\s*(?:of\s*)?gst|gst included", re.I)


def split2(line: str) -> list[str]:
    return [s.strip() for s in re.split(r"\s{2,}", line.strip()) if s.strip()]


def _is_label(seg: str, patterns) -> bool:
    s = seg.strip().rstrip(":").strip()
    return any(re.fullmatch(p, s, re.I) for p in patterns)


def _amount(seg: str) -> str | None:
    s = seg.strip()
    return s if AMOUNT.match(s) else None


class RulesExtractor:
    name = "rules"
    model = "invoiceiq-rules-v1"

    def extract(self, prompt: Prompt) -> ProviderResult:
        lines = [(page, ln) for page, text in prompt.pages for ln in text.splitlines() if ln.strip()]
        raw = self.parse(lines)
        return ProviderResult(raw, self.name, self.model, [{"attempt": 1, "provider": self.name, "outcome": "OK"}])

    # ------------------------------------------------------------------ parsing
    def parse(self, lines: list[tuple[int, str]]) -> RawInvoice:
        inv = RawInvoice()
        sv = lambda v, page, ev: SourcedValue(value=v, evidence=ev, page=page)  # noqa: E731
        found: dict[str, SourcedValue] = {}

        # label -> value (same line) and header-row -> value-row
        for i, (page, line) in enumerate(lines):
            segs = split2(line)
            if len(segs) >= 2 and all(_is_label(s, ALL_LABELS) for s in segs) and i + 1 < len(lines):
                vals = split2(lines[i + 1][1])
                if len(vals) == len(segs):
                    for s, v in zip(segs, vals):
                        for fld, pats in LABELS.items():
                            if fld not in found and _is_label(s, pats):
                                found[fld] = sv(v, lines[i + 1][0], f"{line} / {lines[i + 1][1]}")
                                break
                    continue
            for s in segs:  # inline "Label: value" inside a single segment
                for fld, pats in LABELS.items():
                    if fld in found:
                        continue
                    m = next((m for p in pats if (m := re.fullmatch(rf"(?:{p})\s*[:#-]\s*(\S.*)", s, re.I))), None)
                    if m:
                        found[fld] = sv(m.group(1).strip(), page, line)
                        break
            for j, s in enumerate(segs[:-1]):
                for fld, pats in LABELS.items():
                    if fld not in found and _is_label(s, pats):
                        v = segs[j + 1].lstrip(":").strip()
                        if v and not _is_label(v, ALL_LABELS):
                            found[fld] = sv(v, page, line)
                        break
        if "po_reference" not in found:
            for page, line in lines:
                m = PO_ANY.search(line)
                if m:
                    found["po_reference"] = sv(m.group(0), page, line)
                    break
        for k, v in found.items():
            setattr(inv, k, v)

        # vendor / buyer blocks and GSTINs
        buyer_idx = next((i for i, (_, ln) in enumerate(lines) if split2(ln) and BUYER.match(split2(ln)[0])), None)
        for page, line in lines:
            segs = split2(line)
            if segs and not TITLE.match(segs[0]):
                inv.vendor_name = sv(segs[0], page, line)
                break
        if buyer_idx is not None:
            for page, line in lines[buyer_idx + 1:]:
                segs = split2(line)
                if segs:
                    inv.buyer_name = sv(segs[0], page, line)
                    break
        gst = [(i, page, m.group(0), line) for i, (page, line) in enumerate(lines)
               for m in GSTIN_LOOSE.finditer(line.upper())]
        if gst:
            if buyer_idx is not None:
                before = [g for g in gst if g[0] < buyer_idx]
                after = [g for g in gst if g[0] >= buyer_idx]
                if after:
                    inv.buyer_gstin = sv(after[0][2], after[0][1], after[0][3])
                vend = before[0] if before else next((g for g in gst if not after or g[2] != after[0][2]), None)
            else:
                vend = gst[0]
            if vend:
                inv.vendor_gstin = sv(vend[2], vend[1], vend[3])

        # totals block
        taxes = []
        for page, line in lines:
            segs = split2(line)
            if len(segs) < 2 or not _amount(segs[-1]):
                continue
            label = " ".join(segs[:-1])
            if SUBTOTAL.match(label) and not inv.subtotal.value:
                inv.subtotal = sv(segs[-1], page, line)
            elif (m := TAXLINE.match(label)):
                taxes.append(RawTaxComponent(type=m.group(1).upper(), rate=m.group(2), amount=segs[-1], evidence=line))
            elif TAXTOTAL.match(label) and not inv.tax_total.value:
                inv.tax_total = sv(segs[-1], page, line)
            elif GRAND.match(label) and not SUBTOTAL.match(label) and not inv.grand_total.value:
                inv.grand_total = sv(segs[-1], page, line)
        inv.tax_components = taxes

        # bank details
        for i, (page, line) in enumerate(lines):
            for seg in split2(line):
                m = re.match(r"^Bank\s*(?:Name)?\s*:\s*(.+)$", seg, re.I)
                if m and not inv.bank_name.value:
                    inv.bank_name = sv(m.group(1).strip(), page, line)
            if re.fullmatch(r"\s*our bankers\s*:?\s*", line, re.I) and not inv.bank_name.value \
                    and i + 1 < len(lines):
                nxt = split2(lines[i + 1][1])
                if nxt and not re.search(r"\d", nxt[-1]) and "bank" in nxt[-1].lower():
                    inv.bank_name = sv(nxt[-1], lines[i + 1][0], lines[i + 1][1])
            if not inv.bank_account_number.value and (m := ACCOUNT.search(line)):
                inv.bank_account_number = sv(m.group(1).strip(), page, line)
            if not inv.bank_ifsc.value and (m := IFSC.search(line)):
                inv.bank_ifsc = sv(m.group(0), page, line)

        # currency, tax treatment, notices
        full = "\n".join(ln for _, ln in lines)
        for token in (r"\bINR\b", r"Rs\.", "₹"):
            m = re.search(token, full)
            if m:
                page, line = next((p, ln) for p, ln in lines if re.search(token, ln))
                inv.currency = sv(m.group(0), page, line)
                break
        m = INCLUSIVE.search(full)
        if m:
            inv.tax_inclusive = True
            inv.tax_inclusive_evidence = next(ln for _, ln in lines if INCLUSIVE.search(ln)).strip()
        elif taxes:
            inv.tax_inclusive = False
        inv.notices = [ln.strip() for _, ln in lines if re.match(r"^\s*(important|note|please note)\b", ln, re.I)]

        inv.line_items = self._line_items(lines)
        return inv

    def _line_items(self, lines: list[tuple[int, str]]) -> list[RawLineItem]:
        items: list[RawLineItem] = []
        in_table = False
        for page, line in lines:
            segs = split2(line)
            words = {w for w in re.findall(r"[a-z]+", line.lower())}
            if not in_table:
                if len(segs) >= 3 and len(words & TABLE_WORDS) >= 3 and not any(_amount(s) for s in segs):
                    in_table = True
                continue
            if segs and TABLE_STOP.match(segs[0]):
                break
            row = self._row(segs, page, line)
            if row:
                items.append(row)
            elif items and not any(_amount(s) for s in segs) and not re.search(r"\d+\.\d{2}", line):
                items[-1].description = f"{items[-1].description} {line.strip()}".strip()
                items[-1].evidence = f"{items[-1].evidence} / {line.strip()}"
        return items

    @staticmethod
    def _row(segs: list[str], page: int, line: str) -> RawLineItem | None:
        m = ROW_RE.match(line.strip()) or ROW_RE_NO_SERIAL.match(line.strip())
        if m:  # right-anchored parse: robust when a column gap collapsed to a single space
            return RawLineItem(description=" ".join(m["desc"].split()), hsn_sac=m["hsn"], quantity=m["qty"],
                               unit_of_measure=m["uom"], unit_price=m["rate"], amount=m["amount"],
                               evidence=line, page=page)
        if len(segs) < 4 or not re.fullmatch(r"\d{1,3}\.?", segs[0]):
            return None
        rest = segs[1:]
        if len(rest) < 3 or not _amount(rest[-1]):
            return None
        amount = rest[-1]
        rate = rest[-2] if _amount(rest[-2]) else None
        tail = rest[:-2] if rate else rest[:-1]
        qty = tail[-1] if tail and QTY.match(tail[-1]) else None
        head = tail[:-1] if qty else tail
        hsn = head[-1] if len(head) > 1 and re.fullmatch(r"\d{4,8}", head[-1]) else None
        desc_parts = head[:-1] if hsn else head
        qnum, uom = (None, None)
        if qty:
            m = re.match(r"^([\d,]*\.?\d+)\s*(.*)$", qty)
            qnum, uom = m.group(1), (m.group(2) or None)
        return RawLineItem(description=" ".join(desc_parts) or None, hsn_sac=hsn, quantity=qnum,
                           unit_of_measure=uom, unit_price=rate, amount=amount, evidence=line, page=page)
