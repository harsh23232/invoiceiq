"""Phase 9: end-to-end workflow orchestration with persisted, real-time stage events.

The orchestrator only SEQUENCES existing services; it contains no business rules:
   1 INGESTION              document_ingestion (done at upload; facts re-stated with the stored hash)
   2 TEXT_EXTRACTION        document_processor (digital text layer / OCR)
   3 STRUCTURED_EXTRACTION  structured_extraction (LLM or rules) + normalisation
   4 FIELD_VALIDATION       decision_engine.field_rules (mandatory fields, extraction confidence)
   5 VENDOR_VERIFICATION    vendor_verification
   6 PO_MATCHING            po_matching
   7 FINANCIAL_VALIDATION   decision_engine -> financial_validation      } evaluated once outside the lock,
   8 DUPLICATE_DETECTION    decision_engine -> duplicate_detection       } each stage timed and reported
   9 CUMULATIVE_BILLING     decision_engine -> cumulative_billing        } through the engine's stage hook;
  10 POLICY_CHECKS          decision_engine (vendor, bank, PO, limits)   } the DECISION stage result is
  11 DECISION               decision_engine (priority, explanation)      } PROVISIONAL
  12 PERSISTENCE            decision_recorder inside write_transaction: everything is re-evaluated under the
                            database write lock, then ledger / commitments / review / run status are written
                            atomically. The final decision is only published after COMMIT.

Run status (QUEUED / RUNNING / COMPLETED / FAILED / INTERRUPTED) is technical; the business decision is
separate (a REJECTed invoice is a COMPLETED run). Every event is a stage_events row with a per-run
sequence number; SSE and polling both read that table, so nothing is simulated or timer-driven.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database import write_transaction
from app.models import (AuditEvent, Decision, Document, ExtractedInvoice, ExtractedLineItem, ExtractionAttempt,
                        ProcessingRun, StageEvent, ValidationResult)
from app.schemas.invoice import FieldResult, StructuredInvoice
from app.services.balances import BalanceService
from app.services.decision_recorder import DecisionRecorder
from app.services.document_processor import DocumentProcessor, ExtractionConflictError
from app.services.po_matching import POMatcher
from app.services.policy import LoadedPolicy
from app.services.structured_extraction import StructuredExtractor
from app.services.vendor_verification import VendorVerificationResult, verify_vendor
from app.utils.file_utils import new_id
from app.utils.security import mask_account
from app.utils.timeutil import utcnow

log = logging.getLogger(__name__)

STAGE_CATALOG = [
    ("INGESTION", "Document received", "File type, size and PDF structure validated; SHA-256 fingerprint stored"),
    ("TEXT_EXTRACTION", "Reading the document", "Each page classified; digital text layer read or OCR applied"),
    ("STRUCTURED_EXTRACTION", "Extracting invoice data", "Fields and line items extracted and normalised"),
    ("FIELD_VALIDATION", "Checking required fields", "Mandatory fields present and critical values confirmed"),
    ("VENDOR_VERIFICATION", "Verifying the vendor", "GSTIN and name checked against the vendor master"),
    ("PO_MATCHING", "Matching the purchase order", "PO found or suggested; invoice lines matched to PO lines"),
    ("FINANCIAL_VALIDATION", "Checking amounts and GST", "Arithmetic, GST and price / amount tolerances"),
    ("DUPLICATE_DETECTION", "Checking for duplicates", "Document fingerprint and vendor invoice number"),
    ("CUMULATIVE_BILLING", "Checking PO authorisation", "Partial billing and cumulative amount / quantity limits"),
    ("POLICY_CHECKS", "Bank and policy checks", "Vendor status, bank details, PO status, approval limit"),
    ("DECISION", "Making the decision", "Deterministic policy decision with explanation (provisional)"),
    ("PERSISTENCE", "Recording the outcome", "Final re-check under lock; ledger, commitments and audit written"),
]
RUN_STAGE = "RUN"
DISPLAY = {sid: name for sid, name, _ in STAGE_CATALOG} | {RUN_STAGE: "Processing run"}
STAGE_IDS = [sid for sid, _, _ in STAGE_CATALOG]
ANALYSIS_STAGE_IDS = STAGE_IDS[:6]
TERMINAL_RUN_STATUSES = ("COMPLETED", "FAILED", "INTERRUPTED")
PASSING = ("PASS", "APPROVE", "APPROVE_WITH_NOTE")


class AnalysisNotFoundError(LookupError):
    pass


class AnalysisConflictError(RuntimeError):
    pass


class RetryNotAllowedError(RuntimeError):
    pass


class TechnicalFailure(Exception):
    """An expected technical failure with a user-safe message (never a business decision)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class RunHandle:
    run_id: str
    created: bool          # False = an existing run was returned (idempotency key replay)


@dataclass
class StageReport:
    summary: str = ""
    results: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def _dec(v):
    return Decimal(v) if v not in (None, "") else None


def _rules_brief(rules) -> list[dict]:
    return [{"rule_id": r.rule_id, "name": r.name, "status": r.status, "reason_code": r.reason_code,
             "message": r.message} for r in rules]


