"""Page classification and direct (text-layer) extraction with PyMuPDF.

Coordinate space for every bbox produced here: PDF points (1/72 inch), origin at the TOP-LEFT
of the page as displayed (PyMuPDF page.rect space), x to the right, y downwards.

Nothing in a PDF is executed: we only read text, image placement metadata and (for blank-page
detection) a low-resolution raster. Links, JavaScript and form actions are ignored.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

import numpy as np
import pymupdf

from app.config import Settings
from app.services.extraction_quality import text_stats


@dataclass
class PageClassification:
    page_type: str          # DIGITAL | SCANNED | UNREADABLE
    method: str             # PDF_TEXT | OCR | NONE
    reason: str
    metrics: dict = field(default_factory=dict)


@dataclass
class DigitalPage:
    raw_text: str
    layout_text: str
    blocks: list[dict]
    words: list[dict]


def _image_coverage(page: pymupdf.Page) -> float:
    area = abs(page.rect)
    if not area:
        return 0.0
    covered = 0.0
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"]) & page.rect
        if not r.is_empty:
            covered += abs(r)
    return min(1.0, covered / area)


def _ink_ratio(page: pymupdf.Page, dpi: int = 40) -> float:
    """Share of dark pixels in a small greyscale render (detects blank pages)."""
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    data = np.frombuffer(pix.samples, dtype=np.uint8)
    return float((data < 200).mean()) if data.size else 0.0


def classify_page(page: pymupdf.Page, settings: Settings) -> PageClassification:
    text = page.get_text("text")
    st = text_stats(text)
    words = page.get_text("words")
    text_area = sum(abs(pymupdf.Rect(w[:4]) & page.rect) for w in words)
    m = {
        "text_layer_characters": st.characters, "text_layer_words": st.words,
        "printable_ratio": round(st.printable_ratio, 4), "garbage_ratio": round(st.garbage_ratio, 4),
        "image_coverage": round(_image_coverage(page), 4),
        "text_density": round(text_area / abs(page.rect), 4) if abs(page.rect) else 0.0,
        "width_pt": round(page.rect.width, 2), "height_pt": round(page.rect.height, 2),
        "rotation": page.rotation,
    }
    s = settings
    clean = st.printable_ratio >= s.classify_min_printable_ratio and st.garbage_ratio <= s.classify_max_garbage_ratio
    img = m["image_coverage"]
    if st.characters >= s.classify_min_text_chars and clean:
        why = (f"usable text layer: {st.characters} chars, printable {st.printable_ratio:.2f}, "
               f"noise {st.garbage_ratio:.2f}")
        if img >= s.classify_full_page_image_coverage:
            why += f"; full-page image ({img:.0%}) carries a usable text layer (pre-OCR'd scan)"
        return PageClassification("DIGITAL", "PDF_TEXT", why, m)
    if st.characters > 0 and not clean:
        return PageClassification("SCANNED", "OCR", (
            f"text layer present but unreliable (printable {st.printable_ratio:.2f} < "
            f"{s.classify_min_printable_ratio} or noise {st.garbage_ratio:.2f} > {s.classify_max_garbage_ratio})"), m)
    if st.characters > 0:
        if img > 0.05:
            return PageClassification("SCANNED", "OCR",
                                       f"sparse text layer ({st.characters} chars) over image content ({img:.0%})", m)
        return PageClassification("DIGITAL", "PDF_TEXT",
                                  f"short but clean text layer ({st.characters} chars) and no images", m)
    if img > 0.05:
        return PageClassification("SCANNED", "OCR", f"no text layer; images cover {img:.0%} of the page", m)
    ink = _ink_ratio(page)
    m["ink_ratio"] = round(ink, 5)
    if ink < s.classify_blank_ink_ratio:
        return PageClassification("UNREADABLE", "NONE", f"blank page (no text layer, ink {ink:.3%})", m)
    return PageClassification("SCANNED", "OCR", f"no text layer but drawn content (ink {ink:.2%}); "
                                                f"text may be vector outlines", m)


def reconstruct_lines(words: list[tuple]) -> str:
    """Rebuild reading order from word boxes: cluster words into visual lines by vertical
    centre, order left-to-right, and keep wide horizontal gaps as double spaces so table
    columns stay separable (e.g. 'Sub Total  1,65,000.00')."""
    if not words:
        return ""
    heights = [w[3] - w[1] for w in words if w[3] > w[1]]
    tol = max(1.5, 0.5 * (median(heights) if heights else 10))
    char_ws = [(w[2] - w[0]) / len(w[4]) for w in words if w[4] and w[2] > w[0]]
    char_w = median(char_ws) if char_ws else 4.0
    lines: list[list] = []
    centres: list[float] = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        yc = (w[1] + w[3]) / 2
        if lines and abs(yc - centres[-1]) <= tol:
            lines[-1].append(w)
            centres[-1] = sum((x[1] + x[3]) / 2 for x in lines[-1]) / len(lines[-1])
        else:
            lines.append([w])
            centres.append(yc)
    out = []
    for line in lines:
        line.sort(key=lambda w: w[0])
        parts, prev_x1 = [], None
        for w in line:
            if prev_x1 is not None:
                parts.append("  " if w[0] - prev_x1 > 2.0 * char_w else " ")
            parts.append(w[4])
            prev_x1 = w[2]
        out.append("".join(parts))
    return "\n".join(out)


def extract_digital(page: pymupdf.Page) -> DigitalPage:
    raw = page.get_text("text")
    words = page.get_text("words")  # (x0, y0, x1, y1, word, block_no, line_no, word_no)
    blocks = [{"bbox": [round(b[0], 2), round(b[1], 2), round(b[2], 2), round(b[3], 2)], "text": b[4],
               "block_no": b[5]} for b in page.get_text("blocks") if b[6] == 0]
    word_boxes = [{"text": w[4], "bbox": [round(w[0], 2), round(w[1], 2), round(w[2], 2), round(w[3], 2)],
                   "block": w[5], "line": w[6], "confidence": None} for w in words]
    return DigitalPage(raw, reconstruct_lines(words), blocks, word_boxes)
