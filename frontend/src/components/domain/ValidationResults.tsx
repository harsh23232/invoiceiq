import { ChevronDown } from 'lucide-react'
import { useMemo, useState } from 'react'
import { cn, humanize } from '@/lib/format'
import type { RuleResult } from '@/lib/types'
import { EmptyState, ReasonCode, RuleStatusBadge } from '../common'
import { fmtValue } from './values'

type Filter = 'all' | 'failed' | 'warnings' | 'not_evaluated' | 'passed'
const FILTERS: [Filter, string][] = [['all', 'All checks'], ['failed', 'Failed'], ['warnings', 'Notes'], ['not_evaluated', 'Not evaluated'], ['passed', 'Passed']]

const match = (f: Filter, r: RuleResult) =>
  f === 'all' || (f === 'failed' && r.status === 'FAIL') || (f === 'warnings' && r.status === 'WARNING') ||
  (f === 'not_evaluated' && (r.status === 'NOT_EVALUATED' || r.status === 'NOT_APPLICABLE')) || (f === 'passed' && r.status === 'PASS')

/** Every rule with its status. NOT_EVALUATED / NOT_APPLICABLE are shown as such - never as passed. */
export function ValidationResults({ rules }: { rules: RuleResult[] }) {
  const [filter, setFilter] = useState<Filter>(() => (rules.some((r) => r.status === 'FAIL') ? 'failed' : 'all'))
  const [open, setOpen] = useState<string | null>(null)
  const counts = useMemo(() => Object.fromEntries(FILTERS.map(([f]) => [f, rules.filter((r) => match(f, r)).length])) as Record<Filter, number>, [rules])
  const shown = rules.filter((r) => match(filter, r))
  return (
    <div>
      <div className="mb-3 flex flex-wrap gap-1.5" role="group" aria-label="Filter validation results">
        {FILTERS.map(([f, label]) => (
          <button key={f} type="button" onClick={() => setFilter(f)} aria-pressed={filter === f}
            className={cn('rounded-md border px-2.5 py-1 text-xs font-medium transition-colors',
              filter === f ? 'border-brand-600 bg-brand-50 text-brand-700' : 'border-line bg-white text-muted hover:text-ink')}>
            {label} <span className="num ml-1 text-subtle">{counts[f]}</span>
          </button>
        ))}
      </div>
      {shown.length === 0 ? <EmptyState title="No checks in this view" /> : (
        <ul className="divide-y divide-line rounded-md border border-line">
          {shown.map((r, i) => {
            const key = `${r.rule_id}-${i}`
            const isOpen = open === key
            return (
              <li key={key} className={cn(r.status === 'FAIL' && 'bg-reject-bg/40')}>
                <button type="button" onClick={() => setOpen(isOpen ? null : key)} aria-expanded={isOpen}
                  className="flex w-full flex-wrap items-start gap-x-3 gap-y-1 px-3 py-2.5 text-left hover:bg-slate-50/80">
                  <span className="shrink-0 sm:w-[118px]"><RuleStatusBadge status={r.status} /></span>
                  <span className="order-last min-w-0 basis-full sm:order-none sm:basis-0 sm:flex-1">
                    <span className="block text-[13px] font-medium text-ink">{r.name}</span>
                    <span className="block text-[13px] text-muted">{r.message}</span>
                  </span>
                  <span className="ml-auto flex items-center gap-2 sm:ml-0">
                    {r.reason_code && <ReasonCode code={r.reason_code} />}
                    <span className="font-mono text-[11px] text-subtle">{r.rule_id}</span>
                    <ChevronDown className={cn('h-4 w-4 text-subtle transition-transform', isOpen && 'rotate-180')} aria-hidden />
                  </span>
                </button>
                {isOpen && (
                  <div className="grid gap-3 border-t border-line bg-slate-50/60 px-3 py-3 text-[13px] sm:grid-cols-3">
                    <div><p className="text-xs text-muted">Observed</p><div className="mt-0.5">{fmtValue(r.observed)}</div></div>
                    <div><p className="text-xs text-muted">Expected</p><div className="mt-0.5">{fmtValue(r.expected)}</div></div>
                    <div><p className="text-xs text-muted">Threshold</p><div className="mt-0.5">{fmtValue(r.threshold)}</div></div>
                    <div className="sm:col-span-3">
                      <p className="text-xs text-muted">Category · severity · policy</p>
                      <p className="mt-0.5">{humanize(r.category)} · {r.severity === 'PASS' ? 'no finding' : humanize(r.severity)} · v{r.policy_version}
                        {r.depends_on.length > 0 && <> · depends on {r.depends_on.join(', ')}</>}{!r.required_for_approval && ' · informational'}</p>
                    </div>
                    {r.evidence.length > 0 && (
                      <div className="sm:col-span-3">
                        <p className="text-xs text-muted">Evidence</p>
                        <ul className="mt-0.5 space-y-0.5">{r.evidence.map((e, j) => <li key={j} className="break-words">• {typeof e === 'string' ? e : JSON.stringify(e)}</li>)}</ul>
                      </div>
                    )}
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
