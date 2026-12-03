"""Phase 6: arithmetic, tax normalisation and tolerance rules (structured input, dry-run API)."""
from __future__ import annotations

import copy
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.models import PurchaseOrderLine

# A clean, fully-billed invoice for PO-1013 (100 x LED lamp @ 1,000; Acme is intra-state -> CGST+SGST)
LAMPS = {
    "invoice_number_raw": "ACME/26-27/0701", "invoice_date": "2026-11-27",
    "vendor_name_raw": "Acme Office Supplies Pvt Ltd", "gstin": "29AAFCA3391K1ZC", "po_reference_raw": "PO-1013",
    "currency": "INR", "bank_account_number": "50200012345678", "bank_ifsc": "HDFC0001234", "tax_inclusive": False,
    "tax_components": [{"type": "CGST", "rate": "9.00", "amount": "9000.00"},
                       {"type": "SGST", "rate": "9.00", "amount": "9000.00"}],
    "subtotal": "100000.00", "tax_amount": "18000.00", "grand_total": "118000.00",
    "line_items": [{"description": "LED desk lamp 12W", "hsn_sac": "9405", "quantity": "100",
                    "unit_of_measure": "pcs", "unit_price": "1000.00", "amount": "100000.00"}]}


def lamps(price: str = "1000.00", qty: str = "100", **over) -> dict:
    r = copy.deepcopy(LAMPS)
    sub = Decimal(price) * Decimal(qty)
    gst = (sub * Decimal("0.09")).quantize(Decimal("0.01"))
    r["line_items"][0].update(unit_price=price, quantity=qty, amount=f"{sub:.2f}")
    r["tax_components"] = [{"type": "CGST", "rate": "9.00", "amount": f"{gst:.2f}"},
                           {"type": "SGST", "rate": "9.00", "amount": f"{gst:.2f}"}]
    r.update(subtotal=f"{sub:.2f}", tax_amount=f"{2 * gst:.2f}", grand_total=f"{sub + 2 * gst:.2f}")
    r.update(over)
    return r


def evaluate(client, record) -> dict:
    out = client.post("/api/invoices/evaluate", json=record)
    assert out.status_code == 200, out.text
    return out.json()


def rule(out, rule_id) -> dict:
    return next(r for r in out["validation_results"] if r["rule_id"] == rule_id)


def test_exact_match_passes_every_financial_rule(client):
    out = evaluate(client, lamps())
    assert out["decision"] == "APPROVE" and out["reason_codes"] == ["ALL_CHECKS_PASSED"]
    for rid in ("R-ARI-01", "R-ARI-02", "R-ARI-03", "R-TAX-01", "R-TAX-02", "R-TAX-03", "R-TOL-01", "R-TOL-02"):
        assert rule(out, rid)["status"] == "PASS", rid
    assert out["metrics"]["unit_price_variance_percent"] == "0.00"
    assert out["financial_comparison"]["authorised"]["expected_subtotal"] == "100000.00"
    assert out["po_balance"]["actual_after"] == {"note": "dry run: nothing persisted"}


def test_within_tolerance_is_a_note(client):
    out = evaluate(client, lamps("1010.00"))                   # +1 %, impact 1,000
    assert out["decision"] == "APPROVE_WITH_NOTE" and out["reason_codes"] == ["WITHIN_TOLERANCE"]
    r = rule(out, "R-TOL-01")
    assert r["status"] == "PASS" and r["observed"] == "1.00"
    assert r["threshold"] == {"max_pct": "2.00", "max_abs_impact_inr": "10000.00"}


def test_excessive_price_variance(client):
    out = evaluate(client, lamps("1100.00"))                   # +10 %
    assert out["decision"] == "HOLD" and out["primary_reason_code"] == "UNIT_PRICE_MISMATCH"
    assert set(out["reason_codes"]) == {"UNIT_PRICE_MISMATCH", "AMOUNT_VARIANCE_EXCEEDED", "PO_BALANCE_EXCEEDED"}
    r = rule(out, "R-TOL-02")
    assert r["observed"] == "110000.00" and r["expected"] == "100000.00" and r["threshold"]["allowed_inr"] == "2000.00"


