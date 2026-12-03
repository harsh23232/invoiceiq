"""Phase 7: layered duplicate detection, partial billing and cumulative authorisation."""
from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models import InvoiceRecord
from app.services.duplicate_detection import DuplicateDetector, financial_year
from app.utils.invoice_numbers import normalize_invoice_number
from test_financial_validation import LAMPS, evaluate, rule

# H-0010 in the seed: V-01, 'ACME/26-27/0451', 2026-11-04, total 35,400, APPROVED (PO-0999, now CLOSED)
H10 = {**LAMPS, "invoice_number_raw": "ACME-26-27-451", "invoice_date": "2026-11-04", "po_reference_raw": "PO-0999",
       "tax_components": [{"type": "CGST", "rate": "9", "amount": "2700.00"},
                          {"type": "SGST", "rate": "9", "amount": "2700.00"}],
       "subtotal": "30000.00", "tax_amount": "5400.00", "grand_total": "35400.00",
       "line_items": [{"description": "Whiteboard markers (box of 10)", "quantity": "100", "unit_price": "150.00",
                       "amount": "15000.00"},
                      {"description": "Desk organisers", "quantity": "40", "unit_price": "375.00", "amount": "15000.00"}]}


def detector(policy):
    return DuplicateDetector(policy)


# ============================================================================ duplicates
def test_normalisation_handles_formatting_but_not_mixed_tokens():
    assert normalize_invoice_number("ACME/26-27/0451") == normalize_invoice_number("ACME-26-27-451") == "ACME-26-27-451"
    assert normalize_invoice_number("acme 26 27 451") == "ACME-26-27-451"
    assert normalize_invoice_number("INV0451") != normalize_invoice_number("INV451")       # not over-merged


def test_formatted_number_is_a_confirmed_duplicate(client):
    out = evaluate(client, H10)
    assert out["decision"] == "REJECT" and set(out["reason_codes"]) == {"DUPLICATE_INVOICE", "PO_CLOSED"}
    assert out["duplicate"]["classification"] == "CONFIRMED_DUPLICATE"
    m = out["duplicate"]["matches"][0]
    assert m["invoice_id"] == "H-0010" and m["same_date"] is True and m["total_difference"] == "0.00"
    assert m["financial_year"] == "FY2026-27"


def test_same_number_different_date_is_potential_duplicate(client):
    out = evaluate(client, {**H10, "invoice_number_raw": "ACME/26-27/451", "invoice_date": "2026-11-21"})
    assert "SUSPECTED_DUPLICATE" in out["reason_codes"] and "DUPLICATE_INVOICE" not in out["reason_codes"]
    assert out["duplicate"]["classification"] == "POTENTIAL_DUPLICATE"


def test_same_number_from_another_vendor_is_not_a_duplicate(engine, seeded, policy):
    with Session(engine) as s:
        r = detector(policy).check(s, vendor_id="V-04", invoice_number_raw="ACME/26-27/0451",
                                   invoice_date=date(2026, 11, 4), grand_total=Decimal("35400.00"),
                                   document_sha256=None)
    assert r.classification == "SEPARATE_INVOICE" and r.matches == []
    assert r.other_vendor_same_number[0]["invoice_id"] == "H-0010"
    assert next(x for x in r.rules if x.rule_id == "R-DUP-02").status == "PASS"


def test_rejected_invoice_stays_eligible_for_resubmission(engine, seeded, policy):
    with Session(engine) as s:   # H-0009 DPI/1105 (V-04) was REJECTED
        r = detector(policy).check(s, vendor_id="V-04", invoice_number_raw="DPI-1105", invoice_date=date(2026, 11, 20),
                                   grand_total=Decimal("12980.00"), document_sha256=None)
    assert r.classification == "CORRECTED_RESUBMISSION" and r.supersedes == ["H-0009"]


def test_window_days_limits_number_matches(engine, seeded, policy):
    with Session(engine) as s:   # 392 days after H-0010 -> outside the 365-day window
        r = detector(policy).check(s, vendor_id="V-01", invoice_number_raw="ACME/26-27/0451",
                                   invoice_date=date(2027, 12, 1), grand_total=Decimal("35400.00"), document_sha256=None)
    assert r.classification == "SEPARATE_INVOICE"
    assert any("outside the 365-day window" in e for e in r.evidence)


