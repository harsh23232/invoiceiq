from __future__ import annotations

import json
from decimal import Decimal

import pytest

from app.config import PROJECT_ROOT, ConfigError
from app.main import create_app
from app.services.policy import PolicyError, load_policy
from conftest import make_settings

POLICY = PROJECT_ROOT / "data" / "master" / "ap_policy.json"


def write(tmp_path, obj_or_text):
    p = tmp_path / "policy.json"
    p.write_text(obj_or_text if isinstance(obj_or_text, str) else json.dumps(obj_or_text), encoding="utf-8")
    return p


def raw():
    return json.loads(POLICY.read_text(encoding="utf-8"))


def test_loads_actual_policy_values(policy):
    m = policy.model
    assert policy.version == "2.0.0"
    assert m.tolerances.unit_price.max_pct == Decimal("2.00")
    assert m.tolerances.invoice_amount.max_abs_inr == Decimal("10000.00")
    assert m.tolerances.quantity.max_cumulative_overage_pct == Decimal("5.00")
    assert m.approval_limits.auto_approve_max_grand_total_inr == Decimal("1000000.00")
    assert m.decision_priority == ["REJECT", "HOLD", "APPROVE_WITH_NOTE", "APPROVE"]
    assert len(policy.sha256) == 64


def test_raw_policy_preserved_exactly(policy):
    assert policy.raw() == json.loads(POLICY.read_text(encoding="utf-8"), parse_float=Decimal)


def test_hash_is_deterministic_and_format_independent(tmp_path, policy):
    p = write(tmp_path, json.dumps(raw(), indent=7, sort_keys=False))
    assert load_policy(p).sha256 == policy.sha256 == load_policy(POLICY).sha256
    changed = raw()
    changed["approval_limits"]["auto_approve_max_grand_total_inr"] = "999999.00"
    assert load_policy(write(tmp_path, changed)).sha256 != policy.sha256


@pytest.mark.parametrize("mutate, match", [
    (lambda r: r.pop("tolerances"), "tolerances"),
    (lambda r: r["tolerances"]["unit_price"].update(max_pct="two"), "not a decimal"),
    (lambda r: r["tolerances"]["unit_price"].update(max_pct="-1"), "non-negative"),
    (lambda r: r["reason_codes"].append(dict(r["reason_codes"][0])), "duplicate reason codes"),
    (lambda r: r.update(decision_priority=["HOLD", "REJECT", "APPROVE_WITH_NOTE", "APPROVE"]), "decision_priority"),
    (lambda r: r["partial_billing"]["balance_consumption"].update(consuming_statuses=["APPROVED", "HOLD"]), "disjoint"),
    (lambda r: r["extraction"].update(min_field_confidence="1.5"), "between 0 and 1"),
])
def test_invalid_policy_rejected(tmp_path, mutate, match):
    r = raw()
    mutate(r)
    with pytest.raises(PolicyError, match=match):
        load_policy(write(tmp_path, r))


def test_json_numbers_are_parsed_exactly(tmp_path):
    r = raw()
    r["tolerances"]["unit_price"]["max_pct"] = 0.1  # bare JSON number, never becomes a binary float
    p = tmp_path / "num.json"
    p.write_text(json.dumps(r), encoding="utf-8")
    assert load_policy(p).model.tolerances.unit_price.max_pct == Decimal("0.1")


def test_malformed_and_missing_policy(tmp_path):
    with pytest.raises(PolicyError, match="not valid JSON"):
        load_policy(write(tmp_path, "{not json"))
    with pytest.raises(PolicyError, match="must be a JSON object"):
        load_policy(write(tmp_path, "[1, 2]"))
    with pytest.raises(PolicyError, match="not found"):
        load_policy(tmp_path / "nope.json")


def test_app_fails_fast_on_bad_policy_or_paths(tmp_path):
    with pytest.raises(PolicyError):
        create_app(make_settings(tmp_path, policy_path=write(tmp_path, "{}")))
    with pytest.raises(ConfigError, match="policy file not found"):
        create_app(make_settings(tmp_path, policy_path=tmp_path / "missing.json"))
