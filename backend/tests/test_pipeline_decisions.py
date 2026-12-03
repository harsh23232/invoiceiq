"""End-to-end: every dataset PDF through the real backend (Phase 2 text / OCR -> rules extraction ->
vendor -> PO -> Phases 6-8 -> persistence), each in its own fresh seeded database, compared with
data/tests/expected_outcomes.csv (read here as TEST INPUT only).

Extraction provider: the deterministic rules extractor (no LLM key in the test environment). These
are actual end-to-end results for that extractor, not LLM results.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from conftest import INVOICES, expected_outcomes, po_state, requires_tesseract, upload

EXPECTED = expected_outcomes()
METRICS = {"expected_quantity_variance_percent": "quantity_variance_percent",
           "expected_unit_price_variance_percent": "unit_price_variance_percent",
           "expected_amount_variance_percent": "amount_variance_percent",
           "expected_authorization_overrun_percent": "authorization_overrun_percent",
           "expected_balance_before": "balance_before", "expected_balance_after": "balance_after"}


def _params():
    for name in EXPECTED:
        marks = [requires_tesseract] if name == "inv_06_evergreen.pdf" else []
        yield pytest.param(name, marks=marks, id=name)


@pytest.mark.parametrize("name", list(_params()))
def test_invoice_end_to_end(name, client):
    row = EXPECTED[name]
    po_id = row["expected_po_id"] or None
    before = po_state(client, po_id) if po_id else None
    doc = upload(client, INVOICES / name, filename=name).json()
    view = client.post(f"/api/documents/{doc['document_id']}/decide").json()
    assert view["status"] == "COMPLETED" and view["outcome_type"] == "BUSINESS_DECISION", view["error_message"]
    d = view["decision"]
    assert d["decision"] == row["expected_decision"], d["explanation"]
    assert set(d["reason_codes"]) == set(row["expected_reason_codes"].split(";")), d["explanation"]
    assert d["primary_reason_code"] == row["expected_primary_reason_code"]
    assert d["vendor"]["vendor_id"] == (row["expected_vendor_id"] or None)
    assert d["purchase_order"]["po_id"] == po_id
    if row["expected_candidate_po_ids"]:
        assert d["purchase_order"]["candidate_po_ids"] == row["expected_candidate_po_ids"].split(";")
    for col, key in METRICS.items():
        if row[col]:
            assert d["metrics"][key] is not None and Decimal(d["metrics"][key]) == Decimal(row[col]), (key, d["metrics"])
    # ledger: every decision inserts one row; only approvals consume authorisation
    status = {"APPROVE": "APPROVED", "APPROVE_WITH_NOTE": "APPROVED", "HOLD": "HOLD", "REJECT": "REJECTED"}
    rec = client.get(f"/api/invoice-history/{d['ledger_invoice_id']}").json()
    assert rec["status"] == status[d["decision"]] and rec["run_id"] == view["run_id"]
    if po_id:
        after = po_state(client, po_id)
        if d["decision"] in ("APPROVE", "APPROVE_WITH_NOTE"):
            assert Decimal(after["committed_amount"]) == Decimal(before["committed_amount"]) + Decimal(rec["subtotal"])
        else:
            assert after["committed_amount"] == before["committed_amount"] and after["po_status"] == before["po_status"]
    # persisted stages for the live view
    stages = [s["stage"] for s in view["stages"] if s["status"] == "COMPLETED"]
    for st in ("FINANCIAL_VALIDATION", "DUPLICATE_DETECTION", "CUMULATIVE_BILLING", "POLICY_CHECKS", "DECISION"):
        assert st in stages


def _decide_with_mocked_llm(tmp_path, payload) -> dict:
    import httpx
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.services.structured_extraction import StructuredExtractor
    from conftest import make_settings
    from test_llm_providers import gemini_body
    st = make_settings(tmp_path, llm_provider="gemini", gemini_api_key="k")
    app = create_app(st)
    app.state.invoice_analyzer.extractor = StructuredExtractor(
        st, transport=httpx.MockTransport(lambda req: httpx.Response(200, json=gemini_body(payload))))
    with TestClient(app) as c:
        doc_id = upload(c, INVOICES / "inv_01_acme.pdf").json()["document_id"]
        v = c.post(f"/api/documents/{doc_id}/decide").json()
    app.state.engine.dispose()
    assert v["structured_extraction"]["provider"] == "gemini" and v["decision"]["extraction"]["provider"] == "gemini"
    return v["decision"]


def test_MOCKED_llm_complete_extraction_is_approved(tmp_path, seeded):
    """MOCKED provider response (no network): the LLM path feeds the same deterministic engine.
    NOT a measurement of real LLM accuracy."""
    import copy
    from test_llm_providers import INV01_RAW
    full = copy.deepcopy(INV01_RAW)
    full["line_items"] += [
        {**full["line_items"][0], "description": "Ballpoint pens (box of 50)", "hsn_sac": "9608", "quantity": "40",
         "unit_of_measure": "box", "unit_price": "310.00", "amount": "12,400.00"},
        {**full["line_items"][0], "description": "Stapler - heavy duty", "hsn_sac": "8472", "quantity": "25",
         "unit_of_measure": "pcs", "unit_price": "480.00", "amount": "12,000.00"}]
    d = _decide_with_mocked_llm(tmp_path, full)
    assert d["decision"] == "APPROVE" and d["reason_codes"] == ["ALL_CHECKS_PASSED"]


def test_MOCKED_llm_that_drops_lines_is_caught_by_arithmetic(tmp_path, seeded):
    """MOCKED response with 1 of the 3 lines (an LLM omission): the LLM cannot approve it - the
    deterministic arithmetic check holds it (49,000 of lines vs printed subtotal 73,400)."""
    from test_llm_providers import INV01_RAW
    d = _decide_with_mocked_llm(tmp_path, INV01_RAW)
    assert d["decision"] == "HOLD" and "INVOICE_TOTAL_MISMATCH" in d["reason_codes"]
