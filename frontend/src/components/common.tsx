import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, CircleSlash, Clock, FileQuestion, Info, Loader2, RefreshCw, ShieldAlert,
  WifiOff, XCircle, type LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'
import { api, ApiError } from '@/lib/api'
import { cn, formatMoney, humanize } from '@/lib/format'
import { DECISION_META, REVIEW_STATUS_META, RULE_STATUS_META, RUN_STATUS_META, type Tone } from '@/lib/labels'
import type { Decision, RuleStatus, RunStatus } from '@/lib/types'
import { Badge, Button, Card, Skeleton, toneText } from './ui/primitives'
import { Tip } from './ui/overlay'

// ------------------------------------------------------------------ page header
export function PageHeader({ title, description, actions, meta }: {
  title: ReactNode; description?: ReactNode; actions?: ReactNode; meta?: ReactNode
}) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        {description && <p className="mt-1 max-w-3xl text-sm text-muted">{description}</p>}
        {meta && <div className="mt-2 flex flex-wrap items-center gap-2">{meta}</div>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}

// ------------------------------------------------------------------ metrics
export function MetricCard({ label, value, sub, icon: Icon, tone = 'info', definition, loading }: {
  label: string; value: ReactNode; sub?: ReactNode; icon?: LucideIcon; tone?: Tone; definition?: string; loading?: boolean
}) {
  const body = (
    <Card className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
      <div className="flex items-center justify-between gap-2">
        <span className="truncate text-xs font-medium text-muted">{label}</span>
        {Icon && <Icon className={cn('h-4 w-4 shrink-0', toneText[tone])} aria-hidden />}
      </div>
      {loading ? <Skeleton className="h-7 w-24" /> : <div className="num truncate text-[22px] font-semibold leading-tight tracking-tight">{value}</div>}
      {sub && <div className="line-clamp-2 text-xs leading-snug text-muted">{sub}</div>}
    </Card>
  )
  return definition ? <Tip content={definition}><div tabIndex={0} className="rounded-lg">{body}</div></Tip> : body
}

// ------------------------------------------------------------------ status badges (never colour alone: icon + text)
const decisionIcon: Record<Decision, LucideIcon> = { APPROVE: CheckCircle2, APPROVE_WITH_NOTE: Info, HOLD: Clock, REJECT: XCircle }

export function DecisionBadge({ decision, size = 'sm' }: { decision: Decision | null | undefined; size?: 'sm' | 'lg' }) {
  if (!decision) return <span className="text-subtle">—</span>
  const m = DECISION_META[decision]
  const Icon = decisionIcon[decision]
  return (
    <Badge tone={m.tone} className={size === 'lg' ? 'px-2.5 py-1 text-sm' : ''}
      icon={<Icon className={size === 'lg' ? 'h-4 w-4' : 'h-3.5 w-3.5'} aria-hidden />}>{size === 'lg' ? m.label : m.short}</Badge>
  )
}

export function RunStatusBadge({ status }: { status: RunStatus }) {
  const m = RUN_STATUS_META[status]
  const icon = status === 'RUNNING' ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
    : status === 'QUEUED' ? <Clock className="h-3.5 w-3.5" aria-hidden />
      : status === 'COMPLETED' ? <CheckCircle2 className="h-3.5 w-3.5" aria-hidden />
        : status === 'FAILED' ? <XCircle className="h-3.5 w-3.5" aria-hidden /> : <CircleSlash className="h-3.5 w-3.5" aria-hidden />
  return <Badge tone={m.tone} icon={icon}>{m.label}</Badge>
}

export function RuleStatusBadge({ status }: { status: RuleStatus }) {
  const m = RULE_STATUS_META[status]
  const Icon = status === 'PASS' ? CheckCircle2 : status === 'WARNING' ? Info : status === 'FAIL' ? XCircle : CircleSlash
  return <Badge tone={m.tone} icon={<Icon className="h-3.5 w-3.5" aria-hidden />}>{m.label}</Badge>
}

export function ReviewStatusBadge({ status }: { status: string }) {
  const m = REVIEW_STATUS_META[status] ?? { label: humanize(status), tone: 'neutral' as Tone }
  return <Badge tone={m.tone}>{m.label}</Badge>
}

// ------------------------------------------------------------------ money
export function Money({ value, currency, className, signed }: { value: string | number | null | undefined; currency?: string | null; className?: string; signed?: boolean }) {
  return <span className={cn('num whitespace-nowrap', className)}>{formatMoney(value, currency ?? 'INR', { signed })}</span>
}

// ------------------------------------------------------------------ reason codes (descriptions come from the policy)
export function usePolicy() {
  return useQuery({ queryKey: ['policy'], queryFn: api.policy, staleTime: Infinity })
}

