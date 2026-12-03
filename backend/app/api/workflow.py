"""Phase 9 processing API: one-call processing, run history, live events (SSE + polling), retries.
LOCAL DEVELOPMENT ONLY (no authentication yet).

Events: GET /api/runs/{id}/events
  * Accept: text/event-stream (or ?stream=true) -> Server-Sent Events. Each event's SSE id is its per-run
    sequence number, so a reconnecting EventSource resumes with Last-Event-ID and receives every event it
    missed exactly once (history first, then live). The stream ends with an `end` event after the run's
    terminal event; ': heartbeat' comments keep idle connections alive.
  * otherwise -> JSON page (?after=<sequence>) for polling clients.
Events are read from the stage_events table written by the workflow as each real stage runs.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, File, Form, Header, Query, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select

from app.api.analysis import AnalysisOut, StageSummaryOut
from app.api.deps import SessionDep
from app.api.errors import AppError, ConflictError, NotFoundError
from app.models import AuditEvent, ExtractedInvoice, InvoiceRecord, ProcessingRun, StageEvent
from app.schemas.common import Page
from app.schemas.workflow import EventOut, EventPage, ProcessAccepted, RunLinks, RunSummary
from app.services.document_ingestion import IngestionError
from app.services.intake import submit_pdf
from app.services.reviews import ReviewError
from app.services.workflow import (RUN_STAGE, TERMINAL_RUN_STATUSES, AnalysisConflictError, AnalysisNotFoundError,
                                   RetryNotAllowedError, event_out, stage_summary)

router = APIRouter(prefix="/api", tags=["processing"])
TERMINAL_GRACE_SECONDS = 5.0


def enrich_runs(session, runs: list[ProcessingRun]) -> dict[str, dict]:
    """Display fields for run rows, batch-loaded from the run's own persisted results."""
    ids = [r.run_id for r in runs]
    if not ids:
        return {}
    out: dict[str, dict] = {rid: {} for rid in ids}
    for ei in session.scalars(select(ExtractedInvoice).where(ExtractedInvoice.run_id.in_(ids))):
        out[ei.run_id].update(invoice_number=ei.invoice_number_raw, vendor_name=ei.vendor_name_raw,
                              grand_total=f"{ei.grand_total:.2f}" if ei.grand_total is not None else None,
                              currency=ei.currency)
    ledger_ids = [r.ledger_invoice_id for r in runs if r.ledger_invoice_id]
    if ledger_ids:
        recs = {x.invoice_id: x for x in session.scalars(select(InvoiceRecord).where(InvoiceRecord.invoice_id.in_(ledger_ids)))}
        for r in runs:
            rec = recs.get(r.ledger_invoice_id)
            if rec is not None:
                out[r.run_id].update(vendor_id=rec.vendor_id, po_id=rec.po_id)
    for ev in session.scalars(select(StageEvent).where(StageEvent.run_id.in_(ids), StageEvent.stage == "TEXT_EXTRACTION",
                                                       StageEvent.status == "COMPLETED")):
        out[ev.run_id]["document_type"] = (ev.payload or {}).get("document_type")
    return out


def run_summary(r: ProcessingRun, extra: dict | None = None) -> RunSummary:
    return RunSummary(**(extra or {}), run_id=r.run_id, document_id=r.document_id, original_filename=r.original_filename,
                      status=r.status, trigger=r.trigger, decide=r.decide, current_stage=r.current_stage,
                      decision=r.decision, primary_reason_code=r.primary_reason_code,
                      ledger_invoice_id=r.ledger_invoice_id, review_id=r.review_id,
                      extraction_method=r.extraction_method, attempt_number=r.attempt_number, retry_of=r.retry_of,
                      original_run_id=r.original_run_id, error_code=r.error_code, error_stage=r.error_stage,
                      error_message=r.error_message, duration_ms=r.duration_ms, policy_version=r.policy_version,
                      created_at=r.created_at, started_at=r.started_at, finished_at=r.finished_at)


def _links(run_id: str) -> RunLinks:
    return RunLinks(run=f"/api/runs/{run_id}", events=f"/api/runs/{run_id}/events",
                    stream=f"/api/runs/{run_id}/events?stream=true", stages=f"/api/runs/{run_id}/stages")


def _wf(request: Request):
    return request.app.state.invoice_analyzer


def _submit(request: Request, run_id: str):
    request.app.state.run_executor.submit(run_id)


