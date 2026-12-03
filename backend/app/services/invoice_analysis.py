"""Compatibility module: the pipeline now lives in app.services.workflow (Phase 9 orchestrator).

InvoiceAnalyzer keeps its Phase 3-8 API (analyze / run_view / matcher / recorder / extractor) so existing
callers, scripts and tests keep working; it IS the workflow orchestrator.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.services.vendor_verification import VendorVerificationResult
from app.services.workflow import (ANALYSIS_STAGE_IDS, STAGE_IDS, AnalysisConflictError,  # noqa: F401
                                   AnalysisNotFoundError, WorkflowOrchestrator)

InvoiceAnalyzer = WorkflowOrchestrator


def vendor_from_id(session: Session, vendor_id: str) -> VendorVerificationResult | None:
    """Helper for the dry-run PO-match endpoint: treat a known vendor id as verified."""
    from app.models import Vendor
    v = session.get(Vendor, vendor_id)
    if v is None:
        return None
    return VendorVerificationResult(identity_status="VERIFIED", vendor_id=v.vendor_id, legal_name=v.legal_name,
                                    vendor_status=v.vendor_status, match_method="PROVIDED_VENDOR_ID")
