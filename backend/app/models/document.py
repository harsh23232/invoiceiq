"""Uploaded documents and their (append-only) text-extraction history.

documents            one row per upload (identical bytes uploaded twice -> two rows, same sha256)
extraction_attempts  one row per processing/reprocessing run; never overwritten
page_extractions     one row per page per attempt

Large layout payloads (word/block bounding boxes) are written to
storage/extractions/<document_id>/<attempt_id>.json and referenced by layout_ref.
Technical statuses here are NOT invoice business decisions.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.reference import one_of
from app.utils.money import Percent
from app.utils.timeutil import utcnow

DOCUMENT_TYPES = ("DIGITAL", "SCANNED", "MIXED", "UNREADABLE")
PAGE_TYPES = ("DIGITAL", "SCANNED", "UNREADABLE")
EXTRACTION_METHODS = ("PDF_TEXT", "OCR", "MIXED", "NONE")
PROCESSING_STATUSES = ("UPLOADED", "PROCESSING", "COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED")
ATTEMPT_STATUSES = ("PROCESSING", "COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED")
QUALITIES = ("GOOD", "ACCEPTABLE", "POOR", "FAILED")


class Document(Base):
    __tablename__ = "documents"

    document_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    original_filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(Integer)
    content_type: Mapped[str] = mapped_column(String(100))
    storage_path: Mapped[str] = mapped_column(String(500))  # relative to storage_dir, e.g. documents/<id>.pdf
    page_count: Mapped[int | None] = mapped_column(Integer)
    has_text_layer: Mapped[bool | None] = mapped_column(Boolean)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # --- Phase 2 columns (added to existing databases by app.migrations) ---
    document_type: Mapped[str | None] = mapped_column(String(16))
    processing_status: Mapped[str] = mapped_column(String(32), default="UPLOADED",
                                                   server_default="UPLOADED")
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)

    attempts: Mapped[list["ExtractionAttempt"]] = relationship(
        back_populates="document", order_by="ExtractionAttempt.attempt_number")


class ExtractionAttempt(Base):
    __tablename__ = "extraction_attempts"
    __table_args__ = (
        one_of("extraction_attempts", "status", ATTEMPT_STATUSES),
        Index("uq_attempt_number", "document_id", "attempt_number", unique=True),
        # at most one in-flight attempt per document (prevents overlapping processing)
        Index("uq_one_processing_attempt", "document_id", unique=True,
              sqlite_where=text("status = 'PROCESSING'")),
    )

    attempt_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.document_id", ondelete="CASCADE"),
                                             index=True)
    attempt_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32))
    document_type: Mapped[str | None] = mapped_column(String(16))
    extraction_method: Mapped[str | None] = mapped_column(String(16))
    quality: Mapped[str | None] = mapped_column(String(16))
    ocr_confidence: Mapped[Decimal | None] = mapped_column(Percent())  # mean word conf 0-100 (OCR pages only)
    page_count: Mapped[int | None] = mapped_column(Integer)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    raw_text: Mapped[str | None] = mapped_column(Text)
    cleaned_text: Mapped[str | None] = mapped_column(Text)
    engine_info: Mapped[dict | None] = mapped_column(JSON)   # library/engine versions + OCR config
    layout_ref: Mapped[str | None] = mapped_column(String(500))  # relative to storage_dir
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    duration_ms: Mapped[int | None] = mapped_column(Integer)

    document: Mapped[Document] = relationship(back_populates="attempts")
    pages: Mapped[list["PageExtraction"]] = relationship(
        back_populates="attempt", cascade="all, delete-orphan", order_by="PageExtraction.page_number")


class PageExtraction(Base):
    __tablename__ = "page_extractions"
    __table_args__ = (Index("uq_attempt_page", "attempt_id", "page_number", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    attempt_id: Mapped[str] = mapped_column(ForeignKey("extraction_attempts.attempt_id", ondelete="CASCADE"),
                                            index=True)
    page_number: Mapped[int] = mapped_column(Integer)               # 1-based
    page_type: Mapped[str] = mapped_column(String(16))
    extraction_method: Mapped[str] = mapped_column(String(16))
    classification_reason: Mapped[str] = mapped_column(Text)
    classification_metrics: Mapped[dict] = mapped_column(JSON)
    raw_text: Mapped[str] = mapped_column(Text, default="")
    cleaned_text: Mapped[str] = mapped_column(Text, default="")
    character_count: Mapped[int] = mapped_column(Integer, default=0)
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    ocr_confidence: Mapped[Decimal | None] = mapped_column(Percent())
    quality: Mapped[str] = mapped_column(String(16))
    quality_score: Mapped[int | None] = mapped_column(Integer)   # heuristic 0-100, NOT a probability
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    preprocessing_operations: Mapped[list[str]] = mapped_column(JSON, default=list)
    ocr_attempts: Mapped[list[dict]] = mapped_column(JSON, default=list)
    width_pt: Mapped[float] = mapped_column(Float)
    height_pt: Mapped[float] = mapped_column(Float)
    rotation: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)

    attempt: Mapped[ExtractionAttempt] = relationship(back_populates="pages")
