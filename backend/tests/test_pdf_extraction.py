"""Digital extraction with the REAL PyMuPDF engine on the dataset's machine-readable invoices."""
from __future__ import annotations

import pymupdf
import pytest

from app.services.document_processor import run_extraction
from app.services.extraction_quality import light_clean
from app.services.ocr_service import TesseractEngine
from app.services.pdf_extractor import classify_page, reconstruct_lines
from conftest import INVOICES
from pdf_factory import blank_pdf, text_pdf

# One invoice per vendor layout: classic, modern, minimal (Courier), ledger (Times)
LAYOUTS = {
    "inv_01_acme.pdf": ["ACME/26-27/0533", "29AAFCA3391K1ZC", "PO-1001", "86,612.00", "50200012345678",
                        "HDFC0001234", "Stapler - heavy duty", "200 ream", "CGST @ 9%", "20/11/2026"],
    "inv_02_cloudnine.pdf": ["CN/INV/2026/0789", "PO-1003", "41.5 hour", "1,03,750.00", "3,70,225.00",
                             "All amounts in INR", "18 Nov 2026"],
    "inv_03_deccan.pdf": ["DPI/1124", "36AAHFD2264Q1Z0", "Rs.2,05,000.00", "IGST @ 18%", "2,92,876.00",
                          "21-Nov-2026", "38912345678", "SBIN0020345"],
    "inv_14_fortline.pdf": ["FE/2026-27/318", "PO-1010", "26.11.2026", "1,98,240.00", "6012345678",
                            "IDIB000M012", "Warehouse LED high-bay fitting 150W"],
    "inv_12_acme.pdf": ["ACME Office Supplies Pvt. Ltd.", "1,18,000.00", "inclusive of GST", "Taxable value"],
    "inv_08_zenith.pdf": ["ZENITH TRADING CO", "ZT/2026/77", "PO-1040"],
}


@pytest.fixture(scope="module")
def engine():
    from conftest import make_settings
    from pathlib import Path
    return TesseractEngine(make_settings(Path(".")))


@pytest.mark.parametrize("name, expected", LAYOUTS.items())
def test_digital_layouts_extract_verbatim(name, expected, settings, engine):
    r = run_extraction(INVOICES / name, settings, engine)
    assert (r.document_type, r.extraction_method, r.status, r.quality) == ("DIGITAL", "PDF_TEXT", "COMPLETED", "GOOD")
    assert r.ocr_confidence is None and r.pages[0].ocr_confidence is None
    assert r.pages[0].extraction_method == "PDF_TEXT" and "usable text layer" in r.pages[0].classification_reason
    for value in expected:
        assert value in r.pages[0].raw_text or value in " ".join(r.pages[0].raw_text.split()), value
        assert value in " ".join(r.pages[0].cleaned_text.split()), f"cleaning lost {value!r}"


def test_reading_order_keeps_table_rows(settings, engine):
    r = run_extraction(INVOICES / "inv_01_acme.pdf", settings, engine)
    lines = r.pages[0].cleaned_text.splitlines()
    assert any(l.startswith("1") and "A4 paper ream 75gsm" in l and "49,000.00" in l for l in lines)
    assert any("Sub Total" in l and "73,400.00" in l for l in lines)


def test_missing_field_is_not_an_extraction_failure(settings, engine):
    r = run_extraction(INVOICES / "inv_13_brightpath.pdf", settings, engine)  # genuinely has no invoice number
    assert r.quality == "GOOD" and r.status == "COMPLETED" and not r.warnings


def test_word_boxes_within_page(settings, engine):
    r = run_extraction(INVOICES / "inv_01_acme.pdf", settings, engine)
    p = r.pages[0]
    words = p.layout["words"]
    assert len(words) > 50 and p.layout["source"] == "text_layer"
    for w in words:
        x0, y0, x1, y1 = w["bbox"]
        assert 0 <= x0 < x1 <= p.width_pt + 1 and 0 <= y0 < y1 <= p.height_pt + 1
    po = next(w for w in words if w["text"] == "PO-1001")
    assert po["bbox"][0] > p.width_pt / 2      # PO number sits in the right-hand meta box


def test_multi_page_boundaries_and_order(tmp_path, settings, engine):
    r = run_extraction(text_pdf(tmp_path / "three.pdf", pages=3), settings, engine)
    assert [p.page_number for p in r.pages] == [1, 2, 3]
    assert r.raw_text.index("--- page 1 of 3 ---") < r.raw_text.index("page 2") < r.raw_text.index("--- page 3 of 3 ---")
    assert all("page {}".format(p.page_number) in p.raw_text for p in r.pages)


def test_blank_page_is_unreadable_not_digital(tmp_path, settings):
    page = pymupdf.open(blank_pdf(tmp_path / "b.pdf"))[0]
    c = classify_page(page, settings)
    assert c.page_type == "UNREADABLE" and c.method == "NONE" and "blank" in c.reason


def test_short_clean_text_page_is_digital(tmp_path, settings):
    page = pymupdf.open(text_pdf(tmp_path / "s.pdf", text="Total"))[0]
    assert classify_page(page, settings).page_type == "DIGITAL"


def test_light_clean_preserves_financial_tokens():
    src = "Rate ₹ 1,18,000.00\tGSTIN 29AAFCA3391K1ZC\r\nqty 41.5​\n\n\n\nIFSC HDFC0001234  "
    out = light_clean(src)
    assert out == "Rate ₹ 1,18,000.00 GSTIN 29AAFCA3391K1ZC\nqty 41.5\n\nIFSC HDFC0001234"


def test_reconstruct_lines_columns():
    words = [(10, 10, 40, 20, "Sub"), (42, 10, 70, 20, "Total"), (300, 11, 360, 21, "73,400.00"),
             (10, 30, 50, 40, "CGST")]
    assert reconstruct_lines(words) == "Sub Total  73,400.00\nCGST"
