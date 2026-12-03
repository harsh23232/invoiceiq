#!/usr/bin/env python3
"""Restore the runtime database to the original seed state (demo mode only).

    python scripts/reset_demo.py --yes                  # drop runtime DB tables, re-import seed
    python scripts/reset_demo.py --yes --purge-files    # also delete stored PDFs + extraction files

Deletes ALL runtime records (processing runs, decisions, runtime invoices) - that is what
"back to seed state" means. Never modifies data/ (CSV, JSON, PDFs).
Refuses unless INVOICEIQ_DEMO_MODE=true and environment != production.
"""
from __future__ import annotations

import argparse
import sys

import _bootstrap  # noqa: F401

from app.config import ConfigError, get_settings
from app.database import create_db_engine
from app.services.demo_reset import DemoResetError, reset_demo
from app.services.policy import PolicyError, load_policy
from app.services.seed_import import SeedImportError
from app.utils.security import configure_logging
from init_db import print_result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", action="store_true", help="confirm the destructive reset")
    ap.add_argument("--purge-files", "--purge-uploads", dest="purge_files", action="store_true",
                    help="also delete storage/documents, storage/extractions and storage/temporary")
    args = ap.parse_args()
    try:
        settings = get_settings()
        configure_logging(settings.log_level)
        settings.validate_paths()
        policy = load_policy(settings.policy_path)
        engine = create_db_engine(settings.sqlalchemy_url)
        result = reset_demo(engine, settings, policy, confirm=args.yes, purge_files=args.purge_files)
    except DemoResetError as exc:
        print(f"{exc}", file=sys.stderr)
        return 2
    except (ConfigError, PolicyError, SeedImportError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print("Demo database reset to seed state.")
    print_result(result, settings, policy)
    return 0


if __name__ == "__main__":
    sys.exit(main())
