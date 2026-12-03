# Invoice analysis evaluation (Phases 3-5)

Provider: **gemini** (gemini-3.5-flash-lite) - AI: True

| File | Run | Fields correct | Vendor | Identity | PO | Candidates | Mode | Vendor OK | PO OK |
|---|---|---|---|---|---|---|---|---|---|
| inv_01_acme.pdf | COMPLETED | 28/28 | V-01 | VERIFIED | PO-1001 | - | LINE_LEVEL | True | True |
| inv_02_cloudnine.pdf | COMPLETED | 23/24 | V-03 | VERIFIED | PO-1003 | - | LINE_LEVEL | True | True |
| inv_03_deccan.pdf | COMPLETED | 24/24 | V-04 | VERIFIED | PO-1004 | - | LINE_LEVEL | True | True |
| inv_04_brightpath.pdf | COMPLETED | 20/20 | V-02 | VERIFIED | PO-1002 | - | LINE_LEVEL | True | True |
| inv_05_acme.pdf | COMPLETED | 24/24 | V-01 | VERIFIED | PO-0999 | - | LINE_LEVEL | True | True |
| inv_06_evergreen.pdf | COMPLETED | 20/20 | V-05 | VERIFIED | PO-1005 | - | BUNDLED_SCOPE | True | True |
| inv_07_deccan.pdf | COMPLETED | 20/20 | V-04 | VERIFIED | - | PO-1006 | LINE_LEVEL | True | True |
| inv_08_zenith.pdf | COMPLETED | 19/20 | - | UNKNOWN | - | - | UNRESOLVED | True | True |
| inv_09_cloudnine.pdf | COMPLETED | 20/20 | V-03 | VERIFIED | PO-1007 | - | LINE_LEVEL | True | True |
| inv_10_acme.pdf | COMPLETED | 20/20 | V-01 | VERIFIED | PO-1008 | - | LINE_LEVEL | True | True |
| inv_11_cloudnine.pdf | COMPLETED | 20/20 | V-03 | VERIFIED | PO-1012 | - | LINE_LEVEL | True | True |
| inv_12_acme.pdf | COMPLETED | 20/20 | V-01 | VERIFIED | PO-1013 | - | LINE_LEVEL | True | True |
| inv_13_brightpath.pdf | COMPLETED | 20/20 | V-02 | VERIFIED | PO-1011 | - | LINE_LEVEL | True | True |
| inv_14_fortline.pdf | COMPLETED | 20/20 | V-06 | VERIFIED | PO-1010 | - | LINE_LEVEL | True | True |
| inv_15_deccan.pdf | COMPLETED | 19/20 | V-04 | VERIFIED | PO-1014 | - | LINE_LEVEL | True | True |
| inv_16_evergreen.pdf | COMPLETED | 20/20 | V-05 | VERIFIED | - | PO-1015, PO-1016 | UNRESOLVED | True | True |
| resubmissions/inv_10_acme_resubmitted.pdf | COMPLETED | 19/20 | V-01 | VERIFIED | PO-1008 | - | LINE_LEVEL | n/a | n/a |

## Summary

```json
{
  "provider": "gemini",
  "model": "gemini-3.5-flash-lite",
  "is_ai": true,
  "documents": 17,
  "pipeline_completed": 17,
  "technical_failures": [],
  "field_accuracy_overall": "356/360 (98.9%)",
  "field_accuracy_by_field": {
    "bank_account_number": "17/17",
    "bank_ifsc": "17/17",
    "bank_name": "17/17",
    "buyer_gstin": "17/17",
    "currency": "17/17",
    "due_date": "17/17",
    "grand_total": "17/17",
    "invoice_date": "17/17",
    "invoice_number": "17/17",
    "line.amount": "22/22",
    "line.description": "22/22",
    "line.quantity": "22/22",
    "line.unit_price": "22/22",
    "line_item_count": "17/17",
    "po_reference": "17/17",
    "subtotal": "17/17",
    "tax_inclusive": "13/17",
    "tax_total": "17/17",
    "vendor_gstin": "17/17",
    "vendor_name": "17/17"
  },
  "vendor_accuracy": "16/16",
  "po_accuracy": "16/16",
  "phase45_reason_code_accuracy": "16/16",
  "field_errors": [
    "inv_02_cloudnine.pdf: tax_inclusive got None expected False",
    "inv_08_zenith.pdf: tax_inclusive got None expected False",
    "inv_15_deccan.pdf: tax_inclusive got None expected False",
    "resubmissions/inv_10_acme_resubmitted.pdf: tax_inclusive got None expected False"
  ],
  "incorrect_vendor_matches": [],
  "incorrect_po_matches": []
}
```
