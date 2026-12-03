from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.models import PurchaseOrder
from app.services.balances import BalanceService
from app.services.po_matching import POMatcher, desc_key, period
from app.services.vendor_verification import verify_vendor
from conftest import DATA, expected_outcomes, requires_tesseract, structured

EXPECTED = expected_outcomes()
SCOPE = {"PO_NOT_FOUND", "PO_VENDOR_MISMATCH", "PO_CLOSED", "PO_CANCELLED", "PO_ON_HOLD", "MISSING_PO_REFERENCE",
         "AMBIGUOUS_PO_MATCH", "BUNDLED_SCOPE_MATCH", "BUNDLED_SCOPE_UNVERIFIED", "LINE_NOT_ON_PO", "CURRENCY_MISMATCH"}


@pytest.fixture
def run(engine, seeded, policy, settings):
    matcher = POMatcher(settings, policy, BalanceService(policy.consuming_statuses))

    def go(name_or_inv, vendor_id=None):
        inv = structured(name_or_inv).structured if isinstance(name_or_inv, str) else name_or_inv
        with Session(engine) as s:
            v = verify_vendor(s, policy, settings, vendor_name=inv.v("vendor_name"), gstin=inv.v("vendor_gstin"))
            return matcher.match(s, inv, v)
    return go


@pytest.mark.parametrize("name", [n for n in EXPECTED if n != "inv_06_evergreen.pdf"])
def test_dataset_po_matching_against_expected(run, name):
    exp = EXPECTED[name]
    r = run(name)
    assert (r.po_id or "") == exp["expected_po_id"]
    assert ";".join(r.candidate_po_ids) == exp["expected_candidate_po_ids"]
    assert set(r.reason_codes) & SCOPE == set(exp["expected_reason_codes"].split(";")) & SCOPE


def test_explicit_line_level(run):
    r = run("inv_01_acme.pdf")
    assert r.status == "MATCHED" and r.matching_mode == "LINE_LEVEL" and not r.unmatched_invoice_lines
    assert [m.po_line_id for m in r.line_matches] == ["PO-1001-01", "PO-1001-02", "PO-1001-03"]
    assert r.po_checks["owned_by_vendor"] and r.po_checks["currency_matches"] and r.po_checks["invoice_not_before_po"]
    assert r.financials["available_balance"] == "73400.00"


def test_fractional_quantity_and_partial_invoice(run):
    r = run("inv_02_cloudnine.pdf")
    m = r.line_matches[1]
    assert m.po_line_id == "PO-1003-02" and m.invoice["quantity"] == "41.5" and m.po["ordered_quantity"] == "40"
    r = run("inv_04_brightpath.pdf")
    m = r.line_matches[0]
    assert r.matching_mode == "LINE_LEVEL" and m.po_line_id == "PO-1002-01"
    assert (m.po["committed_quantity"], m.po["remaining_quantity"]) == ("1", "2")
    assert r.financials["committed_amount"] == "50000.00" and r.financials["available_balance"] == "100000.00"


def test_reordered_lines_and_one_to_one(run):
    inv = structured("inv_01_acme.pdf").structured.model_copy(deep=True)
    inv.line_items = list(reversed(inv.line_items))
    for i, li in enumerate(inv.line_items, 1):
        li.line_no = i
    r = run(inv)
    assert [m.po_line_id for m in r.line_matches] == ["PO-1001-03", "PO-1001-02", "PO-1001-01"]
    dup = inv.model_copy(deep=True)
    dup.line_items = [inv.line_items[0], inv.line_items[0].model_copy(update={"line_no": 2})]
    r = run(dup)
    assert sorted(filter(None, (m.po_line_id for m in r.line_matches))) == ["PO-1001-03"]   # PO line used once
    assert r.unmatched_invoice_lines == [2] and "LINE_NOT_ON_PO" in r.reason_codes


@requires_tesseract
def test_bundled_scope_on_scanned_invoice(run):
    r = run("inv_06_evergreen.pdf")
    assert r.matching_mode == "BUNDLED_SCOPE" and r.reason_codes == ["BUNDLED_SCOPE_MATCH"]
    b = r.bundled_scope
    assert b["scope_aliases_found"] and b["period_matches"] and b["hsn_matches"] and b["amount_equals_remaining"]


