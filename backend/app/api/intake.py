"""E-mail intake API. LOCAL DEVELOPMENT ONLY (no authentication)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Request, UploadFile
from sqlalchemy import select

from app.api.deps import SessionDep
from app.api.errors import AppError
from app.models import AuditEvent
from app.services.intake import EmailIntakeError

router = APIRouter(prefix="/api/intake", tags=["intake"])


@router.post("/email")
def intake_email(request: Request, file: UploadFile = File(..., description="An e-mail saved as .eml")) -> dict[str, Any]:
    """Process an e-mail: each PDF attachment becomes a processing run (same pipeline as an upload).
    Re-submitting the same e-mail returns the existing runs instead of processing again."""
    raw = file.file.read(request.app.state.settings.max_upload_bytes * 2 + 1)
    try:
        res = request.app.state.email_intake.ingest(raw, "upload")
    except EmailIntakeError as exc:
        raise AppError(str(exc), status_code=422, code="INVALID_EMAIL") from exc
    return {**res.__dict__, "attachments": [a.__dict__ for a in res.attachments]}


@router.get("/email/status")
def intake_status(request: Request) -> dict[str, Any]:
    """Which e-mail sources are active. Credentials are never returned."""
    return request.app.state.email_poller.status


@router.get("/email/recent")
def intake_recent(session: SessionDep, limit: int = 20) -> list[dict[str, Any]]:
    rows = session.scalars(select(AuditEvent).where(AuditEvent.entity_type == "email")
                           .order_by(AuditEvent.id.desc()).limit(max(1, min(limit, 100))))
    return [{"id": e.id, "message_key": e.entity_id, "action": e.action, "channel": e.actor, "details": e.details,
             "received_at": e.created_at} for e in rows]
