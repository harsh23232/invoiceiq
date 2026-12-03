import { useQuery } from '@tanstack/react-query'
import { Printer } from 'lucide-react'
import { useEffect } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ErrorState, LoadingBlock } from '@/components/common'
import { Button } from '@/components/ui/primitives'
import { api } from '@/lib/api'
import { formatDate, formatDateTime, formatDuration, formatMoney, humanize } from '@/lib/format'
import { DECISION_META } from '@/lib/labels'
import { useReasonDescriptions } from '@/components/common'

/** Printable decision report (browser "Save as PDF"). Built only from the persisted decision record. */
export default function RunReport() {
  const { runId = '' } = useParams()
  const run = useQuery({ queryKey: ['run', runId], queryFn: () => api.run(runId) })
  const desc = useReasonDescriptions()
  useEffect(() => { document.title = `InvoiceIQ decision report ${runId.slice(0, 8)}` }, [runId])
  if (run.isError) return <div className="p-6"><ErrorState error={run.error} /></div>
  if (!run.data) return <LoadingBlock rows={10} />
  const r = run.data
  const d = r.decision
  if (!d) {
    return <div className="mx-auto max-w-3xl p-6"><ErrorState title="No decision recorded" error={new Error(`Run status: ${r.status}. A report exists only for runs that reached a committed decision.`)} /></div>
  }
  const m = DECISION_META[d.decision]
  const failed = d.validation_results.filter((x) => x.status === 'FAIL' || x.status === 'WARNING')
  const notEval = d.validation_results.filter((x) => x.status === 'NOT_EVALUATED')
  const fc = d.financial_comparison
  const b = d.po_balance.before, a = d.po_balance.actual_after
  const row = (k: string, v: React.ReactNode) => <tr><th className="w-48 py-1 pr-3 text-left align-top font-medium text-muted">{k}</th><td className="py-1 align-top">{v}</td></tr>
  return (
    <div className="min-h-screen bg-canvas py-6 print:bg-white print:py-0">
      <div className="no-print mx-auto mb-3 flex max-w-[820px] items-center justify-between px-4">
        <Link to={`/runs/${r.run_id}`} className="text-sm text-brand-600 hover:underline">← Back to run</Link>
        <Button variant="primary" onClick={() => window.print()} icon={<Printer className="h-4 w-4" />}>Print / save as PDF</Button>
      </div>
      <article className="print-sheet mx-auto max-w-[820px] rounded-lg border border-line bg-white px-10 py-8 shadow-card">
        <header className="flex items-start justify-between border-b-2 border-brand-800 pb-3">
          <div>
            <p className="text-lg font-semibold text-brand-800">InvoiceIQ</p>
            <p className="text-xs text-muted">Intelligent Accounts Payable Automation · Decision report</p>
          </div>
          <div className="text-right text-xs text-muted">
            <p>Run {r.run_id}</p><p>Decided {formatDateTime(d.processed_at)}</p><p>Policy v{d.policy.version} · {d.policy.sha256.slice(0, 16)}…</p>
          </div>
        </header>

        <section className="mt-4 rounded-md border border-line p-4">
          <p className="text-xs uppercase tracking-wide text-muted">Final decision</p>
          <p className="text-2xl font-semibold">{m.label}</p>
          <p className="mt-1 text-sm">Primary reason: <b className="font-mono text-[13px]">{d.primary_reason_code}</b> — {desc[d.primary_reason_code]?.description ?? humanize(d.primary_reason_code)}</p>
          {d.reason_codes.length > 1 && <p className="mt-1 text-sm">All reason codes: {d.reason_codes.join(', ')}</p>}
          <p className="mt-2 text-sm"><b>Recommended action:</b> {d.next_action}</p>
        </section>

        <h2 className="mt-5 text-sm font-semibold uppercase tracking-wide text-muted">Invoice</h2>
        <table className="mt-1 w-full text-[13px]"><tbody>
          {row('Invoice number', d.invoice.invoice_number_raw ?? 'Not printed')}
          {row('Invoice date', formatDate(d.invoice.invoice_date))}
          {row('Vendor', d.vendor.vendor_id ? `${d.vendor.legal_name} (${d.vendor.vendor_id}) · ${humanize(d.vendor.match_method)}` : `${d.vendor.printed_name ?? '—'} · ${humanize(d.vendor.identity_status)}`)}
          {row('GSTIN', d.vendor.gstin ?? '—')}
          {row('PO reference', `${d.invoice.po_reference_raw ?? 'none printed'} → ${d.purchase_order.po_id ?? (d.purchase_order.suggested_po_id ? `suggested ${d.purchase_order.suggested_po_id}` : d.purchase_order.candidate_po_ids.join(', ') || 'no PO')}`)}
          {row('Invoice amount', `${formatMoney(d.invoice.grand_total, d.invoice.currency)} (subtotal ex-GST ${formatMoney(d.invoice.subtotal_ex_gst)}, GST ${formatMoney(d.invoice.gst_total)})`)}
          {row('Source document', `${r.original_filename ?? '—'} · ${r.extraction_method ?? ''}`)}
          {row('Processing time', formatDuration(r.duration_ms))}
        </tbody></table>

        <h2 className="mt-5 text-sm font-semibold uppercase tracking-wide text-muted">Financial comparison</h2>
        <table className="mt-1 w-full text-[13px]">
          <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1">Amount</th><th className="py-1 text-right">Printed</th><th className="py-1 text-right">Calculated</th><th className="py-1 text-right">Authorised (PO)</th></tr></thead>
          <tbody className="num">
            <tr className="border-b border-line"><td className="py-1">Subtotal / taxable value</td><td className="text-right">{formatMoney(fc.printed.subtotal as string)}</td><td className="text-right">{formatMoney(fc.calculated.taxable_value)}</td><td className="text-right">{formatMoney(fc.authorised.expected_subtotal)}</td></tr>
            <tr className="border-b border-line"><td className="py-1">GST</td><td className="text-right">{formatMoney((fc.printed.gst_total ?? fc.printed.gst_components_sum) as string)}</td><td className="text-right">{formatMoney(fc.calculated.gst_at_printed_rates)}</td><td className="text-right">{formatMoney(fc.authorised.gst_at_po_rates)}</td></tr>
            <tr><td className="py-1">Grand total</td><td className="text-right">{formatMoney(fc.printed.grand_total as string)}</td><td className="text-right">{formatMoney(fc.calculated.grand_total)}</td><td className="text-right">{formatMoney(fc.authorised.expected_total)}</td></tr>
          </tbody>
        </table>
        <p className="mt-1 text-xs text-muted">Unit price variance {d.metrics.unit_price_variance_percent ?? '—'}% · amount variance {d.metrics.amount_variance_percent ?? '—'}% · quantity overage {d.metrics.quantity_variance_percent ?? '—'}% · authorisation overrun {d.metrics.authorization_overrun_percent ?? '—'}%</p>

        <h2 className="mt-5 text-sm font-semibold uppercase tracking-wide text-muted">PO authorisation</h2>
        <table className="mt-1 w-full text-[13px]"><tbody>
          {row('Before', b ? `${b.po_id}: authorised ${formatMoney(b.authorised_subtotal)}, committed ${formatMoney(b.committed)}, available ${formatMoney(b.available_balance)} (${b.po_status})` : 'No confirmed PO')}
          {row('After (recorded)', a ? `committed ${formatMoney(a.committed)}, remaining ${formatMoney(a.remaining_authorisation)} (${a.po_status})` : '—')}
          {row('Commitment', d.decision === 'APPROVE' || d.decision === 'APPROVE_WITH_NOTE' ? `${formatMoney(d.invoice.subtotal_ex_gst)} committed (ex-GST)` : 'None - this decision does not consume PO authorisation')}
        </tbody></table>

        <h2 className="mt-5 text-sm font-semibold uppercase tracking-wide text-muted">Findings ({failed.length})</h2>
        {failed.length === 0 ? <p className="text-sm">No failed checks.</p> : (
          <ul className="mt-1 space-y-1.5 text-[13px]">{failed.map((x) => (
            <li key={x.rule_id}><b>{x.reason_code}</b> ({x.status === 'FAIL' ? 'failed' : 'note'}, {x.rule_id}) — {x.message}</li>))}</ul>
        )}
        {notEval.length > 0 && <p className="mt-2 text-xs text-muted">Not evaluated (never counted as passed): {notEval.map((x) => `${x.rule_id} ${x.name}`).join('; ')}</p>}

        {d.duplicate.matches.length > 0 && (<>
          <h2 className="mt-5 text-sm font-semibold uppercase tracking-wide text-muted">Duplicate evidence</h2>
          <p className="text-[13px]">{humanize(d.duplicate.classification)}: {d.duplicate.matches.map((x) => `${x.invoice_number_raw ?? x.invoice_id} (${x.status}, ${formatDate(x.invoice_date)}, ${formatMoney(x.total_amount)}; matched on ${x.match_basis.join(' + ')})`).join('; ')}</p>
        </>)}

        <h2 className="mt-5 text-sm font-semibold uppercase tracking-wide text-muted">Explanation</h2>
        <p className="mt-1 text-[13px] leading-relaxed">{d.explanation}</p>

        <footer className="mt-6 border-t border-line pt-2 text-[11px] text-muted">
          Generated from the persisted decision record of run {r.run_id}. Bank account numbers are masked. Approval means eligibility for the payment
          workflow; InvoiceIQ does not execute payments. {d.validation_results.length} rules evaluated under policy v{d.policy.version}.
        </footer>
      </article>
    </div>
  )
}
