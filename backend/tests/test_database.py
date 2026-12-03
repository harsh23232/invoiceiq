from __future__ import annotations

import csv
from decimal import Decimal

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session

from app.config import PROJECT_ROOT
from app.database import Base, create_db_engine
from app.models import InvoiceRecord, PurchaseOrder, PurchaseOrderLine, SeedImport, Vendor
from app.services.seed_import import SeedImportError, initialize_database, table_counts
from conftest import make_settings

EXPECTED_TABLES = {"vendors", "purchase_orders", "po_lines", "invoice_records", "invoice_record_lines",
                   "seed_imports", "documents", "processing_runs", "stage_events", "extracted_invoices",
                   "extracted_line_items", "validation_results", "decisions", "audit_events",
                   "extraction_attempts", "page_extractions", "reviews", "review_actions"}
EXPECTED_COUNTS = {"vendors": 6, "vendors_active": 5, "vendors_blocked": 1, "purchase_orders": 25,
                   "po_lines": 36, "invoice_records_seed": 11, "invoice_records_runtime": 0,
                   "invoice_record_lines": 14}


def csv_rows(name):
    with (PROJECT_ROOT / "data" / "master" / name).open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_tables_created(engine, seeded):
    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())


def test_import_counts_match_seed_files(engine, seeded):
    assert seeded.counts == EXPECTED_COUNTS
    assert seeded.counts["vendors"] == len(csv_rows("vendors.csv"))
    assert seeded.counts["purchase_orders"] == len(csv_rows("purchase_orders.csv"))
    assert seeded.counts["po_lines"] == len(csv_rows("po_lines.csv"))
    assert seeded.counts["invoice_records_seed"] == len(csv_rows("invoice_history.csv"))
    assert seeded.counts["invoice_record_lines"] == len(csv_rows("invoice_history_lines.csv"))
    assert seeded.reconciliation.ok and seeded.reconciliation.pos_checked == 25
    assert seeded.reconciliation.total_committed == Decimal("834000.00")


def test_primary_key_uniqueness_enforced(engine, seeded):
    with Session(engine) as s:
        dup = s.get(Vendor, "V-01")
        s.expunge(dup)
        s.add(Vendor(**{c.key: getattr(dup, c.key) for c in Vendor.__table__.columns}))
        with pytest.raises(IntegrityError):
            s.flush()


def test_foreign_keys_enforced(engine, seeded):
    with Session(engine) as s:
        s.add(PurchaseOrderLine(po_line_id="PO-9999-01", po_id="PO-9999", line_no=1, item_code="X",
                                description="x", hsn_sac="1", ordered_quantity=Decimal("1"),
                                unit_of_measure="pcs", unit_price=Decimal("1.00"), tax_rate=Decimal("18"),
                                tax_inclusive=False, line_subtotal=Decimal("1.00"),
                                line_tax_amount=Decimal("0.18"), line_total=Decimal("1.18")))
        with pytest.raises(IntegrityError):
            s.flush()


def test_status_check_constraint(engine, seeded):
    with Session(engine) as s:
        po = s.get(PurchaseOrder, "PO-1001")
        po.po_status = "SOMETHING"
        with pytest.raises(IntegrityError):
            s.flush()


def test_init_is_idempotent_and_preserves_runtime_state(engine, settings, policy, seeded):
    with Session(engine) as s, s.begin():
        s.add(InvoiceRecord(invoice_id="RT-TEST-1", origin="RUNTIME", invoice_number_raw="X-1",
                            invoice_number_normalized="X-1", vendor_id="V-01", po_id="PO-1001",
                            currency="INR", subtotal=Decimal("100.00"), tax_amount=Decimal("18.00"),
                            total_amount=Decimal("118.00"), status="HOLD"))
    again = initialize_database(engine, settings, policy)
    assert again.status == "already_initialized"
    with Session(engine) as s:
        counts = table_counts(s)
        assert counts["vendors"] == 6 and counts["invoice_records_seed"] == 11
        assert counts["invoice_records_runtime"] == 1          # runtime row kept
        assert s.scalar(select(func.count()).select_from(SeedImport)) == 1


def test_string_identifiers_keep_leading_zeros(engine, seeded):
    with Session(engine) as s:
        assert s.get(Vendor, "V-02").bank_account_number == "001205004567"
        csv_accounts = {r["vendor_id"]: r["bank_account_number"] for r in csv_rows("vendors.csv")}
        for v in s.scalars(select(Vendor)):
            assert isinstance(v.gstin, str) and len(v.gstin) == 15
            assert v.bank_account_number == csv_accounts[v.vendor_id]


