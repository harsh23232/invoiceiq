// Response models of the InvoiceIQ FastAPI backend. Money and quantities are decimal STRINGS.

export type Decision = 'APPROVE' | 'APPROVE_WITH_NOTE' | 'HOLD' | 'REJECT'
export type RunStatus = 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'INTERRUPTED'
export type RuleStatus = 'PASS' | 'FAIL' | 'WARNING' | 'NOT_APPLICABLE' | 'NOT_EVALUATED'
export type EventStatus = 'QUEUED' | 'STARTED' | 'COMPLETED' | 'FAILED' | 'SKIPPED' | 'WARNING' | 'INTERRUPTED'
export type StageViewStatus =
  | 'PENDING' | 'RUNNING' | 'COMPLETED' | 'COMPLETED_WITH_WARNINGS' | 'FAILED' | 'SKIPPED' | 'INTERRUPTED'
export type Json = string | number | boolean | null | Json[] | { [key: string]: Json }
export type JsonObject = { [key: string]: Json }

export interface Page<T> { items: T[]; total: number; limit: number; offset: number }

export interface ApiErrorBody { error: { code: string; message: string; details?: unknown } }

// ------------------------------------------------------------------ runs
export interface RunSummary {
  run_id: string
  document_id: string
  original_filename: string | null
  status: RunStatus
  trigger: string | null
  decide: boolean | null
  current_stage: string | null
  decision: Decision | null
  primary_reason_code: string | null
  ledger_invoice_id: string | null
  review_id: string | null
  extraction_method: string | null
  attempt_number: number | null
  retry_of: string | null
  original_run_id: string | null
  error_code: string | null
  error_stage: string | null
  error_message: string | null
  duration_ms: number | null
  policy_version: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  invoice_number: string | null
  vendor_name: string | null
  vendor_id: string | null
  po_id: string | null
  grand_total: string | null
  currency: string | null
  document_type: string | null
}

export interface ProcessAccepted {
  run_id: string
  document_id: string
  status: RunStatus
  replayed: boolean
  review_id: string | null
  same_hash_document_ids: string[]
  links: { run: string; events: string; stream: string; stages: string }
}

export interface RunEvent {
  event_id: number
  run_id: string
  sequence: number
  stage: string
  display_name: string
  status: EventStatus
  timestamp: string
  duration_ms: number | null
  summary: string | null
  results: JsonObject | null
  evidence: Json[]
  warnings: Json[]
  errors: { code: string; message: string }[]
  terminal: boolean
}

export interface EventPage { run_id: string; run_status: RunStatus; terminal: boolean; events: RunEvent[]; next_after: number }

export interface StageSummary {
  stage: string
  display_name: string
  description: string
  status: StageViewStatus
  started_at: string | null
  finished_at: string | null
  duration_ms: number | null
  summary: string | null
  warnings: Json[]
  errors: Json[]
  results: JsonObject | null
}

export interface FieldResult {
  raw: string | null
  value: string | null
  status: 'FOUND' | 'MISSING' | 'UNPARSEABLE' | 'DERIVED'
  source_verified: boolean | null
  page: number | null
  evidence: string | null
  warnings: string[]
}

export interface ExtractedLine {
  line_no: number
  description: string | null
  item_code: string | null
  hsn_sac: string | null
  quantity: string | null
  quantity_raw: string | null
  unit_of_measure: string | null
  unit_price: string | null
  unit_price_raw: string | null
  amount: string | null
  amount_raw: string | null
  tax_rate: string | null
  page: number | null
  evidence: string | null
  source_verified: boolean | null
  warnings: string[]
}

export interface StructuredInvoice {
  fields: Record<string, FieldResult>
  invoice_number_normalized: string | null
  tax_inclusive: boolean | null
  tax_inclusive_evidence: string | null
  tax_components: { type: string | null; rate: string | null; amount: string | null; amount_raw: string | null }[]
  line_items: ExtractedLine[]
  notices: string[]
  gstin_check: JsonObject
  uncertain_fields: string[]
  warnings: string[]
}

