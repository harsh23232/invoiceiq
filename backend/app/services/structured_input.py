"""Structured (already-extracted) invoice input -> StructuredInvoice.

Used for manual entry / API submissions whose shape is an extraction record (the same shape as
validation_fixtures.json 'input'). Values go through the SAME normalisation as Phase 3. There is
no source document, so nothing is marked source-verified; per-field confidence, when supplied,
is compared with ap_policy.extraction.min_field_confidence and low fields become uncertain
(-> LOW_EXTRACTION_CONFIDENCE). Unknown keys are ignored; values are data, never instructions.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from app.schemas.invoice import (CRITICAL_FIELDS, RawInvoice, RawLineItem, RawTaxComponent, SourcedValue,
                                 StructuredInvoice)
from app.services.policy import LoadedPolicy
from app.services.structured_extraction import normalise

# record key -> StructuredInvoice field
RECORD_FIELDS = {"invoice_number_raw": "invoice_number", "invoice_date": "invoice_date", "due_date": "due_date",
                 "vendor_name_raw": "vendor_name", "gstin": "vendor_gstin", "buyer_name": "buyer_name",
                 "buyer_gstin": "buyer_gstin", "po_reference_raw": "po_reference", "currency": "currency",
                 "subtotal": "subtotal", "tax_amount": "tax_total", "grand_total": "grand_total",
                 "bank_name": "bank_name", "bank_account_number": "bank_account_number", "bank_ifsc": "bank_ifsc"}
# policy critical-field names -> StructuredInvoice field names
POLICY_FIELD_NAMES = {"gstin": "vendor_gstin", "tax_amount": "tax_total"}


class _NoSource:
    """Source index for input that has no document: nothing can be verified against text."""
    page_quality: dict = {}

    def find(self, *forms):
        return None

    def find_tokens(self, text):
        return None


def _s(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, float):
        raise ValueError("numeric values must be strings, not floats")
    return str(v)


def structured_from_record(record: dict, policy: LoadedPolicy) -> StructuredInvoice:
    raw = RawInvoice(
        **{field: SourcedValue(value=_s(record.get(key))) for key, field in RECORD_FIELDS.items()},
        tax_inclusive=record.get("tax_inclusive"),
        tax_inclusive_evidence="structured input" if record.get("tax_inclusive") else None,
        tax_components=[RawTaxComponent(type=_s(c.get("type")), rate=_s(c.get("rate")), amount=_s(c.get("amount")))
                        for c in record.get("tax_components") or []],
        line_items=[RawLineItem(**{k: _s(li.get(k)) for k in ("description", "item_code", "hsn_sac", "quantity",
                                                             "unit_of_measure", "unit_price", "amount", "tax_rate")})
                    for li in record.get("line_items") or []])
    inv = normalise(raw, _NoSource())
    # no document: clear the 'not found in source' artefacts and mark verification as not applicable
    for f in inv.fields.values():
        f.source_verified = None
        f.warnings = [w for w in f.warnings if w not in ("NOT_FOUND_IN_SOURCE", "EVIDENCE_NOT_IN_SOURCE")]
        if f.status == "FOUND":
            f.evidence = "structured input"
    for li in inv.line_items:
        li.source_verified = None
        li.warnings = [w for w in li.warnings if w != "NOT_FOUND_IN_SOURCE"]
    for c in inv.tax_components:
        c.source_verified = None
    uncertain = [n for n in CRITICAL_FIELDS if inv.fields[n].status == "UNPARSEABLE"]
    threshold = policy.model.extraction.min_field_confidence
    for name, conf in (record.get("field_confidence") or {}).items():
        field = POLICY_FIELD_NAMES.get(name, name)
        try:
            low = Decimal(str(conf)) < threshold
        except InvalidOperation:
            low = True
        if low and field not in uncertain:
            uncertain.append(field)
    inv.uncertain_fields = uncertain
    inv.warnings = ["STRUCTURED_INPUT_NOT_SOURCE_VERIFIED"] + \
        [f"FIELD_MISSING:{n}" for n in CRITICAL_FIELDS if inv.fields[n].status == "MISSING"] + \
        [f"FIELD_UNCERTAIN:{n}" for n in uncertain]
    if not inv.line_items:
        inv.warnings.append("NO_LINE_ITEMS_EXTRACTED")
    return inv
