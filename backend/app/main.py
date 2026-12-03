"""FastAPI application factory.

Run (from backend/):  uvicorn app.main:create_app --factory --reload
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import inspect

from app import __version__
from app.api.errors import register_exception_handlers
from app.api.analysis import router as analysis_router
from app.api.decisions import router as decisions_router
from app.api.dashboard import router as dashboard_router
from app.api.documents import router as documents_router
from app.api.intake import router as intake_router
from app.api.ledger import router as ledger_router
from app.api.reviews import router as reviews_router
from app.api.samples import router as samples_router
from app.api.workflow import router as workflow_router
from app.api.routes import router
from app.config import Settings, get_settings
from app.database import create_db_engine, make_session_factory
from app.migrations import upgrade_schema
from app.services.balances import BalanceService
from app.services.document_ingestion import cleanup_temporary
from app.services.document_processor import DocumentProcessor
from app.services.intake import EmailIntakeService, EmailPoller
from app.services.reviews import ReviewService
from app.services.workflow import BackgroundRunner, WorkflowOrchestrator
from app.services.structured_extraction import provider_health
from app.services.policy import load_policy
from app.utils.security import configure_logging
from app.utils.timeutil import utcnow
from app.web import install_access_control, mount_frontend

log = logging.getLogger("invoiceiq")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    settings.validate_paths()                 # ConfigError -> clear startup failure
    policy = load_policy(settings.policy_path)  # PolicyError -> clear startup failure
    engine = create_db_engine(settings.sqlalchemy_url, settings.sqlite_busy_timeout_seconds)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if "seed_imports" not in inspect(engine).get_table_names():
            log.warning("Database at %s is not initialised. Run: python scripts/init_db.py",
                        settings.sqlalchemy_url)
        else:
            upgrade_schema(engine)  # non-destructive: adds Phase 2+ tables/columns if missing
            # nothing can still be executing in a fresh process: never leave runs RUNNING forever
            app.state.recovered_runs = app.state.invoice_analyzer.recover_interrupted()
            app.state.email_poller.start()
        for d in settings.runtime_file_dirs:
            d.mkdir(parents=True, exist_ok=True)
        if cleanup_temporary(settings):
            log.info("Removed abandoned temporary upload files")
        ocr = app.state.document_processor.engine.health()
        llm = provider_health(settings)
        log.info("Structured extraction: provider=%s model=%s ai=%s %s", llm["active_provider"], llm["active_model"],
                 llm["is_ai"], llm["warnings"])
        log.info("OCR: enabled=%s available=%s version=%s", ocr["ocr_enabled"], ocr["available"], ocr["version"])
        log.info("%s %s started (env=%s, policy %s sha256=%s)", settings.app_name, __version__,
                 settings.environment, policy.version, policy.sha256[:12])
        yield
        app.state.email_poller.stop()
        app.state.run_executor.shutdown(wait=True)   # queued-but-unstarted runs are recovered at next startup
        engine.dispose()

    app = FastAPI(title=settings.app_name, version=__version__, lifespan=lifespan,
                  description="InvoiceIQ - invoice processing & AP automation (ingestion, extraction, matching, validation and policy decisions). LOCAL DEVELOPMENT ONLY - no authentication.")
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.policy = policy
    app.state.balances = BalanceService(policy.consuming_statuses)
    app.state.document_processor = DocumentProcessor(settings, app.state.session_factory)
    app.state.invoice_analyzer = WorkflowOrchestrator(settings, app.state.session_factory, policy,
                                                      app.state.balances, app.state.document_processor)
    app.state.run_executor = BackgroundRunner(app.state.invoice_analyzer, settings.max_concurrent_runs)
    app.state.review_service = ReviewService(app.state.session_factory, app.state.invoice_analyzer)
    app.state.recovered_runs = []
    app.state.email_intake = EmailIntakeService(app.state, app.state.session_factory)
    app.state.email_poller = EmailPoller(settings, app.state.email_intake)
    app.state.started_at = utcnow()

    if settings.environment != "production":
        app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=False,
                           allow_methods=["GET", "POST"], allow_headers=["*"])
    install_access_control(app, settings)
    register_exception_handlers(app)
    app.include_router(router)
    app.include_router(documents_router)
    app.include_router(analysis_router)
    app.include_router(decisions_router)
    app.include_router(workflow_router)
    app.include_router(reviews_router)
    app.include_router(ledger_router)
    app.include_router(dashboard_router)
    app.include_router(samples_router)
    app.include_router(intake_router)
    app.state.frontend_dist = mount_frontend(app, settings)    # last: catch-all for client-side routes
    return app
