# PS-1 Invoice Processing — Synthetic Dataset

Test data for an explainable invoice-to-decision pipeline: **PDF → extraction → vendor / PO / tax / duplicate checks → APPROVE · APPROVE_WITH_NOTE · HOLD · REJECT**, with a reason for every decision.

## Scope

| In scope | Out of scope |
|---|---|
| Synthetic Indian procurement data (fictional buyer **Kestrel Home Retail Pvt Ltd**, Karnataka, state 29) | Real companies, real GSTINs and real bank accounts |
| INR only, GST at 18% (CGST+SGST or IGST) | Multi-currency conversion |
| Two-way match: invoice against PO | Three-way match with goods receipts |
| Validation and decision generation | Payment execution |
| Structural GSTIN checks (format and check character) | GSTN portal or registration lookup. A valid check character proves format only. |

Every policy value is a **proposed synthetic company policy**, not a universal accounting or tax rule.

## Regenerate and validate

```bash
python scripts/generate_dataset.py     # deterministic: identical bytes on every run
python scripts/validate_dataset.py     # exit 0 = no integrity failures
```

Requirements: Python 3.10+, `reportlab`, `pymupdf`, `Pillow`. The generator overwrites `data/master`, `data/invoices` and `data/tests`. It never touches this README.

## Directory structure

```text
data/
├── master/                         IMMUTABLE SEED (runtime inputs)
│   ├── vendors.csv                 6 vendors (5 ACTIVE, 1 BLOCKED)
│   ├── purchase_orders.csv         25 PO headers
│   ├── po_lines.csv                36 PO lines
│   ├── invoice_history.csv         11 previously processed invoices
│   ├── invoice_history_lines.csv   14 historical lines (line-level billing)
│   ├── ap_policy.json              tolerances, rules, reason codes, priorities
│   └── SEED_MANIFEST.json          sha256 of every seed file and PDF
├── invoices/                       runtime inputs
│   ├── inv_01_acme.pdf … inv_16_evergreen.pdf   16 primary invoices
│   └── resubmissions/inv_10_acme_resubmitted.pdf  corrected invoice (SEQ-C)
├── tests/                          GROUND TRUTH: never read by the application
│   ├── expected_outcomes.csv       expected decision per primary PDF (also the scenario manifest)
│   ├── ground_truth_extraction.json  what a perfect extractor should read
│   ├── validation_fixtures.json    30 isolated rule tests (no PDFs)
│   └── test_sequences.json         3 stateful multi-step tests
└── README.md
scripts/
├── generate_dataset.py
└── validate_dataset.py
```

**Separation rule.** The application may read `master/` and `invoices/` only. `tests/` holds answers, and filenames are neutral (vendor slug plus number), so scenario information exists only in `tests/expected_outcomes.csv`.

**Runtime state.** Copy `data/master` to a separate runtime store (for example `data/runtime/` or a database) before processing, and write decisions there. The validator compares the seed against `SEED_MANIFEST.json`, so any write into `data/master` shows up as a `seed_immutability` failure.

## Data dictionary

All CSVs are UTF-8. **Read every column as a string** and convert explicitly: GSTINs, IFSCs and bank accounts must keep their leading zeros (for example `001205004567`). Money is a 2-dp decimal string, and quantities are decimal strings (`41.5` hours is valid).

### vendors.csv: key `vendor_id`
| Column | Meaning |
|---|---|
| vendor_id | `V-01` … `V-06` |
| legal_name / vendor_aliases | Registered name; `\|`-separated aliases also accepted for matching |
| gstin, pan, state_code, state, city, address | GSTIN embeds state_code and PAN, with a valid check character. The state decides CGST+SGST vs IGST. |
| vendor_status / status_reason | `ACTIVE` or `BLOCKED` (Fortline, V-06) |
| bank_name, bank_account_number, bank_ifsc, bank_account_holder | **Trusted** bank details. Invoices never update these. |
| payment_terms_days, currency | Due date = invoice date + terms; currency is always INR |
| approved_date, bank_last_verified_at | Onboarding and last bank call-back verification dates |

