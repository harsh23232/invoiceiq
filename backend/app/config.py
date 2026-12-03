"""Centralised configuration (environment variables prefixed INVOICEIQ_, optional .env).

Relative paths are resolved against the project root (the folder that contains
backend/ and data/), never against the current working directory.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ConfigError(RuntimeError):
    """Raised for invalid or unusable configuration."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INVOICEIQ_", env_file=PROJECT_ROOT / ".env",
                                      env_file_encoding="utf-8", extra="ignore",
                                      populate_by_name=True)

    app_name: str = "InvoiceIQ"
    environment: Literal["development", "test", "production"] = "development"
    database_url: str | None = Field(default=None, description="Overrides database_path when set")
    database_path: Path = Path("storage/invoiceiq.db")
    dataset_dir: Path = Path("data")
    policy_path: Path | None = None  # default: <dataset_dir>/master/ap_policy.json
    storage_dir: Path = Path("storage")
    log_level: str = "INFO"
    demo_mode: bool = True
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173",
                               "http://localhost:3000"]

    # ------------------------------------------------------------------ Phase 2: ingestion
    max_upload_size_mb: float = Field(default=20, gt=0)
    max_pdf_pages: int = Field(default=30, ge=1)
    max_concurrent_extractions: int = Field(default=2, ge=1)
    processing_stale_minutes: int = Field(default=15, ge=1)

    # ------------------------------------------------------------------ Phase 2: OCR
    ocr_enabled: bool = True
    ocr_language: str = "eng"
    ocr_dpi: int = Field(default=300, ge=72, le=600)
    ocr_timeout_seconds: int = Field(default=60, ge=1)
    ocr_max_attempts: int = Field(default=2, ge=1, le=4)
    tesseract_cmd: str | None = None          # empty -> PATH, then the standard install location
    save_preprocessed_images: bool = False
    max_render_pixels: int = Field(default=40_000_000, ge=1_000_000)

    # ------------------------------------------------------------------ Phase 2: heuristics
    classify_min_text_chars: int = 20          # below this a text layer is "insufficient"
    classify_min_printable_ratio: float = 0.95
    classify_max_garbage_ratio: float = 0.35   # share of tokens that are mostly non-alphanumeric
    classify_full_page_image_coverage: float = 0.80
    classify_blank_ink_ratio: float = 0.002    # rendered dark-pixel share below which a page is blank
    ocr_good_confidence: float = 80.0          # mean Tesseract word confidence (0-100, heuristic)
    ocr_acceptable_confidence: float = 65.0

    # ------------------------------------------------------------------ Phase 3: structured extraction
    # auto = Gemini if a Gemini key is set, else OpenAI if an OpenAI key is set, else the
    # deterministic NON-AI rules extractor (flagged NON_AI_EXTRACTION_FALLBACK).
    llm_provider: Literal["auto", "gemini", "openai", "rules", "disabled"] = "auto"
    gemini_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices(
        "INVOICEIQ_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "gemini_api_key"))
    openai_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices(
        "INVOICEIQ_OPENAI_API_KEY", "OPENAI_API_KEY", "openai_api_key"))
    gemini_model: str = "gemini-3.5-flash-lite"
    openai_model: str = "gpt-4o-mini"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    openai_base_url: str = "https://api.openai.com/v1"
    llm_timeout_seconds: float = Field(default=60, gt=0)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_retry_backoff_seconds: float = Field(default=1.0, ge=0)
    llm_max_input_chars: int = Field(default=60_000, ge=1000)

    # ------------------------------------------------------------------ Phase 4/5: matching
    vendor_fuzzy_supporting_threshold: float = 85.0   # RapidFuzz score (0-100) counted as supporting evidence
    vendor_fuzzy_candidate_threshold: float = 70.0    # below this a name is not even listed as a candidate
    line_match_threshold: float = 70.0                # description similarity (0-100) to accept a line match
    po_candidate_min_score: float = 0.75              # weighted score (0-1) to suggest a PO when none is cited
    po_candidate_margin: float = 0.10                 # lead over the runner-up required to suggest one PO

    # ------------------------------------------------------------------ Phase 9: workflow execution
    max_concurrent_runs: int = Field(default=2, ge=1, le=16)          # background worker threads
    sse_heartbeat_seconds: float = Field(default=15.0, gt=0)         # comment line keeps proxies/clients alive
    sse_poll_seconds: float = Field(default=0.25, gt=0)              # how often the stream checks the event table
    sqlite_busy_timeout_seconds: float = Field(default=30.0, gt=0)

    # ------------------------------------------------------------------ deployment
    frontend_dist: Path | None = None               # built UI to serve (default <project>/frontend/dist if present)
    access_password: SecretStr | None = None        # optional HTTP Basic protection for a public demo URL
    access_user: str = "demo"

    # ------------------------------------------------------------------ e-mail intake
    email_inbox_watch: bool = False                 # process .eml files dropped into <storage>/inbox
    email_inbox_poll_seconds: float = Field(default=3.0, gt=0)
    imap_host: str | None = None                    # optional real mailbox (e.g. imap.gmail.com + app password)
    imap_port: int = 993
    imap_user: str | None = None
    imap_password: SecretStr | None = None
    imap_folder: str = "INBOX"
    imap_poll_seconds: float = Field(default=60.0, ge=10)

    @field_validator("imap_host", "imap_user", "imap_password", "access_password", mode="before")
    @classmethod
    def _blank_imap(cls, v):
        return None if v is None or (isinstance(v, str) and not v.strip()) else v

    @field_validator("gemini_api_key", "openai_api_key", "tesseract_cmd", mode="before")
    @classmethod
    def _blank_is_none(cls, v):
        return None if v is None or (isinstance(v, str) and not v.strip()) else v

    @model_validator(mode="after")
    def _resolve(self) -> "Settings":
        def absolute(p: Path) -> Path:
            return (p if p.is_absolute() else PROJECT_ROOT / p).resolve()

        self.dataset_dir = absolute(self.dataset_dir)
        self.storage_dir = absolute(self.storage_dir)
        self.database_path = absolute(self.database_path)
        self.policy_path = absolute(self.policy_path) if self.policy_path else \
            self.dataset_dir / "master" / "ap_policy.json"
        level = self.log_level.upper()
        if level not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}:
            raise ValueError(f"INVOICEIQ_LOG_LEVEL '{self.log_level}' is not a logging level")
        self.log_level = level
        if not self.database_url and self.dataset_dir in self.database_path.parents:
            raise ValueError("The runtime database must not live inside the immutable dataset "
                             f"directory ({self.dataset_dir})")
        return self

    # ------------------------------------------------------------------ derived paths
    @property
    def master_dir(self) -> Path:
        return self.dataset_dir / "master"

    @property
    def invoices_dir(self) -> Path:
        return self.dataset_dir / "invoices"

    @property
    def documents_dir(self) -> Path:
        """Permanent uploaded PDFs: <documents_dir>/<document_id>.pdf"""
        return self.storage_dir / "documents"

    @property
    def extractions_dir(self) -> Path:
        """Layout JSON (+ optional debug images) per extraction attempt."""
        return self.storage_dir / "extractions"

    @property
    def inbox_dir(self) -> Path:
        """Drop-folder for .eml files when email_inbox_watch is enabled."""
        return self.storage_dir / "inbox"

    @property
    def temporary_dir(self) -> Path:
        """In-flight upload files; never served, cleaned on failure and at startup."""
        return self.storage_dir / "temporary"

    @property
    def runtime_file_dirs(self) -> tuple[Path, ...]:
        return (self.documents_dir, self.extractions_dir, self.temporary_dir)

    @property
    def max_upload_bytes(self) -> int:
        return int(self.max_upload_size_mb * 1024 * 1024)

    @property
    def sqlalchemy_url(self) -> str:
        return self.database_url or f"sqlite:///{self.database_path.as_posix()}"

    def validate_paths(self) -> None:
        """Fail fast with an actionable message if required inputs are missing."""
        if not self.master_dir.is_dir():
            raise ConfigError(f"Dataset master directory not found: {self.master_dir} "
                              "(set INVOICEIQ_DATASET_DIR)")
        if not self.policy_path.is_file():
            raise ConfigError(f"AP policy file not found: {self.policy_path} "
                              "(set INVOICEIQ_POLICY_PATH)")


@lru_cache
def get_settings() -> Settings:
    return Settings()
