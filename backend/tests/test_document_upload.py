from __future__ import annotations

import hashlib
import io
import os
import time

import pytest
from sqlalchemy.orm import Session

from app.models import Document
from app.services.document_ingestion import IngestionError, cleanup_temporary, ingest_pdf
from app.utils.file_utils import UnsafePathError, document_file, sanitize_filename
from conftest import INVOICES, make_settings, upload
from pdf_factory import encrypted_pdf, text_pdf

INV01 = INVOICES / "inv_01_acme.pdf"


def err(r):
    return r.json()["error"]["code"]


def test_valid_upload_persists_metadata_and_file(client, settings):
    r = upload(client, INV01, filename="inv_01_acme.pdf")
    assert r.status_code == 201, r.text
    body = r.json()
    raw = INV01.read_bytes()
    assert body["document_hash"] == hashlib.sha256(raw).hexdigest()
    assert body["file_size_bytes"] == len(raw) and body["page_count"] == 1
    assert body["processing_status"] == "UPLOADED" and body["original_filename"] == "inv_01_acme.pdf"
    assert "storage" not in r.text.lower() or "storage_path" not in body          # no filesystem paths exposed
    stored = settings.documents_dir / f"{body['document_id']}.pdf"
    assert stored.read_bytes() == raw
    got = client.get(f"/api/documents/{body['document_id']}").json()
    assert got["document_hash"] == body["document_hash"] and got["extraction_attempts"] == 0
    f = client.get(body["file_url"])
    assert f.status_code == 200 and f.content == raw and f.headers["content-type"] == "application/pdf"


def test_identical_bytes_same_hash_unique_ids(client):
    a = upload(client, INV01).json()
    b = upload(client, INV01).json()
    assert a["document_id"] != b["document_id"] and a["document_hash"] == b["document_hash"]
    assert b["same_hash_document_ids"] == [a["document_id"]] and "not a duplicate-invoice decision" in b["note"]
    c = upload(client, INVOICES / "inv_02_cloudnine.pdf").json()
    assert c["document_hash"] != a["document_hash"] and c["same_hash_document_ids"] == []
    assert client.get("/api/documents").json()["total"] == 3


@pytest.mark.parametrize("payload, ctype, status, code", [
    (b"", "application/pdf", 400, "EMPTY_FILE"),
    (b"hello, this is plain text", "application/pdf", 415, "NOT_A_PDF"),
    (b"\x89PNG\r\n\x1a\n" + b"\x00" * 500, "application/pdf", 415, "NOT_A_PDF"),   # PNG renamed .pdf
    (b"%PDF-1.4\n" + b"\x00garbage" * 200, "application/pdf", 422, "CORRUPTED_PDF"),
    (INV01.read_bytes(), "image/png", 415, "UNSUPPORTED_MEDIA_TYPE"),
])
def test_rejected_uploads(client, settings, payload, ctype, status, code):
    r = upload(client, payload, content_type=ctype)
    assert r.status_code == status and err(r) == code, r.text
    assert not any(settings.documents_dir.glob("*.pdf"))           # nothing stored
    assert not any(settings.temporary_dir.glob("*"))               # temp cleaned
    assert client.get("/api/documents").json()["total"] == 0


def test_corrupted_xref_rejected(client):
    raw = INV01.read_bytes()
    garbled = raw[:200] + bytes(b ^ 0x5A for b in raw[200:2000]) + raw[2000:]
    r = upload(client, garbled)
    assert r.status_code == 422 and err(r) == "CORRUPTED_PDF"


def test_password_protected_rejected(client, tmp_path):
    r = upload(client, encrypted_pdf(tmp_path / "enc.pdf"))
    assert r.status_code == 422 and err(r) == "PASSWORD_PROTECTED"


def test_size_and_page_limits(tmp_path, policy):
    st = make_settings(tmp_path, max_upload_size_mb=0.001, max_pdf_pages=2)
    from app.database import create_db_engine, make_session_factory
    from app.migrations import upgrade_schema
    eng = create_db_engine(st.sqlalchemy_url)
    upgrade_schema(eng)
    with make_session_factory(eng)() as s:
        with pytest.raises(IngestionError) as e:
            ingest_pdf(s, st, io.BytesIO(INV01.read_bytes()), "big.pdf", "application/pdf")
        assert e.value.code == "FILE_TOO_LARGE" and e.value.status_code == 413
        st.max_upload_size_mb = 20
        with pytest.raises(IngestionError) as e:
            ingest_pdf(s, st, io.BytesIO(text_pdf(tmp_path / "p3.pdf", pages=3).read_bytes()), "p3.pdf", None)
        assert e.value.code == "TOO_MANY_PAGES"
        ok = ingest_pdf(s, st, io.BytesIO(text_pdf(tmp_path / "p2.pdf", pages=2).read_bytes()), "p2.pdf", None)
        assert ok.document.page_count == 2
    assert not any(st.temporary_dir.glob("*"))
    eng.dispose()


def test_size_limit_via_api(tmp_path, seeded):
    from fastapi.testclient import TestClient
    from app.main import create_app
    st = make_settings(tmp_path, max_upload_size_mb=0.001)
    app = create_app(st)
    with TestClient(app) as c:
        r = upload(c, INV01)
        assert r.status_code == 413 and err(r) == "FILE_TOO_LARGE"
    app.state.engine.dispose()


def test_filename_sanitised_and_never_used_as_path(client, settings):
    r = upload(client, INV01, filename="../../data/master/vendors.csv.pdf")
    body = r.json()
    assert r.status_code == 201 and body["original_filename"] == "vendors.csv.pdf"
    assert (settings.documents_dir / f"{body['document_id']}.pdf").is_file()
    assert sanitize_filename("..\\..\\evil<>.pdf") == "evil__.pdf"
    assert sanitize_filename("") == "document.pdf"


def test_storage_reference_cannot_escape(settings):
    for ref in ("../data/master/vendors.csv", "documents/../../x.pdf", "documents/not-a-uuid.pdf", "/etc/passwd"):
        with pytest.raises(UnsafePathError):
            document_file(settings.storage_dir, ref)


def test_tampered_storage_path_is_not_served(client, engine):
    doc_id = upload(client, INV01).json()["document_id"]
    with Session(engine) as s, s.begin():
        s.get(Document, doc_id).storage_path = "../data/master/vendors.csv"
    r = client.get(f"/api/documents/{doc_id}/file")
    assert r.status_code == 500 and err(r) == "STORAGE_ERROR" and "vendor" not in r.text.lower()


def test_invalid_document_ids(client):
    for bad in ("not-a-uuid", "00000000-0000-0000-0000-000000000000", "..%2F..%2Fetc"):
        assert client.get(f"/api/documents/{bad}").status_code == 404
    assert client.post("/api/documents/00000000-0000-0000-0000-000000000000/process").status_code == 404


def test_stale_temporary_files_cleaned(settings):
    settings.temporary_dir.mkdir(parents=True)
    old = settings.temporary_dir / "abc.part"
    old.write_bytes(b"x")
    os.utime(old, (time.time() - 7200, time.time() - 7200))
    fresh = settings.temporary_dir / "new.part"
    fresh.write_bytes(b"x")
    assert cleanup_temporary(settings) == 1 and not old.exists() and fresh.exists()
