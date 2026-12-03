"""Read-only PO authorisation arithmetic, derived from the invoice ledger.

    committed_amount        = SUM(subtotal) of ledger invoices on the PO whose status consumes
                              authorisation (policy: APPROVED, PAID). HOLD/REJECTED never count.
    remaining_authorization = authorized_subtotal - committed_amount   (may go negative when the
                              cumulative tolerance band has been used, e.g. +3,750 on PO-1003)
    available_balance       = 0 for CLOSED / CANCELLED POs, else remaining_authorization
    committed_quantity      = SUM(billed_quantity) of consuming ledger lines on the PO line
    remaining_quantity      = ordered_quantity - committed_quantity

All values are Decimal; nothing here writes to the database.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.reference import (NO_AUTHORISATION_PO_STATUSES, InvoiceRecord, InvoiceRecordLine,
                                  PurchaseOrder)

ZERO_MONEY = Decimal("0.00")
ZERO_QTY = Decimal("0.0000")


@dataclass(frozen=True)
class POBalance:
    po_id: str
    po_status: str
    authorized_subtotal: Decimal
    authorized_tax: Decimal
    authorized_total: Decimal
    committed_amount: Decimal
    remaining_authorization: Decimal
    available_balance: Decimal


@dataclass(frozen=True)
class LineBalance:
    po_line_id: str
    ordered_quantity: Decimal
    committed_quantity: Decimal
    remaining_quantity: Decimal
    committed_amount: Decimal


class BalanceService:
    def __init__(self, consuming_statuses: Iterable[str]):
        self.consuming = tuple(consuming_statuses)
        if not self.consuming:
            raise ValueError("consuming_statuses must not be empty")

    # ----------------------------------------------------------------- aggregates
    def committed_by_po(self, session: Session, po_ids: Iterable[str] | None = None) -> dict[str, Decimal]:
        stmt = (select(InvoiceRecord.po_id, func.sum(InvoiceRecord.subtotal))
                .where(InvoiceRecord.status.in_(self.consuming), InvoiceRecord.po_id.is_not(None))
                .group_by(InvoiceRecord.po_id))
        if po_ids is not None:
            stmt = stmt.where(InvoiceRecord.po_id.in_(list(po_ids)))
        return {po: total for po, total in session.execute(stmt)}

    def committed_by_line(self, session: Session, po_id: str | None = None) -> dict[str, tuple[Decimal, Decimal]]:
        stmt = (select(InvoiceRecordLine.po_line_id, func.sum(InvoiceRecordLine.billed_quantity),
                       func.sum(InvoiceRecordLine.subtotal))
                .join(InvoiceRecord, InvoiceRecord.invoice_id == InvoiceRecordLine.invoice_id)
                .where(InvoiceRecord.status.in_(self.consuming))
                .group_by(InvoiceRecordLine.po_line_id))
        if po_id is not None:
            stmt = stmt.where(InvoiceRecord.po_id == po_id)
        return {line: (qty, amt) for line, qty, amt in session.execute(stmt)}

    # ----------------------------------------------------------------- per PO
    @staticmethod
    def _balance(po: PurchaseOrder, committed: Decimal) -> POBalance:
        remaining = po.subtotal - committed
        available = ZERO_MONEY if po.po_status in NO_AUTHORISATION_PO_STATUSES else remaining
        return POBalance(po.po_id, po.po_status, po.subtotal, po.tax_amount, po.total_amount,
                         committed, remaining, available)

    def po_balances(self, session: Session, pos: Iterable[PurchaseOrder]) -> dict[str, POBalance]:
        pos = list(pos)
        committed = self.committed_by_po(session, [p.po_id for p in pos])
        return {p.po_id: self._balance(p, committed.get(p.po_id, ZERO_MONEY)) for p in pos}

    def po_balance(self, session: Session, po: PurchaseOrder) -> POBalance:
        return self.po_balances(session, [po])[po.po_id]

    def line_balances(self, session: Session, po: PurchaseOrder) -> dict[str, LineBalance]:
        billed = self.committed_by_line(session, po.po_id)
        out = {}
        for line in po.lines:
            qty, amt = billed.get(line.po_line_id, (ZERO_QTY, ZERO_MONEY))
            out[line.po_line_id] = LineBalance(line.po_line_id, line.ordered_quantity, qty,
                                               line.ordered_quantity - qty, amt)
        return out