export function useReasonDescriptions(): Record<string, { severity: string; description: string }> {
  const { data } = usePolicy()
  const out: Record<string, { severity: string; description: string }> = {}
  const list = data?.policy?.reason_codes
  if (Array.isArray(list)) {
    for (const rc of list) {
      if (rc && typeof rc === 'object' && !Array.isArray(rc)) {
        const code = String(rc.code ?? '')
        out[code] = { severity: String(rc.severity ?? ''), description: String(rc.description ?? '') }
      }
    }
  }
  out.VALIDATION_INCOMPLETE ??= { severity: 'HOLD', description: 'A check required for approval could not be evaluated; never treated as a pass.' }
  out.VENDOR_MATCH_UNCONFIRMED ??= { severity: 'HOLD', description: 'Vendor name only resembles a master vendor; identity not confirmed.' }
  out.EXTRACTION_FAILED ??= { severity: 'HOLD', description: 'The invoice could not be read into fields.' }
  return out
}

const severityTone: Record<string, Tone> = { REJECT: 'reject', HOLD: 'hold', APPROVE_WITH_NOTE: 'note', APPROVE: 'approve' }

export function ReasonCode({ code, showDescription }: { code: string; showDescription?: boolean }) {
  const desc = useReasonDescriptions()[code]
  const tone = severityTone[desc?.severity ?? ''] ?? 'neutral'
  const chip = <Badge tone={tone} className="font-mono text-[11px] tracking-tight">{code}</Badge>
  if (showDescription) {
    return (
      <div className="flex flex-col gap-0.5">
        <span>{chip}</span>
        {desc?.description && <span className="text-xs text-muted">{desc.description}</span>}
      </div>
    )
  }
  return desc?.description ? <Tip content={<><b>{humanize(code)}</b> — {desc.description}</>}><span tabIndex={0}>{chip}</span></Tip> : chip
}

// ------------------------------------------------------------------ states
export function EmptyState({ icon: Icon = FileQuestion, title, description, action, className }: {
  icon?: LucideIcon; title: string; description?: ReactNode; action?: ReactNode; className?: string
}) {
  return (
    <div className={cn('flex flex-col items-center justify-center px-6 py-10 text-center', className)}>
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-slate-100">
        <Icon className="h-5 w-5 text-subtle" aria-hidden />
      </div>
      <p className="text-sm font-medium text-ink">{title}</p>
      {description && <p className="mt-1 max-w-md text-sm text-muted">{description}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  )
}

export function ErrorState({ error, onRetry, title, className }: { error: unknown; onRetry?: () => void; title?: string; className?: string }) {
  const e = error instanceof ApiError ? error : null
  const Icon = e?.isNetwork ? WifiOff : e?.isNotFound ? FileQuestion : ShieldAlert
  const heading = title ?? (e?.isNetwork ? 'Backend unreachable' : e?.isNotFound ? 'Not found' : 'Something went wrong')
  const message = error instanceof Error ? error.message : 'Unexpected error'
  return (
    <div role="alert" className={cn('flex flex-col items-center justify-center px-6 py-10 text-center', className)}>
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-reject-bg">
        <Icon className="h-5 w-5 text-reject" aria-hidden />
      </div>
      <p className="text-sm font-medium">{heading}</p>
      <p className="mt-1 max-w-md text-sm text-muted">{message}</p>
      {e?.code && !e.isNetwork && <p className="mt-1 font-mono text-xs text-subtle">{e.code}</p>}
      {onRetry && <Button className="mt-4" size="sm" onClick={onRetry} icon={<RefreshCw className="h-3.5 w-3.5" />}>Try again</Button>}
    </div>
  )
}

export function LoadingBlock({ rows = 4, className }: { rows?: number; className?: string }) {
  return (
    <div className={cn('space-y-2.5 p-4', className)} aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }).map((_, i) => <Skeleton key={i} className={cn('h-4', i % 3 === 2 ? 'w-2/3' : 'w-full')} />)}
    </div>
  )
}

export function Callout({ tone = 'info', title, children, icon: Icon = tone === 'reject' ? XCircle : tone === 'hold' ? AlertTriangle : Info }: {
  tone?: Tone; title?: ReactNode; children?: ReactNode; icon?: LucideIcon
}) {
  const bg: Record<Tone, string> = {
    approve: 'bg-approve-bg border-approve/25', note: 'bg-note-bg border-note/25', hold: 'bg-hold-bg border-hold/25',
    reject: 'bg-reject-bg border-reject/25', neutral: 'bg-slate-50 border-line', info: 'bg-brand-50 border-brand-200', running: 'bg-brand-50 border-brand-200',
  }
  return (
    <div className={cn('flex gap-2.5 rounded-md border px-3 py-2.5 text-sm', bg[tone])}>
      <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', toneText[tone])} aria-hidden />
      <div className="min-w-0">
        {title && <p className="font-medium text-ink">{title}</p>}
        {children && <div className="text-ink/80">{children}</div>}
      </div>
    </div>
  )
}

/** Untrusted / technical data rendered as plain text only (never as HTML). */
export function JsonBlock({ value, className }: { value: unknown; className?: string }) {
  return (
    <pre className={cn('max-h-80 overflow-auto rounded-md border border-line bg-slate-50 p-3 font-mono text-[11.5px] leading-relaxed text-slate-700 scrollbar-thin', className)}>
      {JSON.stringify(value, null, 2)}
    </pre>
  )
}

export function ValueOrDash({ value }: { value: ReactNode }) {
  return value === null || value === undefined || value === '' ? <span className="text-subtle">—</span> : <>{value}</>
}
