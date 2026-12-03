"""Document intake: one submit path for uploads, dataset samples and e-mail.

submit_pdf()        ingest + audit + create run + queue it (shared by every channel)
EmailIntakeService  e-mail (.eml) -> PDF attachments -> submit_pdf, one run per attachment
EmailPoller         optional background sources:
                      * inbox folder  - drop .eml files into storage/inbox (INVOICEIQ_EMAIL_INBOX_WATCH=true)
                      * IMAP mailbox  - UNSEEN messages of a real mailbox (INVOICEIQ_IMAP_HOST/USER/PASSWORD)

E-mail content is untrusted data: the body and headers are recorded for the audit trail but never
interpreted (an e-mail saying "approve this" changes nothing). Only PDF attachments are processed. A
deterministic idempotency key per (message, attachment) means a re-delivered or re-forwarded e-mail
never creates a second run.
"""
from __future__ import annotations

import hashlib
import imaplib
import io
import logging
import shutil
import threading
import time
from dataclasses import dataclass, field
from email import policy as email_policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from sqlalchemy import select

from app.config import Settings
from app.models import AuditEvent, ProcessingRun
from app.schemas.workflow import ProcessAccepted, RunLinks
from app.services.document_ingestion import ingest_pdf
from app.utils.timeutil import utcnow

log = logging.getLogger(__name__)
MAX_ATTACHMENTS = 10


def links(run_id: str) -> RunLinks:
    return RunLinks(run=f"/api/runs/{run_id}", events=f"/api/runs/{run_id}/events",
                    stream=f"/api/runs/{run_id}/events?stream=true", stages=f"/api/runs/{run_id}/stages")


def submit_pdf(state, session, stream, filename: str | None, content_type: str | None, *, review_id: str | None,
               idempotency_key: str | None, source: str, trigger: str = "UPLOAD",
               options: dict | None = None) -> ProcessAccepted:
    """Ingest a PDF and queue the full workflow. Raises IngestionError / ReviewError / AnalysisConflictError."""
    settings, wf = state.settings, state.invoice_analyzer
    if idempotency_key:
        existing = session.scalars(select(ProcessingRun).where(ProcessingRun.idempotency_key == idempotency_key)).first()
        if existing is not None:
            return ProcessAccepted(run_id=existing.run_id, document_id=existing.document_id, status=existing.status,
                                   replayed=True, review_id=existing.review_id, links=links(existing.run_id))
    t0 = time.perf_counter()
    result = ingest_pdf(session, settings, stream, filename, content_type)
    doc = result.document
    session.add(AuditEvent(entity_type="document", entity_id=doc.document_id, action="DOCUMENT_INGESTED",
                           details={"original_filename": doc.original_filename, "sha256": doc.sha256,
                                    "size_bytes": doc.size_bytes, "page_count": doc.page_count,
                                    "ingestion_ms": int((time.perf_counter() - t0) * 1000), "source": source,
                                    "same_hash_document_ids": result.same_hash_document_ids}))
    session.commit()
    if review_id:
        run_id = state.review_service.corrected_invoice(review_id, doc.document_id, "reviewer")
        replayed = False
    else:
        handle = wf.create_run(doc.document_id, trigger=trigger, idempotency_key=idempotency_key, options=options)
        run_id, replayed = handle.run_id, not handle.created
    if not replayed:
        state.run_executor.submit(run_id)
    return ProcessAccepted(run_id=run_id, document_id=doc.document_id, status="QUEUED", replayed=replayed,
                           review_id=review_id, same_hash_document_ids=result.same_hash_document_ids,
                           links=links(run_id))


# ============================================================================ e-mail
@dataclass
class AttachmentResult:
    filename: str
    size_bytes: int
    status: str                 # QUEUED | ALREADY_SUBMITTED | REJECTED
    run_id: str | None = None
    error: str | None = None


@dataclass
class EmailIntakeResult:
    message_key: str
    message_id: str | None
    sender: str | None
    subject: str | None
    sent_at: str | None
    channel: str
    status: str                 # PROCESSED | NO_PDF_ATTACHMENTS | PARTIAL
    attachments: list[AttachmentResult] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    note: str = ("Only PDF attachments are processed. The e-mail body is untrusted data and is never "
                 "interpreted as an instruction.")


