"""Validated, atomic, idempotent import of the immutable seed dataset (data/master/*.csv).

Flow: verify SEED_MANIFEST -> parse + validate every row (types, keys, relationships,
arithmetic) -> insert everything in ONE transaction -> reconcile derived seed columns
(amount_already_billed, previously_billed_quantity) against the ledger -> record a
seed_imports row -> commit. Any problem rolls back and nothing is written.

Seed columns that are *derived* (amount_already_billed, previously_billed_quantity) are only
used for reconciliation and are not stored - balances are always computed from the ledger.
"""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.migrations import upgrade_schema
from app.models import (InvoiceRecord, InvoiceRecordLine, PurchaseOrder, PurchaseOrderLine, SeedImport,
                        Vendor)
from app.models.reference import INVOICE_STATUSES, PO_STATUSES, VENDOR_STATUSES
from app.services.balances import ZERO_MONEY, ZERO_QTY, BalanceService
from app.services.policy import LoadedPolicy
from app.utils.invoice_numbers import normalize_invoice_number
from app.utils.money import MONEY_SCALE, QUANTITY_SCALE, parse_decimal

log = logging.getLogger(__name__)

SEED_COLUMNS: dict[str, list[str]] = {
    "vendors.csv": ["vendor_id", "legal_name", "vendor_aliases", "gstin", "pan", "state_code", "state",
                    "city", "address", "vendor_status", "status_reason", "bank_name",
                    "bank_account_number", "bank_ifsc", "bank_account_holder", "payment_terms_days",
                    "currency", "approved_date", "bank_last_verified_at", "email"],
    "purchase_orders.csv": ["po_id", "vendor_id", "po_date", "po_status", "status_reason", "currency",
                            "description", "subtotal", "tax_amount", "total_amount",
                            "amount_already_billed", "department", "cost_center", "requester",
                            "partial_billing_allowed"],
    "po_lines.csv": ["po_line_id", "po_id", "line_no", "item_code", "description", "hsn_sac",
                     "ordered_quantity", "previously_billed_quantity", "unit_of_measure", "unit_price",
                     "tax_rate", "tax_inclusive", "line_subtotal", "line_tax_amount", "line_total"],
    "invoice_history.csv": ["invoice_id", "invoice_number_raw", "invoice_number_normalized", "vendor_id",
                            "po_id", "invoice_date", "received_at", "subtotal", "tax_amount",
                            "total_amount", "currency", "status", "document_hash", "processed_at",
                            "decision_reason_code"],
    "invoice_history_lines.csv": ["invoice_history_line_id", "invoice_id", "po_line_id", "description",
                                  "billed_quantity", "unit_price", "subtotal", "tax_amount",
                                  "total_amount"],
}
GSTIN_SHAPE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]$")
IFSC_SHAPE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
ROUNDING = Decimal("1.00")


class SeedImportError(RuntimeError):
    def __init__(self, message: str, problems: list[str] | None = None):
        self.problems = problems or []
        detail = "".join(f"\n  - {p}" for p in self.problems[:25])
        more = f"\n  ... and {len(self.problems) - 25} more" if len(self.problems) > 25 else ""
        super().__init__(message + detail + more)


@dataclass
class Reconciliation:
    pos_checked: int = 0
    lines_checked: int = 0
    total_committed: Decimal = ZERO_MONEY
    non_consuming_invoices: list[str] = field(default_factory=list)
    mismatches: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.mismatches


@dataclass
class ImportResult:
    status: str  # "imported" | "already_initialized"
    counts: dict[str, int]
    dataset_sha256: str
    reconciliation: Reconciliation | None = None


# ============================================================================ fingerprint
def seed_files(settings: Settings) -> list[Path]:
    return [settings.master_dir / name for name in SEED_COLUMNS] + [settings.policy_path]


def dataset_fingerprint(settings: Settings) -> str:
    h = hashlib.sha256()
    for p in seed_files(settings):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def manifest_problems(settings: Settings) -> list[str]:
    path = settings.master_dir / "SEED_MANIFEST.json"
    if not path.is_file():
        log.warning("No SEED_MANIFEST.json found; skipping seed tamper check")
        return []
    expected = json.loads(path.read_text(encoding="utf-8")).get("sha256", {})
    problems = []
    for p in seed_files(settings):
        key = f"master/{p.name}"
        if key in expected and hashlib.sha256(p.read_bytes()).hexdigest() != expected[key]:
            problems.append(f"{key} differs from SEED_MANIFEST.json (seed modified after generation)")
    return problems


