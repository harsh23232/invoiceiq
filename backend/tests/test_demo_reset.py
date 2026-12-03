from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.models import Document, InvoiceRecord, PurchaseOrder
from app.services.balances import BalanceService
from app.services.demo_reset import DemoResetError, reset_demo
from app.services.seed_import import table_counts
from conftest import make_settings


def dirty_runtime(engine):
    with Session(engine) as s, s.begin():
        s.add(InvoiceRecord(invoice_id="RT-X", origin="RUNTIME", invoice_number_raw="Z", vendor_id="V-01",
                            po_id="PO-1001", currency="INR", subtotal=Decimal("73400.00"),
                            tax_amount=Decimal("13212.00"), total_amount=Decimal("86612.00"), status="APPROVED"))
        s.get(PurchaseOrder, "PO-1001").po_status = "CLOSED"
        s.add(Document(document_id="d1", original_filename="a.pdf", sha256="0" * 64, size_bytes=1,
                       content_type="application/pdf", storage_path="documents/a.pdf"))


def test_reset_restores_seed_state(engine, settings, policy, seeded):
    dirty_runtime(engine)
    up = settings.documents_dir
    up.mkdir(parents=True)
    (up / "a.pdf").write_bytes(b"%PDF")
    (settings.extractions_dir / "x").mkdir(parents=True)
    result = reset_demo(engine, settings, policy, confirm=True, purge_files=True)
    assert result.status == "imported" and result.reconciliation.ok
    with Session(engine) as s:
        assert table_counts(s)["invoice_records_runtime"] == 0
        assert s.query(Document).count() == 0
        po = s.get(PurchaseOrder, "PO-1001")
        assert po.po_status == "OPEN"
        assert BalanceService(policy.consuming_statuses).po_balance(s, po).available_balance == Decimal("73400.00")
    assert not up.exists() and not settings.extractions_dir.exists()


def test_reset_keeps_uploads_unless_requested(engine, settings, policy, seeded):
    settings.documents_dir.mkdir(parents=True)
    (settings.documents_dir / "keep.pdf").write_bytes(b"%PDF")
    reset_demo(engine, settings, policy, confirm=True)
    assert (settings.documents_dir / "keep.pdf").exists()


def test_reset_requires_confirmation(engine, settings, policy, seeded):
    dirty_runtime(engine)
    with pytest.raises(DemoResetError, match="confirmation"):
        reset_demo(engine, settings, policy, confirm=False)
    with Session(engine) as s:
        assert table_counts(s)["invoice_records_runtime"] == 1  # untouched


def test_reset_refused_without_demo_mode(engine, tmp_path, policy, seeded):
    st = make_settings(tmp_path, demo_mode=False)
    with pytest.raises(DemoResetError, match="DEMO_MODE"):
        reset_demo(engine, st, policy, confirm=True)


def test_reset_refused_in_production(engine, tmp_path, policy, seeded):
    st = make_settings(tmp_path, environment="production")
    with pytest.raises(DemoResetError, match="production"):
        reset_demo(engine, st, policy, confirm=True)
