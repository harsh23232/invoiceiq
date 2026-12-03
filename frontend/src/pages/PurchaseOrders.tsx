import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { createColumnHelper } from '@tanstack/react-table'
import { Download } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { DataTable } from '@/components/DataTable'
import { EmptyState, PageHeader } from '@/components/common'
import { POUtilizationBar } from '@/components/domain/Financials'
import { FilterBar, FilterSelect, SearchInput } from '@/components/Filters'
import { Badge, Button, Card } from '@/components/ui/primitives'
import { useUrlParams } from '@/hooks/useUrlParams'
import { api, fetchAll } from '@/lib/api'
import { downloadCsv, stamp } from '@/lib/csv'
import { formatDate, formatMoney } from '@/lib/format'
import type { Tone } from '@/lib/labels'
import type { POSummary } from '@/lib/types'

export const PO_STATUS_TONE: Record<string, Tone> = { OPEN: 'info', PARTIALLY_BILLED: 'note', CLOSED: 'neutral', ON_HOLD: 'hold', CANCELLED: 'reject' }
const PAGE = 25
const col = createColumnHelper<POSummary>()
const columns = [
  col.accessor('po_id', { header: 'PO', meta: { sortKey: 'po_id' }, cell: (c) => <span className="font-medium">{c.getValue()}</span> }),
  col.accessor('vendor_name', { header: 'Vendor', cell: (c) => <span className="block max-w-[200px] truncate">{c.getValue()}</span> }),
  col.accessor('description', { header: 'Description', cell: (c) => <span className="block max-w-[220px] truncate text-muted" title={c.getValue()}>{c.getValue()}</span> }),
  col.accessor('po_date', { header: 'Date', meta: { sortKey: 'po_date' }, cell: (c) => formatDate(c.getValue()) }),
  col.accessor('po_status', { header: 'Status', cell: (c) => <Badge tone={PO_STATUS_TONE[c.getValue()] ?? 'neutral'}>{c.getValue().replace('_', ' ')}</Badge> }),
  col.accessor('authorized_subtotal', { header: 'Authorised (ex-GST)', meta: { align: 'right', sortKey: 'subtotal' }, cell: (c) => formatMoney(c.getValue(), c.row.original.currency) }),
  col.accessor('committed_amount', { header: 'Committed', meta: { align: 'right' }, cell: (c) => formatMoney(c.getValue(), c.row.original.currency) }),
  col.accessor('available_balance', { header: 'Available', meta: { align: 'right' }, cell: (c) => formatMoney(c.getValue(), c.row.original.currency) }),
  col.display({ id: 'util', header: 'Utilisation', cell: (c) => <POUtilizationBar compact authorised={c.row.original.authorized_subtotal} committed={c.row.original.committed_amount} /> }),
  col.accessor('invoice_count', { header: 'Invoices', meta: { align: 'right' }, cell: (c) => c.getValue() ?? 0 }),
]

export default function PurchaseOrders() {
  const navigate = useNavigate()
  const [p, set] = useUrlParams({ q: '', status: '', vendor: '', sort: 'po_id', order: 'asc', page: '0' })
  const page = Number(p.page)
  const params = { q: p.q, status: p.status, vendor_id: p.vendor, sort: p.sort, order: p.order }
  const pos = useQuery({ queryKey: ['purchase-orders', params, page], queryFn: ({ signal }) => api.purchaseOrders({ ...params, limit: PAGE, offset: page * PAGE }, signal),
    placeholderData: keepPreviousData })
  const vendors = useQuery({ queryKey: ['vendors', 'all'], queryFn: () => api.vendors({ limit: 500 }), staleTime: 300_000 })
  const [exporting, setExporting] = useState(false)
  const exportCsv = async () => {
    setExporting(true)
    try {
      const rows = await fetchAll(api.purchaseOrders, params)
      downloadCsv(`invoiceiq-purchase-orders-${stamp()}.csv`, rows, [
        { header: 'po_id', value: (r) => r.po_id }, { header: 'vendor_id', value: (r) => r.vendor_id }, { header: 'vendor', value: (r) => r.vendor_name },
        { header: 'po_date', value: (r) => r.po_date }, { header: 'status', value: (r) => r.po_status }, { header: 'description', value: (r) => r.description },
        { header: 'authorised_subtotal', value: (r) => r.authorized_subtotal }, { header: 'authorised_total', value: (r) => r.authorized_total },
        { header: 'committed', value: (r) => r.committed_amount }, { header: 'remaining_authorisation', value: (r) => r.remaining_authorization },
        { header: 'available_balance', value: (r) => r.available_balance }, { header: 'partial_billing_allowed', value: (r) => r.partial_billing_allowed },
      ])
      toast.success(`Exported ${rows.length} purchase orders`)
    } catch (e) { toast.error(e instanceof Error ? e.message : 'Export failed') } finally { setExporting(false) }
  }
  return (
    <div>
      <PageHeader title="Purchase orders" description="Authorisation is the PO subtotal excluding GST. Committed amounts come only from approved or paid invoices; held and rejected invoices never consume authorisation."
        actions={<Button onClick={exportCsv} loading={exporting} icon={<Download className="h-4 w-4" />}>Export CSV</Button>} />
      <Card>
        <FilterBar>
          <SearchInput value={p.q} onChange={(v) => set({ q: v })} placeholder="PO, description, department" label="Search purchase orders" />
          <FilterSelect label="Status" value={p.status} onChange={(v) => set({ status: v })}
            options={[['', 'All statuses'], ['OPEN', 'Open'], ['PARTIALLY_BILLED', 'Partially billed'], ['CLOSED', 'Closed'], ['ON_HOLD', 'On hold'], ['CANCELLED', 'Cancelled']]} />
          <FilterSelect label="Vendor" value={p.vendor} onChange={(v) => set({ vendor: v })}
            options={[['', 'All vendors'], ...(vendors.data?.items ?? []).map((v) => [v.vendor_id, `${v.legal_name}`] as [string, string])]} />
        </FilterBar>
        <DataTable data={pos.data?.items ?? []} columns={columns} loading={pos.isLoading || pos.isFetching} error={pos.error} onRetry={() => pos.refetch()}
          total={pos.data?.total} page={page} pageSize={PAGE} onPageChange={(n) => set({ page: String(n) }, false)}
          sort={{ key: p.sort, desc: p.order === 'desc' }} onSortChange={(s) => set({ sort: s.key, order: s.desc ? 'desc' : 'asc' })}
          onRowClick={(r) => navigate(`/purchase-orders/${r.po_id}`)} getRowId={(r) => r.po_id} caption="Purchase orders"
          empty={<EmptyState title="No purchase orders match" />} />
      </Card>
    </div>
  )
}
