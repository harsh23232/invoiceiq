"""Structured extraction on REAL Phase 2 text (digital + real OCR) with the deterministic rules
extractor, compared field by field with ground_truth_extraction.json (test-only input)."""
from __future__ import annotations

import pytest

from conftest import ground_truth, requires_tesseract, structured

GT = ground_truth()
DIGITAL = [n for n in GT if n != "inv_06_evergreen.pdf"]


def c(s):
    return " ".join((s or "").split()).lower() or None


def compare(name):
    g, out = GT[name], structured(name)
    inv, f = out.structured, out.structured.fields
    pairs = {"invoice_number": (f["invoice_number"].value, g["invoice_number_raw"]),
             "invoice_date": (f["invoice_date"].value, g["invoice_date"]),
             "vendor_name": (c(f["vendor_name"].value), c(g["vendor_name_raw"])),
             "vendor_gstin": (f["vendor_gstin"].value, g["gstin"]),
             "buyer_gstin": (f["buyer_gstin"].value, g["buyer_gstin"]),
             "po_reference": (f["po_reference"].value, g["po_reference_raw"]),
             "currency": (f["currency"].value, g["currency"]),
             "bank_account": (f["bank_account_number"].value, g["bank_account_number"]),
             "bank_ifsc": (f["bank_ifsc"].value, g["bank_ifsc"]), "bank_name": (c(f["bank_name"].value), c(g["bank_name"])),
             "subtotal": (f["subtotal"].value, g["subtotal"]), "tax_total": (f["tax_total"].value, g["tax_amount"]),
             "grand_total": (f["grand_total"].value, g["grand_total"]), "tax_inclusive": (inv.tax_inclusive, g["tax_inclusive"]),
             "line_count": (len(inv.line_items), len(g["line_items"]))}
    for i, (a, b) in enumerate(zip(inv.line_items, g["line_items"]), 1):
        pairs.update({f"line{i}.description": (c(a.description), c(b["description"])),
                      f"line{i}.quantity": (a.quantity, b["quantity"]), f"line{i}.unit_price": (a.unit_price, b["unit_price"]),
                      f"line{i}.amount": (a.amount, b["amount"])})
    return out, {k: v for k, v in pairs.items() if v[0] != v[1]}


@pytest.mark.parametrize("name", DIGITAL)
def test_digital_invoices_match_ground_truth(name):
    out, wrong = compare(name)
    assert not wrong, wrong
    assert out.provider == "rules" and "NON_AI_EXTRACTION_FALLBACK" not in out.warnings  # tests pin provider=rules
    assert "NON_AI_EXTRACTION" in out.warnings


@requires_tesseract
def test_scanned_bundled_invoice_via_real_ocr():
    out, wrong = compare("inv_06_evergreen.pdf")
    assert not wrong, wrong
    li = out.structured.line_items[0]
    assert li.description == "Integrated facility management services - November 2026"   # wrapped cell re-joined
    assert out.structured.fields["invoice_number"].page == 1 and out.structured.fields["invoice_number"].source_verified


def test_missing_values_are_null_not_invented():
    inv13 = structured("inv_13_brightpath.pdf").structured
    assert inv13.fields["invoice_number"].value is None and inv13.fields["invoice_number"].status == "MISSING"
    assert "FIELD_MISSING:invoice_number" in inv13.warnings
    for name in ("inv_07_deccan.pdf", "inv_16_evergreen.pdf"):
        assert structured(name).structured.fields["po_reference"].value is None


def test_wrong_printed_total_is_preserved():
    inv10 = structured("inv_10_acme.pdf").structured
    assert inv10.v("grand_total") == "116280.00"          # printed (wrong) value, not the computed 113280.00
    assert inv10.v("subtotal") == "96000.00" and inv10.v("tax_total") == "17280.00"


def test_tax_inclusive_and_alias_and_fractional():
    inv12 = structured("inv_12_acme.pdf").structured
    assert inv12.tax_inclusive is True and "inclusive of GST" in inv12.tax_inclusive_evidence
    assert inv12.line_items[0].unit_price == "1180.00" and inv12.v("subtotal") == "100000.00"
    assert inv12.v("vendor_name") == "ACME Office Supplies Pvt. Ltd."
    inv02 = structured("inv_02_cloudnine.pdf").structured
    assert inv02.line_items[1].quantity == "41.5" and inv02.line_items[1].unit_of_measure == "hour"


def test_vendor_and_buyer_not_confused():
    for name in GT:
        inv = structured(name).structured
        assert inv.v("buyer_gstin") == "29AAKCK4821M1Z0" and inv.v("vendor_gstin") != inv.v("buyer_gstin")


def test_every_found_value_is_source_verified():
    for name in GT:
        inv = structured(name).structured
        for k, f in inv.fields.items():
            if f.status == "FOUND":
                assert f.source_verified, (name, k, f.raw)
        assert all(li.source_verified for li in inv.line_items), name

