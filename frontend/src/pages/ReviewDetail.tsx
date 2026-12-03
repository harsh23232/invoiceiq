import { useQuery } from '@tanstack/react-query'
import { Ban, CheckSquare, FileUp, MessageSquarePlus, PhoneCall, RefreshCw, Send, ShieldCheck } from 'lucide-react'
import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Callout, DecisionBadge, EmptyState, ErrorState, LoadingBlock, Money, PageHeader, ReasonCode, ReviewStatusBadge,
  RunStatusBadge } from '@/components/common'
import { FinancialComparison } from '@/components/domain/Financials'
import { POEvidence } from '@/components/domain/Evidence'
import { ReviewActionDialog, type ReviewAction } from '@/components/domain/ReviewActionDialog'
import { ValidationResults } from '@/components/domain/ValidationResults'
import { PdfViewer } from '@/components/pdf/PdfViewer'
import { Badge, Button, Card, CardBody, CardHeader, Dl } from '@/components/ui/primitives'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/overlay'
import { api, ApiError, urls } from '@/lib/api'
import { formatDate, formatDateTime, formatMoney, humanize, shortId, timeAgo } from '@/lib/format'
import { CATEGORY_LABELS, TRIGGER_LABELS } from '@/lib/labels'

const ACTIONS: { action: ReviewAction; label: string; icon: typeof Send; allowedKey: string }[] = [
  { action: 'CONFIRM_PO', label: 'Confirm PO', icon: CheckSquare, allowedKey: 'CONFIRM_PO' },
  { action: 'CORRECTED_INVOICE', label: 'Upload corrected invoice', icon: FileUp, allowedKey: 'CORRECTED_INVOICE' },
  { action: 'REQUEST_CORRECTION', label: 'Request correction', icon: Send, allowedKey: 'REQUEST_CORRECTION' },
  { action: 'EXTERNAL_VERIFICATION', label: 'Record call-back', icon: PhoneCall, allowedKey: 'EXTERNAL_VERIFICATION' },
  { action: 'REVALIDATE', label: 'Revalidate', icon: RefreshCw, allowedKey: 'REVALIDATE' },
  { action: 'NOTE', label: 'Add note', icon: MessageSquarePlus, allowedKey: 'NOTE' },
  { action: 'REJECT', label: 'Reject', icon: Ban, allowedKey: 'REJECT' },
]

