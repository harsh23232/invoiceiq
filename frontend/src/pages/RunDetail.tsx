import { useMutation, useQuery } from '@tanstack/react-query'
import { ArrowLeft, ClipboardList, Download, FileText, Loader2, Radio, RefreshCw, RotateCcw, ShoppingCart, Upload, WifiOff } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { toast } from 'sonner'
import { Callout, DecisionBadge, ErrorState, JsonBlock, LoadingBlock, PageHeader, RunStatusBadge } from '@/components/common'
import { DecisionSummary } from '@/components/domain/DecisionSummary'
import { DuplicateEvidence, ExtractionEvidence, POEvidence, VendorEvidence } from '@/components/domain/Evidence'
import { FinancialComparison, LineItemComparison } from '@/components/domain/Financials'
import { ProcessingTimeline } from '@/components/domain/ProcessingTimeline'
import { ValidationResults } from '@/components/domain/ValidationResults'
import { PdfViewer } from '@/components/pdf/PdfViewer'
import { Badge, Button, Card, CardBody, CardHeader, Dl, Mono } from '@/components/ui/primitives'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/overlay'
import { deriveStages, stageResult, useRunEvents, type Connection } from '@/hooks/useRunEvents'
import { api, ApiError, newIdempotencyKey, urls } from '@/lib/api'
import { cn, formatDate, formatDateTime, formatDuration, formatMoney, humanize, parseTs } from '@/lib/format'
import { TRIGGER_LABELS, extractionMethodLabel } from '@/lib/labels'
import type { Json, JsonObject, RunStatus } from '@/lib/types'

function useNow(active: boolean) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => setNow(Date.now()), 250)
    return () => clearInterval(t)
  }, [active])
  return now
}

const CONN: Record<Connection, { label: string; tone: 'approve' | 'hold' | 'neutral' | 'info' }> = {
  connecting: { label: 'Connecting…', tone: 'neutral' }, live: { label: 'Live', tone: 'approve' },
  reconnecting: { label: 'Reconnecting…', tone: 'hold' }, polling: { label: 'Polling (fallback)', tone: 'info' },
  closed: { label: 'Events complete', tone: 'neutral' },
}

const str = (o: JsonObject | null | undefined, k: string): string | null => {
  const v = o?.[k]
  return v === null || v === undefined || typeof v === 'object' ? null : String(v)
}

