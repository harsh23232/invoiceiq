"""Document / extraction API schemas. ocr_confidence is a Tesseract engine score (0-100) and
quality_score a heuristic (0-100); neither is a calibrated probability of correctness."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel


class DocumentOut(BaseModel):
    document_id: str
    original_filename: str
    document_hash: str
    file_size_bytes: int
    page_count: int | None
    document_type: str | None
    processing_status: str
    has_text_layer: bool | None
    uploaded_at: datetime
    processed_at: datetime | None
    extraction_attempts: int
    file_url: str


class UploadOut(DocumentOut):
    same_hash_document_ids: list[str]
    note: str | None = None


class PageExtractionOut(BaseModel):
    page_number: int
    page_type: str
    extraction_method: str
    classification_reason: str
    classification_metrics: dict[str, Any]
    raw_text: str
    cleaned_text: str
    character_count: int
    word_count: int
    ocr_confidence: float | None
    quality: str
    quality_score: int | None
    warnings: list[str]
    preprocessing_operations: list[str]
    ocr_attempts: list[dict[str, Any]]
    width_pt: float
    height_pt: float
    rotation: int
    processing_duration_ms: int
    error_message: str | None
    layout: dict[str, Any] | None = None   # blocks/words with bboxes when include_layout=true


class ExtractionOut(BaseModel):
    attempt_id: str
    attempt_number: int
    document_id: str
    original_filename: str
    document_hash: str
    document_type: str | None
    extraction_method: str | None
    status: str
    page_count: int | None
    raw_text: str | None
    cleaned_text: str | None
    quality: str | None
    ocr_confidence: float | None
    warnings: list[str]
    error_code: str | None
    error_message: str | None
    pages: list[PageExtractionOut]
    processing_duration_ms: int | None
    started_at: datetime
    processed_at: datetime | None
    engine_info: dict[str, Any] | None
    coordinate_space: dict[str, Any] | None = None


class AttemptSummaryOut(BaseModel):
    attempt_id: str
    attempt_number: int
    status: str
    document_type: str | None
    extraction_method: str | None
    quality: str | None
    ocr_confidence: float | None
    warnings: list[str]
    error_code: str | None
    started_at: datetime
    processed_at: datetime | None
    processing_duration_ms: int | None


class OcrHealthOut(BaseModel):
    ocr_enabled: bool
    engine: str
    available: bool
    version: str | None
    required_languages: list[str]
    missing_languages: list[str]
    orientation_detection: bool
    configured_via: str
    message: str | None
