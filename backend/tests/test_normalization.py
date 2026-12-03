from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.services import normalization as nz
from app.utils.gstin import check_gstin


@pytest.mark.parametrize("raw, value", [
    ("1,18,000.00", "118000.00"), ("Rs.2,05,000.00", "205000.00"), ("₹ 1,65,000", "165000"),
    ("INR 41.50", "41.50"), ("1,234,567.89", "1234567.89"), ("(1,000.00)", "-1000.00"), ("1,65,000/-", "165000"),
])
def test_parse_money(raw, value):
    d, prob = nz.parse_money(raw)
    assert d == Decimal(value) and prob is None


@pytest.mark.parametrize("raw", ["abc", "1.2.3", "12,00,0x"])
def test_parse_money_rejects(raw):
    d, prob = nz.parse_money(raw)
    assert d is None and prob


def test_parse_money_flags_excess_precision():
    d, prob = nz.parse_money("10.005")
    assert d == Decimal("10.005") and "decimal places" in prob


@pytest.mark.parametrize("raw, iso", [
    ("20/11/2026", "2026-11-20"), ("21-Nov-2026", "2026-11-21"), ("18 Nov 2026", "2026-11-18"),
    ("26.11.2026", "2026-11-26"), ("2026-11-27", "2026-11-27"), ("05/01/2026", "2026-01-05"),  # day-first
    ("November 3, 2026", "2026-11-03"), ("3rd Nov 2026", "2026-11-03"),
])
def test_parse_date(raw, iso):
    d, prob = nz.parse_date(raw)
    assert d == date.fromisoformat(iso) and prob is None


def test_parse_date_rejects_garbage():
    assert nz.parse_date("32/13/2026")[0] is None and nz.parse_date("soon")[1]


@pytest.mark.parametrize("raw, qty, uom", [("41.5 hour", "41.5", "hour"), ("5,000 pcs", "5000", "pcs"),
                                           ("1", "1", None), ("0.25hrs", "0.25", "hrs")])
def test_parse_quantity(raw, qty, uom):
    q, u, prob = nz.parse_quantity(raw)
    assert q == Decimal(qty) and u == uom and prob is None


@pytest.mark.parametrize("raw, norm", [("hrs", "hour"), ("Nos", "pcs"), ("months", "month"), ("Rolls", "roll"),
                                       ("pcs", "pcs"), ("tranche", "tranche"), ("widgets", "widgets")])
def test_normalize_uom(raw, norm):
    assert nz.normalize_uom(raw) == norm


@pytest.mark.parametrize("raw, norm", [("PO-1001", "PO-1001"), ("po 1001", "PO-1001"), ("P.O. No. 1010", "PO-1010"),
                                       ("PO#1003", "PO-1003"), ("  ", None), ("REF/77", "REF/77")])
def test_normalize_po(raw, norm):
    assert nz.normalize_po_reference(raw) == norm


def test_identifiers():
    assert nz.normalize_account("0012 0500-4567") == "001205004567"           # leading zeros kept
    assert nz.normalize_ifsc(" hdfc0001234 ") == "HDFC0001234"
    assert nz.normalize_currency("Rs.") == nz.normalize_currency("₹") == nz.normalize_currency("INR") == "INR"
    assert nz.normalize_currency("usd") == "USD" and nz.normalize_currency("dollars") is None


def test_gstin_check():
    ok = check_gstin("29AAFCA3391K1ZC")
    assert ok.format_valid and ok.checksum_valid and ok.state_code == "29" and ok.pan == "AAFCA3391K"
    bad = check_gstin("29AAFCA3391K1ZD")
    assert bad.format_valid and not bad.checksum_valid
    assert not check_gstin("NOT-A-GSTIN").format_valid and not check_gstin(None).present
    assert check_gstin(" 29aafca3391k1zc ").checksum_valid                   # normalised before checking
