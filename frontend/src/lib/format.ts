// Formatting helpers. Money is formatted from the backend's decimal STRING (no float rounding) with
// Indian digit grouping: 118000 -> ₹1,18,000.00

import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export const cn = (...inputs: ClassValue[]) => twMerge(clsx(inputs))

function groupIndian(int: string): string {
  if (int.length <= 3) return int
  const last3 = int.slice(-3)
  const rest = int.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ',')
  return `${rest},${last3}`
}

export function formatMoney(value: string | number | null | undefined, currency: string | null = 'INR', opts?: { signed?: boolean }): string {
  if (value === null || value === undefined || value === '') return '—'
  const raw = typeof value === 'number' ? value.toFixed(2) : String(value).trim()
  if (!/^-?\d+(\.\d+)?$/.test(raw)) return raw
  const neg = raw.startsWith('-')
  const [i, f = ''] = raw.replace('-', '').split('.')
  const frac = (f + '00').slice(0, 2)
  const symbol = !currency || currency === 'INR' ? '₹' : `${currency} `
  const sign = neg ? '−' : opts?.signed && Number(raw) > 0 ? '+' : ''
  return `${sign}${symbol}${groupIndian(i.replace(/^0+(?=\d)/, ''))}.${frac}`
}

/** Compact money for chart axes: ₹1.2L, ₹3.4Cr */
export function formatMoneyCompact(value: number): string {
  const a = Math.abs(value)
  if (a >= 1e7) return `₹${(value / 1e7).toFixed(a >= 1e8 ? 0 : 1)}Cr`
  if (a >= 1e5) return `₹${(value / 1e5).toFixed(a >= 1e6 ? 0 : 1)}L`
  if (a >= 1e3) return `₹${(value / 1e3).toFixed(0)}K`
  return `₹${value.toFixed(0)}`
}

export function formatQty(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—'
  const s = String(value)
  return s.includes('.') ? s.replace(/\.?0+$/, '') : s
}

export function formatPercent(value: string | number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || value === '') return '—'
  const n = Number(value)
  return Number.isFinite(n) ? `${n.toFixed(digits)}%` : String(value)
}

/** Backend timestamps are naive UTC ISO strings. */
export function parseTs(ts: string | null | undefined): Date | null {
  if (!ts) return null
  const iso = /[zZ]|[+-]\d\d:?\d\d$/.test(ts) ? ts : `${ts.replace(' ', 'T')}Z`
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? null : d
}

const dtFmt = new Intl.DateTimeFormat('en-IN', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false })
const tFmt = new Intl.DateTimeFormat('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
const dFmt = new Intl.DateTimeFormat('en-IN', { day: '2-digit', month: 'short', year: 'numeric', timeZone: 'UTC' })

export function formatDateTime(ts: string | null | undefined): string {
  const d = parseTs(ts)
  return d ? dtFmt.format(d) : '—'
}

export function formatTime(ts: string | null | undefined): string {
  const d = parseTs(ts)
  return d ? tFmt.format(d) : '—'
}

/** Calendar dates (YYYY-MM-DD) carry no time zone: format without shifting. */
export function formatDate(date: string | null | undefined): string {
  if (!date) return '—'
  const d = new Date(`${date.slice(0, 10)}T00:00:00Z`)
  return Number.isNaN(d.getTime()) ? date : dFmt.format(d)
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—'
  if (ms < 1000) return `${Math.round(ms)} ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`
  const m = Math.floor(ms / 60_000)
  const s = Math.round((ms % 60_000) / 1000)
  return `${m}m ${String(s).padStart(2, '0')}s`
}

export function timeAgo(ts: string | null | undefined): string {
  const d = parseTs(ts)
  if (!d) return '—'
  const s = Math.max(0, (Date.now() - d.getTime()) / 1000)
  if (s < 60) return `${Math.floor(s)}s ago`
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

export function formatBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 ** 3) return `${(n / 1024 / 1024).toFixed(1)} MB`
  return `${(n / 1024 ** 3).toFixed(1)} GB`
}

export function shortId(id: string | null | undefined, n = 8): string {
  if (!id) return '—'
  return id.length > n + 2 ? id.slice(0, n) : id
}

/** CODE_LIKE_THIS -> Code like this */
export function humanize(code: string | null | undefined): string {
  if (!code) return '—'
  const s = code.replace(/_/g, ' ').toLowerCase()
  return s.charAt(0).toUpperCase() + s.slice(1)
}

export function toNumber(v: string | number | null | undefined): number {
  if (v === null || v === undefined || v === '') return 0
  const n = Number(v)
  return Number.isFinite(n) ? n : 0
}
