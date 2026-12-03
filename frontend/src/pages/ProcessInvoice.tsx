import { useMutation, useQuery } from '@tanstack/react-query'
import { FileText, FileUp, Info, Loader2, Play, RefreshCcw, ScanLine, Trash2, UploadCloud } from 'lucide-react'
import { useRef, useState, type DragEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { Callout, EmptyState, ErrorState, LoadingBlock, PageHeader } from '@/components/common'
import { PdfViewer } from '@/components/pdf/PdfViewer'
import { Badge, Button, Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/overlay'
import { EmailPanel, ScenarioPanel } from '@/components/domain/IntakePanels'
import { api, ApiError, newIdempotencyKey, urls } from '@/lib/api'
import { cn, formatBytes } from '@/lib/format'
import type { Sample } from '@/lib/types'

type Selection =
  | { kind: 'file'; file: File; url: string; key: string }
  | { kind: 'sample'; sample: Sample; key: string }

async function looksLikePdf(file: File): Promise<boolean> {
  const head = new Uint8Array(await file.slice(0, 1024).arrayBuffer())
  const text = new TextDecoder('latin1').decode(head)
  return text.includes('%PDF-')
}

export default function ProcessInvoice() {
  const navigate = useNavigate()
  const inputRef = useRef<HTMLInputElement>(null)
  const [sel, setSel] = useState<Selection | null>(null)
  const [pages, setPages] = useState<number | null>(null)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [fileError, setFileError] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  const [tab, setTab] = useState('upload')
  const status = useQuery({ queryKey: ['system-status'], queryFn: api.systemStatus, staleTime: 60_000 })
  const samples = useQuery({ queryKey: ['samples'], queryFn: api.samples, staleTime: Infinity })
  const maxMb = status.data?.limits.max_upload_mb ?? 20

  const submit = useMutation({
    mutationFn: (s: Selection) => (s.kind === 'file' ? api.processUpload(s.file, s.key) : api.processSample(s.sample.sample_id, s.key)),
    onSuccess: (res) => {
      if (res.replayed) toast.info('This selection was already submitted - showing the existing run.')
      else toast.success('Processing started')
      navigate(`/runs/${res.run_id}`)
    },
  })

  const choose = async (file: File | undefined) => {
    setFileError(null)
    submit.reset()
    if (!file) return
    if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') return setFileError('Only PDF files are supported.')
    if (file.size === 0) return setFileError('The file is empty.')
    if (file.size > maxMb * 1024 * 1024) return setFileError(`The file is ${formatBytes(file.size)}; the limit is ${maxMb} MB.`)
    if (!(await looksLikePdf(file))) return setFileError('This file does not look like a PDF (no PDF signature found).')
    if (sel?.kind === 'file') URL.revokeObjectURL(sel.url)
    setPages(null)
    setPreviewError(null)
    setSel({ kind: 'file', file, url: URL.createObjectURL(file), key: newIdempotencyKey() })
  }
  const chooseSample = (sample: Sample) => {
    if (sel?.kind === 'file') URL.revokeObjectURL(sel.url)
    submit.reset()
    setFileError(null)
    setPages(sample.page_count)
    setPreviewError(null)
    setSel({ kind: 'sample', sample, key: newIdempotencyKey() })
  }
  const clear = () => {
    if (sel?.kind === 'file') URL.revokeObjectURL(sel.url)
    setSel(null)
    setPages(null)
    submit.reset()
    if (inputRef.current) inputRef.current.value = ''
  }
  const onDrop = (e: DragEvent) => { e.preventDefault(); setDragging(false); void choose(e.dataTransfer.files?.[0]) }

  const name = sel?.kind === 'file' ? sel.file.name : sel?.sample.filename
  const size = sel?.kind === 'file' ? sel.file.size : sel?.sample.size_bytes
  const err = submit.error instanceof ApiError ? submit.error : null

  return (
    <div>
      <PageHeader title="Process invoice"
        description="Upload a supplier invoice (PDF) or choose a dataset sample. The system reads it, checks the vendor and purchase order, validates the amounts against policy and records a decision. You can watch each stage live." />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
        <Card className="self-start">
          <Tabs value={tab} onValueChange={setTab}>
            <div className="px-3 pt-2"><TabsList>
              <TabsTrigger value="upload">Upload PDF</TabsTrigger>
              <TabsTrigger value="guided">Guided demo</TabsTrigger>
              <TabsTrigger value="samples">All samples</TabsTrigger>
              <TabsTrigger value="email">From e-mail</TabsTrigger>
            </TabsList></div>
            <TabsContent value="upload">
              <p className="px-4 pt-3 text-xs text-muted">PDF only · up to {maxMb} MB · up to {status.data?.limits.max_pdf_pages ?? 30} pages · digital or scanned</p>
            <CardBody>
              <div onDragOver={(e) => { e.preventDefault(); setDragging(true) }} onDragLeave={() => setDragging(false)} onDrop={onDrop}
                className={cn('flex flex-col items-center justify-center rounded-lg border-2 border-dashed px-6 py-8 text-center transition-colors',
                  dragging ? 'border-brand-500 bg-brand-50' : 'border-line-strong bg-slate-50/60')}>
                <UploadCloud className="h-8 w-8 text-brand-600" aria-hidden />
                <p className="mt-2 text-sm font-medium">Drag and drop an invoice PDF here</p>
                <p className="text-xs text-muted">or</p>
                <Button className="mt-2" size="sm" onClick={() => inputRef.current?.click()} icon={<FileUp className="h-3.5 w-3.5" />}>Browse files</Button>
                <input ref={inputRef} type="file" accept="application/pdf,.pdf" className="sr-only" aria-label="Choose an invoice PDF"
                  onChange={(e) => void choose(e.target.files?.[0])} />
              </div>
              {fileError && <div className="mt-3"><Callout tone="reject" title="File not accepted">{fileError}</Callout></div>}
            </CardBody>
            </TabsContent>
            <TabsContent value="guided">
              <p className="px-4 pt-3 text-xs text-muted">Prepared scenarios for a walkthrough. Each runs the real pipeline on a real PDF; the outcome is decided live.</p>
              {samples.data ? <ScenarioPanel samples={samples.data} onPreview={chooseSample} /> : <LoadingBlock />}
            </TabsContent>
            <TabsContent value="samples">
              <p className="px-4 pt-3 text-xs text-muted">Real PDFs; they take exactly the same path as an upload.</p>
              {samples.isLoading ? <LoadingBlock /> : samples.isError ? <ErrorState error={samples.error} onRetry={() => samples.refetch()} /> : (
              <ul className="max-h-[520px] divide-y divide-line overflow-y-auto scrollbar-thin">
                {(samples.data ?? []).map((s, idx, all) => {
                  const header = idx === 0 || all[idx - 1].group !== s.group ? s.group : null
                  const active = sel?.kind === 'sample' && sel.sample.sample_id === s.sample_id
                  return (
                    <li key={s.sample_id}>
                      {header && <p className="bg-slate-50 px-4 py-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted">{header}</p>}
                      <button type="button" onClick={() => chooseSample(s)} aria-pressed={active}
                        className={cn('flex w-full items-center gap-3 px-4 py-2.5 text-left transition-colors hover:bg-slate-50', active && 'bg-brand-50/70')}>
                        {s.text_layer === false ? <ScanLine className="h-4 w-4 shrink-0 text-hold" aria-hidden /> : <FileText className="h-4 w-4 shrink-0 text-brand-600" aria-hidden />}
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-[13px] font-medium">{s.vendor_hint} · {s.label}</span>
                          <span className="block truncate font-mono text-[11.5px] text-muted">{s.filename}</span>
                        </span>
                        <span className="hidden text-right text-xs text-muted sm:block">{s.page_count ?? '?'} page{s.page_count === 1 ? '' : 's'} · {formatBytes(s.size_bytes)}</span>
                        <Badge tone={s.text_layer === false ? 'hold' : 'neutral'}>{s.text_layer === false ? 'Scanned (OCR)' : 'Digital'}</Badge>
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
            </TabsContent>
            <TabsContent value="email"><EmailPanel /></TabsContent>
          </Tabs>
        </Card>

        <Card className="flex min-w-0 flex-col">
          <CardHeader title={name ?? 'Preview'} icon={<FileText className="h-4 w-4 text-muted" />}
            description={sel ? `${formatBytes(size)}${pages ? ` · ${pages} page${pages === 1 ? '' : 's'}` : ''}${sel.kind === 'sample' ? ` · dataset sample (${sel.sample.text_layer === false ? 'image-only, OCR will be used' : 'digital text layer'})` : ''}` : 'Select a file or a sample to preview it'}
            actions={sel && <>
              {sel.kind === 'file' && <Button size="sm" variant="ghost" onClick={() => inputRef.current?.click()} icon={<RefreshCcw className="h-3.5 w-3.5" />}>Replace</Button>}
              <Button size="sm" variant="ghost" onClick={clear} icon={<Trash2 className="h-3.5 w-3.5" />}>Remove</Button>
            </>} />
          <CardBody className="flex flex-1 flex-col gap-3">
            {!sel ? <EmptyState icon={FileText} title="Nothing selected" description="The document preview appears here before you start processing." className="flex-1" /> : (
              <>
                <PdfViewer key={sel.kind === 'file' ? sel.url : sel.sample.sample_id} file={sel.kind === 'file' ? sel.url : urls.sampleFile(sel.sample.sample_id)}
                  openUrl={sel.kind === 'file' ? sel.url : urls.sampleFile(sel.sample.sample_id)} title={name} height="h-[520px]"
                  onLoaded={setPages} onError={setPreviewError} />
                {previewError && (
                  <Callout tone="hold" title="The preview could not render this PDF">
                    It may be damaged or password-protected. You can still submit it: the server validates it and will explain any problem.
                  </Callout>
                )}
                {err && (
                  <Callout tone="reject" title={err.isNetwork ? 'Backend unreachable' : 'The document was not accepted'}>
                    {err.message}{err.code && !err.isNetwork ? ` (${err.code})` : ''}
                  </Callout>
                )}
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-line bg-slate-50 px-3 py-2.5">
                  <p className="flex items-start gap-2 text-xs text-muted">
                    <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
                    Text layer vs OCR and the extraction method are chosen automatically. Submitting twice is safe: the same selection always maps to the same run.
                  </p>
                  <Button variant="primary" onClick={() => submit.mutate(sel)} loading={submit.isPending} disabled={submit.isPending}
                    icon={<Play className="h-4 w-4" />}>
                    {submit.isPending ? 'Starting…' : 'Process invoice'}
                  </Button>
                </div>
                {submit.isPending && <p className="flex items-center gap-2 text-xs text-muted"><Loader2 className="h-3.5 w-3.5 animate-spin" />Uploading and queueing…</p>}
              </>
            )}
          </CardBody>
        </Card>
      </div>
    </div>
  )
}
