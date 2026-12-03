#!/usr/bin/env python3
"""Run every dataset invoice PDF through the REAL ingestion + extraction pipeline and report.

    python scripts/evaluate_document_extraction.py

Uses a throw-away database and storage directory (the demo DB and data/ are untouched).
Ground truth is read ONLY here, after extraction, to measure text coverage: for each document,
which important visible values (invoice no., GSTIN, PO, bank details, amounts, line text...)
appear verbatim in the extracted text. This is a text-coverage check, NOT structured field
extraction accuracy (that is Phase 3).

Writes reports/document_extraction/evaluation.json and evaluation.md.
"""
from __future__ import annotations

import json
import statistics
import sys
import tempfile
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import _bootstrap  # noqa: F401

from app.config import PROJECT_ROOT, Settings
from app.database import create_db_engine, make_session_factory
from app.migrations import upgrade_schema
from app.models import ExtractionAttempt
from app.services.document_ingestion import ingest_pdf
from app.services.document_processor import DocumentProcessor
from app.utils.security import configure_logging

DATA = PROJECT_ROOT / "data"
OUT = PROJECT_ROOT / "reports" / "document_extraction"


def inr(x: str) -> str:
    v = Decimal(x)
    ip, dp = f"{abs(v):.2f}".split(".")
    if len(ip) > 3:
        head, tail, g = ip[:-3], ip[-3:], []
        while len(head) > 2:
            g.insert(0, head[-2:])
            head = head[:-2]
        if head:
            g.insert(0, head)
        ip = ",".join(g) + "," + tail
    return ("-" if v < 0 else "") + ip + "." + dp


def date_forms(iso: str) -> list[str]:
    d = date.fromisoformat(iso)
    return [d.strftime(f) for f in ("%d/%m/%Y", "%d %b %Y", "%d-%b-%Y", "%d.%m.%Y")]


def key_values(e: dict) -> list[tuple[str, list[str]]]:
    """(label, acceptable renderings) for values visibly printed on the document."""
    vals = [("invoice_number", [e["invoice_number_raw"]]), ("gstin", [e["gstin"]]),
            ("po_reference", [e["po_reference_raw"]]), ("bank_account", [e["bank_account_number"]]),
            ("ifsc", [e["bank_ifsc"]]), ("invoice_date", date_forms(e["invoice_date"])),
            ("subtotal", [inr(e["subtotal"])]), ("grand_total", [inr(e["grand_total"])])]
    vals += [(f"tax_{c['type']}", [inr(c["amount"])]) for c in e["tax_components"]]
    for i, li in enumerate(e["line_items"], 1):
        vals += [(f"line{i}_description", [li["description"]]),
                 (f"line{i}_quantity", [f"{li['quantity']} {li['unit_of_measure']}"]),
                 (f"line{i}_unit_price", [inr(li["unit_price"])]), (f"line{i}_amount", [inr(li["amount"])])]
    return [(k, v) for k, v in vals if v and v[0]]


