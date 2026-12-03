"""End-to-end processing through the API: persistence, history, mixed docs and failures."""
from __future__ import annotations

import json

import pytest
from sqlalchemy.orm import Session

from app.models import Document, ExtractionAttempt, InvoiceRecord
from app.services import document_processor as dp
from app.utils.file_utils import new_id
from app.utils.timeutil import utcnow
from conftest import INVOICES, requires_tesseract, upload
from pdf_factory import blank_pdf, mixed_pdf, text_pdf


def process(client, doc_id, reprocess=False, **params):
    return client.post(f"/api/documents/{doc_id}/{'reprocess' if reprocess else 'process'}", params=params)


def test_digital_process_persist_and_retrieve(client, settings, engine):
    doc_id = upload(client, INVOICES / "inv_02_cloudnine.pdf").json()["document_id"]
    r = process(client, doc_id)
    assert r.status_code == 200, r.text
    ex = r.json()
    assert (ex["status"], ex["document_type"], ex["extraction_method"], ex["quality"]) == \
        ("COMPLETED", "DIGITAL", "PDF_TEXT", "GOOD")
    assert ex["ocr_confidence"] is None and ex["attempt_number"] == 1 and ex["processing_duration_ms"] >= 0
    assert "41.5 hour" in ex["pages"][0]["raw_text"] and ex["raw_text"].startswith("--- page 1 of 1 ---")
    doc = client.get(f"/api/documents/{doc_id}").json()
    assert doc["processing_status"] == "COMPLETED" and doc["document_type"] == "DIGITAL" and doc["has_text_layer"]
    got = client.get(f"/api/documents/{doc_id}/extraction", params={"include_layout": True}).json()
    assert got["attempt_id"] == ex["attempt_id"] and got["coordinate_space"]["origin"] == "top-left"
    assert len(got["pages"][0]["layout"]["words"]) > 50
    layout_file = settings.storage_dir / "extractions" / doc_id / f"{ex['attempt_id']}.json"
    assert json.loads(layout_file.read_text(encoding="utf-8"))["attempt_id"] == ex["attempt_id"]
    with Session(engine) as s:                       # financial ledger untouched by processing
        assert s.query(InvoiceRecord).filter_by(origin="RUNTIME").count() == 0


def test_process_twice_conflicts_and_reprocess_keeps_history(client):
    doc_id = upload(client, INVOICES / "inv_01_acme.pdf").json()["document_id"]
    first = process(client, doc_id).json()
    again = process(client, doc_id)
    assert again.status_code == 409 and again.json()["error"]["code"] == "CONFLICT"
    second = process(client, doc_id, reprocess=True).json()
    assert second["attempt_number"] == 2 and second["attempt_id"] != first["attempt_id"]
    hist = client.get(f"/api/documents/{doc_id}/extractions").json()
    assert [h["attempt_number"] for h in hist] == [1, 2]
    old = client.get(f"/api/documents/{doc_id}/extraction", params={"attempt_number": 1}).json()
    assert old["attempt_id"] == first["attempt_id"] and old["raw_text"] == first["raw_text"]
    assert client.get(f"/api/documents/{doc_id}/extraction").json()["attempt_number"] == 2


def test_overlapping_attempt_rejected(client, engine):
    doc_id = upload(client, INVOICES / "inv_01_acme.pdf").json()["document_id"]
    with Session(engine) as s, s.begin():
        s.add(ExtractionAttempt(attempt_id=new_id(), document_id=doc_id, attempt_number=1, status="PROCESSING",
                                warnings=[], started_at=utcnow()))
    r = process(client, doc_id, reprocess=True)
    assert r.status_code == 409 and "in progress" in r.json()["error"]["message"]


