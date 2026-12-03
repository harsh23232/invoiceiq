from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def test_health_ok(client, policy):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["database"] == {**body["database"], "connected": True, "initialized": True}
    assert body["policy"]["sha256"] == policy.sha256


def test_health_degraded_when_not_initialised(settings):
    app = create_app(settings)  # fresh temp DB, no init
    with TestClient(app) as c:
        r = c.get("/api/health")
        assert r.status_code == 503 and r.json()["status"] == "degraded"
        r = c.get("/api/vendors")
        assert r.status_code == 503 and r.json()["error"]["code"] == "DATABASE_UNAVAILABLE"
    app.state.engine.dispose()


def test_vendor_list_and_masking(client):
    r = client.get("/api/vendors")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 6 and len(body["items"]) == 6
    assert "bank_account_number" not in r.text
    for v in body["items"]:
        assert "50200012345678" not in str(v)
    v2 = next(v for v in body["items"] if v["vendor_id"] == "V-02")
    assert v2["bank"]["account_number_masked"] == "XXXXXXXX4567"   # 12 chars, last 4 visible
    assert client.get("/api/vendors", params={"status": "BLOCKED"}).json()["total"] == 1


def test_vendor_detail(client):
    r = client.get("/api/vendors/V-06")
    assert r.status_code == 200
    v = r.json()
    assert v["vendor_status"] == "BLOCKED" and v["is_approved"] is False and v["status_reason"]
    assert v["gstin"] == "33AAGFF6610S1Z3"
    assert client.get("/api/vendors/V-01").json()["aliases"] == ["ACME Office Supplies Pvt. Ltd.", "Acme Office Supplies"]


def test_purchase_order_list_filters(client):
    r = client.get("/api/purchase-orders")
    assert r.status_code == 200 and r.json()["total"] == 25
    r = client.get("/api/purchase-orders", params={"vendor_id": "V-04", "status": "OPEN"})
    ids = [p["po_id"] for p in r.json()["items"]]
    assert ids == ["PO-1004", "PO-1006", "PO-1019"]
    r = client.get("/api/purchase-orders", params={"limit": 5, "offset": 5})
    assert len(r.json()["items"]) == 5 and r.json()["total"] == 25


def test_purchase_order_detail_balances(client):
    r = client.get("/api/purchase-orders/PO-1012")
    assert r.status_code == 200
    po = r.json()
    assert po["authorized_subtotal"] == "500000.00" and po["authorized_total"] == "590000.00"
    assert po["committed_amount"] == "400000.00" and po["remaining_authorization"] == "100000.00"
    assert po["available_balance"] == "100000.00"
    assert po["vendor"]["vendor_id"] == "V-03"
    assert po["invoice_ids"] == ["H-0002", "H-0008", "H-0011"]
    line = po["lines"][0]
    assert (line["ordered_quantity"], line["committed_quantity"], line["remaining_quantity"]) == ("500", "400", "100")
    closed = client.get("/api/purchase-orders/PO-1014").json()
    assert closed["remaining_authorization"] == "36000.00" and closed["available_balance"] == "0.00"


def test_money_serialised_as_strings(client):
    for p in client.get("/api/purchase-orders").json()["items"]:
        for k in ("authorized_subtotal", "committed_amount", "available_balance"):
            assert isinstance(p[k], str) and p[k].count(".") == 1 and len(p[k].split(".")[1]) == 2


def test_invoice_history(client):
    r = client.get("/api/invoice-history")
    assert r.status_code == 200 and r.json()["total"] == 11
    held = client.get("/api/invoice-history", params={"status": "HOLD"}).json()["items"]
    assert [h["invoice_id"] for h in held] == ["H-0011"] and held[0]["consumes_po_balance"] is False
    d = client.get("/api/invoice-history/H-0005").json()
    assert d["status"] == "PAID" and d["consumes_po_balance"] is True and len(d["lines"]) == 3
    assert d["total_amount"] == "194700.00" and d["document_hash"] is None
    assert client.get("/api/invoice-history", params={"po_id": "PO-1012"}).json()["total"] == 3


def test_missing_records_return_404_envelope(client):
    for url in ("/api/vendors/V-99", "/api/purchase-orders/PO-0000", "/api/invoice-history/H-9999",
                "/api/does-not-exist"):
        r = client.get(url)
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "NOT_FOUND"


def test_validation_errors(client):
    r = client.get("/api/purchase-orders", params={"status": "BOGUS"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert client.get("/api/purchase-orders", params={"limit": 0}).status_code == 422


def test_policy_endpoint(client, policy):
    body = client.get("/api/policy").json()
    assert body["policy_sha256"] == policy.sha256 and body["policy_version"] == "2.0.0"
    assert body["source"] == "data/master/ap_policy.json"
    assert body["policy"]["tolerances"]["unit_price"]["max_pct"] == "2.00"


def test_reference_summary(client):
    s = client.get("/api/reference-data/summary").json()
    assert (s["vendors"], s["approved_vendors"], s["blocked_vendors"]) == (6, 5, 1)
    assert (s["purchase_orders"], s["po_lines"]) == (25, 36)
    assert (s["historical_invoices"], s["historical_invoice_lines"], s["runtime_invoices"]) == (11, 14, 0)
    assert s["historical_invoices_by_status"] == {"PAID": 7, "APPROVED": 2, "HOLD": 1, "REJECTED": 1}
    assert s["purchase_orders_by_status"]["CLOSED"] == 6


def test_read_only_api(client):
    assert client.post("/api/vendors").status_code == 405
    assert client.delete("/api/purchase-orders/PO-1001").status_code == 405


def test_cors_for_frontend(client):
    r = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"
