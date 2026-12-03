import { useQuery } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { Callout, DecisionBadge, EmptyState, ErrorState, LoadingBlock, Money, PageHeader, usePolicy } from '@/components/common'
import { POUtilizationBar } from '@/components/domain/Financials'
import { Badge, Card, CardBody, CardHeader, Dl } from '@/components/ui/primitives'
import { api, ApiError } from '@/lib/api'
import { cn, formatDate, formatDateTime, formatMoney, formatQty, toNumber } from '@/lib/format'
import { LEDGER_STATUS_TONE } from '@/lib/labels'
import { PO_STATUS_TONE } from './PurchaseOrders'

export default function PODetail() {
  const { poId = '' } = useParams()
  const po = useQuery({ queryKey: ['purchase-order', poId], queryFn: () => api.purchaseOrder(poId) })
  const policy = usePolicy()
  const invoices = useQuery({ queryKey: ['invoices', 'po', poId], queryFn: () => api.invoices({ po_id: poId, limit: 200, sort: 'created_at', order: 'desc' }) })
  if (po.isError) return <Card><ErrorState error={po.error} onRetry={() => po.refetch()} title={po.error instanceof ApiError && po.error.isNotFound ? 'Purchase order not found' : undefined} /></Card>
  if (!po.data) return <LoadingBlock rows={10} />
  const p = po.data
  const auth = toNumber(p.authorized_subtotal), committed = toNumber(p.committed_amount)
  const amountTol = (policy.data?.policy?.tolerances as { invoice_amount?: { max_pct?: string; max_abs_inr?: string } } | undefined)?.invoice_amount
  const bandPct = Number(amountTol?.max_pct ?? NaN), bandAbs = Number(amountTol?.max_abs_inr ?? NaN)
  const band = Number.isFinite(bandPct) && Number.isFinite(bandAbs) ? Math.min((auth * bandPct) / 100, bandAbs) : null
  return (
    <div>
      <PageHeader title={<span className="flex items-center gap-2">{p.po_id}<Badge tone={PO_STATUS_TONE[p.po_status] ?? 'neutral'}>{p.po_status.replace('_', ' ')}</Badge></span>}
        description={<>{p.description} · <Link className="text-brand-600 hover:underline" to={`/vendors/${p.vendor_id}`}>{p.vendor_name}</Link></>} />
      {p.status_reason && <div className="mb-4"><Callout tone={p.po_status === 'CANCELLED' ? 'reject' : 'hold'} title="Status note">{p.status_reason}</Callout></div>}
      <div className="grid gap-4 xl:grid-cols-3">
        <Card className="xl:col-span-2">
          <CardHeader title="Authorisation and utilisation" description="Committed = approved + paid invoices (ex-GST), derived from the ledger" />
          <CardBody className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-4">
              <Figure label="Authorised (ex-GST)" value={<Money value={p.authorized_subtotal} />} />
              <Figure label="Committed" value={<Money value={p.committed_amount} />} />
              <Figure label="Remaining authorisation" value={<Money value={p.remaining_authorization} className={cn(toNumber(p.remaining_authorization) < 0 && 'text-hold')} />} />
              <Figure label="Available to bill" value={<Money value={p.available_balance} />} sub={['CLOSED', 'CANCELLED'].includes(p.po_status) ? 'closed: no authorisation remains' : undefined} />
            </div>
            <POUtilizationBar authorised={p.authorized_subtotal} committed={p.committed_amount} />
            {band !== null && <p className="text-xs text-muted">Cumulative billing may exceed the authorisation by at most one tolerance band per PO lifetime: min({bandPct}% of the PO, {formatMoney(bandAbs.toFixed(2))}) = {formatMoney(band.toFixed(2))}, from the business policy.
              {committed > auth && ` ${formatMoney((committed - auth).toFixed(2))} of the band is used.`}</p>}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Purchase order" />
          <CardBody><Dl cols={1} items={[
            ['Vendor', <Link className="text-brand-600 hover:underline" to={`/vendors/${p.vendor_id}`}>{p.vendor.legal_name} ({p.vendor_id})</Link>],
            ['PO date', formatDate(p.po_date)], ['Department · cost centre', `${p.department} · ${p.cost_center}`], ['Requester', p.requester],
            ['GST (authorised)', <Money value={p.authorized_tax} />], ['Total incl. GST', <Money value={p.authorized_total} />],
            ['Partial billing', p.partial_billing_allowed ? 'Allowed' : 'Not allowed (one invoice must bill the full PO)'],
          ]} /></CardBody>
        </Card>
      </div>

      <Card className="mt-4">
        <CardHeader title="Line items" description="Billed quantities come from approved/paid ledger lines" />
        <div className="overflow-x-auto">
          <table className="w-full min-w-[860px] text-[13px]">
            <thead><tr className="border-b border-line bg-slate-50/80 text-left text-[11.5px] uppercase tracking-wide text-muted">
              <th className="px-3 py-2">#</th><th className="px-3 py-2">Item</th><th className="px-3 py-2">Description</th>
              <th className="px-3 py-2 text-right">Ordered</th><th className="px-3 py-2 text-right">Billed</th><th className="px-3 py-2 text-right">Remaining</th>
              <th className="px-3 py-2 text-right">Unit price</th><th className="px-3 py-2 text-right">GST</th><th className="px-3 py-2 text-right">Authorised</th>
              <th className="px-3 py-2">Billing</th></tr></thead>
            <tbody>{p.lines.map((l) => {
              const pct = toNumber(l.ordered_quantity) ? (toNumber(l.committed_quantity) / toNumber(l.ordered_quantity)) * 100 : 0
              return (
                <tr key={l.po_line_id} className="border-b border-line last:border-0">
                  <td className="num px-3 py-2 text-muted">{l.line_no}</td><td className="px-3 py-2 font-mono text-xs">{l.item_code}</td>
                  <td className="px-3 py-2">{l.description}<span className="block text-xs text-muted">HSN/SAC {l.hsn_sac} · {l.unit_of_measure}</span></td>
                  <td className="num px-3 py-2 text-right">{formatQty(l.ordered_quantity)}</td>
                  <td className="num px-3 py-2 text-right">{formatQty(l.committed_quantity)}</td>
                  <td className={cn('num px-3 py-2 text-right', toNumber(l.remaining_quantity) < 0 && 'text-hold')}>{formatQty(l.remaining_quantity)}</td>
                  <td className="num px-3 py-2 text-right">{formatMoney(l.unit_price)}</td><td className="num px-3 py-2 text-right">{l.tax_rate}%</td>
                  <td className="num px-3 py-2 text-right">{formatMoney(l.line_subtotal)}</td>
                  <td className="w-36 px-3 py-2"><div className="h-1.5 rounded-full bg-slate-200"><div className={cn('h-full rounded-full', pct >= 100 ? 'bg-approve' : 'bg-brand-600')} style={{ width: `${Math.min(100, pct)}%` }} /></div>
                    <span className="num text-[11px] text-muted">{pct.toFixed(0)}%</span></td>
                </tr>)
            })}</tbody>
          </table>
        </div>
      </Card>

      <Card className="mt-4">
        <CardHeader title="Linked invoices" description="Only APPROVED and PAID rows consume authorisation" />
        {invoices.isLoading ? <LoadingBlock /> : (invoices.data?.items.length ?? 0) === 0 ? <EmptyState title="No invoices against this PO yet" /> : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] text-[13px]">
              <thead><tr className="border-b border-line bg-slate-50/80 text-left text-[11.5px] uppercase tracking-wide text-muted">
                <th className="px-3 py-2">Invoice</th><th className="px-3 py-2">Date</th><th className="px-3 py-2 text-right">Subtotal (ex-GST)</th>
                <th className="px-3 py-2">Outcome</th><th className="px-3 py-2">Authorisation</th><th className="px-3 py-2">Processed</th><th className="px-3 py-2">Run</th></tr></thead>
              <tbody>{invoices.data!.items.map((i) => (
                <tr key={i.invoice_id} className="border-b border-line last:border-0">
                  <td className="px-3 py-2"><Link className="font-medium text-brand-600 hover:underline" to={`/invoices/${i.invoice_id}`}>{i.invoice_number_raw ?? i.invoice_id}</Link></td>
                  <td className="px-3 py-2">{formatDate(i.invoice_date)}</td>
                  <td className="num px-3 py-2 text-right">{formatMoney(i.subtotal)}</td>
                  <td className="px-3 py-2">{i.decision ? <DecisionBadge decision={i.decision} /> : <Badge tone={LEDGER_STATUS_TONE[i.status] ?? 'neutral'}>{i.status}</Badge>}</td>
                  <td className="px-3 py-2">{i.consumes_po_balance ? <Badge tone="approve">Consumes</Badge> : <Badge tone="neutral">Not consumed</Badge>}</td>
                  <td className="px-3 py-2 text-muted">{i.origin === 'SEED_HISTORY' ? 'historical' : formatDateTime(i.processed_at)}</td>
                  <td className="px-3 py-2">{i.run_id ? <Link className="font-mono text-xs text-brand-600 hover:underline" to={`/runs/${i.run_id}`}>{i.run_id.slice(0, 8)}</Link> : '—'}</td>
                </tr>))}</tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}

function Figure({ label, value, sub }: { label: string; value: React.ReactNode; sub?: string }) {
  return (
    <div className="rounded-md border border-line px-3 py-2">
      <p className="text-xs text-muted">{label}</p>
      <p className="num mt-0.5 text-[16px] font-semibold">{value}</p>
      {sub && <p className="text-[11px] text-muted">{sub}</p>}
    </div>
  )
}
