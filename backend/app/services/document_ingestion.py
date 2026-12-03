"""Validated PDF ingestion: stream -> temp file (size-limited, hashed) -> content checks
-> move to storage/documents/<uuid>.pdf -> persist metadata.

Checks never trust the filename or the client MIME type alone: the bytes must start with a
PDF header, open in PyMuPDF, not require a password, and have 1..max_pdf_pages pages.
On any failure the temporary file (and a moved file, if the DB insert fails) is removed.
Identical bytes uploaded twice create two documents with the same sha256 (traceable
submissions); deciding whether that is a financial duplicate is Phase 7's job.
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import pymupdf
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Document
from app.utils.file_utils import new_id, safe_unlink, sanitize_filename

log = logging.getLogger(__name__)

CHUNK = 1024 * 1024
PDF_MAGIC = b"%PDF-"
# Declared types we accept. Anything else is rejected; accepted values are still content-checked.
ACCEPTED_DECLARED_TYPES = {"", "application/pdf", "application/x-pdf", "application/acrobat",
                           "application/octet-stream", "binary/octet-stream"}


class IngestionError(Exception):
    """Upload rejected. status_code/code are mapped straight onto the API error envelope."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code, self.code, self.message = status_code, code, message


@dataclass
class IngestedDocument:
    document: Document
    same_hash_document_ids: list[str]


def _validate_pdf(path: Path, settings: Settings) -> int:
    """Open the PDF without rendering or executing anything; return its page count.
    Opened from memory (size is already capped) so no OS file handle can outlive a failed
    open - on Windows a leaked handle would stop the temp file from being deleted."""
    data = path.read_bytes()
    if PDF_MAGIC not in data[:1024]:
        raise IngestionError(415, "NOT_A_PDF", "The file content is not a PDF (no %PDF- header), "
                                               "regardless of its name or declared type.")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001 - PyMuPDF raises several types
        raise IngestionError(422, "CORRUPTED_PDF", f"The PDF could not be opened: {exc}") from exc
    try:
        if doc.needs_pass:
            raise IngestionError(422, "PASSWORD_PROTECTED",
                                 "The PDF is password-protected. Upload an unprotected copy.")
        if not doc.is_pdf:
            raise IngestionError(415, "NOT_A_PDF", "The file is not a PDF document.")
        n = doc.page_count
        if n == 0:
            raise IngestionError(422, "CORRUPTED_PDF", "The PDF contains no readable pages.")
        if n > settings.max_pdf_pages:
            raise IngestionError(422, "TOO_MANY_PAGES",
                                 f"The PDF has {n} pages; the limit is {settings.max_pdf_pages}.")
        for i in range(n):  # structural check of every page object (no rendering)
            try:
                page = doc.load_page(i)
                _ = page.rect
            except Exception as exc:  # noqa: BLE001
                raise IngestionError(422, "CORRUPTED_PDF", f"Page {i + 1} cannot be read: {exc}") from exc
        return n
    finally:
        doc.close()


def ingest_pdf(session: Session, settings: Settings, stream: BinaryIO, filename: str | None,
               content_type: str | None) -> IngestedDocument:
    declared = (content_type or "").split(";")[0].strip().lower()
    if declared not in ACCEPTED_DECLARED_TYPES:
        raise IngestionError(415, "UNSUPPORTED_MEDIA_TYPE",
                             f"Declared content type '{declared}' is not a PDF type.")
    settings.temporary_dir.mkdir(parents=True, exist_ok=True)
    settings.documents_dir.mkdir(parents=True, exist_ok=True)
    document_id = new_id()
    tmp = settings.temporary_dir / f"{document_id}.part"
    final = settings.documents_dir / f"{document_id}.pdf"
    moved = False
    try:
        digest, size = hashlib.sha256(), 0
        with tmp.open("xb") as out:
            while chunk := stream.read(CHUNK):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise IngestionError(413, "FILE_TOO_LARGE",
                                         f"The file exceeds the {settings.max_upload_size_mb:g} MB limit.")
                digest.update(chunk)
                out.write(chunk)
        if size == 0:
            raise IngestionError(400, "EMPTY_FILE", "The uploaded file is empty.")
        page_count = _validate_pdf(tmp, settings)
        if final.exists():  # uuid4 collision: practically impossible, but never overwrite
            raise IngestionError(500, "STORAGE_CONFLICT", "Storage conflict; please retry the upload.")
        os.replace(tmp, final)
        moved = True
        sha = digest.hexdigest()
        doc = Document(document_id=document_id, original_filename=sanitize_filename(filename),
                       sha256=sha, size_bytes=size, content_type="application/pdf",
                       storage_path=f"documents/{document_id}.pdf", page_count=page_count,
                       processing_status="UPLOADED")
        session.add(doc)
        session.commit()
        same = list(session.scalars(select(Document.document_id).where(
            Document.sha256 == sha, Document.document_id != document_id).order_by(Document.uploaded_at)))
        log.info("Stored document %s (%d bytes, %d pages)", document_id, size, page_count)
        return IngestedDocument(doc, same)
    except Exception:
        session.rollback()
        if moved:
            safe_unlink(final)
        raise
    finally:
        safe_unlink(tmp)


def cleanup_temporary(settings: Settings, older_than_seconds: int = 3600) -> int:
    """Remove abandoned *.part files (e.g. after a crash). Returns the number removed."""
    if not settings.temporary_dir.is_dir():
        return 0
    removed, cutoff = 0, time.time() - older_than_seconds
    for p in settings.temporary_dir.glob("*.part"):
        if p.stat().st_mtime < cutoff:
            safe_unlink(p)
            removed += 1
    return removed
