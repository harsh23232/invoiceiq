// Centralised, typed client for the InvoiceIQ API. The backend is the only source of truth: nothing here
// computes decisions or substitutes data when a request fails.
import type {
  Activity, AuditEntry, DashboardSummary, DecisionDistribution, EvaluationResponse, EventPage, Exceptions, Health,
  InvoiceFull, InvoiceRow, Page, PODetail, PolicyResponse, POSummary, ProcessAccepted, ReviewActionResult,
  ReviewDetail, ReviewSummary, RunSummary, EmailIntakeEvent, EmailIntakeResult, EmailIntakeStatus, RunView, Sample, StageSummary, SystemStatus, ValidationResultsOut, Vendor,
} from './types'

export const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '')

export class ApiError extends Error {
  status: number
  code: string
  details: unknown
  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message)
    this.status = status
    this.code = code
    this.details = details
  }
  get isNetwork() { return this.status === 0 }
  get isNotFound() { return this.status === 404 }
}

type Params = Record<string, string | number | boolean | null | undefined>

export function qs(params?: Params): string {
  if (!params) return ''
  const u = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') u.set(k, String(v))
  const s = u.toString()
  return s ? `?${s}` : ''
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(`${API_BASE}${path}`, { ...init, headers: { Accept: 'application/json', ...(init?.headers ?? {}) } })
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err
    throw new ApiError(0, 'NETWORK_ERROR', 'Cannot reach the InvoiceIQ API. Check that the backend is running.')
  }
  if (!res.ok) {
    let code = `HTTP_${res.status}`
    let message = res.statusText || 'Request failed'
    let details: unknown
    try {
      const body = await res.json()
      if (body?.error) ({ code, message, details } = body.error)
    } catch { /* non-JSON error body */ }
    throw new ApiError(res.status, code, message, details)
  }
  return (await res.json()) as T
}

const get = <T,>(path: string, params?: Params, signal?: AbortSignal) => request<T>(`${path}${qs(params)}`, { signal })
const postJson = <T,>(path: string, body: unknown, headers?: Record<string, string>) =>
  request<T>(path, { method: 'POST', body: JSON.stringify(body), headers: { 'Content-Type': 'application/json', ...headers } })

