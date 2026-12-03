from __future__ import annotations

import json

import pytest
from sqlalchemy.orm import Session

from app.models import Vendor
from app.services.vendor_verification import core_name, normalize_name, verify_vendor
from conftest import DATA

FIXTURES = {f["fixture_id"]: f for f in
            json.loads((DATA / "tests" / "validation_fixtures.json").read_text(encoding="utf-8"))["fixtures"]}


@pytest.fixture
def verify(engine, seeded, policy, settings):
    def run(**kw):
        with Session(engine) as s:
            return verify_vendor(s, policy, settings, **kw)
    return run


def test_exact_gstin_and_name(verify):
    r = verify(vendor_name="Acme Office Supplies Pvt Ltd", gstin="29AAFCA3391K1ZC",
               bank_account_number="50200012345678", bank_ifsc="HDFC0001234")
    assert (r.identity_status, r.vendor_id, r.match_method, r.severity) == ("VERIFIED", "V-01", "GSTIN_AND_NAME", "PASS")
    assert r.reason_codes == [] and r.bank_comparison["status"] == "MATCH"
    assert r.trusted_bank["account_number_masked"] == "XXXXXXXXXX5678" and "50200012345678" not in r.model_dump_json()


def test_alias_match(verify):
    r = verify(vendor_name="Bright Path Logistics LLP", gstin=None)
    assert (r.identity_status, r.vendor_id, r.match_method) == ("VERIFIED", "V-02", "ALIAS_EXACT")


def test_punctuation_variant_is_exact_after_normalisation(verify):
    r = verify(vendor_name="ACME Office Supplies Pvt. Ltd.", gstin="29AAFCA3391K1ZC")
    assert r.vendor_id == "V-01" and r.match_method == "GSTIN_AND_NAME"


def test_blocked_vendor(verify):
    r = verify(vendor_name="FORTLINE ELECTRICALS", gstin="33AAGFF6610S1Z3")
    assert r.identity_status == "VERIFIED" and r.vendor_status == "BLOCKED"
    assert r.reason_codes == ["VENDOR_BLOCKED"] and r.severity == "REJECT" and r.validation_status == "REJECT"


def test_unknown_vendor_with_invalid_gstin(verify):
    r = verify(vendor_name="ZENITH TRADING CO", gstin="07AABCZ9911T1ZA")
    assert r.identity_status == "UNKNOWN" and r.vendor_id is None
    assert set(r.reason_codes) == {"UNKNOWN_VENDOR", "INVALID_GSTIN"} and r.severity == "REJECT"
    assert r.gstin["format_valid"] and not r.gstin["checksum_valid"]


def test_fixture_unknown_vendor_valid_gstin(verify):
    inp = FIXTURES["FX-14"]["input"]
    r = verify(vendor_name=inp["vendor_name_raw"], gstin=inp["gstin"])
    assert r.reason_codes == ["UNKNOWN_VENDOR"] and r.gstin["checksum_valid"]


def test_fixture_invalid_gstin_known_name(verify):
    inp = FIXTURES["FX-15"]["input"]
    r = verify(vendor_name=inp["vendor_name_raw"], gstin=inp["gstin"])
    assert r.identity_status == "VERIFIED" and r.vendor_id == "V-01" and r.reason_codes == ["INVALID_GSTIN"]
    assert r.severity == "HOLD"


def test_fixture_conflicting_identity(verify):
    inp = FIXTURES["FX-30"]["input"]     # Cloudnine name + Acme's GSTIN
    r = verify(vendor_name=inp["vendor_name_raw"], gstin=inp["gstin"])
    assert r.identity_status == "CONFLICT" and r.vendor_id is None and r.reason_codes == ["VENDOR_IDENTITY_CONFLICT"]
    assert {c.vendor_id for c in r.candidates} == {"V-01", "V-03"}


