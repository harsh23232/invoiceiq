"""Phase 8 persistence: atomicity, rollback, idempotency, concurrency and schema migration."""
from __future__ import annotations

import contextlib
import threading
from decimal import Decimal

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

import app.database as database
from app.database import create_db_engine, make_session_factory
from app.models import AuditEvent, Decision, InvoiceRecord, PurchaseOrder
from app.services import decision_recorder as recorder_module
from app.services.balances import BalanceService
from app.services.decision_recorder import CommitmentIntegrityError, DecisionRecorder
from conftest import INVOICES, upload
from test_financial_validation import LAMPS, lamps


def counts(engine) -> dict:
    with Session(engine) as s:
        return {"ledger": s.scalar(select(func.count()).select_from(InvoiceRecord)),
                "decisions": s.scalar(select(func.count()).select_from(Decision)),
                "audit": s.scalar(select(func.count()).select_from(AuditEvent)),
                "po_1013": s.get(PurchaseOrder, "PO-1013").po_status}


def make_recorder(settings, policy):
    return DecisionRecorder(settings, policy, BalanceService(policy.consuming_statuses))


def test_approval_writes_ledger_lines_status_and_audit_atomically(client, engine):
    out = client.post("/api/invoices/submit", json=lamps()).json()
    assert out["persisted"] and out["po_balance"]["actual_after"]["po_status"] == "CLOSED"
    row = client.get(f"/api/invoice-history/{out['ledger_invoice_id']}").json()
    assert row["status"] == "APPROVED" and row["lines"][0]["po_line_id"] == "PO-1013-01"
    assert row["lines"][0]["billed_quantity"] == "100"
    actions = {e["action"] for e in client.get("/api/audit-events?limit=50").json()}
    assert {"LEDGER_ROW_CREATED", "COMMITMENT_RECORDED", "PO_STATUS_CHANGED", "DECISION_RECORDED"} <= actions
    d = client.get("/api/decisions").json()[0]
    assert d["decision"] == "APPROVE" and d["invoice_id"] == out["ledger_invoice_id"] and d["source"] == "STRUCTURED_INPUT"
    detail = client.get(f"/api/decisions/{d['id']}").json()
    assert detail["detail"]["po_balance"]["before"]["available_balance"] == "100000.00"
    with Session(engine) as s:   # PO authorisation amounts are never edited; only the derived status changes
        po = s.get(PurchaseOrder, "PO-1013")
        assert po.subtotal == Decimal("100000.00") and po.po_status == "CLOSED"


def test_failure_mid_transaction_rolls_everything_back(client, engine, monkeypatch):
    before = counts(engine)

    def boom(*a, **k):
        raise RuntimeError("simulated crash after ledger + PO status were flushed")
    monkeypatch.setattr(recorder_module, "Decision", boom)
    with pytest.raises(RuntimeError, match="simulated crash"):   # TestClient re-raises; the API returns 500
        client.post("/api/invoices/submit", json=lamps())
    assert counts(engine) == before                              # no ledger row, no audit, PO still OPEN
    assert client.get("/api/purchase-orders/PO-1013").json()["committed_amount"] == "0.00"


def test_post_write_invariant_violation_rolls_back(settings, seeded, engine, policy, monkeypatch):
    """Defence in depth: even if a validator wrongly passed an over-billing, the recorder refuses to commit."""
    rec = make_recorder(settings, policy)
    real = rec.engine.billing.validate

    def lying_validate(ctx, fin):
        out = real(ctx, fin)
        for r in out.rules:
            r.status, r.reason_code, r.severity = "PASS", None, "PASS"
        return out
    monkeypatch.setattr(rec.engine.billing, "validate", lying_validate)
    before = counts(engine)
    over = {**lamps("1000.00", "120"), "invoice_number_raw": "ACME/26-27/0799"}  # 120 > 105 lamps, 1,20,000 > cap
    with pytest.raises(CommitmentIntegrityError):
        rec.process_structured(make_session_factory(engine), over, persist=True)
    assert counts(engine) == before


