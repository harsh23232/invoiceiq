import { ChevronLeft, ChevronRight, ExternalLink, FileWarning, Loader2, Maximize2, MoveHorizontal, ZoomIn, ZoomOut } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Document, Page, pdfjs } from 'react-pdf'
import { cn } from '@/lib/format'
import { Button } from '../ui/primitives'
import { Dialog, DialogContent } from '../ui/overlay'

pdfjs.GlobalWorkerOptions.workerSrc = new URL('pdfjs-dist/build/pdf.worker.min.mjs', import.meta.url).toString()

export interface PdfViewerProps {
  file: string | File
  openUrl?: string
  title?: string
  focusPage?: number | null
  onLoaded?: (pages: number) => void
  onError?: (message: string) => void
  className?: string
  height?: string
  allowExpand?: boolean
}

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null)
  const [width, setWidth] = useState(0)
  useEffect(() => {
    if (!ref.current) return
    const ro = new ResizeObserver(([e]) => setWidth(Math.floor(e.contentRect.width)))
    ro.observe(ref.current)
    return () => ro.disconnect()
  }, [])
  return [ref, width] as const
}

export default function PdfViewerImpl({ file, openUrl, title = 'Invoice document', focusPage, onLoaded, onError, className,
  height = 'h-[640px]', allowExpand = true }: PdfViewerProps) {
  const [pages, setPages] = useState(0)
  const [page, setPage] = useState(1)
  const [zoom, setZoom] = useState(1)
  const [error, setError] = useState<string | null>(null)
  const [expanded, setExpanded] = useState(false)
  const [ref, width] = useWidth<HTMLDivElement>()

  useEffect(() => { if (focusPage && focusPage >= 1 && (!pages || focusPage <= pages)) setPage(focusPage) }, [focusPage, pages])

  const pageWidth = Math.max(200, (width - 32) * zoom)
  return (
    <div className={cn('flex min-w-0 flex-col overflow-hidden rounded-lg border border-line bg-white', className)}>
      <div className="flex flex-wrap items-center gap-1 border-b border-line bg-slate-50 px-2 py-1.5" role="toolbar" aria-label="Document controls">
        <Button size="icon" variant="ghost" aria-label="Previous page" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}><ChevronLeft className="h-4 w-4" /></Button>
        <span className="num min-w-[64px] text-center text-xs text-muted" aria-live="polite">{pages ? `${page} / ${pages}` : '– / –'}</span>
        <Button size="icon" variant="ghost" aria-label="Next page" disabled={!pages || page >= pages} onClick={() => setPage((p) => p + 1)}><ChevronRight className="h-4 w-4" /></Button>
        <span className="mx-1 h-5 w-px bg-line" aria-hidden />
        <Button size="icon" variant="ghost" aria-label="Zoom out" disabled={zoom <= 0.5} onClick={() => setZoom((z) => Math.max(0.5, +(z - 0.25).toFixed(2)))}><ZoomOut className="h-4 w-4" /></Button>
        <span className="num w-11 text-center text-xs text-muted">{Math.round(zoom * 100)}%</span>
        <Button size="icon" variant="ghost" aria-label="Zoom in" disabled={zoom >= 3} onClick={() => setZoom((z) => Math.min(3, +(z + 0.25).toFixed(2)))}><ZoomIn className="h-4 w-4" /></Button>
        <Button size="icon" variant="ghost" onClick={() => setZoom(1)} aria-label="Fit to width" title="Fit to width"><MoveHorizontal className="h-4 w-4" /></Button>
        <div className="ml-auto flex items-center gap-1">
          {allowExpand && <Button size="icon" variant="ghost" aria-label="Expanded view" onClick={() => setExpanded(true)}><Maximize2 className="h-4 w-4" /></Button>}
          {openUrl && (
            <a href={openUrl} target="_blank" rel="noopener noreferrer"
              aria-label="Open original document" title="Open original document" className="inline-flex h-8 items-center gap-1.5 rounded-md px-2.5 text-[13px] font-medium text-muted hover:bg-slate-100 hover:text-ink">
              <ExternalLink className="h-3.5 w-3.5" /> Open
            </a>
          )}
        </div>
      </div>
      <div ref={ref} className={cn('overflow-auto bg-slate-100/80 p-4 scrollbar-thin', height)}>
        {error ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 text-center text-sm text-muted" role="alert">
            <FileWarning className="h-6 w-6 text-reject" />
            <p className="font-medium text-ink">The PDF could not be displayed</p>
            <p className="max-w-sm text-xs">{error}</p>
          </div>
        ) : (
          <Document file={file} loading={<Spinner />} error={<span />}
            onLoadSuccess={(d) => { setPages(d.numPages); onLoaded?.(d.numPages) }}
            onLoadError={(e) => { const m = e?.message || 'Unreadable PDF'; setError(m); onError?.(m) }}
            className="flex justify-center">
            {width > 0 && (
              <Page pageNumber={page} width={pageWidth} renderTextLayer={false} renderAnnotationLayer={false}
                loading={<Spinner />} className="shadow-pop" />
            )}
          </Document>
        )}
      </div>
      {allowExpand && (
        <Dialog open={expanded} onOpenChange={setExpanded}>
          <DialogContent title={title} wide className="max-w-6xl">
            {expanded && <PdfViewerImpl file={file} openUrl={openUrl} focusPage={page} allowExpand={false} height="h-[75vh]" />}
          </DialogContent>
        </Dialog>
      )}
    </div>
  )
}

function Spinner() {
  return (
    <div className="flex h-60 items-center justify-center gap-2 text-sm text-muted">
      <Loader2 className="h-4 w-4 animate-spin" /> Rendering document…
    </div>
  )
}
