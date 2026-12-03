"""Loads and structurally validates data/master/ap_policy.json.

The file is read as-is: no defaults are injected and rule names/values are preserved.
Numbers are parsed as Decimal. The policy hash is sha256 over canonical JSON (sorted keys,
no whitespace), so it is stable regardless of file formatting.
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError, field_validator, model_validator

from app.models.reference import INVOICE_STATUSES
from app.utils.timeutil import utcnow

EXPECTED_PRIORITY = ["REJECT", "HOLD", "APPROVE_WITH_NOTE", "APPROVE"]


class PolicyError(RuntimeError):
    """The policy file is missing, unreadable or structurally invalid."""


def _to_decimal(v: Any) -> Decimal:
    if isinstance(v, (float, bool)):
        raise ValueError("use a decimal string, not a float")
    try:
        d = Decimal(str(v))
    except InvalidOperation as exc:
        raise ValueError(f"not a decimal: {v!r}") from exc
    if not d.is_finite() or d < 0:
        raise ValueError(f"must be a finite non-negative decimal: {v!r}")
    return d


Dec = Annotated[Decimal, BeforeValidator(_to_decimal)]


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")


class UnitPriceTol(_Open):
    max_pct: Dec
    max_abs_impact_inr: Dec


class QuantityTol(_Open):
    max_cumulative_overage_pct: Dec


class AmountTol(_Open):
    max_pct: Dec
    max_abs_inr: Dec


class Tolerances(_Open):
    unit_price: UnitPriceTol
    quantity: QuantityTol
    invoice_amount: AmountTol
    cumulative_po_amount: dict[str, Any]
    arithmetic_rounding_inr: Dec


class BalanceConsumption(_Open):
    consuming_statuses: list[str]
    non_consuming_statuses: list[str]

    @model_validator(mode="after")
    def _check(self):
        known = set(INVOICE_STATUSES)
        c, n = set(self.consuming_statuses), set(self.non_consuming_statuses)
        if not c or not c <= known or not n <= known or c & n:
            raise ValueError(f"consuming/non-consuming statuses must be disjoint subsets of {sorted(known)}")
        return self


class PartialBilling(_Open):
    balance_consumption: BalanceConsumption


class ApprovalLimits(_Open):
    auto_approve_max_grand_total_inr: Dec


class Tax(_Open):
    standard_rate_pct: Dec


class Extraction(_Open):
    min_field_confidence: Dec

    @field_validator("min_field_confidence")
    @classmethod
    def _unit(cls, v):
        if v > 1:
            raise ValueError("min_field_confidence must be between 0 and 1")
        return v


class Buyer(_Open):
    name: str
    gstin: str
    state_code: str


class ReasonCode(BaseModel):
    code: str
    severity: str
    description: str


class PolicyModel(_Open):
    policy_version: str
    as_of_date: date
    currency: str
    buyer: Buyer
    mandatory_fields: dict[str, Any]
    extraction: Extraction
    tolerances: Tolerances
    partial_billing: PartialBilling
    tax: Tax
    vendor_validation: dict[str, Any]
    po_validation: dict[str, Any]
    po_matching_without_reference: dict[str, Any]
    duplicate_detection: dict[str, Any]
    bundled_invoices: dict[str, Any]
    approval_limits: ApprovalLimits
    decision_priority: list[str]
    reason_codes: list[ReasonCode]

    @model_validator(mode="after")
    def _consistency(self):
        if self.decision_priority != EXPECTED_PRIORITY:
            raise ValueError(f"decision_priority must be {EXPECTED_PRIORITY}")
        codes = [r.code for r in self.reason_codes]
        dupes = sorted({c for c in codes if codes.count(c) > 1})
        if dupes:
            raise ValueError(f"duplicate reason codes: {dupes}")
        bad = sorted({r.severity for r in self.reason_codes} - set(EXPECTED_PRIORITY))
        if bad:
            raise ValueError(f"unknown reason-code severities: {bad}")
        return self


@dataclass(frozen=True)
class LoadedPolicy:
    path: Path
    model: PolicyModel
    sha256: str
    loaded_at: datetime
    _raw: dict = field(repr=False)

    @property
    def version(self) -> str:
        return self.model.policy_version

    @property
    def consuming_statuses(self) -> tuple[str, ...]:
        return tuple(self.model.partial_billing.balance_consumption.consuming_statuses)

    def raw(self) -> dict:
        """Deep copy of the policy exactly as written (Decimals for JSON numbers)."""
        return copy.deepcopy(self._raw)


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def load_policy(path: Path) -> LoadedPolicy:
    path = Path(path)
    if not path.is_file():
        raise PolicyError(f"AP policy file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    except (OSError, UnicodeDecodeError) as exc:
        raise PolicyError(f"Cannot read AP policy {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise PolicyError(f"AP policy {path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise PolicyError(f"AP policy {path} must be a JSON object")
    try:
        model = PolicyModel.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:10])
        raise PolicyError(f"AP policy {path} is invalid: {problems}") from exc
    digest = hashlib.sha256(canonical_json(raw).encode("utf-8")).hexdigest()
    return LoadedPolicy(path=path, model=model, sha256=digest, loaded_at=utcnow(), _raw=raw)
