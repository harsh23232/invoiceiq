import { AlertTriangle, CheckCircle2 } from 'lucide-react'
import type { ReactNode } from 'react'
import { cn, formatMoney, formatPercent, formatQty, humanize, toNumber } from '@/lib/format'
import type { DecisionOutcome, Json, POMatching, RuleResult } from '@/lib/types'
import { Callout, Money } from '../common'
import { Badge, Progress } from '../ui/primitives'

const rule = (rules: RuleResult[], id: string) => rules.find((r) => r.rule_id === id)

function threshold(r: RuleResult | undefined, key: string): string | null {
  const t = r?.threshold
  if (t && typeof t === 'object' && !Array.isArray(t)) {
    const v = (t as Record<string, Json>)[key]
    return v === null || v === undefined ? null : String(v)
  }
  return null
}

/** Printed vs independently calculated vs PO-authorised amounts. Nothing is corrected. */
export function FinancialComparison({ d }: { d: DecisionOutcome }) {
  const fc = d.financial_comparison
  const p = fc.printed, c = fc.calculated, a = fc.authorised
  const tol = rule(d.validation_results, 'R-TOL-02')
  const grand = rule(d.validation_results, 'R-ARI-03')
  const diff = (x: string | boolean | null | undefined, y: string | null | undefined) =>
    typeof x === 'string' && y ? toNumber(x) - toNumber(y) : null
  const rows: [string, string | boolean | null | undefined, string | null | undefined, string | null | undefined, ReactNode?][] = [
    ['Sum of line amounts', p.sum_of_line_amounts, null, null],
    ['Subtotal (taxable value)', p.subtotal, c.taxable_value, a.expected_subtotal],
    ['GST', p.gst_total ?? p.gst_components_sum, c.gst_at_printed_rates, a.gst_at_po_rates],
    ['Grand total', p.grand_total, c.grand_total, a.expected_total],
  ]
  const variance = d.metrics.amount_variance_percent
  const allowed = threshold(tol, 'allowed_inr')
  return (
    <div className="space-y-4">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[560px] text-[13px]">
          <thead>
            <tr className="border-b border-line text-left text-[11.5px] uppercase tracking-wide text-muted">
              <th className="py-2 pr-3 font-semibold">Amount</th>
              <th className="py-2 pr-3 text-right font-semibold">Printed on invoice</th>
              <th className="py-2 pr-3 text-right font-semibold">Independently calculated</th>
              <th className="py-2 text-right font-semibold">Authorised by PO</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([label, pv, cv, av]) => {
              const dlt = diff(pv, cv)
              const off = dlt !== null && Math.abs(dlt) > 1
              return (
                <tr key={label} className="border-b border-line last:border-0">
                  <td className="py-2 pr-3 text-muted">{label}</td>
                  <td className={cn('num py-2 pr-3 text-right', off && 'font-semibold text-reject')}>{typeof pv === 'string' ? formatMoney(pv) : '—'}</td>
                  <td className="num py-2 pr-3 text-right">{cv ? formatMoney(cv) : '—'}</td>
                  <td className="num py-2 text-right">{av ? formatMoney(av) : '—'}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {grand && grand.status === 'FAIL' && (
        <Callout tone="reject" title="Printed total does not reconcile">{grand.message}</Callout>
      )}
      {fc.tax_basis.prices_include_gst && (
        <Callout tone="note" title="Prices were printed inclusive of GST">
          Taxable value = gross ÷ (1 + GST rate), rounded to paise, using the PO line's GST rate (or the rate printed on the invoice).
          {fc.lines.flatMap((l) => l.notes).slice(0, 3).map((n, i) => <span key={i} className="mt-1 block font-mono text-xs">{n}</span>)}
          AP books the taxable value <b><Money value={c.taxable_value} /></b>, not the gross.
        </Callout>
      )}
      <div className="grid gap-3 sm:grid-cols-3">
        <Stat label="Amount variance vs PO" value={variance !== null && variance !== undefined ? formatPercent(variance) : '—'}
          sub={tol ? (tol.status === 'PASS' ? 'within tolerance' : tol.status === 'FAIL' ? 'exceeds tolerance' : humanize(tol.status)) : undefined}
          ok={tol ? tol.status === 'PASS' : undefined} />
        <Stat label="Allowed variance" value={allowed ? formatMoney(allowed) : '—'}
          sub={tol ? `min(${threshold(tol, 'max_pct')}% of expected, ${formatMoney(threshold(tol, 'max_abs_inr'))})` : 'not evaluated'} />
        <Stat label="Unit price variance (max)" value={formatPercent(d.metrics.unit_price_variance_percent)}
          sub={rule(d.validation_results, 'R-TOL-01')?.message} ok={rule(d.validation_results, 'R-TOL-01')?.status === 'PASS' ? true : rule(d.validation_results, 'R-TOL-01')?.status === 'FAIL' ? false : undefined} />
      </div>
      <p className="text-xs text-muted">{fc.note} GST components: {fc.tax_basis.components.length
        ? fc.tax_basis.components.map((x) => `${x.type ?? '?'} ${x.rate ? `${x.rate}%` : ''} ${formatMoney(x.amount)}`).join(' · ') : 'none shown'}.</p>
    </div>
  )
}

function Stat({ label, value, sub, ok }: { label: string; value: ReactNode; sub?: ReactNode; ok?: boolean }) {
  return (
    <div className="rounded-md border border-line px-3 py-2">
      <p className="flex items-center gap-1.5 text-xs text-muted">
        {ok === true && <CheckCircle2 className="h-3.5 w-3.5 text-approve" aria-label="pass" />}
        {ok === false && <AlertTriangle className="h-3.5 w-3.5 text-reject" aria-label="fail" />}
        {label}
      </p>
      <p className="num mt-0.5 text-[15px] font-semibold">{value}</p>
      {sub && <p className="mt-0.5 text-xs text-muted">{sub}</p>}
    </div>
  )
}

/** Invoice lines against the PO lines they matched, with cumulative quantities from the ledger. */
export function LineItemComparison({ d, matching }: { d: DecisionOutcome; matching: POMatching | null }) {
  const lines = d.financial_comparison.lines
  const proj = Object.fromEntries(d.cumulative_billing.lines.map((l) => [l.po_line_id, l]))
  const poLine = (id: string | null) => matching?.line_matches.find((m) => m.po_line_id === id)?.po
  const bundled = matching?.matching_mode === 'BUNDLED_SCOPE' || Boolean(matching?.bundled_scope)
  return (
    <div className="space-y-3">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[1080px] text-[12.5px]">
          <thead>
            <tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-muted">
              <th className="py-2 pr-2 font-semibold">#</th>
              <th className="py-2 pr-2 font-semibold">Invoice item</th>
              <th className="py-2 pr-2 font-semibold">Matched PO line</th>
              <th className="py-2 pr-2 text-right font-semibold">Invoiced qty</th>
              <th className="py-2 pr-2 text-right font-semibold">Ordered</th>
              <th className="py-2 pr-2 text-right font-semibold">Billed before</th>
              <th className="py-2 pr-2 text-right font-semibold">Remaining after</th>
              <th className="py-2 pr-2 text-right font-semibold">Invoice price</th>
              <th className="py-2 pr-2 text-right font-semibold">PO price</th>
              <th className="py-2 pr-2 text-right font-semibold">Price var.</th>
              <th className="py-2 pr-2 text-right font-semibold">Qty overage</th>
              <th className="py-2 pr-2 text-right font-semibold">GST</th>
              <th className="py-2 font-semibold">Status</th>
            </tr>
          </thead>
          <tbody>
            {lines.map((l) => {
              const pr = l.po_line_id ? proj[l.po_line_id] : undefined
              const po = poLine(l.po_line_id)
              const priceBad = l.within_tolerance === false
              const qtyBad = pr ? !pr.within_limit : false
              return (
                <tr key={l.invoice_line_no} className={cn('border-b border-line align-top last:border-0', (priceBad || qtyBad) && 'bg-reject-bg/40')}>
                  <td className="num py-2 pr-2 text-muted">{l.invoice_line_no}</td>
                  <td className="max-w-[220px] py-2 pr-2">{l.description ?? '—'}</td>
                  <td className="max-w-[220px] py-2 pr-2">
                    {l.po_line_id ? <><span className="font-mono text-[11.5px] text-muted">{l.po_line_id}</span><br />{po && typeof po.description === 'string' ? po.description : ''}</>
                      : <span className="text-reject">{bundled ? 'Bundled (see scope check)' : 'No matching PO line'}</span>}
                  </td>
                  <td className="num py-2 pr-2 text-right">{formatQty(l.quantity)}</td>
                  <td className="num py-2 pr-2 text-right">{pr ? formatQty(pr.ordered_quantity) : '—'}</td>
                  <td className="num py-2 pr-2 text-right">{pr ? formatQty(pr.committed_quantity_before) : '—'}</td>
                  <td className={cn('num py-2 pr-2 text-right', qtyBad && 'font-semibold text-reject')}>{pr ? formatQty(pr.remaining_quantity_after) : '—'}</td>
                  <td className="num py-2 pr-2 text-right">
                    {formatMoney(l.unit_price_ex_gst ?? l.unit_price_printed)}
                    {l.gst_rate_source && l.gst_rate_source !== 'NOT_NEEDED' && <span className="block text-[11px] text-muted">printed {formatMoney(l.unit_price_printed)} incl. GST</span>}
                  </td>
                  <td className="num py-2 pr-2 text-right">{formatMoney(l.po_unit_price)}</td>
                  <td className={cn('num py-2 pr-2 text-right', priceBad && 'font-semibold text-reject')}>{formatPercent(l.unit_price_variance_pct)}</td>
                  <td className={cn('num py-2 pr-2 text-right', qtyBad && 'font-semibold text-reject')}>{pr ? formatPercent(pr.overage_percent) : '—'}</td>
                  <td className="num py-2 pr-2 text-right">{po && typeof po.tax_rate === 'string' ? `${po.tax_rate}%` : l.gst_rate_used ? `${l.gst_rate_used}%` : '—'}</td>
                  <td className="py-2">
                    {!l.po_line_id ? <Badge tone={bundled ? 'neutral' : 'reject'}>{bundled ? 'Header level' : 'Unmatched'}</Badge>
                      : priceBad || qtyBad ? <Badge tone="reject">Outside tolerance</Badge>
                        : l.within_tolerance === null && !pr ? <Badge tone="neutral">Not evaluated</Badge>
                          : <Badge tone="approve">Within limits</Badge>}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {lines.length === 0 && <p className="text-sm text-muted">No line items were extracted, so lines could not be compared.</p>}
      {bundled && <BundledScope d={d} matching={matching} />}
    </div>
  )
}

function BundledScope({ d, matching }: { d: DecisionOutcome; matching: POMatching | null }) {
  const scope = matching?.bundled_scope as Record<string, Json> | null | undefined
  const alloc = d.cumulative_billing.allocation
  if (!scope) return null
  const checks: [string, string][] = [['scope_covers_all_remaining_lines', 'Scope alias covers every remaining PO line'],
    ['period_matches', 'Service period equals the PO lines'], ['hsn_matches', 'HSN/SAC equals every PO line'],
    ['amount_equals_remaining', 'Amount equals the remaining PO subtotal']]
  return (
    <div className="rounded-md border border-line p-3">
      <p className="text-sm font-medium">Bundled invoice: scope compatibility</p>
      <ul className="mt-2 grid gap-1.5 text-[13px] sm:grid-cols-2">
        {checks.map(([k, label]) => (
          <li key={k} className="flex items-center gap-2">
            {scope[k] ? <CheckCircle2 className="h-4 w-4 text-approve" aria-label="passed" /> : <AlertTriangle className="h-4 w-4 text-reject" aria-label="failed" />}
            {label}
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs text-muted">
        Aliases found: {Array.isArray(scope.scope_aliases_found) && scope.scope_aliases_found.length ? scope.scope_aliases_found.join(', ') : 'none'} ·
        period {String(scope.invoice_period ?? '—')} · remaining PO subtotal {formatMoney(String(scope.remaining_po_subtotal ?? ''))}
      </p>
      {alloc.length > 0 ? (
        <p className="mt-2 text-xs text-muted">Recorded allocation ({humanize(alloc[0].method)}): {alloc.map((x) => `${x.po_line_id} ${formatMoney(x.subtotal)}`).join(' · ')}.
          This is the policy's only allowed split (each remaining PO line at its remaining quantity and PO price); no other allocation is invented.</p>
      ) : <p className="mt-2 text-xs text-muted">No allocation was recorded: a bundled amount is never split across PO lines unless every scope check passes.</p>}
    </div>
  )
}

export function POUtilizationBar({ authorised, committed, compact }: { authorised: string; committed: string; compact?: boolean }) {
  const a = toNumber(authorised), c = toNumber(committed)
  const pct = a > 0 ? (c / a) * 100 : 0
  const tone = pct > 100 ? 'reject' : pct >= 100 ? 'approve' : pct > 0 ? 'info' : 'neutral'
  return (
    <div className={cn('min-w-[120px]', compact ? 'w-32' : 'w-full')}>
      <Progress value={pct} tone={tone} label={`${pct.toFixed(1)}% of PO authorisation committed`} />
      <p className="num mt-1 text-[11px] text-muted">{pct.toFixed(1)}% used{pct > 100 && ' (tolerance band)'}</p>
    </div>
  )
}