class EmailIntakeError(ValueError):
    pass


def _clean(s: str | None, n: int = 200) -> str | None:
    if s is None:
        return None
    return " ".join(str(s).split())[:n] or None


class EmailIntakeService:
    def __init__(self, state, factory):
        self.state, self.factory = state, factory

    def ingest(self, raw: bytes, channel: str) -> EmailIntakeResult:
        max_bytes = self.state.settings.max_upload_bytes * 2
        if not raw:
            raise EmailIntakeError("The e-mail file is empty")
        if len(raw) > max_bytes:
            raise EmailIntakeError(f"The e-mail exceeds {max_bytes // (1024 * 1024)} MB")
        try:
            msg: EmailMessage = BytesParser(policy=email_policy.default).parsebytes(raw)
        except Exception as exc:  # noqa: BLE001
            raise EmailIntakeError("Not a readable e-mail (.eml) file") from exc
        if not msg.keys():
            raise EmailIntakeError("Not a readable e-mail (.eml) file: no headers")
        message_id = _clean(msg.get("Message-ID"), 250)
        # same Message-ID (re-delivery / re-forward of the same mail) -> same key; no id -> content hash
        message_key = hashlib.sha256(message_id.encode() if message_id else raw).hexdigest()[:32]
        sender = _clean(parseaddr(msg.get("From", ""))[1] or msg.get("From"), 200)
        sent_at = None
        try:
            sent_at = parsedate_to_datetime(msg.get("Date")).isoformat() if msg.get("Date") else None
        except (TypeError, ValueError):
            pass
        res = EmailIntakeResult(message_key=message_key, message_id=message_id, sender=sender,
                                subject=_clean(msg.get("Subject")), sent_at=sent_at, channel=channel, status="PROCESSED")
        pdfs = []
        for part in msg.iter_attachments():
            name = _clean(part.get_filename(), 150) or "attachment"
            payload = part.get_payload(decode=True) or b""
            is_pdf = part.get_content_type() == "application/pdf" or name.lower().endswith(".pdf")
            if is_pdf and payload.lstrip()[:5] == b"%PDF-":
                pdfs.append((name, payload))
            else:
                res.ignored.append(f"{name} ({part.get_content_type()})")
        if len(pdfs) > MAX_ATTACHMENTS:
            res.ignored += [f"{n} (over the {MAX_ATTACHMENTS}-attachment limit)" for n, _ in pdfs[MAX_ATTACHMENTS:]]
            pdfs = pdfs[:MAX_ATTACHMENTS]
        from app.services.document_ingestion import IngestionError
        from app.services.reviews import ReviewError
        from app.services.workflow import AnalysisConflictError
        with self.factory() as s:
            for i, (name, payload) in enumerate(pdfs):
                key = "email:" + hashlib.sha256(f"{message_key}|{i}|".encode() + hashlib.sha256(payload).digest()).hexdigest()[:40]
                try:
                    acc = submit_pdf(self.state, s, io.BytesIO(payload), name, "application/pdf", review_id=None,
                                     idempotency_key=key, source=f"email:{channel}", trigger="EMAIL",
                                     options={"intake": {"channel": channel, "from": sender, "subject": res.subject,
                                                         "message_key": message_key}})
                    res.attachments.append(AttachmentResult(name, len(payload), "ALREADY_SUBMITTED" if acc.replayed else "QUEUED",
                                                            acc.run_id))
                except (IngestionError, ReviewError, AnalysisConflictError) as exc:
                    s.rollback()
                    res.attachments.append(AttachmentResult(name, len(payload), "REJECTED", error=getattr(exc, "message", str(exc))))
            if not pdfs:
                res.status = "NO_PDF_ATTACHMENTS"
            elif any(a.status == "REJECTED" for a in res.attachments):
                res.status = "PARTIAL"
            s.add(AuditEvent(entity_type="email", entity_id=message_key,
                             action="EMAIL_RECEIVED" if pdfs else "EMAIL_REJECTED", actor=f"intake:{channel}",
                             details={"from": sender, "subject": res.subject, "message_id": message_id, "status": res.status,
                                      "attachments": [{"filename": a.filename, "status": a.status, "run_id": a.run_id,
                                                       "error": a.error} for a in res.attachments],
                                      "ignored": res.ignored, "body_interpreted": False}))
            s.commit()
        log.info("E-mail intake (%s): %d PDF(s), status %s", channel, len(pdfs), res.status)
        return res