def test_idempotency_key_replays_instead_of_double_booking(client, engine):
    h = {"Idempotency-Key": "batch-42-line-7"}
    first = client.post("/api/invoices/submit", json=lamps(), headers=h).json()
    second = client.post("/api/invoices/submit", json=lamps(), headers=h).json()
    assert first["replayed"] is False and second["replayed"] is True
    assert second["ledger_invoice_id"] == first["ledger_invoice_id"] and second["decision"] == "APPROVE"
    assert counts(engine)["ledger"] == 12 and counts(engine)["decisions"] == 1


def test_same_run_cannot_be_decided_twice(client, settings, policy, engine):
    doc_id = upload(client, INVOICES / "inv_01_acme.pdf").json()["document_id"]
    view = client.post(f"/api/documents/{doc_id}/decide").json()
    analyzer = client.app.state.invoice_analyzer
    before = counts(engine)
    analyzer.execute(view["run_id"])                    # a finished run is never executed again
    with database.write_transaction(make_session_factory(engine)) as w:   # replay path: no new writes
        out, _, replayed = analyzer.recorder.decide(w, inv=None, vres=None, document_sha256="x" * 64,
                                                    document_id=doc_id, run_id=view["run_id"],
                                                    idempotency_key=None, source="DOCUMENT")
    assert replayed and out.decision == view["decision"]["decision"]
    assert counts(engine) == before


def test_without_key_a_resubmission_is_caught_by_the_rules(client):
    first = client.post("/api/invoices/submit", json=lamps()).json()
    second = client.post("/api/invoices/submit", json=lamps()).json()
    assert first["decision"] == "APPROVE"
    assert second["decision"] == "REJECT" and set(second["reason_codes"]) == {"DUPLICATE_INVOICE", "PO_CLOSED"}
    assert client.get("/api/purchase-orders/PO-1013").json()["committed_amount"] == "100000.00"


def _race(fn, n):
    barrier, results, errors = threading.Barrier(n), [None] * n, []

    def worker(i):
        try:
            barrier.wait()
            results[i] = fn(i)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors
    return results


def test_concurrent_identical_submissions_approve_once(settings, seeded, engine, policy):
    rec, factory = make_recorder(settings, policy), make_session_factory(engine)
    outs = _race(lambda i: rec.process_structured(factory, lamps(), persist=True)[0], 6)
    assert sorted(o.decision for o in outs) == ["APPROVE"] + ["REJECT"] * 5
    assert all("DUPLICATE_INVOICE" in o.reason_codes for o in outs if o.decision == "REJECT")
    with Session(engine) as s:
        assert BalanceService(policy.consuming_statuses).po_balance(s, s.get(PurchaseOrder, "PO-1013")).committed_amount \
            == Decimal("100000.00")