export const api = {
  health: (signal?: AbortSignal) => get<Health>('/api/health', undefined, signal),
  systemStatus: () => get<SystemStatus>('/api/system/status'),
  policy: () => get<PolicyResponse>('/api/policy'),
  providerHealth: () => get<{ active_provider: string; active_model: string | null; is_ai: boolean; warnings: string[] }>('/api/extraction/provider-health'),

  // dashboard
  dashboardSummary: () => get<DashboardSummary>('/api/dashboard/summary'),
  activity: (days: number) => get<Activity>('/api/dashboard/activity', { days }),
  distribution: () => get<DecisionDistribution>('/api/dashboard/decision-distribution'),
  exceptions: () => get<Exceptions>('/api/dashboard/exceptions'),
  recentRuns: (limit = 8) => get<RunSummary[]>('/api/dashboard/recent-runs', { limit }),

  // processing
  samples: () => get<Sample[]>('/api/samples'),
  processUpload: (file: File, idempotencyKey: string, reviewId?: string) => {
    const fd = new FormData()
    fd.append('file', file, file.name)
    if (reviewId) fd.append('review_id', reviewId)
    return request<ProcessAccepted>('/api/invoices/process', { method: 'POST', body: fd, headers: { 'Idempotency-Key': idempotencyKey } })
  },
  processSample: (sampleId: string, idempotencyKey: string) =>
    postJson<ProcessAccepted>('/api/samples/process', { sample_id: sampleId }, { 'Idempotency-Key': idempotencyKey }),
  runs: (params: Params, signal?: AbortSignal) => get<Page<RunSummary>>('/api/runs', params, signal),
  run: (id: string) => get<RunView>(`/api/runs/${encodeURIComponent(id)}`),
  runEvents: (id: string, after: number) => get<EventPage>(`/api/runs/${encodeURIComponent(id)}/events`, { after }),
  runStages: (id: string) => get<StageSummary[]>(`/api/runs/${encodeURIComponent(id)}/stages`),
  retryRun: (id: string, idempotencyKey: string) =>
    request<ProcessAccepted>(`/api/runs/${encodeURIComponent(id)}/retry`, { method: 'POST', headers: { 'Idempotency-Key': idempotencyKey } }),

  // ledger
  invoices: (params: Params, signal?: AbortSignal) => get<Page<InvoiceRow>>('/api/invoices', params, signal),
  invoice: (id: string) => get<InvoiceFull>(`/api/invoices/${encodeURIComponent(id)}`),
  invoiceValidation: (id: string) => get<ValidationResultsOut>(`/api/invoices/${encodeURIComponent(id)}/validation-results`),
  invoiceAudit: (id: string) => get<AuditEntry[]>(`/api/invoices/${encodeURIComponent(id)}/audit`),
  audit: (params: Params, signal?: AbortSignal) => get<Page<AuditEntry>>('/api/audit', params, signal),

  // reviews
  reviews: (params: Params, signal?: AbortSignal) => get<Page<ReviewSummary>>('/api/reviews', params, signal),
  review: (id: string) => get<ReviewDetail>(`/api/reviews/${encodeURIComponent(id)}`),
  resolveReview: (id: string, body: Record<string, unknown>) =>
    postJson<ReviewActionResult>(`/api/reviews/${encodeURIComponent(id)}/resolve`, body),
  revalidateReview: (id: string, body: Record<string, unknown>) =>
    postJson<ReviewActionResult>(`/api/reviews/${encodeURIComponent(id)}/revalidate`, body),

  // procurement
  vendors: (params: Params, signal?: AbortSignal) => get<Page<Vendor>>('/api/vendors', params, signal),
  vendor: (id: string) => get<Vendor>(`/api/vendors/${encodeURIComponent(id)}`),
  purchaseOrders: (params: Params, signal?: AbortSignal) => get<Page<POSummary>>('/api/purchase-orders', params, signal),
  purchaseOrder: (id: string) => get<PODetail>(`/api/purchase-orders/${encodeURIComponent(id)}`),

  evaluation: () => get<EvaluationResponse>('/api/evaluation'),

  // e-mail intake
  intakeEmail: (file: File) => {
    const fd = new FormData()
    fd.append('file', file, file.name)
    return request<EmailIntakeResult>('/api/intake/email', { method: 'POST', body: fd })
  },
  intakeStatus: () => get<EmailIntakeStatus>('/api/intake/email/status'),
  intakeRecent: () => get<EmailIntakeEvent[]>('/api/intake/email/recent', { limit: 10 }),
}

export const urls = {
  documentFile: (documentId: string) => `${API_BASE}/api/documents/${encodeURIComponent(documentId)}/file`,
  sampleFile: (sampleId: string) => `${API_BASE}/api/samples/file${qs({ sample_id: sampleId })}`,
  runStream: (runId: string) => `${API_BASE}/api/runs/${encodeURIComponent(runId)}/events?stream=true`,
}

/** Fetch every page of a paginated endpoint (bounded) - used for CSV exports of the current filter. */
export async function fetchAll<T>(fetchPage: (params: Params) => Promise<Page<T>>, params: Params, max = 5000): Promise<T[]> {
  const out: T[] = []
  for (let offset = 0; offset < max; offset += 500) {
    const page = await fetchPage({ ...params, limit: 500, offset })
    out.push(...page.items)
    if (out.length >= page.total || page.items.length === 0) break
  }
  return out
}

export function newIdempotencyKey(): string {
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID() : `k-${Date.now()}-${Math.random()}`
}
