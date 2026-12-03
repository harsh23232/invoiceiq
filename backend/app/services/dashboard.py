"""Phase 9 dashboard aggregates - computed from the database on every request (nothing cached, nothing
estimated). Every metric carries its definition and, for rates, its numerator and denominator.

Populations kept apart:
  processing runs      every attempt (uploads, retries, revalidations, analysis-only runs)
  decisions            business decisions recorded at runtime (document runs + structured submissions)
  runtime ledger rows  invoice_records with origin RUNTIME (one per decision)
  seed history         invoice_records with origin SEED_HISTORY (imported dataset, never re-decided)
No savings, ROI or trend projections are produced.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Decision, Document, InvoiceRecord, ProcessingRun, Review
from app.services.reviews import ACTIVE, category_for
from app.utils.timeutil import utcnow

APPROVING = ("APPROVE", "APPROVE_WITH_NOTE")
DUPLICATE_CODES = ("DUPLICATE_INVOICE", "SUSPECTED_DUPLICATE")


def _m(value, definition, numerator=None, denominator=None) -> dict:
    return {"value": value, "numerator": numerator, "denominator": denominator, "definition": definition}


def _money(d) -> str:
    return f"{(d or Decimal(0)):.2f}"


def summary(s: Session, consuming: tuple[str, ...]) -> dict:
    runs = list(s.execute(select(ProcessingRun.status, ProcessingRun.trigger, ProcessingRun.decide,
                                 ProcessingRun.duration_ms)))
    by_status = Counter(r.status for r in runs)
    by_trigger = Counter(r.trigger or "LEGACY" for r in runs)
    decided_durations = [r.duration_ms for r in runs if r.status == "COMPLETED" and r.decide is not False
                         and r.duration_ms is not None]
    decisions = list(s.scalars(select(Decision)))
    by_decision = Counter(d.decision for d in decisions)
    approvals = sum(by_decision[d] for d in APPROVING)
    runtime = list(s.scalars(select(InvoiceRecord).where(InvoiceRecord.origin == "RUNTIME")))
    keys = {(r.vendor_id, r.invoice_number_normalized) if r.vendor_id and r.invoice_number_normalized
            else ("row", r.invoice_id) for r in runtime}
    approved_rows = [r for r in runtime if r.status in consuming]
    pending = list(s.scalars(select(Review).where(Review.status.in_(ACTIVE))))
    dup = sum(1 for d in decisions if set(d.reason_codes or []) & set(DUPLICATE_CODES))
    seed = s.scalar(select(func.count()).select_from(InvoiceRecord).where(InvoiceRecord.origin == "SEED_HISTORY")) or 0
    return {
        "generated_at": utcnow(),
        "processing_submissions": _m(len(runs), "All processing runs (every attempt, including retries, "
                                                "revalidations and analysis-only runs)"),
        "runs_by_status": dict(by_status), "runs_by_trigger": dict(by_trigger),
        "retries": _m(by_trigger.get("RETRY", 0), "Runs created by POST /api/runs/{id}/retry"),
        "technical_failures": _m(by_status.get("FAILED", 0), "Runs that ended FAILED (technical, not a business decision)"),
        "interrupted_runs": _m(by_status.get("INTERRUPTED", 0), "Runs interrupted by a restart / abandonment"),
        "documents_uploaded": _m(s.scalar(select(func.count()).select_from(Document)) or 0, "Stored PDF documents"),
        "decisions_recorded": _m(len(decisions), "Business decisions recorded at runtime (document runs and "
                                                 "structured submissions)"),
        "decisions_by_type": {d: by_decision.get(d, 0) for d in ("APPROVE", "APPROVE_WITH_NOTE", "HOLD", "REJECT")},
        "unique_financial_invoices": _m(len(keys), "Distinct (vendor, normalised invoice number) among runtime ledger "
                                                   "rows; rows without a vendor or number count individually",
                                        denominator=len(runtime)),
        "runtime_ledger_rows": _m(len(runtime), "Ledger rows written by runtime decisions (one per decision)"),
        "seed_history_invoices": _m(seed, "Imported historical invoices (not processed by this system)"),
        "auto_approval_rate_percent": _m(round(100 * approvals / len(decisions), 2) if decisions else None,
                                         "APPROVE + APPROVE_WITH_NOTE decisions / all runtime decisions x 100 "
                                         "(technical failures excluded: they are not decisions)",
                                         numerator=approvals, denominator=len(decisions)),
        "pending_reviews": _m(len(pending), "Review cases with status OPEN or AWAITING_CORRECTION"),
        "average_processing_duration_ms": _m(round(sum(decided_durations) / len(decided_durations))
                                             if decided_durations else None,
                                             "Mean measured duration (queued run claimed -> decision committed) of "
                                             "COMPLETED decision runs", numerator=sum(decided_durations),
                                             denominator=len(decided_durations)),
        "approved_value_inr": _m(_money(sum((r.total_amount or 0 for r in approved_rows), Decimal(0))),
                                 "Sum of grand totals (incl. GST) of runtime ledger rows that consume authorisation "
                                 "(APPROVED / PAID)", denominator=len(approved_rows)),
        "approved_value_ex_gst_inr": _m(_money(sum((r.subtotal or 0 for r in approved_rows), Decimal(0))),
                                        "Same rows, taxable value (what PO authorisation consumed)"),
        "value_awaiting_review_inr": _m(_money(sum((r.grand_total or 0 for r in pending), Decimal(0))),
                                        "Sum of grand totals of invoices with an active review (missing totals "
                                        "count as 0)", denominator=len(pending)),
        "duplicate_detections": _m(dup, "Decisions containing DUPLICATE_INVOICE or SUSPECTED_DUPLICATE"),
    }


def decision_distribution(s: Session) -> dict:
    decisions = list(s.scalars(select(Decision)))
    return {"total": len(decisions),
            "by_decision": dict(Counter(d.decision for d in decisions)),
            "by_primary_reason": dict(Counter(d.primary_reason_code for d in decisions).most_common()),
            "by_source": dict(Counter(d.source for d in decisions)),
            "value_by_decision_inr": _value_by_decision(s),
            "definition": "Runtime decisions (one per persisted decision; seed history excluded)"}


def exceptions(s: Session) -> dict:
    held = list(s.scalars(select(Decision).where(Decision.decision.in_(("HOLD", "REJECT")))))
    codes = Counter(c for d in held for c in d.reason_codes or [])
    cats = Counter()
    for c, n in codes.items():
        cats[category_for(c)] += n
    open_by_cat = Counter(r.category for r in s.scalars(select(Review).where(Review.status.in_(ACTIVE))))
    return {"decisions_considered": len(held),
            "by_reason_code": dict(codes.most_common()),
            "by_category": dict(cats.most_common()),
            "open_reviews_by_category": dict(open_by_cat),
            "definition": "Every reason code on HOLD / REJECT decisions (a decision can carry several codes); "
                          "categories group codes as in app.services.reviews.CATEGORIES"}


def activity(s: Session, days: int) -> dict:
    today = utcnow().date()
    start = today - timedelta(days=days - 1)
    buckets = {start + timedelta(days=i): {"runs_created": 0, "runs_completed": 0, "runs_failed": 0,
                                           "runs_interrupted": 0, "APPROVE": 0, "APPROVE_WITH_NOTE": 0,
                                           "HOLD": 0, "REJECT": 0} for i in range(days)}
    for r in s.scalars(select(ProcessingRun).where(ProcessingRun.created_at >= start)):
        b = buckets.get(r.created_at.date())
        if b is not None:
            b["runs_created"] += 1
            key = {"COMPLETED": "runs_completed", "FAILED": "runs_failed", "INTERRUPTED": "runs_interrupted"}.get(r.status)
            if key:
                b[key] += 1
    for d in s.scalars(select(Decision).where(Decision.decided_at >= start)):
        b = buckets.get(d.decided_at.date())
        if b is not None:
            b[d.decision] += 1
    return {"days": days, "from": start, "to": today, "timezone": "UTC",
            "series": [{"date": d, **v} for d, v in sorted(buckets.items())],
            "definition": "Daily counts by run creation date (runs) and decision date (decisions); days without "
                          "activity are real zeros"}


def _value_by_decision(s: Session) -> dict:
    """Sum of grand totals of runtime ledger rows per decision (rows without a total are counted, not summed)."""
    out: dict[str, dict] = {}
    for r in s.scalars(select(InvoiceRecord).where(InvoiceRecord.origin == "RUNTIME")):
        key = r.decision or r.status
        e = out.setdefault(key, {"count": 0, "total_inr": Decimal(0), "without_total": 0})
        e["count"] += 1
        if r.total_amount is None:
            e["without_total"] += 1
        else:
            e["total_inr"] += r.total_amount
    return {k: {**v, "total_inr": _money(v["total_inr"])} for k, v in out.items()}