def _safe_error(exc: BaseException) -> tuple[str, str]:
    """User-safe error code + message. Raw exception text goes to the server log only."""
    if isinstance(exc, TechnicalFailure):
        return exc.code, exc.message
    if isinstance(exc, SQLAlchemyError):
        return "DATABASE_ERROR", "A database error occurred while processing; nothing was committed for this run."
    return "INTERNAL_ERROR", "An unexpected processing error occurred; nothing was committed for this run."


def mask_invoice_payload(payload: dict | None) -> dict | None:
    """Mask the invoice's bank account number in API output (raw, value and evidence)."""
    if not payload:
        return payload
    import copy
    out = copy.deepcopy(payload)
    f = (out.get("fields") or {}).get("bank_account_number")
    if f:
        for k in ("raw", "value"):
            f[k] = mask_account(f.get(k)) if f.get(k) else f.get(k)
        f["evidence"] = "(masked)" if f.get("evidence") else None
    return out


# ============================================================================ events
class EventWriter:
    """Appends stage events. Each event is its own short transaction, so it is visible to SSE / polling
    clients immediately; (run_id, sequence) is unique, so an event can never be written twice."""

    def __init__(self, factory: sessionmaker[Session]):
        self.factory = factory

    @staticmethod
    def add(s: Session, run_id: str, stage: str, status: str, summary: str, *, results: dict | None = None,
            evidence: list | None = None, warnings: list | None = None, errors: list | None = None,
            duration_ms: int | None = None) -> int:
        """Append inside the caller's transaction (used to commit terminal events atomically with the run's
        final status, so a client that sees a terminal status always finds the terminal event)."""
        s.flush()
        seq = (s.scalar(select(func.max(StageEvent.sequence)).where(StageEvent.run_id == run_id)) or 0) + 1
        s.add(StageEvent(run_id=run_id, stage=stage, status=status, message=summary[:2000], payload=results or None,
                         sequence=seq, display_name=DISPLAY.get(stage, stage), duration_ms=duration_ms,
                         evidence=evidence or None, warnings=warnings or None, errors=errors or None))
        if stage != RUN_STAGE:
            s.execute(update(ProcessingRun).where(ProcessingRun.run_id == run_id).values(current_stage=stage))
        s.flush()
        return seq

    def emit(self, run_id: str, stage: str, status: str, summary: str, **kw) -> int:
        for _ in range(5):
            with self.factory() as s:
                try:
                    seq = self.add(s, run_id, stage, status, summary, **kw)
                    s.commit()
                    return seq
                except IntegrityError:
                    s.rollback()
        raise RuntimeError(f"Could not append event for run {run_id}")


def event_out(e: StageEvent) -> dict:
    return {"event_id": e.event_id, "run_id": e.run_id, "sequence": e.sequence, "stage": e.stage,
            "display_name": e.display_name or DISPLAY.get(e.stage, e.stage), "status": e.status,
            "timestamp": e.created_at, "duration_ms": e.duration_ms, "summary": e.message, "results": e.payload,
            "evidence": e.evidence or [], "warnings": e.warnings or [], "errors": e.errors or [],
            "terminal": e.stage == RUN_STAGE and e.status in TERMINAL_RUN_STATUSES}


def stage_summary(run: ProcessingRun, events: list[StageEvent]) -> list[dict]:
    """Per-stage view derived from the persisted events (never from timers)."""
    plan = STAGE_IDS if run.decide is not False else ANALYSIS_STAGE_IDS
    desc = {sid: d for sid, _, d in STAGE_CATALOG}
    out = []
    for sid in plan:
        evs = [e for e in events if e.stage == sid]
        st = {"stage": sid, "display_name": DISPLAY[sid], "description": desc[sid], "status": "PENDING",
              "started_at": None, "finished_at": None, "duration_ms": None, "summary": None, "warnings": [],
              "errors": [], "results": None}
        for e in evs:
            st["warnings"] += e.warnings or []
            st["errors"] += e.errors or []
            if e.status == "STARTED":
                st["started_at"], st["status"] = e.created_at, "RUNNING"
            elif e.status == "WARNING":
                st["summary"] = e.message
            else:
                st.update(status=e.status, finished_at=e.created_at, duration_ms=e.duration_ms, summary=e.message,
                          results=e.payload)
        if st["status"] == "COMPLETED" and st["warnings"]:
            st["status"] = "COMPLETED_WITH_WARNINGS"
        if st["status"] in ("PENDING", "RUNNING") and run.status in ("FAILED", "INTERRUPTED"):
            st["status"] = "INTERRUPTED" if run.status == "INTERRUPTED" else ("FAILED" if st["status"] == "RUNNING"
                                                                             else "SKIPPED")
        out.append(st)
    return out


