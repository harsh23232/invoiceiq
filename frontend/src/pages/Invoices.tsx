import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { createColumnHelper } from '@tanstack/react-table'
import { Download } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { DataTable } from '@/components/DataTable'
import { DecisionBadge, EmptyState, PageHeader, ReviewStatusBadge } from '@/components/common'
import { DateInput, FilterBar, FilterSelect, SearchInput } from '@/components/Filters'
import { Badge, Button, Card } from '@/components/ui/primitives'
import { useUrlParams } from '@/hooks/useUrlParams'
import { api, fetchAll } from '@/lib/api'
import { downloadCsv, stamp, type CsvColumn } from '@/lib/csv'
import { formatDate, formatDateTime, formatMoney } from '@/lib/format'
import { LEDGER_STATUS_TONE, SUBMISSION_LABELS } from '@/lib/labels'
import type { InvoiceRow } from '@/lib/types'

const PAGE = 25
const col = createColumnHelper<InvoiceRow>()
const columns = [
  col.accessor('invoice_number_raw', { header: 'Invoice no.', cell: (c) => <span className="font-medium">{c.getValue() ?? <span className="text-hold">Not printed</span>}</span> }),
  col.accessor('vendor_name', { header: 'Vendor', cell: (c) => <span className="block max-w-[190px] truncate">{c.getValue() ?? c.row.original.vendor_name_raw ?? '—'}</span> }),
  col.accessor('invoice_date', { header: 'Invoice date', meta: { sortKey: 'invoice_date' }, cell: (c) => formatDate(c.getValue()) }),
  col.accessor('po_id', { header: 'PO', cell: (c) => c.getValue() ? <Link onClick={(e) => e.stopPropagation()} className="text-brand-600 hover:underline" to={`/purchase-orders/${c.getValue()}`}>{c.getValue()}</Link> : '—' }),
  col.accessor('subtotal', { header: 'Subtotal', meta: { align: 'right' }, cell: (c) => formatMoney(c.getValue(), c.row.original.currency) }),
  col.accessor('tax_amount', { header: 'GST', meta: { align: 'right' }, cell: (c) => formatMoney(c.getValue(), c.row.original.currency) }),
  col.accessor('total_amount', { header: 'Grand total', meta: { align: 'right', sortKey: 'total_amount' }, cell: (c) => <b className="font-semibold">{formatMoney(c.getValue(), c.row.original.currency)}</b> }),
  col.accessor('decision', { header: 'Decision', cell: (c) => c.getValue() ? <DecisionBadge decision={c.getValue()} /> : <Badge tone={LEDGER_STATUS_TONE[c.row.original.status] ?? 'neutral'}>{c.row.original.status}</Badge> }),
  col.accessor('submission_type', { header: 'Submission', cell: (c) => <Badge tone={SUBMISSION_LABELS[c.getValue()].tone}>{SUBMISSION_LABELS[c.getValue()].label}</Badge> }),
  col.accessor('review_status', { header: 'Review', cell: (c) => c.getValue() ? <ReviewStatusBadge status={c.getValue()!} /> : <span className="text-subtle">—</span> }),
  col.accessor('processed_at', { header: 'Processed', meta: { sortKey: 'created_at' }, cell: (c) => c.row.original.origin === 'SEED_HISTORY' ? <span className="text-subtle">imported</span> : formatDateTime(c.getValue()) }),
]

const CSV: CsvColumn<InvoiceRow>[] = [
  { header: 'ledger_id', value: (r) => r.invoice_id }, { header: 'origin', value: (r) => r.origin },
  { header: 'submission_type', value: (r) => r.submission_type }, { header: 'invoice_number', value: (r) => r.invoice_number_raw },
  { header: 'vendor_id', value: (r) => r.vendor_id }, { header: 'vendor', value: (r) => r.vendor_name ?? r.vendor_name_raw },
  { header: 'invoice_date', value: (r) => r.invoice_date }, { header: 'po_id', value: (r) => r.po_id }, { header: 'currency', value: (r) => r.currency },
  { header: 'subtotal_ex_gst', value: (r) => r.subtotal }, { header: 'gst', value: (r) => r.tax_amount }, { header: 'grand_total', value: (r) => r.total_amount },
  { header: 'ledger_status', value: (r) => r.status }, { header: 'decision', value: (r) => r.decision },
  { header: 'reason_codes', value: (r) => r.reason_codes.join(';') }, { header: 'consumes_po_balance', value: (r) => r.consumes_po_balance },
  { header: 'review_status', value: (r) => r.review_status }, { header: 'superseded_by', value: (r) => r.superseded_by },
  { header: 'processed_at_utc', value: (r) => r.processed_at }, { header: 'run_id', value: (r) => r.run_id },
]

