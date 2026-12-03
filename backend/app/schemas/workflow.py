"""Typed response schemas for the Phase 9 workflow, review, dashboard, ledger and audit APIs."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.common import MoneyStr


class RunLinks(BaseModel):
    run: str
    events: str
    stream: str
    stages: str


class ProcessAccepted(BaseModel):
    run_id: str
    document_id: str
    status: str
    replayed: bool = Field(description="True when an existing run was returned for the same Idempotency-Key")
    review_id: str | None = None
    same_hash_document_ids: list[str] = []
    links: RunLinks


class RunSummary(BaseModel):
    run_id: str
    document_id: str
    original_filename: str | None
    status: str
    trigger: str | None
    decide: bool | None
    current_stage: str | None
    decision: str | None
    primary_reason_code: str | None
    ledger_invoice_id: str | None
    review_id: str | None
    extraction_method: str | None
    attempt_number: int | None
    retry_of: str | None
    original_run_id: str | None
    error_code: str | None
    error_stage: str | None
    error_message: str | None
    duration_ms: int | None
    policy_version: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # --- display enrichment (from the run's extraction, ledger row and text stage; None until available)
    invoice_number: str | None = None
    vendor_name: str | None = None
    vendor_id: str | None = None
    po_id: str | None = None
    grand_total: str | None = None
    currency: str | None = None
    document_type: str | None = None


class EventOut(BaseModel):
    event_id: int
    run_id: str
    sequence: int | None
    stage: str
    display_name: str
    status: str
    timestamp: datetime
    duration_ms: int | None
    summary: str | None
    results: dict[str, Any] | None
    evidence: list = []
    warnings: list = []
    errors: list = []
    terminal: bool


class EventPage(BaseModel):
    run_id: str
    run_status: str
    terminal: bool = Field(description="True once the run reached COMPLETED / FAILED / INTERRUPTED and its "
                                       "terminal event is recorded: stop polling")
    events: list[EventOut]
    next_after: int = Field(description="Pass as ?after= (or Last-Event-ID) to receive only newer events")


class ReviewActionOut(BaseModel):
    id: int
    action: str
    actor: str
    notes: str | None
    details: dict[str, Any] | None
    run_id: str | None
    created_at: datetime


class ReviewOut(BaseModel):
    review_id: str
    status: str
    category: str
    primary_reason_code: str
    reason_codes: list[str]
    invoice_id: str | None
    run_id: str | None
    document_id: str | None
    vendor_id: str | None
    vendor_name: str | None
    invoice_number: str | None
    po_id: str | None
    suggested_po_id: str | None
    candidate_po_ids: list[str] = []
    grand_total: MoneyStr | None
    currency: str | None
    recommended_action: str | None
    resolution: str | None
    resolution_notes: str | None
    superseded_by: str | None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class ReviewDetail(ReviewOut):
    actions: list[ReviewActionOut]
    runs: list[RunSummary]
    decision: dict[str, Any] | None = Field(None, description="Explainable decision that opened the review")
    allowed_actions: list[str]


class ReviewActionResult(BaseModel):
    review: ReviewOut
    run_id: str | None = Field(None, description="Run started by this action (revalidation / confirmed PO)")
    message: str


class AuditOut(BaseModel):
    id: int
    entity_type: str
    entity_id: str
    action: str
    actor: str
    run_id: str | None
    details: dict[str, Any] | None
    created_at: datetime


class MetricValue(BaseModel):
    value: Any
    numerator: Any | None = None
    denominator: Any | None = None
    definition: str
