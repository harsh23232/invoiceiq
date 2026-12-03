import type { ReactNode } from 'react'
import { formatMoney, humanize } from '@/lib/format'
import type { Json } from '@/lib/types'

const MONEY_HINT = /(amount|total|subtotal|value|price|cap|band|balance|committed|authori[sz]ed|impact|allowed_inr|_inr|gst)/i
const MONEY_RE = /^-?\d+\.\d{2}$/

/** Business-friendly rendering of an observed / expected / threshold value from a rule (plain text only). */
export function fmtValue(v: Json | undefined, key?: string): ReactNode {
  if (v === null || v === undefined || v === '') return <span className="text-subtle">—</span>
  if (typeof v === 'boolean') return v ? 'Yes' : 'No'
  if (typeof v === 'number') return String(v)
  if (typeof v === 'string') {
    if (MONEY_RE.test(v) && (!key || MONEY_HINT.test(key)) && !/pct|percent/i.test(key ?? '')) return <span className="num">{formatMoney(v)}</span>
    if (/pct|percent/i.test(key ?? '') && /^-?\d+(\.\d+)?$/.test(v)) return <span className="num">{v}%</span>
    return v
  }
  if (Array.isArray(v)) return v.length ? v.map((x) => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(', ') : <span className="text-subtle">none</span>
  return (
    <span className="flex flex-col gap-0.5">
      {Object.entries(v).map(([k, x]) => (
        <span key={k}><span className="text-muted">{humanize(k)}:</span> {fmtValue(x, k)}</span>
      ))}
    </span>
  )
}

export function KeyValues({ data, exclude = [] }: { data: Record<string, Json> | null | undefined; exclude?: string[] }) {
  if (!data) return null
  const entries = Object.entries(data).filter(([k, v]) => !exclude.includes(k) && (v === null || typeof v !== 'object'))
  if (!entries.length) return null
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-1.5 text-[13px] sm:grid-cols-2">
      {entries.map(([k, v]) => (
        <div key={k} className="flex min-w-0 gap-2">
          <dt className="shrink-0 text-muted">{humanize(k)}</dt>
          <dd className="min-w-0 break-words text-ink">{fmtValue(v, k)}</dd>
        </div>
      ))}
    </dl>
  )
}