def test_document_hash_layer_runs_without_an_invoice_number(engine, seeded, policy):
    with Session(engine) as s:
        s.get(InvoiceRecord, "H-0003").document_hash = "a" * 64
        s.commit()
        r = detector(policy).check(s, vendor_id=None, invoice_number_raw=None, invoice_date=None, grand_total=None,
                                   document_sha256="a" * 64)
    assert r.classification == "EXACT_DOCUMENT_DUPLICATE"
    rules = {x.rule_id: x for x in r.rules}
    assert rules["R-DUP-01"].reason_code == "DUPLICATE_INVOICE" and rules["R-DUP-02"].status == "NOT_EVALUATED"


def test_missing_number_is_not_evaluated_not_passed(client):
    out = evaluate(client, {**LAMPS, "invoice_number_raw": None})
    assert out["reason_codes"] == ["MISSING_INVOICE_NUMBER"]
    assert rule(out, "R-DUP-02")["status"] == "NOT_EVALUATED"


def test_financial_year():
    assert financial_year(date(2026, 3, 31)) == "FY2025-26" and financial_year(date(2026, 4, 1)) == "FY2026-27"


# ============================================================================ cumulative billing
def cloudnine(number: str, lines: list[tuple[str, str, str]]) -> dict:
    """Invoice against PO-1003 (25 seats @ 8,400 + 40 h @ 2,500; partial billing allowed; band 6,200)."""
    items, sub = [], Decimal(0)
    for desc, qty, price in lines:
        amt = Decimal(qty) * Decimal(price)
        sub += amt
        items.append({"description": desc, "quantity": qty, "unit_price": price, "amount": f"{amt:.2f}"})
    gst = (sub * Decimal("0.09")).quantize(Decimal("0.01"))
    return {"invoice_number_raw": number, "invoice_date": "2026-11-27",
            "vendor_name_raw": "Cloudnine Software Solutions Pvt Ltd", "gstin": "29AADCC5518P1Z5",
            "po_reference_raw": "PO-1003", "currency": "INR", "bank_account_number": "917020045612345",
            "bank_ifsc": "UTIB0000123", "tax_inclusive": False,
            "tax_components": [{"type": "CGST", "rate": "9", "amount": f"{gst:.2f}"},
                               {"type": "SGST", "rate": "9", "amount": f"{gst:.2f}"}],
            "subtotal": f"{sub:.2f}", "tax_amount": f"{2 * gst:.2f}", "grand_total": f"{sub + 2 * gst:.2f}",
            "line_items": items}


LIC, IMPL = "Inventory module licence - annual", "Implementation support"


def test_valid_partial_billing_and_projection(client):
    out = client.post("/api/invoices/submit", json=cloudnine("CN/T/1", [(IMPL, "10", "2500.00")])).json()
    assert out["decision"] == "APPROVE" and out["reason_codes"] == ["VALID_PARTIAL_INVOICE"]
    cb = out["cumulative_billing"]
    assert cb["amounts"]["committed_before"] == "0.00" and cb["amounts"]["projected_commitment"] == "25000.00"
    assert cb["projected_po_status"] == "PARTIALLY_BILLED" and cb["is_partial"] is True
    assert out["po_balance"]["actual_after"]["po_status"] == "PARTIALLY_BILLED"
    assert out["po_balance"]["actual_after"]["line_quantities"]["PO-1003-02"]["committed"] == "10"


def test_repeated_small_deviations_cannot_exceed_the_po_band(client):
    """Each invoice is within its own tolerance, but the PO-lifetime band (6,200) can be used only once."""
    a = client.post("/api/invoices/submit", json=cloudnine("CN/T/2", [(LIC, "26", "8400.00")])).json()   # qty +4 %
    b = client.post("/api/invoices/submit", json=cloudnine("CN/T/3", [(IMPL, "35", "2500.00")])).json()  # exact
    assert a["decision"] == "APPROVE_WITH_NOTE" and a["reason_codes"] == ["WITHIN_TOLERANCE"]
    assert b["decision"] == "APPROVE" and b["cumulative_billing"]["amounts"]["projected_commitment"] == "305900.00"
    assert client.get("/api/purchase-orders/PO-1003").json()["po_status"] == "PARTIALLY_BILLED"
    # the last 5 hours are priced and counted exactly, yet cumulative 3,18,400 > cap 3,16,200
    c = client.post("/api/invoices/submit", json=cloudnine("CN/T/4", [(IMPL, "5", "2500.00")])).json()
    assert c["decision"] == "HOLD" and c["reason_codes"] == ["PO_BALANCE_EXCEEDED"]
    assert c["metrics"]["amount_variance_percent"] == "0.00" and c["metrics"]["quantity_variance_percent"] == "0.00"
    assert client.get("/api/purchase-orders/PO-1003").json()["committed_amount"] == "305900.00"


