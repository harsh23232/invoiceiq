from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.models import InvoiceRecord, InvoiceRecordLine, PurchaseOrder
from app.services.balances import BalanceService

D = Decimal


@pytest.fixture
def svc(policy):
    return BalanceService(policy.consuming_statuses)


def bal(engine, svc, po_id):
    with Session(engine) as s:
        return svc.po_balance(s, s.get(PurchaseOrder, po_id))


def lines(engine, svc, po_id):
    with Session(engine) as s:
        return svc.line_balances(s, s.get(PurchaseOrder, po_id))


def test_consuming_statuses_come_from_policy(policy):
    assert set(policy.consuming_statuses) == {"APPROVED", "PAID"}


def test_untouched_po(engine, seeded, svc):
    b = bal(engine, svc, "PO-1001")
    assert (b.authorized_subtotal, b.committed_amount, b.remaining_authorization, b.available_balance) == \
        (D("73400.00"), D("0.00"), D("73400.00"), D("73400.00"))
    assert b.authorized_total == D("86612.00")


def test_partially_billed_po_amount_and_quantity(engine, seeded, svc):
    b = bal(engine, svc, "PO-1002")
    assert (b.committed_amount, b.remaining_authorization) == (D("50000.00"), D("100000.00"))
    lb = lines(engine, svc, "PO-1002")["PO-1002-01"]
    assert (lb.ordered_quantity, lb.committed_quantity, lb.remaining_quantity) == (D("3"), D("1"), D("2"))


def test_held_invoice_does_not_consume(engine, seeded, svc):
    # PO-1012: H-0002 PAID 200h + H-0008 APPROVED 200h count; H-0011 HOLD 120h @1,100 does not.
    b = bal(engine, svc, "PO-1012")
    assert b.committed_amount == D("400000.00") and b.remaining_authorization == D("100000.00")
    lb = lines(engine, svc, "PO-1012")["PO-1012-01"]
    assert (lb.committed_quantity, lb.remaining_quantity) == (D("400"), D("100"))


def test_rejected_invoice_does_not_consume(engine, seeded, svc):
    # PO-0995: H-0006 PAID 66,000 counts; H-0009 REJECTED 11,000 does not.
    assert bal(engine, svc, "PO-0995").committed_amount == D("66000.00")
    assert lines(engine, svc, "PO-0995")["PO-0995-01"].committed_quantity == D("3000")


def test_short_closed_po_has_no_available_balance(engine, seeded, svc):
    b = bal(engine, svc, "PO-1014")
    assert b.remaining_authorization == D("36000.00")   # unbilled authorisation on paper
    assert b.available_balance == D("0.00")             # CLOSED withdraws it
    assert lines(engine, svc, "PO-1014")["PO-1014-01"].remaining_quantity == D("80")


def test_bundled_history_allocated_across_lines(engine, seeded, svc):
    lb = lines(engine, svc, "PO-0996")
    assert all(x.remaining_quantity == 0 for x in lb.values())
    assert bal(engine, svc, "PO-0996").committed_amount == D("165000.00")


def test_runtime_status_changes_flow_into_balances(engine, seeded, svc):
    """A runtime APPROVED invoice consumes; flipping it to HOLD releases it - no stored balance."""
    with Session(engine) as s, s.begin():
        s.add(InvoiceRecord(invoice_id="RT-1", origin="RUNTIME", invoice_number_raw="BPL/1", vendor_id="V-02",
                            po_id="PO-1002", currency="INR", subtotal=D("50000.00"), tax_amount=D("9000.00"),
                            total_amount=D("59000.00"), status="APPROVED",
                            lines=[InvoiceRecordLine(invoice_line_id="RT-1-1", po_line_id="PO-1002-01",
                                                     description="t2", billed_quantity=D("1"),
                                                     unit_price=D("50000.00"), subtotal=D("50000.00"),
                                                     tax_amount=D("9000.00"), total_amount=D("59000.00"))]))
    assert bal(engine, svc, "PO-1002").remaining_authorization == D("50000.00")
    assert lines(engine, svc, "PO-1002")["PO-1002-01"].remaining_quantity == D("1")
    with Session(engine) as s, s.begin():
        s.get(InvoiceRecord, "RT-1").status = "HOLD"
    assert bal(engine, svc, "PO-1002").remaining_authorization == D("100000.00")


def test_balance_reads_do_not_write(engine, seeded, svc):
    with Session(engine) as s:
        pos = list(s.query(PurchaseOrder))
        svc.po_balances(s, pos)
        for p in pos:
            svc.line_balances(s, p)
        assert not s.dirty and not s.new and not s.deleted