### purchase_orders.csv: key `po_id`, FK `vendor_id`
| Column | Meaning |
|---|---|
| po_status | `OPEN`, `PARTIALLY_BILLED`, `CLOSED`, `ON_HOLD`, `CANCELLED` |
| status_reason | Required for ON_HOLD, CANCELLED and short-closed POs |
| description, department, cost_center, requester | Business context and routing for holds |
| subtotal / tax_amount / total_amount | Equal the sum of PO lines; subtotal excludes GST |
| amount_already_billed | **Derived**: sum of `subtotal` for APPROVED + PAID history invoices |
| partial_billing_allowed | `true` / `false` |

### po_lines.csv: key `po_line_id` (`PO-1003-02`), FK `po_id`
`item_code` (scope category, for example `SVC-HOUSEKEEPING`), `description`, `hsn_sac`, `ordered_quantity`, `previously_billed_quantity` (**derived** from history lines of APPROVED/PAID invoices), `unit_of_measure`, `unit_price` (excl. GST), `tax_rate`, `tax_inclusive` (always `false` on POs), `line_subtotal`, `line_tax_amount`, `line_total`.

### invoice_history.csv: key `invoice_id`, FKs `vendor_id`, `po_id`
`invoice_number_raw` (as printed), `invoice_number_normalized` (see the duplicate rules), `invoice_date`, `received_at`, `processed_at`, `subtotal`, `tax_amount`, `total_amount`, `currency`, `status` (`APPROVED`, `PAID`, `HOLD` or `REJECTED`), `decision_reason_code`, `document_hash`.

`document_hash` is **empty for every seed row** because no source PDFs exist for historical invoices. The runtime fills it in with the sha256 of each processed PDF.

### invoice_history_lines.csv: key `invoice_history_line_id`, FKs `invoice_id`, `po_line_id`
`billed_quantity`, `unit_price`, `subtotal`, `tax_amount`, `total_amount`. The PO line must belong to the invoice's PO, and the lines reconcile with the invoice header. A bundled historical invoice (H-0005) is allocated across the three PO lines it covered.

### Authoritative vs derived

| Authoritative (edit these) | Derived (recomputed; validator checks equality) |
|---|---|
| `invoice_history` + `invoice_history_lines` | `purchase_orders.amount_already_billed`, `po_lines.previously_billed_quantity` |
| PO lines | PO header subtotal, tax and total |
| — | Available balance = `subtotal − amount_already_billed` (or 0 when CLOSED or CANCELLED); not stored |

Only **APPROVED** and **PAID** rows consume a PO. HOLD (H-0011) and REJECTED (H-0009) rows don't. Moving from APPROVED to PAID changes the status of the same row, so an invoice is never counted twice.

## Invoice scenarios

Balances are PO subtotal excluding GST. Percentages are defined under **Tolerance formulas** below.

| # | File | Scenario | Decision | Reason codes (primary first) |
|---|---|---|---|---|
| 01 | inv_01_acme | Clean, exact PO-1001 match | APPROVE | ALL_CHECKS_PASSED |
| 02 | inv_02_cloudnine | 41.5 h vs 40 h: **qty +3.75%**, unit price 0%, amount vs billed qty 0%, **PO overrun +1.21%** | APPROVE_WITH_NOTE | WITHIN_TOLERANCE |
| 03 | inv_03_deccan | Box price 41 vs 38: **unit price +7.89%**, **invoice amount +6.43%** | HOLD | UNIT_PRICE_MISMATCH; PO_BALANCE_EXCEEDED; AMOUNT_VARIANCE_EXCEEDED |
| 04 | inv_04_brightpath | Tranche 2 of 3 on PO-1002 (1 already paid) | APPROVE | VALID_PARTIAL_INVOICE |
| 05 | inv_05_acme | `ACME-26-27-451` resends approved `ACME/26-27/0451` | REJECT | DUPLICATE_INVOICE; PO_CLOSED |
| 06 | inv_06_evergreen | **Scanned image**, one bundled line vs 3 PO lines | APPROVE_WITH_NOTE | BUNDLED_SCOPE_MATCH |
| 07 | inv_07_deccan | No PO; one strong candidate | HOLD (suggest PO-1006) | MISSING_PO_REFERENCE |
| 08 | inv_08_zenith | Unknown vendor + bad GSTIN check character + PO-1040 doesn't exist | REJECT | UNKNOWN_VENDOR; PO_NOT_FOUND; INVALID_GSTIN |
| 09 | inv_09_cloudnine | Bank details changed (Yes Bank) | HOLD | BANK_DETAILS_CHANGED |
| 10 | inv_10_acme | Printed total 1,16,280 vs computed 1,13,280 | HOLD | INVOICE_TOTAL_MISMATCH |
| 11 | inv_11_cloudnine | 1,50,000 billed vs 1,00,000 remaining on a 5,00,000 PO | HOLD | PO_BALANCE_EXCEEDED; QUANTITY_EXCEEDED |
| 12 | inv_12_acme | Prices printed incl. GST (1,180) vs PO ex-GST (1,000) | APPROVE_WITH_NOTE | TAX_INCLUSIVE_NORMALIZED |
| 13 | inv_13_brightpath | No invoice number anywhere (no label, no placeholder) | HOLD | MISSING_INVOICE_NUMBER |
| 14 | inv_14_fortline | Blocked vendor; everything else valid | REJECT | VENDOR_BLOCKED |
| 15 | inv_15_deccan | Bills the remainder of a **short-closed** PO-1014 | REJECT | PO_CLOSED |
| 16 | inv_16_evergreen | No PO; **two** equally plausible POs (Whitefield and Hoskote deep cleaning, 48,000 each) | HOLD (PO-1015; PO-1016) | AMBIGUOUS_PO_MATCH; MISSING_PO_REFERENCE |

