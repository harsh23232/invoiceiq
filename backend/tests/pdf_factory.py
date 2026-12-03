"""Builds temporary test PDFs (never written into data/)."""
from __future__ import annotations

from pathlib import Path

import pymupdf

from conftest import INVOICES


def text_pdf(path: Path, pages: int = 1, text: str = "Tax Invoice No INV-1 Total 1,180.00") -> Path:
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_text((72, 72), f"{text} page {i + 1}", fontsize=12)
    doc.save(path)
    return path


def blank_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    doc.new_page()
    doc.save(path)
    return path


def encrypted_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret invoice", fontsize=12)
    doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="user-pw", owner_pw="owner-pw")
    return path


def scanned_page_png(source: str = "inv_06_evergreen.pdf", dpi: int = 150) -> bytes:
    return pymupdf.open(INVOICES / source)[0].get_pixmap(dpi=dpi).tobytes("png")


def mixed_pdf(path: Path) -> Path:
    """Page 1: digital invoice (inv_01). Page 2: image-only scan (inv_06 rendered)."""
    doc = pymupdf.open()
    doc.insert_pdf(pymupdf.open(INVOICES / "inv_01_acme.pdf"))
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=scanned_page_png())
    doc.save(path)
    return path


def image_pdf(path: Path, png: bytes, width: float = 595, height: float = 842) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    page.insert_image(page.rect, stream=png)
    doc.save(path)
    return path
