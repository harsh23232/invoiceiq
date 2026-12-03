"""Phase 1 read-only API. Every response is built from the live database / loaded policy."""
from __future__ import annotations

from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app import __version__
from app.api.deps import BalancesDep, PolicyDep, SessionDep
from app.api.errors import NotFoundError
from app.config import PROJECT_ROOT
from app.models import InvoiceRecord, InvoiceRecordLine, PurchaseOrder, PurchaseOrderLine, Vendor
from app.repositories import reference as repo
from app.schemas.common import Page
from app.schemas.reference import (InvoiceDetail, InvoiceLineOut, InvoiceSummary, PODetail, POLineOut,
                                   POSummary, VendorBank, VendorOut, VendorRef)
from app.schemas.system import DatabaseHealth, HealthOut, PolicyInfo, PolicyOut, ReferenceSummary
from app.services.balances import POBalance
from app.services.seed_import import current_seed_import
from app.utils.security import mask_account

router = APIRouter(prefix="/api")

POStatus = Literal["OPEN", "PARTIALLY_BILLED", "CLOSED", "ON_HOLD", "CANCELLED"]
InvoiceStatus = Literal["APPROVED", "PAID", "HOLD", "REJECTED"]
Origin = Literal["SEED_HISTORY", "RUNTIME"]
Limit = Query(100, ge=1, le=500)
Offset = Query(0, ge=0)


# ----------------------------------------------------------------------------- builders
def vendor_out(v: Vendor) -> VendorOut:
    return VendorOut(
        vendor_id=v.vendor_id, legal_name=v.legal_name, aliases=list(v.vendor_aliases or []),
        gstin=v.gstin, pan=v.pan, state_code=v.state_code, state=v.state, city=v.city,
        address_lines=v.address.split("|"), vendor_status=v.vendor_status,
        is_approved=v.vendor_status == "ACTIVE", status_reason=v.status_reason,
        payment_terms_days=v.payment_terms_days, currency=v.currency, approved_date=v.approved_date,
        email=v.email,
        bank=VendorBank(bank_name=v.bank_name, account_number_masked=mask_account(v.bank_account_number),
                        ifsc=v.bank_ifsc, account_holder=v.bank_account_holder,
                        last_verified_at=v.bank_last_verified_at))


def po_summary_fields(po: PurchaseOrder, bal: POBalance) -> dict:
    return dict(po_id=po.po_id, vendor_id=po.vendor_id, vendor_name=po.vendor.legal_name,
                po_date=po.po_date, po_status=po.po_status, status_reason=po.status_reason,
                currency=po.currency, description=po.description, department=po.department,
                cost_center=po.cost_center, requester=po.requester,
                partial_billing_allowed=po.partial_billing_allowed,
                authorized_subtotal=bal.authorized_subtotal, authorized_tax=bal.authorized_tax,
                authorized_total=bal.authorized_total, committed_amount=bal.committed_amount,
                remaining_authorization=bal.remaining_authorization,
                available_balance=bal.available_balance)


def invoice_fields(inv: InvoiceRecord, consuming: tuple[str, ...]) -> dict:
    return dict(invoice_id=inv.invoice_id, origin=inv.origin, invoice_number_raw=inv.invoice_number_raw,
                invoice_number_normalized=inv.invoice_number_normalized, vendor_id=inv.vendor_id,
                vendor_name=inv.vendor.legal_name if inv.vendor else None, po_id=inv.po_id, invoice_date=inv.invoice_date,
                received_at=inv.received_at, processed_at=inv.processed_at, currency=inv.currency,
                subtotal=inv.subtotal, tax_amount=inv.tax_amount, total_amount=inv.total_amount,
                status=inv.status, consumes_po_balance=inv.status in consuming,
                decision_reason_code=inv.decision_reason_code, document_hash=inv.document_hash,
                superseded_by=inv.superseded_by, decision=inv.decision, run_id=inv.run_id,
                document_id=inv.document_id, vendor_name_raw=inv.vendor_name_raw)


def _plain(obj):
    """Decimals from the policy file -> strings (never floats)."""
    if isinstance(obj, dict):
        return {k: _plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_plain(v) for v in obj]
    if isinstance(obj, Decimal):
        return str(obj)
    return obj


