import { Calculator } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Callout, ErrorState, JsonBlock, LoadingBlock, PageHeader, usePolicy } from '@/components/common'
import { Badge, Card, CardBody, CardHeader, Input, Label, Mono } from '@/components/ui/primitives'
import { formatDate, formatDateTime, formatMoney, humanize } from '@/lib/format'
import type { Json, JsonObject } from '@/lib/types'

const obj = (v: Json | undefined): JsonObject => (v && typeof v === 'object' && !Array.isArray(v) ? v : {})
const txt = (v: Json | undefined): string => (v === null || v === undefined ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v))
const sevTone = (s: string) => (s === 'REJECT' ? 'reject' : s === 'HOLD' ? 'hold' : s === 'APPROVE_WITH_NOTE' ? 'note' : 'approve') as 'reject' | 'hold' | 'note' | 'approve'

function Section({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return <Card><CardHeader title={title} description={description} /><CardBody className="space-y-3 text-[13px]">{children}</CardBody></Card>
}

function Rules({ data, skip = [] }: { data: JsonObject; skip?: string[] }) {
  return (
    <dl className="divide-y divide-line rounded-md border border-line">
      {Object.entries(data).filter(([k]) => !skip.includes(k)).map(([k, v]) => (
        <div key={k} className="grid min-w-0 gap-1 px-3 py-2 sm:grid-cols-[minmax(0,200px)_minmax(0,1fr)]">
          <dt className="font-medium text-ink">{humanize(k)}</dt>
          <dd className="min-w-0 break-words text-muted [overflow-wrap:anywhere]">{Array.isArray(v) ? v.map(txt).join(', ') : typeof v === 'object' && v ? <Rules data={v} /> : txt(v)}</dd>
        </div>
      ))}
    </dl>
  )
}

function Threshold({ label, value, unit }: { label: string; value: Json | undefined; unit: string }) {
  return (
    <div className="rounded-md border border-line px-3 py-2">
      <p className="text-xs text-muted">{label}</p>
      <p className="num text-lg font-semibold">{unit === '₹' ? formatMoney(txt(value)) : `${txt(value)}${unit}`}</p>
    </div>
  )
}

function ToleranceCalculator({ tol }: { tol: JsonObject }) {
  const amt = obj(tol.invoice_amount)
  const pct = Number(txt(amt.max_pct)), abs = Number(txt(amt.max_abs_inr))
  const [expected, setExpected] = useState('100000')
  const [invoiced, setInvoiced] = useState('101500')
  const e = Number(expected), i = Number(invoiced)
  const valid = Number.isFinite(e) && Number.isFinite(i) && e > 0
  const allowed = valid ? Math.min((e * pct) / 100, abs) : 0
  const variance = valid ? i - e : 0
  const pass = valid && Math.abs(variance) <= allowed + 1e-9
  return (
    <Section title="Amount tolerance calculator" description="Applies only the configured invoice-amount tolerance. It is not an invoice decision: the full decision evaluates 40+ rules.">
      <div className="grid gap-3 sm:grid-cols-2">
        <div><Label htmlFor="exp">Expected amount (billed qty × PO price, ₹)</Label><Input id="exp" inputMode="decimal" value={expected} onChange={(x) => setExpected(x.target.value)} /></div>
        <div><Label htmlFor="inv">Invoice subtotal ex-GST (₹)</Label><Input id="inv" inputMode="decimal" value={invoiced} onChange={(x) => setInvoiced(x.target.value)} /></div>
      </div>
      {valid ? (
        <Callout tone={pass ? 'approve' : 'hold'} icon={Calculator} title={pass ? 'Within the amount tolerance' : 'Exceeds the amount tolerance (AMOUNT_VARIANCE_EXCEEDED)'}>
          Variance {formatMoney(variance.toFixed(2), 'INR', { signed: true })} ({((variance / e) * 100).toFixed(2)}%). Allowed = min({pct}% × {formatMoney(e.toFixed(2))}, {formatMoney(abs.toFixed(2))}) = <b>{formatMoney(allowed.toFixed(2))}</b>. Limits are inclusive.
        </Callout>
      ) : <p className="text-muted">Enter positive amounts.</p>}
    </Section>
  )
}

export default function Policy() {
  const q = usePolicy()
  const [raw, setRaw] = useState(false)
  if (q.isError) return <Card><ErrorState error={q.error} onRetry={() => q.refetch()} /></Card>
  if (!q.data) return <LoadingBlock rows={10} />
  const p = q.data.policy
  const tol = obj(p.tolerances)
  const mf = obj(p.mandatory_fields)
  const vv = obj(p.vendor_validation)
  const tax = obj(p.tax)
  const dup = obj(p.duplicate_detection)
  const pb = obj(p.partial_billing)
  const codes = Array.isArray(p.reason_codes) ? p.reason_codes.map(obj) : []
  return (
    <div>
      <PageHeader title="Business policy" description="The AP policy the decision engine applies, read live from the policy file. Read-only in this workspace."
        meta={<><Badge tone="info">Version {q.data.policy_version}</Badge><span className="text-xs text-muted">SHA-256 <Mono>{q.data.policy_sha256.slice(0, 16)}…</Mono> · as of {formatDate(txt(p.as_of_date))} · loaded {formatDateTime(q.data.loaded_at)} · {q.data.source}</span></>} />
      <div className="grid gap-4 xl:grid-cols-2">
        <Section title="Decision priority" description="The final decision is the highest-severity finding">
          <div className="flex flex-wrap items-center gap-2">{(Array.isArray(p.decision_priority) ? p.decision_priority : []).map((d, i, a) => (
            <span key={String(d)} className="flex items-center gap-2"><Badge tone={sevTone(String(d))}>{humanize(String(d))}</Badge>{i < a.length - 1 && <span className="text-subtle">›</span>}</span>))}</div>
          <Rules data={obj(p.decision_rules)} />
        </Section>
        <Section title="Mandatory fields" description={`Missing → ${txt(mf.on_missing)}`}>
          <div className="flex flex-wrap gap-1.5">{(Array.isArray(mf.fields) ? mf.fields : []).map((f) => <Badge key={String(f)} tone="neutral">{humanize(String(f))}</Badge>)}</div>
          <Rules data={mf} skip={['fields', 'on_missing']} />
        </Section>
        <Section title="Price, quantity and amount tolerances" description={txt(tol.boundary_rule)}>
          <div className="grid gap-2 sm:grid-cols-3">
            <Threshold label="Unit price (max %)" value={obj(tol.unit_price).max_pct} unit="%" />
            <Threshold label="Unit price impact (max)" value={obj(tol.unit_price).max_abs_impact_inr} unit="₹" />
            <Threshold label="Cumulative quantity overage" value={obj(tol.quantity).max_cumulative_overage_pct} unit="%" />
            <Threshold label="Invoice amount (max %)" value={obj(tol.invoice_amount).max_pct} unit="%" />
            <Threshold label="Invoice amount (max abs.)" value={obj(tol.invoice_amount).max_abs_inr} unit="₹" />
            <Threshold label="Arithmetic rounding" value={tol.arithmetic_rounding_inr} unit="₹" />
          </div>
          <Rules data={{ unit_price: txt(obj(tol.unit_price).formula), quantity: txt(obj(tol.quantity).formula), invoice_amount: txt(obj(tol.invoice_amount).formula),
            cumulative_authorisation: txt(obj(tol.cumulative_po_amount).formula), cumulative_note: txt(obj(tol.cumulative_po_amount).note) }} />
        </Section>
        <ToleranceCalculator tol={tol} />
        <Section title="Tax treatment" description={`Standard GST rate ${txt(tax.standard_rate_pct)}%`}><Rules data={tax} skip={['standard_rate_pct', 'codes']} /></Section>
        <Section title="Vendor restrictions and bank verification"><Rules data={vv} /></Section>
        <Section title="PO restrictions"><Rules data={obj(p.po_validation)} /></Section>
        <Section title="Missing PO references"><Rules data={obj(p.po_matching_without_reference)} /></Section>
        <Section title="Duplicate rules"><Rules data={dup} /></Section>
        <Section title="Partial billing and cumulative authorisation"><Rules data={pb} /></Section>
        <Section title="Bundled invoices"><Rules data={obj(p.bundled_invoices)} /></Section>
        <Section title="Approval limits">
          <Threshold label="Auto-approval limit (grand total)" value={obj(p.approval_limits).auto_approve_max_grand_total_inr} unit="₹" />
          <Rules data={obj(p.approval_limits)} skip={['auto_approve_max_grand_total_inr']} />
        </Section>
      </div>
      <Card className="mt-4">
        <CardHeader title="Reason codes" description={`${codes.length} codes defined by the policy`} />
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-[13px]">
            <thead><tr className="border-b border-line bg-slate-50/80 text-left text-[11.5px] uppercase tracking-wide text-muted"><th className="px-3 py-2">Code</th><th className="px-3 py-2">Outcome</th><th className="px-3 py-2">Meaning</th></tr></thead>
            <tbody>{codes.map((c) => (
              <tr key={txt(c.code)} className="border-b border-line last:border-0">
                <td className="px-3 py-2 font-mono text-xs">{txt(c.code)}</td>
                <td className="px-3 py-2"><Badge tone={sevTone(txt(c.severity))}>{humanize(txt(c.severity))}</Badge></td>
                <td className="px-3 py-2 text-muted">{txt(c.description)}</td>
              </tr>))}</tbody>
          </table>
        </div>
      </Card>
      <Card className="mt-4">
        <CardHeader title="Raw policy file" description="Exactly as loaded" actions={<button type="button" className="text-xs font-medium text-brand-600 hover:underline" onClick={() => setRaw((r) => !r)} aria-expanded={raw}>{raw ? 'Hide' : 'Show'} JSON</button>} />
        {raw && <CardBody><JsonBlock value={p} className="max-h-[600px]" /></CardBody>}
      </Card>
    </div>
  )
}
