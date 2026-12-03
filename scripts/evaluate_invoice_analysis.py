#!/usr/bin/env python3
"""Evaluate the integrated Phase 2-5 pipeline on every dataset PDF.

    python scripts/evaluate_invoice_analysis.py            # provider from config (auto)
    python scripts/evaluate_invoice_analysis.py --provider rules|gemini|openai

Throw-away seeded database + storage (demo DB untouched). Ground truth and expected outcomes
are read ONLY here, after the pipeline has run, to score it:
  * field-level structured-extraction accuracy   vs data/tests/ground_truth_extraction.json
  * vendor matching accuracy                      vs expected_vendor_id
  * PO matching accuracy                          vs expected_po_id + expected_candidate_po_ids
  * Phase 4/5 reason codes                        vs expected_reason_codes restricted to Phase 4/5 codes
Writes reports/invoice_analysis/evaluation.json and evaluation.md.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

import _bootstrap  # noqa: F401

from sqlalchemy import select

from app.config import PROJECT_ROOT, Settings
from app.models import ExtractedInvoice
from app.database import create_db_engine, make_session_factory
from app.services.balances import BalanceService
from app.services.document_ingestion import ingest_pdf
from app.services.document_processor import DocumentProcessor
from app.services.invoice_analysis import InvoiceAnalyzer
from app.services.policy import load_policy
from app.services.seed_import import initialize_database
from app.utils.security import configure_logging

DATA = PROJECT_ROOT / "data"
OUT = PROJECT_ROOT / "reports" / "invoice_analysis"
PHASE45 = {"UNKNOWN_VENDOR", "VENDOR_BLOCKED", "INVALID_GSTIN", "VENDOR_IDENTITY_CONFLICT", "MISSING_VENDOR_IDENTITY",
           "PO_NOT_FOUND", "PO_VENDOR_MISMATCH", "PO_CLOSED", "PO_CANCELLED", "PO_ON_HOLD", "MISSING_PO_REFERENCE",
           "AMBIGUOUS_PO_MATCH", "BUNDLED_SCOPE_MATCH", "BUNDLED_SCOPE_UNVERIFIED", "LINE_NOT_ON_PO",
           "CURRENCY_MISMATCH"}


def c(s):
    return " ".join((s or "").split()).lower() or None


def field_pairs(inv: dict, g: dict) -> dict:
    f = {k: v.get("value") for k, v in inv["fields"].items()}
    pairs = {"invoice_number": (f["invoice_number"], g["invoice_number_raw"]),
             "invoice_date": (f["invoice_date"], g["invoice_date"]), "due_date": (f["due_date"], g["due_date"]),
             "vendor_name": (c(f["vendor_name"]), c(g["vendor_name_raw"])), "vendor_gstin": (f["vendor_gstin"], g["gstin"]),
             "buyer_gstin": (f["buyer_gstin"], g["buyer_gstin"]), "po_reference": (f["po_reference"], g["po_reference_raw"]),
             "currency": (f["currency"], g["currency"]), "bank_name": (c(f["bank_name"]), c(g["bank_name"])),
             "bank_account_number": (f["bank_account_number"], g["bank_account_number"]),
             "bank_ifsc": (f["bank_ifsc"], g["bank_ifsc"]), "subtotal": (f["subtotal"], g["subtotal"]),
             "tax_total": (f["tax_total"], g["tax_amount"]), "grand_total": (f["grand_total"], g["grand_total"]),
             "tax_inclusive": (inv["tax_inclusive"], g["tax_inclusive"]),
             "line_item_count": (len(inv["line_items"]), len(g["line_items"]))}
    for i, b in enumerate(g["line_items"]):
        a = inv["line_items"][i] if i < len(inv["line_items"]) else {}
        pairs.update({f"line.description#{i + 1}": (c(a.get("description")), c(b["description"])),
                      f"line.quantity#{i + 1}": (a.get("quantity"), b["quantity"]),
                      f"line.unit_price#{i + 1}": (a.get("unit_price"), b["unit_price"]),
                      f"line.amount#{i + 1}": (a.get("amount"), b["amount"])})
    return pairs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["auto", "rules", "gemini", "openai"], default=None)
    args = ap.parse_args()
    gt = {d["extraction"]["filename"]: d["extraction"]
          for d in json.loads((DATA / "tests" / "ground_truth_extraction.json").read_text(encoding="utf-8"))["documents"]}
    with (DATA / "tests" / "expected_outcomes.csv").open(newline="", encoding="utf-8") as fh:
        expected = {r["filename"]: r for r in csv.DictReader(fh)}

    rows, field_total, field_ok, misses = [], Counter(), Counter(), []
    with tempfile.TemporaryDirectory(prefix="invoiceiq-analysis-") as tmp:
        kw = {"llm_provider": args.provider} if args.provider else {}
        st = Settings(database_path=Path(tmp) / "a.db", storage_dir=Path(tmp) / "storage", environment="test",
                      log_level="WARNING", **kw)
        configure_logging(st.log_level)
        policy = load_policy(st.policy_path)
        engine = create_db_engine(st.sqlalchemy_url)
        initialize_database(engine, st, policy)
        factory = make_session_factory(engine)
        proc = DocumentProcessor(st, factory)
        analyzer = InvoiceAnalyzer(st, factory, policy, BalanceService(policy.consuming_statuses), proc)
        for pdf in sorted((DATA / "invoices").rglob("*.pdf")):
            rel = pdf.relative_to(DATA / "invoices").as_posix()
            with factory() as s, pdf.open("rb") as fh:
                doc_id = ingest_pdf(s, st, fh, pdf.name, "application/pdf").document.document_id
            run_id = analyzer.analyze(doc_id)
            with factory() as s:
                view = analyzer.run_view(s, run_id)
                # score the stored extraction: the API view masks bank account numbers by design
                ei = s.scalars(select(ExtractedInvoice).where(ExtractedInvoice.run_id == run_id)).first()
                if view["structured_extraction"] and ei is not None:
                    view["structured_extraction"]["invoice"] = ei.structured_payload
            se, vv, pm = view["structured_extraction"], view["vendor_verification"], view["po_matching"]
            row = {"filename": rel, "run_status": view["status"], "provider": se and se["provider"],
                   "model": se and se["model"], "extraction_status": se and se["status"],
                   "extraction_ms": se and se["duration_ms"], "uncertain_fields": se and se["uncertain_fields"]}
            if se and se["invoice"] and rel in gt:
                pairs = field_pairs(se["invoice"], gt[rel])
                wrong = {k: {"got": a, "expected": b} for k, (a, b) in pairs.items() if a != b}
                for k in pairs:
                    key = k.split("#")[0]
                    field_total[key] += 1
                    field_ok[key] += k not in wrong
                row["fields_correct"] = f"{len(pairs) - len(wrong)}/{len(pairs)}"
                row["field_errors"] = wrong
                misses += [f"{rel}: {k} got {v['got']!r} expected {v['expected']!r}" for k, v in wrong.items()]
            if vv is not None:
                row.update(vendor_id=vv["vendor_id"], identity_status=vv["identity_status"],
                           vendor_match_method=vv["match_method"], vendor_codes=vv["reason_codes"])
            if pm is not None:
                row.update(po_status=pm["status"], po_id=pm["po_id"], candidate_po_ids=pm["candidate_po_ids"],
                           matching_mode=pm["matching_mode"], po_codes=pm["reason_codes"])
            if rel in expected and vv is not None and pm is not None:
                e = expected[rel]
                row["vendor_correct"] = (vv["vendor_id"] or "") == e["expected_vendor_id"]
                row["po_correct"] = ((pm["po_id"] or "") == e["expected_po_id"]
                                     and ";".join(pm["candidate_po_ids"]) == e["expected_candidate_po_ids"])
                got = set(vv["reason_codes"] + pm["reason_codes"]) & PHASE45
                exp = set(e["expected_reason_codes"].split(";")) & PHASE45
                row["phase45_codes_correct"] = got == exp
                if got != exp:
                    row["phase45_codes"] = {"got": sorted(got), "expected": sorted(exp)}
            rows.append(row)
            print(f"{rel:<44} {row['run_status']:<9} {row.get('provider')!s:<7} fields {row.get('fields_correct', '-'):>6}  "
                  f"vendor {row.get('vendor_id') or '-':<5} {'OK' if row.get('vendor_correct', True) else 'XX'}  "
                  f"PO {row.get('po_id') or '-':<8} cand {','.join(row.get('candidate_po_ids') or []) or '-':<16} "
                  f"{row.get('matching_mode', '-'):<13} {'OK' if row.get('po_correct', True) else 'XX'}")
        engine.dispose()

    scored = [r for r in rows if "vendor_correct" in r]
    summary = {
        "provider": rows[0]["provider"] if rows else None, "model": rows[0]["model"] if rows else None,
        "is_ai": rows[0]["provider"] in ("gemini", "openai") if rows else False,
        "documents": len(rows), "pipeline_completed": sum(r["run_status"] == "COMPLETED" for r in rows),
        "technical_failures": [r["filename"] for r in rows if r["run_status"] != "COMPLETED"],
        "field_accuracy_overall": f"{sum(field_ok.values())}/{sum(field_total.values())} "
                                  f"({100 * sum(field_ok.values()) / max(1, sum(field_total.values())):.1f}%)",
        "field_accuracy_by_field": {k: f"{field_ok[k]}/{field_total[k]}" for k in sorted(field_total)},
        "vendor_accuracy": f"{sum(r['vendor_correct'] for r in scored)}/{len(scored)}",
        "po_accuracy": f"{sum(r['po_correct'] for r in scored)}/{len(scored)}",
        "phase45_reason_code_accuracy": f"{sum(r['phase45_codes_correct'] for r in scored)}/{len(scored)}",
        "field_errors": misses,
        "incorrect_vendor_matches": [r["filename"] for r in scored if not r["vendor_correct"]],
        "incorrect_po_matches": [r["filename"] for r in scored if not r["po_correct"]],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    if summary["pipeline_completed"] == 0:
        # every run failed technically (e.g. bad API key / model): keep the last good report on the dashboard
        (OUT / "evaluation_failed.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=2, default=str),
                                                    encoding="utf-8")
        print("\nALL RUNS FAILED TECHNICALLY - nothing scored. Details in", OUT / "evaluation_failed.json",
              "(the previous report was kept). Run: python scripts/check_llm.py")
        return 1
    (OUT / "evaluation.json").write_text(json.dumps({"summary": summary, "documents": rows}, indent=2, default=str),
                                         encoding="utf-8")
    md = ["# Invoice analysis evaluation (Phases 3-5)", "",
          f"Provider: **{summary['provider']}** ({summary['model']}) - AI: {summary['is_ai']}", "",
          "| File | Run | Fields correct | Vendor | Identity | PO | Candidates | Mode | Vendor OK | PO OK |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['filename']} | {r['run_status']} | {r.get('fields_correct', '-')} | {r.get('vendor_id') or '-'} "
                  f"| {r.get('identity_status', '-')} | {r.get('po_id') or '-'} | {', '.join(r.get('candidate_po_ids') or []) or '-'} "
                  f"| {r.get('matching_mode', '-')} | {r.get('vendor_correct', 'n/a')} | {r.get('po_correct', 'n/a')} |")
    md += ["", "## Summary", "", "```json", json.dumps(summary, indent=2), "```", ""]
    (OUT / "evaluation.md").write_text("\n".join(md), encoding="utf-8")
    print("\nSUMMARY", json.dumps({k: v for k, v in summary.items() if k != "field_accuracy_by_field"}, indent=1))
    print(f"Reports: {OUT.relative_to(PROJECT_ROOT)}/evaluation.json, evaluation.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