export default function Invoices() {
  const navigate = useNavigate()
  const [p, set] = useUrlParams({ q: '', origin: '', decision: '', status: '', from: '', to: '', sort: 'created_at', order: 'desc', page: '0' })
  const page = Number(p.page)
  const params = { q: p.q, origin: p.origin, decision: p.decision, status: p.status, date_from: p.from, date_to: p.to, sort: p.sort, order: p.order }
  const inv = useQuery({ queryKey: ['invoices', params, page], queryFn: ({ signal }) => api.invoices({ ...params, limit: PAGE, offset: page * PAGE }, signal),
    placeholderData: keepPreviousData })
  const [selected, setSelected] = useState<InvoiceRow[]>([])
  const [exporting, setExporting] = useState(false)
  const exportCsv = async () => {
    setExporting(true)
    try {
      const rows = selected.length ? selected : await fetchAll(api.invoices, params)
      downloadCsv(`invoiceiq-invoices-${stamp()}.csv`, rows, CSV)
      toast.success(`Exported ${rows.length} ${selected.length ? 'selected' : 'filtered'} invoices`)
    } catch (e) { toast.error(e instanceof Error ? e.message : 'Export failed') } finally { setExporting(false) }
  }
  return (
    <div>
      <PageHeader title="Invoice history"
        description="The financial ledger: one row per decision. Historical rows came with the dataset; runtime rows were decided here. Duplicate attempts and corrected resubmissions are labelled; technical retries never create rows."
        actions={<Button onClick={exportCsv} loading={exporting} icon={<Download className="h-4 w-4" />}>
          Export {selected.length ? `${selected.length} selected` : 'CSV'}</Button>} />
      <Card>
        <FilterBar>
          <SearchInput value={p.q} onChange={(v) => set({ q: v })} placeholder="Invoice number, ledger id, vendor" label="Search invoices" />
          <FilterSelect label="Origin" value={p.origin} onChange={(v) => set({ origin: v })} options={[['', 'All origins'], ['RUNTIME', 'Processed here'], ['SEED_HISTORY', 'Historical (dataset)']]} />
          <FilterSelect label="Decision" value={p.decision} onChange={(v) => set({ decision: v })}
            options={[['', 'All decisions'], ['APPROVE', 'Approved'], ['APPROVE_WITH_NOTE', 'Approved with note'], ['HOLD', 'On hold'], ['REJECT', 'Rejected']]} />
          <FilterSelect label="Ledger status" value={p.status} onChange={(v) => set({ status: v })}
            options={[['', 'Any ledger status'], ['APPROVED', 'Approved'], ['PAID', 'Paid'], ['HOLD', 'Hold'], ['REJECTED', 'Rejected']]} />
          <DateInput label="From" value={p.from} onChange={(v) => set({ from: v })} />
          <DateInput label="To" value={p.to} onChange={(v) => set({ to: v })} />
        </FilterBar>
        <DataTable data={inv.data?.items ?? []} columns={columns} loading={inv.isLoading || inv.isFetching} error={inv.error} onRetry={() => inv.refetch()}
          total={inv.data?.total} page={page} pageSize={PAGE} onPageChange={(n) => set({ page: String(n) }, false)}
          sort={{ key: p.sort, desc: p.order === 'desc' }} onSortChange={(s) => set({ sort: s.key, order: s.desc ? 'desc' : 'asc' })}
          onRowClick={(r) => navigate(`/invoices/${r.invoice_id}`)} getRowId={(r) => r.invoice_id} selectable onSelectionChange={setSelected}
          caption="Invoice ledger" empty={<EmptyState title="No invoices match these filters" />} />
      </Card>
    </div>
  )
}