def main() -> int:
    gt = {d["extraction"]["filename"]: d["extraction"]
          for d in json.loads((DATA / "tests" / "ground_truth_extraction.json").read_text(encoding="utf-8"))["documents"]}
    pdfs = sorted(p for p in (DATA / "invoices").rglob("*.pdf"))
    with tempfile.TemporaryDirectory(prefix="invoiceiq-eval-") as tmp:
        settings = Settings(_env_file=None, database_path=Path(tmp) / "eval.db", storage_dir=Path(tmp) / "storage",
                            environment="test", log_level="WARNING")
        configure_logging(settings.log_level)
        engine = create_db_engine(settings.sqlalchemy_url)
        upgrade_schema(engine)
        factory = make_session_factory(engine)
        processor = DocumentProcessor(settings, factory)
        ocr = processor.engine.health()
        rows = []
        for pdf in pdfs:
            rel = pdf.relative_to(DATA / "invoices").as_posix()
            t0 = time.perf_counter()
            with factory() as s, pdf.open("rb") as fh:
                doc_id = ingest_pdf(s, settings, fh, pdf.name, "application/pdf").document.document_id
            attempt_id = processor.process(doc_id)
            wall_ms = int((time.perf_counter() - t0) * 1000)
            with factory() as s:
                a = s.get(ExtractionAttempt, attempt_id)
                pages = a.pages
                text = " ".join((a.cleaned_text or "").split())
                raw = " ".join((a.raw_text or "").split())
                row = {
                    "filename": rel, "document_type": a.document_type, "pages": a.page_count,
                    "extraction_method": a.extraction_method, "characters": sum(p.character_count for p in pages),
                    "words": sum(p.word_count for p in pages),
                    "ocr_confidence": float(a.ocr_confidence) if a.ocr_confidence is not None else None,
                    "quality": a.quality, "status": a.status, "warnings": a.warnings or [],
                    "processing_ms": a.duration_ms, "ingest_plus_process_ms": wall_ms,
                    "preprocessing": [op for p in pages for op in p.preprocessing_operations],
                    "ocr_attempts": [att for p in pages for att in (p.ocr_attempts or [])],
                }
            if rel in gt:
                checks = key_values(gt[rel])
                missing = [k for k, forms in checks if not any(f in text or f in raw for f in forms)]
                row["coverage"] = {"checked": len(checks), "found": len(checks) - len(missing),
                                   "percent": round(100 * (len(checks) - len(missing)) / len(checks), 1),
                                   "missing": missing}
            rows.append(row)
            cov = row.get("coverage", {})
            print(f"{rel:<45} {row['document_type']:<8} {row['extraction_method']:<8} {row['quality']:<10} "
                  f"{row['status']:<24} conf={row['ocr_confidence'] or '-':<6} chars={row['characters']:<5} "
                  f"{row['processing_ms']:>5} ms  coverage {cov.get('found')}/{cov.get('checked')}")
        engine.dispose()

    ocr_rows = [r for r in rows if r["extraction_method"] in ("OCR", "MIXED")]
    summary = {
        "documents": len(rows),
        "completed": sum(r["status"] == "COMPLETED" for r in rows),
        "completed_with_warnings": sum(r["status"] == "COMPLETED_WITH_WARNINGS" for r in rows),
        "failed": sum(r["status"] == "FAILED" for r in rows),
        "digital": sum(r["document_type"] == "DIGITAL" for r in rows),
        "scanned": sum(r["document_type"] == "SCANNED" for r in rows),
        "mixed": sum(r["document_type"] == "MIXED" for r in rows),
        "avg_processing_ms_all": round(statistics.mean(r["processing_ms"] for r in rows), 1),
        "avg_processing_ms_digital": round(statistics.mean(r["processing_ms"] for r in rows
                                                           if r["extraction_method"] == "PDF_TEXT"), 1),
        "ocr_processing_ms": [r["processing_ms"] for r in ocr_rows],
        "text_coverage_found": sum(r["coverage"]["found"] for r in rows if "coverage" in r),
        "text_coverage_checked": sum(r["coverage"]["checked"] for r in rows if "coverage" in r),
        "ocr_engine": {k: ocr[k] for k in ("available", "version", "required_languages")},
        "limitations": sorted({f"{r['filename']}: missing {', '.join(r['coverage']['missing'])}"
                               for r in rows if r.get("coverage", {}).get("missing")}),
    }
    summary["text_coverage_percent"] = round(100 * summary["text_coverage_found"] / summary["text_coverage_checked"], 2)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "evaluation.json").write_text(json.dumps({"summary": summary, "documents": rows}, indent=2), encoding="utf-8")

    md = ["# Document extraction evaluation", "",
          "Measured by `scripts/evaluate_document_extraction.py` (real PyMuPDF + Tesseract; isolated DB).",
          "Coverage = important visible values found verbatim in the extracted text (not field-extraction accuracy).",
          "", "| File | Type | Method | Quality | Status | OCR conf | Chars | Words | ms | Coverage | Warnings |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        c = r.get("coverage", {})
        md.append(f"| {r['filename']} | {r['document_type']} | {r['extraction_method']} | {r['quality']} | {r['status']} "
                  f"| {r['ocr_confidence'] if r['ocr_confidence'] is not None else '-'} | {r['characters']} | {r['words']} "
                  f"| {r['processing_ms']} | {c.get('found')}/{c.get('checked')} | {', '.join(r['warnings']) or '-'} |")
    md += ["", "## Summary", "", "```json", json.dumps(summary, indent=2), "```", ""]
    (OUT / "evaluation.md").write_text("\n".join(md), encoding="utf-8")
    print("\nSUMMARY", json.dumps({k: v for k, v in summary.items() if k != "limitations"}, indent=1))
    print("LIMITATIONS:", summary["limitations"] or "none observed")
    print(f"Reports: {OUT.relative_to(PROJECT_ROOT)}/evaluation.json, evaluation.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
