"""Structured-extraction schemas.

RawInvoice       what the extractor (LLM or rules) returns: verbatim strings + evidence.
StructuredInvoice the normalised result: per field raw + normalised value + source checks.
Money/quantities are decimal STRINGS in JSON (never floats).
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


# ============================================================================ extractor output
class SourcedValue(BaseModel):
    model_config = ConfigDict(extra="ignore")
    value: str | None = None
    evidence: str | None = None   # verbatim snippet copied from the document
    page: int | None = None


class RawTaxComponent(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: str | None = None       # CGST | SGST | IGST | UTGST | CESS | OTHER
    rate: str | None = None
    amount: str | None = None
    evidence: str | None = None


class RawLineItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    description: str | None = None
    item_code: str | None = None
    hsn_sac: str | None = None
    quantity: str | None = None
    unit_of_measure: str | None = None
    unit_price: str | None = None
    amount: str | None = None
    tax_rate: str | None = None
    evidence: str | None = None
    page: int | None = None


class RawInvoice(BaseModel):
    model_config = ConfigDict(extra="ignore")
    invoice_number: SourcedValue = Field(default_factory=SourcedValue)
    invoice_date: SourcedValue = Field(default_factory=SourcedValue)
    due_date: SourcedValue = Field(default_factory=SourcedValue)
    vendor_name: SourcedValue = Field(default_factory=SourcedValue)
    vendor_gstin: SourcedValue = Field(default_factory=SourcedValue)
    buyer_name: SourcedValue = Field(default_factory=SourcedValue)
    buyer_gstin: SourcedValue = Field(default_factory=SourcedValue)
    po_reference: SourcedValue = Field(default_factory=SourcedValue)
    currency: SourcedValue = Field(default_factory=SourcedValue)
    subtotal: SourcedValue = Field(default_factory=SourcedValue)
    tax_total: SourcedValue = Field(default_factory=SourcedValue)
    grand_total: SourcedValue = Field(default_factory=SourcedValue)
    bank_name: SourcedValue = Field(default_factory=SourcedValue)
    bank_account_number: SourcedValue = Field(default_factory=SourcedValue)
    bank_ifsc: SourcedValue = Field(default_factory=SourcedValue)
    tax_inclusive: bool | None = None
    tax_inclusive_evidence: str | None = None
    tax_components: list[RawTaxComponent] = Field(default_factory=list)
    line_items: list[RawLineItem] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)


SCALAR_FIELDS = ["invoice_number", "invoice_date", "due_date", "vendor_name", "vendor_gstin", "buyer_name",
                 "buyer_gstin", "po_reference", "currency", "subtotal", "tax_total", "grand_total", "bank_name",
                 "bank_account_number", "bank_ifsc"]
CRITICAL_FIELDS = ["invoice_number", "invoice_date", "vendor_name", "vendor_gstin", "po_reference", "currency",
                   "subtotal", "grand_total", "bank_account_number", "bank_ifsc"]


def provider_json_schema() -> dict:
    """JSON Schema (OpenAI strict-mode compatible) for RawInvoice. Converted for Gemini by
    app.services.llm_providers.to_gemini_schema."""
    s_null = {"type": ["string", "null"]}
    sourced = {"type": "object", "additionalProperties": False, "required": ["value", "evidence", "page"],
               "properties": {"value": s_null, "evidence": s_null, "page": {"type": ["integer", "null"]}}}
    tax = {"type": "object", "additionalProperties": False, "required": ["type", "rate", "amount", "evidence"],
           "properties": {k: s_null for k in ("type", "rate", "amount", "evidence")}}
    line_keys = ["description", "item_code", "hsn_sac", "quantity", "unit_of_measure", "unit_price", "amount",
                 "tax_rate", "evidence"]
    line = {"type": "object", "additionalProperties": False, "required": line_keys + ["page"],
            "properties": {**{k: s_null for k in line_keys}, "page": {"type": ["integer", "null"]}}}
    props = {k: sourced for k in SCALAR_FIELDS}
    props.update({"tax_inclusive": {"type": ["boolean", "null"]}, "tax_inclusive_evidence": s_null,
                  "tax_components": {"type": "array", "items": tax}, "line_items": {"type": "array", "items": line},
                  "notices": {"type": "array", "items": {"type": "string"}}})
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


# ============================================================================ normalised result
class FieldResult(BaseModel):
    raw: str | None = None
    value: str | None = None           # normalised (ISO date, '1234.00', 'PO-1001', 'INR', ...)
    status: str = "MISSING"            # FOUND | MISSING | UNPARSEABLE
    source_verified: bool | None = None  # raw value found verbatim in the document text
    page: int | None = None
    evidence: str | None = None
    warnings: list[str] = Field(default_factory=list)


class TaxComponentResult(BaseModel):
    type: str | None
    rate: str | None
    amount: str | None
    amount_raw: str | None
    source_verified: bool | None


class LineItemResult(BaseModel):
    line_no: int
    description: str | None
    item_code: str | None
    hsn_sac: str | None
    quantity: str | None
    quantity_raw: str | None
    unit_of_measure: str | None
    unit_of_measure_raw: str | None
    unit_price: str | None
    unit_price_raw: str | None
    amount: str | None
    amount_raw: str | None
    tax_rate: str | None
    page: int | None
    evidence: str | None
    source_verified: bool | None
    warnings: list[str] = Field(default_factory=list)


class StructuredInvoice(BaseModel):
    fields: dict[str, FieldResult]
    invoice_number_normalized: str | None = None
    tax_inclusive: bool | None = None
    tax_inclusive_evidence: str | None = None
    tax_components: list[TaxComponentResult] = Field(default_factory=list)
    line_items: list[LineItemResult] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)
    gstin_check: dict[str, Any] = Field(default_factory=dict)
    uncertain_fields: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    # convenience accessors for downstream deterministic services
    def v(self, name: str) -> str | None:
        f = self.fields.get(name)
        return f.value if f else None

    def money(self, name: str) -> Decimal | None:
        val = self.v(name)
        return Decimal(val) if val is not None else None