export default function RunDetail() {
  const { runId = '' } = useParams()
  const navigate = useNavigate()
  const run = useQuery({ queryKey: ['run', runId], queryFn: () => api.run(runId) })
  const plan = useQuery({ queryKey: ['run-stages', runId], queryFn: () => api.runStages(runId), staleTime: Infinity })
  const { events, connection } = useRunEvents(runId)
  const [page, setPage] = useState<number | null>(null)

  // status from the latest RUN event (live) or the run record
  const liveStatus = useMemo<RunStatus | undefined>(() => {
    const runEvents = events.filter((e) => e.stage === 'RUN')
    const last = runEvents[runEvents.length - 1]
    if (!last) return run.data?.status
    return last.status === 'QUEUED' ? 'QUEUED' : last.status === 'STARTED' ? 'RUNNING' : (last.status as RunStatus)
  }, [events, run.data?.status])
  // live events are the source of truth while running; the run record is refetched when the run ends
  const status = liveStatus
  const stages = useMemo(() => deriveStages(plan.data ?? [], events, status), [plan.data, events, status])
  const running = stages.find((s) => s.status === 'RUNNING')
  const startedTs = events.find((e) => e.stage === 'RUN' && e.status === 'STARTED')?.timestamp ?? run.data?.started_at
  const finished = status === 'COMPLETED' || status === 'FAILED' || status === 'INTERRUPTED'
  const now = useNow(!finished && Boolean(startedTs))
  const started = parseTs(startedTs)
  const elapsed = finished ? run.data?.duration_ms ?? null : started ? now - started.getTime() : null

  const text = stageResult(events, 'TEXT_EXTRACTION')
  const extraction = stageResult(events, 'STRUCTURED_EXTRACTION')
  const vendor = stageResult(events, 'VENDOR_VERIFICATION')
  const po = stageResult(events, 'PO_MATCHING')
  const fields = (extraction?.fields ?? null) as JsonObject | null
  const findings = events.filter((e) => e.status === 'WARNING' && e.stage !== 'DECISION').flatMap((e) => e.warnings.map((w) => ({ stage: e.display_name, w })))

  const retry = useMutation({
    mutationFn: () => api.retryRun(runId, newIdempotencyKey()),
    onSuccess: (r) => { toast.success('Retry started as a new linked run'); navigate(`/runs/${r.run_id}`) },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Retry failed'),
  })

  if (run.isError) {
    return <Card><ErrorState error={run.error} onRetry={() => run.refetch()}
      title={run.error instanceof ApiError && run.error.isNotFound ? 'Run not found' : undefined} /></Card>
  }
  if (!run.data) return <LoadingBlock rows={10} />
  const r = run.data
  // the decision is only shown once the refetched run record confirms it was committed
  const d = r.status === 'COMPLETED' ? r.decision : null
  const decided = Boolean(d) && status === 'COMPLETED'

  return (
    <div>
      <PageHeader
        title={<span className="flex flex-wrap items-center gap-2">{r.original_filename ?? 'Processing run'}
          {status && <RunStatusBadge status={status} />}{decided && <DecisionBadge decision={d!.decision} />}</span>}
        meta={<>
          <span className="text-xs text-muted">Run <Mono>{r.run_id}</Mono></span>
          <Badge tone={CONN[connection].tone} icon={connection === 'live' ? <Radio className="h-3 w-3" /> : connection === 'reconnecting' ? <WifiOff className="h-3 w-3" /> : undefined}>
            {CONN[connection].label}
          </Badge>
          {r.trigger && <Badge tone="neutral">{TRIGGER_LABELS[r.trigger] ?? r.trigger}{r.attempt_number && r.attempt_number > 1 ? ` · attempt ${r.attempt_number}` : ''}</Badge>}
        </>}
        actions={<>
          <Button size="sm" variant="ghost" onClick={() => navigate('/runs')} icon={<ArrowLeft className="h-3.5 w-3.5" />}>All runs</Button>
          <Button size="sm" onClick={() => navigate('/process')} icon={<Upload className="h-3.5 w-3.5" />}>Process another</Button>
        </>} />

      <Card className="mb-4">
        <CardBody className="py-3">
          <Dl cols={3} className="lg:grid-cols-6" items={[
            ['Status', status ? humanize(status) : '—'],
            ['Current stage', finished ? (r.error_stage ? `Stopped at ${humanize(r.error_stage)}` : 'Finished') : running?.name ?? (status === 'QUEUED' ? 'Waiting for a worker' : '—')],
            [finished ? 'Processing time' : 'Elapsed (live)', <span className="num">{formatDuration(elapsed)}</span>],
            ['Document type', str(text, 'document_type') ? `${humanize(str(text, 'document_type'))} · ${str(text, 'method') === 'OCR' ? 'OCR' : 'text layer'}` : '—'],
            ['Started', formatDateTime(startedTs)],
            ['Extraction', extractionMethodLabel(r.extraction_method)],
          ]} />
        </CardBody>
      </Card>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <Card>
          <CardHeader title="Processing timeline" description="Each stage as the backend executes it (persisted events)"
            actions={!finished && <span className="flex items-center gap-1.5 text-xs text-brand-700"><Loader2 className="h-3.5 w-3.5 animate-spin" />Processing</span>} />
          <CardBody>
            {plan.isLoading ? <LoadingBlock /> : <ProcessingTimeline stages={stages} />}
          </CardBody>
        </Card>

        <div className={cn('min-w-0 space-y-4', finished && 'order-first xl:order-none')}>
          {status === 'FAILED' || status === 'INTERRUPTED' ? (
            <Card>
              <CardBody className="space-y-3">
                <Callout tone={status === 'FAILED' ? 'reject' : 'hold'}
                  title={status === 'FAILED' ? 'Technical failure - no business decision was made' : 'Processing was interrupted'}>
                  {r.error_message ?? 'The run did not finish.'}{r.error_code && <span className="mt-1 block font-mono text-xs">{r.error_code}{r.error_stage ? ` · stage ${r.error_stage}` : ''}</span>}
                  <span className="mt-1 block">Nothing was committed: the decision, ledger row and PO commitments are written in one transaction that only succeeds at the end.</span>
                </Callout>
                <div className="flex flex-wrap gap-2">
                  <Button variant="primary" onClick={() => retry.mutate()} loading={retry.isPending} icon={<RotateCcw className="h-4 w-4" />}>Retry processing</Button>
                  <Button onClick={() => navigate('/process')}>Process another invoice</Button>
                </div>
                {retry.error instanceof ApiError && retry.error.status === 409 && <p className="text-sm text-muted">{retry.error.message}</p>}
              </CardBody>
            </Card>
          ) : decided ? (
            <DecisionSummary d={d!} durationMs={r.duration_ms} actions={<>
              {r.ledger_invoice_id && <Button variant="primary" size="sm" onClick={() => navigate(`/invoices/${r.ledger_invoice_id}`)} icon={<FileText className="h-3.5 w-3.5" />}>View invoice details</Button>}
              {(d!.purchase_order.po_id ?? d!.purchase_order.suggested_po_id) && (
                <Button size="sm" onClick={() => navigate(`/purchase-orders/${d!.purchase_order.po_id ?? d!.purchase_order.suggested_po_id}`)} icon={<ShoppingCart className="h-3.5 w-3.5" />}>
                  View {d!.purchase_order.po_id ? 'matched' : 'suggested'} PO
                </Button>)}
              {d!.review_id && <Button size="sm" onClick={() => navigate(`/reviews/${d!.review_id}`)} icon={<ClipboardList className="h-3.5 w-3.5" />}>Open manual review</Button>}
              <a href={`/runs/${r.run_id}/report`} target="_blank" rel="noopener noreferrer"
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line-strong bg-white px-2.5 text-[13px] font-medium shadow-sm hover:bg-slate-50">
                <Download className="h-3.5 w-3.5" /> Decision report
              </a>
              <Button size="sm" variant="ghost" onClick={() => navigate('/process')} icon={<Upload className="h-3.5 w-3.5" />}>Process another</Button>
            </>} />
          ) : status === 'COMPLETED' && r.outcome_type === 'ANALYSIS_ONLY' ? (
            <Callout tone="info" title="Analysis only">This run was started without a decision step (analysis endpoint).</Callout>
          ) : (
            <Card>
              <CardBody className="flex items-center gap-3 py-4 text-sm text-muted">
                <Loader2 className="h-5 w-5 animate-spin text-brand-600" />
                {status === 'QUEUED' ? 'Queued - waiting for a processing worker.' : `Working on: ${running?.name ?? 'next stage'}. The decision appears here only after its financial transaction is committed.`}
                {connection === 'polling' && <span className="ml-auto flex items-center gap-1 text-xs"><RefreshCw className="h-3 w-3" />updates every 1.5 s</span>}
              </CardBody>
            </Card>
          )}

          <Card>
            <CardHeader title="Invoice at a glance" description="Values appear as each stage returns them" />
            <CardBody>
              <Dl cols={3} items={[
                ['Invoice number', fields ? str(fields, 'invoice_number') ?? <span className="text-hold">Not printed</span> : <Pending />],
                ['Invoice date', fields ? formatDate(str(fields, 'invoice_date')) : <Pending />],
                ['Currency', fields ? str(fields, 'currency') ?? '—' : <Pending />],
                ['Vendor (as printed)', fields ? str(fields, 'vendor_name') ?? '—' : <Pending />],
                ['GSTIN', fields ? <Mono>{str(fields, 'vendor_gstin') ?? '—'}</Mono> : <Pending />],
                ['Grand total', fields ? <span className="num font-medium">{formatMoney(str(fields, 'grand_total'), str(fields, 'currency'))}</span> : <Pending />],
                ['PO reference', fields ? str(fields, 'po_reference') ?? <span className="text-hold">None printed</span> : <Pending />],
                ['Matched vendor', vendor ? (str(vendor, 'vendor_id') ? <Link className="text-brand-600 hover:underline" to={`/vendors/${str(vendor, 'vendor_id')}`}>{str(vendor, 'legal_name')} ({str(vendor, 'vendor_id')})</Link> : <span className="text-reject">{humanize(str(vendor, 'identity_status'))}</span>) : <Pending />],
                ['Matched PO', po ? (str(po, 'po_id') ? <Link className="text-brand-600 hover:underline" to={`/purchase-orders/${str(po, 'po_id')}`}>{str(po, 'po_id')}</Link>
                  : str(po, 'suggested_po_id') ? <span>Suggested {str(po, 'suggested_po_id')}</span> : <span className="text-hold">{humanize(str(po, 'status'))}</span>) : <Pending />],
              ]} />
              {findings.length > 0 && (
                <div className="mt-4 border-t border-line pt-3">
                  <p className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted">Findings so far</p>
                  <ul className="space-y-1 text-[13px]">{findings.slice(0, 8).map((f, i) => <li key={i}><span className="text-muted">{f.stage}:</span> {String(f.w as Json)}</li>)}</ul>
                </div>
              )}
            </CardBody>
          </Card>

          {finished && (r.structured_extraction || r.decision) && (
            <Card>
              <CardHeader title="Evidence" description="Everything the decision was based on" />
              <CardBody>
                <Tabs defaultValue={r.decision ? 'rules' : 'extraction'}>
                  <TabsList>
                    {r.decision && <TabsTrigger value="rules" count={r.decision.validation_results.length}>Policy rules</TabsTrigger>}
                    {r.decision && <TabsTrigger value="financial">Financials</TabsTrigger>}
                    {r.decision && <TabsTrigger value="lines">Lines</TabsTrigger>}
                    <TabsTrigger value="extraction">Extraction</TabsTrigger>
                    <TabsTrigger value="vendor">Vendor</TabsTrigger>
                    <TabsTrigger value="po">Purchase order</TabsTrigger>
                    {r.decision && <TabsTrigger value="duplicates">Duplicates</TabsTrigger>}
                    <TabsTrigger value="document">Document</TabsTrigger>
                  </TabsList>
                  <div className="pt-4">
                    {r.decision && <TabsContent value="rules"><ValidationResults rules={r.decision.validation_results} /></TabsContent>}
                    {r.decision && <TabsContent value="financial"><FinancialComparison d={r.decision} /></TabsContent>}
                    {r.decision && <TabsContent value="lines"><LineItemComparison d={r.decision} matching={r.po_matching} /></TabsContent>}
                    <TabsContent value="extraction">
                      {text && <div className="mb-4 rounded-md border border-line p-3 text-[13px]">
                        <p className="mb-1 font-medium">Text extraction</p>
                        <p className="text-muted">{humanize(str(text, 'document_type'))} document · method {str(text, 'method')} · quality {str(text, 'quality')}
                          {str(text, 'ocr_confidence') && ` · OCR mean word confidence ${Number(str(text, 'ocr_confidence')).toFixed(1)} (heuristic, 0-100)`}</p>
                      </div>}
                      <ExtractionEvidence se={r.structured_extraction} onShowPage={(p) => setPage(p)} />
                    </TabsContent>
                    <TabsContent value="vendor"><VendorEvidence v={r.vendor_verification} /></TabsContent>
                    <TabsContent value="po"><POEvidence m={r.po_matching} d={r.decision} /></TabsContent>
                    {r.decision && <TabsContent value="duplicates"><DuplicateEvidence d={r.decision} /></TabsContent>}
                    <TabsContent value="document">
                      <PdfViewer file={urls.documentFile(r.document_id)} openUrl={urls.documentFile(r.document_id)} focusPage={page} height="h-[560px]" />
                    </TabsContent>
                  </div>
                </Tabs>
                <details className="mt-4">
                  <summary className="cursor-pointer text-xs font-medium text-brand-600 hover:underline">Raw decision record (technical)</summary>
                  <JsonBlock value={r.decision ?? r.structured_extraction} className="mt-2" />
                </details>
              </CardBody>
            </Card>
          )}
        </div>
      </div>
    </div>
  )
}

function Pending() {
  return <span className="inline-flex items-center gap-1 text-subtle"><span className="h-1.5 w-1.5 animate-pulse-dot rounded-full bg-slate-300" />awaiting stage</span>
}
