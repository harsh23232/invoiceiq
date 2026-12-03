#!/usr/bin/env python3
"""Evaluate Phases 6-8 (financial validation, duplicates, cumulative billing, decisions).

    python scripts/evaluate_decisions.py                    # extraction provider from config (auto)
    python scripts/evaluate_decisions.py --provider rules|gemini|openai

Every scenario runs in its own throw-away seeded database (the demo DB is never touched):
  1. invoices   - each dataset PDF end to end (text/OCR -> extraction -> ... -> decision -> persistence)
                  vs data/tests/expected_outcomes.csv: decision, reason codes, primary code, metrics,
                  PO balance before / after, ledger insert
  2. fixtures   - the 30 isolated rule fixtures (structured input) vs validation_fixtures.json
  3. sequences  - the stateful sequences vs test_sequences.json (state checked after each step)
Expected values are read ONLY here, after the pipeline has produced its result.
Writes reports/decisions/evaluation.json and evaluation.md.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import tempfile
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

import _bootstrap  # noqa: F401
from sqlalchemy.orm import Session

from app.config import PROJECT_ROOT, Settings
from app.database import create_db_engine, make_session_factory
from app.models import InvoiceRecord, InvoiceRecordLine, PurchaseOrder, PurchaseOrderLine
from app.services.balances import BalanceService
from app.services.document_ingestion import ingest_pdf
from app.services.document_processor import DocumentProcessor
from app.services.invoice_analysis import InvoiceAnalyzer
from app.services.policy import load_policy
from app.services.seed_import import initialize_database
from app.utils.invoice_numbers import normalize_invoice_number
from app.utils.security import configure_logging

DATA = PROJECT_ROOT / "data"
OUT = PROJECT_ROOT / "reports" / "decisions"
METRICS = {"expected_quantity_variance_percent": "quantity_variance_percent",
           "expected_unit_price_variance_percent": "unit_price_variance_percent",
           "expected_amount_variance_percent": "amount_variance_percent",
           "expected_authorization_overrun_percent": "authorization_overrun_percent",
           "expected_balance_before": "balance_before", "expected_balance_after": "balance_after"}


class Env:
    """One fresh seeded database + analyzer."""

    def __init__(self, tmp: Path, provider: str | None):
        kw = {"llm_provider": provider} if provider else {}
        self.st = Settings(_env_file=None if provider == "rules" else Settings.model_config["env_file"],
                           database_path=tmp / "d.db", storage_dir=tmp / "storage", environment="test",
                           log_level="WARNING", **kw)
        self.policy = load_policy(self.st.policy_path)
        self.engine = create_db_engine(self.st.sqlalchemy_url)
        initialize_database(self.engine, self.st, self.policy)
        self.factory = make_session_factory(self.engine)
        self.balances = BalanceService(self.policy.consuming_statuses)
        self.analyzer = InvoiceAnalyzer(self.st, self.factory, self.policy, self.balances,
                                        DocumentProcessor(self.st, self.factory))

    def close(self):
        self.engine.dispose()

    def pdf(self, rel: str) -> dict:
        path = DATA / "invoices" / rel
        with self.factory() as s, path.open("rb") as fh:
            doc_id = ingest_pdf(s, self.st, fh, path.name, "application/pdf").document.document_id
        run_id = self.analyzer.analyze(doc_id, decide=True)
        with self.factory() as s:
            return self.analyzer.run_view(s, run_id)

    def structured(self, record: dict) -> dict:
        out, _ = self.analyzer.recorder.process_structured(self.factory, record, persist=True)
        return out.model_dump(mode="json")

    def po(self, po_id: str) -> dict:
        with Session(self.engine) as s:
            po = s.get(PurchaseOrder, po_id)
            bal = self.balances.po_balance(s, po)
            lines = self.balances.line_balances(s, po)
            return {"po_status": po.po_status, "committed": f"{bal.committed_amount:.2f}",
                    "available": f"{bal.available_balance:.2f}",
                    "lines": {k: format(v.committed_quantity.normalize(), "f") for k, v in lines.items()}}

    def ledger_rows(self) -> int:
        with Session(self.engine) as s:
            return s.query(InvoiceRecord).count()

    def overlay(self, rows: list[dict]):
        with Session(self.engine) as s:
            for r in rows:
                rec = InvoiceRecord(invoice_id=r["invoice_id"], origin="SEED_HISTORY",
                                    invoice_number_raw=r["invoice_number_raw"],
                                    invoice_number_normalized=normalize_invoice_number(r["invoice_number_raw"]),
                                    vendor_id=r["vendor_id"], po_id=r["po_id"],
                                    invoice_date=date.fromisoformat(r["invoice_date"]), currency="INR",
                                    subtotal=Decimal(0), tax_amount=Decimal(0), total_amount=Decimal(0),
                                    status=r["status"])
                for n, (lid, qty, price) in enumerate(r["lines"], 1):
                    pl = s.get(PurchaseOrderLine, lid)
                    sub = Decimal(qty) * Decimal(price)
                    tax = (sub * pl.tax_rate / 100).quantize(Decimal("0.01"))
                    rec.lines.append(InvoiceRecordLine(invoice_line_id=f"{r['invoice_id']}-{n}", po_line_id=lid,
                                                       description=pl.description, billed_quantity=Decimal(qty),
                                                       unit_price=Decimal(price), subtotal=sub, tax_amount=tax,
                                                       total_amount=sub + tax))
                    rec.subtotal += sub
                    rec.tax_amount += tax
                rec.total_amount = rec.subtotal + rec.tax_amount
                s.add(rec)
            s.commit()


def same(a, b) -> bool:
    try:
        return Decimal(a) == Decimal(b)
    except Exception:  # noqa: BLE001
        return a == b


def eval_invoices(provider) -> list[dict]:
    with (DATA / "tests" / "expected_outcomes.csv").open(newline="", encoding="utf-8") as fh:
        expected = list(csv.DictReader(fh))
    rows = []
    for e in expected:
        with tempfile.TemporaryDirectory(prefix="invoiceiq-dec-") as tmp:
            env = Env(Path(tmp), provider)
            po_id = e["expected_po_id"] or None
            before = env.po(po_id) if po_id else None
            view = env.pdf(e["filename"])
            after = env.po(po_id) if po_id else None
            env.close()
        d = view["decision"]
        row = {"filename": e["filename"], "run_status": view["status"], "outcome_type": view["outcome_type"],
               "provider": (view["structured_extraction"] or {}).get("provider")}
        if d is None:
            row.update(decision=None, error=view["error_message"], decision_correct=False, codes_correct=False,
                       primary_correct=False)
            rows.append(row)
            continue
        exp_codes = set(e["expected_reason_codes"].split(";"))
        metric_mismatch = {k: {"got": d["metrics"].get(v), "expected": e[k]} for k, v in METRICS.items()
                           if e[k] and not same(d["metrics"].get(v), e[k])}
        row.update(decision=d["decision"], expected_decision=e["expected_decision"],
                   reason_codes=d["reason_codes"], expected_reason_codes=sorted(exp_codes),
                   primary=d["primary_reason_code"], expected_primary=e["expected_primary_reason_code"],
                   decision_correct=d["decision"] == e["expected_decision"],
                   codes_correct=set(d["reason_codes"]) == exp_codes,
                   primary_correct=d["primary_reason_code"] == e["expected_primary_reason_code"],
                   failed_rules=d["failed_rules"], not_evaluated_rules=d["not_evaluated_rules"],
                   vendor_id=d["vendor"]["vendor_id"], po_id=d["purchase_order"]["po_id"],
                   candidate_po_ids=d["purchase_order"]["candidate_po_ids"],
                   matching_mode=d["purchase_order"]["matching_mode"],
                   metrics={v: d["metrics"].get(v) for v in METRICS.values()}, metric_mismatches=metric_mismatch,
                   po_before=before, po_after=after, ledger_invoice_id=d["ledger_invoice_id"],
                   expected_commitment_update=e["expected_commitment_update"],
                   next_action=d["next_action"])
        rows.append(row)
        print(f"{e['filename']:<24} {d['decision']:<18} {'OK' if row['decision_correct'] else 'XX'} "
              f"codes {'OK' if row['codes_correct'] else 'XX'} primary {'OK' if row['primary_correct'] else 'XX'} "
              f"metrics {'OK' if not metric_mismatch else metric_mismatch}  "
              f"PO {po_id or '-'} {before and before['committed']} -> {after and after['committed']} "
              f"({before and before['po_status']} -> {after and after['po_status']})")
    return rows


def eval_fixtures(provider) -> list[dict]:
    fixtures = json.loads((DATA / "tests" / "validation_fixtures.json").read_text(encoding="utf-8"))["fixtures"]
    keys = {"amount_tolerance_inr": "amount_tolerance_inr", "cumulative_after": "cumulative_after",
            "cumulative_cap": "cumulative_cap"}
    rows = []
    for fx in fixtures:
        with tempfile.TemporaryDirectory(prefix="invoiceiq-fx-") as tmp:
            env = Env(Path(tmp), "rules")
            env.overlay(fx["initial_state"]["overlays"].get("invoice_history", []))
            out = env.structured(fx["input"])
            state_ok = all(env.po(p)["committed"] == c["amount_already_billed"][1] and
                           env.po(p)["po_status"] == c["po_status"][1] for p, c in fx["expected_state_changes"]["po"].items())
            env.close()
        mm = {k: {"got": out["metrics"].get(keys.get(k, k)), "expected": v} for k, v in fx["expected_metrics"].items()
              if not same(out["metrics"].get(keys.get(k, k)), v)}
        r = {"fixture_id": fx["fixture_id"], "name": fx["name"], "decision": out["decision"],
             "expected_decision": fx["expected_decision"], "reason_codes": out["reason_codes"],
             "expected_reason_codes": fx["expected_reason_codes"],
             "correct": out["decision"] == fx["expected_decision"]
             and set(out["reason_codes"]) == set(fx["expected_reason_codes"])
             and out["primary_reason_code"] == fx["expected_primary_reason_code"],
             "metric_mismatches": mm, "state_changes_correct": state_ok}
        rows.append(r)
        print(f"{fx['fixture_id']} {out['decision']:<18} {'OK' if r['correct'] else 'XX'} metrics "
              f"{'OK' if not mm else mm} state {'OK' if state_ok else 'XX'}  {fx['name']}")
    return rows


def eval_sequences(provider) -> list[dict]:
    seqs = json.loads((DATA / "tests" / "test_sequences.json").read_text(encoding="utf-8"))["sequences"]
    rows = []
    for seq in seqs:
        with tempfile.TemporaryDirectory(prefix="invoiceiq-seq-") as tmp:
            env = Env(Path(tmp), provider)
            for st in seq["steps"]:
                inp = st["input"]
                d = env.pdf(inp["file"])["decision"] if "file" in inp else env.structured(inp["inline"])
                states = {p: env.po(p) for p in st["expected_state"]}
                state_ok = all(states[p]["committed"] == w["amount_already_billed"] and
                               states[p]["available"] == w["available_balance"] and
                               states[p]["po_status"] == w["po_status"] and
                               all(Decimal(states[p]["lines"][lid]) == Decimal(q) for lid, q in w["line_billed_qty"].items())
                               for p, w in st["expected_state"].items())
                r = {"sequence": seq["sequence_id"], "step": st["step"],
                     "input": inp.get("file") or inp["inline"].get("invoice_number_raw"),
                     "decision": d and d["decision"], "expected_decision": st["expected_decision"],
                     "reason_codes": d and d["reason_codes"], "expected_reason_codes": st["expected_reason_codes"],
                     "correct": bool(d) and d["decision"] == st["expected_decision"]
                     and set(d["reason_codes"]) == set(st["expected_reason_codes"]),
                     "ledger_rows": env.ledger_rows(), "expected_ledger_rows": st["history_rows_after"],
                     "state": states, "state_correct": state_ok}
                rows.append(r)
                print(f"{seq['sequence_id']} step {st['step']} {r['input']:<40} {r['decision']:<18} "
                      f"{'OK' if r['correct'] else 'XX'} rows {r['ledger_rows']}/{r['expected_ledger_rows']} "
                      f"state {'OK' if state_ok else 'XX'}")
            env.close()
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["auto", "rules", "gemini", "openai"], default=None)
    args = ap.parse_args()
    configure_logging("WARNING")
    print("== Invoices (end to end) ==")
    inv = eval_invoices(args.provider)
    print("\n== Validation fixtures (structured input) ==")
    fx = eval_fixtures(args.provider)
    print("\n== Stateful sequences ==")
    seq = eval_sequences(args.provider)

    code_hits, code_exp, code_got = Counter(), Counter(), Counter()
    for r in inv:
        if r.get("decision") is None:
            continue
        for c in r["expected_reason_codes"]:
            code_exp[c] += 1
            code_hits[c] += c in r["reason_codes"]
        for c in r["reason_codes"]:
            code_got[c] += 1
    n = len(inv)
    summary = {
        "extraction_provider": inv[0].get("provider") if inv else None,
        "is_ai": (inv[0].get("provider") in ("gemini", "openai")) if inv else False,
        "invoices": n,
        "technical_failures": [r["filename"] for r in inv if r.get("decision") is None],
        "decision_accuracy": f"{sum(r['decision_correct'] for r in inv)}/{n}",
        "reason_code_set_exact": f"{sum(r['codes_correct'] for r in inv)}/{n}",
        "primary_reason_accuracy": f"{sum(r['primary_correct'] for r in inv)}/{n}",
        "reason_code_recall": f"{sum(code_hits.values())}/{sum(code_exp.values())}",
        "reason_code_precision": f"{sum(code_hits.values())}/{sum(code_got.values())}",
        "invoices_with_metric_mismatch": [r["filename"] for r in inv if r.get("metric_mismatches")],
        "fixtures_correct": f"{sum(r['correct'] for r in fx)}/{len(fx)}",
        "fixture_state_changes_correct": f"{sum(r['state_changes_correct'] for r in fx)}/{len(fx)}",
        "fixtures_with_metric_mismatch": [r["fixture_id"] for r in fx if r["metric_mismatches"]],
        "sequence_steps_correct": f"{sum(r['correct'] for r in seq)}/{len(seq)}",
        "sequence_states_correct": f"{sum(r['state_correct'] for r in seq)}/{len(seq)}",
        "sequence_ledger_counts_correct": f"{sum(r['ledger_rows'] == r['expected_ledger_rows'] for r in seq)}/{len(seq)}",
        "unexpected_results": [r["filename"] for r in inv if not (r["decision_correct"] and r["codes_correct"])]
        + [r["fixture_id"] for r in fx if not r["correct"]]
        + [f"{r['sequence']}#{r['step']}" for r in seq if not r["correct"]],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "evaluation.json").write_text(json.dumps({"summary": summary, "invoices": inv, "fixtures": fx,
                                                    "sequences": seq}, indent=2, default=str), encoding="utf-8")
    md = ["# Decision evaluation (Phases 6-8)", "",
          f"Extraction provider: **{summary['extraction_provider']}** (AI: {summary['is_ai']}). "
          "Each scenario ran in a fresh seeded database.", "",
          "## Invoices (end to end)", "",
          "| File | Expected | Actual | Codes | Primary | Reason codes | PO | Committed before -> after | Status before -> after |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in inv:
        b, a = r.get("po_before"), r.get("po_after")
        md.append(f"| {r['filename']} | {r.get('expected_decision')} | {r.get('decision')} | "
                  f"{'OK' if r['codes_correct'] else 'XX'} | {r.get('primary')} | {', '.join(r.get('reason_codes') or [])} | "
                  f"{r.get('po_id') or ', '.join(r.get('candidate_po_ids') or []) or '-'} | "
                  f"{b['committed'] + ' -> ' + a['committed'] if b else '-'} | "
                  f"{b['po_status'] + ' -> ' + a['po_status'] if b else '-'} |")
    md += ["", "## Fixtures", "", "| Fixture | Name | Expected | Actual | Correct | Metrics | State |", "|---|---|---|---|---|---|---|"]
    for r in fx:
        md.append(f"| {r['fixture_id']} | {r['name']} | {r['expected_decision']} | {r['decision']} | {r['correct']} | "
                  f"{'OK' if not r['metric_mismatches'] else r['metric_mismatches']} | {r['state_changes_correct']} |")
    md += ["", "## Sequences", "", "| Seq | Step | Input | Expected | Actual | Correct | Ledger rows | State |",
           "|---|---|---|---|---|---|---|---|"]
    for r in seq:
        md.append(f"| {r['sequence']} | {r['step']} | {r['input']} | {r['expected_decision']} | {r['decision']} | "
                  f"{r['correct']} | {r['ledger_rows']}/{r['expected_ledger_rows']} | {r['state_correct']} |")
    md += ["", "## Summary", "", "```json", json.dumps(summary, indent=2), "```", ""]
    (OUT / "evaluation.md").write_text("\n".join(md), encoding="utf-8")
    print("\nSUMMARY", json.dumps(summary, indent=1))
    print(f"Reports: {OUT.relative_to(PROJECT_ROOT)}/evaluation.json, evaluation.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