# ----------------------------------------------------------------------------- health
@router.get("/health", response_model=HealthOut, tags=["system"])
def health(request: Request, session: SessionDep, policy: PolicyDep):
    settings = request.app.state.settings
    db = DatabaseHealth(connected=False, initialized=False)
    try:
        session.execute(text("SELECT 1"))
        db.connected = True
        seed = current_seed_import(session)
        if seed:
            db.initialized = True
            db.seed_dataset_sha256 = seed.dataset_sha256
            db.seed_imported_at = seed.imported_at
    except SQLAlchemyError:
        pass
    body = HealthOut(status="ok" if db.connected and db.initialized else "degraded",
                     app=settings.app_name, version=__version__, environment=settings.environment,
                     demo_mode=settings.demo_mode, database=db,
                     policy=PolicyInfo(version=policy.version, sha256=policy.sha256))
    return JSONResponse(body.model_dump(mode="json"), status_code=200 if body.status == "ok" else 503)


# ----------------------------------------------------------------------------- vendors
@router.get("/vendors", response_model=Page[VendorOut], tags=["reference data"])
def list_vendors(session: SessionDep, status: Literal["ACTIVE", "BLOCKED"] | None = None,
                 q: str | None = Query(None, max_length=100, description="Search id, name, alias, GSTIN, city"),
                 sort: Literal["vendor_id", "legal_name"] = "vendor_id", order: Literal["asc", "desc"] = "asc",
                 limit: int = Limit, offset: int = Offset):
    vendors = repo.list_vendors(session, status)
    if q:
        needle = q.lower()
        vendors = [v for v in vendors if needle in " ".join([v.vendor_id, v.legal_name, v.gstin, v.city,
                                                             *(v.vendor_aliases or [])]).lower()]
    vendors.sort(key=lambda v: getattr(v, sort).lower(), reverse=order == "desc")
    po_n = dict(session.execute(select(PurchaseOrder.vendor_id, func.count()).group_by(PurchaseOrder.vendor_id)).all())
    inv_n = dict(session.execute(select(InvoiceRecord.vendor_id, func.count()).group_by(InvoiceRecord.vendor_id)).all())
    return Page[VendorOut](items=[vendor_out(v).model_copy(update={"po_count": po_n.get(v.vendor_id, 0),
                                                                   "invoice_count": inv_n.get(v.vendor_id, 0)})
                                  for v in vendors[offset:offset + limit]], total=len(vendors),
                           limit=limit, offset=offset)


@router.get("/vendors/{vendor_id}", response_model=VendorOut, tags=["reference data"])
def get_vendor(vendor_id: str, session: SessionDep):
    v = repo.get_vendor(session, vendor_id)
    if v is None:
        raise NotFoundError(f"Vendor '{vendor_id}' not found")
    return vendor_out(v)


# ----------------------------------------------------------------------------- purchase orders
@router.get("/purchase-orders", response_model=Page[POSummary], tags=["reference data"])
def list_purchase_orders(session: SessionDep, balances: BalancesDep, vendor_id: str | None = None,
                         status: POStatus | None = None, limit: int = Limit, offset: int = Offset,
                         q: str | None = Query(None, max_length=100, description="Search PO id, description, "
                                                                                 "department, requester"),
                         sort: Literal["po_id", "po_date", "subtotal"] = "po_id",
                         order: Literal["asc", "desc"] = "asc"):
    pos, total = repo.list_purchase_orders(session, vendor_id=vendor_id, status=status,
                                           limit=limit, offset=offset, q=q, sort=sort, order=order)
    bals = balances.po_balances(session, pos)
    inv_n = dict(session.execute(select(InvoiceRecord.po_id, func.count()).where(
        InvoiceRecord.po_id.in_([p.po_id for p in pos])).group_by(InvoiceRecord.po_id)).all()) if pos else {}
    return Page[POSummary](items=[POSummary(**po_summary_fields(p, bals[p.po_id]), invoice_count=inv_n.get(p.po_id, 0))
                                  for p in pos],
                           total=total, limit=limit, offset=offset)


