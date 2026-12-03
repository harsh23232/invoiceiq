from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel


class DatabaseHealth(BaseModel):
    connected: bool
    initialized: bool
    seed_dataset_sha256: str | None = None
    seed_imported_at: datetime | None = None


class PolicyInfo(BaseModel):
    version: str
    sha256: str


class HealthOut(BaseModel):
    status: str  # "ok" | "degraded"
    app: str
    version: str
    environment: str
    demo_mode: bool
    database: DatabaseHealth
    policy: PolicyInfo


class PolicyOut(BaseModel):
    policy_version: str
    policy_sha256: str
    source: str
    loaded_at: datetime
    policy: dict[str, Any]


class ReferenceSummary(BaseModel):
    vendors: int
    approved_vendors: int
    blocked_vendors: int
    purchase_orders: int
    purchase_orders_by_status: dict[str, int]
    po_lines: int
    historical_invoices: int
    historical_invoices_by_status: dict[str, int]
    historical_invoice_lines: int
    runtime_invoices: int
    seed_dataset_sha256: str | None
    seed_imported_at: datetime | None
