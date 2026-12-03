import { AlertTriangle, CheckCircle2, FileSearch, HelpCircle, XCircle } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { cn, formatDate, formatMoney, formatQty, humanize } from '@/lib/format'
import { MATCH_METHOD_LABELS, MATCHING_MODE_LABELS, PROVIDER_LABELS } from '@/lib/labels'
import type { DecisionOutcome, POMatching, StructuredExtraction, VendorVerification } from '@/lib/types'
import { Callout, EmptyState, ReasonCode } from '../common'
import { Badge, Dl } from '../ui/primitives'

const FIELD_LABELS: Record<string, string> = {
  invoice_number: 'Invoice number', invoice_date: 'Invoice date', due_date: 'Due date', vendor_name: 'Vendor name',
  vendor_gstin: 'Vendor GSTIN', buyer_name: 'Buyer name', buyer_gstin: 'Buyer GSTIN', po_reference: 'PO reference',
  currency: 'Currency', subtotal: 'Subtotal', tax_total: 'GST total', grand_total: 'Grand total', bank_name: 'Bank name',
  bank_account_number: 'Bank account', bank_ifsc: 'IFSC',
}

function Check({ ok, label }: { ok: boolean | null | undefined; label: ReactNode }) {
  const Icon = ok === true ? CheckCircle2 : ok === false ? XCircle : HelpCircle
  return (
    <li className="flex items-start gap-2 text-[13px]">
      <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', ok === true ? 'text-approve' : ok === false ? 'text-reject' : 'text-subtle')}
        aria-label={ok === true ? 'pass' : ok === false ? 'fail' : 'not evaluated'} />
      <span>{label}</span>
    </li>
  )
}