# ============================================================================ orchestrator
class WorkflowOrchestrator:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], policy: LoadedPolicy,
                 balances: BalanceService, processor: DocumentProcessor, extractor: StructuredExtractor | None = None):
        self.settings, self.factory, self.policy = settings, session_factory, policy
        self.balances, self.processor = balances, processor
        self.extractor = extractor or StructuredExtractor(settings)
        self.matcher = POMatcher(settings, policy, balances)
        self.recorder = DecisionRecorder(settings, policy, balances, self.matcher)
        self.engine = self.recorder.engine
        self.events = EventWriter(session_factory)

    # ------------------------------------------------------------------ run lifecycle
    def create_run(self, document_id: str, *, decide: bool = True, trigger: str = "API", retry_of: str | None = None,
                   review_id: str | None = None, idempotency_key: str | None = None,
                   options: dict | None = None) -> RunHandle:
        with self.factory() as s:
            if idempotency_key:
                existing = s.scalars(select(ProcessingRun).where(ProcessingRun.idempotency_key == idempotency_key)).first()
                if existing is not None:
                    if existing.document_id != document_id and trigger != "UPLOAD":
                        raise AnalysisConflictError("Idempotency-Key already used for a different document")
                    return RunHandle(existing.run_id, False)
            doc = s.get(Document, document_id)
            if doc is None:
                raise AnalysisNotFoundError(document_id)
            stale = utcnow() - timedelta(minutes=self.settings.processing_stale_minutes)
            for r in s.scalars(select(ProcessingRun).where(ProcessingRun.document_id == document_id,
                                                           ProcessingRun.status.in_(("QUEUED", "RUNNING")))):
                if (r.started_at or r.created_at) < stale:
                    self._mark_interrupted(s, r, "Abandoned: did not finish within "
                                                 f"{self.settings.processing_stale_minutes} minutes")
                else:
                    raise AnalysisConflictError(f"Run {r.run_id} for this document is already {r.status.lower()}.")
            attempt, original = 1, None
            if retry_of:
                prev = s.get(ProcessingRun, retry_of)
                attempt, original = (prev.attempt_number or 1) + 1, prev.original_run_id or prev.run_id
            run_id = new_id()
            s.add(ProcessingRun(run_id=run_id, document_id=document_id, status="QUEUED", policy_sha256=self.policy.sha256,
                                policy_version=self.policy.version, original_filename=doc.original_filename,
                                trigger=trigger, decide=decide, retry_of=retry_of, original_run_id=original or run_id,
                                attempt_number=attempt, review_id=review_id, idempotency_key=idempotency_key,
                                options=options or None))
            s.add(AuditEvent(entity_type="run", entity_id=run_id, action="RUN_RETRY_REQUESTED" if retry_of else "RUN_QUEUED",
                             run_id=run_id, details={"document_id": document_id, "trigger": trigger, "retry_of": retry_of,
                                                     "attempt_number": attempt, "review_id": review_id,
                                                     "decide": decide, **(options or {})}))
            try:
                s.commit()
            except IntegrityError:            # concurrent request with the same idempotency key won the race
                s.rollback()
                existing = s.scalars(select(ProcessingRun).where(ProcessingRun.idempotency_key == idempotency_key)).first()
                if existing is None:
                    raise
                return RunHandle(existing.run_id, False)
        self.events.emit(run_id, RUN_STAGE, "QUEUED",
                         f"Queued ({trigger.lower().replace('_', ' ')}{f', attempt {attempt}' if attempt > 1 else ''})",
                         results={"trigger": trigger, "attempt_number": attempt, "retry_of": retry_of,
                                  "review_id": review_id, "decide": decide})
        return RunHandle(run_id, True)

    def retry(self, run_id: str, idempotency_key: str | None = None) -> RunHandle:
        """Technical retry of a FAILED / INTERRUPTED run as a NEW run. A failed run never committed anything
        (the decision and the COMPLETED status are written in one transaction), so a retry cannot create a
        second commitment; the duplicate rules would also catch it."""
        with self.factory() as s:
            prev = s.get(ProcessingRun, run_id)
            if prev is None:
                raise AnalysisNotFoundError(run_id)
            if prev.status not in ("FAILED", "INTERRUPTED"):
                raise RetryNotAllowedError(f"Only FAILED or INTERRUPTED runs can be retried (this run is {prev.status}); "
                                           "business decisions are revisited through reviews, not retries")
            later = s.scalars(select(ProcessingRun).where(ProcessingRun.retry_of == run_id)).first()
            if later is not None:
                raise RetryNotAllowedError(f"This run was already retried as {later.run_id}")
            doc_id, decide, review_id, options = prev.document_id, prev.decide is not False, prev.review_id, prev.options
        return self.create_run(doc_id, decide=decide, trigger="RETRY", retry_of=run_id, review_id=review_id,
                               idempotency_key=idempotency_key, options=options)

    def _mark_interrupted(self, s: Session, run: ProcessingRun, why: str):
        run.status, run.finished_at, run.error_code = "INTERRUPTED", utcnow(), "INTERRUPTED"
        run.error_message = f"{why}. Nothing was committed for this run (commitments and the COMPLETED status are " \
                            "written atomically); it can be retried."
        run.error_stage = run.current_stage
        s.add(AuditEvent(entity_type="run", entity_id=run.run_id, action="RUN_INTERRUPTED", run_id=run.run_id,
                         details={"stage": run.current_stage, "reason": why}))

    def recover_interrupted(self, reason: str = "Server restarted while the run was queued or running") -> list[str]:
        """Startup recovery: nothing can still be executing in a fresh process."""
        with self.factory() as s:
            runs = list(s.scalars(select(ProcessingRun).where(ProcessingRun.status.in_(("QUEUED", "RUNNING")))))
            ids = [(r.run_id, r.current_stage) for r in runs]
            for r in runs:
                self._mark_interrupted(s, r, reason)
                EventWriter.add(s, r.run_id, RUN_STAGE, "INTERRUPTED",
                                f"Interrupted ({reason.lower()}); retry to process again",
                                results={"interrupted_stage": r.error_stage},
                                errors=[{"code": "INTERRUPTED", "message": reason}])
            s.commit()
        if ids:
            log.warning("Marked %d unfinished run(s) INTERRUPTED at startup", len(ids))
        return [rid for rid, _ in ids]

    def analyze(self, document_id: str, decide: bool = False) -> str:
        """Synchronous convenience (used by /analyze and /decide): create + execute in this thread."""
        handle = self.create_run(document_id, decide=decide, trigger="API")
        self.execute(handle.run_id)
        return handle.run_id

    # ------------------------------------------------------------------ execution
    @contextmanager
    def _stage(self, run_id: str, stage: str, state: dict, start_summary: str | None = None):
        rep = StageReport()
        t0 = time.perf_counter()
        state["current"] = stage
        self.events.emit(run_id, stage, "STARTED", start_summary or f"{DISPLAY[stage]}...")
        try:
            yield rep
        except Exception as exc:
            code, msg = _safe_error(exc)
            if not isinstance(exc, TechnicalFailure):
                log.exception("Run %s failed in %s", run_id, stage)
            self.events.emit(run_id, stage, "FAILED", msg, duration_ms=int((time.perf_counter() - t0) * 1000),
                             errors=[{"code": code, "message": msg}])
            state["failed_stage"] = stage
            raise
        ms = int((time.perf_counter() - t0) * 1000)
        if rep.warnings:
            self.events.emit(run_id, stage, "WARNING", f"{len(rep.warnings)} finding(s): " +
                             "; ".join(str(w) for w in rep.warnings[:6]), warnings=rep.warnings)
        self.events.emit(run_id, stage, "COMPLETED", rep.summary or DISPLAY[stage], results=rep.results,
                         evidence=rep.evidence, warnings=rep.warnings, duration_ms=ms)
        state["done"].append(stage)

    def execute(self, run_id: str) -> None:
        """Run the workflow for a QUEUED run. Claiming QUEUED -> RUNNING is atomic, so a run can never be
        executed twice (browser refresh, duplicate submit, reconnect)."""
        with self.factory() as s:
            claimed = s.execute(update(ProcessingRun).where(ProcessingRun.run_id == run_id,
                                                            ProcessingRun.status == "QUEUED")
                                .values(status="RUNNING", started_at=utcnow())).rowcount
            s.commit()
        if not claimed:
            log.info("Run %s not executed: not QUEUED", run_id)
            return
        t0 = time.perf_counter()
        state = {"done": [], "current": None, "t0": t0}
        self.events.emit(run_id, RUN_STAGE, "STARTED", "Processing started")
        try:
            self._pipeline(run_id, state)
        except Exception as exc:  # noqa: BLE001 - recorded as a technical failure, never a business decision
            code, msg = _safe_error(exc)
            failed_stage = state.get("failed_stage") or state.get("current")
            with self.factory() as s:
                run = s.get(ProcessingRun, run_id)
                plan = STAGE_IDS if run.decide is not False else ANALYSIS_STAGE_IDS
                for later in plan:
                    if later not in state["done"] and later != failed_stage:
                        EventWriter.add(s, run_id, later, "SKIPPED",
                                        f"Not run: {DISPLAY.get(failed_stage or RUN_STAGE)} failed")
                ms = int((time.perf_counter() - t0) * 1000)
                EventWriter.add(s, run_id, RUN_STAGE, "FAILED", f"Technical failure ({code}): {msg}",
                                results={"error_code": code, "stage": failed_stage, "outcome_type": "TECHNICAL_FAILURE"},
                                errors=[{"code": code, "message": msg}], duration_ms=ms)
                run.status, run.finished_at = "FAILED", utcnow()
                run.error_code, run.error_message, run.error_stage, run.duration_ms = code, msg, failed_stage, ms
                s.add(AuditEvent(entity_type="run", entity_id=run_id, action="RUN_FAILED", run_id=run_id,
                                 details={"error_code": code, "stage": failed_stage}))
                s.commit()

    def _latest_text_attempt(self, s: Session, document_id: str) -> ExtractionAttempt | None:
        return s.scalars(select(ExtractionAttempt).where(
            ExtractionAttempt.document_id == document_id,
            ExtractionAttempt.status.in_(("COMPLETED", "COMPLETED_WITH_WARNINGS")))
            .order_by(ExtractionAttempt.attempt_number.desc())).first()

    def _pipeline(self, run_id: str, state: dict):
        with self.factory() as s:
            run = s.get(ProcessingRun, run_id)
            doc = s.get(Document, run.document_id)
            decide, options, review_id = run.decide is not False, run.options or {}, run.review_id
            document_id, sha = doc.document_id, doc.sha256
            doc_facts = {"document_id": doc.document_id, "original_filename": doc.original_filename,
                         "sha256": doc.sha256, "size_bytes": doc.size_bytes, "page_count": doc.page_count,
                         "uploaded_at": doc.uploaded_at.isoformat() if doc.uploaded_at else None}

        # ---------------------------------------------------------------- 1 INGESTION
        with self._stage(run_id, "INGESTION", state) as st:
            st.summary = (f"{doc_facts['original_filename']}: {doc_facts['page_count']} page(s), "
                          f"{doc_facts['size_bytes']:,} bytes, SHA-256 {sha[:12]}...")
            st.results = doc_facts
            st.evidence = ["Validated at upload: declared type, size limit, PDF signature, page count, encryption",
                           "Fingerprint used by the duplicate check (identical bytes)"]

        # ---------------------------------------------------------------- 2 TEXT_EXTRACTION
        with self._stage(run_id, "TEXT_EXTRACTION", state) as st:
            with self.factory() as s:
                attempt = self._latest_text_attempt(s, document_id)
                ran_now = False
                if attempt is None:
                    had_attempts = s.scalar(select(ExtractionAttempt.attempt_id)
                                            .where(ExtractionAttempt.document_id == document_id).limit(1)) is not None
                    try:
                        self.processor.process(document_id, reprocess=had_attempts)
                    except ExtractionConflictError as exc:
                        raise TechnicalFailure("TEXT_EXTRACTION_BUSY", "Text extraction for this document is already "
                                                                       "in progress; retry shortly") from exc
                    ran_now = True
                    s.expire_all()
                    attempt = self._latest_text_attempt(s, document_id)
                if attempt is None:
                    raise TechnicalFailure("TEXT_EXTRACTION_FAILED",
                                           "No usable text could be extracted from the PDF (digital text and OCR both failed)")
                pages = [(p.page_number, p.cleaned_text) for p in attempt.pages]
                quality = {p.page_number: p.quality for p in attempt.pages}
                st.results = {"attempt_number": attempt.attempt_number, "ran_now": ran_now,
                              "document_type": attempt.document_type, "method": attempt.extraction_method,
                              "quality": attempt.quality,
                              "ocr_confidence": float(attempt.ocr_confidence) if attempt.ocr_confidence is not None else None,
                              "pages": [{"page": p.page_number, "type": p.page_type, "method": p.extraction_method,
                                         "quality": p.quality} for p in attempt.pages]}
                st.warnings = list(attempt.warnings or [])
                text_method, text_attempt_id = attempt.extraction_method, attempt.attempt_id
            st.summary = (f"{attempt.document_type} document read via {text_method} ({attempt.quality} quality, "
                          f"{len(pages)} page(s){', extracted now' if ran_now else ', reused earlier extraction'})")

        # ---------------------------------------------------------------- 3 STRUCTURED_EXTRACTION
        with self._stage(run_id, "STRUCTURED_EXTRACTION", state) as st:
            out = self.extractor.extract(pages, quality, own_gstins=(self.policy.model.buyer.gstin,),
                                         own_names=(self.policy.model.buyer.name,))
            inv: StructuredInvoice | None = out.structured
            with self.factory() as s:
                ei = self._persist_extraction(s, run_id, text_attempt_id, out, inv)
                method = f"{text_method}+{out.provider}"
                s.execute(update(ProcessingRun).where(ProcessingRun.run_id == run_id).values(extraction_method=method))
                s.commit()
            if inv is None:
                raise TechnicalFailure(out.error_code or "EXTRACTION_FAILED",
                                       f"Structured extraction failed ({out.provider}): {out.error_message or 'no result'}")
            if options.get("confirmed_po_id"):
                orig = inv.fields["po_reference"]
                inv.fields["po_reference"] = FieldResult(
                    raw=orig.raw, value=options["confirmed_po_id"], status="FOUND", source_verified=orig.source_verified,
                    page=orig.page, evidence=f"Confirmed by reviewer (review {review_id}); printed: {orig.raw!r}",
                    warnings=["PO_CONFIRMED_BY_REVIEWER"])
                st.warnings.append(f"PO {options['confirmed_po_id']} confirmed by a reviewer (printed: {orig.raw or 'none'})")
            st.summary = (f"{'AI' if out.provider in ('gemini', 'openai') else 'Rules'} extraction ({out.provider}) found "
                          f"{sum(1 for f in inv.fields.values() if f.value)} fields and {len(inv.line_items)} line(s)")
            st.results = {"provider": out.provider, "model": out.model, "status": out.status,
                          "fields": {k: (mask_account(f.value) if k == "bank_account_number" else f.value)
                                     for k, f in inv.fields.items()},
                          "line_items": len(inv.line_items), "tax_inclusive": inv.tax_inclusive,
                          "uncertain_fields": inv.uncertain_fields, "duration_ms": out.duration_ms}
            st.warnings += [w for w in inv.warnings if not w.startswith("FIELD_MISSING")] + \
                [w for w in (out.warnings or []) if w not in inv.warnings]
            st.evidence = [f"{k}: {f.evidence}" for k, f in inv.fields.items()
                           if f.evidence and k != "bank_account_number"][:12]
            extraction = {"provider": ei.provider, "model": ei.model, "method": ei.extraction_method,
                          "status": ei.status, "text_attempt_id": text_attempt_id, "text_method": text_method}

        # ---------------------------------------------------------------- 4 FIELD_VALIDATION
        with self._stage(run_id, "FIELD_VALIDATION", state) as st:
            rules = self.engine.field_rules(inv)
            bad = [r for r in rules if r.status in ("FAIL", "NOT_EVALUATED")]
            st.results = {"rules": _rules_brief(rules)}
            st.warnings = [f"{r.reason_code or r.rule_id}: {r.message}" for r in bad]
            st.summary = "All mandatory fields present and confirmed" if not bad else \
                f"{len(bad)} field issue(s); every other check still runs"

        # ---------------------------------------------------------------- 5 VENDOR_VERIFICATION
        with self._stage(run_id, "VENDOR_VERIFICATION", state) as st:
            with self.factory() as s:
                vres = verify_vendor(s, self.policy, self.settings, vendor_name=inv.v("vendor_name"),
                                     gstin=inv.v("vendor_gstin"), bank_account_number=inv.v("bank_account_number"),
                                     bank_ifsc=inv.v("bank_ifsc"), buyer_gstin=inv.v("buyer_gstin"))
                s.add(ValidationResult(run_id=run_id, check_name="VENDOR_VERIFICATION", passed=vres.severity in PASSING,
                                       reason_code=vres.primary_reason_code, severity=vres.severity, status=None,
                                       details=vres.model_dump(mode="json")))
                s.commit()
            st.summary = vres.explanation
            st.results = {"identity_status": vres.identity_status, "vendor_id": vres.vendor_id,
                          "legal_name": vres.legal_name, "vendor_status": vres.vendor_status,
                          "match_method": vres.match_method, "similarity_score": vres.similarity_score,
                          "gstin": vres.gstin, "trusted_bank": vres.trusted_bank,
                          "bank_comparison": vres.bank_comparison, "reason_codes": vres.reason_codes}
            st.evidence, st.warnings = vres.evidence, list(vres.reason_codes)

        # ---------------------------------------------------------------- 6 PO_MATCHING
        with self._stage(run_id, "PO_MATCHING", state) as st:
            with self.factory() as s:
                pres = self.matcher.match(s, inv, vres)
                s.add(ValidationResult(run_id=run_id, check_name="PO_MATCHING", passed=pres.severity in PASSING,
                                       reason_code=pres.primary_reason_code, severity=pres.severity,
                                       details=pres.model_dump(mode="json")))
                s.commit()
            st.summary = pres.explanation
            st.results = {"status": pres.status, "po_id": pres.po_id, "suggested_po_id": pres.suggested_po_id,
                          "candidate_po_ids": pres.candidate_po_ids, "matching_mode": pres.matching_mode,
                          "candidates": [{"po_id": c.po_id, "score": c.score, "plausible": c.plausible,
                                          "components": c.components} for c in pres.candidates],
                          "line_matches": [{"invoice_line": m.invoice_line_no, "po_line_id": m.po_line_id,
                                            "method": m.method, "score": m.score} for m in pres.line_matches],
                          "financials": pres.financials, "reason_codes": pres.reason_codes}
            st.evidence, st.warnings = pres.evidence, list(pres.reason_codes) + list(pres.warnings)

        if not decide:
            with self.factory() as s:
                run = s.get(ProcessingRun, run_id)
                run.status, run.finished_at = "COMPLETED", utcnow()
                run.duration_ms = int((time.perf_counter() - state["t0"]) * 1000)
                s.add(AuditEvent(entity_type="run", entity_id=run_id, action="RUN_COMPLETED", run_id=run_id,
                                 details={"outcome_type": "ANALYSIS_ONLY"}))
                EventWriter.add(s, run_id, RUN_STAGE, "COMPLETED", "Analysis completed (no decision requested)",
                                results={"outcome_type": "ANALYSIS_ONLY"}, duration_ms=run.duration_ms)
                s.commit()
            return

        # ---------------------------------------------------------------- 7-11 provisional evaluation
        with self.factory() as s:
            provisional, _, _, _ = self.engine.evaluate(s, inv, vres, pres, document_sha256=sha,
                                                        document_id=document_id, extraction=extraction,
                                                        stage_hook=self._hook(run_id, state))

        # ---------------------------------------------------------------- 12 PERSISTENCE
        t_p = time.perf_counter()
        state["current"] = "PERSISTENCE"
        self.events.emit(run_id, "PERSISTENCE", "STARTED",
                         "Re-checking duplicates and remaining authorisation under the database write lock")
        try:
            with write_transaction(self.factory) as w:
                final, _, replayed = self.recorder.decide(
                    w, inv=inv, vres=vres, document_sha256=sha, document_id=document_id, run_id=run_id,
                    idempotency_key=None, source="DOCUMENT", extraction=extraction, review_id=review_id)
                changed = (final.decision, final.reason_codes) != (provisional.decision, provisional.reason_codes)
                warnings = [f"Final re-check under the lock changed the result from {provisional.decision} "
                            f"{provisional.reason_codes} to {final.decision} {final.reason_codes} (the ledger "
                            "changed while this run was processing)"] if changed else []
                after = final.po_balance.get("actual_after") or {}
                summary = (f"Decision {final.decision} ({final.primary_reason_code}) recorded as "
                           f"{final.ledger_invoice_id}"
                           + (f"; {after.get('po_id')} committed {after.get('committed')}, status {after.get('po_status')}"
                              if final.decision in ("APPROVE", "APPROVE_WITH_NOTE") and after else
                              "; no PO authorisation consumed")
                           + (f"; review {final.review_id} opened" if final.review_id else ""))
                total_ms = int((time.perf_counter() - state["t0"]) * 1000)
                if warnings:
                    EventWriter.add(w, run_id, "PERSISTENCE", "WARNING", warnings[0], warnings=warnings)
                EventWriter.add(w, run_id, "PERSISTENCE", "COMPLETED", summary, warnings=warnings,
                                duration_ms=int((time.perf_counter() - t_p) * 1000),
                                results={"decision": final.decision, "primary_reason_code": final.primary_reason_code,
                                         "reason_codes": final.reason_codes, "ledger_invoice_id": final.ledger_invoice_id,
                                         "review_id": final.review_id, "po_balance": final.po_balance,
                                         "changed_by_final_recheck": changed, "next_action": final.next_action},
                                evidence=["Duplicate and authorisation checks re-run inside the write transaction "
                                          "(BEGIN IMMEDIATE)", "Decision, ledger row, commitments, review, run status "
                                          "and these events committed atomically"])
                EventWriter.add(w, run_id, RUN_STAGE, "COMPLETED",
                                f"Completed: {final.decision} ({final.primary_reason_code})", duration_ms=total_ms,
                                results={"outcome_type": "BUSINESS_DECISION", "decision": final.decision,
                                         "primary_reason_code": final.primary_reason_code,
                                         "reason_codes": final.reason_codes, "ledger_invoice_id": final.ledger_invoice_id,
                                         "review_id": final.review_id})
                run = w.get(ProcessingRun, run_id)
                run.status, run.finished_at = "COMPLETED", utcnow()
                run.decision, run.primary_reason_code = final.decision, final.primary_reason_code
                run.ledger_invoice_id, run.duration_ms = final.ledger_invoice_id, total_ms
                w.add(AuditEvent(entity_type="run", entity_id=run_id, action="RUN_COMPLETED", run_id=run_id,
                                 details={"decision": final.decision, "ledger_invoice_id": final.ledger_invoice_id}))
        except Exception as exc:
            log.exception("Decision transaction for run %s rolled back", run_id)
            err = TechnicalFailure("DECISION_TRANSACTION_FAILED", "The decision could not be recorded and was rolled "
                                                                  "back; nothing was committed. Retry the run.")
            self.events.emit(run_id, "PERSISTENCE", "FAILED", err.message,
                             duration_ms=int((time.perf_counter() - t_p) * 1000),
                             errors=[{"code": err.code, "message": err.message}])
            state["failed_stage"] = "PERSISTENCE"
            raise err from exc
        state["done"].append("PERSISTENCE")

    def _hook(self, run_id: str, state: dict):
        orchestrator = self

        @contextmanager
        def hook(name: str):
            with orchestrator._stage(run_id, name, state) as st:
                holder: dict = {}
                yield holder
                rules = holder.get("rules") or []
                data = holder.get("data") or {}
                findings = [r for r in rules if r.status in ("FAIL", "WARNING")]
                not_eval = [r for r in rules if r.status == "NOT_EVALUATED"]
                st.results = {"rules": _rules_brief(rules), **data}
                st.warnings = [f"{r.reason_code}: {r.message}" for r in findings] + \
                    [f"{r.rule_id} not evaluated: {r.message}" for r in not_eval]
                st.evidence = [e for r in findings for e in r.evidence][:10]
                if name == "DECISION":
                    approving = data.get("decision") in ("APPROVE", "APPROVE_WITH_NOTE")
                    st.results = {"provisional": True, "reason_codes": data.get("reason_codes"),
                                  "proposed_decision": "APPROVAL_PENDING_FINANCIAL_COMMIT" if approving
                                  else data.get("decision"), "primary_reason_code": data.get("primary_reason_code")}
                    st.warnings = [w for w in st.warnings if "VALIDATION_INCOMPLETE" in w]
                    st.summary = ("All rules support approval; it becomes final only after the financial "
                                  "transaction succeeds" if approving else
                                  f"Proposed {data.get('decision')} ({data.get('primary_reason_code')}); "
                                  "confirmed in the next stage")
                else:
                    st.summary = (f"{len(rules)} rule(s): {len(findings)} finding(s), {len(not_eval)} not evaluated"
                                  if rules else DISPLAY[name])
        return hook

    def _persist_extraction(self, s: Session, run_id, text_attempt_id, out, inv) -> ExtractedInvoice:
        ei = ExtractedInvoice(run_id=run_id, extraction_method="LLM" if out.provider in ("gemini", "openai")
                              else ("RULES" if out.provider == "rules" else "NONE"),
                              text_attempt_id=text_attempt_id, provider=out.provider, model=out.model,
                              prompt_version=out.prompt_version, status=out.status, warnings=out.warnings,
                              provider_calls=out.calls, raw_payload=out.raw_response, duration_ms=out.duration_ms,
                              error_code=out.error_code, error_message=out.error_message)
        if inv is not None:
            f = inv.fields
            d = inv.v("invoice_date")
            ei.invoice_number_raw, ei.vendor_name_raw = f["invoice_number"].raw, f["vendor_name"].raw
            ei.invoice_date = date.fromisoformat(d) if d else None
            ei.gstin, ei.po_reference_raw, ei.currency = inv.v("vendor_gstin"), f["po_reference"].raw, inv.v("currency")
            ei.bank_account_number, ei.bank_ifsc = inv.v("bank_account_number"), inv.v("bank_ifsc")
            ei.tax_inclusive = inv.tax_inclusive
            ei.subtotal, ei.tax_amount, ei.grand_total = (_dec(inv.v(k)) for k in ("subtotal", "tax_total", "grand_total"))
            ei.uncertain_fields = inv.uncertain_fields
            ei.structured_payload = inv.model_dump(mode="json")
            if ei.raw_payload is None:
                ei.raw_payload = {"note": "rules extractor output", "values": {
                    k: {"raw": v.raw, "evidence": v.evidence} for k, v in f.items()}}
            for li in inv.line_items:
                ei.line_items.append(ExtractedLineItem(
                    line_no=li.line_no, description=li.description or "", hsn_sac=li.hsn_sac,
                    quantity=_dec(li.quantity), unit_of_measure=li.unit_of_measure, unit_price=_dec(li.unit_price),
                    amount=_dec(li.amount), item_code=li.item_code, source_verified=li.source_verified,
                    raw_values={"quantity": li.quantity_raw, "unit_of_measure": li.unit_of_measure_raw,
                                "unit_price": li.unit_price_raw, "amount": li.amount_raw, "evidence": li.evidence}))
        s.add(ei)
        return ei

    # ------------------------------------------------------------------ read model
    def run_view(self, s: Session, run_id: str) -> dict:
        run = s.get(ProcessingRun, run_id)
        if run is None:
            raise AnalysisNotFoundError(run_id)
        ei = s.scalars(select(ExtractedInvoice).where(ExtractedInvoice.run_id == run_id)).first()
        checks = {v.check_name: v for v in s.scalars(select(ValidationResult).where(ValidationResult.run_id == run_id))}
        decision = s.scalars(select(Decision).where(Decision.run_id == run_id)).first()
        events = list(s.scalars(select(StageEvent).where(StageEvent.run_id == run_id)
                                .order_by(StageEvent.sequence, StageEvent.event_id)))
        return {
            "run_id": run.run_id, "document_id": run.document_id, "status": run.status,
            "policy_sha256": run.policy_sha256, "policy_version": run.policy_version, "started_at": run.started_at,
            "finished_at": run.finished_at, "created_at": run.created_at, "error_message": run.error_message,
            "error_code": run.error_code, "error_stage": run.error_stage, "original_filename": run.original_filename,
            "trigger": run.trigger, "current_stage": run.current_stage, "decision_value": run.decision,
            "primary_reason_code": run.primary_reason_code, "ledger_invoice_id": run.ledger_invoice_id,
            "duration_ms": run.duration_ms, "extraction_method": run.extraction_method, "retry_of": run.retry_of,
            "original_run_id": run.original_run_id, "attempt_number": run.attempt_number, "review_id": run.review_id,
            "options": run.options,
            "stages": [{"stage": e.stage, "status": e.status, "message": e.message, "payload": e.payload,
                        "at": e.created_at, "sequence": e.sequence, "display_name": e.display_name,
                        "duration_ms": e.duration_ms, "warnings": e.warnings or [], "errors": e.errors or []}
                       for e in events],
            "stage_summary": stage_summary(run, events),
            "structured_extraction": None if ei is None else {
                "status": ei.status, "extraction_method": ei.extraction_method, "provider": ei.provider,
                "model": ei.model, "prompt_version": ei.prompt_version, "text_attempt_id": ei.text_attempt_id,
                "warnings": ei.warnings or [], "uncertain_fields": ei.uncertain_fields or [],
                "duration_ms": ei.duration_ms, "error_code": ei.error_code, "error_message": ei.error_message,
                "provider_calls": ei.provider_calls or [], "invoice": mask_invoice_payload(ei.structured_payload)},
            "vendor_verification": checks["VENDOR_VERIFICATION"].details if "VENDOR_VERIFICATION" in checks else None,
            "po_matching": checks["PO_MATCHING"].details if "PO_MATCHING" in checks else None,
            "outcome_type": ("TECHNICAL_FAILURE" if run.status == "FAILED" else
                             "INTERRUPTED" if run.status == "INTERRUPTED" else
                             "BUSINESS_DECISION" if decision is not None else
                             "ANALYSIS_ONLY" if run.status == "COMPLETED" else "IN_PROGRESS"),
            "decision": decision.payload if decision is not None else None,
        }


