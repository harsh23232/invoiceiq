# Generalisation evaluation (unseen layouts)

Provider: **gemini** (AI: True)

| File | Key fields | Vendor | PO | Expected | Actual | Reason codes |
|---|---|---|---|---|---|---|
| U1_deccan_tally_style.pdf | 6/6 | V-04 | PO-1019 | APPROVE | APPROVE | ALL_CHECKS_PASSED |
| U2_evergreen_phone_scan.pdf | 6/6 | V-05 | PO-1009 | APPROVE | APPROVE | ALL_CHECKS_PASSED |
| U3_cloudnine_statement.pdf | 6/6 | V-03 | PO-1020 | HOLD | HOLD | APPROVAL_LIMIT_EXCEEDED |

```json
{
  "provider": "gemini",
  "invoices": 3,
  "is_ai": true,
  "key_fields_found": "18/18",
  "vendor_accuracy": "3/3",
  "po_accuracy": "3/3",
  "decision_accuracy": "3/3",
  "reason_code_exact": "3/3",
  "technical_failures": [],
  "note": "Layouts the extractor was never built against; expected outcomes are test inputs only."
}
```
