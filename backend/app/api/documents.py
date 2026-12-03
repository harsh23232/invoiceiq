"""Document ingestion + text-extraction endpoints (Phase 2).

Handlers are plain `def`, so FastAPI runs them in its worker thread pool: blocking PyMuPDF /
Tesseract work never blocks the asyncio event loop. LOCAL DEVELOPMENT ONLY - there is no
authentication yet, so do not expose these endpoints publicly.
"""
from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, File, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.api.deps import SessionDep
from app.api.errors import AppError, ConflictError, NotFoundError
from app.models import Document, ExtractionAttempt
from app.schemas.common import Page
from app.schemas.document import (AttemptSummaryOut, DocumentOut, ExtractionOut, OcrHealthOut, PageExtractionOut,
                                  UploadOut)
from app.services.document_ingestion import IngestionError, ingest_pdf
from app.services.document_processor import (COORDINATE_SPACE, DocumentNotFoundError, DocumentProcessor,
                                             ExtractionConflictError)
from app.utils.file_utils import UnsafePathError, document_file, is_uuid, resolve_inside

router = APIRouter(prefix="/api/documents", tags=["documents"])
DocStatus = Literal["UPLOADED", "PROCESSING", "COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED"]


def _processor(request: Request) -> DocumentProcessor:
    return request.app.state.document_processor


def _get_document(session, document_id: str) -> Document:
    doc = session.get(Document, document_id) if is_uuid(document_id) else None
    if doc is None:
        raise NotFoundError(f"Document '{document_id}' not found")
    return doc


def _document_out(session, doc: Document, cls=DocumentOut, **extra):
    n = session.scalar(select(func.count()).select_from(ExtractionAttempt)
                       .where(ExtractionAttempt.document_id == doc.document_id)) or 0
    return cls(document_id=doc.document_id, original_filename=doc.original_filename, document_hash=doc.sha256,
               file_size_bytes=doc.size_bytes, page_count=doc.page_count, document_type=doc.document_type,
               processing_status=doc.processing_status, has_text_layer=doc.has_text_layer,
               uploaded_at=doc.uploaded_at, processed_at=doc.processed_at, extraction_attempts=n,
               file_url=f"/api/documents/{doc.document_id}/file", **extra)


def _f(d):
    return float(d) if d is not None else None


def _extraction_out(request: Request, a: ExtractionAttempt, include_layout: bool) -> ExtractionOut:
    layout_pages = {}
    if include_layout and a.layout_ref:
        try:
            path = resolve_inside(request.app.state.settings.storage_dir, a.layout_ref)
            layout_pages = {p["page_number"]: p for p in json.loads(path.read_text(encoding="utf-8"))["pages"]}
        except (OSError, ValueError, KeyError, UnsafePathError):
            layout_pages = {}
    doc = a.document
    return ExtractionOut(
        attempt_id=a.attempt_id, attempt_number=a.attempt_number, document_id=doc.document_id,
        original_filename=doc.original_filename, document_hash=doc.sha256, document_type=a.document_type,
        extraction_method=a.extraction_method, status=a.status, page_count=a.page_count, raw_text=a.raw_text,
        cleaned_text=a.cleaned_text, quality=a.quality, ocr_confidence=_f(a.ocr_confidence),
        warnings=a.warnings or [], error_code=a.error_code, error_message=a.error_message,
        processing_duration_ms=a.duration_ms, started_at=a.started_at, processed_at=a.finished_at,
        engine_info=a.engine_info, coordinate_space=COORDINATE_SPACE if include_layout else None,
        pages=[PageExtractionOut(
            page_number=p.page_number, page_type=p.page_type, extraction_method=p.extraction_method,
            classification_reason=p.classification_reason, classification_metrics=p.classification_metrics,
            raw_text=p.raw_text, cleaned_text=p.cleaned_text, character_count=p.character_count,
            word_count=p.word_count, ocr_confidence=_f(p.ocr_confidence), quality=p.quality,
            quality_score=p.quality_score, warnings=p.warnings or [],
            preprocessing_operations=p.preprocessing_operations or [], ocr_attempts=p.ocr_attempts or [],
            width_pt=p.width_pt, height_pt=p.height_pt, rotation=p.rotation, processing_duration_ms=p.duration_ms,
            error_message=p.error_message, layout=layout_pages.get(p.page_number) if include_layout else None)
            for p in a.pages])


def _load_attempt(session, attempt_id: str) -> ExtractionAttempt:
    return session.scalars(select(ExtractionAttempt).where(ExtractionAttempt.attempt_id == attempt_id)
                           .options(selectinload(ExtractionAttempt.pages),
                                    selectinload(ExtractionAttempt.document))).one()


# ----------------------------------------------------------------------------- routes
@router.get("/ocr-health", response_model=OcrHealthOut)
def ocr_health(request: Request):
    return OcrHealthOut(**_processor(request).engine.health())


