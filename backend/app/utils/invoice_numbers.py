"""Invoice-number normalisation exactly as defined in ap_policy.json (duplicate_detection.normalisation)."""
from __future__ import annotations

import re

_TOKEN = re.compile(r"[A-Z0-9]+")


def normalize_invoice_number(raw: str | None) -> str | None:
    """Uppercase, split on non-alphanumerics, strip leading zeros of purely numeric tokens,
    join with '-'.  'ACME/26-27/0451' -> 'ACME-26-27-451'."""
    if not raw or not raw.strip():
        return None
    return "-".join((t.lstrip("0") or "0") if t.isdigit() else t for t in _TOKEN.findall(raw.upper()))
