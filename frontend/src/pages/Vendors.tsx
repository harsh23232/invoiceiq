import { useQuery } from '@tanstack/react-query'
import { createColumnHelper } from '@tanstack/react-table'
import { ShieldAlert } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { DataTable } from '@/components/DataTable'
import { EmptyState, PageHeader } from '@/components/common'
import { FilterBar, FilterSelect, SearchInput } from '@/components/Filters'
import { Badge, Card, Mono } from '@/components/ui/primitives'
import { useUrlParams } from '@/hooks/useUrlParams'
import { api } from '@/lib/api'
import type { Vendor } from '@/lib/types'

const col = createColumnHelper<Vendor>()
const columns = [
  col.accessor('vendor_id', { header: 'Vendor', meta: { sortKey: 'vendor_id' }, cell: (c) => <span className="font-medium">{c.getValue()}</span> }),
  col.accessor('legal_name', { header: 'Legal name', meta: { sortKey: 'legal_name' }, cell: (c) => (
    <span className="flex items-center gap-1.5">{c.row.original.vendor_status === 'BLOCKED' && <ShieldAlert className="h-4 w-4 text-reject" aria-label="blocked" />}{c.getValue()}</span>) }),
  col.accessor('aliases', { header: 'Aliases', cell: (c) => <span className="block max-w-[220px] truncate text-muted" title={c.getValue().join(', ')}>{c.getValue().join(', ') || '—'}</span> }),
  col.accessor('gstin', { header: 'GSTIN', cell: (c) => <Mono>{c.getValue()}</Mono> }),
  col.accessor('vendor_status', { header: 'Status', cell: (c) => <Badge tone={c.getValue() === 'ACTIVE' ? 'approve' : 'reject'}>{c.getValue() === 'ACTIVE' ? 'Approved' : 'Blocked'}</Badge> }),
  col.accessor('payment_terms_days', { header: 'Terms', meta: { align: 'right' }, cell: (c) => `${c.getValue()} days` }),
  col.accessor('currency', { header: 'Currency' }),
  col.display({ id: 'bank', header: 'Bank (masked)', cell: (c) => <span className="text-muted">{c.row.original.bank.bank_name} · <Mono>{c.row.original.bank.account_number_masked}</Mono></span> }),
  col.accessor('po_count', { header: 'POs', meta: { align: 'right' }, cell: (c) => c.getValue() ?? '—' }),
  col.accessor('invoice_count', { header: 'Invoices', meta: { align: 'right' }, cell: (c) => c.getValue() ?? '—' }),
]

export default function Vendors() {
  const navigate = useNavigate()
  const [p, set] = useUrlParams({ q: '', status: '', sort: 'vendor_id', order: 'asc' })
  const params = { q: p.q, status: p.status, sort: p.sort, order: p.order, limit: 500 }
  const vendors = useQuery({ queryKey: ['vendors', params], queryFn: ({ signal }) => api.vendors(params, signal) })
  return (
    <div>
      <PageHeader title="Vendors" description="Trusted vendor master (read-only). Invoices are matched against it; invoice content never changes it, including bank details." />
      <Card>
        <FilterBar>
          <SearchInput value={p.q} onChange={(v) => set({ q: v })} placeholder="Name, alias, GSTIN, city" label="Search vendors" />
          <FilterSelect label="Status" value={p.status} onChange={(v) => set({ status: v })} options={[['', 'All statuses'], ['ACTIVE', 'Approved'], ['BLOCKED', 'Blocked']]} />
        </FilterBar>
        <DataTable data={vendors.data?.items ?? []} columns={columns} loading={vendors.isLoading} error={vendors.error} onRetry={() => vendors.refetch()}
          sort={{ key: p.sort, desc: p.order === 'desc' }} onSortChange={(s) => set({ sort: s.key, order: s.desc ? 'desc' : 'asc' })}
          onRowClick={(v) => navigate(`/vendors/${v.vendor_id}`)} getRowId={(v) => v.vendor_id} caption="Vendors"
          empty={<EmptyState title="No vendors match" />} />
      </Card>
    </div>
  )
}