def test_quantity_overbilling_is_cumulative(client):
    first = client.post("/api/invoices/submit", json=cloudnine("CN/T/5", [(IMPL, "40", "2500.00")])).json()
    assert first["decision"] == "APPROVE"
    again = client.post("/api/invoices/submit", json=cloudnine("CN/T/6", [(IMPL, "2.5", "2500.00")])).json()
    assert "QUANTITY_EXCEEDED" in again["reason_codes"]          # 42.5 > 40 x 1.05 even though 2.5 h is small
    proj = next(l for l in again["cumulative_billing"]["lines"] if l["po_line_id"] == "PO-1003-02")
    assert proj["committed_quantity_before"] == "40" and proj["projected_quantity"] == "42.5" and not proj["within_limit"]


def test_held_and_rejected_never_consume_and_paid_is_not_double_counted(client, engine):
    held = client.post("/api/invoices/submit", json=cloudnine("CN/T/7", [(IMPL, "60", "2500.00")])).json()
    assert held["decision"] == "HOLD"
    assert client.get("/api/purchase-orders/PO-1003").json()["committed_amount"] == "0.00"
    ok = client.post("/api/invoices/submit", json=cloudnine("CN/T/8", [(IMPL, "20", "2500.00")])).json()
    assert ok["decision"] == "APPROVE"
    with Session(engine) as s:                                   # payment workflow later marks it PAID in place
        s.get(InvoiceRecord, ok["ledger_invoice_id"]).status = "PAID"
        s.commit()
    assert client.get("/api/purchase-orders/PO-1003").json()["committed_amount"] == "50000.00"


def test_bundled_allocation_is_the_full_remaining_scope_only(client):
    rec = {**LAMPS, "invoice_number_raw": "EFS/NOV/2026/099", "vendor_name_raw": "Evergreen Facility Services Pvt Ltd",
           "gstin": "29AAECE8842R1ZP", "po_reference_raw": "PO-1005", "bank_account_number": "4711223344",
           "bank_ifsc": "KKBK0000431",
           "tax_components": [{"type": "CGST", "rate": "9", "amount": "14850.00"},
                              {"type": "SGST", "rate": "9", "amount": "14850.00"}],
           "subtotal": "165000.00", "tax_amount": "29700.00", "grand_total": "194700.00",
           "line_items": [{"description": "Integrated facility management services - November 2026", "hsn_sac": "9985",
                           "quantity": "1", "unit_price": "165000.00", "amount": "165000.00"}]}
    # a bundled amount that is NOT the remaining subtotal is never split: no allocation, HOLD
    short = copy.deepcopy(rec)
    short["line_items"][0].update(unit_price="160000.00", amount="160000.00")
    short.update(invoice_number_raw="EFS/NOV/2026/100", subtotal="160000.00",
                 tax_components=[{"type": "CGST", "rate": "9", "amount": "14400.00"},
                                 {"type": "SGST", "rate": "9", "amount": "14400.00"}],
                 tax_amount="28800.00", grand_total="188800.00")
    out2 = evaluate(client, short)
    assert out2["decision"] == "HOLD" and "BUNDLED_SCOPE_UNVERIFIED" in out2["reason_codes"]
    assert out2["cumulative_billing"]["allocation"] == []
    out = client.post("/api/invoices/submit", json=rec).json()
    assert out["decision"] == "APPROVE_WITH_NOTE" and out["reason_codes"] == ["BUNDLED_SCOPE_MATCH"]
    alloc = out["cumulative_billing"]["allocation"]
    assert {a["po_line_id"]: a["subtotal"] for a in alloc} == {"PO-1005-01": "85000.00", "PO-1005-02": "62000.00",
                                                               "PO-1005-03": "18000.00"}
    assert {a["method"] for a in alloc} == {"BUNDLED_FULL_REMAINING_SCOPE"}
    po = client.get("/api/purchase-orders/PO-1005").json()
    assert po["po_status"] == "CLOSED" and po["committed_amount"] == "165000.00"
