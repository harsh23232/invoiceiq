"""Masking helpers and a logging filter that redacts bank-account-like digit runs."""
from __future__ import annotations

import logging
import re

_ACCOUNT_RUN = re.compile(r"(?<!\d)(\d{5,14})(\d{4})(?!\d)")  # 9-18 digit runs


def mask_account(number: str | None) -> str | None:
    """'001205004567' -> 'XXXXXXXX4567' (length preserved, last 4 visible)."""
    if not number:
        return number
    if len(number) <= 4:
        return "X" * len(number)
    return "X" * (len(number) - 4) + number[-4:]


def redact(text: str) -> str:
    return _ACCOUNT_RUN.sub(lambda m: "X" * len(m.group(1)) + m.group(2), text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def configure_logging(level: str) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    if not any(getattr(h, "_invoiceiq", False) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
        handler.addFilter(RedactingFilter())
        handler._invoiceiq = True  # type: ignore[attr-defined]
        root.addHandler(handler)
