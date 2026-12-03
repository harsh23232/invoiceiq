"""Standardised rule results shared by Phases 6-8.

Every business rule returns one RuleResult:
  status    PASS | FAIL | WARNING | NOT_APPLICABLE | NOT_EVALUATED
              WARNING        = passed, but carries a note code (e.g. WITHIN_TOLERANCE)
              NOT_APPLICABLE = the rule does not apply to this invoice (e.g. no PO -> no PO status)
              NOT_EVALUATED  = the rule applies but could not be run (missing data / dependency).
                               It is NEVER counted as a pass: if nothing else holds the invoice,
                               the decision engine adds VALIDATION_INCOMPLETE (HOLD).
  severity  'PASS' or the policy severity of reason_code (from ap_policy.json)
Money and quantities are decimal strings, never floats.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.services.policy import LoadedPolicy
from app.services.reason_codes import severity_of

RuleStatus = Literal["PASS", "FAIL", "WARNING", "NOT_APPLICABLE", "NOT_EVALUATED"]
D2 = Decimal("0.01")


def q2(d: Decimal) -> Decimal:
    return d.quantize(D2, rounding=ROUND_HALF_UP)


def s2(d: Decimal | None) -> str | None:
    """Money / percentage as a 2-dp string."""
    return None if d is None else f"{q2(d):.2f}"


def sq(d: Decimal | None) -> str | None:
    """Quantity without trailing zeros."""
    return None if d is None else format(d.normalize(), "f")


class RuleResult(BaseModel):
    rule_id: str
    name: str
    category: str
    status: RuleStatus
    severity: str = "PASS"
    reason_code: str | None = None
    message: str
    observed: Any = None
    expected: Any = None
    threshold: Any = None
    evidence: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    required_for_approval: bool = True
    policy_version: str

    @property
    def counts_as_pass(self) -> bool:
        return self.status in ("PASS", "WARNING", "NOT_APPLICABLE")


class RuleFactory:
    """Builds RuleResults with the policy version and policy-derived severity filled in."""

    def __init__(self, policy: LoadedPolicy):
        self.policy = policy

    def _make(self, rule_id, name, category, status, message, code=None, **kw) -> RuleResult:
        sev = severity_of(code, self.policy) if code and status in ("FAIL", "WARNING") else "PASS"
        return RuleResult(rule_id=rule_id, name=name, category=category, status=status, severity=sev,
                          reason_code=code if status in ("FAIL", "WARNING") else None, message=message,
                          policy_version=self.policy.version, **kw)

    def passed(self, rule_id, name, category, message, **kw):
        return self._make(rule_id, name, category, "PASS", message, **kw)

    def failed(self, rule_id, name, category, code, message, **kw):
        return self._make(rule_id, name, category, "FAIL", message, code, **kw)

    def warning(self, rule_id, name, category, code, message, **kw):
        return self._make(rule_id, name, category, "WARNING", message, code, **kw)

    def not_applicable(self, rule_id, name, category, message, **kw):
        return self._make(rule_id, name, category, "NOT_APPLICABLE", message, **kw)

    def not_evaluated(self, rule_id, name, category, message, **kw):
        return self._make(rule_id, name, category, "NOT_EVALUATED", message, **kw)