# ============================================================================ background execution
class BackgroundRunner:
    """Small in-process thread pool (no Redis / Celery). Runs survive client disconnects; runs that were
    queued or running when the process stops are marked INTERRUPTED at the next startup."""

    def __init__(self, workflow: WorkflowOrchestrator, max_workers: int):
        self.workflow, self.max_workers = workflow, max_workers
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="invoiceiq-run")
        self._lock = threading.Lock()
        self._queued: set[str] = set()
        self._running: set[str] = set()
        self.accepting = True

    def submit(self, run_id: str) -> None:
        if not self.accepting:
            raise RuntimeError("Background runner is shutting down")
        with self._lock:
            self._queued.add(run_id)
        self.pool.submit(self._run, run_id)

    def _run(self, run_id: str) -> None:
        with self._lock:
            self._queued.discard(run_id)
            self._running.add(run_id)
        try:
            self.workflow.execute(run_id)
        except Exception:  # noqa: BLE001 - execute() records failures itself; this is a last resort
            log.exception("Background run %s crashed", run_id)
        finally:
            with self._lock:
                self._running.discard(run_id)

    def stats(self) -> dict:
        with self._lock:
            return {"max_workers": self.max_workers, "running": len(self._running), "queued": len(self._queued),
                    "accepting": self.accepting}

    def shutdown(self, wait: bool = True) -> None:
        self.accepting = False
        self.pool.shutdown(wait=wait, cancel_futures=True)
