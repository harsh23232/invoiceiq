"""Phase 9: background workflow, persisted events (SSE + polling), retries, interruption recovery,
financial safeguards through the orchestrator, and API schemas."""
from __future__ import annotations

import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.main import create_app
from app.models import InvoiceRecord, ProcessingRun
from conftest import INVOICES, make_settings, po_state, requires_tesseract
from app.services.workflow import STAGE_IDS

TERMINAL = ("COMPLETED", "FAILED", "INTERRUPTED")


def submit(client, name, **headers) -> dict:
    r = client.post("/api/invoices/process", headers=headers,
                    files={"file": (name.split("/")[-1], (INVOICES / name).read_bytes(), "application/pdf")})
    assert r.status_code == 202, r.text
    return r.json()


def wait(client, run_id, timeout=120) -> dict:
    t = time.time()
    while time.time() - t < timeout:
        v = client.get(f"/api/runs/{run_id}").json()
        if v["status"] in TERMINAL:
            return v
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish")


def process(client, name) -> dict:
    return wait(client, submit(client, name)["run_id"])


def events(client, run_id, after=0) -> dict:
    return client.get(f"/api/runs/{run_id}/events?after={after}").json()


def sse(client, run_id, last_event_id=None) -> list[tuple[str, str, dict]]:
    headers = {"Accept": "text/event-stream"}
    if last_event_id is not None:
        headers["Last-Event-ID"] = str(last_event_id)
    with client.stream("GET", f"/api/runs/{run_id}/events", headers=headers) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    out = []
    for block in body.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if "data" in fields:
            out.append((fields.get("id"), fields.get("event"), json.loads(fields["data"])))
    return out


# ============================================================================ end to end
def test_single_request_runs_the_whole_workflow(client):
    acc = submit(client, "inv_01_acme.pdf")
    assert acc["status"] == "QUEUED" and acc["links"]["stream"].endswith("stream=true")
    v = wait(client, acc["run_id"])
    assert v["status"] == "COMPLETED" and v["outcome_type"] == "BUSINESS_DECISION"
    assert v["decision_value"] == "APPROVE" and v["decision"]["reason_codes"] == ["ALL_CHECKS_PASSED"]
    assert v["original_filename"] == "inv_01_acme.pdf" and v["trigger"] == "UPLOAD" and v["attempt_number"] == 1
    assert v["duration_ms"] > 0 and v["extraction_method"].endswith("+rules") and v["policy_version"] == "2.0.0"
    assert v["ledger_invoice_id"] == v["decision"]["ledger_invoice_id"]
    assert po_state(client, "PO-1001")["committed_amount"] == "73400.00"
    stages = {s["stage"]: s for s in v["stage_summary"]}
    assert list(stages) == STAGE_IDS and all(s["status"].startswith("COMPLETED") for s in stages.values())
    assert all(s["duration_ms"] is not None for s in stages.values())


def test_events_are_ordered_real_stages(client):
    v = process(client, "inv_01_acme.pdf")
    page = events(client, v["run_id"])
    evs = page["events"]
    assert page["terminal"] and page["run_status"] == "COMPLETED"
    assert [e["sequence"] for e in evs] == list(range(1, len(evs) + 1))
    first_start = [e["stage"] for e in evs if e["status"] == "STARTED" and e["stage"] != "RUN"]
    assert first_start == STAGE_IDS                                    # each real stage, in workflow order
    for sid in STAGE_IDS:
        statuses = [e["status"] for e in evs if e["stage"] == sid]
        assert statuses[0] == "STARTED" and statuses[-1] == "COMPLETED", sid
    assert evs[0]["status"] == "QUEUED" and evs[-1]["stage"] == "RUN" and evs[-1]["terminal"]
    timestamps = [e["timestamp"] for e in evs]
    assert timestamps == sorted(timestamps)
    decision_ev = next(e for e in evs if e["stage"] == "DECISION" and e["status"] == "COMPLETED")
    assert decision_ev["results"]["provisional"] is True
    assert decision_ev["results"]["proposed_decision"] == "APPROVAL_PENDING_FINANCIAL_COMMIT"   # not exposed early
    persisted = next(e for e in evs if e["stage"] == "PERSISTENCE" and e["status"] == "COMPLETED")
    assert persisted["results"]["decision"] == "APPROVE" and persisted["sequence"] > decision_ev["sequence"]


