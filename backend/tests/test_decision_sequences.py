"""Stateful sequences (data/tests/test_sequences.json) through the real pipeline.

Each sequence starts from a fresh seeded DB; file steps upload the actual PDF and call
POST /api/documents/{id}/decide (Phase 2 text -> rules extraction -> ... -> decision), inline
steps use POST /api/invoices/submit. After every step the ledger row count and the PO's derived
state (committed amount, available balance, status, per-line billed quantity) are compared.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from conftest import INVOICES, po_state, test_sequences, upload

SEQUENCES = test_sequences()


def _run_step(client, step) -> dict:
    inp = step["input"]
    if "file" in inp:
        doc = upload(client, INVOICES / inp["file"], filename=inp["file"].split("/")[-1]).json()
        view = client.post(f"/api/documents/{doc['document_id']}/decide").json()
        assert view["status"] == "COMPLETED" and view["outcome_type"] == "BUSINESS_DECISION", view.get("error_message")
        return view["decision"]
    return client.post("/api/invoices/submit", json=inp["inline"]).json()


@pytest.mark.parametrize("seq", SEQUENCES, ids=[s["sequence_id"] for s in SEQUENCES])
def test_sequence(seq, client):
    assert client.get("/api/invoice-history?limit=500").json()["total"] == 11
    for step in seq["steps"]:
        out = _run_step(client, step)
        where = f"{seq['sequence_id']} step {step['step']}"
        assert out["decision"] == step["expected_decision"], (where, out["explanation"])
        assert set(out["reason_codes"]) == set(step["expected_reason_codes"]), (where, out["explanation"])
        assert client.get("/api/invoice-history?limit=500").json()["total"] == step["history_rows_after"], where
        for po_id, want in step["expected_state"].items():
            po = po_state(client, po_id)
            assert po["committed_amount"] == want["amount_already_billed"], where
            assert po["available_balance"] == want["available_balance"], where
            assert po["po_status"] == want["po_status"], where
            for line_id, qty in want["line_billed_qty"].items():
                line = next(l for l in po["lines"] if l["po_line_id"] == line_id)
                assert Decimal(line["committed_quantity"]) == Decimal(qty), (where, line_id)


def test_same_pdf_twice_deducts_once_and_is_caught_by_hash_and_number(client):
    """SEQ-A detail: the second submission is rejected by BOTH duplicate layers."""
    first = _run_step(client, {"input": {"file": "inv_01_acme.pdf"}})
    second = _run_step(client, {"input": {"file": "inv_01_acme.pdf"}})
    assert first["decision"] == "APPROVE" and second["decision"] == "REJECT"
    rules = {r["rule_id"]: r for r in second["validation_results"]}
    assert rules["R-DUP-01"]["reason_code"] == "DUPLICATE_INVOICE"          # identical document bytes
    assert rules["R-DUP-02"]["reason_code"] == "DUPLICATE_INVOICE"          # same number + date + total
    assert second["duplicate"]["classification"] == "EXACT_DOCUMENT_DUPLICATE"
    assert first["ledger_invoice_id"] in {m["invoice_id"] for m in second["duplicate"]["matches"]}
    assert po_state(client, "PO-1001")["committed_amount"] == "73400.00"      # not 146800


def test_resubmission_supersedes_the_held_row(client):
    held = _run_step(client, {"input": {"file": "inv_10_acme.pdf"}})
    fixed = _run_step(client, {"input": {"file": "resubmissions/inv_10_acme_resubmitted.pdf"}})
    assert held["decision"] == "HOLD" and fixed["decision"] == "APPROVE_WITH_NOTE"
    assert fixed["duplicate"]["classification"] == "CORRECTED_RESUBMISSION"
    assert fixed["duplicate"]["supersedes"] == [held["ledger_invoice_id"]]
    old = client.get(f"/api/invoice-history/{held['ledger_invoice_id']}").json()
    assert old["status"] == "HOLD" and old["superseded_by"] == fixed["ledger_invoice_id"]
    events = client.get(f"/api/audit-events?entity_id={held['ledger_invoice_id']}").json()
    assert any(e["action"] == "INVOICE_SUPERSEDED" for e in events)