export interface StructuredExtraction {
  status: string | null
  extraction_method: string
  provider: string | null
  model: string | null
  prompt_version: string | null
  text_attempt_id: string | null
  warnings: string[]
  uncertain_fields: string[]
  duration_ms: number | null
  error_code: string | null
  error_message: string | null
  provider_calls: JsonObject[]
  invoice: StructuredInvoice | null
}

export interface VendorCandidate { vendor_id: string; legal_name: string; vendor_status: string; method: string; score: number | null }

export interface VendorVerification {
  identity_status: string
  vendor_id: string | null
  legal_name: string | null
  vendor_status: string | null
  match_method: string
  similarity_score: number | null
  gstin: { present?: boolean; normalized?: string | null; format_valid?: boolean; checksum_valid?: boolean; state_code?: string | null; matches_master_vendor?: string | null }
  name: { raw?: string | null; normalized?: string | null; exact_match_vendor?: string | null; best_fuzzy_vendor?: string | null; best_fuzzy_score?: number | null }
  candidates: VendorCandidate[]
  trusted_bank: { bank_name: string; account_number_masked: string; ifsc: string; account_holder: string; last_verified_at: string } | null
  bank_comparison: { status?: string; account_matches?: boolean; ifsc_matches?: boolean; invoice_account_masked?: string | null; invoice_ifsc?: string | null; note?: string }
  reason_codes: string[]
  evidence: string[]
  explanation: string
}

export interface POCandidate { po_id: string; score: number; components: Record<string, number>; plausible: boolean; evidence: string[] }

export interface LineMatch {
  invoice_line_no: number
  po_line_id: string | null
  method: string | null
  score: number | null
  uom_compatible: boolean | null
  invoice: JsonObject
  po: JsonObject
  warnings: string[]
}

export interface POMatching {
  status: string
  po_reference_raw: string | null
  po_reference_normalized: string | null
  po_id: string | null
  suggested_po_id: string | null
  candidate_po_ids: string[]
  candidates: POCandidate[]
  po_checks: { exists?: boolean; owner_vendor_id?: string; po_status?: string; po_currency?: string; invoice_currency?: string | null; owned_by_vendor?: boolean | null; currency_matches?: boolean | null; po_date?: string; invoice_not_before_po?: boolean | null }
  matching_mode: string
  line_matches: LineMatch[]
  unmatched_invoice_lines: number[]
  unmatched_po_lines: string[]
  bundled_scope: JsonObject | null
  financials: JsonObject | null
  reason_codes: string[]
  warnings: string[]
  evidence: string[]
  explanation: string
}

export interface RuleResult {
  rule_id: string
  name: string
  category: string
  status: RuleStatus
  severity: string
  reason_code: string | null
  message: string
  observed: Json
  expected: Json
  threshold: Json
  evidence: Json[]
  depends_on: string[]
  required_for_approval: boolean
  policy_version: string
}

export interface NormalizedLine {
  invoice_line_no: number
  po_line_id: string | null
  description: string | null
  quantity: string | null
  uom_compatible: boolean | null
  unit_price_printed: string | null
  gst_rate_used: string | null
  gst_rate_source: string | null
  unit_price_ex_gst: string | null
  amount_printed: string | null
  taxable_amount: string | null
  po_unit_price: string | null
  expected_amount: string | null
  unit_price_variance_pct: string | null
  unit_price_impact: string | null
  within_tolerance: boolean | null
  notes: string[]
}

export interface LineProjection {
  po_line_id: string
  ordered_quantity: string
  committed_quantity_before: string
  billed_quantity: string
  projected_quantity: string
  quantity_cap: string
  remaining_quantity_after: string
  overage_percent: string
  within_limit: boolean
}

export interface Allocation {
  po_line_id: string
  invoice_line_no: number | null
  description: string
  billed_quantity: string
  unit_price_ex_gst: string
  subtotal: string
  gst_rate: string
  method: string
}

export interface POBalanceState {
  po_id?: string
  po_status?: string
  authorised_subtotal?: string
  committed?: string | null
  remaining_authorisation?: string | null
  available_balance?: string
  line_quantities?: Record<string, { ordered?: string; committed: string; remaining: string }>
  note?: string
}

