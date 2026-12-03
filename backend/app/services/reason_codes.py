"""Reason code -> severity, taken from ap_policy.json (decision_priority + reason_codes order).

A few pipeline-internal codes that policy v2.0.0 does not define are mapped here explicitly
(the policy file is immutable seed data and is not edited). They are all HOLD: they ask a
human to look, they never approve or reject on their own.
"""
from __future__ import annotations

from app.services.policy import LoadedPolicy

INTERNAL_CODES = {
    "VENDOR_MATCH_UNCONFIRMED": ("HOLD", "Vendor name only resembles a master vendor (fuzzy); identity not confirmed."),
    "EXTRACTION_FAILED": ("HOLD", "Structured extraction failed; the invoice could not be read into fields."),
    "VALIDATION_INCOMPLETE": ("HOLD", "A check required for approval could not be evaluated (missing or unusable "
                                      "data) and no other rule explains it; never treated as a pass."),
}
SEVERITY_RANK = {"PASS": 0, "APPROVE": 1, "APPROVE_WITH_NOTE": 2, "HOLD": 3, "REJECT": 4}


def severity_of(code: str, policy: LoadedPolicy) -> str:
    for rc in policy.model.reason_codes:
        if rc.code == code:
            return rc.severity
    if code in INTERNAL_CODES:
        return INTERNAL_CODES[code][0]
    raise KeyError(f"Unknown reason code {code!r}")


def summarize(codes: list[str], policy: LoadedPolicy) -> tuple[str, str | None]:
    """(worst severity, primary code). PASS when there are no codes."""
    if not codes:
        return "PASS", None
    order = [rc.code for rc in policy.model.reason_codes] + list(INTERNAL_CODES)
    ranked = sorted(codes, key=lambda c: (-SEVERITY_RANK[severity_of(c, policy)], order.index(c)))
    return severity_of(ranked[0], policy), ranked[0]


def policy_order(policy: LoadedPolicy) -> list[str]:
    return [rc.code for rc in policy.model.reason_codes] + list(INTERNAL_CODES)


def sort_codes(codes, policy: LoadedPolicy) -> list[str]:
    """De-duplicated, in the policy's reason_codes order (the order used for primary-reason selection)."""
    order = policy_order(policy)
    return sorted(dict.fromkeys(codes), key=order.index)
