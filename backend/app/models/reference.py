"""Reference data + the invoice ledger.

Source of truth
---------------
* ``invoice_records`` (+ ``invoice_record_lines``) is THE ledger of billing commitments. It
  holds the imported seed history (origin=SEED_HISTORY) and, from later phases, invoices
  processed at runtime (origin=RUNTIME).
* PO committed amounts / billed quantities / remaining balances are NEVER stored. They are
  derived from ledger rows whose status consumes authorisation (APPROVED, PAID - read from
  ap_policy.json). HOLD and REJECTED rows never consume.
* ``purchase_orders.po_status`` is stored runtime state (it can change, e.g. OPEN -> CLOSED).
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (JSON, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.utils.money import Money, Percent, Quantity
from app.utils.timeutil import utcnow

VENDOR_STATUSES = ("ACTIVE", "BLOCKED")
PO_STATUSES = ("OPEN", "PARTIALLY_BILLED", "CLOSED", "ON_HOLD", "CANCELLED")
INVOICE_STATUSES = ("APPROVED", "PAID", "HOLD", "REJECTED")
INVOICE_ORIGINS = ("SEED_HISTORY", "RUNTIME")
NO_AUTHORISATION_PO_STATUSES = ("CLOSED", "CANCELLED")  # ap_policy: available balance = 0


def one_of(table: str, column: str, values: tuple[str, ...]) -> CheckConstraint:
    allowed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=f"ck_{table}_{column}")


class Vendor(Base):
    __tablename__ = "vendors"
    __table_args__ = (one_of("vendors", "vendor_status", VENDOR_STATUSES),)

    vendor_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    legal_name: Mapped[str] = mapped_column(String(200))
    vendor_aliases: Mapped[list[str]] = mapped_column(JSON, default=list)
    gstin: Mapped[str] = mapped_column(String(15), unique=True)
    pan: Mapped[str] = mapped_column(String(10))
    state_code: Mapped[str] = mapped_column(String(2))
    state: Mapped[str] = mapped_column(String(64))
    city: Mapped[str] = mapped_column(String(64))
    address: Mapped[str] = mapped_column(Text)  # lines separated by '|', as in the seed
    vendor_status: Mapped[str] = mapped_column(String(16))
    status_reason: Mapped[str] = mapped_column(Text, default="")
    bank_name: Mapped[str] = mapped_column(String(100))
    bank_account_number: Mapped[str] = mapped_column(String(34))  # text: keeps leading zeros
    bank_ifsc: Mapped[str] = mapped_column(String(11))
    bank_account_holder: Mapped[str] = mapped_column(String(200))
    payment_terms_days: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    approved_date: Mapped[date] = mapped_column(Date)
    bank_last_verified_at: Mapped[date] = mapped_column(Date)
    email: Mapped[str] = mapped_column(String(200))

    purchase_orders: Mapped[list["PurchaseOrder"]] = relationship(back_populates="vendor")


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (one_of("purchase_orders", "po_status", PO_STATUSES),
                      CheckConstraint("subtotal >= 0 AND tax_amount >= 0", name="ck_po_amounts"))

    po_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.vendor_id"), index=True)
    po_date: Mapped[date] = mapped_column(Date)
    po_status: Mapped[str] = mapped_column(String(20), index=True)
    status_reason: Mapped[str] = mapped_column(Text, default="")
    currency: Mapped[str] = mapped_column(String(3))
    description: Mapped[str] = mapped_column(String(300))
    subtotal: Mapped[Decimal] = mapped_column(Money())      # authorised, excl. GST
    tax_amount: Mapped[Decimal] = mapped_column(Money())
    total_amount: Mapped[Decimal] = mapped_column(Money())
    department: Mapped[str] = mapped_column(String(64))
    cost_center: Mapped[str] = mapped_column(String(32))
    requester: Mapped[str] = mapped_column(String(100))
    partial_billing_allowed: Mapped[bool] = mapped_column(Boolean)

    vendor: Mapped[Vendor] = relationship(back_populates="purchase_orders")
    lines: Mapped[list["PurchaseOrderLine"]] = relationship(
        back_populates="purchase_order", order_by="PurchaseOrderLine.line_no")


class PurchaseOrderLine(Base):
    __tablename__ = "po_lines"
    __table_args__ = (UniqueConstraint("po_id", "line_no", name="uq_po_line_no"),
                      CheckConstraint("ordered_quantity > 0", name="ck_po_line_qty"))

    po_line_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.po_id"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_code: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(String(300))
    hsn_sac: Mapped[str] = mapped_column(String(8))
    ordered_quantity: Mapped[Decimal] = mapped_column(Quantity())
    unit_of_measure: Mapped[str] = mapped_column(String(16))
    unit_price: Mapped[Decimal] = mapped_column(Money())    # excl. GST
    tax_rate: Mapped[Decimal] = mapped_column(Percent())
    tax_inclusive: Mapped[bool] = mapped_column(Boolean)
    line_subtotal: Mapped[Decimal] = mapped_column(Money())
    line_tax_amount: Mapped[Decimal] = mapped_column(Money())
    line_total: Mapped[Decimal] = mapped_column(Money())

    purchase_order: Mapped[PurchaseOrder] = relationship(back_populates="lines")


class InvoiceRecord(Base):
    """Ledger row for an invoice that has been decided (seed history or runtime)."""
    __tablename__ = "invoice_records"
    __table_args__ = (one_of("invoice_records", "status", INVOICE_STATUSES),
                      one_of("invoice_records", "origin", INVOICE_ORIGINS),
                      # a row that can consume PO authorisation must be complete
                      CheckConstraint("status NOT IN ('APPROVED', 'PAID') OR (vendor_id IS NOT NULL AND po_id IS NOT "
                                      "NULL AND currency IS NOT NULL AND subtotal IS NOT NULL AND tax_amount IS NOT "
                                      "NULL AND total_amount IS NOT NULL)", name="ck_invoice_records_consuming_complete"),
                      Index("ix_invoice_vendor_number", "vendor_id", "invoice_number_normalized"))

    invoice_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    origin: Mapped[str] = mapped_column(String(16))
    invoice_number_raw: Mapped[str | None] = mapped_column(String(64))
    invoice_number_normalized: Mapped[str | None] = mapped_column(String(64))
    # NULL only for runtime HOLD/REJECTED rows whose vendor could not be resolved (e.g. UNKNOWN_VENDOR)
    vendor_id: Mapped[str | None] = mapped_column(ForeignKey("vendors.vendor_id"))
    po_id: Mapped[str | None] = mapped_column(ForeignKey("purchase_orders.po_id"), index=True)
    invoice_date: Mapped[date | None] = mapped_column(Date)
    received_at: Mapped[datetime | None] = mapped_column(DateTime)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # nullable only for non-consuming rows (a HOLD for a missing grand total still gets a ledger row)
    currency: Mapped[str | None] = mapped_column(String(3))
    subtotal: Mapped[Decimal | None] = mapped_column(Money())      # excl. GST (taxable value)
    tax_amount: Mapped[Decimal | None] = mapped_column(Money())
    total_amount: Mapped[Decimal | None] = mapped_column(Money())
    status: Mapped[str] = mapped_column(String(16), index=True)
    decision_reason_code: Mapped[str | None] = mapped_column(String(40))
    document_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    superseded_by: Mapped[str | None] = mapped_column(ForeignKey("invoice_records.invoice_id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # --- Phase 8 (runtime decisions) ---
    run_id: Mapped[str | None] = mapped_column(String(36), unique=True)   # one ledger row per run (idempotency)
    document_id: Mapped[str | None] = mapped_column(String(36), index=True)
    vendor_name_raw: Mapped[str | None] = mapped_column(String(200))
    decision: Mapped[str | None] = mapped_column(String(20))              # APPROVE | APPROVE_WITH_NOTE | HOLD | REJECT

    vendor: Mapped[Vendor | None] = relationship()
    purchase_order: Mapped[PurchaseOrder | None] = relationship()
    lines: Mapped[list["InvoiceRecordLine"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan",
        order_by="InvoiceRecordLine.invoice_line_id")


class InvoiceRecordLine(Base):
    __tablename__ = "invoice_record_lines"

    invoice_line_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoice_records.invoice_id", ondelete="CASCADE"),
                                            index=True)
    po_line_id: Mapped[str] = mapped_column(ForeignKey("po_lines.po_line_id"), index=True)
    description: Mapped[str] = mapped_column(String(300))
    billed_quantity: Mapped[Decimal] = mapped_column(Quantity())
    unit_price: Mapped[Decimal] = mapped_column(Money())
    subtotal: Mapped[Decimal] = mapped_column(Money())
    tax_amount: Mapped[Decimal] = mapped_column(Money())
    total_amount: Mapped[Decimal] = mapped_column(Money())

    invoice: Mapped[InvoiceRecord] = relationship(back_populates="lines")
    po_line: Mapped[PurchaseOrderLine] = relationship()


class SeedImport(Base):
    """One row per successful seed import; makes init idempotent and detects seed drift."""
    __tablename__ = "seed_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dataset_sha256: Mapped[str] = mapped_column(String(64))
    policy_sha256: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(32))
    record_counts: Mapped[dict] = mapped_column(JSON)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
