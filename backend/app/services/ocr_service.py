"""Tesseract OCR via pytesseract, with bounded retries.

Executable resolution (no machine-specific path is hardcoded in config):
  1. INVOICEIQ_TESSERACT_CMD if set
  2. `tesseract` on PATH
  3. the installers' standard locations (%ProgramFiles%\\Tesseract-OCR, Homebrew, /usr/bin ...)

Attempt plan for one page (capped by ocr_max_attempts and by the page time budget):
  1. basic preprocessing, --psm 6 (uniform block; suits invoice layouts)
  2. only if attempt 1 is not GOOD: Tesseract OSD orientation check (applied only when
     confident), then enhanced preprocessing, --psm 4 (variable-size columns)
  3. (if allowed) basic preprocessing, --psm 3 (fully automatic segmentation)
The attempt with the highest heuristic quality score is selected and every attempt is
recorded. Tesseract confidences are engine scores, not probabilities.
"""
from __future__ import annotations

import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from statistics import median

import numpy as np
import pymupdf
import pytesseract

from app.config import Settings
from app.services import image_preprocessor as ip
from app.services.extraction_quality import QualityAssessment, assess_page, light_clean

log = logging.getLogger(__name__)

PLAN = [("basic", 6), ("enhanced", 4), ("basic", 3)]
OSD_MIN_CONFIDENCE = 2.0


class OcrUnavailableError(RuntimeError):
    pass


class OcrTimeoutError(RuntimeError):
    pass


def _standard_locations() -> list[Path]:
    cands = []
    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            cands += [Path(base) / "Tesseract-OCR" / "tesseract.exe",
                      Path(base) / "Programs" / "Tesseract-OCR" / "tesseract.exe"]
    cands += [Path(p) for p in ("/usr/bin/tesseract", "/usr/local/bin/tesseract", "/opt/homebrew/bin/tesseract")]
    return cands


def resolve_tesseract(configured: str | None) -> str | None:
    if configured:
        return configured if Path(configured).is_file() else None
    found = shutil.which("tesseract")
    if found:
        return found
    return next((str(p) for p in _standard_locations() if p.is_file()), None)


@lru_cache(maxsize=8)
def _probe(cmd: str) -> tuple[str, tuple[str, ...]]:
    pytesseract.pytesseract.tesseract_cmd = cmd
    return str(pytesseract.get_tesseract_version()), tuple(pytesseract.get_languages(config=""))


@dataclass
class OcrWord:
    text: str
    confidence: float
    bbox_px: tuple[int, int, int, int]
    block: int
    line_key: tuple[int, int, int]


@dataclass
class OcrRun:
    variant: str
    psm: int
    text: str
    words: list[OcrWord]
    duration_ms: int
    prepared: ip.Prepared
    assessment: QualityAssessment | None = None

    def summary(self) -> dict:
        a = self.assessment
        return {"variant": self.variant, "psm": self.psm, "operations": self.prepared.operations,
                "duration_ms": self.duration_ms, "words": len(self.words),
                "mean_confidence": a.ocr_confidence if a else None,
                "quality": a.quality if a else None, "score": a.score if a else None}


@dataclass
class PageOcrResult:
    raw_text: str
    cleaned_text: str
    assessment: QualityAssessment
    words: list[dict]
    operations: list[str]
    attempts: list[dict]
    selected_attempt: int
    render_dpi: int
    transform: list[list[float]]
    warnings: list[str] = field(default_factory=list)
    debug_images: dict[str, np.ndarray] = field(default_factory=dict)