# ----------------------------------------------------------------------------- start processing
@router.post("/invoices/process", response_model=ProcessAccepted, status_code=status.HTTP_202_ACCEPTED)
def process_invoice(request: Request, session: SessionDep, file: UploadFile = File(...),
                    review_id: str | None = Form(None, description="Link a corrected invoice to an open review"),
                    idempotency_key: str | None = Header(None, max_length=80)):
    """Upload a PDF and start the full workflow in the background. Returns immediately (202) with the run
    id; follow progress via the events stream. With an Idempotency-Key header, a repeated request (double
    click, browser refresh, client retry) returns the original run instead of processing again."""
    settings = request.app.state.settings
    declared_len = request.headers.get("content-length")
    if declared_len and declared_len.isdigit() and int(declared_len) > settings.max_upload_bytes + 64 * 1024:
        raise AppError(f"The file exceeds the {settings.max_upload_size_mb:g} MB limit.", status_code=413,
                       code="FILE_TOO_LARGE")
    return start_processing(request, session, file.file, file.filename, file.content_type, review_id=review_id,
                            idempotency_key=idempotency_key, source="upload")


def start_processing(request: Request, session, stream, filename: str | None, content_type: str | None, *,
                     review_id: str | None, idempotency_key: str | None, source: str) -> ProcessAccepted:
    """Uploads and dataset samples share app.services.intake.submit_pdf (same path as e-mail)."""
    try:
        return submit_pdf(request.app.state, session, stream, filename, content_type, review_id=review_id,
                          idempotency_key=idempotency_key, source=source)
    except IngestionError as exc:
        raise AppError(exc.message, status_code=exc.status_code, code=exc.code) from exc
    except ReviewError as exc:
        raise AppError(exc.message, status_code=exc.status_code, code=exc.code) from exc
    except AnalysisConflictError as exc:
        raise ConflictError(str(exc)) from exc


@router.post("/documents/{document_id}/runs", response_model=ProcessAccepted, status_code=status.HTTP_202_ACCEPTED)
def process_existing_document(document_id: str, request: Request,
                              idempotency_key: str | None = Header(None, max_length=80)):
    """Start the full workflow in the background for an already uploaded document."""
    try:
        handle = _wf(request).create_run(document_id, trigger="API", idempotency_key=idempotency_key)
    except AnalysisNotFoundError as exc:
        raise NotFoundError(f"Document '{document_id}' not found") from exc
    except AnalysisConflictError as exc:
        raise ConflictError(str(exc)) from exc
    if handle.created:
        _submit(request, handle.run_id)
    return ProcessAccepted(run_id=handle.run_id, document_id=document_id, status="QUEUED", replayed=not handle.created,
                           links=_links(handle.run_id))


# ----------------------------------------------------------------------------- runs
SortField = Literal["created_at", "finished_at", "duration_ms", "status", "decision"]


