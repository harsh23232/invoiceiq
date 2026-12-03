#!/usr/bin/env python3
"""Create the runtime SQLite database and import the immutable seed dataset (idempotent).

    python scripts/init_db.py

Re-running is safe: if the same seed is already imported nothing is changed (runtime records
are kept). Any validation/reconciliation error aborts with no partial import.
"""
from __future__ import annotations

import sys

import _bootstrap  # noqa: F401

from app.config import ConfigError, get_settings
from app.database import create_db_engine
from app.services.policy import PolicyError, load_policy
from app.services.seed_import import SeedImportError, initialize_database
from app.utils.security import configure_logging


def print_result(result, settings, policy) -> None:
    print(f"Database : {settings.sqlalchemy_url}")
    print(f"Policy   : v{policy.version}  sha256={policy.sha256}")
    print(f"Seed     : sha256={result.dataset_sha256}")
    print(f"Status   : {result.status.upper()}")
    print("Counts   :")
    for k, v in result.counts.items():
        print(f"  {k:<24} {v}")
    rec = result.reconciliation
    if rec:
        print("Reconciliation (ledger vs seed derived columns):")
        print(f"  POs checked              {rec.pos_checked}  (all match)")
        print(f"  PO lines checked         {rec.lines_checked}  (all match)")
        print(f"  Committed (APPROVED+PAID) {rec.total_committed}")
        print(f"  Excluded HOLD/REJECTED   {', '.join(rec.non_consuming_invoices) or '-'}")


def main() -> int:
    try:
        settings = get_settings()
        configure_logging(settings.log_level)
        settings.validate_paths()
        policy = load_policy(settings.policy_path)
        engine = create_db_engine(settings.sqlalchemy_url)
        result = initialize_database(engine, settings, policy)
    except (ConfigError, PolicyError, SeedImportError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print_result(result, settings, policy)
    return 0


if __name__ == "__main__":
    sys.exit(main())
