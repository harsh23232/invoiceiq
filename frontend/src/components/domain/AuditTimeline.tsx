import { ChevronDown } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { cn, formatDateTime, humanize, shortId } from '@/lib/format'
import type { AuditEntry } from '@/lib/types'
import { EmptyState, JsonBlock } from '../common'
import { Badge } from '../ui/primitives'
import type { Tone } from '@/lib/labels'

export function entityLink(type: string, id: string): string | null {
  switch (type) {
    case 'invoice': return `/invoices/${encodeURIComponent(id)}`
    case 'run': return `/runs/${encodeURIComponent(id)}`
    case 'review': return `/reviews/${encodeURIComponent(id)}`
    case 'purchase_order': return `/purchase-orders/${encodeURIComponent(id)}`
    default: return null
  }
}

export function auditTone(action: string): Tone {
  if (/FAILED|REJECT/.test(action)) return 'reject'
  if (/INTERRUPTED|HOLD|SUPERSEDED|REQUEST/.test(action)) return 'hold'
  if (/COMMITMENT|COMPLETED|DECISION|RESOLV/.test(action)) return 'approve'
  return 'info'
}

export function AuditTimeline({ entries }: { entries: AuditEntry[] }) {
  const [open, setOpen] = useState<number | null>(null)
  if (!entries.length) return <EmptyState title="No audit events" description="Nothing has been recorded for this record yet." />
  return (
    <ol className="space-y-1.5">
      {entries.map((e) => {
        const href = entityLink(e.entity_type, e.entity_id)
        return (
          <li key={e.id} className="rounded-md border border-line bg-white">
            <button type="button" onClick={() => setOpen(open === e.id ? null : e.id)} aria-expanded={open === e.id}
              className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-left text-[13px] hover:bg-slate-50">
              <span className="num w-36 shrink-0 text-xs text-muted">{formatDateTime(e.created_at)}</span>
              <Badge tone={auditTone(e.action)}>{humanize(e.action)}</Badge>
              <span className="text-muted">{humanize(e.entity_type)} <span className="font-mono text-xs">{shortId(e.entity_id, 14)}</span></span>
              <span className="ml-auto text-xs text-subtle">{e.actor}</span>
              <ChevronDown className={cn('h-4 w-4 text-subtle transition-transform', open === e.id && 'rotate-180')} aria-hidden />
            </button>
            {open === e.id && (
              <div className="space-y-2 border-t border-line px-3 py-2.5">
                <div className="flex flex-wrap gap-3 text-xs">
                  {href && <Link className="text-brand-600 hover:underline" to={href}>Open {humanize(e.entity_type).toLowerCase()}</Link>}
                  {e.run_id && <Link className="text-brand-600 hover:underline" to={`/runs/${e.run_id}`}>Open run {shortId(e.run_id)}</Link>}
                </div>
                {e.details && <JsonBlock value={e.details} />}
              </div>
            )}
          </li>
        )
      })}
    </ol>
  )
}
