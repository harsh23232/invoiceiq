import { lazy, Suspense } from 'react'
import { Skeleton } from '../ui/primitives'
import type { PdfViewerProps } from './PdfViewerImpl'

// pdf.js is large: load it only when a document is actually displayed.
const Impl = lazy(() => import('./PdfViewerImpl'))

export function PdfViewer(props: PdfViewerProps) {
  return (
    <Suspense fallback={<Skeleton className={props.height ?? 'h-[640px]'} />}>
      <Impl key={typeof props.file === 'string' ? props.file : `${props.file.name}:${props.file.size}`} {...props} />
    </Suspense>
  )
}
