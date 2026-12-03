"""Filesystem safety helpers. User-supplied names never become paths."""
from __future__ import annotations

import json
import os
import re
import unicodedata
import uuid
from pathlib import Path

_UNSAFE = re.compile(r"[\x00-\x1f\x7f<>:\"|?*]")
DOCUMENT_REF = re.compile(r"^documents/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.pdf$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class UnsafePathError(ValueError):
    pass


def new_id() -> str:
    return str(uuid.uuid4())


def is_uuid(value: str) -> bool:
    return bool(UUID_RE.match(value or ""))


def sanitize_filename(name: str | None, default: str = "document.pdf", max_len: int = 255) -> str:
    """Display-only original filename: last path component, no control/reserved characters."""
    if not name:
        return default
    name = unicodedata.normalize("NFC", name)
    name = re.split(r"[\\/]", name)[-1]          # drop any directory part (both separators)
    name = _UNSAFE.sub("_", name).strip(" .")
    return (name or default)[:max_len]


def resolve_inside(base: Path, relative: str) -> Path:
    """Resolve base/relative and guarantee the result stays inside base."""
    base = base.resolve()
    target = (base / relative).resolve()
    if target != base and base not in target.parents:
        raise UnsafePathError(f"path escapes storage: {relative!r}")
    return target


def document_file(storage_dir: Path, storage_ref: str) -> Path:
    """Validated path for a stored document reference ('documents/<uuid>.pdf' only)."""
    if not DOCUMENT_REF.match(storage_ref or ""):
        raise UnsafePathError(f"invalid document storage reference: {storage_ref!r}")
    return resolve_inside(storage_dir, storage_ref)


def safe_unlink(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)
