"""Read-only queries over reference data and the invoice ledger."""
from __future__ import annotations

from sqlalchemy import or_, func, select
from sqlalchemy.orm import Session, selectinload

from app.models import InvoiceRecord, PurchaseOrder, Vendor


def list_vendors(session: Session, status: str | None = None) -> list[Vendor]:
    stmt = select(Vendor).order_by(Vendor.vendor_id)
    if status:
        stmt = stmt.where(Vendor.vendor_status == status)
    return list(session.scalars(stmt))


def get_vendor(session: Session, vendor_id: str) -> Vendor | None:
    return session.get(Vendor, vendor_id)


def list_purchase_orders(session: Session, *, vendor_id: str | None, status: str | None,
                         limit: int, offset: int, q: str | None = None, sort: str = "po_id",
                         order: str = "asc") -> tuple[list[PurchaseOrder], int]:
    where = []
    if vendor_id:
        where.append(PurchaseOrder.vendor_id == vendor_id)
    if status:
        where.append(PurchaseOrder.po_status == status)
    if q:
        like = f"%{q}%"
        where.append(or_(PurchaseOrder.po_id.ilike(like), PurchaseOrder.description.ilike(like),
                         PurchaseOrder.department.ilike(like), PurchaseOrder.requester.ilike(like)))
    total = session.scalar(select(func.count()).select_from(PurchaseOrder).where(*where)) or 0
    col = getattr(PurchaseOrder, sort)
    stmt = (select(PurchaseOrder).where(*where).options(selectinload(PurchaseOrder.vendor))
            .order_by(col.desc() if order == "desc" else col.asc(), PurchaseOrder.po_id).limit(limit).offset(offset))
    return list(session.scalars(stmt)), total


def get_purchase_order(session: Session, po_id: str) -> PurchaseOrder | None:
    stmt = (select(PurchaseOrder).where(PurchaseOrder.po_id == po_id)
            .options(selectinload(PurchaseOrder.vendor), selectinload(PurchaseOrder.lines)))
    return session.scalars(stmt).first()


def invoice_ids_for_po(session: Session, po_id: str) -> list[str]:
    return list(session.scalars(select(InvoiceRecord.invoice_id).where(InvoiceRecord.po_id == po_id)
                                .order_by(InvoiceRecord.invoice_id)))


def list_invoices(session: Session, *, vendor_id: str | None, po_id: str | None, status: str | None,
                  origin: str | None, limit: int, offset: int) -> tuple[list[InvoiceRecord], int]:
    where = []
    for col, val in ((InvoiceRecord.vendor_id, vendor_id), (InvoiceRecord.po_id, po_id),
                     (InvoiceRecord.status, status), (InvoiceRecord.origin, origin)):
        if val:
            where.append(col == val)
    total = session.scalar(select(func.count()).select_from(InvoiceRecord).where(*where)) or 0
    stmt = (select(InvoiceRecord).where(*where).options(selectinload(InvoiceRecord.vendor))
            .order_by(InvoiceRecord.invoice_date, InvoiceRecord.invoice_id).limit(limit).offset(offset))
    return list(session.scalars(stmt)), total


def get_invoice(session: Session, invoice_id: str) -> InvoiceRecord | None:
    stmt = (select(InvoiceRecord).where(InvoiceRecord.invoice_id == invoice_id)
            .options(selectinload(InvoiceRecord.vendor), selectinload(InvoiceRecord.lines)))
    return session.scalars(stmt).first()


def count_by(session: Session, column, where=None) -> dict[str, int]:
    stmt = select(column, func.count()).group_by(column)
    if where is not None:
        stmt = stmt.where(where)
    return {k: n for k, n in session.execute(stmt)}


def count(session: Session, model, where=None) -> int:
    stmt = select(func.count()).select_from(model)
    if where is not None:
        stmt = stmt.where(where)
    return session.scalar(stmt) or 0
