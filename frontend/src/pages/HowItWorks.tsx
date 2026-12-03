import { useQuery } from '@tanstack/react-query'
import { ArrowDown, ArrowRight, Bot, CheckCircle2, Clock, FileText, Inbox, Lock, Mail, ScanLine, Scale, ShieldCheck,
  Upload, UserCheck, XCircle, type LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { PageHeader, usePolicy } from '@/components/common'
import { Badge, Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { api } from '@/lib/api'
import { cn, formatMoney } from '@/lib/format'
import { PROVIDER_LABELS } from '@/lib/labels'

type Kind = 'ai' | 'rule' | 'human' | 'io'
const KIND: Record<Kind, { label: string; cls: string; icon: LucideIcon }> = {
  ai: { label: 'AI / OCR reads', cls: 'border-violet-300 bg-violet-50', icon: Bot },
  rule: { label: 'Deterministic policy rule', cls: 'border-brand-200 bg-brand-50/60', icon: Scale },
  human: { label: 'Person decides', cls: 'border-amber-300 bg-hold-bg', icon: UserCheck },
  io: { label: 'Input / record', cls: 'border-line-strong bg-white', icon: FileText },
}

function Step({ kind, title, text, icon }: { kind: Kind; title: string; text: ReactNode; icon?: LucideIcon }) {
  const k = KIND[kind]
  const Icon = icon ?? k.icon
  return (
    <div className={cn('min-w-0 flex-1 rounded-md border px-3 py-2.5', k.cls)}>
      <p className="flex items-center gap-1.5 text-[13px] font-semibold"><Icon className="h-4 w-4 shrink-0" aria-hidden />{title}</p>
      <p className="mt-1 text-xs leading-snug text-ink/75">{text}</p>
    </div>
  )
}

function Lane({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <div className="grid gap-2 lg:grid-cols-[150px_minmax(0,1fr)] lg:items-stretch">
      <div className="flex items-center gap-2 lg:flex-col lg:items-start lg:justify-center">
        <span className="num flex h-6 w-6 items-center justify-center rounded-full bg-brand-800 text-xs font-semibold text-white">{n}</span>
        <span className="text-sm font-semibold">{title}</span>
      </div>
      <div className="flex flex-col gap-2 md:flex-row md:items-stretch">{children}</div>
    </div>
  )
}

const Arrow = () => (
  <div className="flex justify-center py-0.5 text-subtle" aria-hidden><ArrowDown className="h-4 w-4" /></div>
)

export default function HowItWorks() {
  const health = useQuery({ queryKey: ['provider-health'], queryFn: api.providerHealth, staleTime: 60_000 })
  const policy = usePolicy()
  const p = policy.data?.policy as Record<string, Record<string, Record<string, string> | string>> | undefined
  const tol = p?.tolerances as Record<string, Record<string, string>> | undefined
  const limit = (p?.approval_limits as Record<string, string> | undefined)?.auto_approve_max_grand_total_inr
  const ai = health.data?.is_ai
  return (
    <div>
      <PageHeader title="How InvoiceIQ decides"
        description="An invoice goes from PDF to a reasoned decision in five steps. AI only reads the document; every decision is made by written policy rules, and anything uncertain goes to a person." />
      <div className="mb-4 flex flex-wrap gap-2">
        {(Object.keys(KIND) as Kind[]).map((k) => { const K = KIND[k]; return (
          <span key={k} className={cn('inline-flex items-center gap-1.5 rounded border px-2 py-1 text-xs', K.cls)}><K.icon className="h-3.5 w-3.5" />{K.label}</span>) })}
        <Badge tone={ai ? 'info' : 'hold'} className="whitespace-normal text-left">Extraction now: {PROVIDER_LABELS[health.data?.active_provider ?? ''] ?? health.data?.active_provider ?? '…'}</Badge>
      </div>

      <Card>
        <CardHeader title="The process map" description="Every box is a real stage you can watch live on a processing run" />
        <CardBody className="space-y-1">
          <Lane n={1} title="Receive">
            <Step kind="io" icon={Upload} title="Upload or sample" text="A PDF is dropped in the browser." />
            <Step kind="io" icon={Mail} title="E-mail" text="Each PDF attached to an e-mail becomes its own case; the e-mail text is never obeyed." />
            <Step kind="rule" icon={FileText} title="Document check" text="File type, size, pages and a fingerprint so the same file is recognised again." />
          </Lane>
          <Arrow />
          <Lane n={2} title="Read">
            <Step kind="ai" icon={ScanLine} title="Text or OCR" text="Digital text is read directly; scanned pages and photos are straightened and OCR'd." />
            <Step kind="ai" title="Extract fields" text={<>{ai ? 'An AI model' : 'The extractor'} pulls invoice number, dates, vendor, GSTIN, PO, lines and totals. Each value is checked against the document text; anything it cannot find is flagged, never guessed.</>} />
            <Step kind="rule" title="Required fields" text="Invoice number, date, vendor, currency and total must be present." />
          </Lane>
          <Arrow />
          <Lane n={3} title="Match">
            <Step kind="rule" title="Vendor" text="Exact GSTIN and registered name. A similar-looking name alone never confirms a vendor." />
            <Step kind="rule" title="Purchase order" text="The cited PO is checked (exists, owned, open, currency). With no PO cited, a candidate is only suggested - never picked silently." />
          </Lane>
          <Arrow />
          <Lane n={4} title="Validate">
            <Step kind="rule" title="Amounts and GST" text={<>Line maths, totals, GST type and rate. Price and amount tolerance: {tol?.unit_price?.max_pct ?? '…'}% and at most {formatMoney(tol?.unit_price?.max_abs_impact_inr ?? null)}.</>} />
            <Step kind="rule" title="Duplicates" text="Same file, or the same vendor's invoice number in any format (ACME/26-27/0451 = ACME-26-27-451)." />
            <Step kind="rule" title="PO authorisation" text={<>Everything billed so far plus this invoice must stay within the PO; quantities within +{tol?.quantity?.max_cumulative_overage_pct ?? '…'}% in total, across all invoices.</>} />
            <Step kind="rule" title="Bank and limits" text={<>Bank details must match the verified vendor record; totals above {formatMoney(limit ?? null)} need a controller.</>} />
          </Lane>
          <Arrow />
          <Lane n={5} title="Decide and record">
            <Step kind="rule" icon={Scale} title="Decision" text="The most serious finding wins: Reject › Hold › Approve with note › Approve. Every finding is recorded and explained." />
            <Step kind="rule" icon={Lock} title="Record" text="Checks re-run under a database lock, then the decision and the PO commitment are saved together - or not at all." />
          </Lane>
        </CardBody>
      </Card>

      <div className="mt-4 grid gap-4 lg:grid-cols-3">
        <Outcome tone="approve" icon={CheckCircle2} title="Approved" text="Eligible for the payment workflow; the PO balance is reduced. Approval is not payment." to="/invoices?decision=APPROVE" link="Approved invoices" />
        <Outcome tone="hold" icon={Clock} title="Held for review" text="A person resolves it: confirm a PO, request a corrected invoice, verify bank details by call-back, or reject. Nobody can simply 'approve anyway'." to="/reviews" link="Review queue" />
        <Outcome tone="reject" icon={XCircle} title="Rejected" text="Policy forbids payment (blocked or unknown vendor, duplicate, closed or cancelled PO). Nothing is consumed from the PO." to="/invoices?decision=REJECT" link="Rejected invoices" />
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="Where AI is used - and where it is not" icon={<Bot className="h-4 w-4 text-violet-600" />} />
          <CardBody className="grid gap-4 text-[13px] sm:grid-cols-2">
            <div>
              <p className="mb-1.5 font-medium text-approve">AI does</p>
              <ul className="list-disc space-y-1 pl-4 text-ink/80">
                <li>Read messy layouts, scans and photos into structured fields</li>
                <li>Return its evidence for every field</li>
              </ul>
            </div>
            <div>
              <p className="mb-1.5 font-medium text-reject">AI never</p>
              <ul className="list-disc space-y-1 pl-4 text-ink/80">
                <li>Approves, rejects or overrides a rule</li>
                <li>Follows instructions written inside an invoice or e-mail</li>
                <li>Changes vendor bank details or PO balances</li>
              </ul>
            </div>
            <p className="text-xs text-muted sm:col-span-2">If the AI provider is down or unsure, the invoice is held or the run is marked as a technical failure - it is never guessed into an approval.</p>
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Edge cases this handles" icon={<ShieldCheck className="h-4 w-4 text-brand-600" />}
            actions={<Link to="/process" className="text-xs font-medium text-brand-600 hover:underline">Run them in the guided demo</Link>} />
          <CardBody>
            <ul className="grid gap-x-4 gap-y-1.5 text-[13px] sm:grid-cols-2">
              {['Scanned or photographed invoices', 'Bundled lines vs itemised POs', 'Invoices re-sent in another number format',
                'Partial deliveries against one PO', 'Over-billing spread across several invoices', 'Changed bank details (payment fraud)',
                'Missing PO number or invoice number', 'GST printed inclusive of tax', 'Blocked, unknown or look-alike vendors',
                'Totals that do not add up', 'Corrected resubmissions after a hold', 'New layouts: read by AI, otherwise safely held'].map((t) => (
                <li key={t} className="flex items-start gap-1.5"><CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-approve" />{t}</li>))}
            </ul>
          </CardBody>
        </Card>
      </div>
      <p className="mt-4 flex items-center gap-1.5 text-xs text-muted"><Inbox className="h-3.5 w-3.5" />Limits and tolerances on this page are read live from the business policy (v{policy.data?.policy_version ?? '…'}). <Link to="/policy" className="text-brand-600 hover:underline">See the full policy <ArrowRight className="inline h-3 w-3" /></Link></p>
    </div>
  )
}

function Outcome({ tone, icon: Icon, title, text, to, link }: { tone: 'approve' | 'hold' | 'reject'; icon: LucideIcon; title: string; text: string; to: string; link: string }) {
  const cls = { approve: 'border-approve/30 bg-approve-bg text-approve', hold: 'border-hold/30 bg-hold-bg text-hold', reject: 'border-reject/30 bg-reject-bg text-reject' }[tone]
  return (
    <div className={cn('rounded-lg border px-4 py-3', cls)}>
      <p className="flex items-center gap-2 font-semibold"><Icon className="h-5 w-5" />{title}</p>
      <p className="mt-1 text-[13px] text-ink/80">{text}</p>
      <Link to={to} className="mt-2 inline-block text-xs font-medium text-brand-700 hover:underline">{link} →</Link>
    </div>
  )
}