export interface DuplicateMatch {
  invoice_id: string
  vendor_id: string | null
  invoice_number_raw: string | null
  status: string
  consumes_authorisation: boolean
  invoice_date: string | null
  financial_year: string | null
  total_amount: string | null
  currency: string | null
  po_id: string | null
  match_basis: string[]
  same_date: boolean | null
  total_difference: string | null
}

export interface DecisionOutcome {
  outcome_type: string
  decision: Decision
  primary_reason_code: string
  reason_codes: string[]
  invoice: {
    invoice_number_raw: string | null; invoice_number_normalized: string | null; invoice_date: string | null
    currency: string | null; subtotal_printed: string | null; subtotal_ex_gst: string | null; gst_total: string | null
    grand_total: string | null; po_reference_raw: string | null; document_id: string | null; document_sha256: string | null
  }
  vendor: { identity_status: string; vendor_id: string | null; legal_name: string | null; vendor_status: string | null; match_method: string; printed_name: string | null; gstin: string | null }
  purchase_order: { status: string; po_id: string | null; suggested_po_id: string | null; candidate_po_ids: string[]; matching_mode: string; po_status: string | null }
  validation_results: RuleResult[]
  failed_rules: string[]
  not_evaluated_rules: string[]
  financial_comparison: {
    printed: Record<string, string | boolean | null>
    calculated: Record<string, string | null>
    authorised: Record<string, string | null>
    note: string
    lines: NormalizedLine[]
    tax_basis: { prices_include_gst: boolean; printed_combined_rate: string | null; components: { type: string | null; rate: string | null; amount: string | null }[]; unresolved: boolean }
  }
  duplicate: { classification: string; invoice_number_normalized: string | null; matches: DuplicateMatch[]; other_vendor_same_number: JsonObject[]; supersedes: string[]; evidence: string[] }
  cumulative_billing: {
    evaluated: boolean; po_id: string | null; partial_billing_allowed: boolean | null; is_partial: boolean | null
    amounts: Record<string, string | null>; lines: LineProjection[]; allocation: Allocation[]
    allocation_method: string | null; projected_po_status: string | null; metrics: Record<string, string | null>; evidence: string[]
  }
  extraction: JsonObject
  po_balance: { before: POBalanceState | null; proposed_after: POBalanceState | null; actual_after: POBalanceState | null }
  metrics: Record<string, string | null>
  explanation: string
  recommended_actions: string[]
  next_action: string
  policy: { version: string; sha256: string }
  processed_at: string
  persisted: boolean
  ledger_invoice_id: string | null
  notes: string[]
  review_id: string | null
}

export interface RunView {
  run_id: string
  document_id: string
  status: RunStatus
  policy_sha256: string
  policy_version: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string | null
  error_message: string | null
  error_code: string | null
  error_stage: string | null
  original_filename: string | null
  trigger: string | null
  current_stage: string | null
  decision_value: Decision | null
  primary_reason_code: string | null
  ledger_invoice_id: string | null
  duration_ms: number | null
  extraction_method: string | null
  retry_of: string | null
  original_run_id: string | null
  attempt_number: number | null
  review_id: string | null
  options: JsonObject | null
  stage_summary: StageSummary[]
  structured_extraction: StructuredExtraction | null
  vendor_verification: VendorVerification | null
  po_matching: POMatching | null
  outcome_type: 'BUSINESS_DECISION' | 'TECHNICAL_FAILURE' | 'INTERRUPTED' | 'ANALYSIS_ONLY' | 'IN_PROGRESS' | null
  decision: DecisionOutcome | null
}

// ------------------------------------------------------------------ ledger
export interface InvoiceRow {
  invoice_id: string
  origin: 'SEED_HISTORY' | 'RUNTIME'
  invoice_number_raw: string | null
  invoice_number_normalized: string | null
  vendor_id: string | null
  vendor_name: string | null
  po_id: string | null
  invoice_date: string | null
  received_at: string | null
  processed_at: string | null
  currency: string | null
  subtotal: string | null
  tax_amount: string | null
  total_amount: string | null
  status: 'APPROVED' | 'PAID' | 'HOLD' | 'REJECTED'
  consumes_po_balance: boolean
  decision_reason_code: string | null
  document_hash: string | null
  superseded_by: string | null
  decision: Decision | null
  run_id: string | null
  document_id: string | null
  vendor_name_raw: string | null
  reason_codes: string[]
  review_id: string | null
  review_status: string | null
  submission_type: 'SEED_HISTORY' | 'ORIGINAL' | 'CORRECTED_RESUBMISSION' | 'DUPLICATE_ATTEMPT' | 'SUSPECTED_DUPLICATE'
}

