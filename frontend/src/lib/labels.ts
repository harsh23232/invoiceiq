// Display vocabulary. Labels only - every value shown comes from the backend.
import type { Decision, RuleStatus, RunStatus, StageViewStatus } from './types'

export type Tone = 'approve' | 'note' | 'hold' | 'reject' | 'neutral' | 'info' | 'running'

export const DECISION_META: Record<Decision, { label: string; short: string; tone: Tone; description: string }> = {
  APPROVE: { label: 'Approved', short: 'Approved', tone: 'approve', description: 'All checks passed; eligible for the payment workflow.' },
  APPROVE_WITH_NOTE: { label: 'Approved with note', short: 'Approved (note)', tone: 'note', description: 'Approved; a note for AP or the budget owner is attached.' },
  HOLD: { label: 'Held for review', short: 'On hold', tone: 'hold', description: 'A finding needs a person to resolve it before payment.' },
  REJECT: { label: 'Rejected', short: 'Rejected', tone: 'reject', description: 'Policy forbids payment of this invoice.' },
}

export const RUN_STATUS_META: Record<RunStatus, { label: string; tone: Tone }> = {
  QUEUED: { label: 'Queued', tone: 'neutral' },
  RUNNING: { label: 'Running', tone: 'running' },
  COMPLETED: { label: 'Completed', tone: 'approve' },
  FAILED: { label: 'Technical failure', tone: 'reject' },
  INTERRUPTED: { label: 'Interrupted', tone: 'hold' },
}

export const RULE_STATUS_META: Record<RuleStatus, { label: string; tone: Tone }> = {
  PASS: { label: 'Passed', tone: 'approve' },
  WARNING: { label: 'Passed with note', tone: 'note' },
  FAIL: { label: 'Failed', tone: 'reject' },
  NOT_EVALUATED: { label: 'Not evaluated', tone: 'neutral' },
  NOT_APPLICABLE: { label: 'Not applicable', tone: 'neutral' },
}

export const STAGE_STATUS_META: Record<StageViewStatus, { label: string; tone: Tone }> = {
  PENDING: { label: 'Pending', tone: 'neutral' },
  RUNNING: { label: 'Running', tone: 'running' },
  COMPLETED: { label: 'Completed', tone: 'approve' },
  COMPLETED_WITH_WARNINGS: { label: 'Completed with findings', tone: 'hold' },
  FAILED: { label: 'Failed', tone: 'reject' },
  SKIPPED: { label: 'Skipped', tone: 'neutral' },
  INTERRUPTED: { label: 'Interrupted', tone: 'hold' },
}

export const CATEGORY_LABELS: Record<string, string> = {
  DATA_QUALITY: 'Missing or uncertain data',
  VENDOR: 'Vendor identity',
  BANK_DETAILS: 'Bank detail mismatch',
  PURCHASE_ORDER: 'PO issues and ambiguity',
  PRICE_VARIANCE: 'Price discrepancies',
  PO_AUTHORISATION: 'Cumulative overbilling',
  ARITHMETIC_TAX: 'Arithmetic and tax',
  DUPLICATE: 'Duplicates',
  APPROVAL_LIMIT: 'Approval limits',
  INCOMPLETE_VALIDATION: 'Incomplete validation',
  OTHER: 'Other',
}

export const REVIEW_STATUS_META: Record<string, { label: string; tone: Tone }> = {
  OPEN: { label: 'Open', tone: 'hold' },
  AWAITING_CORRECTION: { label: 'Awaiting correction', tone: 'info' },
  RESOLVED: { label: 'Resolved', tone: 'approve' },
  SUPERSEDED: { label: 'Superseded', tone: 'neutral' },
}

export const SUBMISSION_LABELS: Record<string, { label: string; tone: Tone }> = {
  SEED_HISTORY: { label: 'Historical', tone: 'neutral' },
  ORIGINAL: { label: 'Original', tone: 'info' },
  CORRECTED_RESUBMISSION: { label: 'Corrected resubmission', tone: 'note' },
  DUPLICATE_ATTEMPT: { label: 'Duplicate attempt', tone: 'reject' },
  SUSPECTED_DUPLICATE: { label: 'Suspected duplicate', tone: 'hold' },
}

export const LEDGER_STATUS_TONE: Record<string, Tone> = { APPROVED: 'approve', PAID: 'approve', HOLD: 'hold', REJECTED: 'reject' }

export const MATCH_METHOD_LABELS: Record<string, string> = {
  GSTIN_AND_NAME: 'GSTIN and legal name both match',
  GSTIN_AND_ALIAS: 'GSTIN and a registered alias match',
  GSTIN_EXACT: 'GSTIN matches (name only resembles)',
  NAME_EXACT: 'Legal name matches (no GSTIN)',
  ALIAS_EXACT: 'Registered alias matches (no GSTIN)',
  PROVIDED_VENDOR_ID: 'Vendor id supplied',
  NONE: 'No master vendor matched',
}

export const MATCHING_MODE_LABELS: Record<string, string> = {
  LINE_LEVEL: 'Line by line',
  BUNDLED_SCOPE: 'Bundled scope (header level)',
  HEADER_LEVEL: 'Header only (no lines extracted)',
  UNRESOLVED: 'Not matched',
}

export const TRIGGER_LABELS: Record<string, string> = {
  UPLOAD: 'Upload', RETRY: 'Technical retry', REVALIDATION: 'Revalidation', CORRECTED_INVOICE: 'Corrected invoice',
  API: 'API', LEGACY: 'Legacy', EMAIL: 'E-mail',
}

export const PROVIDER_LABELS: Record<string, string> = {
  rules: 'Deterministic rules extractor (no AI key configured)',
  gemini: 'Google Gemini',
  openai: 'OpenAI',
}

/** "PDF_TEXT+rules" -> "Digital text · Rules" */
export function extractionMethodLabel(m: string | null | undefined): string {
  if (!m) return '—'
  const [text, provider] = m.split('+')
  const t = text === 'PDF_TEXT' ? 'Digital text' : text === 'OCR' ? 'OCR' : text === 'MIXED' ? 'Digital + OCR' : text
  const p = provider === 'rules' ? 'Rules' : provider === 'gemini' ? 'Gemini' : provider === 'openai' ? 'OpenAI' : provider
  return p ? `${t} · ${p}` : t
}
