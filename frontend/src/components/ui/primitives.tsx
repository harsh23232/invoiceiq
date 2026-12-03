import { forwardRef, type ButtonHTMLAttributes, type HTMLAttributes, type InputHTMLAttributes, type ReactNode,
  type SelectHTMLAttributes, type TextareaHTMLAttributes } from 'react'
import { Loader2 } from 'lucide-react'
import { cn } from '@/lib/format'
import type { Tone } from '@/lib/labels'

// ------------------------------------------------------------------ Button
type Variant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'link'
type Size = 'sm' | 'md' | 'icon'

const variants: Record<Variant, string> = {
  primary: 'bg-brand-700 text-white hover:bg-brand-800 shadow-sm disabled:bg-brand-300',
  secondary: 'bg-white text-ink border border-line-strong hover:bg-slate-50 shadow-sm disabled:text-subtle',
  ghost: 'text-muted hover:bg-slate-100 hover:text-ink',
  danger: 'bg-reject text-white hover:bg-red-800 shadow-sm disabled:opacity-60',
  link: 'text-brand-600 hover:text-brand-800 hover:underline px-0 h-auto',
}
const sizes: Record<Size, string> = { sm: 'h-8 px-2.5 text-[13px] gap-1.5', md: 'h-9 px-3.5 text-sm gap-2', icon: 'h-8 w-8 justify-center' }

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant
  size?: Size
  loading?: boolean
  icon?: ReactNode
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = 'secondary', size = 'md', loading, icon, className, children, disabled, ...rest }, ref) {
  return (
    <button ref={ref} disabled={disabled || loading}
      className={cn('inline-flex items-center rounded-md font-medium whitespace-nowrap transition-colors disabled:cursor-not-allowed',
        variants[variant], variant !== 'link' && sizes[size], className)} {...rest}>
      {loading ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : icon}
      {children}
    </button>
  )
})

// ------------------------------------------------------------------ Badge
const tones: Record<Tone, string> = {
  approve: 'bg-approve-bg text-approve ring-approve/20',
  note: 'bg-note-bg text-note ring-note/20',
  hold: 'bg-hold-bg text-hold ring-hold/25',
  reject: 'bg-reject-bg text-reject ring-reject/20',
  neutral: 'bg-neutral-bg text-neutral ring-slate-300/50',
  info: 'bg-brand-50 text-brand-700 ring-brand-200',
  running: 'bg-brand-50 text-brand-700 ring-brand-200',
}

export function Badge({ tone = 'neutral', className, children, icon }: { tone?: Tone; className?: string; children: ReactNode; icon?: ReactNode }) {
  return (
    <span className={cn('inline-flex items-center gap-1 rounded-sm px-1.5 py-0.5 text-xs font-medium ring-1 ring-inset whitespace-nowrap', tones[tone], className)}>
      {icon}
      {children}
    </span>
  )
}

export const toneText: Record<Tone, string> = {
  approve: 'text-approve', note: 'text-note', hold: 'text-hold', reject: 'text-reject', neutral: 'text-neutral',
  info: 'text-brand-700', running: 'text-brand-700',
}
export const toneBg: Record<Tone, string> = {
  approve: 'bg-approve-bg', note: 'bg-note-bg', hold: 'bg-hold-bg', reject: 'bg-reject-bg', neutral: 'bg-neutral-bg',
  info: 'bg-brand-50', running: 'bg-brand-50',
}
export const toneBorder: Record<Tone, string> = {
  approve: 'border-approve/30', note: 'border-note/30', hold: 'border-hold/30', reject: 'border-reject/30',
  neutral: 'border-line', info: 'border-brand-200', running: 'border-brand-200',
}

// ------------------------------------------------------------------ Card
export function Card({ className, children, ...rest }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn('min-w-0 rounded-lg border border-line bg-surface shadow-card', className)} {...rest}>{children}</div>
}

export function CardHeader({ title, description, actions, className, icon }: {
  title: ReactNode; description?: ReactNode; actions?: ReactNode; className?: string; icon?: ReactNode
}) {
  return (
    <div className={cn('flex flex-wrap items-start justify-between gap-3 border-b border-line px-4 py-3', className)}>
      <div className="min-w-0">
        <h2 className="flex items-center gap-2 text-sm font-semibold">{icon}{title}</h2>
        {description && <p className="mt-0.5 text-xs text-muted">{description}</p>}
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  )
}

export function CardBody({ className, children }: { className?: string; children: ReactNode }) {
  return <div className={cn('p-4', className)}>{children}</div>
}

// ------------------------------------------------------------------ form controls
const field = 'h-9 w-full rounded-md border border-line-strong bg-white px-3 text-sm text-ink placeholder:text-subtle ' +
  'focus:border-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-100 disabled:bg-slate-50'

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(function Input({ className, ...rest }, ref) {
  return <input ref={ref} className={cn(field, className)} {...rest} />
})

export const Select = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement>>(function Select({ className, children, ...rest }, ref) {
  return <select ref={ref} className={cn(field, 'pr-8', className)} {...rest}>{children}</select>
})

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(function Textarea({ className, ...rest }, ref) {
  return <textarea ref={ref} className={cn(field, 'h-auto min-h-[84px] py-2', className)} {...rest} />
})

export function Label({ htmlFor, children, hint }: { htmlFor?: string; children: ReactNode; hint?: ReactNode }) {
  return (
    <label htmlFor={htmlFor} className="mb-1 block text-xs font-medium text-ink">
      {children}
      {hint && <span className="ml-1 font-normal text-subtle">{hint}</span>}
    </label>
  )
}

// ------------------------------------------------------------------ misc
export function Skeleton({ className }: { className?: string }) {
  return <div className={cn('animate-pulse rounded bg-slate-200/70', className)} aria-hidden />
}

export function Dl({ items, className, cols = 2 }: { items: [ReactNode, ReactNode][]; className?: string; cols?: 1 | 2 | 3 }) {
  return (
    <dl className={cn('grid gap-x-6 gap-y-2.5', cols === 1 ? 'grid-cols-1' : cols === 2 ? 'grid-cols-1 sm:grid-cols-2' : 'grid-cols-1 sm:grid-cols-2 lg:grid-cols-3', className)}>
      {items.map(([k, v], i) => (
        <div key={i} className="min-w-0">
          <dt className="text-xs text-muted">{k}</dt>
          <dd className="mt-0.5 break-words text-sm text-ink">{v ?? '—'}</dd>
        </div>
      ))}
    </dl>
  )
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn('font-mono text-[12.5px]', className)}>{children}</span>
}

export function Progress({ value, tone = 'info', label }: { value: number; tone?: Tone; label: string }) {
  const pct = Math.max(0, Math.min(100, value))
  const fill: Record<Tone, string> = { approve: 'bg-approve', note: 'bg-note', hold: 'bg-hold', reject: 'bg-reject', neutral: 'bg-slate-400', info: 'bg-brand-600', running: 'bg-brand-600' }
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200" role="progressbar" aria-valuenow={Math.round(pct)}
      aria-valuemin={0} aria-valuemax={100} aria-label={label}>
      <div className={cn('h-full rounded-full', fill[tone])} style={{ width: `${pct}%` }} />
    </div>
  )
}
