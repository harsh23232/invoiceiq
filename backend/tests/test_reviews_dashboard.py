"""Phase 9: manual review workflow, audit trail and dashboard aggregates."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from app.models import Vendor
from conftest import po_state
from test_workflow import process, submit, wait


def review_of(client, run) -> dict:
    rid = run["decision"]["review_id"]
    assert rid, "a HOLD must open a review"
    return client.get(f"/api/reviews/{rid}").json()


def act(client, review_id, **body):
    return client.post(f"/api/reviews/{review_id}/resolve", json=body)


# ============================================================================ reviews
def test_hold_opens_review_with_context(client):
    run = process(client, "inv_07_deccan.pdf")
    rv = review_of(client, run)
    assert rv["status"] == "OPEN" and rv["category"] == "PURCHASE_ORDER" and rv["suggested_po_id"] == "PO-1006"
    assert rv["invoice_id"] == run["ledger_invoice_id"] and rv["run_id"] == run["run_id"]
    assert "CONFIRM_PO" in rv["allowed_actions"] and "APPROVE" not in rv["allowed_actions"]
    assert rv["decision"]["decision"] == "HOLD" and rv["actions"][0]["action"] == "CREATED"
    listing = client.get("/api/reviews?status=ACTIVE&category=PURCHASE_ORDER").json()
    assert listing["total"] == 1 and listing["items"][0]["review_id"] == rv["review_id"]


def test_confirm_po_revalidates_and_resolves(client):
    run = process(client, "inv_07_deccan.pdf")
    rv = review_of(client, run)
    r = act(client, rv["review_id"], action="CONFIRM_PO", po_id="PO-1006", notes="Requester confirmed by phone")
    assert r.status_code == 202 and r.json()["run_id"]
    new = wait(client, r.json()["run_id"])
    assert new["trigger"] == "REVALIDATION" and new["review_id"] == rv["review_id"]
    assert new["options"] == {"confirmed_po_id": "PO-1006"}
    assert new["decision_value"] == "APPROVE_WITH_NOTE"                  # all checks re-ran on PO-1006 and passed
    assert new["decision"]["purchase_order"]["po_id"] == "PO-1006"
    assert po_state(client, "PO-1006")["committed_amount"] == "138000.00"
    after = client.get(f"/api/reviews/{rv['review_id']}").json()
    assert after["status"] == "RESOLVED" and after["resolution"] == "RUN_APPROVE_WITH_NOTE"
    assert [a["action"] for a in after["actions"]] == ["CREATED", "CONFIRM_PO", "RUN_DECIDED"]
    assert after["actions"][1]["run_id"] == new["run_id"]
    assert act(client, rv["review_id"], action="REJECT", reason="x").status_code == 409   # closed


def test_confirm_po_cannot_bypass_controls(client):
    run = process(client, "inv_07_deccan.pdf")
    rv = review_of(client, run)
    # confirming another vendor's PO just re-runs the rules, which hold it again
    r = act(client, rv["review_id"], action="CONFIRM_PO", po_id="PO-1001")
    new = wait(client, r.json()["run_id"])
    assert new["decision_value"] == "HOLD" and "PO_VENDOR_MISMATCH" in new["decision"]["reason_codes"]
    old = client.get(f"/api/reviews/{rv['review_id']}").json()
    assert old["status"] == "SUPERSEDED" and old["superseded_by"] == new["decision"]["review_id"]
    assert act(client, new["decision"]["review_id"], action="CONFIRM_PO", po_id="PO-9999").status_code == 422
    assert act(client, new["decision"]["review_id"], action="APPROVE").status_code == 422      # no override exists


def test_bank_change_review_external_verification_and_reject(client, engine):
    run = process(client, "inv_09_cloudnine.pdf")
    rv = review_of(client, run)
    assert rv["category"] == "BANK_DETAILS" and "EXTERNAL_VERIFICATION" in rv["allowed_actions"]
    r = act(client, rv["review_id"], action="EXTERNAL_VERIFICATION", notes="Called number on file",
            verification={"method": "PHONE_CALLBACK", "outcome": "CONFIRMED_MASTER_DETAILS", "reference": "CB-17"})
    assert r.status_code == 200 and r.json()["review"]["status"] == "OPEN"            # does not clear the hold
    detail = client.get(f"/api/reviews/{rv['review_id']}").json()["actions"][-1]["details"]
    assert "did not perform" in detail["recorded_as_reported"] and "never changed" in detail["effect"]
    with Session(engine) as s:
        assert s.get(Vendor, "V-03").bank_account_number == "917020045612345"
    assert act(client, rv["review_id"], action="REJECT").status_code == 422          # reason is mandatory
    r = act(client, rv["review_id"], action="REJECT", reason="Vendor could not confirm the new account")
    assert r.status_code == 200 and r.json()["review"]["resolution"] == "REJECTED_BY_REVIEWER"
    inv = client.get(f"/api/invoices/{run['ledger_invoice_id']}").json()
    assert inv["status"] == "REJECTED" and inv["consumes_po_balance"] is False
    assert po_state(client, "PO-1007")["committed_amount"] == "0.00"
    assert act(client, rv["review_id"], action="NOTE", notes="closing note").status_code == 200  # notes still allowed
    audit = {e["action"] for e in client.get(f"/api/invoices/{run['ledger_invoice_id']}/audit").json()}
    assert {"REVIEW_CREATED", "REVIEW_EXTERNAL_VERIFICATION", "REVIEW_REJECT", "LEDGER_STATUS_CHANGED",
            "REVIEW_NOTE"} <= audit


def test_external_verification_only_where_policy_permits(client):
    rv = review_of(client, process(client, "inv_10_acme.pdf"))
    r = act(client, rv["review_id"], action="EXTERNAL_VERIFICATION",
            verification={"method": "PHONE_CALLBACK", "outcome": "CONFIRMED_MASTER_DETAILS"})
    assert r.status_code == 409


def test_request_and_upload_corrected_invoice(client):
    run = process(client, "inv_10_acme.pdf")
    rv = review_of(client, run)
    r = act(client, rv["review_id"], action="REQUEST_CORRECTION", notes="Grand total wrong by 3,000")
    assert r.json()["review"]["status"] == "AWAITING_CORRECTION" and "No e-mail was sent" in r.json()["message"]
    up = client.post("/api/invoices/process", data={"review_id": rv["review_id"]},
                     files={"file": ("fixed.pdf", (submit.__globals__["INVOICES"] / "resubmissions" /
                                                    "inv_10_acme_resubmitted.pdf").read_bytes(), "application/pdf")})
    assert up.status_code == 202 and up.json()["review_id"] == rv["review_id"]
    new = wait(client, up.json()["run_id"])
    assert new["trigger"] == "CORRECTED_INVOICE" and new["decision_value"] == "APPROVE_WITH_NOTE"
    assert new["decision"]["reason_codes"] == ["CORRECTED_RESUBMISSION"]
    after = client.get(f"/api/reviews/{rv['review_id']}").json()
    assert after["status"] == "RESOLVED" and [a["action"] for a in after["actions"]] == \
        ["CREATED", "REQUEST_CORRECTION", "CORRECTED_INVOICE", "RUN_DECIDED"]
    old_row = client.get(f"/api/invoices/{run['ledger_invoice_id']}").json()
    assert old_row["status"] == "HOLD" and old_row["superseded_by"] == new["ledger_invoice_id"]


def test_revalidate_still_held_opens_new_review(client):
    rv = review_of(client, process(client, "inv_03_deccan.pdf"))
    r = client.post(f"/api/reviews/{rv['review_id']}/revalidate", json={"notes": "re-check"})
    assert r.status_code == 202
    new = wait(client, r.json()["run_id"])
    assert new["decision_value"] == "HOLD" and "UNIT_PRICE_MISMATCH" in new["decision"]["reason_codes"]
    assert client.get(f"/api/reviews/{rv['review_id']}").json()["status"] == "SUPERSEDED"
    assert client.get(f"/api/reviews/{new['decision']['review_id']}").json()["status"] == "OPEN"
    assert po_state(client, "PO-1004")["committed_amount"] == "0.00"


def test_review_errors(client):
    assert client.get("/api/reviews/RV-NOPE").status_code == 404
    assert act(client, "RV-NOPE", action="NOTE", notes="x").status_code == 404
    rv = review_of(client, process(client, "inv_07_deccan.pdf"))
    assert act(client, rv["review_id"], action="NOTE").status_code == 422            # empty note
    assert act(client, rv["review_id"], action="CONFIRM_PO").status_code == 422      # po_id missing


# ============================================================================ dashboard
def test_dashboard_aggregates_match_the_database(client):
    for name in ("inv_01_acme.pdf", "inv_07_deccan.pdf", "inv_14_fortline.pdf", "inv_01_acme.pdf"):
        process(client, name)
    s = client.get("/api/dashboard/summary").json()
    assert s["processing_submissions"]["value"] == 4
    assert s["decisions_by_type"] == {"APPROVE": 1, "APPROVE_WITH_NOTE": 0, "HOLD": 1, "REJECT": 2}
    assert s["auto_approval_rate_percent"] == {**s["auto_approval_rate_percent"], "value": 25.0, "numerator": 1,
                                               "denominator": 4}
    assert s["unique_financial_invoices"]["value"] == 3 and s["runtime_ledger_rows"]["value"] == 4
    assert s["seed_history_invoices"]["value"] == 11
    assert s["pending_reviews"]["value"] == 1 and s["duplicate_detections"]["value"] == 1
    approved = client.get("/api/invoices?origin=RUNTIME&status=APPROVED").json()["items"]
    assert Decimal(s["approved_value_inr"]["value"]) == sum(Decimal(i["total_amount"]) for i in approved)
    held = client.get("/api/invoices?origin=RUNTIME&status=HOLD").json()["items"]
    assert Decimal(s["value_awaiting_review_inr"]["value"]) == sum(Decimal(i["total_amount"]) for i in held)
    runs = client.get("/api/runs?limit=500").json()["items"]
    assert s["average_processing_duration_ms"]["value"] == round(sum(r["duration_ms"] for r in runs) / len(runs))
    for metric in ("processing_submissions", "auto_approval_rate_percent", "approved_value_inr"):
        assert s[metric]["definition"]

    dist = client.get("/api/dashboard/decision-distribution").json()
    assert dist["total"] == 4 and dist["by_primary_reason"]["DUPLICATE_INVOICE"] == 1
    exc = client.get("/api/dashboard/exceptions").json()
    assert exc["decisions_considered"] == 3 and exc["by_category"]["VENDOR"] == 1
    assert exc["open_reviews_by_category"] == {"PURCHASE_ORDER": 1}
    act_ = client.get("/api/dashboard/activity?days=3").json()
    assert len(act_["series"]) == 3 and act_["series"][-1]["runs_created"] == 4 and act_["series"][-1]["REJECT"] == 2
    recent = client.get("/api/dashboard/recent-runs?limit=2").json()
    assert len(recent) == 2 and recent[0]["created_at"] >= recent[1]["created_at"]


def test_empty_dashboard_reports_no_fabricated_values(client):
    s = client.get("/api/dashboard/summary").json()
    assert s["processing_submissions"]["value"] == 0 and s["auto_approval_rate_percent"]["value"] is None
    assert s["average_processing_duration_ms"]["value"] is None and s["approved_value_inr"]["value"] == "0.00"
    assert all(v == 0 for d in client.get("/api/dashboard/activity?days=2").json()["series"]
               for k, v in d.items() if k != "date")
