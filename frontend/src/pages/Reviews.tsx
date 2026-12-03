import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { createColumnHelper } from '@tanstack/react-table'
import { ArrowRight, Download } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { DataTable } from '@/components/DataTable'
import { EmptyState, PageHeader, ReasonCode, ReviewStatusBadge } from '@/components/common'
import { FilterBar, FilterSelect, SearchInput } from '@/components/Filters'
import { Badge, Button, Card } from '@/components/ui/primitives'
import { useUrlParams } from '@/hooks/useUrlParams'
import { api, fetchAll } from '@/lib/api'
import { downloadCsv, stamp } from '@/lib/csv'
import { formatDateTime, formatMoney, timeAgo } from '@/lib/format'
import { CATEGORY_LABELS } from '@/lib/labels'
import type { ReviewSummary } from '@/lib/types'

const PAGE = 25
const col = createColumnHelper<ReviewSummary>()
const columns = [
  col.accessor('invoice_number', { header: 'Invoice no.', cell: (c) => <span className="font-medium">{c.getValue() ?? <span className="text-hold">Not printed</span>}</span> }),
  col.accessor('vendor_name', { header: 'Vendor', cell: (c) => <span className="block max-w-[180px] truncate">{c.getValue() ?? '—'}</span> }),
  col.accessor('grand_total', { header: 'Amount', meta: { align: 'right', sortKey: 'grand_total' }, cell: (c) => formatMoney(c.getValue(), c.row.original.currency) }),
  col.accessor('primary_reason_code', { header: 'Hold reason', cell: (c) => <ReasonCode code={c.getValue()} /> }),
  col.accessor('category', { header: 'Category', cell: (c) => <Badge tone="neutral">{CATEGORY_LABELS[c.getValue()] ?? c.getValue()}</Badge> }),
  col.display({ id: 'po', header: 'PO', cell: (c) => {
    const r = c.row.original
    return r.po_id ?? (r.suggested_po_id ? <span>{r.suggested_po_id} <span className="text-xs text-muted">(suggested)</span></span>
      : r.candidate_po_ids.length ? <span className="text-xs text-muted">{r.candidate_po_ids.join(' / ')}</span> : '—')
  } }),
  col.accessor('created_at', { header: 'Waiting', meta: { sortKey: 'created_at' }, cell: (c) => <span title={formatDateTime(c.getValue())}>{c.row.original.resolved_at ? '—' : timeAgo(c.getValue()).replace(' ago', '')}</span> }),
  col.accessor('status', { header: 'Status', cell: (c) => <ReviewStatusBadge status={c.getValue()} /> }),
  col.display({ id: 'go', header: '', cell: () => <span className="inline-flex items-center gap-1 text-xs font-medium text-brand-600">Review<ArrowRight className="h-3.5 w-3.5" /></span> }),
]

export default function Reviews() {
  const navigate = useNavigate()
  const [p, set] = useUrlParams({ q: '', status: 'ACTIVE', category: '', sort: 'created_at', order: 'asc', page: '0' })
  const page = Number(p.page)
  const params = { q: p.q, status: p.status, category: p.category, sort: p.sort, order: p.order }
  const reviews = useQuery({ queryKey: ['reviews', params, page], queryFn: ({ signal }) => api.reviews({ ...params, limit: PAGE, offset: page * PAGE }, signal),
    placeholderData: keepPreviousData })
  const [exporting, setExporting] = useState(false)
  const exportCsv = async () => {
    setExporting(true)
    try {
      const rows = await fetchAll(api.reviews, params)
      downloadCsv(`invoiceiq-reviews-${stamp()}.csv`, rows, [
        { header: 'review_id', value: (r) => r.review_id }, { header: 'status', value: (r) => r.status },
        { header: 'category', value: (r) => r.category }, { header: 'primary_reason', value: (r) => r.primary_reason_code },
        { header: 'reason_codes', value: (r) => r.reason_codes.join(';') }, { header: 'invoice_number', value: (r) => r.invoice_number },
        { header: 'vendor', value: (r) => r.vendor_name }, { header: 'grand_total', value: (r) => r.grand_total },
        { header: 'po_id', value: (r) => r.po_id }, { header: 'suggested_po', value: (r) => r.suggested_po_id },
        { header: 'created_at_utc', value: (r) => r.created_at }, { header: 'resolution', value: (r) => r.resolution },
        { header: 'invoice_id', value: (r) => r.invoice_id },
      ])
      toast.success(`Exported ${rows.length} reviews`)
    } catch (e) { toast.error(e instanceof Error ? e.message : 'Export failed') } finally { setExporting(false) }
  }
  return (
    <div>
      <PageHeader title="Review queue"
        description="Invoices held by policy. Reviewers add evidence, confirm a PO, request or upload a corrected invoice, revalidate, or reject with a reason. There is no manual approval: an approval only comes from a fresh run in which every check passes."
        actions={<Button onClick={exportCsv} loading={exporting} icon={<Download className="h-4 w-4" />}>Export CSV</Button>} />
      <Card>
        <FilterBar>
          <SearchInput value={p.q} onChange={(v) => set({ q: v })} placeholder="Invoice number, vendor, review id" label="Search reviews" />
          <FilterSelect label="Status" value={p.status} onChange={(v) => set({ status: v })}
            options={[['ACTIVE', 'Needs action'], ['OPEN', 'Open'], ['AWAITING_CORRECTION', 'Awaiting correction'], ['RESOLVED', 'Resolved'], ['SUPERSEDED', 'Superseded'], ['', 'All']]} />
          <FilterSelect label="Category" value={p.category} onChange={(v) => set({ category: v })}
            options={[['', 'All categories'], ...Object.entries(CATEGORY_LABELS)] as [string, string][]} />
        </FilterBar>
        <DataTable data={reviews.data?.items ?? []} columns={columns} loading={reviews.isLoading || reviews.isFetching} error={reviews.error}
          onRetry={() => reviews.refetch()} total={reviews.data?.total} page={page} pageSize={PAGE} onPageChange={(n) => set({ page: String(n) }, false)}
          sort={{ key: p.sort, desc: p.order === 'desc' }} onSortChange={(s) => set({ sort: s.key, order: s.desc ? 'desc' : 'asc' })}
          onRowClick={(r) => navigate(`/reviews/${r.review_id}`)} getRowId={(r) => r.review_id} caption="Review queue"
          empty={<EmptyState title={p.status === 'ACTIVE' ? 'Nothing needs review' : 'No reviews match these filters'}
            description={p.status === 'ACTIVE' ? 'Every held invoice has been handled.' : undefined} />} />
      </Card>
    </div>
  )
}