**Distribution:** APPROVE 2 · APPROVE_WITH_NOTE 3 · HOLD 7 · REJECT 4.

**Visual variety.** There are four vendor layouts:
- **Classic:** `Invoice No`, dd/mm/yyyy.
- **Modern:** coloured band, `Invoice #` / `Your PO`, "dd Mon yyyy".
- **Minimal:** typewriter style, `Bill No.` / `Order Ref.`, dd-Mon-yyyy, `Rs.` amounts.
- **Ledger:** serif, `Inv. No.`, dd.mm.yyyy, bank details in the header, PO cited *under* the table.

The set also includes a printed alias (`ACME Office Supplies Pvt. Ltd.`), fractional hours, tax-inclusive pricing and a bank-change notice.

## Policy summary (`master/ap_policy.json`)

### Mandatory fields
Invoice number, invoice date, vendor identity (name **or** GSTIN), currency and grand total. If any is missing the invoice is put on HOLD with `MISSING_*`.

A missing **PO reference is not mandatory**. It triggers PO suggestion plus `MISSING_PO_REFERENCE`, and the invoice is held for a human to confirm.

### Tolerance formulas
All limits are **inclusive**: a variance exactly at the limit passes. Where a limit has both a percentage and a rupee amount, **both** must pass.

| Check | Formula | Code |
|---|---|---|
| Unit price (per line) | pct = \|p_inv − p_po\| / p_po × 100 ≤ **2%** and impact = \|Δp\| × qty ≤ **10,000** | UNIT_PRICE_MISMATCH |
| Quantity (per line, **cumulative**) | prev_billed + billed ≤ ordered × **1.05** | QUANTITY_EXCEEDED |
| Invoice amount | \|subtotal − Σ(billed qty × PO price)\| ≤ **min(2% × expected, 10,000)** | AMOUNT_VARIANCE_EXCEEDED |
| Cumulative PO amount | billed_before + subtotal ≤ PO subtotal + **min(2% × PO subtotal, 10,000)** | PO_BALANCE_EXCEEDED |
| Arithmetic | qty×price vs line, Σlines vs subtotal, subtotal+tax vs total, each GST component: ≤ **1.00** | INVOICE_TOTAL_MISMATCH, LINE_AMOUNT_MISMATCH, TAX_AMOUNT_MISMATCH |
| Approval limit | grand total ≤ **10,00,000** | APPROVAL_LIMIT_EXCEEDED |

- **Partial invoices** are compared with the quantities they bill, never with the whole PO value.
- The quantity and cumulative bands are **lifetime allowances per PO**, so repeated invoices cannot each use the tolerance. For example, invoice 02 uses 3,750 of PO-1003's 6,200 band.
- The expected-outcome columns report four separate figures: `quantity_variance_percent`, `unit_price_variance_percent`, `amount_variance_percent` (against billed qty × PO price) and `authorization_overrun_percent` (cumulative billing against the PO subtotal). The old dataset mixed these up (see the audit below).