def test_stale_processing_attempt_is_expired(client, engine):
    doc_id = upload(client, INVOICES / "inv_01_acme.pdf").json()["document_id"]
    from datetime import timedelta
    with Session(engine) as s, s.begin():
        s.add(ExtractionAttempt(attempt_id=new_id(), document_id=doc_id, attempt_number=1, status="PROCESSING",
                                warnings=[], started_at=utcnow() - timedelta(hours=2)))
    r = process(client, doc_id, reprocess=True)
    assert r.status_code == 200 and r.json()["attempt_number"] == 2
    hist = client.get(f"/api/documents/{doc_id}/extractions").json()
    assert hist[0]["status"] == "FAILED" and hist[0]["error_code"] == "ABANDONED"


@requires_tesseract
def test_mixed_pdf_page_by_page(client, tmp_path):
    doc_id = upload(client, mixed_pdf(tmp_path / "mixed.pdf")).json()["document_id"]
    ex = process(client, doc_id).json()
    assert ex["document_type"] == "MIXED" and ex["extraction_method"] == "MIXED"
    p1, p2 = ex["pages"]
    assert (p1["page_number"], p1["page_type"], p1["extraction_method"]) == (1, "DIGITAL", "PDF_TEXT")
    assert (p2["page_number"], p2["page_type"], p2["extraction_method"]) == (2, "SCANNED", "OCR")
    assert p1["ocr_confidence"] is None and p2["ocr_confidence"] is not None
    assert "ACME/26-27/0533" in p1["raw_text"] and "EFS/NOV/2026/062" in " ".join(p2["raw_text"].split())
    full = ex["raw_text"]
    assert full.index("--- page 1 of 2 ---") < full.index("ACME/26-27/0533") < full.index("--- page 2 of 2 ---") \
        < full.index("EFS/NOV/2026/062")
    assert ex["ocr_confidence"] == p2["ocr_confidence"]


def test_mixed_pdf_without_ocr_is_partial(tmp_path, seeded):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from conftest import make_settings
    app = create_app(make_settings(tmp_path, ocr_enabled=False))
    with TestClient(app) as c:
        doc_id = upload(c, mixed_pdf(tmp_path / "mixed.pdf")).json()["document_id"]
        ex = c.post(f"/api/documents/{doc_id}/process").json()
        assert ex["status"] == "COMPLETED_WITH_WARNINGS" and ex["quality"] == "POOR"
        assert ex["document_type"] == "MIXED" and ex["extraction_method"] == "PDF_TEXT"
        assert {"PARTIAL_PAGE_EXTRACTION", "OCR_REQUIRED"} <= set(ex["warnings"])
        assert ex["pages"][1]["raw_text"] == "" and ex["pages"][1]["quality"] == "FAILED"
    app.state.engine.dispose()


def test_blank_pdf_fails_transparently(client, tmp_path):
    doc_id = upload(client, blank_pdf(tmp_path / "blank.pdf")).json()["document_id"]
    ex = process(client, doc_id).json()
    assert ex["status"] == "FAILED" and ex["document_type"] == "UNREADABLE" and ex["extraction_method"] == "NONE"
    assert {"BLANK_PAGE", "UNREADABLE_PAGE"} <= set(ex["warnings"]) and ex["error_code"] == "NO_USABLE_TEXT"
    assert client.get(f"/api/documents/{doc_id}").json()["processing_status"] == "FAILED"
    r = client.get(f"/api/documents/{doc_id}/extraction")
    assert r.status_code == 404                                      # no COMPLETED attempt exists
    assert client.get(f"/api/documents/{doc_id}/extraction", params={"attempt_number": 1}).json()["status"] == "FAILED"


def test_truncated_pdf_is_accepted_but_extraction_fails(client):
    raw = (INVOICES / "inv_01_acme.pdf").read_bytes()
    doc_id = upload(client, raw[: int(len(raw) * 0.4)]).json()["document_id"]   # PyMuPDF repairs structure
    ex = process(client, doc_id).json()
    assert ex["status"] == "FAILED" and ex["quality"] == "FAILED"


