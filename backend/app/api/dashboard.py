"""Phase 9 dashboard and system-status APIs: live database aggregates with documented definitions."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from app import __version__
from app.api.deps import SessionDep
from app.api.workflow import enrich_runs, run_summary
from app.models import ProcessingRun
from app.schemas.workflow import RunSummary
from app.services import dashboard as dash
from app.services.structured_extraction import provider_health
from app.utils.timeutil import utcnow

router = APIRouter(prefix="/api", tags=["dashboard & system"])


@router.get("/dashboard/summary")
def dashboard_summary(request: Request, session: SessionDep) -> dict[str, Any]:
    """Headline metrics. Each metric is {value, numerator, denominator, definition}."""
    return dash.summary(session, request.app.state.balances.consuming)


@router.get("/dashboard/activity")
def dashboard_activity(session: SessionDep, days: int = Query(14, ge=1, le=366)) -> dict[str, Any]:
    return dash.activity(session, days)


@router.get("/dashboard/decision-distribution")
def dashboard_decisions(session: SessionDep) -> dict[str, Any]:
    return dash.decision_distribution(session)


@router.get("/dashboard/exceptions")
def dashboard_exceptions(session: SessionDep) -> dict[str, Any]:
    return dash.exceptions(session)


@router.get("/dashboard/recent-runs", response_model=list[RunSummary])
def dashboard_recent_runs(session: SessionDep, limit: int = Query(10, ge=1, le=100)):
    runs = list(session.scalars(select(ProcessingRun).order_by(ProcessingRun.created_at.desc()).limit(limit)))
    extra = enrich_runs(session, runs)
    return [run_summary(r, extra.get(r.run_id)) for r in runs]


@router.get("/system/status")
def system_status(request: Request, session: SessionDep) -> dict[str, Any]:
    st, policy = request.app.state, request.app.state.policy
    counts = dict(session.execute(select(ProcessingRun.status, func.count()).group_by(ProcessingRun.status)).all())
    ocr = st.document_processor.engine.health()
    return {
        "app": st.settings.app_name, "version": __version__, "environment": st.settings.environment,
        "started_at": st.started_at, "uptime_seconds": int((utcnow() - st.started_at).total_seconds()),
        "policy": {"version": policy.version, "sha256": policy.sha256},
        "extraction": provider_health(st.settings),
        "ocr": {"enabled": ocr["ocr_enabled"], "available": ocr["available"], "version": ocr["version"]},
        "executor": st.run_executor.stats(),
        "runs_by_status": counts,
        "recovered_at_startup": {"count": len(st.recovered_runs), "run_ids": st.recovered_runs[:50],
                                 "note": "Runs left QUEUED/RUNNING by a previous process, marked INTERRUPTED"},
        "authentication": (f"HTTP Basic (single shared demo login, user '{st.settings.access_user}'); no per-user accounts or roles"
                           if st.settings.access_password else ("None: public demo on synthetic data; no user accounts or roles"
                           if st.settings.environment == "production" else "NONE - local development only")),
        "limits": {"max_upload_mb": st.settings.max_upload_size_mb, "max_pdf_pages": st.settings.max_pdf_pages,
                   "accepted_types": ["application/pdf"]},
        "demo_mode": st.settings.demo_mode,
        "database": _database_status(session),
        "storage": _storage_status(st.settings),
        "demo_reset": {"available_via_api": False,
                       "instructions": "Stop the server, then run: python scripts/reset_demo.py --yes --purge-files "
                                       "(refused unless INVOICEIQ_DEMO_MODE=true and environment != production)"},
    }


def _database_status(session) -> dict:
    from sqlalchemy import text
    try:
        session.execute(text("SELECT 1"))
        return {"connected": True}
    except Exception:  # noqa: BLE001
        return {"connected": False}


def _storage_status(settings) -> dict:
    import os
    import shutil
    d = settings.storage_dir
    try:
        usage = shutil.disk_usage(d)
        return {"available": d.is_dir() and os.access(d, os.W_OK), "free_bytes": usage.free,
                "documents_dir_exists": settings.documents_dir.is_dir()}
    except OSError:
        return {"available": False}
