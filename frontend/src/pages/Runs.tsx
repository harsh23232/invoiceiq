import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createColumnHelper } from '@tanstack/react-table'
import { Download, RotateCcw, Upload } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { DataTable } from '@/components/DataTable'
import { DecisionBadge, EmptyState, PageHeader, RunStatusBadge } from '@/components/common'
import { DateInput, FilterBar, FilterSelect, SearchInput } from '@/components/Filters'
import { Button, Card, Mono } from '@/components/ui/primitives'
import { useUrlParams } from '@/hooks/useUrlParams'
import { api, fetchAll, newIdempotencyKey } from '@/lib/api'
import { downloadCsv, stamp } from '@/lib/csv'
import { formatDateTime, formatDuration, humanize } from '@/lib/format'
import { TRIGGER_LABELS, extractionMethodLabel } from '@/lib/labels'
import type { RunSummary } from '@/lib/types'

const PAGE = 25
const col = createColumnHelper<RunSummary>()

export default function Runs() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [p, set] = useUrlParams({ q: '', status: '', decision: '', method: '', from: '', to: '', sort: 'created_at', order: 'desc', page: '0' })
  const page = Number(p.page)
  const params = { q: p.q, status: p.status, decision: p.decision, extraction_method: p.method, date_from: p.from, date_to: p.to,
    sort: p.sort, order: p.order }
  const runs = useQuery({ queryKey: ['runs', params, page], queryFn: ({ signal }) => api.runs({ ...params, limit: PAGE, offset: page * PAGE }, signal),
    placeholderData: keepPreviousData, refetchInterval: (q) => (q.state.data?.items.some((r) => r.status === 'RUNNING' || r.status === 'QUEUED') ? 2000 : false) })
  const [exporting, setExporting] = useState(false)
  const retry = useMutation({
    mutationFn: (id: string) => api.retryRun(id, newIdempotencyKey()),
    onSuccess: (r) => { toast.success('Retry started'); void qc.invalidateQueries({ queryKey: ['runs'] }); navigate(`/runs/${r.run_id}`) },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Retry failed'),
  })

  const columns = [
    col.accessor('run_id', { header: 'Run', cell: (c) => <Mono className="text-muted">{c.getValue().slice(0, 8)}</Mono> }),
    col.accessor('original_filename', { header: 'File', cell: (c) => <span className="block max-w-[180px] truncate" title={c.getValue() ?? ''}>{c.getValue() ?? '—'}</span> }),
    col.accessor('invoice_number', { header: 'Invoice no.', cell: (c) => c.getValue() ?? '—' }),
    col.accessor('vendor_name', { header: 'Vendor', cell: (c) => <span className="block max-w-[170px] truncate">{c.getValue() ?? '—'}</span> }),
    col.accessor('created_at', { header: 'Started', meta: { sortKey: 'created_at' }, cell: (c) => formatDateTime(c.row.original.started_at ?? c.getValue()) }),
    col.accessor('finished_at', { header: 'Completed', meta: { sortKey: 'finished_at' }, cell: (c) => formatDateTime(c.getValue()) }),
    col.accessor('duration_ms', { header: 'Duration', meta: { align: 'right', sortKey: 'duration_ms' }, cell: (c) => formatDuration(c.getValue()) }),
    col.accessor('extraction_method', { header: 'Extraction', cell: (c) => <span className="text-muted">{extractionMethodLabel(c.getValue())}</span> }),
    col.accessor('status', { header: 'Processing', meta: { sortKey: 'status' }, cell: (c) => <RunStatusBadge status={c.getValue()} /> }),
    col.accessor('decision', { header: 'Business decision', meta: { sortKey: 'decision' }, cell: (c) => <DecisionBadge decision={c.getValue()} /> }),
    col.display({ id: 'actions', header: '', cell: (c) => {
      const r = c.row.original
      return (r.status === 'FAILED' || r.status === 'INTERRUPTED') ? (
        <Button size="sm" variant="secondary" loading={retry.isPending && retry.variables === r.run_id}
          onClick={(e) => { e.stopPropagation(); retry.mutate(r.run_id) }} icon={<RotateCcw className="h-3.5 w-3.5" />}>Retry</Button>
      ) : r.trigger && r.trigger !== 'UPLOAD' ? <span className="text-xs text-muted">{TRIGGER_LABELS[r.trigger] ?? humanize(r.trigger)}</span> : null
    } }),
  ]

  const exportCsv = async () => {
    setExporting(true)
    try {
      const rows = await fetchAll(api.runs, params)
      downloadCsv(`invoiceiq-runs-${stamp()}.csv`, rows, [
        { header: 'run_id', value: (r) => r.run_id }, { header: 'file', value: (r) => r.original_filename },
        { header: 'invoice_number', value: (r) => r.invoice_number }, { header: 'vendor', value: (r) => r.vendor_name },
        { header: 'trigger', value: (r) => r.trigger }, { header: 'attempt', value: (r) => r.attempt_number },
        { header: 'retry_of', value: (r) => r.retry_of }, { header: 'status', value: (r) => r.status },
        { header: 'decision', value: (r) => r.decision }, { header: 'primary_reason', value: (r) => r.primary_reason_code },
        { header: 'extraction_method', value: (r) => r.extraction_method }, { header: 'created_at_utc', value: (r) => r.created_at },
        { header: 'finished_at_utc', value: (r) => r.finished_at }, { header: 'duration_ms', value: (r) => r.duration_ms },
        { header: 'error_code', value: (r) => r.error_code }, { header: 'ledger_invoice_id', value: (r) => r.ledger_invoice_id },
      ])
      toast.success(`Exported ${rows.length} runs`)
    } catch (e) { toast.error(e instanceof Error ? e.message : 'Export failed') } finally { setExporting(false) }
  }

  return (
    <div>
      <PageHeader title="Processing runs"
        description="Every processing attempt, including retries and revalidations. A run's processing status is technical; the business decision is separate. Financial invoices are listed under Invoice History."
        actions={<>
          <Button onClick={exportCsv} loading={exporting} icon={<Download className="h-4 w-4" />}>Export CSV</Button>
          <Button variant="primary" onClick={() => navigate('/process')} icon={<Upload className="h-4 w-4" />}>Process invoice</Button>
        </>} />
      <Card>
        <FilterBar>
          <SearchInput value={p.q} onChange={(v) => set({ q: v })} placeholder="File, run or invoice id" label="Search runs" />
          <FilterSelect label="Processing status" value={p.status} onChange={(v) => set({ status: v })}
            options={[['', 'All statuses'], ['COMPLETED', 'Completed'], ['RUNNING', 'Running'], ['QUEUED', 'Queued'], ['FAILED', 'Technical failure'], ['INTERRUPTED', 'Interrupted']]} />
          <FilterSelect label="Decision" value={p.decision} onChange={(v) => set({ decision: v })}
            options={[['', 'All decisions'], ['APPROVE', 'Approved'], ['APPROVE_WITH_NOTE', 'Approved with note'], ['HOLD', 'On hold'], ['REJECT', 'Rejected']]} />
          <FilterSelect label="Extraction method" value={p.method} onChange={(v) => set({ method: v })}
            options={[['', 'Any extraction'], ['PDF_TEXT', 'Digital text'], ['OCR', 'OCR'], ['rules', 'Rules extractor'], ['gemini', 'Gemini'], ['openai', 'OpenAI']]} />
          <DateInput label="From" value={p.from} onChange={(v) => set({ from: v })} />
          <DateInput label="To" value={p.to} onChange={(v) => set({ to: v })} />
        </FilterBar>
        <DataTable data={runs.data?.items ?? []} columns={columns} loading={runs.isLoading || runs.isFetching} error={runs.error}
          onRetry={() => runs.refetch()} total={runs.data?.total} page={page} pageSize={PAGE} onPageChange={(n) => set({ page: String(n) }, false)}
          sort={{ key: p.sort, desc: p.order === 'desc' }} onSortChange={(s) => set({ sort: s.key, order: s.desc ? 'desc' : 'asc' })}
          onRowClick={(r) => navigate(`/runs/${r.run_id}`)} getRowId={(r) => r.run_id} caption="Processing runs"
          empty={<EmptyState title={p.q || p.status || p.decision || p.method || p.from || p.to ? 'No runs match these filters' : 'No processing runs yet'}
            action={<Button size="sm" variant="primary" onClick={() => navigate('/process')}>Process an invoice</Button>} />} />
      </Card>
    </div>
  )
}