### Tax normalisation
- **Intra-state** (vendor state 29): CGST 9% + SGST 9%. **Inter-state**: IGST 18%.
- **Tax-inclusive invoices:** taxable value = gross / 1.18 (rounded half-up to paise). The normalised unit price is printed price / 1.18, and matching uses the normalised values. These invoices get `TAX_INCLUSIVE_NORMALIZED` (APPROVE_WITH_NOTE) so AP books the taxable value.
- If no tax is shown and there is no inclusive statement, the invoice gets `TAX_UNRESOLVED` (HOLD).

### Vendor rules
- **Resolution order:** GSTIN match first (only if the GSTIN is structurally valid), then normalised name or alias.

| Situation | Decision | Code |
|---|---|---|
| Unknown vendor | REJECT | UNKNOWN_VENDOR |
| Blocked vendor | REJECT | VENDOR_BLOCKED |
| GSTIN fails the format/check-character test | HOLD (could be a typo or OCR error) | INVALID_GSTIN |
| GSTIN and name point to different vendors, or a valid GSTIN differs from the master | HOLD | VENDOR_IDENTITY_CONFLICT |
| Bank details differ from the master | HOLD, **never** auto-update the master | BANK_DETAILS_CHANGED |

- When the vendor can't be resolved, the checks that depend on it are skipped: bank, duplicate, PO ownership, tax type and line matching.

### PO rules

| PO situation | Decision | Code |
|---|---|---|
| OPEN / PARTIALLY_BILLED | Continue checks | — |
| ON_HOLD | HOLD (matching still recorded) | PO_ON_HOLD |
| CLOSED | REJECT | PO_CLOSED |
| CANCELLED | REJECT | PO_CANCELLED |
| PO number doesn't exist | REJECT | PO_NOT_FOUND |
| PO belongs to another vendor | HOLD | PO_VENDOR_MISMATCH |
| Invoice currency ≠ PO currency | HOLD | CURRENCY_MISMATCH |

- **CLOSED and CANCELLED POs have 0 available balance**, because closing a PO withdraws whatever authorisation remained.

### PO suggestion when no PO is cited
A PO is a candidate when all of these hold:
- It belongs to the same vendor and is OPEN or PARTIALLY_BILLED.
- Every invoice line matches a PO line by token overlap |A∩B|/min(|A|,|B|) ≥ 0.5, after removing stop-words, numbers, months and years.
- The invoice subtotal ≤ available balance + band.

One candidate gives a suggestion. More than one gives `AMBIGUOUS_PO_MATCH`, and every candidate is listed rather than one being picked.

### Duplicate detection
Duplicate checks only compare invoices from the **same vendor**, so different vendors can share a number.

**Normalisation:**
1. Uppercase.
2. Split on any non-alphanumeric character.
3. Strip leading zeros from purely numeric tokens.
4. Join with `-`.

Both `ACME/26-27/0451` and `ACME-26-27-451` become `ACME-26-27-451`. Mixed tokens such as `INV0451` are left alone, so similar-looking numbers aren't over-merged.

| Situation | Result |
|---|---|
| PDF sha256 equals an APPROVED/PAID row's hash | DUPLICATE_INVOICE (REJECT) |
| Same normalised number + same date + total within 1.00 against an APPROVED/PAID row | DUPLICATE_INVOICE (REJECT) |
| Same normalised number but different date or amount | SUSPECTED_DUPLICATE (HOLD) |
| Same number as a HOLD/REJECTED row only | CORRECTED_RESUBMISSION (note); full validation runs, and the old row is linked as superseded |

### Bundled invoices
These are invoices with one line against a multi-line PO, where no line-level match is possible. They are approved with `BUNDLED_SCOPE_MATCH` **only if all of the following hold**:
- The vendor is active and owns the PO.
- The PO is open and the currency matches.
- A scope alias in the description covers every remaining PO line's `item_code`. For example, `facility management` covers housekeeping, security and pantry.
- The service month and year match.
- The HSN/SAC code matches.
- The subtotal equals the remaining PO subtotal within the 1.00 rounding tolerance. No price tolerance applies.
- Tax, arithmetic and extraction-confidence checks pass.

Otherwise the result is `BUNDLED_SCOPE_UNVERIFIED` (HOLD).