@router.get("/runs", response_model=Page[RunSummary])
def list_runs(session: SessionDep, status_: Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED", "INTERRUPTED"] | None
              = Query(None, alias="status"),
              decision: Literal["APPROVE", "APPROVE_WITH_NOTE", "HOLD", "REJECT"] | None = None,
              trigger: str | None = None, document_id: str | None = None, review_id: str | None = None,
              q: str | None = Query(None, max_length=100, description="Search file name, run id or invoice id"),
              extraction_method: str | None = Query(None, max_length=40, description="e.g. OCR, PDF_TEXT, rules, gemini"),
              date_from: date | None = None, date_to: date | None = None,
              sort: SortField = "created_at", order: Literal["asc", "desc"] = "desc",
              limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
    where = []
    for col, val in ((ProcessingRun.status, status_), (ProcessingRun.decision, decision),
                     (ProcessingRun.trigger, trigger), (ProcessingRun.document_id, document_id),
                     (ProcessingRun.review_id, review_id)):
        if val:
            where.append(col == val)
    if extraction_method:
        where.append(ProcessingRun.extraction_method.ilike(f"%{extraction_method}%"))
    if date_from:
        where.append(ProcessingRun.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        where.append(ProcessingRun.created_at < datetime.combine(date_to, datetime.min.time()) + timedelta(days=1))
    if q:
        like = f"%{q}%"
        where.append(or_(ProcessingRun.original_filename.ilike(like), ProcessingRun.run_id.ilike(like),
                         ProcessingRun.ledger_invoice_id.ilike(like)))
    total = session.scalar(select(func.count()).select_from(ProcessingRun).where(*where)) or 0
    col = getattr(ProcessingRun, sort)
    stmt = select(ProcessingRun).where(*where).order_by(col.desc() if order == "desc" else col.asc(),
                                                        ProcessingRun.run_id).limit(limit).offset(offset)
    runs = list(session.scalars(stmt))
    extra = enrich_runs(session, runs)
    return Page[RunSummary](items=[run_summary(r, extra.get(r.run_id)) for r in runs], total=total, limit=limit,
                            offset=offset)


@router.get("/runs/{run_id}", response_model=AnalysisOut)
def get_run(run_id: str, request: Request, session: SessionDep):
    try:
        return _wf(request).run_view(session, run_id)
    except AnalysisNotFoundError as exc:
        raise NotFoundError(f"Run '{run_id}' not found") from exc


@router.get("/runs/{run_id}/stages", response_model=list[StageSummaryOut])
def get_run_stages(run_id: str, session: SessionDep):
    run = session.get(ProcessingRun, run_id)
    if run is None:
        raise NotFoundError(f"Run '{run_id}' not found")
    events = list(session.scalars(select(StageEvent).where(StageEvent.run_id == run_id)
                                  .order_by(StageEvent.sequence, StageEvent.event_id)))
    return stage_summary(run, events)


@router.post("/runs/{run_id}/retry", response_model=ProcessAccepted, status_code=status.HTTP_202_ACCEPTED)
def retry_run(run_id: str, request: Request, idempotency_key: str | None = Header(None, max_length=80)):
    """Technical retry of a FAILED or INTERRUPTED run as a new linked run (attempt_number + 1). Completed
    runs (any business decision) cannot be retried; use the review endpoints instead."""
    wf = _wf(request)
    try:
        handle = wf.retry(run_id, idempotency_key=idempotency_key)
    except AnalysisNotFoundError as exc:
        raise NotFoundError(f"Run '{run_id}' not found") from exc
    except (RetryNotAllowedError, AnalysisConflictError) as exc:
        raise ConflictError(str(exc)) from exc
    if handle.created:
        _submit(request, handle.run_id)
    with request.app.state.session_factory() as s:
        r = s.get(ProcessingRun, handle.run_id)
        return ProcessAccepted(run_id=r.run_id, document_id=r.document_id, status=r.status,
                               replayed=not handle.created, review_id=r.review_id, links=_links(r.run_id))


# ----------------------------------------------------------------------------- events
def _fetch(factory, run_id: str, after: int) -> tuple[str | None, list[dict]]:
    with factory() as s:
        run = s.get(ProcessingRun, run_id)
        if run is None:
            return None, []
        evs = s.scalars(select(StageEvent).where(StageEvent.run_id == run_id, StageEvent.sequence > after)
                        .order_by(StageEvent.sequence))
        return run.status, [event_out(e) for e in evs]


def _sse(ev: dict) -> str:
    kind = "run" if ev["stage"] == RUN_STAGE else "stage"
    return f"id: {ev['sequence']}\nevent: {kind}\ndata: {json.dumps(ev, default=str)}\n\n"


@router.get("/runs/{run_id}/events", response_model=EventPage,
            responses={200: {"content": {"text/event-stream": {}}}})
async def run_events(run_id: str, request: Request, after: int = Query(0, ge=0),
                     stream: bool = False, last_event_id: str | None = Header(None)):
    factory = request.app.state.session_factory
    settings = request.app.state.settings
    if last_event_id and last_event_id.isdigit():
        after = max(after, int(last_event_id))
    run_status, events = await run_in_threadpool(_fetch, factory, run_id, after)
    if run_status is None:
        raise NotFoundError(f"Run '{run_id}' not found")
    wants_stream = stream or "text/event-stream" in request.headers.get("accept", "")
    if not wants_stream:
        terminal = any(e["terminal"] for e in events) or (
            run_status in TERMINAL_RUN_STATUSES and await run_in_threadpool(_has_terminal, factory, run_id))
        return EventPage(run_id=run_id, run_status=run_status, terminal=terminal,
                         events=[EventOut(**e) for e in events],
                         next_after=events[-1]["sequence"] if events else after)

    async def gen():
        last, pending = after, events
        beat = time.monotonic()
        terminal_seen_at = None
        yield f"retry: 3000\n: run {run_id}\n\n"
        while True:
            for ev in pending:
                yield _sse(ev)
                last = ev["sequence"]
                if ev["terminal"]:
                    yield f"event: end\ndata: {json.dumps({'run_id': run_id, 'status': ev['status']})}\n\n"
                    return
            if await request.is_disconnected():
                return
            status_now, pending = await run_in_threadpool(_fetch, factory, run_id, last)
            if pending:
                continue
            if status_now in TERMINAL_RUN_STATUSES:     # terminal status committed; its event follows within ms
                terminal_seen_at = terminal_seen_at or time.monotonic()
                if time.monotonic() - terminal_seen_at > TERMINAL_GRACE_SECONDS:
                    yield f"event: end\ndata: {json.dumps({'run_id': run_id, 'status': status_now})}\n\n"
                    return
            if time.monotonic() - beat >= settings.sse_heartbeat_seconds:
                beat = time.monotonic()
                yield ": heartbeat\n\n"
            await asyncio.sleep(settings.sse_poll_seconds)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


def _has_terminal(factory, run_id: str) -> bool:
    with factory() as s:
        return s.scalars(select(StageEvent.event_id).where(
            StageEvent.run_id == run_id, StageEvent.stage == RUN_STAGE,
            StageEvent.status.in_(TERMINAL_RUN_STATUSES))).first() is not None