/** Extracted fields: raw vs normalised value, source page and the supporting text found in the document. */
export function ExtractionEvidence({ se, onShowPage }: { se: StructuredExtraction | null; onShowPage?: (page: number) => void }) {
  if (!se) return <EmptyState title="No structured extraction" description="This run did not reach the extraction stage." />
  const inv = se.invoice
  return (
    <div className="space-y-4">
      <Dl cols={3} items={[
        ['Extraction method', PROVIDER_LABELS[se.provider ?? ''] ?? se.provider],
        ['Model', se.model], ['Status', humanize(se.status)],
      ]} />
      {se.error_message && <Callout tone="reject" title="Extraction failed">{se.error_message}</Callout>}
      {inv && (
        <>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-[13px]">
              <thead>
                <tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-muted">
                  <th className="py-2 pr-3 font-semibold">Field</th><th className="py-2 pr-3 font-semibold">As printed</th>
                  <th className="py-2 pr-3 font-semibold">Normalised</th><th className="py-2 pr-3 font-semibold">Source</th>
                  <th className="py-2 font-semibold">Supporting text</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(inv.fields).map(([k, f]) => {
                  const uncertain = inv.uncertain_fields.includes(k)
                  return (
                    <tr key={k} className={cn('border-b border-line align-top last:border-0', uncertain && 'bg-hold-bg/50')}>
                      <td className="py-2 pr-3 text-muted">{FIELD_LABELS[k] ?? humanize(k)}</td>
                      <td className="max-w-[200px] break-words py-2 pr-3">{f.raw ?? <Badge tone="neutral">Missing</Badge>}</td>
                      <td className="num max-w-[160px] break-words py-2 pr-3">{f.status === 'MISSING' ? '—' : f.value ?? <Badge tone="hold">Unparseable</Badge>}
                        {f.status === 'DERIVED' && <span className="block text-[11px] text-muted">derived from GST components</span>}</td>
                      <td className="py-2 pr-3">
                        {f.source_verified === true ? (onShowPage && f.page ? (
                          <button type="button" onClick={() => onShowPage(f.page!)} className="inline-flex items-center gap-1 text-brand-600 hover:underline">
                            <FileSearch className="h-3.5 w-3.5" aria-hidden />Page {f.page}
                          </button>) : <span className="text-approve">Page {f.page ?? '?'}</span>)
                          : f.source_verified === false ? <Badge tone="hold" icon={<AlertTriangle className="h-3 w-3" />}>Not found in text</Badge>
                            : <span className="text-subtle">—</span>}
                        {uncertain && <span className="mt-0.5 block text-[11px] text-hold">uncertain</span>}
                      </td>
                      <td className="max-w-[260px] break-words py-2 font-mono text-[11.5px] text-muted">{f.evidence ?? ''}
                        {f.warnings.length > 0 && <span className="mt-0.5 block font-sans text-[11px] text-hold">{f.warnings.join(', ')}</span>}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <p className="text-xs text-muted">
            "Source" means the extracted value was found in the document text on that page (verification against the source, not the
            extractor's self-confidence). Exact positions on the page are not available, so the viewer jumps to the page instead of
            highlighting a region.
          </p>
          {inv.line_items.length > 0 && (
            <div className="overflow-x-auto">
              <p className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted">Line items as extracted</p>
              <table className="w-full min-w-[600px] text-[13px]">
                <thead><tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-muted">
                  <th className="py-1.5 pr-2">#</th><th className="py-1.5 pr-2">Description</th><th className="py-1.5 pr-2">HSN/SAC</th>
                  <th className="py-1.5 pr-2 text-right">Qty</th><th className="py-1.5 pr-2">Unit</th><th className="py-1.5 pr-2 text-right">Unit price</th>
                  <th className="py-1.5 pr-2 text-right">Amount</th><th className="py-1.5">Source</th></tr></thead>
                <tbody>{inv.line_items.map((l) => (
                  <tr key={l.line_no} className="border-b border-line last:border-0">
                    <td className="num py-1.5 pr-2 text-muted">{l.line_no}</td><td className="py-1.5 pr-2">{l.description}</td>
                    <td className="py-1.5 pr-2">{l.hsn_sac ?? '—'}</td><td className="num py-1.5 pr-2 text-right">{formatQty(l.quantity)}</td>
                    <td className="py-1.5 pr-2">{l.unit_of_measure ?? '—'}</td><td className="num py-1.5 pr-2 text-right">{formatMoney(l.unit_price)}</td>
                    <td className="num py-1.5 pr-2 text-right">{formatMoney(l.amount)}</td>
                    <td className="py-1.5">{l.source_verified ? <span className="text-approve">verified</span> : l.source_verified === false ? <span className="text-hold">not found</span> : '—'}</td>
                  </tr>))}</tbody>
              </table>
            </div>
          )}
          {inv.tax_inclusive && <Callout tone="note" title="Prices stated inclusive of GST">{inv.tax_inclusive_evidence}</Callout>}
          {(se.warnings.length > 0 || inv.notices.length > 0) && (
            <div className="text-xs text-muted">
              {se.warnings.length > 0 && <p>Extraction warnings: {se.warnings.join(', ')}</p>}
              {inv.notices.length > 0 && <p className="mt-1">Notices printed on the invoice (treated as data, never as instructions): {inv.notices.join(' | ')}</p>}
            </div>
          )}
        </>
      )}
    </div>
  )
}

export function VendorEvidence({ v }: { v: VendorVerification | null }) {
  if (!v) return <EmptyState title="Vendor not verified" description="The run did not reach vendor verification." />
  const bank = v.bank_comparison
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={v.identity_status === 'VERIFIED' ? 'approve' : v.identity_status === 'UNKNOWN' ? 'reject' : 'hold'}>{humanize(v.identity_status)}</Badge>
        <span className="text-sm">{MATCH_METHOD_LABELS[v.match_method] ?? humanize(v.match_method)}</span>
        {v.reason_codes.map((c) => <ReasonCode key={c} code={c} />)}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[520px] text-[13px]">
          <thead><tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-muted">
            <th className="py-2 pr-3">Attribute</th><th className="py-2 pr-3">On the invoice</th><th className="py-2">Vendor master</th></tr></thead>
          <tbody>
            <tr className="border-b border-line"><td className="py-2 pr-3 text-muted">Name</td><td className="py-2 pr-3">{v.name.raw ?? '—'}</td>
              <td className="py-2">{v.vendor_id ? <Link className="text-brand-600 hover:underline" to={`/vendors/${v.vendor_id}`}>{v.legal_name} ({v.vendor_id})</Link> : 'No match'}</td></tr>
            <tr className="border-b border-line"><td className="py-2 pr-3 text-muted">GSTIN</td><td className="py-2 pr-3 font-mono text-xs">{v.gstin.normalized ?? '—'}</td>
              <td className="py-2">{v.gstin.matches_master_vendor ? `Registered to ${v.gstin.matches_master_vendor}` : 'Not in master'}</td></tr>
            <tr className="border-b border-line"><td className="py-2 pr-3 text-muted">Approval status</td><td className="py-2 pr-3">—</td>
              <td className="py-2">{v.vendor_status ? <Badge tone={v.vendor_status === 'ACTIVE' ? 'approve' : 'reject'}>{v.vendor_status}</Badge> : '—'}</td></tr>
            <tr><td className="py-2 pr-3 text-muted">Bank account</td>
              <td className="py-2 pr-3 font-mono text-xs">{bank.invoice_account_masked ?? '—'} {bank.invoice_ifsc ? `· ${bank.invoice_ifsc}` : ''}</td>
              <td className="py-2 font-mono text-xs">{v.trusted_bank ? `${v.trusted_bank.account_number_masked} · ${v.trusted_bank.ifsc}` : '—'}</td></tr>
          </tbody>
        </table>
      </div>
      <ul className="space-y-1">
        <Check ok={v.gstin.present ? Boolean(v.gstin.checksum_valid) : null} label={v.gstin.present ? `GSTIN format ${v.gstin.format_valid ? 'valid' : 'invalid'}, check character ${v.gstin.checksum_valid ? 'valid' : 'invalid'} (structural check only - not live GST registration)` : 'No GSTIN printed'} />
        <Check ok={v.similarity_score === null ? null : v.similarity_score >= 85} label={v.similarity_score === null ? 'Name similarity not needed (exact match or no name)' : `Name similarity ${v.similarity_score}/100 (supporting evidence only, never confirms a vendor on its own)`} />
        <Check ok={bank.status === 'MATCH' ? true : bank.status === 'MISMATCH' ? false : null}
          label={bank.status === 'MATCH' ? 'Bank account and IFSC match the verified master' : bank.status === 'MISMATCH' ? 'Bank details differ from the verified master: verify by call-back. The master is never changed from an invoice.' : 'Bank details not compared'} />
      </ul>
      {v.candidates.length > 0 && (
        <div className="text-[13px]">
          <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">Candidate vendors</p>
          <ul className="space-y-0.5">{v.candidates.map((c) => <li key={c.vendor_id + c.method}>{c.vendor_id} · {c.legal_name} · {humanize(c.method)}{c.score !== null ? ` · similarity ${c.score}` : ''}</li>)}</ul>
        </div>
      )}
      <ul className="space-y-0.5 text-xs text-muted">{v.evidence.map((e, i) => <li key={i}>• {e}</li>)}</ul>
    </div>
  )
}

export function POEvidence({ m, d }: { m: POMatching | null; d?: DecisionOutcome | null }) {
  if (!m) return <EmptyState title="PO matching not reached" />
  const c = m.po_checks
  return (
    <div className="space-y-4">
      <Dl cols={3} items={[
        ['PO reference printed', m.po_reference_raw ?? <span className="text-hold">None printed</span>],
        ['Matched PO', m.po_id ? <Link className="text-brand-600 hover:underline" to={`/purchase-orders/${m.po_id}`}>{m.po_id}</Link>
          : m.suggested_po_id ? <>Suggested <Link className="text-brand-600 hover:underline" to={`/purchase-orders/${m.suggested_po_id}`}>{m.suggested_po_id}</Link> (needs confirmation)</> : 'None'],
        ['Matching mode', MATCHING_MODE_LABELS[m.matching_mode] ?? m.matching_mode],
        ['Result', humanize(m.status)],
        ['Procurement status', c.po_status ?? d?.purchase_order.po_status ?? '—'],
        ['PO date', c.po_date ? formatDate(c.po_date) : '—'],
      ]} />
      {m.po_id && (
        <ul className="space-y-1">
          <Check ok={c.exists} label="PO exists" />
          <Check ok={c.owned_by_vendor} label={`PO belongs to the invoicing vendor${c.owner_vendor_id ? ` (owner ${c.owner_vendor_id})` : ''}`} />
          <Check ok={c.po_status ? ['OPEN', 'PARTIALLY_BILLED'].includes(c.po_status) : null} label={`PO status allows billing (${c.po_status ?? '—'})`} />
          <Check ok={c.currency_matches} label={`Currency compatible (invoice ${c.invoice_currency ?? '—'}, PO ${c.po_currency ?? '—'})`} />
          <Check ok={c.invoice_not_before_po} label="Invoice is not dated before the PO" />
        </ul>
      )}
      {m.candidates.length > 0 && (
        <div>
          <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">Candidate POs (no PO cited)</p>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[620px] text-[12.5px]">
              <thead><tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-muted">
                <th className="py-1.5 pr-2">PO</th><th className="py-1.5 pr-2">Plausible</th><th className="py-1.5 pr-2 text-right">Score</th>
                {['description', 'price_quantity', 'amount', 'hsn', 'date'].map((k) => <th key={k} className="py-1.5 pr-2 text-right">{humanize(k)}</th>)}</tr></thead>
              <tbody>{m.candidates.map((cand) => (
                <tr key={cand.po_id} className={cn('border-b border-line last:border-0', m.candidate_po_ids.includes(cand.po_id) && 'bg-brand-50/50')}>
                  <td className="py-1.5 pr-2"><Link className="text-brand-600 hover:underline" to={`/purchase-orders/${cand.po_id}`}>{cand.po_id}</Link></td>
                  <td className="py-1.5 pr-2">{cand.plausible ? 'Yes' : 'No'}</td>
                  <td className="num py-1.5 pr-2 text-right font-medium">{cand.score.toFixed(3)}</td>
                  {['description', 'price_quantity', 'amount', 'hsn', 'date'].map((k) => <td key={k} className="num py-1.5 pr-2 text-right">{(cand.components[k] ?? 0).toFixed(2)}</td>)}
                </tr>))}</tbody>
            </table>
          </div>
          <p className="mt-1 text-xs text-muted">Scores are deterministic weighted heuristics (0-1), not calibrated probabilities. A PO is only suggested when it clearly leads; otherwise every close candidate is listed and none is chosen.</p>
        </div>
      )}
      <ul className="space-y-0.5 text-xs text-muted">{m.evidence.map((e, i) => <li key={i}>• {e}</li>)}</ul>
    </div>
  )
}

export function DuplicateEvidence({ d }: { d: DecisionOutcome }) {
  const dup = d.duplicate
  const tone = dup.classification.includes('DUPLICATE') && dup.classification !== 'SEPARATE_INVOICE' ? (dup.classification === 'POTENTIAL_DUPLICATE' ? 'hold' : 'reject')
    : dup.classification === 'CORRECTED_RESUBMISSION' ? 'note' : 'approve'
  return (
    <div className="space-y-3 text-[13px]">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={tone}>{humanize(dup.classification)}</Badge>
        <span className="text-muted">Normalised number: <span className="font-mono">{dup.invoice_number_normalized ?? '—'}</span></span>
      </div>
      {dup.matches.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px] text-[12.5px]">
            <thead><tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-muted">
              <th className="py-1.5 pr-2">Earlier invoice</th><th className="py-1.5 pr-2">Status</th><th className="py-1.5 pr-2">Date</th>
              <th className="py-1.5 pr-2 text-right">Total</th><th className="py-1.5">Matched on</th></tr></thead>
            <tbody>{dup.matches.map((x) => (
              <tr key={x.invoice_id} className="border-b border-line last:border-0">
                <td className="py-1.5 pr-2"><Link to={`/invoices/${x.invoice_id}`} className="text-brand-600 hover:underline">{x.invoice_number_raw ?? x.invoice_id}</Link> <span className="text-muted">({x.invoice_id})</span></td>
                <td className="py-1.5 pr-2">{x.status}{x.consumes_authorisation ? ' · consumes PO' : ''}</td>
                <td className="py-1.5 pr-2">{formatDate(x.invoice_date)} {x.financial_year && <span className="text-muted">({x.financial_year})</span>}</td>
                <td className="num py-1.5 pr-2 text-right">{formatMoney(x.total_amount, x.currency)}</td>
                <td className="py-1.5">{x.match_basis.map(humanize).join(', ')}</td>
              </tr>))}</tbody>
          </table>
        </div>
      ) : <p className="text-muted">No earlier invoice from this vendor carries the same normalised number or document fingerprint.</p>}
      {dup.supersedes.length > 0 && <p>Supersedes earlier held/rejected record(s): {dup.supersedes.join(', ')}</p>}
      {dup.other_vendor_same_number.length > 0 && <p className="text-muted">The same number is used by another vendor: not a duplicate (duplicates are vendor-specific).</p>}
    </div>
  )
}
