import { useQuery } from '@tanstack/react-query'
import { Lock, ShieldAlert } from 'lucide-react'
import { Link, useParams } from 'react-router-dom'
import { Callout, DecisionBadge, EmptyState, ErrorState, LoadingBlock, PageHeader, ReasonCode, ReviewStatusBadge } from '@/components/common'
import { POUtilizationBar } from '@/components/domain/Financials'
import { Badge, Card, CardBody, CardHeader, Dl, Mono } from '@/components/ui/primitives'
import { api, ApiError } from '@/lib/api'
import { formatDate, formatMoney } from '@/lib/format'
import { LEDGER_STATUS_TONE } from '@/lib/labels'
import { PO_STATUS_TONE } from './PurchaseOrders'

export default function VendorDetail() {
  const { vendorId = '' } = useParams()
  const vendor = useQuery({ queryKey: ['vendor', vendorId], queryFn: () => api.vendor(vendorId) })
  const pos = useQuery({ queryKey: ['purchase-orders', 'vendor', vendorId], queryFn: () => api.purchaseOrders({ vendor_id: vendorId, limit: 200, sort: 'po_date', order: 'desc' }) })
  const invoices = useQuery({ queryKey: ['invoices', 'vendor', vendorId], queryFn: () => api.invoices({ vendor_id: vendorId, limit: 15, sort: 'created_at', order: 'desc' }) })
  const reviews = useQuery({ queryKey: ['reviews', 'vendor', vendorId], queryFn: () => api.reviews({ vendor_id: vendorId, status: '', limit: 20 }) })
  if (vendor.isError) return <Card><ErrorState error={vendor.error} title={vendor.error instanceof ApiError && vendor.error.isNotFound ? 'Vendor not found' : undefined} /></Card>
  if (!vendor.data) return <LoadingBlock rows={10} />
  const v = vendor.data
  return (
    <div>
      <PageHeader title={<span className="flex items-center gap-2">{v.legal_name}<Badge tone={v.vendor_status === 'ACTIVE' ? 'approve' : 'reject'}>{v.vendor_status === 'ACTIVE' ? 'Approved' : 'Blocked'}</Badge></span>}
        description={<>{v.vendor_id} · GSTIN <Mono>{v.gstin}</Mono> · {v.city}, {v.state}</>} />
      {v.vendor_status === 'BLOCKED' && <div className="mb-4"><Callout tone="reject" icon={ShieldAlert} title="Blocked vendor">{v.status_reason || 'Invoices from this vendor are rejected by policy.'}</Callout></div>}
      <div className="grid gap-4 xl:grid-cols-3">
        <Card>
          <CardHeader title="Identity" />
          <CardBody><Dl cols={1} items={[
            ['Legal name', v.legal_name], ['Aliases', v.aliases.join(', ') || '—'], ['GSTIN', <Mono>{v.gstin}</Mono>], ['PAN', <Mono>{v.pan}</Mono>],
            ['Address', v.address_lines.join(', ')], ['State code', v.state_code], ['Approved since', formatDate(v.approved_date)],
            ['Payment terms', `${v.payment_terms_days} days · ${v.currency}`], ['Contact on file', v.email],
          ]} /></CardBody>
        </Card>
        <Card>
          <CardHeader title="Banking (verified master)" icon={<Lock className="h-4 w-4 text-muted" />} />
          <CardBody className="space-y-3">
            <Dl cols={1} items={[['Bank', v.bank.bank_name], ['Account', <Mono>{v.bank.account_number_masked}</Mono>], ['IFSC', <Mono>{v.bank.ifsc}</Mono>],
              ['Account holder', v.bank.account_holder], ['Last verified', formatDate(v.bank.last_verified_at)]]} />
            <p className="text-xs text-muted">Read-only. An invoice showing different bank details is held for call-back verification; the master is never updated from an invoice.</p>
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Historical exceptions" description="Review cases for this vendor" />
          {reviews.isLoading ? <LoadingBlock /> : (reviews.data?.items.length ?? 0) === 0 ? <EmptyState title="No review cases" /> : (
            <ul className="divide-y divide-line">{reviews.data!.items.map((r) => (
              <li key={r.review_id}><Link to={`/reviews/${r.review_id}`} className="flex flex-wrap items-center gap-2 px-4 py-2 text-[13px] hover:bg-slate-50">
                <span className="font-medium">{r.invoice_number ?? '—'}</span><ReasonCode code={r.primary_reason_code} /><span className="ml-auto"><ReviewStatusBadge status={r.status} /></span>
              </Link></li>))}</ul>
          )}
        </Card>
      </div>
      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader title="Purchase orders" description={`${pos.data?.total ?? 0} orders`} />
          {pos.isLoading ? <LoadingBlock /> : (pos.data?.items.length ?? 0) === 0 ? <EmptyState title="No purchase orders" /> : (
            <ul className="divide-y divide-line">{pos.data!.items.map((p) => (
              <li key={p.po_id}><Link to={`/purchase-orders/${p.po_id}`} className="flex flex-wrap items-center gap-3 px-4 py-2.5 text-[13px] hover:bg-slate-50">
                <span className="w-20 font-medium">{p.po_id}</span><span className="min-w-0 flex-1 truncate text-muted">{p.description}</span>
                <Badge tone={PO_STATUS_TONE[p.po_status] ?? 'neutral'}>{p.po_status.replace('_', ' ')}</Badge>
                <POUtilizationBar compact authorised={p.authorized_subtotal} committed={p.committed_amount} />
              </Link></li>))}</ul>
          )}
        </Card>
        <Card>
          <CardHeader title="Recent invoices" description="Latest ledger rows" />
          {invoices.isLoading ? <LoadingBlock /> : (invoices.data?.items.length ?? 0) === 0 ? <EmptyState title="No invoices" /> : (
            <ul className="divide-y divide-line">{invoices.data!.items.map((i) => (
              <li key={i.invoice_id}><Link to={`/invoices/${i.invoice_id}`} className="flex flex-wrap items-center gap-3 px-4 py-2.5 text-[13px] hover:bg-slate-50">
                <span className="font-medium">{i.invoice_number_raw ?? i.invoice_id}</span><span className="text-muted">{formatDate(i.invoice_date)}</span>
                <span className="num ml-auto">{formatMoney(i.total_amount, i.currency)}</span>
                {i.decision ? <DecisionBadge decision={i.decision} /> : <Badge tone={LEDGER_STATUS_TONE[i.status] ?? 'neutral'}>{i.status}</Badge>}
              </Link></li>))}</ul>
          )}
        </Card>
      </div>
    </div>
  )
}