@requires_tesseract
def test_scanned_invoice_through_the_workflow(client):
    v = process(client, "inv_06_evergreen.pdf")
    assert v["decision_value"] == "APPROVE_WITH_NOTE" and v["decision"]["primary_reason_code"] == "BUNDLED_SCOPE_MATCH"
    text = next(s for s in v["stage_summary"] if s["stage"] == "TEXT_EXTRACTION")
    assert text["results"]["document_type"] == "SCANNED" and v["extraction_method"].startswith("OCR")


def test_sse_replays_history_resumes_and_terminates(client):
    run_id = process(client, "inv_09_cloudnine.pdf")["run_id"]
    full = sse(client, run_id)
    ids = [int(i) for i, kind, _ in full if kind in ("stage", "run")]
    assert ids == list(range(1, len(ids) + 1))                         # ordered, no duplicates
    assert full[-1][1] == "end" and full[-2][2]["terminal"]
    resumed = sse(client, run_id, last_event_id=20)                    # reconnect with Last-Event-ID
    rids = [int(i) for i, kind, _ in resumed if kind in ("stage", "run")]
    assert rids == ids[20:] and resumed[-1][1] == "end"
    assert events(client, run_id, after=ids[-1])["events"] == []       # polling fallback: nothing new


def test_sse_streams_a_live_run(client):
    acc = submit(client, "inv_04_brightpath.pdf")
    got = sse(client, acc["run_id"])                                   # connect while it is queued / running
    stages = [d["stage"] for _, k, d in got if k == "stage" and d["status"] == "COMPLETED"]
    assert stages == STAGE_IDS and got[-1][1] == "end"


def test_idempotency_key_prevents_duplicate_processing(client, engine):
    a = submit(client, "inv_01_acme.pdf", **{"Idempotency-Key": "upload-1"})
    b = submit(client, "inv_01_acme.pdf", **{"Idempotency-Key": "upload-1"})
    assert b["replayed"] is True and b["run_id"] == a["run_id"]
    wait(client, a["run_id"])
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(ProcessingRun)) == 1
    assert client.get("/api/documents").json()["total"] == 1


def test_finished_run_is_never_executed_again(client, engine):
    v = process(client, "inv_01_acme.pdf")
    n = len(events(client, v["run_id"])["events"])
    client.app.state.invoice_analyzer.execute(v["run_id"])              # e.g. a duplicated background submit
    assert len(events(client, v["run_id"])["events"]) == n
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(InvoiceRecord).where(InvoiceRecord.origin == "RUNTIME")) == 1


# ============================================================================ business outcomes
def test_hold_and_reject_are_completed_runs_without_consumption(client):
    rej = process(client, "inv_14_fortline.pdf")
    hold = process(client, "inv_11_cloudnine.pdf")
    assert rej["status"] == hold["status"] == "COMPLETED"                # financial rejection != technical failure
    assert rej["decision_value"] == "REJECT" and hold["decision_value"] == "HOLD"
    assert po_state(client, "PO-1010")["committed_amount"] == "0.00"
    assert po_state(client, "PO-1012")["committed_amount"] == "400000.00"
    assert rej["decision"]["review_id"] is None and hold["decision"]["review_id"]


