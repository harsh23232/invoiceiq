from __future__ import annotations

import logging
from decimal import Decimal

import pytest

from app.config import Settings
from app.utils.invoice_numbers import normalize_invoice_number
from app.utils.money import format_money, format_quantity, parse_decimal, to_scaled_int
from app.utils.security import RedactingFilter, mask_account


def test_scaled_int_conversion():
    assert to_scaled_int(Decimal("73400.00"), 2) == 7340000
    assert to_scaled_int("41.5", 4) == 415000
    with pytest.raises(TypeError):
        to_scaled_int(0.1, 2)
    with pytest.raises(ValueError):
        to_scaled_int("1.001", 2)


def test_parse_and_format():
    assert parse_decimal("38.76", 2) == Decimal("38.76")
    with pytest.raises(ValueError):
        parse_decimal("38.765", 2)
    with pytest.raises(ValueError):
        parse_decimal("", 2)
    assert format_money(Decimal("-3750")) == "-3750.00"
    assert format_quantity(Decimal("200.0000")) == "200" and format_quantity(Decimal("41.5000")) == "41.5"


def test_invoice_number_normalisation_matches_seed_rule():
    assert normalize_invoice_number("ACME/26-27/0451") == normalize_invoice_number("ACME-26-27-451") == "ACME-26-27-451"
    assert normalize_invoice_number("INV0451") != normalize_invoice_number("INV-451")
    assert normalize_invoice_number("  ") is None


def test_masking_and_log_redaction():
    assert mask_account("001205004567") == "XXXXXXXX4567"
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "paying %s to %s", ("917020045612345", "PO-1001"), None)
    RedactingFilter().filter(rec)
    assert "917020045612345" not in rec.msg and rec.msg.endswith("XXXXXXXXXXX2345 to PO-1001")


def test_paths_resolve_independent_of_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    s = Settings(_env_file=None)
    assert s.dataset_dir.name == "data" and (s.master_dir / "vendors.csv").is_file()
    assert s.policy_path == s.dataset_dir / "master" / "ap_policy.json"


def test_database_inside_dataset_dir_rejected():
    with pytest.raises(ValueError, match="must not live inside"):
        Settings(_env_file=None, database_path="data/master/x.db")