class TesseractEngine:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.cmd = resolve_tesseract(settings.tesseract_cmd)

    # ------------------------------------------------------------------ health
    def health(self) -> dict:
        s = self.settings
        out = {"ocr_enabled": s.ocr_enabled, "engine": "tesseract", "available": False, "version": None,
               "required_languages": s.ocr_language.split("+"), "missing_languages": [],
               "orientation_detection": False, "configured_via": "INVOICEIQ_TESSERACT_CMD"
               if s.tesseract_cmd else "auto-detect", "message": None}
        if not self.cmd:
            out["message"] = ("Tesseract executable not found. Install it and/or set "
                              "INVOICEIQ_TESSERACT_CMD (see README).")
            return out
        try:
            version, langs = _probe(self.cmd)
        except Exception as exc:  # noqa: BLE001
            out["message"] = f"Tesseract could not be executed: {type(exc).__name__}"
            return out
        missing = [l for l in out["required_languages"] if l not in langs]
        out.update(available=not missing, version=version, missing_languages=missing,
                   orientation_detection="osd" in langs)
        if missing:
            out["message"] = f"Missing Tesseract language data: {', '.join(missing)}"
        return out

    @property
    def available(self) -> bool:
        return self.settings.ocr_enabled and self.health()["available"]

    # ------------------------------------------------------------------ primitives
    def _data(self, image: np.ndarray, psm: int, timeout: float) -> dict:
        if not self.cmd:
            raise OcrUnavailableError("Tesseract executable not found")
        pytesseract.pytesseract.tesseract_cmd = self.cmd
        try:
            return pytesseract.image_to_data(
                image, lang=self.settings.ocr_language, output_type=pytesseract.Output.DICT,
                config=f"--oem 1 --psm {psm} -c preserve_interword_spaces=1", timeout=max(1, timeout))
        except pytesseract.TesseractNotFoundError as exc:
            raise OcrUnavailableError(str(exc)) from exc
        except RuntimeError as exc:
            if "timeout" in str(exc).lower():
                raise OcrTimeoutError(f"Tesseract exceeded {timeout:.0f}s") from exc
            raise

    def detect_orientation(self, image: np.ndarray, timeout: float) -> tuple[int, float] | None:
        try:
            pytesseract.pytesseract.tesseract_cmd = self.cmd
            osd = pytesseract.image_to_osd(image, output_type=pytesseract.Output.DICT, timeout=max(1, timeout))
            return int(osd.get("rotate", 0)), float(osd.get("orientation_conf", 0.0))
        except Exception:  # noqa: BLE001 - OSD fails on sparse pages; orientation is optional
            return None

    @staticmethod
    def _words(data: dict) -> list[OcrWord]:
        words = []
        for i, txt in enumerate(data["text"]):
            if not txt or not txt.strip():
                continue
            try:
                conf = float(data["conf"][i])
            except (TypeError, ValueError):
                continue
            if conf < 0:  # -1 = structural element, not a word
                continue
            l, t, w, h = (int(data[k][i]) for k in ("left", "top", "width", "height"))
            words.append(OcrWord(txt.strip(), conf, (l, t, l + w, t + h), int(data["block_num"][i]),
                                 (int(data["block_num"][i]), int(data["par_num"][i]), int(data["line_num"][i]))))
        return words

    @staticmethod
    def _text(words: list[OcrWord]) -> str:
        """Lines in Tesseract's reading order; wide gaps kept as double spaces (table columns)."""
        if not words:
            return ""
        cw = [(w.bbox_px[2] - w.bbox_px[0]) / len(w.text) for w in words if w.text]
        char_w = median(cw) if cw else 10
        lines, prev_key, prev_block, prev_x1 = [], None, None, None
        for w in words:
            if w.line_key != prev_key:
                if prev_block is not None and w.block != prev_block:
                    lines.append("")
                lines.append(w.text)
            else:
                gap = w.bbox_px[0] - prev_x1
                lines[-1] += ("  " if gap > 2.0 * char_w else " ") + w.text
            prev_key, prev_block, prev_x1 = w.line_key, w.block, w.bbox_px[2]
        return "\n".join(lines)

    # ------------------------------------------------------------------ page OCR
    def ocr_page(self, page: pymupdf.Page) -> PageOcrResult:
        s = self.settings
        if not s.ocr_enabled:
            raise OcrUnavailableError("OCR is disabled (INVOICEIQ_OCR_ENABLED=false)")
        if not self.available:
            raise OcrUnavailableError(self.health()["message"] or "Tesseract unavailable")
        dpi = s.ocr_dpi
        area_in2 = (page.rect.width / 72) * (page.rect.height / 72)
        if area_in2 * dpi * dpi > s.max_render_pixels:
            dpi = max(72, int((s.max_render_pixels / area_in2) ** 0.5))
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
        render = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()

        start = time.perf_counter()
        budget = float(s.ocr_timeout_seconds)
        runs: list[OcrRun] = []
        warnings: list[str] = []
        orientation = 0
        for n, (variant, psm) in enumerate(PLAN[: s.ocr_max_attempts], 1):
            remaining = budget - (time.perf_counter() - start)
            if remaining <= 1:
                warnings.append("OCR_TIME_BUDGET_EXHAUSTED")
                break
            if n == 2 and runs and runs[0].assessment.quality in ("POOR", "FAILED"):
                osd = self.detect_orientation(render, min(remaining, 15))
                if osd and osd[0] in (90, 180, 270) and osd[1] >= OSD_MIN_CONFIDENCE:
                    orientation = osd[0]
            prep = (ip.prepare_enhanced if variant == "enhanced" else ip.prepare_basic)(render, orientation)
            t0 = time.perf_counter()
            try:
                data = self._data(prep.image, psm, remaining)
            except OcrTimeoutError:
                if not runs:
                    raise
                warnings.append("OCR_TIMEOUT_ON_RETRY")
                break
            words = self._words(data)
            run = OcrRun(variant, psm, self._text(words), words, int((time.perf_counter() - t0) * 1000), prep)
            run.assessment = assess_page(run.text, "OCR", word_confidences=[w.confidence for w in words],
                                         good_conf=s.ocr_good_confidence,
                                         acceptable_conf=s.ocr_acceptable_confidence)
            runs.append(run)
            if run.assessment.quality == "GOOD":
                break
        if not runs:
            raise OcrTimeoutError("No OCR attempt completed within the time budget")
        best_i = max(range(len(runs)), key=lambda i: (runs[i].assessment.score, -i))
        best = runs[best_i]
        word_boxes = [{"text": w.text, "confidence": round(w.confidence, 2), "bbox_px": list(w.bbox_px),
                       "bbox": ip.to_page_points(w.bbox_px, best.prepared.matrix, dpi), "block": w.block}
                      for w in best.words]
        ops = [f"RENDER({dpi}dpi)"] + best.prepared.operations + [f"TESSERACT(psm={best.psm},oem=1)"]
        return PageOcrResult(
            raw_text=best.text, cleaned_text=light_clean(best.text), assessment=best.assessment,
            words=word_boxes, operations=ops, attempts=[r.summary() for r in runs], selected_attempt=best_i + 1,
            render_dpi=dpi, transform=best.prepared.matrix.round(6).tolist(), warnings=warnings,
            debug_images={f"attempt{i + 1}-{r.variant}": r.prepared.image for i, r in enumerate(runs)}
            if s.save_preprocessed_images else {})
