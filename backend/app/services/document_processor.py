"""Document text-extraction orchestrator.

run_extraction()     pure function: PDF path -> DocumentExtraction (no DB, no FastAPI).
DocumentProcessor    DB-aware wrapper: creates an append-only ExtractionAttempt, runs the
                     pipeline under a concurrency limit, persists pages + layout JSON and
                     updates the document's technical status. Never touches financial data.

Per page: classify -> PDF_TEXT (PyMuPDF) or OCR (Tesseract) -> quality assessment. A failure on
one page is recorded on that page and surfaces as PARTIAL_PAGE_EXTRACTION at document level;
it never makes the whole document look fully successful.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import cv2
import pymupdf
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Document, ExtractionAttempt, PageExtraction
from app.services import extraction_quality as eq
from app.services.ocr_service import OcrTimeoutError, OcrUnavailableError, TesseractEngine
from app.services.pdf_extractor import classify_page, extract_digital
from app.utils.file_utils import UnsafePathError, document_file, new_id, write_json_atomic
from app.utils.timeutil import utcnow

log = logging.getLogger(__name__)

PIPELINE_VERSION = "phase2-1.0"
COORDINATE_SPACE = {
    "unit": "pt", "origin": "top-left", "x": "right", "y": "down",
    "description": "PDF points (1/72 in) in the displayed page space (PyMuPDF page.rect). OCR word "
                   "boxes are mapped back from processed-image pixels via the inverse of "
                   "'transform_render_px_to_processed_px' and 72/render_dpi; 'bbox_px' keeps the "
                   "original processed-image pixel box.",
}


# ============================================================================ result types
@dataclass
class PageResult:
    page_number: int
    page_type: str
    extraction_method: str
    classification_reason: str
    classification_metrics: dict
    width_pt: float
    height_pt: float
    rotation: int
    raw_text: str = ""
    cleaned_text: str = ""
    character_count: int = 0
    word_count: int = 0
    ocr_confidence: float | None = None
    quality: str = "FAILED"
    quality_score: int | None = None
    warnings: list[str] = field(default_factory=list)
    preprocessing_operations: list[str] = field(default_factory=list)
    ocr_attempts: list[dict] = field(default_factory=list)
    duration_ms: int = 0
    error_message: str | None = None
    blank: bool = False
    layout: dict = field(default_factory=dict)
    debug_images: dict = field(default_factory=dict)


@dataclass
class DocumentExtraction:
    document_type: str
    extraction_method: str
    quality: str
    status: str
    warnings: list[str]
    ocr_confidence: float | None
    pages: list[PageResult]
    raw_text: str
    cleaned_text: str
    duration_ms: int
    engine_info: dict


def _dedupe(items):
    seen, out = set(), []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _page_marker(n: int, total: int) -> str:
    return f"--- page {n} of {total} ---"


# ============================================================================ pure pipeline
def _process_page(page: pymupdf.Page, n: int, settings: Settings, engine: TesseractEngine) -> PageResult:
    t0 = time.perf_counter()
    cls = classify_page(page, settings)
    r = PageResult(n, cls.page_type, cls.method, cls.reason, cls.metrics, round(page.rect.width, 2),
                   round(page.rect.height, 2), page.rotation)
    base_layout = {"page_number": n, "width_pt": r.width_pt, "height_pt": r.height_pt, "rotation": r.rotation}
    if cls.method == "PDF_TEXT":
        dp = extract_digital(page)
        r.raw_text, r.cleaned_text = dp.raw_text, eq.light_clean(dp.layout_text)
        qa = eq.assess_page(dp.raw_text, "PDF_TEXT")
        r.preprocessing_operations = ["PYMUPDF_TEXT_LAYER", "READING_ORDER_RECONSTRUCTION", "LIGHT_CLEAN"]
        r.layout = {**base_layout, "source": "text_layer", "blocks": dp.blocks, "words": dp.words}
    elif cls.method == "OCR":
        try:
            o = engine.ocr_page(page)
        except OcrUnavailableError as exc:
            r.extraction_method, r.error_message = "NONE", str(exc)
            r.warnings = [eq.OCR_REQUIRED] + ([] if not settings.ocr_enabled else [eq.OCR_ENGINE_UNAVAILABLE])
            r.duration_ms = int((time.perf_counter() - t0) * 1000)
            return r
        except OcrTimeoutError as exc:
            r.error_message = str(exc)
            r.warnings = [eq.OCR_TIMEOUT]
            r.duration_ms = int((time.perf_counter() - t0) * 1000)
            return r
        r.raw_text, r.cleaned_text, qa = o.raw_text, o.cleaned_text, o.assessment
        r.preprocessing_operations, r.ocr_attempts = o.operations, o.attempts
        r.warnings += o.warnings
        r.debug_images = o.debug_images
        r.layout = {**base_layout, "source": "ocr", "render_dpi": o.render_dpi,
                    "transform_render_px_to_processed_px": o.transform, "selected_ocr_attempt": o.selected_attempt,
                    "blocks": [], "words": o.words}
        if qa.quality == "FAILED":
            r.warnings.append(eq.UNREADABLE_PAGE)
    else:
        r.blank = True
        r.warnings = [eq.BLANK_PAGE]
        r.duration_ms = int((time.perf_counter() - t0) * 1000)
        return r
    r.quality, r.quality_score, r.ocr_confidence = qa.quality, qa.score, qa.ocr_confidence
    r.warnings = _dedupe(r.warnings + qa.warnings)
    st = eq.text_stats(r.cleaned_text)
    r.character_count, r.word_count = st.characters, st.words
    r.duration_ms = int((time.perf_counter() - t0) * 1000)
    return r


def run_extraction(pdf_path: Path, settings: Settings, engine: TesseractEngine) -> DocumentExtraction:
    t0 = time.perf_counter()
    pages: list[PageResult] = []
    with pymupdf.open(pdf_path, filetype="pdf") as doc:
        total = doc.page_count
        for i in range(total):
            try:
                pages.append(_process_page(doc.load_page(i), i + 1, settings, engine))
            except Exception as exc:  # noqa: BLE001 - isolate page failures
                log.exception("Page %d failed", i + 1)
                pages.append(PageResult(i + 1, "UNREADABLE", "NONE", "page processing error", {}, 0.0, 0.0, 0,
                                        warnings=[eq.PAGE_PROCESSING_ERROR],
                                        error_message=f"{type(exc).__name__}: {exc}"[:500]))

    kinds = {p.page_type for p in pages if p.page_type != "UNREADABLE"}
    document_type = "MIXED" if kinds == {"DIGITAL", "SCANNED"} else (kinds.pop() if kinds else "UNREADABLE")
    used = {p.extraction_method for p in pages if p.extraction_method in ("PDF_TEXT", "OCR")
            and p.quality != "FAILED"}
    method = "MIXED" if used == {"PDF_TEXT", "OCR"} else (used.pop() if used else "NONE")
    quality, doc_warnings = eq.combine_document([{"quality": p.quality, "blank": p.blank} for p in pages])
    warnings = _dedupe(doc_warnings + [w for p in pages for w in p.warnings])
    status = "FAILED" if quality == "FAILED" else ("COMPLETED_WITH_WARNINGS" if warnings else "COMPLETED")
    ocr_pages = [p for p in pages if p.ocr_confidence is not None and p.character_count]
    ocr_conf = (round(sum(p.ocr_confidence * p.character_count for p in ocr_pages)
                      / sum(p.character_count for p in ocr_pages), 2) if ocr_pages else None)
    n = len(pages)
    raw = "\n\n".join(f"{_page_marker(p.page_number, n)}\n{p.raw_text}" for p in pages)
    cleaned = "\n\n".join(f"{_page_marker(p.page_number, n)}\n{p.cleaned_text}" for p in pages)
    engine_info = {
        "pipeline_version": PIPELINE_VERSION, "pymupdf": pymupdf.VersionBind,
        "ocr": {"enabled": settings.ocr_enabled, "language": settings.ocr_language, "dpi": settings.ocr_dpi,
                "max_attempts": settings.ocr_max_attempts, "timeout_seconds": settings.ocr_timeout_seconds,
                "tesseract_version": engine.health().get("version") if any(p.extraction_method == "OCR" for p in pages)
                else None},
        "cleaning_operations": eq.CLEANING_OPERATIONS,
    }
    return DocumentExtraction(document_type, method, quality, status, warnings, ocr_conf, pages, raw, cleaned,
                              int((time.perf_counter() - t0) * 1000), engine_info)


# ============================================================================ DB orchestration
class DocumentNotFoundError(LookupError):
    pass


class ExtractionConflictError(RuntimeError):
    pass


class DocumentProcessor:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session],
                 engine: TesseractEngine | None = None):
        self.settings = settings
        self.session_factory = session_factory
        self.engine = engine or TesseractEngine(settings)
        self._slots = threading.BoundedSemaphore(settings.max_concurrent_extractions)

    def _expire_stale(self, session: Session, document_id: str) -> None:
        cutoff = utcnow() - timedelta(minutes=self.settings.processing_stale_minutes)
        for a in session.scalars(select(ExtractionAttempt).where(
                ExtractionAttempt.document_id == document_id, ExtractionAttempt.status == "PROCESSING",
                ExtractionAttempt.started_at < cutoff)):
            a.status, a.error_code, a.finished_at = "FAILED", "ABANDONED", utcnow()
            a.error_message = "Attempt did not finish (process restarted or crashed)."

    def start_attempt(self, document_id: str, *, reprocess: bool) -> tuple[str, Path]:
        with self.session_factory() as s:
            doc = s.get(Document, document_id)
            if doc is None:
                raise DocumentNotFoundError(document_id)
            self._expire_stale(s, document_id)
            attempts = list(s.scalars(select(ExtractionAttempt).where(ExtractionAttempt.document_id == document_id)))
            if any(a.status == "PROCESSING" for a in attempts):
                raise ExtractionConflictError("An extraction for this document is already in progress.")
            if attempts and not reprocess:
                raise ExtractionConflictError("Document already processed; use the reprocess endpoint to "
                                              "create a new extraction attempt.")
            attempt = ExtractionAttempt(attempt_id=new_id(), document_id=document_id,
                                        attempt_number=max((a.attempt_number for a in attempts), default=0) + 1,
                                        status="PROCESSING", warnings=[], started_at=utcnow())
            s.add(attempt)
            doc.processing_status = "PROCESSING"
            try:
                s.commit()
            except IntegrityError as exc:
                s.rollback()
                raise ExtractionConflictError("An extraction for this document is already in progress.") from exc
            try:
                path = document_file(self.settings.storage_dir, doc.storage_path)
            except UnsafePathError:
                path = Path("__invalid_storage_reference__")
            return attempt.attempt_id, path

    def process(self, document_id: str, *, reprocess: bool = False) -> str:
        attempt_id, path = self.start_attempt(document_id, reprocess=reprocess)
        result, error = None, None
        t0 = time.perf_counter()
        with self._slots:
            try:
                if not path.is_file():
                    raise FileNotFoundError("Stored PDF is missing or its storage reference is invalid")
                result = run_extraction(path, self.settings, self.engine)
            except Exception as exc:  # noqa: BLE001 - recorded on the attempt, never swallowed silently
                log.exception("Extraction failed for document %s", document_id)
                error = exc
        self._persist(document_id, attempt_id, result, error, int((time.perf_counter() - t0) * 1000))
        return attempt_id

    def _persist(self, document_id: str, attempt_id: str, result: DocumentExtraction | None,
                 error: Exception | None, duration_ms: int) -> None:
        with self.session_factory() as s:
            a = s.get(ExtractionAttempt, attempt_id)
            doc = s.get(Document, document_id)
            a.finished_at = utcnow()
            a.duration_ms = duration_ms
            if result is None:
                a.status, a.quality, a.extraction_method = "FAILED", "FAILED", "NONE"
                a.error_code = "FILE_MISSING" if isinstance(error, FileNotFoundError) else "PROCESSING_ERROR"
                a.error_message = f"{type(error).__name__}: {error}"[:1000]
                a.warnings = []
            else:
                a.status, a.document_type, a.extraction_method = result.status, result.document_type, result.extraction_method
                a.quality, a.warnings, a.page_count = result.quality, result.warnings, len(result.pages)
                a.ocr_confidence = Decimal(str(result.ocr_confidence)) if result.ocr_confidence is not None else None
                a.raw_text, a.cleaned_text, a.engine_info = result.raw_text, result.cleaned_text, result.engine_info
                if result.status == "FAILED":
                    a.error_code = "NO_USABLE_TEXT"
                    a.error_message = "No page produced usable text: " + ", ".join(result.warnings)
                layout_rel = f"extractions/{document_id}/{attempt_id}.json"
                write_json_atomic(self.settings.storage_dir / layout_rel, {
                    "document_id": document_id, "attempt_id": attempt_id, "coordinate_space": COORDINATE_SPACE,
                    "pages": [p.layout or {"page_number": p.page_number, "words": [], "blocks": []}
                              for p in result.pages]})
                a.layout_ref = layout_rel
                for p in result.pages:
                    a.pages.append(PageExtraction(
                        page_number=p.page_number, page_type=p.page_type, extraction_method=p.extraction_method,
                        classification_reason=p.classification_reason, classification_metrics=p.classification_metrics,
                        raw_text=p.raw_text, cleaned_text=p.cleaned_text, character_count=p.character_count,
                        word_count=p.word_count,
                        ocr_confidence=Decimal(str(p.ocr_confidence)) if p.ocr_confidence is not None else None,
                        quality=p.quality, quality_score=p.quality_score, warnings=p.warnings,
                        preprocessing_operations=p.preprocessing_operations, ocr_attempts=p.ocr_attempts,
                        width_pt=p.width_pt, height_pt=p.height_pt, rotation=p.rotation, duration_ms=p.duration_ms,
                        error_message=p.error_message))
                    for name, img in p.debug_images.items():
                        out = self.settings.extractions_dir / document_id / attempt_id / f"page-{p.page_number}-{name}.png"
                        out.parent.mkdir(parents=True, exist_ok=True)
                        cv2.imwrite(str(out), img)
                doc.document_type = result.document_type
                doc.has_text_layer = any(p.extraction_method == "PDF_TEXT" for p in result.pages)
            doc.processing_status = a.status
            doc.processed_at = a.finished_at
            s.commit()
