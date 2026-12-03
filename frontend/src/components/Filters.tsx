import { Search, X } from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'
import { cn } from '@/lib/format'
import { Input, Select } from './ui/primitives'

/** Search box that commits after the user pauses typing (300 ms) or presses Enter. */
export function SearchInput({ value, onChange, placeholder, className, label = 'Search' }: {
  value: string; onChange: (v: string) => void; placeholder?: string; className?: string; label?: string
}) {
  const [text, setText] = useState(value)
  useEffect(() => setText(value), [value])
  useEffect(() => {
    if (text === value) return
    const t = setTimeout(() => onChange(text.trim()), 300)
    return () => clearTimeout(t)
  }, [text, value, onChange])
  return (
    <div className={cn('relative w-full sm:w-64', className)}>
      <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-subtle" aria-hidden />
      <Input aria-label={label} value={text} placeholder={placeholder} className="pl-8 pr-8"
        onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') onChange(text.trim()) }} />
      {text && (
        <button type="button" aria-label="Clear search" onClick={() => { setText(''); onChange('') }}
          className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-subtle hover:text-ink">
          <X className="h-3.5 w-3.5" />
        </button>
      )}
    </div>
  )
}

export function FilterSelect({ label, value, onChange, options, className }: {
  label: string; value: string; onChange: (v: string) => void; options: [string, string][]; className?: string
}) {
  return (
    <Select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} className={cn('w-auto min-w-[150px]', className)}>
      {options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
    </Select>
  )
}

export function DateInput({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  return (
    <label className="flex items-center gap-1.5 text-xs text-muted">
      <span className="whitespace-nowrap">{label}</span>
      <Input type="date" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} className="h-9 w-[150px]" />
    </label>
  )
}

export function FilterBar({ children, actions }: { children: ReactNode; actions?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2.5">
      <div className="flex flex-wrap items-center gap-2">{children}</div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}
