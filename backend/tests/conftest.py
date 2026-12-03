"""Shared fixtures. Every test gets its own temporary SQLite file; the demo database in
storage/ and the dataset in data/ are never written to (verified at session end)."""
from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import PROJECT_ROOT, Settings  # noqa: E402
from app.database import create_db_engine  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.policy import load_policy  # noqa: E402
from app.services.seed_import import initialize_database  # noqa: E402

DATA = PROJECT_ROOT / "data"


def _tree_hash(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture(scope="session", autouse=True)
def dataset_is_never_modified():
    before = _tree_hash(DATA)
    yield
    assert _tree_hash(DATA) == before, "tests modified files under data/"


def make_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(database_path=tmp_path / "test.db", storage_dir=tmp_path / "storage",
                environment="test", demo_mode=True, log_level="WARNING", dataset_dir=DATA,
                llm_provider="rules", gemini_api_key=None, openai_api_key=None)  # never call live APIs by accident
    base.update(overrides)
    return Settings(_env_file=None, **base)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture(scope="session")
def policy():
    return load_policy(DATA / "master" / "ap_policy.json")


@pytest.fixture
def engine(settings):
    eng = create_db_engine(settings.sqlalchemy_url)
    yield eng
    eng.dispose()


@pytest.fixture
def seeded(engine, settings, policy):
    result = initialize_database(engine, settings, policy)
    assert result.status == "imported"
    return result


@pytest.fixture
def client(settings, seeded):
    app = create_app(settings)
    with TestClient(app) as c:
        yield c
    app.state.engine.dispose()


INVOICES = DATA / "invoices"


def tesseract_available() -> bool:
    from app.services.ocr_service import TesseractEngine
    return TesseractEngine(make_settings(Path("."))).health()["available"]


requires_tesseract = pytest.mark.skipif(not tesseract_available(),
                                        reason="Tesseract executable not installed - real OCR test NOT run")


def upload(client, path_or_bytes, filename="invoice.pdf", content_type="application/pdf"):
    data = path_or_bytes.read_bytes() if isinstance(path_or_bytes, Path) else path_or_bytes
    return client.post("/api/documents/upload", files={"file": (filename, data, content_type)})


@pytest.fixture
def dataset_copy(tmp_path) -> Path:
    """Writable copy of data/master for tamper tests (the real dataset stays untouched)."""
    dst = tmp_path / "dataset"
    shutil.copytree(DATA / "master", dst / "master")
    return dst


# ---------------------------------------------------------------- Phase 3-5 helpers
_TEXT_CACHE: dict[str, tuple] = {}


def phase2_pages(name: str):
    """Real Phase 2 text for a dataset PDF (cached per test session): (pages, page_quality)."""
    if name not in _TEXT_CACHE:
        from app.services.document_processor import run_extraction
        from app.services.ocr_service import TesseractEngine
        st = make_settings(Path("."))
        r = run_extraction(INVOICES / name, st, TesseractEngine(st))
        _TEXT_CACHE[name] = ([(p.page_number, p.cleaned_text) for p in r.pages],
                             {p.page_number: p.quality for p in r.pages})
    return _TEXT_CACHE[name]


def structured(name: str, settings=None):
    from app.services.structured_extraction import StructuredExtractor
    pages, q = phase2_pages(name)
    return StructuredExtractor(settings or make_settings(Path("."))).extract(pages, q)


def ground_truth() -> dict:
    """TEST-ONLY access to ground truth (never imported by app code)."""
    import json
    docs = json.loads((DATA / "tests" / "ground_truth_extraction.json").read_text(encoding="utf-8"))["documents"]
    return {d["extraction"]["filename"]: d["extraction"] for d in docs}


def expected_outcomes() -> dict:
    import csv
    with (DATA / "tests" / "expected_outcomes.csv").open(newline="", encoding="utf-8") as f:
        return {r["filename"]: r for r in csv.DictReader(f)}


# ---------------------------------------------------------------- Phase 6-8 helpers (TEST-ONLY data access)
def validation_fixtures() -> list[dict]:
    import json
    return json.loads((DATA / "tests" / "validation_fixtures.json").read_text(encoding="utf-8"))["fixtures"]


def test_sequences() -> list[dict]:
    import json
    return json.loads((DATA / "tests" / "test_sequences.json").read_text(encoding="utf-8"))["sequences"]


test_sequences.__test__ = False   # helper, not a test


def apply_history_overlay(session, rows: list[dict]):
    """Insert fixture overlay ledger rows (initial_state.overlays.invoice_history) into a throw-away DB."""
    from datetime import date
    from decimal import Decimal

    from app.models import InvoiceRecord, InvoiceRecordLine, PurchaseOrderLine
    from app.utils.invoice_numbers import normalize_invoice_number
    for r in rows:
        rec = InvoiceRecord(invoice_id=r["invoice_id"], origin="SEED_HISTORY", invoice_number_raw=r["invoice_number_raw"],
                            invoice_number_normalized=normalize_invoice_number(r["invoice_number_raw"]),
                            vendor_id=r["vendor_id"], po_id=r["po_id"], invoice_date=date.fromisoformat(r["invoice_date"]),
                            currency="INR", subtotal=Decimal(0), tax_amount=Decimal(0), total_amount=Decimal(0),
                            status=r["status"])
        for n, (line_id, qty, price) in enumerate(r["lines"], 1):
            pl = session.get(PurchaseOrderLine, line_id)
            sub = Decimal(qty) * Decimal(price)
            tax = (sub * pl.tax_rate / 100).quantize(Decimal("0.01"))
            rec.lines.append(InvoiceRecordLine(invoice_line_id=f"{r['invoice_id']}-{n}", po_line_id=line_id,
                                               description=pl.description, billed_quantity=Decimal(qty),
                                               unit_price=Decimal(price), subtotal=sub, tax_amount=tax,
                                               total_amount=sub + tax))
            rec.subtotal += sub
            rec.tax_amount += tax
        rec.total_amount = rec.subtotal + rec.tax_amount
        session.add(rec)
    session.commit()


def po_state(client, po_id: str) -> dict:
    """PO state through the public API (derived balances)."""
    return client.get(f"/api/purchase-orders/{po_id}").json()