# ============================================================================ parsing
class _Rows:
    """Collects typed values from CSV rows, accumulating problems with file:line context."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        self.ctx = ""

    def bad(self, msg: str):
        self.problems.append(f"{self.ctx}: {msg}")

    def s(self, row, col, *, required=True, max_len=None, pattern=None) -> str:
        v = (row.get(col) or "").strip()
        if required and not v:
            self.bad(f"{col} is required")
        if max_len and len(v) > max_len:
            self.bad(f"{col} longer than {max_len}")
        if pattern and v and not pattern.match(v):
            self.bad(f"{col} has invalid format: {v!r}")
        return v

    def enum(self, row, col, allowed):
        v = self.s(row, col)
        if v and v not in allowed:
            self.bad(f"{col}={v!r} not in {allowed}")
        return v

    def dec(self, row, col, places) -> Decimal:
        try:
            return parse_decimal(row.get(col), places, field=col)
        except ValueError as exc:
            self.bad(str(exc))
            return Decimal(0)

    def money(self, row, col):
        return self.dec(row, col, MONEY_SCALE)

    def qty(self, row, col):
        d = self.dec(row, col, QUANTITY_SCALE)
        if d < 0:
            self.bad(f"{col} is negative")
        return d

    def int_(self, row, col) -> int:
        v = self.s(row, col)
        if not v.isdigit():
            self.bad(f"{col} must be a non-negative integer: {v!r}")
            return 0
        return int(v)

    def bool_(self, row, col) -> bool:
        v = self.s(row, col).lower()
        if v not in ("true", "false"):
            self.bad(f"{col} must be true/false: {v!r}")
        return v == "true"

    def date_(self, row, col) -> date | None:
        try:
            return date.fromisoformat(self.s(row, col))
        except ValueError:
            self.bad(f"{col} is not an ISO date")
            return None

    def dt(self, row, col) -> datetime | None:
        try:
            return datetime.fromisoformat(self.s(row, col))
        except ValueError:
            self.bad(f"{col} is not an ISO datetime")
            return None


def _read_csv(path: Path, columns: list[str], problems: list[str]) -> list[dict]:
    if not path.is_file():
        problems.append(f"missing seed file {path.name}")
        return []
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != columns:
            problems.append(f"{path.name}: columns {reader.fieldnames} != expected {columns}")
            return []
        return list(reader)


@dataclass
class ParsedSeed:
    vendors: list[Vendor]
    pos: list[PurchaseOrder]
    lines: list[PurchaseOrderLine]
    records: list[InvoiceRecord]
    record_lines: list[InvoiceRecordLine]
    seed_po_billed: dict[str, Decimal]
    seed_line_billed: dict[str, Decimal]


def parse_seed(settings: Settings) -> ParsedSeed:
    problems: list[str] = []
    rd = {name: _read_csv(settings.master_dir / name, cols, problems) for name, cols in SEED_COLUMNS.items()}
    if problems:
        raise SeedImportError("Seed files are missing or have unexpected columns", problems)
    r = _Rows(problems)

    def unique(name, key):
        dup = [k for k, n in Counter(row[key] for row in rd[name]).items() if n > 1]
        if dup:
            problems.append(f"{name}: duplicate {key}: {dup}")

    for name, key in [("vendors.csv", "vendor_id"), ("purchase_orders.csv", "po_id"),
                      ("po_lines.csv", "po_line_id"), ("invoice_history.csv", "invoice_id"),
                      ("invoice_history_lines.csv", "invoice_history_line_id")]:
        unique(name, key)

    vendors = []
    for i, row in enumerate(rd["vendors.csv"], 2):
        r.ctx = f"vendors.csv:{i}"
        v = Vendor(vendor_id=r.s(row, "vendor_id", max_len=16), legal_name=r.s(row, "legal_name"),
                   vendor_aliases=[a for a in r.s(row, "vendor_aliases", required=False).split("|") if a],
                   gstin=r.s(row, "gstin", pattern=GSTIN_SHAPE), pan=r.s(row, "pan", max_len=10),
                   state_code=r.s(row, "state_code", max_len=2), state=r.s(row, "state"),
                   city=r.s(row, "city"), address=r.s(row, "address"),
                   vendor_status=r.enum(row, "vendor_status", VENDOR_STATUSES),
                   status_reason=r.s(row, "status_reason", required=False),
                   bank_name=r.s(row, "bank_name"),
                   bank_account_number=r.s(row, "bank_account_number", pattern=re.compile(r"^\d{6,18}$")),
                   bank_ifsc=r.s(row, "bank_ifsc", pattern=IFSC_SHAPE),
                   bank_account_holder=r.s(row, "bank_account_holder"),
                   payment_terms_days=r.int_(row, "payment_terms_days"),
                   currency=r.s(row, "currency", max_len=3), approved_date=r.date_(row, "approved_date"),
                   bank_last_verified_at=r.date_(row, "bank_last_verified_at"), email=r.s(row, "email"))
        if v.gstin and (v.gstin[:2] != v.state_code or v.gstin[2:12] != v.pan):
            r.bad("GSTIN does not embed the vendor's state code and PAN")
        if v.vendor_status == "BLOCKED" and not v.status_reason:
            r.bad("BLOCKED vendor needs a status_reason")
        vendors.append(v)
    vby = {v.vendor_id: v for v in vendors}

    pos, seed_po_billed = [], {}
    for i, row in enumerate(rd["purchase_orders.csv"], 2):
        r.ctx = f"purchase_orders.csv:{i}"
        p = PurchaseOrder(po_id=r.s(row, "po_id", max_len=16), vendor_id=r.s(row, "vendor_id"),
                          po_date=r.date_(row, "po_date"), po_status=r.enum(row, "po_status", PO_STATUSES),
                          status_reason=r.s(row, "status_reason", required=False),
                          currency=r.s(row, "currency", max_len=3), description=r.s(row, "description"),
                          subtotal=r.money(row, "subtotal"), tax_amount=r.money(row, "tax_amount"),
                          total_amount=r.money(row, "total_amount"), department=r.s(row, "department"),
                          cost_center=r.s(row, "cost_center"), requester=r.s(row, "requester"),
                          partial_billing_allowed=r.bool_(row, "partial_billing_allowed"))
        seed_po_billed[p.po_id] = r.money(row, "amount_already_billed")
        if p.vendor_id not in vby:
            r.bad(f"vendor_id {p.vendor_id} does not exist")
        if p.subtotal + p.tax_amount != p.total_amount:
            r.bad("subtotal + tax_amount != total_amount")
        if p.po_status in ("ON_HOLD", "CANCELLED") and not p.status_reason:
            r.bad(f"{p.po_status} PO needs a status_reason")
        pos.append(p)
    pby = {p.po_id: p for p in pos}

    lines, seed_line_billed = [], {}
    sums = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for i, row in enumerate(rd["po_lines.csv"], 2):
        r.ctx = f"po_lines.csv:{i}"
        ln = PurchaseOrderLine(po_line_id=r.s(row, "po_line_id", max_len=24), po_id=r.s(row, "po_id"),
                               line_no=r.int_(row, "line_no"), item_code=r.s(row, "item_code"),
                               description=r.s(row, "description"), hsn_sac=r.s(row, "hsn_sac", max_len=8),
                               ordered_quantity=r.qty(row, "ordered_quantity"),
                               unit_of_measure=r.s(row, "unit_of_measure"),
                               unit_price=r.money(row, "unit_price"), tax_rate=r.dec(row, "tax_rate", 2),
                               tax_inclusive=r.bool_(row, "tax_inclusive"),
                               line_subtotal=r.money(row, "line_subtotal"),
                               line_tax_amount=r.money(row, "line_tax_amount"),
                               line_total=r.money(row, "line_total"))
        seed_line_billed[ln.po_line_id] = r.qty(row, "previously_billed_quantity")
        if ln.po_id not in pby:
            r.bad(f"po_id {ln.po_id} does not exist")
        if ln.ordered_quantity <= 0:
            r.bad("ordered_quantity must be > 0")
        if abs(ln.ordered_quantity * ln.unit_price - ln.line_subtotal) > ROUNDING:
            r.bad("ordered_quantity x unit_price != line_subtotal")
        if ln.line_subtotal + ln.line_tax_amount != ln.line_total:
            r.bad("line_subtotal + line_tax_amount != line_total")
        if ln.tax_inclusive:
            r.bad("PO line prices must be GST-exclusive (tax_inclusive=false)")
        sums[ln.po_id][0] += ln.line_subtotal
        sums[ln.po_id][1] += ln.line_tax_amount
        lines.append(ln)
    for p in pos:
        if p.po_id not in sums:
            problems.append(f"purchase_orders.csv: {p.po_id} has no lines")
        elif sums[p.po_id] != [p.subtotal, p.tax_amount]:
            problems.append(f"purchase_orders.csv: {p.po_id} header amounts != sum of lines")
    lby = {ln.po_line_id: ln for ln in lines}

    records = []
    for i, row in enumerate(rd["invoice_history.csv"], 2):
        r.ctx = f"invoice_history.csv:{i}"
        raw_no = r.s(row, "invoice_number_raw")
        rec = InvoiceRecord(invoice_id=r.s(row, "invoice_id", max_len=40), origin="SEED_HISTORY",
                            invoice_number_raw=raw_no,
                            invoice_number_normalized=r.s(row, "invoice_number_normalized"),
                            vendor_id=r.s(row, "vendor_id"), po_id=r.s(row, "po_id"),
                            invoice_date=r.date_(row, "invoice_date"), received_at=r.dt(row, "received_at"),
                            processed_at=r.dt(row, "processed_at"), currency=r.s(row, "currency", max_len=3),
                            subtotal=r.money(row, "subtotal"), tax_amount=r.money(row, "tax_amount"),
                            total_amount=r.money(row, "total_amount"),
                            status=r.enum(row, "status", INVOICE_STATUSES),
                            decision_reason_code=r.s(row, "decision_reason_code"),
                            document_hash=r.s(row, "document_hash", required=False) or None)
        if normalize_invoice_number(raw_no) != rec.invoice_number_normalized:
            r.bad("invoice_number_normalized does not follow the policy normalisation")
        if rec.vendor_id not in vby:
            r.bad(f"vendor_id {rec.vendor_id} does not exist")
        po = pby.get(rec.po_id)
        if po is None:
            r.bad(f"po_id {rec.po_id} does not exist")
        elif po.vendor_id != rec.vendor_id:
            r.bad(f"po_id {rec.po_id} belongs to {po.vendor_id}, not {rec.vendor_id}")
        if rec.subtotal + rec.tax_amount != rec.total_amount:
            r.bad("subtotal + tax_amount != total_amount")
        if rec.received_at and rec.processed_at and rec.received_at > rec.processed_at:
            r.bad("received_at is after processed_at")
        records.append(rec)
    rby = {x.invoice_id: x for x in records}

    record_lines = []
    rsum = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for i, row in enumerate(rd["invoice_history_lines.csv"], 2):
        r.ctx = f"invoice_history_lines.csv:{i}"
        rl = InvoiceRecordLine(invoice_line_id=r.s(row, "invoice_history_line_id", max_len=40),
                               invoice_id=r.s(row, "invoice_id"), po_line_id=r.s(row, "po_line_id"),
                               description=r.s(row, "description"),
                               billed_quantity=r.qty(row, "billed_quantity"),
                               unit_price=r.money(row, "unit_price"), subtotal=r.money(row, "subtotal"),
                               tax_amount=r.money(row, "tax_amount"), total_amount=r.money(row, "total_amount"))
        inv, pl = rby.get(rl.invoice_id), lby.get(rl.po_line_id)
        if inv is None:
            r.bad(f"invoice_id {rl.invoice_id} does not exist")
        if pl is None:
            r.bad(f"po_line_id {rl.po_line_id} does not exist")
        if inv is not None and pl is not None and pl.po_id != inv.po_id:
            r.bad(f"po_line_id {rl.po_line_id} is not on the invoice's PO {inv.po_id}")
        if abs(rl.billed_quantity * rl.unit_price - rl.subtotal) > ROUNDING:
            r.bad("billed_quantity x unit_price != subtotal")
        if rl.subtotal + rl.tax_amount != rl.total_amount:
            r.bad("subtotal + tax_amount != total_amount")
        rsum[rl.invoice_id][0] += rl.subtotal
        rsum[rl.invoice_id][1] += rl.tax_amount
        record_lines.append(rl)
    for rec in records:
        if rsum.get(rec.invoice_id) != [rec.subtotal, rec.tax_amount]:
            problems.append(f"invoice_history.csv: {rec.invoice_id} header amounts != sum of its lines")

    if problems:
        raise SeedImportError("Seed dataset failed validation; nothing was imported", problems)
    return ParsedSeed(vendors, pos, lines, records, record_lines, seed_po_billed, seed_line_billed)


# ============================================================================ import
def reconcile(session: Session, balances: BalanceService, seed: ParsedSeed) -> Reconciliation:
    rec = Reconciliation()
    committed = balances.committed_by_po(session)
    for po_id, seed_billed in seed.seed_po_billed.items():
        rec.pos_checked += 1
        got = committed.get(po_id, ZERO_MONEY)
        rec.total_committed += got
        if got != seed_billed:
            rec.mismatches.append(f"{po_id}: seed amount_already_billed {seed_billed} != ledger {got}")
    qty = balances.committed_by_line(session)
    lines = {ln.po_line_id: ln for ln in seed.lines}
    for line_id, seed_qty in seed.seed_line_billed.items():
        rec.lines_checked += 1
        got = qty.get(line_id, (ZERO_QTY, ZERO_MONEY))[0]
        if got != seed_qty:
            rec.mismatches.append(f"{line_id}: seed previously_billed_quantity {seed_qty} != ledger {got}")
        if got > lines[line_id].ordered_quantity:
            rec.mismatches.append(f"{line_id}: historical billing {got} exceeds ordered quantity")
    rec.non_consuming_invoices = sorted(r.invoice_id for r in seed.records
                                        if r.status not in balances.consuming)
    return rec


def table_counts(session: Session) -> dict[str, int]:
    def count(model, *where):
        return session.scalar(select(func.count()).select_from(model).where(*where)) or 0
    return {
        "vendors": count(Vendor),
        "vendors_active": count(Vendor, Vendor.vendor_status == "ACTIVE"),
        "vendors_blocked": count(Vendor, Vendor.vendor_status == "BLOCKED"),
        "purchase_orders": count(PurchaseOrder),
        "po_lines": count(PurchaseOrderLine),
        "invoice_records_seed": count(InvoiceRecord, InvoiceRecord.origin == "SEED_HISTORY"),
        "invoice_records_runtime": count(InvoiceRecord, InvoiceRecord.origin == "RUNTIME"),
        "invoice_record_lines": count(InvoiceRecordLine),
    }


def current_seed_import(session: Session) -> SeedImport | None:
    return session.scalars(select(SeedImport).order_by(SeedImport.id.desc())).first()


def initialize_database(engine: Engine, settings: Settings, policy: LoadedPolicy) -> ImportResult:
    """Create/upgrade tables and import the seed once. Safe to call repeatedly."""
    upgrade_schema(engine)
    fingerprint = dataset_fingerprint(settings)
    with Session(engine) as session:
        existing = current_seed_import(session)
        if existing is not None:
            if existing.dataset_sha256 != fingerprint:
                raise SeedImportError(
                    "The database was initialised from a different seed dataset. Run "
                    "'python scripts/reset_demo.py --yes' to rebuild it from the current seed.")
            log.info("Seed already imported at %s; leaving runtime state untouched", existing.imported_at)
            return ImportResult("already_initialized", table_counts(session), fingerprint)
        if table_counts(session)["vendors"]:
            raise SeedImportError("Database contains reference data but no seed_imports record; "
                                  "refusing to import on top of it. Reset the demo database.")

    problems = manifest_problems(settings)
    if problems:
        raise SeedImportError("Seed integrity check failed", problems)
    seed = parse_seed(settings)
    balances = BalanceService(policy.consuming_statuses)

    with Session(engine) as session, session.begin():
        session.add_all(seed.vendors)
        session.flush()
        session.add_all(seed.pos)
        session.flush()
        session.add_all(seed.lines)
        session.flush()
        session.add_all(seed.records)
        session.flush()
        session.add_all(seed.record_lines)
        session.flush()
        recon = reconcile(session, balances, seed)
        if not recon.ok:
            raise SeedImportError("Ledger does not reconcile with seed balances; import rolled back",
                                  recon.mismatches)
        counts = table_counts(session)
        session.add(SeedImport(dataset_sha256=fingerprint, policy_sha256=policy.sha256,
                               policy_version=policy.version, record_counts=counts))
    log.info("Seed imported: %s", counts)
    return ImportResult("imported", counts, fingerprint, recon)
