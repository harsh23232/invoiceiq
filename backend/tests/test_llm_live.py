"""REAL LLM extraction (Gemini/OpenAI). SKIPPED unless an API key is configured in the
environment (GEMINI_API_KEY / GOOGLE_API_KEY / OPENAI_API_KEY or INVOICEIQ_* equivalents).
These tests make paid network calls."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from conftest import DATA, ground_truth, phase2_pages, requires_tesseract

_live = Settings(_env_file=None)
HAS_KEY = bool(_live.gemini_api_key or _live.openai_api_key)
pytestmark = pytest.mark.skipif(not HAS_KEY, reason="No LLM API key configured - real LLM extraction NOT verified")
GT = ground_truth()


def live_extract(name):
    from app.services.structured_extraction import StructuredExtractor
    st = Settings(_env_file=None, llm_provider="auto", dataset_dir=DATA, storage_dir=Path("."))
    pages, q = phase2_pages(name)
    return StructuredExtractor(st).extract(pages, q)


@pytest.mark.parametrize("name", ["inv_01_acme.pdf", "inv_03_deccan.pdf", "inv_12_acme.pdf", "inv_13_brightpath.pdf",
                                  "inv_10_acme.pdf", "inv_14_fortline.pdf"])
def test_live_llm_key_fields(name):
    out = live_extract(name)
    assert out.provider in ("gemini", "openai") and out.structured is not None, out.error_message
    g, inv = GT[name], out.structured
    assert inv.v("invoice_number") == g["invoice_number_raw"]          # None stays None (inv_13)
    assert inv.v("vendor_gstin") == g["gstin"] and inv.v("po_reference") == g["po_reference_raw"]
    assert inv.v("grand_total") == g["grand_total"]                     # printed value, even when wrong (inv_10)
    assert len(inv.line_items) == len(g["line_items"])


@requires_tesseract
def test_live_llm_scanned_bundled():
    out = live_extract("inv_06_evergreen.pdf")
    inv = out.structured
    assert inv.v("invoice_number") == "EFS/NOV/2026/062" and inv.v("grand_total") == "194700.00"
    assert "November 2026" in inv.line_items[0].description