def test_duplicate_and_partial_billing_through_the_workflow(client):
    first, second = process(client, "inv_01_acme.pdf"), process(client, "inv_01_acme.pdf")
    assert first["decision_value"] == "APPROVE" and second["decision_value"] == "REJECT"
    assert "DUPLICATE_INVOICE" in second["decision"]["reason_codes"]
    part = process(client, "inv_04_brightpath.pdf")
    assert part["decision"]["reason_codes"] == ["VALID_PARTIAL_INVOICE"]
    assert po_state(client, "PO-1002")["po_status"] == "PARTIALLY_BILLED"
    assert po_state(client, "PO-1001")["committed_amount"] == "73400.00"


def test_concurrent_submissions_commit_once(client):
    ids, lock = [], threading.Lock()

    def go():
        rid = submit(client, "inv_01_acme.pdf")["run_id"]
        with lock:
            ids.append(rid)
    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    decisions = sorted(wait(client, r)["decision_value"] for r in ids)
    assert decisions == ["APPROVE", "REJECT", "REJECT", "REJECT"]
    assert po_state(client, "PO-1001")["committed_amount"] == "73400.00"


# ============================================================================ technical failures
def _mocked_llm_app(tmp_path, status_code=503):
    from app.services.structured_extraction import StructuredExtractor
    st = make_settings(tmp_path, llm_provider="gemini", gemini_api_key="k", llm_max_retries=0)
    app = create_app(st)
    app.state.invoice_analyzer.extractor = StructuredExtractor(
        st, transport=httpx.MockTransport(lambda req: httpx.Response(status_code)))
    return app, st


def test_technical_failure_is_recorded_not_decided(tmp_path, seeded, engine):
    app, st = _mocked_llm_app(tmp_path)
    with TestClient(app) as c:
        failed = process(c, "inv_01_acme.pdf")
        assert failed["status"] == "FAILED" and failed["outcome_type"] == "TECHNICAL_FAILURE"
        assert failed["decision"] is None and failed["error_stage"] == "STRUCTURED_EXTRACTION"
        assert failed["error_code"].startswith("LLM")
        evs = events(c, failed["run_id"])
        assert evs["terminal"] and evs["events"][-1]["status"] == "FAILED"    # terminal event already present
        stat = {s["stage"]: s["status"] for s in failed["stage_summary"]}
        assert stat["STRUCTURED_EXTRACTION"] == "FAILED" and stat["PERSISTENCE"] == "SKIPPED"
        assert stat["TEXT_EXTRACTION"] == "COMPLETED"
        assert c.get("/api/invoices?origin=RUNTIME").json()["total"] == 0
    app.state.engine.dispose()


def test_retry_rules_and_no_double_commitment(tmp_path, seeded, engine):
    from app.services.structured_extraction import StructuredExtractor
    app, st = _mocked_llm_app(tmp_path)
    with TestClient(app) as c:
        failed = process(c, "inv_01_acme.pdf")
        c.app.state.invoice_analyzer.extractor = StructuredExtractor(make_settings(tmp_path))
        r = c.post(f"/api/runs/{failed['run_id']}/retry")
        assert r.status_code == 202
        ok = wait(c, r.json()["run_id"])
        assert ok["decision_value"] == "APPROVE" and ok["trigger"] == "RETRY"
        assert c.post(f"/api/runs/{failed['run_id']}/retry").status_code == 409     # already retried
        assert c.post(f"/api/runs/{ok['run_id']}/retry").status_code == 409         # decisions are not retried
        assert po_state(c, "PO-1001")["committed_amount"] == "73400.00"
    app.state.engine.dispose()