def test_valid_but_different_gstin_for_named_vendor(verify):
    r = verify(vendor_name="Deccan Packaging Industries", gstin="29AAFCA3391K1ZC")   # Acme's GSTIN
    assert r.identity_status == "CONFLICT" and "VENDOR_IDENTITY_CONFLICT" in r.reason_codes


def test_weak_fuzzy_never_confirms(verify):
    r = verify(vendor_name="Acme Office Suplies", gstin=None)       # typo, no GSTIN
    assert r.identity_status == "AMBIGUOUS" and r.vendor_id is None
    assert r.reason_codes == ["VENDOR_MATCH_UNCONFIRMED"] and r.severity == "HOLD"
    assert r.candidates[0].vendor_id == "V-01" and r.candidates[0].score >= 85
    r = verify(vendor_name="Acme Trading House", gstin=None)
    assert r.identity_status == "UNKNOWN" and r.reason_codes == ["UNKNOWN_VENDOR"]


def test_gstin_alone_identifies_with_supporting_fuzzy(verify):
    r = verify(vendor_name="Cloudnine Software Solns", gstin="29AADCC5518P1Z5")
    assert r.vendor_id == "V-03" and r.match_method == "GSTIN_EXACT" and r.similarity_score >= 85


def test_valid_gstin_under_unrelated_name_is_conflict(verify):
    r = verify(vendor_name="Northstar Stationers Private Limited", gstin="29AAFCA3391K1ZC")   # Acme's GSTIN
    assert r.identity_status == "CONFLICT" and r.vendor_id is None and r.reason_codes == ["VENDOR_IDENTITY_CONFLICT"]
    assert r.candidates[0].vendor_id == "V-01"
    r = verify(vendor_name=None, gstin="29AAFCA3391K1ZC")                                     # GSTIN only
    assert r.vendor_id == "V-01" and r.match_method == "GSTIN_EXACT"


def test_bare_po_number_resolves_to_buyer_format(client):
    r = client.post("/api/purchase-orders/match", json={
        "vendor_id": "V-01", "po_reference": "1001", "invoice_date": "2026-11-21", "subtotal": "49000.00",
        "line_items": [{"description": "A4 paper ream 75gsm", "quantity": "200", "unit_price": "245.00",
                        "amount": "49000.00"}]}).json()
    assert r["po_id"] == "PO-1001" and any("Bare PO number" in e for e in r["evidence"])


def test_buyer_gstin_as_vendor_gstin(verify):
    r = verify(vendor_name="Kestrel Home Retail Pvt Ltd", gstin="29AAKCK4821M1Z0", buyer_gstin="29AAKCK4821M1Z0")
    assert "VENDOR_IDENTITY_CONFLICT" in r.reason_codes and r.vendor_id is None


def test_no_identity(verify):
    r = verify(vendor_name=None, gstin=None)
    assert r.identity_status == "INSUFFICIENT_DATA" and r.reason_codes == ["MISSING_VENDOR_IDENTITY"]


def test_bank_mismatch_is_reported_and_master_untouched(verify, engine):
    r = verify(vendor_name="Cloudnine Software Solutions Pvt Ltd", gstin="29AADCC5518P1Z5",
               bank_account_number="025188776655412", bank_ifsc="YESB0000251")
    assert r.bank_comparison["status"] == "MISMATCH" and not r.bank_comparison["account_matches"]
    with Session(engine) as s:
        assert s.get(Vendor, "V-03").bank_account_number == "917020045612345"


def test_name_normalisation():
    assert normalize_name("ACME Office Supplies Pvt. Ltd.") == "acme office supplies pvt ltd"
    assert core_name("Deccan Packaging Inds. & Co") == "deccan packaging inds and"


def test_api_verify_endpoint(client):
    r = client.post("/api/vendors/verify", json={"vendor_name": "Evergreen FMS", "gstin": "29AAECE8842R1ZP"})
    assert r.status_code == 200 and r.json()["vendor_id"] == "V-05" and r.json()["match_method"] == "GSTIN_AND_ALIAS"
