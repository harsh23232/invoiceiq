# Document extraction evaluation

Measured by `scripts/evaluate_document_extraction.py` (real PyMuPDF + Tesseract; isolated DB).
Coverage = important visible values found verbatim in the extracted text (not field-extraction accuracy).

| File | Type | Method | Quality | Status | OCR conf | Chars | Words | ms | Coverage | Warnings |
|---|---|---|---|---|---|---|---|---|---|---|
| inv_01_acme.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 766 | 140 | 12 | 22/22 | - |
| inv_02_cloudnine.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 787 | 139 | 7 | 18/18 | - |
| inv_03_deccan.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 723 | 129 | 9 | 17/17 | - |
| inv_04_brightpath.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 696 | 125 | 6 | 13/13 | - |
| inv_05_acme.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 720 | 127 | 7 | 18/18 | - |
| inv_06_evergreen.pdf | SCANNED | OCR | GOOD | COMPLETED | 92.31 | 756 | 127 | 1086 | 13/14 | - |
| inv_07_deccan.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 649 | 117 | 7 | 12/12 | - |
| inv_08_zenith.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 646 | 117 | 7 | 13/13 | - |
| inv_09_cloudnine.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 792 | 146 | 7 | 14/14 | - |
| inv_10_acme.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 696 | 120 | 6 | 14/14 | - |
| inv_11_cloudnine.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 725 | 129 | 6 | 14/14 | - |
| inv_12_acme.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 734 | 130 | 7 | 14/14 | - |
| inv_13_brightpath.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 659 | 119 | 6 | 12/12 | - |
| inv_14_fortline.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 697 | 121 | 7 | 13/13 | - |
| inv_15_deccan.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 654 | 119 | 7 | 13/13 | - |
| inv_16_evergreen.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 714 | 121 | 6 | 13/13 | - |
| resubmissions/inv_10_acme_resubmitted.pdf | DIGITAL | PDF_TEXT | GOOD | COMPLETED | - | 697 | 120 | 6 | 14/14 | - |

## Summary

```json
{
  "documents": 17,
  "completed": 17,
  "completed_with_warnings": 0,
  "failed": 0,
  "digital": 16,
  "scanned": 1,
  "mixed": 0,
  "avg_processing_ms_all": 70.5,
  "avg_processing_ms_digital": 7.1,
  "ocr_processing_ms": [
    1086
  ],
  "text_coverage_found": 247,
  "text_coverage_checked": 248,
  "ocr_engine": {
    "available": true,
    "version": "5.4.0.20240606",
    "required_languages": [
      "eng"
    ]
  },
  "limitations": [
    "inv_06_evergreen.pdf: missing line1_description"
  ],
  "text_coverage_percent": 99.6
}
```
