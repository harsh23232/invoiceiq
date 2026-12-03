"""GSTIN structural validation (format + mod-36 check character).

A structurally valid GSTIN is NOT proof that the registration exists or is active on the
GST portal - no external verification is performed.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

_B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_FORMAT = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
GSTIN_LOOSE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]\b")


def normalize_gstin(raw: str | None) -> str | None:
    if not raw:
        return None
    g = re.sub(r"[\s\-./]", "", raw).upper()
    return g or None


def checksum_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        p = _B36.index(ch) * (2 if i % 2 else 1)
        total += p // 36 + p % 36
    return _B36[(36 - total % 36) % 36]


@dataclass
class GstinCheck:
    present: bool
    normalized: str | None
    format_valid: bool
    checksum_valid: bool
    state_code: str | None
    pan: str | None
    note: str = "Structural check only; not verified against the GST portal."

    def as_dict(self) -> dict:
        return asdict(self)


def check_gstin(raw: str | None) -> GstinCheck:
    g = normalize_gstin(raw)
    if not g:
        return GstinCheck(False, None, False, False, None, None)
    fmt = bool(GSTIN_FORMAT.match(g))
    ok = fmt and checksum_char(g[:14]) == g[14]
    return GstinCheck(True, g, fmt, ok, g[:2] if fmt else None, g[2:12] if fmt else None)
