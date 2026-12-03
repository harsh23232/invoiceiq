import { useQuery } from '@tanstack/react-query'
import { Activity, ClipboardList, Download, GripVertical, ShoppingCart } from 'lucide-react'
import { useCallback, useRef, useState, type PointerEvent as RPointerEvent } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { Callout, DecisionBadge, EmptyState, ErrorState, LoadingBlock, Money, PageHeader, ReasonCode, ReviewStatusBadge } from '@/components/common'
import { AuditTimeline } from '@/components/domain/AuditTimeline'
import { DecisionSummary } from '@/components/domain/DecisionSummary'
import { DuplicateEvidence, ExtractionEvidence, POEvidence, VendorEvidence } from '@/components/domain/Evidence'
import { FinancialComparison, LineItemComparison } from '@/components/domain/Financials'
import { ValidationResults } from '@/components/domain/ValidationResults'
import { PdfViewer } from '@/components/pdf/PdfViewer'
import { Badge, Button, Card, CardBody, Dl, Mono } from '@/components/ui/primitives'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/overlay'
import { api, ApiError, urls } from '@/lib/api'
import { cn, formatDate, formatDateTime, formatMoney, formatQty, humanize } from '@/lib/format'
import { LEDGER_STATUS_TONE, SUBMISSION_LABELS, extractionMethodLabel } from '@/lib/labels'

function useSplit(initial = 46) {
  const [pct, setPct] = useState(initial)
  const ref = useRef<HTMLDivElement>(null)
  const onDown = useCallback((e: RPointerEvent<HTMLDivElement>) => {
    const box = ref.current?.getBoundingClientRect()
    if (!box) return
    e.currentTarget.setPointerCapture(e.pointerId)
    const move = (ev: PointerEvent) => setPct(Math.min(70, Math.max(28, ((ev.clientX - box.left) / box.width) * 100)))
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }, [])
  return { pct, setPct, ref, onDown }
}