def test_price_boundaries_are_inclusive(client):
    assert rule(evaluate(client, lamps("1020.00")), "R-TOL-01")["status"] == "PASS"     # exactly 2.00 %
    assert rule(evaluate(client, lamps("1020.01")), "R-TOL-01")["status"] == "FAIL"     # 2.001 %


def test_absolute_cap_applies_with_percentage(client):
    """PO-1019 (6,00,000): 2 % would allow 12,000 but the absolute cap is 10,000 -> allowed = min = 10,000."""
    rec = {**lamps(), "invoice_number_raw": "DPI/7001", "vendor_name_raw": "Deccan Packaging Industries",
           "gstin": "36AAHFD2264Q1Z0", "po_reference_raw": "PO-1019", "bank_account_number": "38912345678",
           "bank_ifsc": "SBIN0020345",
           "tax_components": [{"type": "IGST", "rate": "18.00", "amount": "109800.00"}],
           "subtotal": "610000.00", "tax_amount": "109800.00", "grand_total": "719800.00",
           "line_items": [{"description": "Corrugated boxes 7-ply 24x18x18", "hsn_sac": "4819", "quantity": "5000",
                           "unit_of_measure": "pcs", "unit_price": "122.00", "amount": "610000.00"}]}
    out = evaluate(client, rec)
    assert rule(out, "R-TOL-02")["threshold"]["allowed_inr"] == "10000.00"
    assert out["decision"] == "APPROVE_WITH_NOTE"            # variance exactly 10,000 -> inclusive pass


def test_tax_inclusive_prices_are_normalised(client):
    rec = lamps(tax_inclusive=True)
    rec["line_items"][0].update(unit_price="1180.00", amount="118000.00")
    out = evaluate(client, rec)
    assert out["decision"] == "APPROVE_WITH_NOTE" and out["reason_codes"] == ["TAX_INCLUSIVE_NORMALIZED"]
    line = out["financial_comparison"]["lines"][0]
    assert line["unit_price_ex_gst"] == "1000.00" and line["gst_rate_source"] == "PO_LINE"
    assert out["invoice"]["subtotal_ex_gst"] == "100000.00"
    assert rule(out, "R-TOL-01")["observed"] == "0.00"


def test_tax_inclusive_ledger_books_taxable_value(client):
    rec = lamps(tax_inclusive=True)
    rec["line_items"][0].update(unit_price="1180.00", amount="118000.00")
    out = client.post("/api/invoices/submit", json=rec).json()
    row = client.get(f"/api/invoice-history/{out['ledger_invoice_id']}").json()
    assert row["subtotal"] == "100000.00" and row["total_amount"] == "118000.00"      # taxable, not gross
    assert client.get("/api/purchase-orders/PO-1013").json()["committed_amount"] == "100000.00"


def test_inclusive_without_any_rate_is_unresolved(client):
    rec = lamps(tax_inclusive=True, tax_components=[], tax_amount=None, grand_total="118000.00")
    rec["line_items"][0].update(description="Unlisted gadget", unit_price="1180.00", amount="118000.00")
    out = evaluate(client, rec)                                # no PO line matched, no printed rate
    assert "TAX_UNRESOLVED" in out["reason_codes"] and out["decision"] == "HOLD"


def test_no_tax_and_no_inclusive_statement(client):
    out = evaluate(client, lamps(tax_components=[], tax_amount=None, grand_total="100000.00", tax_inclusive=None))
    assert out["reason_codes"] == ["TAX_UNRESOLVED"]
    assert rule(out, "R-TAX-02")["status"] == "NOT_APPLICABLE"


def test_wrong_grand_total_is_flagged_not_corrected(client):
    out = evaluate(client, lamps(grand_total="121000.00"))
    assert out["reason_codes"] == ["INVOICE_TOTAL_MISMATCH"]
    fc = out["financial_comparison"]
    assert fc["printed"]["grand_total"] == "121000.00" and fc["calculated"]["grand_total"] == "118000.00"
    assert out["invoice"]["grand_total"] == "121000.00"


@pytest.mark.parametrize("grand,status", [("118001.00", "PASS"), ("118001.01", "FAIL"), ("117999.00", "PASS")])
def test_rounding_boundary(client, grand, status):
    assert rule(evaluate(client, lamps(grand_total=grand)), "R-ARI-03")["status"] == status