export interface InvoiceLine {
  invoice_line_id: string; po_line_id: string; description: string; billed_quantity: string
  unit_price: string; subtotal: string; tax_amount: string; total_amount: string
}

export interface InvoiceFull extends Omit<InvoiceRow, 'reason_codes' | 'review_id' | 'review_status' | 'submission_type'> {
  lines: InvoiceLine[]
  decision_id: number | null
  explanation: string | null
  reason_codes: string[]
  recommended_action: string | null
  review_id: string | null
  review_status: string | null
  run: RunSummary | null
}

export interface ValidationResultsOut {
  invoice_id: string; origin: string; decision: Decision | null; policy_version: string | null
  results: RuleResult[]; stage_checks: JsonObject[]; note: string | null
}

export interface AuditEntry {
  id: number; entity_type: string; entity_id: string; action: string; actor: string
  run_id: string | null; details: JsonObject | null; created_at: string
}

// ------------------------------------------------------------------ reviews
export interface ReviewSummary {
  review_id: string
  status: 'OPEN' | 'AWAITING_CORRECTION' | 'RESOLVED' | 'SUPERSEDED'
  category: string
  primary_reason_code: string
  reason_codes: string[]
  invoice_id: string | null
  run_id: string | null
  document_id: string | null
  vendor_id: string | null
  vendor_name: string | null
  invoice_number: string | null
  po_id: string | null
  suggested_po_id: string | null
  candidate_po_ids: string[]
  grand_total: string | null
  currency: string | null
  recommended_action: string | null
  resolution: string | null
  resolution_notes: string | null
  superseded_by: string | null
  created_at: string
  updated_at: string
  resolved_at: string | null
}

export interface ReviewActionEntry {
  id: number; action: string; actor: string; notes: string | null; details: JsonObject | null
  run_id: string | null; created_at: string
}

export interface ReviewDetail extends ReviewSummary {
  actions: ReviewActionEntry[]
  runs: RunSummary[]
  decision: DecisionOutcome | null
  allowed_actions: string[]
}

export interface ReviewActionResult { review: ReviewSummary; run_id: string | null; message: string }

// ------------------------------------------------------------------ procurement
export interface VendorBank { bank_name: string; account_number_masked: string; ifsc: string; account_holder: string; last_verified_at: string }

export interface Vendor {
  vendor_id: string; legal_name: string; aliases: string[]; gstin: string; pan: string; state_code: string
  state: string; city: string; address_lines: string[]; vendor_status: 'ACTIVE' | 'BLOCKED'; is_approved: boolean
  status_reason: string; payment_terms_days: number; currency: string; approved_date: string; email: string
  bank: VendorBank; po_count: number | null; invoice_count: number | null
}

export interface POSummary {
  po_id: string; vendor_id: string; vendor_name: string; po_date: string; po_status: string; status_reason: string
  currency: string; description: string; department: string; cost_center: string; requester: string
  partial_billing_allowed: boolean; authorized_subtotal: string; authorized_tax: string; authorized_total: string
  committed_amount: string; remaining_authorization: string; available_balance: string; invoice_count: number | null
}

export interface POLine {
  po_line_id: string; line_no: number; item_code: string; description: string; hsn_sac: string; unit_of_measure: string
  ordered_quantity: string; committed_quantity: string; remaining_quantity: string; unit_price: string; tax_rate: string
  tax_inclusive: boolean; line_subtotal: string; line_tax_amount: string; line_total: string; committed_amount: string
}

export interface PODetail extends POSummary {
  vendor: { vendor_id: string; legal_name: string; vendor_status: string }
  lines: POLine[]
  invoice_ids: string[]
}

// ------------------------------------------------------------------ dashboard / system
export interface Metric<T = number | string | null> { value: T; numerator: number | string | null; denominator: number | string | null; definition: string }

