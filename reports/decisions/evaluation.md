# Decision evaluation (Phases 6-8)

Extraction provider: **gemini** (AI: True). Each scenario ran in a fresh seeded database.

## Invoices (end to end)

| File | Expected | Actual | Codes | Primary | Reason codes | PO | Committed before -> after | Status before -> after |
|---|---|---|---|---|---|---|---|---|
| inv_01_acme.pdf | APPROVE | APPROVE | OK | ALL_CHECKS_PASSED | ALL_CHECKS_PASSED | PO-1001 | 0.00 -> 73400.00 | OPEN -> CLOSED |
| inv_02_cloudnine.pdf | APPROVE_WITH_NOTE | APPROVE_WITH_NOTE | OK | WITHIN_TOLERANCE | WITHIN_TOLERANCE | PO-1003 | 0.00 -> 313750.00 | OPEN -> CLOSED |
| inv_03_deccan.pdf | HOLD | HOLD | OK | UNIT_PRICE_MISMATCH | UNIT_PRICE_MISMATCH, PO_BALANCE_EXCEEDED, AMOUNT_VARIANCE_EXCEEDED | PO-1004 | 0.00 -> 0.00 | OPEN -> OPEN |
| inv_04_brightpath.pdf | APPROVE | APPROVE | OK | VALID_PARTIAL_INVOICE | VALID_PARTIAL_INVOICE | PO-1002 | 50000.00 -> 100000.00 | PARTIALLY_BILLED -> PARTIALLY_BILLED |
| inv_05_acme.pdf | REJECT | REJECT | OK | DUPLICATE_INVOICE | DUPLICATE_INVOICE, PO_CLOSED | PO-0999 | 30000.00 -> 30000.00 | CLOSED -> CLOSED |
| inv_06_evergreen.pdf | APPROVE_WITH_NOTE | APPROVE_WITH_NOTE | OK | BUNDLED_SCOPE_MATCH | BUNDLED_SCOPE_MATCH | PO-1005 | 0.00 -> 165000.00 | OPEN -> CLOSED |
| inv_07_deccan.pdf | HOLD | HOLD | OK | MISSING_PO_REFERENCE | MISSING_PO_REFERENCE | PO-1006 | - | - |
| inv_08_zenith.pdf | REJECT | REJECT | OK | UNKNOWN_VENDOR | UNKNOWN_VENDOR, PO_NOT_FOUND, INVALID_GSTIN | - | - | - |
| inv_09_cloudnine.pdf | HOLD | HOLD | OK | BANK_DETAILS_CHANGED | BANK_DETAILS_CHANGED | PO-1007 | 0.00 -> 0.00 | OPEN -> OPEN |
| inv_10_acme.pdf | HOLD | HOLD | OK | INVOICE_TOTAL_MISMATCH | INVOICE_TOTAL_MISMATCH | PO-1008 | 0.00 -> 0.00 | OPEN -> OPEN |
| inv_11_cloudnine.pdf | HOLD | HOLD | OK | PO_BALANCE_EXCEEDED | PO_BALANCE_EXCEEDED, QUANTITY_EXCEEDED | PO-1012 | 400000.00 -> 400000.00 | PARTIALLY_BILLED -> PARTIALLY_BILLED |
| inv_12_acme.pdf | APPROVE_WITH_NOTE | APPROVE_WITH_NOTE | OK | TAX_INCLUSIVE_NORMALIZED | TAX_INCLUSIVE_NORMALIZED | PO-1013 | 0.00 -> 100000.00 | OPEN -> CLOSED |
| inv_13_brightpath.pdf | HOLD | HOLD | OK | MISSING_INVOICE_NUMBER | MISSING_INVOICE_NUMBER | PO-1011 | 0.00 -> 0.00 | OPEN -> OPEN |
| inv_14_fortline.pdf | REJECT | REJECT | OK | VENDOR_BLOCKED | VENDOR_BLOCKED | PO-1010 | 0.00 -> 0.00 | OPEN -> OPEN |
| inv_15_deccan.pdf | REJECT | REJECT | OK | PO_CLOSED | PO_CLOSED | PO-1014 | 54000.00 -> 54000.00 | CLOSED -> CLOSED |
| inv_16_evergreen.pdf | HOLD | HOLD | OK | AMBIGUOUS_PO_MATCH | AMBIGUOUS_PO_MATCH, MISSING_PO_REFERENCE | PO-1015, PO-1016 | - | - |

## Fixtures

