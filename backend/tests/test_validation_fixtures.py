"""All 30 isolated business-rule fixtures (data/tests/validation_fixtures.json).

Each fixture: fresh seeded DB (+ its overlay rows) -> structured-input submission (persisted) ->
decision, reason codes, primary code, metrics and PO state changes are compared with the fixture.
Fixture labels / expected values are read ONLY here (test input), never by application code.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from conftest import apply_history_overlay, po_state, validation_fixtures

FIXTURES = validation_fixtures()
METRIC_SOURCE = {"unit_price_variance_percent": "unit_price_variance_percent",
                 "quantity_variance_percent": "quantity_variance_percent",
                 "amount_variance_percent": "amount_variance_percent",
                 "amount_tolerance_inr": "amount_tolerance_inr",
                 "cumulative_after": "cumulative_after", "cumulative_cap": "cumulative_cap"}
LEDGER = {"APPROVE": "APPROVED", "APPROVE_WITH_NOTE": "APPROVED", "HOLD": "HOLD", "REJECT": "REJECTED"}


@pytest.mark.parametrize("fx", FIXTURES, ids=[f["fixture_id"] for f in FIXTURES])
def test_fixture(fx, client, engine):
    overlay = fx["initial_state"]["overlays"].get("invoice_history", [])
    if overlay:
        with Session(engine) as s:
            apply_history_overlay(s, overlay)
    pos = fx["expected_state_changes"]["po"]
    before = {po_id: po_state(client, po_id) for po_id in pos}
    for po_id, change in pos.items():
        assert before[po_id]["committed_amount"] == change["amount_already_billed"][0]
        assert before[po_id]["po_status"] == change["po_status"][0]
    history_before = client.get("/api/invoice-history?limit=500").json()["total"]

    out = client.post("/api/invoices/submit", json=fx["input"]).json()

    assert out["decision"] == fx["expected_decision"], out["explanation"]
    assert set(out["reason_codes"]) == set(fx["expected_reason_codes"]), out["explanation"]
    assert out["primary_reason_code"] == fx["expected_primary_reason_code"]
    for key, want in fx["expected_metrics"].items():
        got = out["metrics"].get(METRIC_SOURCE[key])
        assert got is not None and Decimal(got) == Decimal(want), (key, got, want)
    # state changes: only the listed POs change, and exactly as listed
    for po_id, change in pos.items():
        after = po_state(client, po_id)
        assert after["committed_amount"] == change["amount_already_billed"][1]
        assert after["po_status"] == change["po_status"][1]
    hist = client.get("/api/invoice-history?limit=500").json()
    assert hist["total"] == history_before + 1
    row = client.get(f"/api/invoice-history/{out['ledger_invoice_id']}").json()
    assert row["status"] == LEDGER[out["decision"]] and row["decision"] == out["decision"]
    if out["decision"] not in ("APPROVE", "APPROVE_WITH_NOTE"):
        assert row["consumes_po_balance"] is False and row["lines"] == []
    if fx["fixture_id"] == "FX-13":   # corrected resubmission links the held row
        assert client.get("/api/invoice-history/H-0011").json()["superseded_by"] == out["ledger_invoice_id"]
        assert client.get("/api/invoice-history/H-0011").json()["status"] == "HOLD"


def test_fixtures_never_hit_unexpected_reason_code(client):
    """Every code the engine emitted across fixtures is defined by policy or the documented internal list."""
    from app.services.policy import load_policy
    from app.services.reason_codes import INTERNAL_CODES
    from conftest import DATA
    policy = load_policy(DATA / "master" / "ap_policy.json")
    known = {rc.code for rc in policy.model.reason_codes} | set(INTERNAL_CODES)
    for fx in FIXTURES:
        out = client.post("/api/invoices/evaluate", json=fx["input"]).json()
        assert set(out["reason_codes"]) <= known
        assert out["policy"]["version"] == policy.version