export default function ReviewDetail() {
  const { reviewId = '' } = useParams()
  const review = useQuery({ queryKey: ['review', reviewId], queryFn: () => api.review(reviewId),
    refetchInterval: (q) => (q.state.data?.runs.some((r) => r.status === 'RUNNING' || r.status === 'QUEUED') ? 2000 : false) })
  const runId = review.data?.run_id
  const run = useQuery({ queryKey: ['run', runId], queryFn: () => api.run(runId!), enabled: Boolean(runId) })
  const poId = review.data?.po_id ?? review.data?.suggested_po_id
  const history = useQuery({ queryKey: ['invoices', 'po-history', poId], queryFn: () => api.invoices({ po_id: poId!, limit: 50, sort: 'invoice_date', order: 'desc' }), enabled: Boolean(poId) })
  const [action, setAction] = useState<ReviewAction | null>(null)

  if (review.isError) return <Card><ErrorState error={review.error} onRetry={() => review.refetch()}
    title={review.error instanceof ApiError && review.error.isNotFound ? 'Review not found' : undefined} /></Card>
  if (!review.data) return <LoadingBlock rows={10} />
  const rv = review.data
  const d = rv.decision
  const active = rv.status === 'OPEN' || rv.status === 'AWAITING_CORRECTION'
  const busy = rv.runs.some((r) => r.status === 'RUNNING' || r.status === 'QUEUED')

  return (
    <div>
      <PageHeader
        title={<span className="flex flex-wrap items-center gap-2">Review · {rv.invoice_number ?? 'invoice without number'} <ReviewStatusBadge status={rv.status} /></span>}
        description={<>{rv.vendor_name ?? 'Unknown vendor'} · <Money value={rv.grand_total} currency={rv.currency} /> · {CATEGORY_LABELS[rv.category] ?? rv.category} · opened {timeAgo(rv.created_at)}</>}
        meta={<>{rv.reason_codes.map((c) => <ReasonCode key={c} code={c} />)}</>}
        actions={rv.invoice_id && <Link to={`/invoices/${rv.invoice_id}`} className="text-sm font-medium text-brand-600 hover:underline">Open invoice record</Link>} />

      <div className="grid gap-4 xl:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <div className="min-w-0 space-y-4">
          {rv.document_id ? <PdfViewer file={urls.documentFile(rv.document_id)} openUrl={urls.documentFile(rv.document_id)} height="h-[600px]" />
            : <Card><EmptyState title="No source document" description="This review came from structured input." /></Card>}
        </div>

        <div className="min-w-0 space-y-4">
          <Card>
            <CardHeader title="Reviewer actions" icon={<ShieldCheck className="h-4 w-4 text-brand-600" />}
              description={active ? 'Every action is recorded in the review history and the audit trail. There is no approve-anyway action.' : `This review is ${humanize(rv.status).toLowerCase()}; only notes can be added.`} />
            <CardBody className="space-y-3">
              {rv.recommended_action && <Callout tone="hold" title="Suggested resolution">{rv.recommended_action}</Callout>}
              {busy && <Callout tone="info" title="A run for this review is in progress">Actions that start a run are disabled until it finishes.</Callout>}
              <div className="flex flex-wrap gap-2">
                {ACTIONS.filter((a) => rv.allowed_actions.includes(a.allowedKey)).map((a) => (
                  <Button key={a.action} size="sm" variant={a.action === 'REJECT' ? 'danger' : a.action === 'CONFIRM_PO' || a.action === 'CORRECTED_INVOICE' ? 'primary' : 'secondary'}
                    disabled={busy && ['CONFIRM_PO', 'REVALIDATE', 'CORRECTED_INVOICE', 'REJECT'].includes(a.action)}
                    onClick={() => setAction(a.action)} icon={<a.icon className="h-3.5 w-3.5" />}>{a.label}</Button>
                ))}
              </div>
              {rv.reason_codes.includes('DUPLICATE_INVOICE') && <p className="text-xs text-muted">Confirmed duplicates cannot be made payable from here; only a fresh run that passes every rule can approve.</p>}
            </CardBody>
          </Card>

          <Card>
            <Tabs defaultValue="evidence">
              <div className="px-3 pt-2"><TabsList>
                <TabsTrigger value="evidence">Failed checks</TabsTrigger>
                <TabsTrigger value="po">PO candidates</TabsTrigger>
                {d && <TabsTrigger value="financial">Financials</TabsTrigger>}
                <TabsTrigger value="history" count={history.data?.total}>Procurement history</TabsTrigger>
                <TabsTrigger value="activity" count={rv.actions.length}>Activity</TabsTrigger>
              </TabsList></div>
              <CardBody>
                <TabsContent value="evidence">{d ? <ValidationResults rules={d.validation_results} /> : <EmptyState title="No decision payload" />}</TabsContent>
                <TabsContent value="po">{run.isLoading ? <LoadingBlock /> : <POEvidence m={run.data?.po_matching ?? null} d={d} />}</TabsContent>
                {d && <TabsContent value="financial"><FinancialComparison d={d} /></TabsContent>}
                <TabsContent value="history">
                  {!poId ? <EmptyState title="No PO linked" description="History appears once a PO is matched or suggested." /> : history.isLoading ? <LoadingBlock /> : (
                    <ul className="divide-y divide-line rounded-md border border-line">
                      {(history.data?.items ?? []).map((h) => (
                        <li key={h.invoice_id} className="flex flex-wrap items-center gap-3 px-3 py-2 text-[13px]">
                          <Link to={`/invoices/${h.invoice_id}`} className="font-medium text-brand-600 hover:underline">{h.invoice_number_raw ?? h.invoice_id}</Link>
                          <span className="text-muted">{formatDate(h.invoice_date)}</span>
                          <span className="num ml-auto">{formatMoney(h.total_amount)}</span>
                          {h.decision ? <DecisionBadge decision={h.decision} /> : <Badge tone="neutral">{h.status}</Badge>}
                          <span className="text-xs text-muted">{h.consumes_po_balance ? 'consumes PO' : 'no consumption'}</span>
                        </li>))}
                    </ul>
                  )}
                </TabsContent>
                <TabsContent value="activity">
                  <ol className="space-y-2">
                    {rv.actions.map((a) => (
                      <li key={a.id} className="rounded-md border border-line px-3 py-2 text-[13px]">
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge tone={a.action === 'REJECT' ? 'reject' : a.action === 'RUN_DECIDED' ? 'approve' : 'info'}>{humanize(a.action)}</Badge>
                          <span className="text-xs text-muted">{formatDateTime(a.created_at)} · {a.actor}</span>
                          {a.run_id && <Link to={`/runs/${a.run_id}`} className="ml-auto text-xs text-brand-600 hover:underline">run {shortId(a.run_id)}</Link>}
                        </div>
                        {a.notes && <p className="mt-1">{a.notes}</p>}
                        {a.details && <p className="mt-1 break-words text-xs text-muted">{Object.entries(a.details).map(([k, v]) => `${humanize(k)}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`).join(' · ')}</p>}
                      </li>))}
                  </ol>
                  {rv.runs.length > 0 && (
                    <div className="mt-4">
                      <p className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted">Linked runs</p>
                      <ul className="space-y-1">{rv.runs.map((r) => (
                        <li key={r.run_id} className="flex flex-wrap items-center gap-2 text-[13px]">
                          <Link to={`/runs/${r.run_id}`} className="font-mono text-xs text-brand-600 hover:underline">{shortId(r.run_id)}</Link>
                          <span className="text-muted">{TRIGGER_LABELS[r.trigger ?? ''] ?? r.trigger}</span>
                          <RunStatusBadge status={r.status} />{r.decision && <DecisionBadge decision={r.decision} />}
                          <span className="text-xs text-muted">{formatDateTime(r.created_at)}</span>
                        </li>))}</ul>
                    </div>
                  )}
                </TabsContent>
              </CardBody>
            </Tabs>
          </Card>
          <Card><CardBody><Dl cols={3} items={[
            ['Review id', rv.review_id], ['Resolution', rv.resolution ? humanize(rv.resolution) : '—'], ['Resolved', formatDateTime(rv.resolved_at)],
            ['Superseded by', rv.superseded_by ? <Link className="text-brand-600 hover:underline" to={`/reviews/${rv.superseded_by}`}>{rv.superseded_by}</Link> : '—'],
            ['Matched PO', rv.po_id ?? '—'], ['Resolution notes', rv.resolution_notes ?? '—'],
          ]} /></CardBody></Card>
        </div>
      </div>
      {action && <ReviewActionDialog key={action} action={action} review={rv} open onOpenChange={(v) => !v && setAction(null)} />}
    </div>
  )
}