@router.get("/purchase-orders/{po_id}", response_model=PODetail, tags=["reference data"])
def get_purchase_order(po_id: str, session: SessionDep, balances: BalancesDep):
    po = repo.get_purchase_order(session, po_id)
    if po is None:
        raise NotFoundError(f"Purchase order '{po_id}' not found")
    bal = balances.po_balance(session, po)
    lines = balances.line_balances(session, po)
    return PODetail(
        **po_summary_fields(po, bal),
        vendor=VendorRef(vendor_id=po.vendor.vendor_id, legal_name=po.vendor.legal_name,
                         vendor_status=po.vendor.vendor_status),
        lines=[POLineOut(po_line_id=ln.po_line_id, line_no=ln.line_no, item_code=ln.item_code,
                         description=ln.description, hsn_sac=ln.hsn_sac, unit_of_measure=ln.unit_of_measure,
                         ordered_quantity=ln.ordered_quantity,
                         committed_quantity=lines[ln.po_line_id].committed_quantity,
                         remaining_quantity=lines[ln.po_line_id].remaining_quantity,
                         unit_price=ln.unit_price, tax_rate=ln.tax_rate, tax_inclusive=ln.tax_inclusive,
                         line_subtotal=ln.line_subtotal, line_tax_amount=ln.line_tax_amount,
                         line_total=ln.line_total, committed_amount=lines[ln.po_line_id].committed_amount)
               for ln in po.lines],
        invoice_ids=repo.invoice_ids_for_po(session, po_id))


# ----------------------------------------------------------------------------- invoice history
@router.get("/invoice-history", response_model=Page[InvoiceSummary], tags=["invoice history"])
def list_invoice_history(session: SessionDep, balances: BalancesDep, vendor_id: str | None = None,
                         po_id: str | None = None, status: InvoiceStatus | None = None,
                         origin: Origin | None = None, limit: int = Limit, offset: int = Offset):
    invs, total = repo.list_invoices(session, vendor_id=vendor_id, po_id=po_id, status=status,
                                     origin=origin, limit=limit, offset=offset)
    return Page[InvoiceSummary](items=[InvoiceSummary(**invoice_fields(i, balances.consuming)) for i in invs],
                                total=total, limit=limit, offset=offset)


@router.get("/invoice-history/{invoice_id}", response_model=InvoiceDetail, tags=["invoice history"])
def get_invoice_history(invoice_id: str, session: SessionDep, balances: BalancesDep):
    inv = repo.get_invoice(session, invoice_id)
    if inv is None:
        raise NotFoundError(f"Invoice '{invoice_id}' not found")
    return InvoiceDetail(**invoice_fields(inv, balances.consuming),
                         lines=[InvoiceLineOut(invoice_line_id=l.invoice_line_id, po_line_id=l.po_line_id,
                                               description=l.description, billed_quantity=l.billed_quantity,
                                               unit_price=l.unit_price, subtotal=l.subtotal,
                                               tax_amount=l.tax_amount, total_amount=l.total_amount)
                                for l in inv.lines])


# ----------------------------------------------------------------------------- policy
@router.get("/policy", response_model=PolicyOut, tags=["policy"])
def get_policy(policy: PolicyDep):
    try:
        source = policy.path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        source = policy.path.name
    return PolicyOut(policy_version=policy.version, policy_sha256=policy.sha256, source=source,
                     loaded_at=policy.loaded_at, policy=_plain(policy.raw()))


# ----------------------------------------------------------------------------- summary
@router.get("/reference-data/summary", response_model=ReferenceSummary, tags=["reference data"])
def reference_summary(session: SessionDep):
    seed = current_seed_import(session)
    seed_hist = InvoiceRecord.origin == "SEED_HISTORY"
    return ReferenceSummary(
        vendors=repo.count(session, Vendor),
        approved_vendors=repo.count(session, Vendor, Vendor.vendor_status == "ACTIVE"),
        blocked_vendors=repo.count(session, Vendor, Vendor.vendor_status == "BLOCKED"),
        purchase_orders=repo.count(session, PurchaseOrder),
        purchase_orders_by_status=repo.count_by(session, PurchaseOrder.po_status),
        po_lines=repo.count(session, PurchaseOrderLine),
        historical_invoices=repo.count(session, InvoiceRecord, seed_hist),
        historical_invoices_by_status=repo.count_by(session, InvoiceRecord.status, seed_hist),
        historical_invoice_lines=repo.count(
            session, InvoiceRecordLine,
            InvoiceRecordLine.invoice_id.in_(select(InvoiceRecord.invoice_id).where(seed_hist))),
        runtime_invoices=repo.count(session, InvoiceRecord, InvoiceRecord.origin == "RUNTIME"),
        seed_dataset_sha256=seed.dataset_sha256 if seed else None,
        seed_imported_at=seed.imported_at if seed else None)