| Fixture | Name | Expected | Actual | Correct | Metrics | State |
|---|---|---|---|---|---|---|
| FX-01 | Exactly 2% financial variance | APPROVE_WITH_NOTE | APPROVE_WITH_NOTE | True | OK | True |
| FX-02 | Financial variance slightly above 2% | HOLD | HOLD | True | OK | True |
| FX-03 | Exactly Rs 10,000 absolute variance (below 2%) | APPROVE_WITH_NOTE | APPROVE_WITH_NOTE | True | OK | True |
| FX-04 | Absolute variance above Rs 10,000 but below 2% | HOLD | HOLD | True | OK | True |
| FX-05 | Quantity variance exactly 5% | APPROVE_WITH_NOTE | APPROVE_WITH_NOTE | True | OK | True |
| FX-06 | Quantity variance just above 5% (money still within cap) | HOLD | HOLD | True | OK | True |
| FX-07 | Unit price variance exactly 2% | APPROVE_WITH_NOTE | APPROVE_WITH_NOTE | True | OK | True |
| FX-08 | Unit price variance just above 2% (amount still within) | HOLD | HOLD | True | OK | True |
| FX-09 | Rounding difference of Rs 0.50 in grand total | APPROVE | APPROVE | True | OK | True |
| FX-10 | Rounding difference of Rs 1.50 in grand total | HOLD | HOLD | True | OK | True |
| FX-11 | Same invoice number used by a different vendor | APPROVE | APPROVE | True | OK | True |
| FX-12 | Same normalised number as an approved invoice, different date and amount | HOLD | HOLD | True | OK | True |
| FX-13 | Corrected resubmission of a held invoice | APPROVE_WITH_NOTE | APPROVE_WITH_NOTE | True | OK | True |
| FX-14 | Unknown vendor in isolation (valid GSTIN, existing PO) | REJECT | REJECT | True | OK | True |
| FX-15 | Invalid GSTIN in isolation (known vendor) | HOLD | HOLD | True | OK | True |
| FX-16 | Nonexistent PO in isolation | REJECT | REJECT | True | OK | True |
| FX-17 | PO belongs to another vendor | HOLD | HOLD | True | OK | True |
| FX-18 | Missing invoice date | HOLD | HOLD | True | OK | True |
| FX-19 | Missing grand total | HOLD | HOLD | True | OK | True |
| FX-20 | Currency mismatch (USD invoice vs INR PO) | HOLD | HOLD | True | OK | True |
| FX-21 | PO on hold | HOLD | HOLD | True | OK | True |
| FX-22 | PO cancelled | REJECT | REJECT | True | OK | True |
| FX-23 | Valid invoice above the auto-approval limit | HOLD | HOLD | True | OK | True |
| FX-24 | Cumulative quantity overbilling with ample monetary balance | HOLD | HOLD | True | OK | True |
| FX-25 | Bundled invoice with matching total but unrelated scope | HOLD | HOLD | True | OK | True |
| FX-26 | OCR uncertain on a critical financial field | HOLD | HOLD | True | OK | True |
| FX-27 | Partial invoice on a PO that does not allow partial billing | HOLD | HOLD | True | OK | True |
| FX-28 | IGST charged by an intra-state vendor | HOLD | HOLD | True | OK | True |
| FX-29 | No GST shown and no inclusive statement | HOLD | HOLD | True | OK | True |
| FX-30 | Name says Cloudnine, GSTIN belongs to Acme | HOLD | HOLD | True | OK | True |

## Sequences

| Seq | Step | Input | Expected | Actual | Correct | Ledger rows | State |
|---|---|---|---|---|---|---|---|
| SEQ-A | 1 | inv_01_acme.pdf | APPROVE | APPROVE | True | 12/12 | True |
| SEQ-A | 2 | inv_01_acme.pdf | REJECT | REJECT | True | 13/13 | True |
| SEQ-B | 1 | inv_04_brightpath.pdf | APPROVE | APPROVE | True | 12/12 | True |
| SEQ-B | 2 | BPL/INV/2026/1240 | HOLD | HOLD | True | 13/13 | True |
| SEQ-B | 3 | BPL/INV/2026/1252 | APPROVE | APPROVE | True | 14/14 | True |
| SEQ-C | 1 | inv_10_acme.pdf | HOLD | HOLD | True | 12/12 | True |
| SEQ-C | 2 | resubmissions/inv_10_acme_resubmitted.pdf | APPROVE_WITH_NOTE | APPROVE_WITH_NOTE | True | 13/13 | True |
| SEQ-C | 3 | resubmissions/inv_10_acme_resubmitted.pdf | REJECT | REJECT | True | 14/14 | True |

## Summary

```json
{
  "extraction_provider": "gemini",
  "is_ai": true,
  "invoices": 16,
  "technical_failures": [],
  "decision_accuracy": "16/16",
  "reason_code_set_exact": "16/16",
  "primary_reason_accuracy": "16/16",
  "reason_code_recall": "23/23",
  "reason_code_precision": "23/23",
  "invoices_with_metric_mismatch": [],
  "fixtures_correct": "30/30",
  "fixture_state_changes_correct": "30/30",
  "fixtures_with_metric_mismatch": [],
  "sequence_steps_correct": "8/8",
  "sequence_states_correct": "8/8",
  "sequence_ledger_counts_correct": "8/8",
  "unexpected_results": []
}
```
