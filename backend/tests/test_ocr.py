"""OCR tests. Tests marked requires_tesseract run the REAL Tesseract engine and are SKIPPED
(not passed) when it is not installed."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pymupdf
import pytest

from app.services import image_preprocessor as ip
from app.services.document_processor import run_extraction
from app.services.ocr_service import OcrTimeoutError, TesseractEngine, resolve_tesseract
from conftest import INVOICES, make_settings, requires_tesseract
from pdf_factory import image_pdf

SCAN = INVOICES / "inv_06_evergreen.pdf"


def norm(s: str) -> str:
    return " ".join(s.split())


def test_scanned_invoice_has_no_text_layer():
    page = pymupdf.open(SCAN)[0]
    assert page.get_text().strip() == "" and len(page.get_images()) == 1


@requires_tesseract
def test_real_ocr_on_scanned_tilted_noisy_invoice(settings):
    r = run_extraction(SCAN, settings, TesseractEngine(settings))
    p = r.pages[0]
    assert (r.document_type, r.extraction_method, p.page_type, p.extraction_method) == ("SCANNED", "OCR", "SCANNED", "OCR")
    assert "no text layer" in p.classification_reason
    assert p.ocr_attempts and p.ocr_attempts[0]["words"] > 50          # OCR genuinely executed
    assert p.ocr_confidence is not None and 0 < p.ocr_confidence <= 100 and r.ocr_confidence == p.ocr_confidence
    assert any(op.startswith("DESKEW(+1.") for op in p.preprocessing_operations)   # 1.4 deg tilt corrected
    assert p.duration_ms > 0 and r.duration_ms >= p.duration_ms
    text = norm(p.raw_text)
    # Values read by OCR (asserted against the visible document; output is never patched).
    for v in ["EFS/NOV/2026/062", "29AAECE8842R1ZP", "PO-1005", "25/11/2026", "1,65,000.00", "14,850.00",
              "1,94,700.00", "4711223344", "KKBK0000431", "Kotak Mahindra Bank"]:
        assert v in text, f"OCR did not recover {v!r}"
    words = p.layout["words"]
    assert all(w["confidence"] is not None for w in words)
    inv = next(w for w in words if w["text"] == "EFS/NOV/2026/062")
    x0, y0, x1, y1 = inv["bbox"]                                 # mapped back to PDF points
    assert p.width_pt * 0.55 < x0 < x1 <= p.width_pt and 0 < y0 < p.height_pt * 0.2


@requires_tesseract
def test_poor_image_produces_warnings_not_fabrication(tmp_path, settings):
    rng = np.random.default_rng(7)
    noise = (rng.random((1100, 850)) * 255).astype(np.uint8)
    cv2.putText(noise, "TOTAL 1,180.00", (60, 500), cv2.FONT_HERSHEY_PLAIN, 1.2, 128, 1)
    ok, png = cv2.imencode(".png", noise)
    r = run_extraction(image_pdf(tmp_path / "noise.pdf", png.tobytes()), settings, TesseractEngine(settings))
    p = r.pages[0]
    assert p.page_type == "SCANNED" and p.quality in ("POOR", "FAILED")
    assert r.status in ("COMPLETED_WITH_WARNINGS", "FAILED") and r.warnings
    assert len(p.ocr_attempts) == settings.ocr_max_attempts      # retry happened, and was bounded


@requires_tesseract
def test_rotated_page_orientation_detected(tmp_path, settings):
    img = pymupdf.open(SCAN)[0].get_pixmap(dpi=150)
    arr = np.frombuffer(img.samples, np.uint8).reshape(img.height, img.width, img.n)
    rotated = cv2.rotate(arr, cv2.ROTATE_90_CLOCKWISE)
    ok, png = cv2.imencode(".png", rotated)
    pdf = image_pdf(tmp_path / "rot.pdf", png.tobytes(), width=842, height=595)
    r = run_extraction(pdf, settings, TesseractEngine(settings))
    p = r.pages[0]
    assert any(op.startswith("ORIENTATION(") for op in p.preprocessing_operations), p.ocr_attempts
    assert "1,94,700.00" in norm(p.raw_text)


def test_deskew_estimates_known_angle():
    img = np.full((1400, 1000), 255, np.uint8)
    for i in range(25):
        cv2.putText(img, "INVOICE TOTAL 1,65,000.00 GSTIN", (60, 80 + i * 50), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 0, 2)
    m = cv2.getRotationMatrix2D((500, 700), -2.0, 1.0)            # tilt clockwise by 2 deg
    tilted = cv2.warpAffine(img, m, (1000, 1400), borderValue=255)
    assert abs(ip.estimate_skew(tilted) - 2.0) <= 0.2
    assert abs(ip.estimate_skew(img)) < 0.2


def test_preprocessing_is_selective():
    flat = np.full((400, 300), 255, np.uint8)
    cv2.putText(flat, "1,18,000.00", (20, 200), cv2.FONT_HERSHEY_SIMPLEX, 1, 0, 2)
    basic = ip.prepare_basic(flat)
    assert basic.operations[0] == "GRAYSCALE" and not any(o.startswith("DESKEW(") for o in basic.operations)
    assert "ADAPTIVE_THRESHOLD" not in basic.operations                 # binarisation only in the retry variant
    enh = ip.prepare_enhanced(flat)
    assert "ADAPTIVE_THRESHOLD" in enh.operations and "DENOISE_MEDIAN3" in enh.operations


def test_bbox_mapping_inverts_transform():
    m = np.vstack([cv2.getRotationMatrix2D((500, 700), 1.4, 1.0), [0, 0, 1]])
    pt = m @ np.array([300, 150, 1])                                    # where render px (300,150) lands
    box = ip.to_page_points((pt[0], pt[1], pt[0], pt[1]), m, 300)
    assert box[0] == pytest.approx(300 * 72 / 300, abs=0.05) and box[1] == pytest.approx(150 * 72 / 300, abs=0.05)


def test_ocr_engine_unavailable(tmp_path):
    st = make_settings(tmp_path, tesseract_cmd=str(tmp_path / "no-tesseract.exe"))
    eng = TesseractEngine(st)
    h = eng.health()
    assert h["available"] is False and "not found" in h["message"] and "no-tesseract" not in str(h)
    r = run_extraction(SCAN, st, eng)
    assert r.status == "FAILED" and r.extraction_method == "NONE" and r.pages[0].raw_text == ""
    assert {"OCR_REQUIRED", "OCR_ENGINE_UNAVAILABLE"} <= set(r.warnings)


def test_ocr_disabled(tmp_path):
    st = make_settings(tmp_path, ocr_enabled=False)
    r = run_extraction(SCAN, st, TesseractEngine(st))
    assert r.status == "FAILED" and r.warnings == ["OCR_REQUIRED"] and r.pages[0].quality == "FAILED"
    assert "disabled" in r.pages[0].error_message


@requires_tesseract
def test_ocr_timeout(settings, monkeypatch):
    eng = TesseractEngine(settings)
    monkeypatch.setattr(eng, "_data", lambda *a, **k: (_ for _ in ()).throw(OcrTimeoutError("Tesseract exceeded 60s")))
    r = run_extraction(SCAN, settings, eng)
    assert r.status == "FAILED" and "OCR_TIMEOUT" in r.warnings and r.pages[0].raw_text == ""


def test_resolve_tesseract_respects_configured_path(tmp_path):
    assert resolve_tesseract(str(tmp_path / "missing.exe")) is None
    fake = tmp_path / "tesseract.exe"
    fake.write_bytes(b"")
    assert resolve_tesseract(str(fake)) == str(fake)
