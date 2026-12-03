from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel

from app.schemas.common import MoneyStr, QuantityStr


class VendorBank(BaseModel):
    bank_name: str
    account_number_masked: str
    ifsc: str
    account_holder: str
    last_verified_at: date


class VendorRef(BaseModel):
    vendor_id: str
    legal_name: str
    vendor_status: str


class VendorOut(BaseModel):
    vendor_id: str
    legal_name: str
    aliases: list[str]
    gstin: str
    pan: str
    state_code: str
    state: str
    city: str
    address_lines: list[str]
    vendor_status: str
    is_approved: bool
    status_reason: str
    payment_terms_days: int
    currency: str
    approved_date: date
    email: str
    bank: VendorBank
    po_count: int | None = None
    invoice_count: int | None = None


class POLineOut(BaseModel):
    po_line_id: str
    line_no: int
    item_code: str
    description: str
    hsn_sac: str
    unit_of_measure: str
    ordered_quantity: QuantityStr
    committed_quantity: QuantityStr
    remaining_quantity: QuantityStr
    unit_price: MoneyStr
    tax_rate: MoneyStr
    tax_inclusive: bool
    line_subtotal: MoneyStr
    line_tax_amount: MoneyStr
    line_total: MoneyStr
    committed_amount: MoneyStr


class POSummary(BaseModel):
    po_id: str
    vendor_id: str
    vendor_name: str
    po_date: date
    po_status: str
    status_reason: str
    currency: str
    description: str
    department: str
    cost_center: str
    requester: str
    partial_billing_allowed: bool
    authorized_subtotal: MoneyStr
    authorized_tax: MoneyStr
    authorized_total: MoneyStr
    committed_amount: MoneyStr
    remaining_authorization: MoneyStr
    available_balance: MoneyStr
    invoice_count: int | None = None


class PODetail(POSummary):
    vendor: VendorRef
    lines: list[POLineOut]
    invoice_ids: list[str]


class InvoiceLineOut(BaseModel):
    invoice_line_id: str
    po_line_id: str
    description: str
    billed_quantity: QuantityStr
    unit_price: MoneyStr
    subtotal: MoneyStr
    tax_amount: MoneyStr
    total_amount: MoneyStr


class InvoiceSummary(BaseModel):
    invoice_id: str
    origin: str
    invoice_number_raw: str | None
    invoice_number_normalized: str | None
    vendor_id: str | None               # None only for runtime HOLD/REJECTED rows of unresolved vendors
    vendor_name: str | None
    po_id: str | None
    invoice_date: date | None
    received_at: datetime | None
    processed_at: datetime | None
    currency: str | None
    subtotal: MoneyStr | None           # excl. GST; None only on non-consuming rows with unreadable amounts
    tax_amount: MoneyStr | None
    total_amount: MoneyStr | None
    status: str
    consumes_po_balance: bool
    decision_reason_code: str | None
    document_hash: str | None
    superseded_by: str | None
    decision: str | None = None         # runtime rows: APPROVE | APPROVE_WITH_NOTE | HOLD | REJECT
    run_id: str | None = None
    document_id: str | None = None
    vendor_name_raw: str | None = None


class InvoiceDetail(InvoiceSummary):
    lines: list[InvoiceLineOut]