### Decision priority
**REJECT > HOLD > APPROVE_WITH_NOTE > APPROVE.**
- Every detected issue is recorded.
- The primary reason is the first code of the winning severity in `reason_codes` order. That order puts root causes first, for example a price mismatch before the balance overrun it causes.
- `ALL_CHECKS_PASSED` and `VALID_PARTIAL_INVOICE` appear only when no other code is present.

## Ground truth (`tests/ground_truth_extraction.json`)
One record per PDF (17), each split into two parts:
- **`extraction`**: exactly what is visible on the document. It covers raw invoice number, ISO dates, vendor name as printed (uppercase on minimal layouts), GSTIN, PO reference, bank details, tax type and components, subtotal, tax, **printed** grand total, line items, notices and `missing_fields`. Absent values are `null`; nothing comes from master data.
- **`derived`**: computed values that are not extraction targets. These are the computed totals, `printed_vs_computed_grand_total_diff` (invoice 10: 3,000.00), normalised ex-GST prices (invoice 12) and the document sha256.

The validator checks every extraction value of the 15 digital PDFs against their text layer. The scanned invoice 06 has no text layer, so it was checked visually.

## Fixtures (`tests/validation_fixtures.json`)
There are 30 isolated tests, each containing `initial_state` (the seed plus optional overlays), an extraction-shaped `input`, the expected decision and codes, metrics, and state changes.

They cover:
- **Exact boundaries:** 2% (FX-01/02), ₹10,000 (FX-03/04), quantity 5% (FX-05/06), unit price 2% (FX-07/08), rounding ₹0.50 vs ₹1.50 (FX-09/10).
- **Duplicates:** same number from a different vendor (FX-11), suspected duplicate (FX-12), corrected resubmission (FX-13).
- **Each invoice-08 failure in isolation:** unknown vendor, invalid GSTIN, missing PO (FX-14–16).
- **Other rules:**
  - PO-level: PO of another vendor, currency mismatch, on-hold PO, cancelled PO.
  - Approval limit: an invoice above the auto-approval limit.
  - Missing fields: missing date, missing total.
  - Quantity and bundling: cumulative quantity overbilling with plenty of money left, bundled invoice with unrelated scope.
  - Partial billing: a partial invoice where partial billing is not allowed.
  - Extraction: low OCR confidence on the total.
  - Tax: wrong tax type, unresolved tax.
  - Vendor identity: a GSTIN that conflicts with the vendor name.

## Stateful sequences (`tests/test_sequences.json`)
Each sequence starts from a fresh copy of the seed.

- **SEQ-A, duplicate prevention:** inv_01 is APPROVED (PO-1001 billed 73,400, CLOSED). The same file is then REJECTED (DUPLICATE_INVOICE + PO_CLOSED), and the billed amount stays 73,400.
- **SEQ-B, partial billing:** inv_04 is APPROVED (balance 50,000). A 2-tranche invoice is HELD (PO_BALANCE_EXCEEDED + QUANTITY_EXCEEDED) and the balance stays 50,000. The final tranche is then APPROVED and the PO is CLOSED.
- **SEQ-C, corrected invoice:** inv_10 is HELD. The resubmitted PDF, with the same number and the correct total, gets APPROVE_WITH_NOTE (CORRECTED_RESUBMISSION). Sending the resubmission again is REJECTED as a duplicate.

## Validation (`scripts/validate_dataset.py`)
The validator covers:
- Schemas, types, primary keys and foreign keys.
- GSTIN check characters, PO, line and history arithmetic.
- History-to-PO reconciliation of amounts and quantities, status consistency and timelines.
- Policy consistency.
- PDF readability, text-layer presence or absence, and neutral metadata and filenames.
- PDF content against ground truth, and coverage.
- The seed manifest.

It also **independently recomputes every expected outcome, fixture and sequence** from the ground truth, master data and policy. It has its own GSTIN, normalisation, tolerance and matching logic, so a hand-written expectation that the policy doesn't support fails. Results are reported as **integrity failures** (exit 1) or **intentional test conditions** (listed, expected).

The validator is a test oracle over ground truth. It is not the invoice-processing engine, and it does no extraction.

## Audit of the original 10-invoice dataset (v1) and fixes