def test_concurrent_invoices_cannot_exceed_remaining_balance_db_lock_only(settings, seeded, engine, policy,
                                                                          monkeypatch):
    """PO-1012 has 1,00,000 / 100 h left (cap 5,10,000). Three different 60 h invoices race; any one fits,
    two together do not. The in-process lock is disabled, so only SQLite's BEGIN IMMEDIATE serialises
    them (as it would across processes)."""
    monkeypatch.setattr(database, "_WRITE_LOCK", contextlib.nullcontext())
    base = {**LAMPS, "vendor_name_raw": "Cloudnine Software Solutions Pvt Ltd", "gstin": "29AADCC5518P1Z5",
            "po_reference_raw": "PO-1012", "bank_account_number": "917020045612345", "bank_ifsc": "UTIB0000123",
            "tax_components": [{"type": "CGST", "rate": "9", "amount": "5400.00"},
                               {"type": "SGST", "rate": "9", "amount": "5400.00"}],
            "subtotal": "60000.00", "tax_amount": "10800.00", "grand_total": "70800.00",
            "line_items": [{"description": "Custom integration development - Dec 2026", "quantity": "60",
                            "unit_of_measure": "hour", "unit_price": "1000.00", "amount": "60000.00"}]}
    rec = make_recorder(settings, policy)

    def submit(i):
        eng = create_db_engine(settings.sqlalchemy_url)          # separate engine / connection pool per worker
        try:
            return rec.process_structured(make_session_factory(eng), {**base, "invoice_number_raw": f"CN/RACE/{i}"},
                                          persist=True)[0]
        finally:
            eng.dispose()
    outs = _race(submit, 3)
    assert sorted(o.decision for o in outs) == ["APPROVE", "HOLD", "HOLD"]
    held = [o for o in outs if o.decision == "HOLD"]
    assert all(o.reason_codes == ["PO_BALANCE_EXCEEDED"] for o in held)
    assert all(o.cumulative_billing["amounts"]["committed_before"] == "460000.00" for o in held)   # saw the winner
    with Session(engine) as s:
        bal = BalanceService(policy.consuming_statuses).po_balance(s, s.get(PurchaseOrder, "PO-1012"))
        assert bal.committed_amount == Decimal("460000.00")
        assert s.get(PurchaseOrder, "PO-1012").po_status == "PARTIALLY_BILLED"


def test_legacy_ledger_table_is_rebuilt_without_losing_rows(tmp_path, settings, policy):
    """A database created before Phase 8 (vendor_id NOT NULL, no run_id) is upgraded in place."""
    from app.migrations import upgrade_schema
    from app.services.seed_import import initialize_database
    eng = create_db_engine(settings.sqlalchemy_url)
    initialize_database(eng, settings, policy)
    with eng.begin() as c:   # recreate the pre-Phase-8 shape of invoice_records with the same rows
        c.exec_driver_sql("PRAGMA foreign_keys=OFF")
    raw = eng.raw_connection()
    try:
        cur = raw.driver_connection.cursor()
        cur.executescript("""
            PRAGMA foreign_keys=OFF;
            CREATE TABLE legacy AS SELECT invoice_id, origin, invoice_number_raw, invoice_number_normalized, vendor_id,
                po_id, invoice_date, received_at, processed_at, currency, subtotal, tax_amount, total_amount, status,
                decision_reason_code, document_hash, superseded_by, created_at FROM invoice_records;
            DROP TABLE invoice_records;
            CREATE TABLE invoice_records (invoice_id VARCHAR(40) PRIMARY KEY, origin VARCHAR(16) NOT NULL,
                invoice_number_raw VARCHAR(64), invoice_number_normalized VARCHAR(64),
                vendor_id VARCHAR(16) NOT NULL REFERENCES vendors(vendor_id), po_id VARCHAR(16), invoice_date DATE,
                received_at DATETIME, processed_at DATETIME, currency VARCHAR(3) NOT NULL, subtotal BIGINT NOT NULL,
                tax_amount BIGINT NOT NULL, total_amount BIGINT NOT NULL, status VARCHAR(16) NOT NULL,
                decision_reason_code VARCHAR(40), document_hash VARCHAR(64), superseded_by VARCHAR(40),
                created_at DATETIME NOT NULL);
            INSERT INTO invoice_records SELECT * FROM legacy;
            DROP TABLE legacy;
            PRAGMA foreign_keys=ON;
        """)
        raw.driver_connection.commit()
    finally:
        raw.close()
    assert not inspect(eng).get_columns("invoice_records")[4]["nullable"]
    applied = upgrade_schema(eng)
    assert "rebuilt table invoice_records (11 rows preserved)" in applied
    cols = {c["name"]: c for c in inspect(eng).get_columns("invoice_records")}
    assert cols["vendor_id"]["nullable"] and "run_id" in cols
    with eng.connect() as c:
        assert c.execute(text("SELECT COUNT(*), SUM(subtotal) FROM invoice_records")).one() == (11, 97700000)
        assert c.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    assert upgrade_schema(eng) == []                                  # idempotent
    eng.dispose()
