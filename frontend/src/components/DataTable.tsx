import { flexRender, getCoreRowModel, getSortedRowModel, useReactTable, type ColumnDef, type RowSelectionState,
  type SortingState } from '@tanstack/react-table'
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { cn } from '@/lib/format'
import { EmptyState, ErrorState } from './common'
import { Button, Skeleton } from './ui/primitives'

export interface ColumnMeta { align?: 'right' | 'center'; sortKey?: string; className?: string }

export interface DataTableProps<T> {
  data: T[]
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  columns: ColumnDef<T, any>[]
  loading?: boolean
  error?: unknown
  onRetry?: () => void
  total?: number
  page?: number
  pageSize?: number
  onPageChange?: (page: number) => void
  sort?: { key: string; desc: boolean } | null
  onSortChange?: (sort: { key: string; desc: boolean }) => void
  onRowClick?: (row: T) => void
  rowHref?: (row: T) => string
  getRowId?: (row: T) => string
  empty?: ReactNode
  selectable?: boolean
  onSelectionChange?: (rows: T[]) => void
  dense?: boolean
  caption?: string
}

export function DataTable<T>({ data, columns, loading, error, onRetry, total, page = 0, pageSize = 25, onPageChange, sort,
  onSortChange, onRowClick, getRowId, empty, selectable, onSelectionChange, dense, caption }: DataTableProps<T>) {
  const [clientSort, setClientSort] = useState<SortingState>([])
  const [selection, setSelection] = useState<RowSelectionState>({})
  const manualSort = Boolean(onSortChange)
  const allColumns: ColumnDef<T, unknown>[] = selectable ? [{
    id: '_select',
    header: ({ table }) => (
      <input type="checkbox" aria-label="Select all rows on this page" className="h-3.5 w-3.5 accent-brand-700"
        checked={table.getIsAllRowsSelected()} onChange={table.getToggleAllRowsSelectedHandler()} onClick={(e) => e.stopPropagation()} />
    ),
    cell: ({ row }) => (
      <input type="checkbox" aria-label="Select row" className="h-3.5 w-3.5 accent-brand-700"
        checked={row.getIsSelected()} onChange={row.getToggleSelectedHandler()} onClick={(e) => e.stopPropagation()} />
    ),
    enableSorting: false,
  }, ...columns] : columns
  const table = useReactTable({
    data, columns: allColumns, getRowId,
    state: { sorting: manualSort ? [] : clientSort, rowSelection: selection },
    onSortingChange: setClientSort,
    onRowSelectionChange: (updater) => {
      const next = typeof updater === 'function' ? updater(selection) : updater
      setSelection(next)
      if (onSelectionChange) {
        const ids = new Set(Object.keys(next).filter((k) => next[k]))
        onSelectionChange(table.getRowModel().rows.filter((r) => ids.has(r.id)).map((r) => r.original))
      }
    },
    enableRowSelection: selectable,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: manualSort ? undefined : getSortedRowModel(),
    manualSorting: manualSort,
  })
  const pages = total !== undefined ? Math.max(1, Math.ceil(total / pageSize)) : 1
  const cellPad = dense ? 'px-3 py-1.5' : 'px-3 py-2.5'

  if (error) return <ErrorState error={error} onRetry={onRetry} />
  return (
    <div className="min-w-0">
      <div className="overflow-x-auto scrollbar-thin">
        <table className="w-full min-w-max border-collapse text-left text-[13px]">
          {caption && <caption className="sr-only">{caption}</caption>}
          <thead>
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id} className="border-b border-line bg-slate-50/80">
                {hg.headers.map((h) => {
                  const meta = (h.column.columnDef.meta ?? {}) as ColumnMeta
                  const sortable = manualSort ? Boolean(meta.sortKey) : h.column.getCanSort() && h.column.id !== '_select'
                  const active = manualSort ? sort?.key === meta.sortKey : h.column.getIsSorted()
                  const desc = manualSort ? sort?.desc : h.column.getIsSorted() === 'desc'
                  const onClick = !sortable ? undefined : manualSort
                    ? () => onSortChange?.({ key: meta.sortKey!, desc: sort?.key === meta.sortKey ? !sort?.desc : true })
                    : h.column.getToggleSortingHandler()
                  return (
                    <th key={h.id} scope="col" aria-sort={active ? (desc ? 'descending' : 'ascending') : undefined}
                      className={cn('h-9 whitespace-nowrap px-3 text-[11.5px] font-semibold uppercase tracking-wide text-muted',
                        meta.align === 'right' && 'text-right', meta.align === 'center' && 'text-center', meta.className)}>
                      {h.isPlaceholder ? null : sortable ? (
                        <button type="button" onClick={onClick}
                          className={cn('inline-flex items-center gap-1 rounded hover:text-ink', meta.align === 'right' && 'flex-row-reverse')}>
                          {flexRender(h.column.columnDef.header, h.getContext())}
                          {active ? (desc ? <ArrowDown className="h-3 w-3" /> : <ArrowUp className="h-3 w-3" />) : <ArrowUpDown className="h-3 w-3 opacity-40" />}
                        </button>
                      ) : flexRender(h.column.columnDef.header, h.getContext())}
                    </th>
                  )
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {loading && data.length === 0 ? Array.from({ length: 6 }).map((_, i) => (
              <tr key={i} className="border-b border-line">
                {allColumns.map((_c, j) => <td key={j} className={cellPad}><Skeleton className="h-4 w-full max-w-[140px]" /></td>)}
              </tr>
            )) : table.getRowModel().rows.map((row) => (
              <tr key={row.id}
                onClick={onRowClick ? () => onRowClick(row.original) : undefined}
                onKeyDown={onRowClick ? (e) => { if (e.key === 'Enter') onRowClick(row.original) } : undefined}
                tabIndex={onRowClick ? 0 : undefined}
                className={cn('border-b border-line last:border-b-0 transition-colors', onRowClick && 'cursor-pointer hover:bg-brand-50/50 focus:bg-brand-50/60 focus:outline-none',
                  row.getIsSelected() && 'bg-brand-50/60', loading && 'opacity-60')}>
                {row.getVisibleCells().map((cell) => {
                  const meta = (cell.column.columnDef.meta ?? {}) as ColumnMeta
                  return (
                    <td key={cell.id} className={cn(cellPad, 'align-middle', meta.align === 'right' && 'text-right num', meta.align === 'center' && 'text-center', meta.className)}>
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!loading && data.length === 0 && (empty ?? <EmptyState title="No records" description="Nothing matches the current filters." />)}
      {total !== undefined && onPageChange && total > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-3 py-2 text-xs text-muted">
          <span className="num">{page * pageSize + 1}–{Math.min(total, (page + 1) * pageSize)} of {total.toLocaleString('en-IN')}</span>
          <div className="flex items-center gap-1">
            <Button size="sm" variant="ghost" disabled={page === 0} onClick={() => onPageChange(page - 1)} aria-label="Previous page"
              icon={<ChevronLeft className="h-4 w-4" />}>Prev</Button>
            <span className="num px-1">Page {page + 1} / {pages}</span>
            <Button size="sm" variant="ghost" disabled={page + 1 >= pages} onClick={() => onPageChange(page + 1)} aria-label="Next page">
              Next<ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