@router.post("/upload", response_model=UploadOut, status_code=status.HTTP_201_CREATED)
def upload_document(request: Request, session: SessionDep, file: UploadFile = File(...)):
    settings = request.app.state.settings
    declared_len = request.headers.get("content-length")
    if declared_len and declared_len.isdigit() and int(declared_len) > settings.max_upload_bytes + 64 * 1024:
        raise AppError(f"The file exceeds the {settings.max_upload_size_mb:g} MB limit.",
                       status_code=413, code="FILE_TOO_LARGE")
    try:
        result = ingest_pdf(session, settings, file.file, file.filename, file.content_type)
    except IngestionError as exc:
        raise AppError(exc.message, status_code=exc.status_code, code=exc.code) from exc
    note = (f"Identical file bytes were uploaded before ({len(result.same_hash_document_ids)} document(s)). "
            "This is a technical fingerprint only, not a duplicate-invoice decision."
            if result.same_hash_document_ids else None)
    return _document_out(session, result.document, UploadOut,
                         same_hash_document_ids=result.same_hash_document_ids, note=note)


@router.get("", response_model=Page[DocumentOut])
def list_documents(session: SessionDep, status: DocStatus | None = None,
                   limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
    where = [Document.processing_status == status] if status else []
    total = session.scalar(select(func.count()).select_from(Document).where(*where)) or 0
    docs = session.scalars(select(Document).where(*where).order_by(Document.uploaded_at.desc())
                           .limit(limit).offset(offset))
    return Page[DocumentOut](items=[_document_out(session, d) for d in docs], total=total, limit=limit, offset=offset)


@router.get("/{document_id}", response_model=DocumentOut)
def get_document(document_id: str, session: SessionDep):
    return _document_out(session, _get_document(session, document_id))


def _run(request: Request, session, document_id: str, reprocess: bool, include_layout: bool) -> ExtractionOut:
    _get_document(session, document_id)
    try:
        attempt_id = _processor(request).process(document_id, reprocess=reprocess)
    except DocumentNotFoundError as exc:
        raise NotFoundError(f"Document '{document_id}' not found") from exc
    except ExtractionConflictError as exc:
        raise ConflictError(str(exc)) from exc
    session.expire_all()
    return _extraction_out(request, _load_attempt(session, attempt_id), include_layout)


@router.post("/{document_id}/process", response_model=ExtractionOut)
def process_document(document_id: str, request: Request, session: SessionDep, include_layout: bool = False):
    """Run the extraction pipeline once. 409 if already processed (use /reprocess) or in progress.
    A technical extraction failure is returned as status=FAILED, not as an HTTP error."""
    return _run(request, session, document_id, False, include_layout)


@router.post("/{document_id}/reprocess", response_model=ExtractionOut)
def reprocess_document(document_id: str, request: Request, session: SessionDep, include_layout: bool = False):
    """Create a NEW extraction attempt; earlier attempts are kept unchanged."""
    return _run(request, session, document_id, True, include_layout)


@router.get("/{document_id}/extraction", response_model=ExtractionOut)
def get_extraction(document_id: str, request: Request, session: SessionDep, include_layout: bool = False,
                   attempt_number: int | None = Query(None, ge=1)):
    """Latest COMPLETED / COMPLETED_WITH_WARNINGS attempt (or a specific attempt_number)."""
    _get_document(session, document_id)
    stmt = (select(ExtractionAttempt).where(ExtractionAttempt.document_id == document_id)
            .options(selectinload(ExtractionAttempt.pages), selectinload(ExtractionAttempt.document)))
    if attempt_number is not None:
        stmt = stmt.where(ExtractionAttempt.attempt_number == attempt_number)
    else:
        stmt = stmt.where(ExtractionAttempt.status.in_(("COMPLETED", "COMPLETED_WITH_WARNINGS")))
    a = session.scalars(stmt.order_by(ExtractionAttempt.attempt_number.desc())).first()
    if a is None:
        raise NotFoundError("No completed extraction for this document"
                            if attempt_number is None else f"Attempt {attempt_number} not found",
                            details={"see": f"/api/documents/{document_id}/extractions"})
    return _extraction_out(request, a, include_layout)


@router.get("/{document_id}/extractions", response_model=list[AttemptSummaryOut])
def list_extractions(document_id: str, session: SessionDep):
    """Full attempt history (including FAILED attempts), oldest first."""
    _get_document(session, document_id)
    return [AttemptSummaryOut(attempt_id=a.attempt_id, attempt_number=a.attempt_number, status=a.status,
                              document_type=a.document_type, extraction_method=a.extraction_method,
                              quality=a.quality, ocr_confidence=_f(a.ocr_confidence), warnings=a.warnings or [],
                              error_code=a.error_code, started_at=a.started_at, processed_at=a.finished_at,
                              processing_duration_ms=a.duration_ms)
            for a in session.scalars(select(ExtractionAttempt).where(ExtractionAttempt.document_id == document_id)
                                     .order_by(ExtractionAttempt.attempt_number))]


@router.get("/{document_id}/file", response_class=FileResponse)
def get_document_file(document_id: str, request: Request, session: SessionDep):
    doc = _get_document(session, document_id)
    try:
        path = document_file(request.app.state.settings.storage_dir, doc.storage_path)
    except UnsafePathError as exc:
        raise AppError("Stored document reference is invalid", status_code=500, code="STORAGE_ERROR") from exc
    if not path.is_file():
        raise NotFoundError("Stored PDF file is missing")
    safe_name = "".join(c for c in doc.original_filename if c.isalnum() or c in "._- ")[:120] or "document.pdf"
    return FileResponse(path, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{safe_name}"',
                                 "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