def test_unexpected_errors_are_sanitised(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("internal secret: /etc/passwd stack detail")
    monkeypatch.setattr(client.app.state.invoice_analyzer.matcher, "match", boom)
    v = process(client, "inv_01_acme.pdf")
    assert v["status"] == "FAILED" and v["error_code"] == "INTERNAL_ERROR" and v["error_stage"] == "PO_MATCHING"
    assert "secret" not in json.dumps(v) and "secret" not in json.dumps(events(client, v["run_id"]))


def test_decision_transaction_failure_rolls_back(client, monkeypatch):
    from app.services import decision_recorder as rec_mod

    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(rec_mod, "Decision", boom)
    v = process(client, "inv_01_acme.pdf")
    assert v["status"] == "FAILED" and v["error_code"] == "DECISION_TRANSACTION_FAILED" and v["decision"] is None
    assert po_state(client, "PO-1001")["committed_amount"] == "0.00"
    assert po_state(client, "PO-1001")["po_status"] == "OPEN"
    assert client.get("/api/invoices?origin=RUNTIME").json()["total"] == 0


def test_interrupted_runs_are_recovered_on_restart(settings, seeded, engine):
    app = create_app(settings)
    with TestClient(app) as c:
        doc = c.post("/api/documents/upload", files={"file": ("a.pdf", (INVOICES / "inv_01_acme.pdf").read_bytes(),
                                                              "application/pdf")}).json()["document_id"]
        wf = c.app.state.invoice_analyzer
        queued = wf.create_run(doc).run_id                       # never submitted: as if the process died
    with Session(engine) as s:                                   # simulate a crash mid-run on another run
        r = s.get(ProcessingRun, queued)
        r.status, r.current_stage = "RUNNING", "PO_MATCHING"
        s.commit()
    app.state.engine.dispose()
    app2 = create_app(settings)
    with TestClient(app2) as c:
        v = c.get(f"/api/runs/{queued}").json()
        assert v["status"] == "INTERRUPTED" and v["error_stage"] == "PO_MATCHING"
        last = events(c, queued)["events"][-1]
        assert last["status"] == "INTERRUPTED" and last["terminal"]
        assert c.get("/api/system/status").json()["recovered_at_startup"]["count"] == 1
        retry = c.post(f"/api/runs/{queued}/retry").json()
        assert wait(c, retry["run_id"])["decision_value"] == "APPROVE"
        assert c.get(f"/api/runs/{queued}").json()["status"] == "INTERRUPTED"      # history kept after restart
    app2.state.engine.dispose()


# ============================================================================ API surface
def test_run_listing_filters_and_masking(client):
    a = process(client, "inv_01_acme.pdf")
    process(client, "inv_14_fortline.pdf")
    page = client.get("/api/runs?decision=REJECT").json()
    assert page["total"] == 1 and page["items"][0]["decision"] == "REJECT"
    assert client.get("/api/runs?q=acme").json()["total"] == 1
    assert client.get("/api/runs?status=COMPLETED&sort=duration_ms&order=asc&limit=1").json()["limit"] == 1
    body = client.get(f"/api/runs/{a['run_id']}").text + client.get(f"/api/runs/{a['run_id']}/events").text
    assert "50200012345678" not in body and "XXXXXXXXXX5678" in body       # bank account masked everywhere
    assert client.get("/api/runs/nope").status_code == 404
    assert client.get("/api/runs/nope/events").status_code == 404


def test_invoice_endpoints(client):
    v = process(client, "inv_01_acme.pdf")
    inv_id = v["ledger_invoice_id"]
    assert client.get("/api/invoices?origin=SEED_HISTORY").json()["total"] == 11
    assert client.get("/api/invoices?origin=RUNTIME").json()["items"][0]["invoice_id"] == inv_id
    assert client.get("/api/invoices?q=ACME%2F26-27").json()["total"] >= 1
    full = client.get(f"/api/invoices/{inv_id}").json()
    assert full["decision"] == "APPROVE" and full["run"]["run_id"] == v["run_id"] and len(full["lines"]) == 3
    vr = client.get(f"/api/invoices/{inv_id}/validation-results").json()
    assert len(vr["results"]) > 30 and vr["policy_version"] == "2.0.0"
    actions = {e["action"] for e in client.get(f"/api/invoices/{inv_id}/audit").json()}
    assert {"DOCUMENT_INGESTED", "RUN_QUEUED", "LEDGER_ROW_CREATED", "COMMITMENT_RECORDED", "DECISION_RECORDED",
            "RUN_COMPLETED"} <= actions
    seed = client.get("/api/invoices/H-0001/validation-results").json()
    assert seed["results"] == [] and "never validated" in seed["note"]
    audit = client.get(f"/api/audit?run_id={v['run_id']}&limit=5").json()
    assert audit["total"] >= 5 and len(audit["items"]) == 5


def test_reference_search_and_system_status(client):
    assert [v["vendor_id"] for v in client.get("/api/vendors?q=deccan").json()["items"]] == ["V-04"]
    assert client.get("/api/vendors?q=29AAFCA3391K1ZC").json()["items"][0]["vendor_id"] == "V-01"
    pos = client.get("/api/purchase-orders?q=cleaning&sort=po_date&order=desc").json()["items"]
    assert [p["po_id"] for p in pos] == ["PO-1016", "PO-1015"]
    st = client.get("/api/system/status").json()
    assert st["executor"]["max_workers"] == 2 and st["policy"]["version"] == "2.0.0"
    assert st["authentication"].startswith("NONE")


def test_pre_phase9_run_tables_are_upgraded_in_place(settings, seeded, engine):
    """A Phase 8 database (old CHECK constraints, no sequence / idempotency columns) keeps its runs and events."""
    from sqlalchemy import inspect, text
    from app.migrations import upgrade_schema
    from app.services.document_ingestion import ingest_pdf
    with Session(engine) as s, (INVOICES / "inv_01_acme.pdf").open("rb") as fh:
        doc_id = ingest_pdf(s, settings, fh, "inv_01_acme.pdf", "application/pdf").document.document_id
    raw = engine.raw_connection()
    try:
        cur = raw.driver_connection.cursor()
        cur.executescript(
            "PRAGMA foreign_keys=OFF;"
            "DROP TABLE stage_events; DROP TABLE processing_runs;"
            "CREATE TABLE processing_runs (run_id VARCHAR(36) PRIMARY KEY, document_id VARCHAR(36) NOT NULL,"
            " status VARCHAR(16) NOT NULL, policy_sha256 VARCHAR(64) NOT NULL, started_at DATETIME,"
            " finished_at DATETIME, error_message TEXT, created_at DATETIME NOT NULL,"
            " CONSTRAINT ck_processing_runs_status CHECK (status IN ('QUEUED','RUNNING','COMPLETED','FAILED')));"
            "CREATE TABLE stage_events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id VARCHAR(36) NOT NULL,"
            " stage VARCHAR(40) NOT NULL, status VARCHAR(16) NOT NULL, message TEXT, payload JSON,"
            " created_at DATETIME NOT NULL);"
            f"INSERT INTO processing_runs VALUES ('r-old','{doc_id}','RUNNING','x',NULL,NULL,NULL,'2026-11-01 10:00:00');"
            "INSERT INTO stage_events (run_id, stage, status, message, created_at)"
            " VALUES ('r-old','PO_MATCHING','STARTED','m','2026-11-01 10:00:01');")
        raw.driver_connection.commit()
    finally:
        raw.close()
    applied = upgrade_schema(engine)
    assert "rebuilt table processing_runs (1 rows preserved)" in applied
    assert "rebuilt table stage_events (1 rows preserved)" in applied
    assert "idempotency_key" in {c["name"] for c in inspect(engine).get_columns("processing_runs")}
    with engine.begin() as c:
        c.execute(text("UPDATE processing_runs SET status='INTERRUPTED' WHERE run_id='r-old'"))   # new status allowed
        assert c.execute(text("SELECT COUNT(*) FROM stage_events WHERE run_id='r-old'")).scalar() == 1
    assert upgrade_schema(engine) == []
