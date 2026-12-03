"""Heuristic extraction-quality assessment (page and document level).

Scores are transparent heuristics on a 0-100 scale, NOT calibrated probabilities. Tesseract
word confidences are engine-reported values, not guarantees of correctness. A page that is
read correctly but simply lacks a field (e.g. no invoice number) is NOT penalised: invoice
labels only ever add positive evidence, they are never required.

Text cleaning (light_clean) is also defined here because both extraction paths share it.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field

QUALITY_RANK = {"FAILED": 0, "POOR": 1, "ACCEPTABLE": 2, "GOOD": 3}

# Warning codes (stored as plain strings)
LOW_OCR_CONFIDENCE = "LOW_OCR_CONFIDENCE"
INSUFFICIENT_TEXT = "INSUFFICIENT_TEXT"
POSSIBLE_TEXT_CORRUPTION = "POSSIBLE_TEXT_CORRUPTION"
PARTIAL_PAGE_EXTRACTION = "PARTIAL_PAGE_EXTRACTION"
OCR_REQUIRED = "OCR_REQUIRED"
OCR_ENGINE_UNAVAILABLE = "OCR_ENGINE_UNAVAILABLE"
OCR_TIMEOUT = "OCR_TIMEOUT"
UNREADABLE_PAGE = "UNREADABLE_PAGE"
BLANK_PAGE = "BLANK_PAGE"
NO_DOCUMENT_SIGNALS = "NO_DOCUMENT_SIGNALS"
PAGE_PROCESSING_ERROR = "PAGE_PROCESSING_ERROR"

# Words that commonly appear on invoices across vendors (positive evidence only).
SIGNAL_WORDS = {
    "invoice", "bill", "tax", "gst", "gstin", "cgst", "sgst", "igst", "total", "subtotal", "amount",
    "qty", "quantity", "rate", "price", "date", "due", "po", "order", "bank", "ifsc", "hsn", "sac",
    "payable", "inr", "rs", "description", "particulars", "value", "taxable", "pan", "supply",
}
ALLOWED_SYMBOL_TOKENS = {"-", ":", "#", "@", "*", "/", "&", "%", "(", ")", "+", "=", "|", ".", ",", "₹"}
LOW_WORD_CONFIDENCE = 60.0
MIN_MEANINGFUL_CHARS = 20

_BAD_CATEGORIES = {"Cc", "Cf", "Co", "Cn", "Cs"}
_TOKEN = re.compile(r"\S+")


# ============================================================================ text cleaning
_REPLACE = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl",
            " ": " ", " ": " ", " ": " ", " ": " ", " ": " ", " ": " ",
            "​": "", "‌": "", "‍": "", "﻿": "", "­": "", "\t": " ", "\r": ""}
_REPLACE_RE = re.compile("|".join(map(re.escape, _REPLACE)))
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_BLANKS_RE = re.compile(r"\n{3,}")

CLEANING_OPERATIONS = [
    "ligatures (ﬁ ﬂ ﬀ ﬃ ﬄ) expanded to plain letters",
    "non-breaking / thin / figure spaces -> normal space; zero-width chars and soft hyphens removed",
    "Unicode NFC normalisation (NOT NFKC, so symbols such as ₹ and digits are untouched)",
    "control characters removed (newlines kept), tabs -> space, CR removed",
    "trailing whitespace stripped per line; 3+ consecutive newlines collapsed to one blank line",
    "NOT changed: case, digits, commas, decimal points, hyphens, slashes, currency symbols, "
    "runs of interior spaces (they mark table columns)",
]


def light_clean(text: str) -> str:
    if not text:
        return ""
    t = _REPLACE_RE.sub(lambda m: _REPLACE[m.group(0)], text)
    t = unicodedata.normalize("NFC", t)
    t = _CONTROL_RE.sub("", t)
    t = "\n".join(line.rstrip() for line in t.split("\n"))
    return _BLANKS_RE.sub("\n\n", t).strip("\n")


# ============================================================================ statistics
@dataclass
class TextStats:
    characters: int = 0            # non-whitespace characters
    words: int = 0                 # whitespace-separated tokens
    printable_ratio: float = 0.0   # share of non-whitespace chars that are normal printable chars
    garbage_ratio: float = 0.0     # share of tokens that are mostly non-alphanumeric noise
    digit_tokens: int = 0
    signal_words: int = 0
    replacement_chars: int = 0

    def as_dict(self) -> dict:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def text_stats(text: str) -> TextStats:
    chars = [c for c in (text or "") if not c.isspace()]
    if not chars:
        return TextStats()
    bad = sum(1 for c in chars if c == "�" or unicodedata.category(c) in _BAD_CATEGORIES)
    tokens = _TOKEN.findall(text)
    garbage = 0
    for tok in tokens:
        if tok in ALLOWED_SYMBOL_TOKENS:
            continue
        alnum = sum(ch.isalnum() for ch in tok)
        if alnum / len(tok) < 0.5:
            garbage += 1
    words_lower = {re.sub(r"[^a-z]", "", t.lower()) for t in tokens}
    return TextStats(
        characters=len(chars), words=len(tokens), printable_ratio=1 - bad / len(chars),
        garbage_ratio=garbage / len(tokens) if tokens else 0.0,
        digit_tokens=sum(1 for t in tokens if any(ch.isdigit() for ch in t)),
        signal_words=len(words_lower & SIGNAL_WORDS), replacement_chars=text.count("�"))


# ============================================================================ assessment
@dataclass
class QualityAssessment:
    quality: str
    score: int                      # heuristic 0-100, not a probability
    warnings: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    ocr_confidence: float | None = None


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def assess_page(text: str, method: str, *, word_confidences: list[float] | None = None,
                good_conf: float = 80.0, acceptable_conf: float = 65.0) -> QualityAssessment:
    st = text_stats(text)
    warnings: list[str] = []
    stats = st.as_dict()
    if st.characters == 0:
        return QualityAssessment("FAILED", 0, [INSUFFICIENT_TEXT], stats)
    volume = min(1.0, st.characters / 50)
    clean = st.printable_ratio * (1 - st.garbage_ratio)
    if st.characters < MIN_MEANINGFUL_CHARS:
        warnings.append(INSUFFICIENT_TEXT)
    corrupted = st.printable_ratio < 0.95 or st.garbage_ratio > 0.25
    if corrupted:
        warnings.append(POSSIBLE_TEXT_CORRUPTION)
    if st.digit_tokens == 0 and st.signal_words == 0:
        warnings.append(NO_DOCUMENT_SIGNALS)

    conf = None
    if method == "OCR":
        confs = [c for c in (word_confidences or []) if c >= 0]
        conf = _mean(confs) or 0.0
        low_ratio = sum(1 for c in confs if c < LOW_WORD_CONFIDENCE) / len(confs) if confs else 1.0
        stats.update(mean_word_confidence=round(conf, 2), low_confidence_word_ratio=round(low_ratio, 4),
                     scored_words=len(confs))
        if conf < acceptable_conf or low_ratio > 0.30:
            warnings.append(LOW_OCR_CONFIDENCE)
        score = conf * clean * volume * (1 - 0.5 * low_ratio)
        if conf >= good_conf and low_ratio <= 0.20 and not corrupted and st.characters >= 50:
            quality = "GOOD"
        elif conf >= acceptable_conf and st.garbage_ratio <= 0.30 and st.characters >= MIN_MEANINGFUL_CHARS:
            quality = "ACCEPTABLE"
        else:
            quality = "POOR"
    else:
        score = 100 * clean * volume
        if not corrupted and st.characters >= 50:
            quality = "GOOD"
        elif st.printable_ratio >= 0.90 and st.garbage_ratio <= 0.35 and st.characters >= MIN_MEANINGFUL_CHARS:
            quality = "ACCEPTABLE"
        else:
            quality = "POOR"
    if st.signal_words:  # positive evidence only
        score = min(100.0, score + 2)
    return QualityAssessment(quality, int(round(score)), warnings, stats,
                             round(conf, 2) if conf is not None else None)


def combine_document(page_results: list[dict]) -> tuple[str, list[str]]:
    """page_results: [{quality, warnings, blank}] -> (document quality, document-level warnings)."""
    warnings: list[str] = []
    content = [p for p in page_results if not p["blank"]]
    if any(p["blank"] for p in page_results):
        warnings.append(BLANK_PAGE)
    if not content:
        return "FAILED", warnings + [UNREADABLE_PAGE]
    failed = [p for p in content if p["quality"] == "FAILED"]
    if len(failed) == len(content):
        return "FAILED", warnings
    worst = min(QUALITY_RANK[p["quality"]] for p in content if p["quality"] != "FAILED")
    quality = next(q for q, r in QUALITY_RANK.items() if r == worst)
    if failed:
        warnings.append(PARTIAL_PAGE_EXTRACTION)
        quality = "POOR" if QUALITY_RANK[quality] > QUALITY_RANK["POOR"] else quality
    return quality, warnings