def test_money_is_exact(engine, seeded):
    with Session(engine) as s:
        total = s.scalar(select(func.sum(PurchaseOrder.subtotal)))
        expected = sum(Decimal(r["subtotal"]) for r in csv_rows("purchase_orders.csv"))
        assert isinstance(total, Decimal) and total == expected
        raw = s.connection().exec_driver_sql("SELECT subtotal FROM purchase_orders WHERE po_id='PO-1001'").scalar()
        assert raw == 7340000                               # stored as integer paise
        assert s.get(PurchaseOrder, "PO-1001").subtotal == Decimal("73400.00")


def test_money_rejects_float_and_excess_precision(engine, seeded):
    for bad in (73400.5, Decimal("1.005")):
        with Session(engine) as s:
            s.get(PurchaseOrder, "PO-1001").subtotal = bad
            with pytest.raises(StatementError):
                s.flush()


def test_fractional_quantities_are_exact(engine, seeded):
    with Session(engine) as s, s.begin():
        for i, q in enumerate(["41.5", "42.25", "0.0001"], 2):
            s.add(PurchaseOrderLine(po_line_id=f"PO-1003-{i + 1:02d}", po_id="PO-1003", line_no=i + 1,
                                    item_code="T", description="t", hsn_sac="9983",
                                    ordered_quantity=Decimal(q), unit_of_measure="hour",
                                    unit_price=Decimal("2500.00"), tax_rate=Decimal("18.00"),
                                    tax_inclusive=False, line_subtotal=Decimal("0.00"),
                                    line_tax_amount=Decimal("0.00"), line_total=Decimal("0.00")))
    with Session(engine) as s:
        got = [s.get(PurchaseOrderLine, f"PO-1003-{i:02d}").ordered_quantity for i in (3, 4, 5)]
        assert got == [Decimal("41.5"), Decimal("42.25"), Decimal("0.0001")]


def test_reinit_refuses_changed_seed(engine, settings, policy, seeded, dataset_copy, tmp_path):
    other = make_settings(tmp_path, dataset_dir=dataset_copy)
    p = dataset_copy / "master" / "vendors.csv"
    p.write_text(p.read_text(encoding="utf-8").replace("accounts@acmeoffice.example", "ap@acme.example"),
                 encoding="utf-8")
    (dataset_copy / "master" / "SEED_MANIFEST.json").unlink()
    with pytest.raises(SeedImportError, match="different seed"):
        initialize_database(engine, other, policy)


def test_import_is_atomic_when_reconciliation_fails(dataset_copy, tmp_path, policy):
    """Tampered derived balance -> clear error, and NOTHING is left in the database."""
    st = make_settings(tmp_path, dataset_dir=dataset_copy, database_path=tmp_path / "atomic.db")
    p = dataset_copy / "master" / "purchase_orders.csv"
    text = p.read_text(encoding="utf-8")
    assert ",400000.00,IT," in text
    p.write_text(text.replace(",400000.00,IT,", ",532000.00,IT,"), encoding="utf-8")  # counts the HELD invoice
    (dataset_copy / "master" / "SEED_MANIFEST.json").unlink()
    eng = create_db_engine(st.sqlalchemy_url)
    with pytest.raises(SeedImportError, match="PO-1012"):
        initialize_database(eng, st, policy)
    with Session(eng) as s:
        assert table_counts(s)["vendors"] == 0
        assert s.scalar(select(func.count()).select_from(SeedImport)) == 0
    eng.dispose()


def test_manifest_detects_tampering(dataset_copy, tmp_path, policy):
    st = make_settings(tmp_path, dataset_dir=dataset_copy, database_path=tmp_path / "m.db")
    p = dataset_copy / "master" / "po_lines.csv"
    p.write_text(p.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    eng = create_db_engine(st.sqlalchemy_url)
    with pytest.raises(SeedImportError, match="SEED_MANIFEST"):
        initialize_database(eng, st, policy)
    eng.dispose()


def test_invalid_relationship_rejected(dataset_copy, tmp_path, policy):
    st = make_settings(tmp_path, dataset_dir=dataset_copy, database_path=tmp_path / "r.db")
    p = dataset_copy / "master" / "invoice_history_lines.csv"
    p.write_text(p.read_text(encoding="utf-8").replace("HL-0001,H-0001,PO-0990-01", "HL-0001,H-0001,PO-1001-01"),
                 encoding="utf-8")
    (dataset_copy / "master" / "SEED_MANIFEST.json").unlink()
    eng = create_db_engine(st.sqlalchemy_url)
    with pytest.raises(SeedImportError, match="not on the invoice's PO"):
        initialize_database(eng, st, policy)
    eng.dispose()


def test_metadata_covers_all_models():
    assert EXPECTED_TABLES == set(Base.metadata.tables)
