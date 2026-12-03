import { AlertTriangle, CheckCircle2, ChevronDown, CircleDashed, CircleSlash, Loader2, XCircle } from 'lucide-react'
import { useState } from 'react'
import type { StageView } from '@/hooks/useRunEvents'
import { cn, formatDuration, formatTime } from '@/lib/format'
import { STAGE_STATUS_META } from '@/lib/labels'
import type { Json } from '@/lib/types'
import { JsonBlock, RuleStatusBadge } from '../common'
import { Badge } from '../ui/primitives'
import { KeyValues } from './values'

function StageIcon({ status }: { status: StageView['status'] }) {
  const base = 'h-[18px] w-[18px]'
  switch (status) {
    case 'RUNNING': return <Loader2 className={cn(base, 'animate-spin text-brand-600')} aria-hidden />
    case 'COMPLETED': return <CheckCircle2 className={cn(base, 'text-approve')} aria-hidden />
    case 'COMPLETED_WITH_WARNINGS': return <AlertTriangle className={cn(base, 'text-hold')} aria-hidden />
    case 'FAILED': return <XCircle className={cn(base, 'text-reject')} aria-hidden />
    case 'SKIPPED':
    case 'INTERRUPTED': return <CircleSlash className={cn(base, 'text-subtle')} aria-hidden />
    default: return <CircleDashed className={cn(base, 'text-slate-300')} aria-hidden />
  }
}

interface RuleBrief { rule_id: string; name: string; status: 'PASS' | 'FAIL' | 'WARNING' | 'NOT_APPLICABLE' | 'NOT_EVALUATED'; reason_code: string | null; message: string }

function isRuleList(v: Json | undefined): v is Json[] {
  return Array.isArray(v) && v.every((x) => x !== null && typeof x === 'object' && !Array.isArray(x) && 'rule_id' in x)
}

function StageDetail({ stage }: { stage: StageView }) {
  const [tech, setTech] = useState(false)
  const rules = stage.results && isRuleList(stage.results.rules) ? (stage.results.rules as unknown as RuleBrief[]) : []
  return (
    <div className="mt-2 space-y-3 rounded-md border border-line bg-slate-50/60 p-3 text-[13px]">
      {stage.errors.length > 0 && (
        <div className="space-y-1">
          {stage.errors.map((e, i) => (
            <p key={i} className="text-reject">{typeof e === 'object' && e && !Array.isArray(e) ? `${String(e.code ?? '')}: ${String(e.message ?? '')}` : String(e)}</p>
          ))}
        </div>
      )}
      {stage.warnings.length > 0 && (
        <div>
          <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">Findings</p>
          <ul className="list-disc space-y-0.5 pl-5 text-ink/90">{stage.warnings.map((w, i) => <li key={i}>{String(w)}</li>)}</ul>
        </div>
      )}
      {rules.length > 0 && (
        <div>
          <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">Rules evaluated</p>
          <ul className="divide-y divide-line rounded border border-line bg-white">
            {rules.map((r) => (
              <li key={r.rule_id} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-2.5 py-1.5">
                <RuleStatusBadge status={r.status} />
                <span className="min-w-0 flex-1"><span className="font-medium">{r.name}</span> <span className="text-muted">— {r.message}</span></span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {stage.results && <KeyValues data={stage.results} exclude={['rules']} />}
      {stage.evidence.length > 0 && (
        <div>
          <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">Evidence</p>
          <ul className="space-y-0.5 text-muted">{stage.evidence.map((e, i) => <li key={i} className="break-words">• {String(e)}</li>)}</ul>
        </div>
      )}
      {stage.results && (
        <div>
          <button type="button" className="text-xs font-medium text-brand-600 hover:underline" onClick={() => setTech((t) => !t)} aria-expanded={tech}>
            {tech ? 'Hide' : 'Show'} technical details
          </button>
          {tech && <JsonBlock value={stage.results} className="mt-2" />}
        </div>
      )}
    </div>
  )
}

export function ProcessingTimeline({ stages }: { stages: StageView[] }) {
  const [open, setOpen] = useState<Record<string, boolean>>({})
  return (
    <ol className="relative" aria-label="Processing stages">
      {stages.map((s, i) => {
        const meta = STAGE_STATUS_META[s.status]
        const expandable = s.status !== 'PENDING' && s.status !== 'RUNNING' && (s.results || s.warnings.length || s.errors.length || s.evidence.length)
        const isOpen = open[s.stage] ?? false
        return (
          <li key={s.stage} className="relative pb-1 pl-8">
            {i < stages.length - 1 && <span className={cn('absolute left-[8.5px] top-6 h-[calc(100%-14px)] w-px', s.status === 'PENDING' ? 'bg-line' : 'bg-line-strong')} aria-hidden />}
            <span className="absolute left-0 top-2.5"><StageIcon status={s.status} /></span>
            <div className={cn('rounded-md px-3 py-2 transition-colors', s.status === 'RUNNING' && 'bg-brand-50 ring-1 ring-brand-200')}>
              <button type="button" disabled={!expandable} onClick={() => setOpen((o) => ({ ...o, [s.stage]: !isOpen }))}
                aria-expanded={expandable ? isOpen : undefined}
                className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 text-left disabled:cursor-default">
                <span className={cn('text-[13.5px] font-medium', s.status === 'PENDING' ? 'text-subtle' : 'text-ink')}>{s.name}</span>
                <Badge tone={meta.tone}>{meta.label}</Badge>
                <span className="num ml-auto flex items-center gap-2 text-xs text-muted">
                  {s.finishedAt && <span className="hidden sm:inline">{formatTime(s.finishedAt)}</span>}
                  {s.durationMs !== null && <span>{formatDuration(s.durationMs)}</span>}
                  {expandable ? <ChevronDown className={cn('h-4 w-4 transition-transform', isOpen && 'rotate-180')} aria-hidden /> : <span className="w-4" />}
                </span>
              </button>
              <p className={cn('mt-0.5 text-[13px]', s.status === 'PENDING' ? 'text-subtle' : 'text-muted')}>
                {s.summary ?? (s.status === 'RUNNING' ? `${s.description}…` : s.status === 'PENDING' ? s.description : '')}
              </p>
              {expandable && isOpen && <StageDetail stage={s} />}
            </div>
          </li>
        )
      })}
    </ol>
  )
}