def test_processing_exception_is_persisted(client, monkeypatch):
    doc_id = upload(client, INVOICES / "inv_01_acme.pdf").json()["document_id"]

    def boom(*a, **k):
        raise RuntimeError("simulated engine crash")

    monkeypatch.setattr(dp, "run_extraction", boom)
    ex = process(client, doc_id).json()
    assert ex["status"] == "FAILED" and ex["error_code"] == "PROCESSING_ERROR"
    assert "simulated engine crash" in ex["error_message"]
    assert client.get(f"/api/documents/{doc_id}").json()["processing_status"] == "FAILED"
    monkeypatch.undo()
    ok = process(client, doc_id, reprocess=True).json()              # recover by reprocessing
    assert ok["status"] == "COMPLETED" and ok["attempt_number"] == 2


def test_missing_stored_file(client, settings):
    doc_id = upload(client, INVOICES / "inv_01_acme.pdf").json()["document_id"]
    (settings.documents_dir / f"{doc_id}.pdf").unlink()
    ex = process(client, doc_id).json()
    assert ex["status"] == "FAILED" and ex["error_code"] == "FILE_MISSING"
    assert client.get(f"/api/documents/{doc_id}/file").status_code == 404


def test_page_failure_is_isolated(tmp_path, settings, monkeypatch):
    real = dp._process_page
    calls = {"n": 0}

    def flaky(page, n, *a):
        calls["n"] += 1
        if n == 2:
            raise ValueError("page 2 exploded")
        return real(page, n, *a)

    monkeypatch.setattr(dp, "_process_page", flaky)
    r = dp.run_extraction(text_pdf(tmp_path / "two.pdf", pages=2), settings, dp.TesseractEngine(settings))
    assert r.status == "COMPLETED_WITH_WARNINGS" and "PARTIAL_PAGE_EXTRACTION" in r.warnings
    assert r.pages[1].error_message.startswith("ValueError") and r.pages[0].quality != "FAILED"


def test_ocr_health_endpoint(client):
    h = client.get("/api/documents/ocr-health").json()
    assert set(h) >= {"ocr_enabled", "available", "version", "missing_languages"}
    assert ":\\" not in json.dumps(h) and "/usr/" not in json.dumps(h)          # no machine paths leaked


def test_document_list_filter(client):
    a = upload(client, INVOICES / "inv_01_acme.pdf").json()["document_id"]
    upload(client, INVOICES / "inv_02_cloudnine.pdf")
    process(client, a)
    assert client.get("/api/documents", params={"status": "COMPLETED"}).json()["total"] == 1
    assert client.get("/api/documents", params={"status": "UPLOADED"}).json()["total"] == 1
    assert client.get("/api/documents", params={"status": "BOGUS"}).status_code == 422


def test_migration_adds_columns_to_phase1_documents_table(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from app.migrations import upgrade_schema
    eng = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with eng.begin() as c:   # the exact Phase 1 table, with one existing row
        c.execute(text("CREATE TABLE documents (document_id VARCHAR(36) PRIMARY KEY, original_filename VARCHAR(255),"
                       " sha256 VARCHAR(64), size_bytes INTEGER, content_type VARCHAR(100), storage_path VARCHAR(500),"
                       " page_count INTEGER, has_text_layer BOOLEAN, uploaded_at DATETIME)"))
        c.execute(text("INSERT INTO documents VALUES ('d', 'a.pdf', 'h', 1, 'application/pdf', 'documents/d.pdf',"
                       " 1, NULL, '2026-11-01 00:00:00')"))
    applied = upgrade_schema(eng)
    assert "added column documents.processing_status" in applied and "created table extraction_attempts" in applied
    cols = {c["name"] for c in inspect(eng).get_columns("documents")}
    assert {"document_type", "processing_status", "processed_at"} <= cols
    with eng.connect() as c:
        assert c.execute(text("SELECT processing_status FROM documents")).scalar() == "UPLOADED"
    assert upgrade_schema(eng) == []                                      # idempotent
    eng.dispose()
