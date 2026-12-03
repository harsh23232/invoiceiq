import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, FolderInput, Inbox, Mail, Play } from 'lucide-react'
import { useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { api, newIdempotencyKey } from '@/lib/api'
import { cn, formatDateTime, shortId, timeAgo } from '@/lib/format'
import type { Sample } from '@/lib/types'
import { Callout, EmptyState } from '../common'
import { Badge, Button, Mono } from '../ui/primitives'

/** Guided demo: each scenario describes the INPUT situation and the business question it tests - never the
 * expected outcome. Every one runs the real pipeline on a real PDF. */
const SCENARIOS: { id: string; title: string; tests: string }[] = [
  { id: 'inv_01_acme.pdf', title: 'Clean digital invoice', tests: 'Happy path: every line, price, tax and total against the PO.' },
  { id: 'inv_06_evergreen.pdf', title: 'Scanned image, one bundled line', tests: 'OCR, and matching one lump-sum line to a three-line PO without inventing a split.' },
  { id: 'inv_05_acme.pdf', title: 'An invoice sent a second time', tests: 'Duplicate detection when the number is formatted differently.' },
  { id: 'inv_04_brightpath.pdf', title: 'Second instalment of a three-part PO', tests: 'Partial billing and remaining PO balance.' },
  { id: 'inv_11_cloudnine.pdf', title: 'Hours billed on a nearly-used PO', tests: 'Cumulative over-billing across several invoices.' },
  { id: 'inv_09_cloudnine.pdf', title: 'Bank account differs from the master', tests: 'Payment-fraud control: changed bank details.' },
  { id: 'inv_07_deccan.pdf', title: 'No PO number on the invoice', tests: 'Finding the right PO without guessing.' },
  { id: 'unseen/U1_deccan_tally_style.pdf', title: 'Brand-new invoice layout', tests: 'Generalisation to a format the system was never built against.' },
  { id: 'unseen/U2_evergreen_phone_scan.pdf', title: 'Phone photo of an invoice', tests: 'Rotated, noisy image-only input.' },
]

export function ScenarioPanel({ samples, onPreview }: { samples: Sample[]; onPreview: (s: Sample) => void }) {
  const navigate = useNavigate()
  const byId = Object.fromEntries(samples.map((s) => [s.sample_id, s]))
  const run = useMutation({
    mutationFn: (id: string) => api.processSample(id, newIdempotencyKey()),
    onSuccess: (r) => navigate(`/runs/${r.run_id}`),
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not start'),
  })
  return (
    <ol className="divide-y divide-line">
      {SCENARIOS.map((sc, i) => {
        const s = byId[sc.id]
        return (
          <li key={sc.id} className="flex items-start gap-3 px-4 py-2.5">
            <span className="num mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-brand-50 text-[11px] font-semibold text-brand-700">{i + 1}</span>
            <div className="min-w-0 flex-1">
              <p className="text-[13px] font-medium">{sc.title}{sc.id.startsWith('unseen/') && <Badge tone="info" className="ml-2">not in dataset</Badge>}</p>
              <p className="text-xs text-muted">{sc.tests}</p>
              <p className="font-mono text-[11px] text-subtle">{sc.id.replace('unseen/', '')}</p>
            </div>
            <div className="flex shrink-0 gap-1">
              <Button size="sm" variant="ghost" disabled={!s} onClick={() => s && onPreview(s)}>Preview</Button>
              <Button size="sm" variant="primary" disabled={!s || run.isPending} loading={run.isPending && run.variables === sc.id}
                onClick={() => run.mutate(sc.id)} icon={<Play className="h-3.5 w-3.5" />}>Run</Button>
            </div>
          </li>
        )
      })}
      {samples.length > 0 && !byId['unseen/U1_deccan_tally_style.pdf'] && (
        <li className="px-4 py-2 text-xs text-muted">New-layout scenarios appear after running <code className="font-mono">python scripts/generate_demo_inputs.py</code>.</li>
      )}
    </ol>
  )
}

export function EmailPanel() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const ref = useRef<HTMLInputElement>(null)
  const [drag, setDrag] = useState(false)
  const status = useQuery({ queryKey: ['intake', 'status'], queryFn: api.intakeStatus, refetchInterval: 15_000 })
  const recent = useQuery({ queryKey: ['intake', 'recent'], queryFn: api.intakeRecent, refetchInterval: 10_000 })
  const send = useMutation({
    mutationFn: (f: File) => api.intakeEmail(f),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ['intake'] })
      void qc.invalidateQueries({ queryKey: ['runs'] })
      const queued = r.attachments.filter((a) => a.run_id)
      if (queued.length === 1) navigate(`/runs/${queued[0].run_id}`)
      else toast.success(`${queued.length} invoice(s) from this e-mail are processing`)
    },
  })
  const pick = (f?: File) => {
    if (f) send.mutate(f)
    if (ref.current) ref.current.value = ''   // allow choosing the same file again
  }
  const r = send.data
  const st = status.data
  return (
    <div className="space-y-3 p-4">
      <p className="text-[13px] text-muted">Invoices usually arrive by e-mail. Each PDF attachment becomes its own run through the same pipeline;
        the e-mail text is recorded but never treated as an instruction. Re-sending the same e-mail never processes it twice.</p>
      <div onDragOver={(e) => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); pick(e.dataTransfer.files?.[0]) }}
        className={cn('flex flex-col items-center rounded-lg border-2 border-dashed px-4 py-6 text-center', drag ? 'border-brand-500 bg-brand-50' : 'border-line-strong bg-slate-50/60')}>
        <Mail className="h-7 w-7 text-brand-600" aria-hidden />
        <p className="mt-1.5 text-sm font-medium">Drop an e-mail (.eml) here</p>
        <p className="text-xs text-muted">Save the message from Outlook or Gmail ("Download message") and drop it</p>
        <Button className="mt-2" size="sm" loading={send.isPending} onClick={() => ref.current?.click()}>Choose .eml file</Button>
        <input ref={ref} type="file" accept=".eml,message/rfc822" className="sr-only" aria-label="Choose an e-mail file" onChange={(e) => pick(e.target.files?.[0])} />
      </div>
      {send.error && <Callout tone="reject" title="E-mail not accepted">{send.error.message}</Callout>}
      {r && (
        <div className="rounded-md border border-line p-3 text-[13px]">
          <p className="font-medium">{r.subject ?? '(no subject)'} <span className="font-normal text-muted">from {r.sender ?? 'unknown sender'}</span></p>
          {r.attachments.length === 0 && <p className="mt-1 text-hold">No PDF attachment found - nothing was processed.</p>}
          <ul className="mt-1.5 space-y-1">{r.attachments.map((a) => (
            <li key={a.filename + a.run_id} className="flex flex-wrap items-center gap-2">
              <Badge tone={a.status === 'REJECTED' ? 'reject' : a.status === 'ALREADY_SUBMITTED' ? 'neutral' : 'approve'}>
                {a.status === 'ALREADY_SUBMITTED' ? 'Already processed' : a.status === 'QUEUED' ? 'Processing' : 'Rejected'}</Badge>
              <span>{a.filename}</span>
              {a.run_id && <Link className="ml-auto inline-flex items-center gap-1 text-xs text-brand-600 hover:underline" to={`/runs/${a.run_id}`}>Open run <ArrowRight className="h-3 w-3" /></Link>}
              {a.error && <span className="text-xs text-reject">{a.error}</span>}
            </li>))}</ul>
          {r.ignored.length > 0 && <p className="mt-1 text-xs text-muted">Ignored: {r.ignored.join(', ')}</p>}
        </div>
      )}
      <div className="grid gap-2 sm:grid-cols-2">
        <div className="rounded-md border border-line px-3 py-2 text-xs">
          <p className="flex items-center gap-1.5 font-medium text-ink"><FolderInput className="h-3.5 w-3.5" />Inbox folder</p>
          {st ? (st.inbox_watch.enabled ? <p className="mt-0.5 text-muted">Watching <Mono>{st.inbox_watch.path}</Mono> · {st.inbox_watch.processed} processed</p>
            : <p className="mt-0.5 text-muted">Off (set INVOICEIQ_EMAIL_INBOX_WATCH=true)</p>) : '…'}
        </div>
        <div className="rounded-md border border-line px-3 py-2 text-xs">
          <p className="flex items-center gap-1.5 font-medium text-ink"><Inbox className="h-3.5 w-3.5" />Mailbox (IMAP)</p>
          {st ? (st.imap.configured ? <p className="mt-0.5 text-muted">{st.imap.user} @ {st.imap.host} · {st.imap.processed} processed{st.imap.last_error ? ` · ${st.imap.last_error}` : ''}</p>
            : <p className="mt-0.5 text-muted">Not configured (INVOICEIQ_IMAP_HOST / USER / PASSWORD in the backend)</p>) : '…'}
        </div>
      </div>
      <div>
        <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">Recent e-mails</p>
        {(recent.data?.length ?? 0) === 0 ? <EmptyState title="No e-mails received yet" className="py-4" /> : (
          <ul className="divide-y divide-line rounded-md border border-line text-[13px]">{recent.data!.map((e) => {
            const d = e.details ?? {}
            const atts = Array.isArray(d.attachments) ? d.attachments : []
            return (
              <li key={e.id} className="flex flex-wrap items-center gap-2 px-3 py-2">
                <Badge tone={e.action === 'EMAIL_REJECTED' ? 'hold' : 'info'}>{e.action === 'EMAIL_REJECTED' ? 'No PDF' : `${atts.length} PDF`}</Badge>
                <span className="min-w-0 flex-1 truncate">{String(d.subject ?? '(no subject)')} <span className="text-muted">· {String(d.from ?? '')}</span></span>
                <span className="text-xs text-muted" title={formatDateTime(e.received_at)}>{e.channel.replace('intake:', '')} · {timeAgo(e.received_at)}</span>
                {atts.map((a, j) => a && typeof a === 'object' && !Array.isArray(a) && a.run_id ? (
                  <Link key={j} to={`/runs/${String(a.run_id)}`} className="font-mono text-[11px] text-brand-600 hover:underline">{shortId(String(a.run_id))}</Link>) : null)}
              </li>
            )
          })}</ul>
        )}
      </div>
    </div>
  )
}