| # | v1 issue | Fix |
|---|---|---|
| 1 | Invoice 02 called "+1.2%" variance; the quantity variance is really 3.75%, and line 2's amount variance is 3.75%, which a 2% rule would fail. There was no quantity tolerance, so APPROVE_WITH_NOTE wasn't backed by policy. | Added a cumulative 5% quantity tolerance and a cumulative PO band; recorded 3.75% (qty) and 1.21% (overrun) separately |
| 2 | Invoice 03 "+6.4%" was the invoice-level figure; the unit-price variance is 7.89% | Both recorded separately |
| 3 | PO-1002 was `1 lot @ 1,50,000` while invoice 04 billed `1 lot @ 50,000`, a 66.7% unit-price mismatch at line level | PO line is now `3 tranche @ 50,000`, with quantity tracked in history lines |
| 4 | Invoice 05's normalised number was documented as `ACME26270451`, but stripping punctuation gives `ACME2627451` vs `ACME26270451`, so they never matched | Token-based normalisation that strips leading zeros, plus required date and amount evidence |
| 5 | Invoice 06 was approved on matching totals alone | Bundled rule needs scope, period, HSN, exact remaining amount and confidence; result is now APPROVE_WITH_NOTE |
| 6 | `amount_billed` and `amount_remaining` were stored independently with no line-level history, so they couldn't be reconciled | Added `invoice_history_lines.csv`; billed fields derived and checked; `amount_remaining` dropped |
| 7 | The modern layout never stated the currency (a mandatory field) on invoices 02, 04 and 09 | Added "All amounts in INR" |
| 8 | Filenames gave the scenario away (`inv_05_duplicate.pdf`) | Neutral `inv_NN_<vendor>.pdf`; scenarios only in `tests/` |
| 9 | Decision labels weren't machine-readable (`HOLD_FOR_REVIEW (fraud risk)`, `REJECT_DUPLICATE`) | Four decisions plus reason codes |
| 10 | Duplicate rule "same vendor + date + total" would flag legitimate recurring fixed-fee invoices | Number-based match plus evidence; hash match; vendor scoping |
| 11 | PO-1010 (blocked vendor) was ON_HOLD, giving two failure causes | Set to OPEN so VENDOR_BLOCKED is the only failure (invoice 14) |
| 12 | No HOLD or REJECTED history, no timestamps, lowercase statuses | Added H-0009 (REJECTED) and H-0011 (HOLD), `received_at` / `processed_at`, uppercase enums |
| 13 | Binary floats in arithmetic; PDFs not reproducible (timestamps, unseeded noise) | `Decimal` everywhere; reportlab invariant mode; seeded scan noise; fixed PDF dates |
| 14 | PO-1011 said "Dec 2026" for a November service | Changed to Nov 2026 |
| 15 | Policy had no mandatory fields, quantity, cumulative, tax-inclusive, bundling or decision-priority rules | Policy v2.0.0 (see above) |

**Policy changes to note:**
- The auto-approval limit was raised from 5,00,000 to **10,00,000**. Otherwise the ₹10,000 boundary fixtures, which need a PO above 5,00,000, would also trip the approval limit.
- Minimum extraction confidence was raised from 0.85 to **0.90**.

## Intentionally invalid data

| Where | What is deliberately wrong |
|---|---|
| inv_08 | GSTIN check character |
| inv_10 | Printed grand total |
| inv_09 | Bank details |
| inv_03 | Unit price |
| inv_11 | Cumulative amount and quantity |
| inv_13 | Missing invoice number |
| inv_07 / inv_16 | Missing PO reference |
| inv_05 | Duplicate invoice |
| PO-1014 | Short-closed |
| PO-1017 | On hold |
| PO-1018 | Cancelled |
| H-0009 / H-0011 | Rejected / held history rows |

Everything else is expected to be valid. The validator confirms that each intentional problem produces exactly its expected reason codes and nothing else.

## Known limitations
- **One page each, one GST rate.** Every invoice is a single page at 18% GST. There are no discounts, freight lines, TDS, cess or reverse charge.
- **One scanned invoice.** Its ground truth assumes perfect legibility. OCR confidence is exercised through fixture FX-26 rather than a second noisy PDF.
- **Simple matching heuristics.** The PO-suggestion and bundle-scope rules use transparent keyword heuristics, chosen to be explainable. A production system might use embeddings or an LLM, with these rules as guard-rails.
- **No goods receipts.** Quantities are checked against the PO, not against what was physically received.
- **Duplicate normalisation is conservative.** Numbers such as `INV0451` and `INV-451` are *not* merged.
