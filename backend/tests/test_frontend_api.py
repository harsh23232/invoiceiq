"""Phase 10 backend support for the UI: samples, evaluation reports, enriched rows, filters, limits."""
from __future__ import annotations

from test_workflow import process, wait


def test_samples_are_listed_and_processed_like_uploads(client):
    samples = client.get("/api/samples").json()
    ids = {s["sample_id"] for s in samples}
    assert "inv_01_acme.pdf" in ids and "resubmissions/inv_10_acme_resubmitted.pdf" in ids and len([s for s in samples if not s["sample_id"].startswith("unseen/")]) == 17
    scan = next(s for s in samples if s["sample_id"] == "inv_06_evergreen.pdf")
    assert scan["text_layer"] is False and scan["page_count"] == 1
    assert all("expected" not in str(s).lower() for s in samples)          # no outcome hints
    pdf = client.get("/api/samples/file", params={"sample_id": "inv_01_acme.pdf"})
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    r = client.post("/api/samples/process", json={"sample_id": "inv_01_acme.pdf"}, headers={"Idempotency-Key": "s-1"})
    assert r.status_code == 202
    again = client.post("/api/samples/process", json={"sample_id": "inv_01_acme.pdf"}, headers={"Idempotency-Key": "s-1"}).json()
    assert again["replayed"] and again["run_id"] == r.json()["run_id"]
    v = wait(client, r.json()["run_id"])
    assert v["decision_value"] == "APPROVE" and v["trigger"] == "UPLOAD"
    audit = client.get(f"/api/audit?entity_id={v['document_id']}").json()["items"]
    assert audit[0]["details"]["source"] == "sample:inv_01_acme.pdf"


def test_sample_paths_cannot_escape_the_invoice_folder(client):
    for bad in ("../tests/expected_outcomes.csv", "../master/vendors.csv", "..\\tests\\ground_truth_extraction.json", "nope.pdf"):
        assert client.get("/api/samples/file", params={"sample_id": bad}).status_code == 404
        assert client.post("/api/samples/process", json={"sample_id": bad}).status_code == 404


def test_evaluation_endpoint_serves_reports_as_written(client):
    body = client.get("/api/evaluation").json()
    assert "note" in body
    if body["available"]:
        dec = body["reports"].get("decisions")
        assert dec is None or ("summary" in dec["data"] and dec["generated_at"])


def test_run_and_invoice_rows_are_enriched(client):
    v = process(client, "inv_05_acme.pdf")
    row = client.get("/api/runs").json()["items"][0]
    assert row["invoice_number"] and row["vendor_name"] and row["vendor_id"] == "V-01" and row["po_id"] == "PO-0999"
    assert row["document_type"] == "DIGITAL" and row["grand_total"]
    assert client.get("/api/runs?extraction_method=PDF_TEXT").json()["total"] == 1
    assert client.get("/api/runs?extraction_method=OCR").json()["total"] == 0
    assert client.get("/api/runs?date_from=2000-01-01&date_to=2000-01-02").json()["total"] == 0
    inv = client.get("/api/invoices?origin=RUNTIME").json()["items"][0]
    assert inv["invoice_id"] == v["ledger_invoice_id"] and inv["submission_type"] == "DUPLICATE_ATTEMPT"
    assert "DUPLICATE_INVOICE" in inv["reason_codes"]
    seed = client.get("/api/invoices?origin=SEED_HISTORY&limit=1").json()["items"][0]
    assert seed["submission_type"] == "SEED_HISTORY"
    held = process(client, "inv_07_deccan.pdf")
    row = next(i for i in client.get("/api/invoices?origin=RUNTIME").json()["items"] if i["invoice_id"] == held["ledger_invoice_id"])
    assert row["review_status"] == "OPEN" and row["review_id"]


def test_vendor_po_counts_value_breakdown_and_limits(client):
    process(client, "inv_01_acme.pdf")
    v = {x["vendor_id"]: x for x in client.get("/api/vendors").json()["items"]}
    assert v["V-01"]["po_count"] == 5 and v["V-01"]["invoice_count"] == 3        # 2 seed + 1 runtime
    po = next(p for p in client.get("/api/purchase-orders?q=PO-1001").json()["items"])
    assert po["invoice_count"] == 1
    dist = client.get("/api/dashboard/decision-distribution").json()
    assert dist["value_by_decision_inr"]["APPROVE"] == {"count": 1, "total_inr": "86612.00", "without_total": 0}
    st = client.get("/api/system/status").json()
    assert st["limits"]["max_upload_mb"] == 20 and st["database"]["connected"] and st["storage"]["available"]
    assert st["demo_reset"]["available_via_api"] is False
    assert client.get("/api/audit?date_from=2000-01-01&date_to=2000-01-01").json()["total"] == 0
