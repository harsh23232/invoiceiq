"""Processing records: runs, stage events, structured extraction, validation results,
decisions and audit events. Document + text-extraction tables live in app.models.document.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.reference import one_of
from app.utils.money import Money, Quantity
from app.utils.timeutil import utcnow

# technical processing status - never a business decision (a REJECTed invoice is a COMPLETED run)
RUN_STATUSES = ("QUEUED", "RUNNING", "COMPLETED", "FAILED", "INTERRUPTED")
STAGE_STATUSES = ("QUEUED", "STARTED", "COMPLETED", "FAILED", "SKIPPED", "WARNING", "INTERRUPTED")
RUN_TRIGGERS = ("UPLOAD", "RETRY", "REVALIDATION", "CORRECTED_INVOICE", "API", "LEGACY")
DECISIONS = ("APPROVE", "APPROVE_WITH_NOTE", "HOLD", "REJECT")
SEVERITIES = ("PASS",) + DECISIONS
DECISION_SOURCES = ("DOCUMENT", "STRUCTURED_INPUT")


class ProcessingRun(Base):
    """One processing attempt of one document. Retries / revalidations are NEW runs linked by
    retry_of / original_run_id; a run is never re-executed."""
    __tablename__ = "processing_runs"
    __table_args__ = (one_of("processing_runs", "status", RUN_STATUSES),)

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.document_id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="QUEUED")
    policy_sha256: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    error_message: Mapped[str | None] = mapped_column(Text)           # user-safe text, never a raw exception
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # --- Phase 9 ---
    original_filename: Mapped[str | None] = mapped_column(String(255))
    trigger: Mapped[str | None] = mapped_column(String(24))           # RUN_TRIGGERS
    decide: Mapped[bool | None] = mapped_column(Boolean)              # False = analysis only (Phases 2-5)
    current_stage: Mapped[str | None] = mapped_column(String(40))
    decision: Mapped[str | None] = mapped_column(String(20))          # set in the SAME transaction as the commitment
    primary_reason_code: Mapped[str | None] = mapped_column(String(40))
    ledger_invoice_id: Mapped[str | None] = mapped_column(String(40), index=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    extraction_method: Mapped[str | None] = mapped_column(String(64))
    policy_version: Mapped[str | None] = mapped_column(String(32))
    retry_of: Mapped[str | None] = mapped_column(String(36), index=True)
    original_run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    attempt_number: Mapped[int | None] = mapped_column(Integer)
    review_id: Mapped[str | None] = mapped_column(String(40), index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), unique=True)
    options: Mapped[dict | None] = mapped_column(JSON)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_stage: Mapped[str | None] = mapped_column(String(40))

    events: Mapped[list["StageEvent"]] = relationship(cascade="all, delete-orphan",
                                                      order_by="StageEvent.event_id")


class StageEvent(Base):
    """Append-only workflow event. (run_id, sequence) is unique: ordered per run and safe to replay
    (the SSE event id is the sequence number)."""
    __tablename__ = "stage_events"
    __table_args__ = (one_of("stage_events", "status", STAGE_STATUSES),
                      Index("uq_stage_events_run_sequence", "run_id", "sequence", unique=True))

    event_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id", ondelete="CASCADE"), index=True)
    stage: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16))
    message: Mapped[str | None] = mapped_column(Text)               # business-friendly summary
    payload: Mapped[dict | None] = mapped_column(JSON)              # intermediate results
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # --- Phase 9 ---
    sequence: Mapped[int | None] = mapped_column(Integer)
    display_name: Mapped[str | None] = mapped_column(String(80))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    evidence: Mapped[list | None] = mapped_column(JSON)
    warnings: Mapped[list | None] = mapped_column(JSON)
    errors: Mapped[list | None] = mapped_column(JSON)


class ExtractedInvoice(Base):
    __tablename__ = "extracted_invoices"

    extracted_invoice_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id", ondelete="CASCADE"),
                                        unique=True)
    extraction_method: Mapped[str] = mapped_column(String(32))  # text_layer | ocr_vision
    invoice_number_raw: Mapped[str | None] = mapped_column(String(64))
    invoice_date: Mapped[date | None] = mapped_column(Date)
    vendor_name_raw: Mapped[str | None] = mapped_column(String(200))
    gstin: Mapped[str | None] = mapped_column(String(15))
    po_reference_raw: Mapped[str | None] = mapped_column(String(32))
    currency: Mapped[str | None] = mapped_column(String(3))
    bank_account_number: Mapped[str | None] = mapped_column(String(34))
    bank_ifsc: Mapped[str | None] = mapped_column(String(11))
    tax_inclusive: Mapped[bool | None] = mapped_column(Boolean)
    subtotal: Mapped[Decimal | None] = mapped_column(Money())
    tax_amount: Mapped[Decimal | None] = mapped_column(Money())
    grand_total: Mapped[Decimal | None] = mapped_column(Money())
    field_confidence: Mapped[dict | None] = mapped_column(JSON)
    raw_payload: Mapped[dict | None] = mapped_column(JSON)          # extractor output exactly as returned
    # --- Phase 3 columns (added to existing databases by app.migrations) ---
    text_attempt_id: Mapped[str | None] = mapped_column(String(36))   # Phase 2 extraction attempt used
    provider: Mapped[str | None] = mapped_column(String(32))          # gemini | openai | rules
    model: Mapped[str | None] = mapped_column(String(100))
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str | None] = mapped_column(String(32))            # COMPLETED[_WITH_WARNINGS] | FAILED
    warnings: Mapped[list | None] = mapped_column(JSON)
    uncertain_fields: Mapped[list | None] = mapped_column(JSON)
    structured_payload: Mapped[dict | None] = mapped_column(JSON)     # normalised StructuredInvoice
    provider_calls: Mapped[list | None] = mapped_column(JSON)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)

    line_items: Mapped[list["ExtractedLineItem"]] = relationship(
        cascade="all, delete-orphan", order_by="ExtractedLineItem.line_no")


class ExtractedLineItem(Base):
    __tablename__ = "extracted_line_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    extracted_invoice_id: Mapped[int] = mapped_column(
        ForeignKey("extracted_invoices.extracted_invoice_id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(300))
    hsn_sac: Mapped[str | None] = mapped_column(String(8))
    quantity: Mapped[Decimal | None] = mapped_column(Quantity())
    unit_of_measure: Mapped[str | None] = mapped_column(String(16))
    unit_price: Mapped[Decimal | None] = mapped_column(Money())
    amount: Mapped[Decimal | None] = mapped_column(Money())
    # --- Phase 3 columns ---
    item_code: Mapped[str | None] = mapped_column(String(64))
    source_verified: Mapped[bool | None] = mapped_column(Boolean)
    raw_values: Mapped[dict | None] = mapped_column(JSON)


class ValidationResult(Base):
    __tablename__ = "validation_results"
    __table_args__ = (one_of("validation_results", "severity", SEVERITIES),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id", ondelete="CASCADE"), index=True)
    check_name: Mapped[str] = mapped_column(String(64))       # stage summary name or rule id (R-...)
    passed: Mapped[bool] = mapped_column(Boolean)
    reason_code: Mapped[str | None] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(String(20))
    details: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # --- Phase 8 ---
    status: Mapped[str | None] = mapped_column(String(16))     # PASS | FAIL | WARNING | NOT_APPLICABLE | NOT_EVALUATED


class Decision(Base):
    """Final, policy-driven decision. One per processing run (document submissions) or per
    idempotency key (structured-input submissions)."""
    __tablename__ = "decisions"
    __table_args__ = (one_of("decisions", "decision", DECISIONS),
                      one_of("decisions", "source", DECISION_SOURCES))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("processing_runs.run_id", ondelete="CASCADE"),
                                               unique=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), unique=True)
    source: Mapped[str] = mapped_column(String(24), default="DOCUMENT")
    document_id: Mapped[str | None] = mapped_column(String(36), index=True)
    decision: Mapped[str] = mapped_column(String(20))
    primary_reason_code: Mapped[str] = mapped_column(String(40))
    reason_codes: Mapped[list[str]] = mapped_column(JSON)
    explanation: Mapped[str] = mapped_column(Text)
    recommended_action: Mapped[str | None] = mapped_column(Text)
    policy_version: Mapped[str | None] = mapped_column(String(32))
    policy_sha256: Mapped[str] = mapped_column(String(64))
    invoice_id: Mapped[str | None] = mapped_column(ForeignKey("invoice_records.invoice_id"))
    payload: Mapped[dict | None] = mapped_column(JSON)        # full explainable decision output
    decided_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditEvent(Base):
    """Append-only audit trail (the application never updates or deletes rows)."""
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(64), default="system")
    details: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    run_id: Mapped[str | None] = mapped_column(String(36), index=True)   # Phase 9: related run


REVIEW_STATUSES = ("OPEN", "AWAITING_CORRECTION", "RESOLVED", "SUPERSEDED")
REVIEW_ACTIONS = ("CREATED", "NOTE", "CONFIRM_PO", "REQUEST_CORRECTION", "EXTERNAL_VERIFICATION", "REJECT",
                  "REVALIDATE", "CORRECTED_INVOICE", "RUN_DECIDED", "SUPERSEDED")


class Review(Base):
    """Manual-review case for a HOLD decision. Reviewers add evidence, confirm a PO, request / upload a
    corrected invoice, revalidate or reject - they never approve directly: an approval only ever comes
    from a fresh deterministic run."""
    __tablename__ = "reviews"
    __table_args__ = (one_of("reviews", "status", REVIEW_STATUSES),)

    review_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    invoice_id: Mapped[str | None] = mapped_column(ForeignKey("invoice_records.invoice_id"), index=True)
    run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    document_id: Mapped[str | None] = mapped_column(String(36), index=True)
    decision_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="OPEN", index=True)
    category: Mapped[str] = mapped_column(String(40))
    primary_reason_code: Mapped[str] = mapped_column(String(40))
    reason_codes: Mapped[list] = mapped_column(JSON)
    vendor_id: Mapped[str | None] = mapped_column(String(16))
    vendor_name: Mapped[str | None] = mapped_column(String(200))
    invoice_number: Mapped[str | None] = mapped_column(String(64))
    po_id: Mapped[str | None] = mapped_column(String(16))
    suggested_po_id: Mapped[str | None] = mapped_column(String(16))
    candidate_po_ids: Mapped[list | None] = mapped_column(JSON)
    grand_total: Mapped[Decimal | None] = mapped_column(Money())
    currency: Mapped[str | None] = mapped_column(String(3))
    recommended_action: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(String(40))
    resolution_notes: Mapped[str | None] = mapped_column(Text)
    superseded_by: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)

    actions: Mapped[list["ReviewAction"]] = relationship(order_by="ReviewAction.id", cascade="all, delete-orphan")


class ReviewAction(Base):
    """Append-only history of what reviewers (and the system) did on a review."""
    __tablename__ = "review_actions"
    __table_args__ = (one_of("review_actions", "action", REVIEW_ACTIONS),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    review_id: Mapped[str] = mapped_column(ForeignKey("reviews.review_id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(64), default="reviewer")
    notes: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JSON)
    run_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