# ============================================================================ background sources
class EmailPoller:
    """Inbox-folder watcher and optional IMAP poller, in one daemon thread."""

    def __init__(self, settings: Settings, service: EmailIntakeService):
        self.settings, self.service = settings, service
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.status = {"inbox_watch": {"enabled": settings.email_inbox_watch, "path": str(settings.inbox_dir),
                                       "processed": 0, "failed": 0, "last_scan_at": None},
                       "imap": {"configured": self.imap_configured, "host": settings.imap_host,
                                "user": self._mask(settings.imap_user), "folder": settings.imap_folder,
                                "processed": 0, "last_poll_at": None, "last_error": None}}

    @property
    def imap_configured(self) -> bool:
        s = self.settings
        return bool(s.imap_host and s.imap_user and s.imap_password)

    @staticmethod
    def _mask(user: str | None) -> str | None:
        if not user:
            return None
        name, _, dom = user.partition("@")
        return f"{name[:2]}***@{dom}" if dom else f"{user[:2]}***"

    def start(self):
        if not (self.settings.email_inbox_watch or self.imap_configured):
            return
        self._thread = threading.Thread(target=self._loop, name="invoiceiq-email", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self):
        last_imap = 0.0
        while not self._stop.is_set():
            if self.settings.email_inbox_watch:
                self.scan_inbox()
            if self.imap_configured and time.monotonic() - last_imap >= self.settings.imap_poll_seconds:
                last_imap = time.monotonic()
                self.poll_imap()
            self._stop.wait(self.settings.email_inbox_poll_seconds)

    def scan_inbox(self) -> int:
        inbox = self.settings.inbox_dir
        inbox.mkdir(parents=True, exist_ok=True)
        done, failed = inbox / "processed", inbox / "failed"
        n = 0
        for f in sorted(inbox.glob("*.eml")):
            stamp = utcnow().strftime("%Y%m%dT%H%M%S")
            try:
                self.service.ingest(f.read_bytes(), "inbox_folder")
                done.mkdir(exist_ok=True)
                shutil.move(str(f), str(done / f"{stamp}_{f.name}"))
                self.status["inbox_watch"]["processed"] += 1
                n += 1
            except Exception:  # noqa: BLE001 - one bad file must not stop the watcher
                log.exception("Inbox file %s could not be processed", f.name)
                failed.mkdir(exist_ok=True)
                shutil.move(str(f), str(failed / f"{stamp}_{f.name}"))
                self.status["inbox_watch"]["failed"] += 1
        self.status["inbox_watch"]["last_scan_at"] = utcnow().isoformat()
        return n

    def poll_imap(self, client_factory=None) -> int:
        """Process UNSEEN messages, then flag them \\Seen. client_factory is injectable for tests."""
        s, st = self.settings, self.status["imap"]
        n = 0
        try:
            factory = client_factory or (lambda: imaplib.IMAP4_SSL(s.imap_host, s.imap_port, timeout=30))
            client = factory()
            try:
                client.login(s.imap_user, s.imap_password.get_secret_value())
                client.select(s.imap_folder)
                typ, data = client.search(None, "UNSEEN")
                for num in (data[0].split() if typ == "OK" and data and data[0] else []):
                    typ, msg_data = client.fetch(num, "(RFC822)")
                    raw = next((p[1] for p in msg_data if isinstance(p, tuple)), b"") if typ == "OK" else b""
                    if raw:
                        self.service.ingest(raw, "imap")
                        n += 1
                    client.store(num, "+FLAGS", "\\Seen")
            finally:
                try:
                    client.logout()
                except Exception:  # noqa: BLE001
                    pass
            st["last_error"] = None
        except Exception as exc:  # noqa: BLE001 - report the failure class only (never credentials)
            log.warning("IMAP poll failed: %s", type(exc).__name__)
            st["last_error"] = f"{type(exc).__name__}: could not read the mailbox"
        st["last_poll_at"] = utcnow().isoformat()
        st["processed"] += n
        return n
