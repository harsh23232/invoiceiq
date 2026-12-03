#!/usr/bin/env python3
"""Generalisation test: invoices in layouts the system was NOT built against (demo_inputs/unseen).

    python scripts/generate_demo_inputs.py                     # once, creates the inputs
    python scripts/evaluate_generalization.py                  # provider from config (auto)
    python scripts/evaluate_generalization.py --provider gemini

Each invoice runs through the full pipeline in its own throw-away database. The expected outcomes
(demo_inputs/expected_unseen.json) are read only here, after the run, to score it.
Writes reports/generalization/evaluation.json and evaluation.md.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

import _bootstrap  # noqa: F401

from app.config import PROJECT_ROOT, Settings
from app.database import create_db_engine, make_session_factory
from app.services.balances import BalanceService
from app.services.document_ingestion import ingest_pdf
from app.services.document_processor import DocumentProcessor
from app.services.policy import load_policy
from app.services.seed_import import initialize_database
from app.services.workflow import WorkflowOrchestrator
from app.utils.security import configure_logging

INPUTS = PROJECT_ROOT / "demo_inputs"
OUT = PROJECT_ROOT / "reports" / "generalization"
KEY_FIELDS = ("invoice_number", "invoice_date", "vendor_gstin", "po_reference", "subtotal", "grand_total")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["auto", "rules", "gemini", "openai"], default=None)
    args = ap.parse_args()
    expected_path = INPUTS / "expected_unseen.json"
    if not expected_path.is_file():
        print("Run scripts/generate_demo_inputs.py first")
        return 1
    expected = json.loads(expected_path.read_text(encoding="utf-8"))["invoices"]
    configure_logging("WARNING")
    rows = []
    for e in expected:
        with tempfile.TemporaryDirectory(prefix="invoiceiq-gen-") as tmp:
            kw = {"llm_provider": args.provider} if args.provider else {}
            st = Settings(database_path=Path(tmp) / "g.db", storage_dir=Path(tmp) / "storage", environment="test",
                          log_level="WARNING", **kw)
            policy = load_policy(st.policy_path)
            engine = create_db_engine(st.sqlalchemy_url)
            initialize_database(engine, st, policy)
            factory = make_session_factory(engine)
            wf = WorkflowOrchestrator(st, factory, policy, BalanceService(policy.consuming_statuses),
                                      DocumentProcessor(st, factory))
            path = INPUTS / "unseen" / e["file"]
            with factory() as s, path.open("rb") as fh:
                doc_id = ingest_pdf(s, st, fh, path.name, "application/pdf").document.document_id
            t0 = time.perf_counter()
            run_id = wf.analyze(doc_id, decide=True)
            ms = int((time.perf_counter() - t0) * 1000)
            with factory() as s:
                v = wf.run_view(s, run_id)
            engine.dispose()
        se = v["structured_extraction"] or {}
        fields = ((se.get("invoice") or {}).get("fields") or {})
        d = v["decision"] or {}
        row = {"file": e["file"], "why": e["why"], "run_status": v["status"], "provider": se.get("provider"),
               "extraction_method": v["extraction_method"], "duration_ms": ms,
               "fields": {k: (fields.get(k) or {}).get("value") for k in KEY_FIELDS},
               "parties": {k: (fields.get(k) or {}).get("value") for k in ("vendor_name", "buyer_name", "buyer_gstin")},
               "fields_found": sum(1 for k in KEY_FIELDS if (fields.get(k) or {}).get("value")),
               "line_items": len((se.get("invoice") or {}).get("line_items") or []),
               "vendor_id": (d.get("vendor") or {}).get("vendor_id"),
               "po_id": (d.get("purchase_order") or {}).get("po_id"),
               "decision": d.get("decision"), "reason_codes": d.get("reason_codes"),
               "expected_decision": e["expected_decision"], "expected_reason_codes": e["expected_reason_codes"],
               "error": v["error_message"]}
        row["grand_total_correct"] = row["fields"]["grand_total"] == e["grand_total"]
        row["vendor_correct"] = row["vendor_id"] == e["expected_vendor_id"]
        row["po_correct"] = row["po_id"] == e["expected_po_id"]
        row["decision_correct"] = row["decision"] == e["expected_decision"]
        row["codes_correct"] = set(row["reason_codes"] or []) == set(e["expected_reason_codes"])
        rows.append(row)
        print(f"{e['file']:<32} {row['provider']!s:<7} fields {row['fields_found']}/{len(KEY_FIELDS)} lines {row['line_items']} "
              f"vendor {'OK' if row['vendor_correct'] else 'XX'} PO {'OK' if row['po_correct'] else 'XX'} "
              f"{row['decision']!s:<18} {'OK' if row['decision_correct'] and row['codes_correct'] else 'XX'} {row['reason_codes']}")
    n = len(rows)
    summary = {"provider": rows[0]["provider"] if rows else None, "invoices": n,
               "is_ai": rows[0]["provider"] in ("gemini", "openai") if rows else False,
               "key_fields_found": f"{sum(r['fields_found'] for r in rows)}/{n * len(KEY_FIELDS)}",
               "vendor_accuracy": f"{sum(r['vendor_correct'] for r in rows)}/{n}",
               "po_accuracy": f"{sum(r['po_correct'] for r in rows)}/{n}",
               "decision_accuracy": f"{sum(r['decision_correct'] for r in rows)}/{n}",
               "reason_code_exact": f"{sum(r['codes_correct'] for r in rows)}/{n}",
               "technical_failures": [r["file"] for r in rows if r["run_status"] != "COMPLETED"],
               "note": "Layouts the extractor was never built against; expected outcomes are test inputs only."}
    OUT.mkdir(parents=True, exist_ok=True)
    if len(summary["technical_failures"]) == n:
        # every run failed technically (e.g. bad API key / model): keep the last good report on the dashboard
        (OUT / "evaluation_failed.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=2, default=str),
                                                    encoding="utf-8")
        print("\nALL RUNS FAILED TECHNICALLY - nothing scored. Details in", OUT / "evaluation_failed.json",
              "(the previous report was kept). Run: python scripts/check_llm.py")
        return 1
    (OUT / "evaluation.json").write_text(json.dumps({"summary": summary, "invoices": rows}, indent=2, default=str), encoding="utf-8")
    md = ["# Generalisation evaluation (unseen layouts)", "", f"Provider: **{summary['provider']}** (AI: {summary['is_ai']})", "",
          "| File | Key fields | Vendor | PO | Expected | Actual | Reason codes |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['file']} | {r['fields_found']}/{len(KEY_FIELDS)} | {r['vendor_id']} | {r['po_id']} | {r['expected_decision']} | "
                  f"{r['decision']} | {', '.join(r['reason_codes'] or [])} |")
    md += ["", "```json", json.dumps(summary, indent=2), "```", ""]
    (OUT / "evaluation.md").write_text("\n".join(md), encoding="utf-8")
    print("\nSUMMARY", json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
