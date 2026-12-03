"""Restore the runtime database to the seed state (demo mode only).

Drops every runtime table (reference data, ledger, documents, extraction attempts and all
processing records), recreates them and re-imports the immutable seed. Never touches data/.
Stored PDFs / extraction files under storage/{documents,extractions,temporary} are deleted
only when purge_files=True (otherwise they are left on disk, no longer referenced).
"""
from __future__ import annotations

import logging
import shutil

from sqlalchemy import Engine

from app.config import Settings
from app.database import Base
from app.migrations import upgrade_schema
from app.services.policy import LoadedPolicy
from app.services.seed_import import ImportResult, initialize_database

log = logging.getLogger(__name__)


class DemoResetError(RuntimeError):
    pass


def reset_demo(engine: Engine, settings: Settings, policy: LoadedPolicy, *, confirm: bool,
               purge_files: bool = False) -> ImportResult:
    if settings.environment == "production":
        raise DemoResetError("Refused: demo reset is never allowed in production")
    if not settings.demo_mode:
        raise DemoResetError("Refused: INVOICEIQ_DEMO_MODE is false")
    if not confirm:
        raise DemoResetError("Refused: confirmation required (pass --yes)")

    if purge_files:
        storage = settings.storage_dir.resolve()
        dataset = settings.dataset_dir.resolve()
        for d in settings.runtime_file_dirs:
            target = d.resolve()
            if storage not in target.parents or target == dataset or dataset in target.parents:
                raise DemoResetError(f"Refused: {target} is not inside storage dir {storage}")
        for d in settings.runtime_file_dirs:
            if d.exists():
                shutil.rmtree(d)
                log.info("Removed runtime files in %s", d)

    log.warning("Dropping all runtime tables and re-importing the seed dataset")
    upgrade_schema(engine)          # make sure every current table is known before dropping
    Base.metadata.drop_all(engine)
    return initialize_database(engine, settings, policy)
