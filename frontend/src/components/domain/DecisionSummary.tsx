import { CheckCircle2, Clock, Info, XCircle, type LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'
import { cn, formatDateTime, formatDuration, humanize } from '@/lib/format'
import { DECISION_META } from '@/lib/labels'
import type { Decision, DecisionOutcome } from '@/lib/types'
import { Money, ReasonCode, useReasonDescriptions } from '../common'
import { toneBg, toneBorder, toneText } from '../ui/primitives'

const ICON: Record<Decision, LucideIcon> = { APPROVE: CheckCircle2, APPROVE_WITH_NOTE: Info, HOLD: Clock, REJECT: XCircle }

/** The final, persisted decision in business language. */
export function DecisionSummary({ d, durationMs, actions }: { d: DecisionOutcome; durationMs?: number | null; actions?: ReactNode }) {
  const meta = DECISION_META[d.decision]
  const Icon = ICON[d.decision]
  const desc = useReasonDescriptions()
  const approving = d.decision === 'APPROVE' || d.decision === 'APPROVE_WITH_NOTE'
  const before = d.po_balance.before
  const after = d.po_balance.actual_after
  const supporting = d.reason_codes.filter((c) => c !== d.primary_reason_code)
  return (
    <section aria-label="Final decision" className={cn('overflow-hidden rounded-lg border bg-white shadow-card', toneBorder[meta.tone])}>
      <div className={cn('flex flex-wrap items-center gap-3 px-5 py-4', toneBg[meta.tone])}>
        <Icon className={cn('h-8 w-8 shrink-0', toneText[meta.tone])} aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="text-xs font-medium uppercase tracking-wide text-muted">Final decision</p>
          <p className={cn('text-xl font-semibold', toneText[meta.tone])}>{meta.label}</p>
        </div>
        <div className="text-right text-xs text-muted">
          {durationMs !== undefined && durationMs !== null && <p>Processed in <span className="num font-medium text-ink">{formatDuration(durationMs)}</span></p>}
          <p>{formatDateTime(d.processed_at)}</p>
          <p>Policy v{d.policy.version}</p>
        </div>
      </div>
      <div className="space-y-4 px-5 py-4">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-muted">Primary reason</p>
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <ReasonCode code={d.primary_reason_code} />
            <span className="text-sm text-ink">{desc[d.primary_reason_code]?.description ?? humanize(d.primary_reason_code)}</span>
          </div>
          {supporting.length > 0 && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              <span className="text-xs text-muted">Also recorded:</span>
              {supporting.map((c) => <ReasonCode key={c} code={c} />)}
            </div>
          )}
        </div>
        <div className="rounded-md border border-line bg-slate-50 px-3 py-2.5">
          <p className="text-xs font-semibold uppercase tracking-wide text-muted">Recommended next action</p>
          <p className="mt-1 text-sm text-ink">{d.next_action}</p>
          {d.recommended_actions.length > 1 && (
            <ul className="mt-1.5 list-disc space-y-0.5 pl-5 text-[13px] text-muted">
              {d.recommended_actions.slice(1).map((a, i) => <li key={i}>{a}</li>)}
            </ul>
          )}
        </div>
        <div className="grid gap-3 sm:grid-cols-3">
          <Fact label="Financial commitment">
            {approving ? <>Committed <Money value={d.invoice.subtotal_ex_gst} /> (ex-GST)</> : 'None — this decision does not consume PO authorisation'}
          </Fact>
          <Fact label="PO balance before">
            {before ? <><Money value={before.available_balance} /> <span className="text-muted">available on {before.po_id}</span></> : 'No confirmed PO'}
          </Fact>
          <Fact label="PO balance after (recorded)">
            {after ? <><Money value={after.remaining_authorisation} /> <span className="text-muted">remaining · {humanize(after.po_status)}</span></>
              : before ? 'Not persisted' : '—'}
          </Fact>
        </div>
        <details className="group text-sm">
          <summary className="cursor-pointer text-[13px] font-medium text-brand-600 hover:underline">Full explanation</summary>
          <p className="mt-2 whitespace-pre-line leading-relaxed text-ink/90">{d.explanation.replace(/ (?=(Vendor:|PO:|Failed checks:|Notes:|Not evaluated:|PO balance before:|All evaluated))/g, '\n')}</p>
        </details>
        {actions && <div className="flex flex-wrap gap-2 border-t border-line pt-3">{actions}</div>}
      </div>
    </section>
  )
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="rounded-md border border-line px-3 py-2">
      <p className="text-xs text-muted">{label}</p>
      <p className="mt-0.5 text-[13px] text-ink">{children}</p>
    </div>
  )
}
