"""Deterministic normalisation of extracted (string) values. Raw values are always kept
alongside; nothing here guesses or repairs content - unparseable input returns None plus a
reason so the caller can flag it."""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.utils.invoice_numbers import normalize_invoice_number  # noqa: F401  (re-export)

_CURRENCY_TOKENS = re.compile(r"(₹|\bRs\.?|\bINR\b|\bRupees?\b)", re.I)

UOM_SYNONYMS = {
    "pcs": {"pc", "pcs", "piece", "pieces", "no", "nos", "number", "unit", "units", "ea", "each", "qty"},
    "hour": {"hr", "hrs", "hour", "hours", "h"},
    "month": {"month", "months", "mon", "mo", "mth", "mths"},
    "day": {"day", "days"},
    "box": {"box", "boxes", "bx"},
    "roll": {"roll", "rolls"},
    "ream": {"ream", "reams"},
    "seat": {"seat", "seats", "user", "users", "licence", "license", "licences", "licenses"},
    "lot": {"lot", "lots", "ls", "lumpsum", "lump"},
    "tranche": {"tranche", "tranches"},
    "job": {"job", "jobs"},
    "sheet": {"sheet", "sheets"},
    "kg": {"kg", "kgs", "kilogram", "kilograms"},
    "ltr": {"l", "ltr", "ltrs", "litre", "litres", "liter", "liters"},
    "m": {"m", "mtr", "mtrs", "metre", "metres", "meter", "meters"},
}
_UOM_LOOKUP = {s: k for k, v in UOM_SYNONYMS.items() for s in v}


def normalize_uom(raw: str | None) -> str | None:
    if not raw:
        return None
    key = re.sub(r"[^a-z]", "", raw.lower())
    return _UOM_LOOKUP.get(key, key or None)


def parse_money(raw: str | None) -> tuple[Decimal | None, str | None]:
    """'Rs.2,05,000.00' / '₹ 1,18,000' / '(1,000.00)' / '1 180,50'? -> Decimal. Returns (value, problem)."""
    if raw is None or str(raw).strip() == "":
        return None, None
    s = _CURRENCY_TOKENS.sub("", str(raw)).strip()
    neg = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = s.strip("()-+ ").replace(",", "").replace(" ", "")
    s = s.rstrip("/-")  # '1,65,000/-' Indian style
    if not re.fullmatch(r"\d+(\.\d+)?", s):
        return None, f"not a monetary amount: {raw!r}"
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None, f"not a monetary amount: {raw!r}"
    if -d.as_tuple().exponent > 2:
        return d, f"more than 2 decimal places: {raw!r}"
    return (-d if neg else d), None


def parse_quantity(raw: str | None) -> tuple[Decimal | None, str | None, str | None]:
    """'41.5 hour' -> (41.5, 'hour', None); '5,000 pcs' -> (5000, 'pcs', None)."""
    if raw is None or str(raw).strip() == "":
        return None, None, None
    m = re.fullmatch(r"\s*([\d,]*\.?\d+)\s*([A-Za-z][A-Za-z./]*)?\s*", str(raw))
    if not m:
        return None, None, f"not a quantity: {raw!r}"
    try:
        return Decimal(m.group(1).replace(",", "")), m.group(2), None
    except InvalidOperation:
        return None, None, f"not a quantity: {raw!r}"


def parse_rate(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)", str(raw))
    return Decimal(m.group(1)) if m else None


_DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y", "%d.%m.%y",
                 "%d %b %Y", "%d-%b-%Y", "%d %B %Y", "%d-%B-%Y", "%b %d, %Y", "%B %d, %Y", "%d %b, %Y",
                 "%d %B, %Y"]


def parse_date(raw: str | None) -> tuple[date | None, str | None]:
    """Day-first (Indian convention) for numeric dates; documented assumption."""
    if raw is None or str(raw).strip() == "":
        return None, None
    s = re.sub(r"\s+", " ", str(raw).strip().rstrip(".,"))
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s, flags=re.I)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date(), None
        except ValueError:
            continue
    return None, f"unrecognised date: {raw!r}"


def normalize_currency(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip()
    if re.search(r"₹|\bRs\.?|\bINR\b|rupee", s, re.I):
        return "INR"
    m = re.fullmatch(r"[A-Za-z]{3}", s)
    return s.upper() if m else None


def normalize_ifsc(raw: str | None) -> str | None:
    if not raw:
        return None
    s = re.sub(r"\s", "", raw).upper()
    return s or None


IFSC_FORMAT = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")


def normalize_account(raw: str | None) -> str | None:
    """Digits only, leading zeros preserved (it is an identifier, not a number)."""
    if not raw:
        return None
    s = re.sub(r"[\s\-]", "", raw)
    return s or None


_PO_PATTERN = re.compile(r"P\.?\s*O\.?\s*(?:NO\.?|NUMBER|#)?\s*[-:#/.]?\s*(\d{2,})", re.I)


def normalize_po_reference(raw: str | None) -> str | None:
    """'PO-1001', 'po 1001', 'P.O. No. 1001', 'PO#1001' -> 'PO-1001'. Other formats: uppercase, trimmed."""
    if not raw or not raw.strip():
        return None
    m = _PO_PATTERN.search(raw)
    if m:
        return f"PO-{m.group(1)}"
    return re.sub(r"\s+", "", raw).upper()


def norm_text(s: str | None) -> str:
    return " ".join((s or "").split()).lower()


def money_str(d: Decimal | None) -> str | None:
    return None if d is None else f"{d:.2f}"


def qty_str(d: Decimal | None) -> str | None:
    return None if d is None else format(d.normalize(), "f")
