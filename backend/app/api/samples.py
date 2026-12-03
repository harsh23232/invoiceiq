"""Sample invoices and evaluation reports for the UI. LOCAL DEVELOPMENT ONLY.

Samples: the dataset's invoice PDFs (data/invoices, read-only). Processing a sample copies its bytes
through exactly the same ingestion + workflow as an upload; nothing about the expected outcome is
read or returned (data/tests is never touched here).

Evaluation: serves the JSON reports produced by the evaluation scripts (reports/), if they exist. The
endpoint never computes or invents metrics; with no report it says so.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pymupdf
from fastapi import APIRouter, Header, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.deps import SessionDep
from app.api.errors import NotFoundError
from app.api.workflow import start_processing
from app.config import PROJECT_ROOT
from app.schemas.workflow import ProcessAccepted

router = APIRouter(prefix="/api", tags=["samples & evaluation"])


class SampleOut(BaseModel):
    sample_id: str = Field(description="Path relative to data/invoices")
    filename: str
    label: str
    vendor_hint: str
    group: str
    size_bytes: int
    page_count: int | None
    text_layer: bool | None = Field(description="True if page 1 has a digital text layer; False = image-only (OCR)")


_CACHE: dict[str, SampleOut] = {}


UNSEEN_PREFIX = "unseen/"


def _root(request: Request) -> Path:
    return request.app.state.settings.invoices_dir.resolve()


def _unseen_root() -> Path:
    """Demo invoices in layouts the system was not built against (scripts/generate_demo_inputs.py)."""
    return (PROJECT_ROOT / "demo_inputs" / "unseen").resolve()


def _resolve(request: Request, sample_id: str) -> Path:
    if sample_id.startswith(UNSEEN_PREFIX):
        root, rel = _unseen_root(), sample_id[len(UNSEEN_PREFIX):]
    else:
        root, rel = _root(request), sample_id
    path = (root / rel).resolve()
    if root not in path.parents or path.suffix.lower() != ".pdf" or not path.is_file():
        raise NotFoundError(f"Sample '{sample_id}' not found")
    return path


def _describe(root: Path, path: Path, prefix: str = "") -> SampleOut:
    rel = prefix + path.relative_to(root).as_posix()
    key = f"{rel}:{path.stat().st_mtime_ns}"
    if key in _CACHE:
        return _CACHE[key]
    parts = path.stem.split("_")
    number = parts[1] if len(parts) > 1 and parts[1].isdigit() else "?"
    vendor = parts[2].title() if len(parts) > 2 else path.stem
    resub = "resubmi" in rel
    pages, text = None, None
    try:
        with pymupdf.open(path) as doc:
            pages = doc.page_count
            text = len(doc[0].get_text().strip()) > 40 if pages else None
    except Exception:  # noqa: BLE001 - a broken sample is still listed; processing will report the problem
        pass
    if prefix:
        vendor = parts[1].title() if len(parts) > 1 else path.stem
        label, group = f"New layout {parts[0]} ({' '.join(parts[2:]).replace('-', ' ') or 'invoice'})", "New layouts (not in dataset)"
    else:
        label = f"Invoice {number} ({'corrected version' if resub else 'sample'})"
        group = "Corrected resubmissions" if resub else "Dataset invoices"
    out = SampleOut(sample_id=rel, filename=path.name, label=label, vendor_hint=vendor, group=group,
                    size_bytes=path.stat().st_size, page_count=pages, text_layer=text)
    _CACHE[key] = out
    return out


@router.get("/samples", response_model=list[SampleOut])
def list_samples(request: Request):
    root = _root(request)
    out = [_describe(root, p) for p in sorted(root.rglob("*.pdf"))]
    unseen = _unseen_root()
    if unseen.is_dir():
        out += [_describe(unseen, p, UNSEEN_PREFIX) for p in sorted(unseen.glob("*.pdf"))]
    return out


@router.get("/samples/file", response_class=FileResponse)
def sample_file(request: Request, sample_id: str = Query(..., max_length=200)):
    path = _resolve(request, sample_id)
    return FileResponse(path, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{path.name}"',
                                 "X-Content-Type-Options": "nosniff"})


class SampleProcessIn(BaseModel):
    sample_id: str = Field(max_length=200)
    review_id: str | None = Field(None, max_length=40)


@router.post("/samples/process", response_model=ProcessAccepted, status_code=status.HTTP_202_ACCEPTED)
def process_sample(body: SampleProcessIn, request: Request, session: SessionDep,
                   idempotency_key: str | None = Header(None, max_length=80)):
    """Process a dataset sample through the same ingestion and workflow as an uploaded file."""
    path = _resolve(request, body.sample_id)
    with path.open("rb") as fh:
        return start_processing(request, session, fh, path.name, "application/pdf", review_id=body.review_id,
                                idempotency_key=idempotency_key, source=f"sample:{body.sample_id}")


# ----------------------------------------------------------------------------- evaluation reports
REPORTS = {"decisions": "reports/decisions/evaluation.json",
           "extraction": "reports/invoice_analysis/evaluation.json",
           "document_extraction": "reports/document_extraction/evaluation.json",
           "generalization": "reports/generalization/evaluation.json"}


@router.get("/evaluation")
def evaluation_reports() -> dict[str, Any]:
    """Evaluation reports exactly as written by the evaluation scripts (with file timestamps)."""
    out: dict[str, Any] = {"available": False, "reports": {}}
    for name, rel in REPORTS.items():
        path = PROJECT_ROOT / rel
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            out["reports"][name] = {"error": "unreadable report file", "path": rel}
            continue
        out["reports"][name] = {"path": rel, "generated_at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc),
                                "data": data}
        out["available"] = True
    out["note"] = ("Reports are produced offline by scripts/evaluate_*.py against the dataset's expected outcomes "
                   "(test inputs only). They are displayed as-is; nothing here is computed at runtime.")
    return out