def test_line_amount_mismatch(client):
    rec = lamps()
    rec["line_items"][0]["amount"] = "100500.00"
    rec["subtotal"] = "100500.00"
    out = evaluate(client, rec)
    assert "LINE_AMOUNT_MISMATCH" in out["reason_codes"]


def test_tax_amount_mismatch(client):
    rec = lamps()
    rec["tax_components"][0]["amount"] = "9500.00"
    rec.update(tax_amount="18500.00", grand_total="118500.00")
    assert "TAX_AMOUNT_MISMATCH" in evaluate(client, rec)["reason_codes"]


def test_wrong_gst_type(client):
    rec = lamps(tax_components=[{"type": "IGST", "rate": "18.00", "amount": "18000.00"}])
    out = evaluate(client, rec)
    assert out["reason_codes"] == ["TAX_TYPE_MISMATCH"]
    assert rule(out, "R-TAX-02")["expected"] == ["CGST", "SGST"]


def test_mixed_tax_rates_use_each_po_line_rate(client, engine):
    """PO-1001 with its stapler line re-rated to 12 % (in the throw-away test DB only)."""
    with Session(engine) as s:
        s.get(PurchaseOrderLine, "PO-1001-03").tax_rate = Decimal("12.00")
        s.commit()
    base = {**LAMPS, "invoice_number_raw": "ACME/26-27/0702", "po_reference_raw": "PO-1001", "subtotal": "73400.00",
            "line_items": [
                {"description": "A4 paper ream 75gsm", "quantity": "200", "unit_price": "245.00", "amount": "49000.00"},
                {"description": "Ballpoint pens (box of 50)", "quantity": "40", "unit_price": "310.00", "amount": "12400.00"},
                {"description": "Stapler - heavy duty", "quantity": "25", "unit_price": "480.00", "amount": "12000.00"}]}
    # 61,400 @ 18 % + 12,000 @ 12 % = 11,052 + 1,440 = 12,492 (CGST/SGST 6,246 each; no single printed rate)
    ok = {**base, "tax_components": [{"type": "CGST", "amount": "6246.00"}, {"type": "SGST", "amount": "6246.00"}],
          "tax_amount": "12492.00", "grand_total": "85892.00"}
    out = evaluate(client, ok)
    assert rule(out, "R-TAX-03")["status"] == "PASS" and out["decision"] == "APPROVE"
    flat = {**base, "tax_components": [{"type": "CGST", "rate": "9", "amount": "6606.00"},
                                       {"type": "SGST", "rate": "9", "amount": "6606.00"}],
            "tax_amount": "13212.00", "grand_total": "86612.00"}
    assert "TAX_AMOUNT_MISMATCH" in evaluate(client, flat)["reason_codes"]


def test_partial_invoice_compared_with_billed_quantity_not_full_po(client):
    rec = {**LAMPS, "invoice_number_raw": "ACME/26-27/0703", "po_reference_raw": "PO-1001",
           "tax_components": [{"type": "CGST", "rate": "9", "amount": "2205.00"},
                              {"type": "SGST", "rate": "9", "amount": "2205.00"}],
           "subtotal": "24500.00", "tax_amount": "4410.00", "grand_total": "28910.00",
           "line_items": [{"description": "A4 paper ream 75gsm", "quantity": "100", "unit_of_measure": "ream",
                           "unit_price": "245.00", "amount": "24500.00"}]}
    out = evaluate(client, rec)
    assert out["decision"] == "APPROVE" and out["reason_codes"] == ["VALID_PARTIAL_INVOICE"]
    assert rule(out, "R-TOL-02")["expected"] == "24500.00"        # 100 x 245, not the 73,400 PO total
    assert out["po_balance"]["proposed_after"]["remaining_authorisation"] == "48900.00"


def test_financial_checks_skip_when_currency_differs(client):
    out = evaluate(client, lamps(currency="USD"))
    assert out["reason_codes"] == ["CURRENCY_MISMATCH"]
    assert rule(out, "R-TOL-01")["status"] == "NOT_EVALUATED" and rule(out, "R-BIL-03")["status"] == "NOT_EVALUATED"
