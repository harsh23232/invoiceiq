"""Guard against the extractor putting the buyer's own GSTIN into vendor_gstin (seen with a real Gemini model)."""
from __future__ import annotations

from app.schemas.invoice import RawInvoice
from app.services.structured_extraction import SourceIndex, normalise

OWN = "29AAKCK4821M1Z0"          # the buyer (us), from ap_policy.json
VENDOR = "29AADCC5518P1Z5"       # a supplier GSTIN with a valid check character

PAGE = f"""STATEMENT OF CHARGES
Cloudnine Software Solutions Pvt Ltd
GSTIN {VENDOR}
CUSTOMER Kestrel Home Retail Pvt Ltd
GSTIN: {OWN}
Statement / Invoice # CN-1"""


def raw(vendor_gstin, buyer_gstin=None):
    return RawInvoice.model_validate({"vendor_gstin": {"value": vendor_gstin},
                                      "buyer_gstin": {"value": buyer_gstin},
                                      "invoice_number": {"value": "CN-1"}})


def test_buyer_gstin_in_vendor_slot_is_corrected_from_document():
    out = normalise(raw(OWN), SourceIndex([(1, PAGE)], {1: "GOOD"}), (OWN,))
    f = out.fields
    assert f["vendor_gstin"].value == VENDOR and f["vendor_gstin"].source_verified
    assert f["buyer_gstin"].value == OWN
    assert any(w.startswith("PARTY_ROLE_CORRECTED") for w in out.warnings)


def test_ambiguous_document_is_left_alone():
    page = PAGE + "\nShip-from partner GSTIN 27AAPFU0939F1ZV"
    out = normalise(raw(OWN), SourceIndex([(1, page)], {1: "GOOD"}), (OWN,))
    assert out.fields["vendor_gstin"].value == OWN          # not guessed; vendor verification will hold it
    assert not any(w.startswith("PARTY_ROLE_CORRECTED") for w in out.warnings)


def test_correct_extraction_untouched_and_no_guard_without_own_gstin():
    idx = SourceIndex([(1, PAGE)], {1: "GOOD"})
    assert normalise(raw(VENDOR, OWN), idx, (OWN,)).fields["vendor_gstin"].value == VENDOR
    assert normalise(raw(OWN), idx).fields["vendor_gstin"].value == OWN


def test_full_party_swap_swaps_names_too():
    r = RawInvoice.model_validate({"vendor_gstin": {"value": OWN}, "buyer_gstin": {"value": VENDOR},
                                   "vendor_name": {"value": "Kestrel Home Retail Pvt Ltd"},
                                   "buyer_name": {"value": "Cloudnine Software Solutions Pvt Ltd"}})
    f = normalise(r, SourceIndex([(1, PAGE)], {1: "GOOD"}), (OWN,)).fields
    assert (f["vendor_gstin"].value, f["buyer_gstin"].value) == (VENDOR, OWN)
    assert f["vendor_name"].value == "Cloudnine Software Solutions Pvt Ltd"
    assert f["buyer_name"].value == "Kestrel Home Retail Pvt Ltd"


def test_name_only_swap_is_corrected_using_own_company_name():
    r = RawInvoice.model_validate({"vendor_gstin": {"value": VENDOR}, "buyer_gstin": {"value": OWN},
                                   "vendor_name": {"value": "Kestrel Home Retail Pvt Ltd"},
                                   "buyer_name": {"value": "Cloudnine Software Solutions Pvt Ltd"}})
    out = normalise(r, SourceIndex([(1, PAGE)], {1: "GOOD"}), (OWN,), ("Kestrel Home Retail Pvt. Ltd.",))
    assert out.fields["vendor_name"].value == "Cloudnine Software Solutions Pvt Ltd"
    assert out.fields["buyer_name"].value == "Kestrel Home Retail Pvt Ltd"
    assert any(w.startswith("PARTY_ROLE_CORRECTED") for w in out.warnings)
