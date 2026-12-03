"""Integrated pipeline through the API on real PDFs (rules extractor; real OCR for the scan)."""
from __future__ import annotations

import json

import httpx
from sqlalchemy.orm import Session

from app.models import ExtractedInvoice, InvoiceRecord, ValidationResult
from conftest import INVOICES, expected_outcomes, make_settings, requires_tesseract, upload
from test_llm_providers import INV01_RAW, gemini_body


def analyze(client, name):
    doc_id = upload(client, INVOICES / name, filename=name).json()["document_id"]
    r = client.post(f"/api/documents/{doc_id}/analyze")
    assert r.status_code == 200, r.text
    return doc_id, r.json()


def test_pipeline_persists_every_stage(client, engine):
    doc_id, a = analyze(client, "inv_01_acme.pdf")
    assert a["status"] == "COMPLETED"
    stages = [(s["stage"], s["status"]) for s in a["stages"]]
    for st in ("TEXT_EXTRACTION", "STRUCTURED_EXTRACTION", "VENDOR_VERIFICATION", "PO_MATCHING"):
        assert (st, "STARTED") in stages and (st, "COMPLETED") in stages
    se = a["structured_extraction"]
    assert se["provider"] == "rules" and se["extraction_method"] == "RULES" and "NON_AI_EXTRACTION" in se["warnings"]
    assert se["invoice"]["fields"]["invoice_number"]["value"] == "ACME/26-27/0533"
    assert a["vendor_verification"]["vendor_id"] == "V-01" and a["po_matching"]["po_id"] == "PO-1001"
    assert "50200012345678" not in json.dumps(a["vendor_verification"])           # trusted bank masked
    with Session(engine) as s:
        ei = s.query(ExtractedInvoice).one()
        assert ei.invoice_number_raw == "ACME/26-27/0533" and len(ei.line_items) == 3 and str(ei.grand_total) == "86612.00"
        assert {v.check_name for v in s.query(ValidationResult)} == {"VENDOR_VERIFICATION", "PO_MATCHING"}
        assert s.query(InvoiceRecord).filter_by(origin="RUNTIME").count() == 0   # no ledger / balance changes
    again = client.get(f"/api/documents/{doc_id}/analysis").json()
    assert again["run_id"] == a["run_id"]
    assert client.get(f"/api/analysis-runs/{a['run_id']}").json()["po_matching"]["matching_mode"] == "LINE_LEVEL"


def test_reruns_are_kept(client):
    doc_id, first = analyze(client, "inv_04_brightpath.pdf")
    second = client.post(f"/api/documents/{doc_id}/analyze").json()
    runs = client.get(f"/api/documents/{doc_id}/analysis-runs").json()
    assert [r["run_id"] for r in runs] == [first["run_id"], second["run_id"]]
    stage = next(s for s in second["stages"] if s["stage"] == "TEXT_EXTRACTION" and s["status"] == "COMPLETED")
    assert stage["payload"]["ran_now"] is False                                   # Phase 2 text reused


@requires_tesseract
def test_scanned_bundled_through_pipeline(client):
    _, a = analyze(client, "inv_06_evergreen.pdf")
    assert a["status"] == "COMPLETED" and a["po_matching"]["matching_mode"] == "BUNDLED_SCOPE"
    assert a["vendor_verification"]["vendor_id"] == "V-05"


def test_blocked_unknown_and_ambiguous(client):
    _, a = analyze(client, "inv_14_fortline.pdf")
    assert a["vendor_verification"]["reason_codes"] == ["VENDOR_BLOCKED"]
    _, a = analyze(client, "inv_08_zenith.pdf")
    assert a["vendor_verification"]["identity_status"] == "UNKNOWN" and a["po_matching"]["status"] == "NOT_FOUND"
    _, a = analyze(client, "inv_16_evergreen.pdf")
    assert a["po_matching"]["candidate_po_ids"] == ["PO-1015", "PO-1016"]


def test_failed_text_extraction_skips_later_stages(client, tmp_path):
    from pdf_factory import blank_pdf
    doc_id = upload(client, blank_pdf(tmp_path / "blank.pdf")).json()["document_id"]
    a = client.post(f"/api/documents/{doc_id}/analyze").json()
    assert a["status"] == "FAILED" and a["structured_extraction"] is None
    assert ("PO_MATCHING", "SKIPPED") in [(s["stage"], s["status"]) for s in a["stages"]]


def test_llm_failure_recorded_and_later_stages_skipped(tmp_path, seeded):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.services.structured_extraction import StructuredExtractor
    st = make_settings(tmp_path, llm_provider="gemini", gemini_api_key="k", llm_max_retries=0)
    app = create_app(st)
    app.state.invoice_analyzer.extractor = StructuredExtractor(
        st, transport=httpx.MockTransport(lambda req: httpx.Response(500)))
    with TestClient(app) as c:
        doc_id = upload(c, INVOICES / "inv_01_acme.pdf").json()["document_id"]
        a = c.post(f"/api/documents/{doc_id}/analyze").json()
        assert a["status"] == "FAILED" and a["structured_extraction"]["error_code"] == "LLM_REQUEST_FAILED"
        assert a["vendor_verification"] is None
    app.state.engine.dispose()


def test_mocked_llm_end_to_end(tmp_path, seeded):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.services.structured_extraction import StructuredExtractor
    st = make_settings(tmp_path, llm_provider="gemini", gemini_api_key="k")
    app = create_app(st)
    app.state.invoice_analyzer.extractor = StructuredExtractor(
        st, transport=httpx.MockTransport(lambda req: httpx.Response(200, json=gemini_body(INV01_RAW))))
    with TestClient(app) as c:
        doc_id = upload(c, INVOICES / "inv_01_acme.pdf").json()["document_id"]
        a = c.post(f"/api/documents/{doc_id}/analyze").json()
        se = a["structured_extraction"]
        assert se["provider"] == "gemini" and se["extraction_method"] == "LLM" and se["provider_calls"][0]["outcome"] == "OK"
        assert a["vendor_verification"]["vendor_id"] == "V-01" and a["po_matching"]["po_id"] == "PO-1001"
    app.state.engine.dispose()


def test_provider_health_and_404s(client):
    h = client.get("/api/extraction/provider-health").json()
    assert h["active_provider"] == "rules" and h["is_ai"] is False
    assert client.post("/api/documents/not-a-doc/analyze").status_code == 404
    assert client.get("/api/analysis-runs/nope").status_code == 404
    doc_id = upload(client, INVOICES / "inv_01_acme.pdf").json()["document_id"]
    assert client.get(f"/api/documents/{doc_id}/analysis").status_code == 404