export interface DashboardSummary {
  generated_at: string
  processing_submissions: Metric<number>
  runs_by_status: Record<string, number>
  runs_by_trigger: Record<string, number>
  retries: Metric<number>
  technical_failures: Metric<number>
  interrupted_runs: Metric<number>
  documents_uploaded: Metric<number>
  decisions_recorded: Metric<number>
  decisions_by_type: Record<Decision, number>
  unique_financial_invoices: Metric<number>
  runtime_ledger_rows: Metric<number>
  seed_history_invoices: Metric<number>
  auto_approval_rate_percent: Metric<number | null>
  pending_reviews: Metric<number>
  average_processing_duration_ms: Metric<number | null>
  approved_value_inr: Metric<string>
  approved_value_ex_gst_inr: Metric<string>
  value_awaiting_review_inr: Metric<string>
  duplicate_detections: Metric<number>
}

export interface ActivityPoint {
  date: string; runs_created: number; runs_completed: number; runs_failed: number; runs_interrupted: number
  APPROVE: number; APPROVE_WITH_NOTE: number; HOLD: number; REJECT: number
}

export interface Activity { days: number; from: string; to: string; timezone: string; series: ActivityPoint[]; definition: string }

export interface DecisionDistribution {
  total: number
  by_decision: Partial<Record<Decision, number>>
  by_primary_reason: Record<string, number>
  by_source: Record<string, number>
  value_by_decision_inr: Record<string, { count: number; total_inr: string; without_total: number }>
  definition: string
}

export interface Exceptions {
  decisions_considered: number
  by_reason_code: Record<string, number>
  by_category: Record<string, number>
  open_reviews_by_category: Record<string, number>
  definition: string
}

export interface Health {
  status: 'ok' | 'degraded'; app: string; version: string; environment: string; demo_mode: boolean
  database: JsonObject; policy: { version: string; sha256: string }
}

export interface SystemStatus {
  app: string; version: string; environment: string; started_at: string; uptime_seconds: number
  policy: { version: string; sha256: string }
  extraction: { configured_provider?: string; active_provider: string; active_model: string | null; is_ai: boolean; warnings: string[]; [k: string]: Json | undefined }
  ocr: { enabled: boolean; available: boolean; version: string | null }
  executor: { max_workers: number; running: number; queued: number; accepting: boolean }
  runs_by_status: Record<string, number>
  recovered_at_startup: { count: number; run_ids: string[]; note: string }
  authentication: string
  limits: { max_upload_mb: number; max_pdf_pages: number; accepted_types: string[] }
  demo_mode: boolean
  database: { connected: boolean }
  storage: { available: boolean; free_bytes?: number; documents_dir_exists?: boolean }
  demo_reset: { available_via_api: boolean; instructions: string }
}

export interface PolicyResponse { policy_version: string; policy_sha256: string; source: string; loaded_at: string; policy: JsonObject }

export interface Sample {
  sample_id: string; filename: string; label: string; vendor_hint: string; group: string
  size_bytes: number; page_count: number | null; text_layer: boolean | null
}

export interface EvaluationReport { path: string; generated_at: string; data: JsonObject; error?: string }
export interface EvaluationResponse { available: boolean; reports: Partial<Record<'decisions' | 'extraction' | 'document_extraction' | 'generalization', EvaluationReport>>; note: string }

// ------------------------------------------------------------------ e-mail intake
export interface EmailIntakeResult {
  message_key: string; message_id: string | null; sender: string | null; subject: string | null; sent_at: string | null
  channel: string; status: 'PROCESSED' | 'NO_PDF_ATTACHMENTS' | 'PARTIAL'
  attachments: { filename: string; size_bytes: number; status: 'QUEUED' | 'ALREADY_SUBMITTED' | 'REJECTED'; run_id: string | null; error: string | null }[]
  ignored: string[]; note: string
}
export interface EmailIntakeStatus {
  inbox_watch: { enabled: boolean; path: string; processed: number; failed: number; last_scan_at: string | null }
  imap: { configured: boolean; host: string | null; user: string | null; folder: string; processed: number; last_poll_at: string | null; last_error: string | null }
}
export interface EmailIntakeEvent { id: number; message_key: string; action: string; channel: string; details: JsonObject | null; received_at: string }