export default function InvoiceDetail() {
  const { invoiceId = '' } = useParams()
  const navigate = useNavigate()
  const inv = useQuery({ queryKey: ['invoice', invoiceId], queryFn: () => api.invoice(invoiceId) })
  const runId = inv.data?.run_id
  const run = useQuery({ queryKey: ['run', runId], queryFn: () => api.run(runId!), enabled: Boolean(runId) })
  const audit = useQuery({ queryKey: ['invoice', invoiceId, 'audit'], queryFn: () => api.invoiceAudit(invoiceId) })
  const [page, setPage] = useState<number | null>(null)
  const [tab, setTab] = useState('overview')
  const split = useSplit()

  if (inv.isError) return <Card><ErrorState error={inv.error} onRetry={() => inv.refetch()}
    title={inv.error instanceof ApiError && inv.error.isNotFound ? 'Invoice not found' : undefined} /></Card>
  if (!inv.data) return <LoadingBlock rows={10} />
  const i = inv.data
  const r = run.data
  const d = r?.decision ?? null
  const seed = i.origin === 'SEED_HISTORY'
  const showPage = (p: number) => { setPage(p) }

  const right = (
    <Card className="min-w-0">
      <Tabs value={tab} onValueChange={setTab}>
        <div className="px-3 pt-2"><TabsList>
          <TabsTrigger value="overview">Overview</TabsTrigger>
          {!seed && <TabsTrigger value="extracted">Extracted fields</TabsTrigger>}
          {!seed && <TabsTrigger value="vendor">Vendor</TabsTrigger>}
          {!seed && <TabsTrigger value="po">PO matching</TabsTrigger>}
          <TabsTrigger value="lines">Line items</TabsTrigger>
          {d && <TabsTrigger value="financial">Financials</TabsTrigger>}
          {d && <TabsTrigger value="rules" count={d.failed_rules.length || undefined}>Validation</TabsTrigger>}
          <TabsTrigger value="decision">Decision & audit</TabsTrigger>
        </TabsList></div>
        <CardBody>
          <TabsContent value="overview">
            <div className="space-y-4">
              <Dl cols={2} items={[
                ['Invoice number', i.invoice_number_raw ?? <span className="text-hold">Not printed</span>],
                ['Invoice date', formatDate(i.invoice_date)],
                ['Vendor', i.vendor_id ? <Link className="text-brand-600 hover:underline" to={`/vendors/${i.vendor_id}`}>{i.vendor_name} ({i.vendor_id})</Link> : <>{i.vendor_name_raw ?? '—'} <Badge tone="reject">not in vendor master</Badge></>],
                ['Purchase order', i.po_id ? <Link className="text-brand-600 hover:underline" to={`/purchase-orders/${i.po_id}`}>{i.po_id}</Link> : d?.purchase_order.suggested_po_id ? `Suggested ${d.purchase_order.suggested_po_id} (unconfirmed)` : '—'],
                ['Currency', i.currency ?? '—'],
                ['Grand total (printed)', <Money value={i.total_amount} currency={i.currency} className="font-semibold" />],
                ['Subtotal ex-GST', <Money value={i.subtotal} currency={i.currency} />],
                ['GST', <Money value={i.tax_amount} currency={i.currency} />],
                ['Ledger status', <span className="flex items-center gap-2"><Badge tone={LEDGER_STATUS_TONE[i.status] ?? 'neutral'}>{i.status}</Badge>
                  <span className="text-xs text-muted">{i.consumes_po_balance ? 'consumes PO authorisation' : 'does not consume PO authorisation'}</span></span>],
                ['Processed', seed ? 'Imported dataset history' : formatDateTime(i.processed_at)],
                ['Extraction method', extractionMethodLabel(r?.extraction_method)],
                ['Run', i.run_id ? <Link className="text-brand-600 hover:underline" to={`/runs/${i.run_id}`}><Mono>{i.run_id.slice(0, 8)}</Mono> · timeline</Link> : '—'],
              ]} />
              {i.superseded_by && <Callout tone="neutral" title="Superseded">This record was replaced by <Link className="text-brand-600 hover:underline" to={`/invoices/${i.superseded_by}`}>{i.superseded_by}</Link> (a later resubmission). It is kept unchanged for audit.</Callout>}
              {i.review_id && <Callout tone="hold" title={<span className="flex items-center gap-2">Manual review <ReviewStatusBadge status={i.review_status ?? 'OPEN'} /></span>}>
                <Link className="text-brand-600 hover:underline" to={`/reviews/${i.review_id}`}>Open review {i.review_id}</Link></Callout>}
              {seed && <Callout tone="info" title="Historical invoice">Imported with the dataset; it was not processed by this system, so no document or rule evidence exists. It counts towards PO balances when APPROVED or PAID.</Callout>}
              {d && <div className="flex flex-wrap items-center gap-2"><span className="text-xs text-muted">Reason codes:</span>{d.reason_codes.map((c) => <ReasonCode key={c} code={c} />)}</div>}
            </div>
          </TabsContent>
          {!seed && <TabsContent value="extracted">{run.isLoading ? <LoadingBlock /> : <ExtractionEvidence se={r?.structured_extraction ?? null} onShowPage={showPage} />}</TabsContent>}
          {!seed && <TabsContent value="vendor"><VendorEvidence v={r?.vendor_verification ?? null} /></TabsContent>}
          {!seed && <TabsContent value="po"><POEvidence m={r?.po_matching ?? null} d={d} /></TabsContent>}
          <TabsContent value="lines">
            {d ? <LineItemComparison d={d} matching={r?.po_matching ?? null} /> : (
              i.lines.length === 0 ? <EmptyState title="No ledger lines" description="Only approved invoices carry PO-line commitments." /> : (
                <table className="w-full text-[13px]">
                  <thead><tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-muted">
                    <th className="py-1.5 pr-2">PO line</th><th className="py-1.5 pr-2">Description</th><th className="py-1.5 pr-2 text-right">Qty</th>
                    <th className="py-1.5 pr-2 text-right">Unit price</th><th className="py-1.5 text-right">Subtotal</th></tr></thead>
                  <tbody>{i.lines.map((l) => (
                    <tr key={l.invoice_line_id} className="border-b border-line last:border-0">
                      <td className="py-1.5 pr-2 font-mono text-xs">{l.po_line_id}</td><td className="py-1.5 pr-2">{l.description}</td>
                      <td className="num py-1.5 pr-2 text-right">{formatQty(l.billed_quantity)}</td>
                      <td className="num py-1.5 pr-2 text-right">{formatMoney(l.unit_price)}</td><td className="num py-1.5 text-right">{formatMoney(l.subtotal)}</td>
                    </tr>))}</tbody>
                </table>))}
            {d && i.lines.length > 0 && <p className="mt-3 text-xs text-muted">Recorded PO-line commitments: {i.lines.map((l) => `${l.po_line_id} × ${formatQty(l.billed_quantity)}`).join(' · ')}</p>}
          </TabsContent>
          {d && <TabsContent value="financial"><FinancialComparison d={d} /></TabsContent>}
          {d && <TabsContent value="rules"><ValidationResults rules={d.validation_results} /></TabsContent>}
          <TabsContent value="decision">
            <div className="space-y-4">
              {d ? <DecisionSummary d={d} durationMs={r?.duration_ms} /> : (
                <Callout tone="info" title={`Historical status: ${i.status}`}>{i.decision_reason_code ? `Recorded reason: ${humanize(i.decision_reason_code)}` : 'No reason recorded.'}</Callout>
              )}
              {d && <div><p className="mb-2 text-sm font-semibold">Duplicate check</p><DuplicateEvidence d={d} /></div>}
              <div>
                <p className="mb-2 text-sm font-semibold">Audit history</p>
                {audit.isLoading ? <LoadingBlock /> : audit.isError ? <ErrorState error={audit.error} /> : <AuditTimeline entries={audit.data ?? []} />}
              </div>
            </div>
          </TabsContent>
        </CardBody>
      </Tabs>
    </Card>
  )

  return (
    <div>
      <PageHeader
        title={<span className="flex flex-wrap items-center gap-2">{i.invoice_number_raw ?? i.invoice_id}<DecisionBadge decision={i.decision} />
          {i.decision === null && <Badge tone={LEDGER_STATUS_TONE[i.status] ?? 'neutral'}>{i.status}</Badge>}</span>}
        description={<>{i.vendor_name ?? i.vendor_name_raw ?? 'Unknown vendor'} · <Money value={i.total_amount} currency={i.currency} /> · ledger <Mono>{i.invoice_id}</Mono></>}
        meta={<Badge tone={SUBMISSION_LABELS[i.reason_codes.includes('DUPLICATE_INVOICE') ? 'DUPLICATE_ATTEMPT' : i.reason_codes.includes('CORRECTED_RESUBMISSION') ? 'CORRECTED_RESUBMISSION' : seed ? 'SEED_HISTORY' : 'ORIGINAL'].tone}>
          {SUBMISSION_LABELS[i.reason_codes.includes('DUPLICATE_INVOICE') ? 'DUPLICATE_ATTEMPT' : i.reason_codes.includes('CORRECTED_RESUBMISSION') ? 'CORRECTED_RESUBMISSION' : seed ? 'SEED_HISTORY' : 'ORIGINAL'].label}</Badge>}
        actions={<>
          {i.run_id && <Button size="sm" onClick={() => navigate(`/runs/${i.run_id}`)} icon={<Activity className="h-3.5 w-3.5" />}>Processing timeline</Button>}
          {i.po_id && <Button size="sm" onClick={() => navigate(`/purchase-orders/${i.po_id}`)} icon={<ShoppingCart className="h-3.5 w-3.5" />}>Purchase order</Button>}
          {i.review_id && <Button size="sm" onClick={() => navigate(`/reviews/${i.review_id}`)} icon={<ClipboardList className="h-3.5 w-3.5" />}>Review</Button>}
          {i.run_id && <a href={`/runs/${i.run_id}/report`} target="_blank" rel="noopener noreferrer"
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line-strong bg-white px-2.5 text-[13px] font-medium shadow-sm hover:bg-slate-50">
            <Download className="h-3.5 w-3.5" />Decision report</a>}
        </>} />

      {i.document_id ? (
        <div ref={split.ref} className="flex flex-col gap-4 lg:flex-row lg:gap-0">
          <div className="min-w-0 lg:sticky lg:top-[72px] lg:self-start" style={{ flexBasis: `${split.pct}%` }}>
            <PdfViewer file={urls.documentFile(i.document_id)} openUrl={urls.documentFile(i.document_id)} focusPage={page}
              title={i.invoice_number_raw ?? 'Invoice'} height="h-[calc(100vh-230px)] min-h-[420px]" />
            {page && <p className="mt-1.5 text-xs text-muted">Showing page {page} - the page where the selected value was found.</p>}
          </div>
          <div role="separator" aria-orientation="vertical" aria-label="Resize document panel" tabIndex={0}
            aria-valuenow={Math.round(split.pct)} aria-valuemin={28} aria-valuemax={70} onPointerDown={split.onDown}
            onKeyDown={(e) => { if (e.key === 'ArrowLeft') split.setPct((p) => Math.max(28, p - 3)); if (e.key === 'ArrowRight') split.setPct((p) => Math.min(70, p + 3)) }}
            className={cn('hidden w-4 shrink-0 cursor-col-resize items-center justify-center text-subtle hover:text-ink lg:flex')}>
            <GripVertical className="h-4 w-4" />
          </div>
          <div className="min-w-0 flex-1">{right}</div>
        </div>
      ) : right}
    </div>
  )
}