def test_bundled_unrelated_scope_rejected_despite_matching_total(run):
    inv = structured("inv_16_evergreen.pdf").structured.model_copy(deep=True)
    li = inv.line_items[0]
    li.description, li.amount, li.unit_price = "Pest control and garden maintenance - November 2026", "165000.00", "165000.00"
    inv.fields["po_reference"].value = "PO-1005"
    inv.fields["subtotal"].value = "165000.00"
    r = run(inv)
    assert r.matching_mode == "UNRESOLVED" and r.reason_codes == ["BUNDLED_SCOPE_UNVERIFIED"]
    assert r.bundled_scope["amount_equals_remaining"] and not r.bundled_scope["scope_covers_all_remaining_lines"]


def test_missing_po_single_suggestion_with_components(run):
    r = run("inv_07_deccan.pdf")
    assert r.status == "SUGGESTED" and r.suggested_po_id == "PO-1006" and r.po_id is None
    top = r.candidates[0]
    assert top.po_id == "PO-1006" and set(top.components) == {"description", "price_quantity", "amount", "hsn", "date"}
    assert r.reason_codes == ["MISSING_PO_REFERENCE"] and r.severity == "HOLD"


def test_ambiguous_po_never_auto_selected(run):
    r = run("inv_16_evergreen.pdf")
    assert r.status == "AMBIGUOUS" and r.suggested_po_id is None and r.po_id is None
    assert r.candidate_po_ids == ["PO-1015", "PO-1016"] and "AMBIGUOUS_PO_MATCH" in r.reason_codes


def test_explicit_invalid_po_is_not_substituted(run):
    inv = structured("inv_01_acme.pdf").structured.model_copy(deep=True)
    inv.fields["po_reference"].value = "PO-1099"
    r = run(inv)
    assert r.status == "NOT_FOUND" and r.po_id is None and r.candidates == [] and r.reason_codes == ["PO_NOT_FOUND"]


@pytest.mark.parametrize("po, code", [("PO-1006", "PO_VENDOR_MISMATCH")])
def test_po_of_other_vendor(run, po, code):
    inv = structured("inv_01_acme.pdf").structured.model_copy(deep=True)
    inv.fields["po_reference"].value = po
    r = run(inv)
    assert r.po_id == po and code in r.reason_codes and "LINE_MATCHING_NOT_EVALUATED" in r.warnings


def test_po_status_codes(run, engine):
    with Session(engine) as s, s.begin():
        s.get(PurchaseOrder, "PO-1001").po_status = "ON_HOLD"
    assert "PO_ON_HOLD" in run("inv_01_acme.pdf").reason_codes
    with Session(engine) as s, s.begin():
        s.get(PurchaseOrder, "PO-1001").po_status = "CANCELLED"
    assert "PO_CANCELLED" in run("inv_01_acme.pdf").reason_codes


def test_currency_mismatch(run):
    inv = structured("inv_09_cloudnine.pdf").structured.model_copy(deep=True)
    inv.fields["currency"].value = "USD"
    assert "CURRENCY_MISMATCH" in run(inv).reason_codes


def test_unresolved_vendor_does_not_search_candidates(run):
    inv = structured("inv_07_deccan.pdf").structured.model_copy(deep=True)
    inv.fields["vendor_gstin"].value, inv.fields["vendor_name"].value = None, "Unknown Supplier"
    r = run(inv)
    assert r.status == "NOT_EVALUATED" and r.candidates == [] and r.reason_codes == ["MISSING_PO_REFERENCE"]


def test_matching_never_changes_balances(run, engine, policy):
    bal = BalanceService(policy.consuming_statuses)
    with Session(engine) as s:
        before = {p.po_id: bal.po_balance(s, p) for p in s.query(PurchaseOrder)}
    for name in ("inv_01_acme.pdf", "inv_04_brightpath.pdf", "inv_07_deccan.pdf", "inv_16_evergreen.pdf"):
        run(name)
    with Session(engine) as s:
        assert {p.po_id: bal.po_balance(s, p) for p in s.query(PurchaseOrder)} == before


def test_description_helpers():
    assert desc_key("Housekeeping services - Nov 2026") == "housekeeping"
    assert period("Integrated facility management services - November 2026") == (11, 2026)
    assert period("no period here") is None


def test_dry_run_endpoint(client):
    r = client.post("/api/purchase-orders/match", json={
        "vendor_id": "V-04", "invoice_date": "2026-11-24", "subtotal": "138000.00",
        "line_items": [{"description": "Bubble wrap roll 1m x 100m", "quantity": "120", "unit_of_measure": "roll",
                        "unit_price": "1150.00", "amount": "138000.00"}]})
    body = r.json()
    assert r.status_code == 200 and body["status"] == "SUGGESTED" and body["suggested_po_id"] == "PO-1006"
    assert client.post("/api/purchase-orders/match", json={"vendor_id": "V-99"}).status_code == 404
