import { useQuery, useQueryClient } from '@tanstack/react-query'
import { createColumnHelper } from '@tanstack/react-table'
import { AlertTriangle, ArrowRight, Ban, CheckCircle2, Clock, Copy, Gauge, Landmark, Layers, RefreshCw, Timer, Upload,
  Wallet } from 'lucide-react'
import { Bar, BarChart, CartesianGrid, Cell, Legend, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Link, useNavigate } from 'react-router-dom'
import { DataTable } from '@/components/DataTable'
import { Callout, DecisionBadge, EmptyState, ErrorState, LoadingBlock, MetricCard, Money, PageHeader, ReasonCode,
  RunStatusBadge } from '@/components/common'
import { FilterSelect } from '@/components/Filters'
import { Button, Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { useUrlParams } from '@/hooks/useUrlParams'
import { api } from '@/lib/api'
import { formatDate, formatDateTime, formatDuration, formatMoney, formatMoneyCompact, humanize,
  timeAgo, toNumber } from '@/lib/format'
import { CATEGORY_LABELS, DECISION_META, extractionMethodLabel } from '@/lib/labels'
import type { Decision, InvoiceRow, RunSummary } from '@/lib/types'

export const DECISION_COLORS: Record<Decision, string> = { APPROVE: '#0f7b4f', APPROVE_WITH_NOTE: '#0e7490', HOLD: '#c98a12', REJECT: '#b42318' }
const DECISIONS: Decision[] = ['APPROVE', 'APPROVE_WITH_NOTE', 'HOLD', 'REJECT']

const col = createColumnHelper<RunSummary>()
const recentColumns = [
  col.accessor('invoice_number', { header: 'Invoice', cell: (c) => <span className="font-medium">{c.getValue() ?? <span className="text-subtle">{c.row.original.original_filename}</span>}</span> }),
  col.accessor('vendor_name', { header: 'Vendor', cell: (c) => <span className="block max-w-[200px] truncate">{c.getValue() ?? '—'}</span> }),
  col.accessor('grand_total', { header: 'Amount', meta: { align: 'right' }, cell: (c) => formatMoney(c.getValue(), c.row.original.currency) }),
  col.accessor('po_id', { header: 'PO', cell: (c) => c.getValue() ?? '—' }),
  col.accessor('extraction_method', { header: 'Extraction', cell: (c) => <span className="text-muted">{extractionMethodLabel(c.getValue())}</span> }),
  col.accessor('created_at', { header: 'Processed', cell: (c) => <span className="text-muted" title={formatDateTime(c.getValue())}>{timeAgo(c.getValue())}</span> }),
  col.accessor('decision', { header: 'Outcome', cell: (c) => c.getValue() ? <DecisionBadge decision={c.getValue()} /> : <RunStatusBadge status={c.row.original.status} /> }),
  col.accessor('duration_ms', { header: 'Duration', meta: { align: 'right' }, cell: (c) => formatDuration(c.getValue()) }),
]

function ChartTip({ active, payload, label, money }: { active?: boolean; payload?: { name: string; value: number; color?: string; payload?: { fill?: string } }[]; label?: string; money?: boolean }) {
  if (!active || !payload?.length) return null
  return (
    <div className="rounded-md border border-line bg-white px-3 py-2 text-xs shadow-pop">
      {label && <p className="mb-1 font-medium">{label}</p>}
      {payload.map((p) => (
        <p key={p.name} className="num flex items-center gap-2">
          <span className="h-2 w-2 rounded-sm" style={{ background: p.color ?? p.payload?.fill }} />
          {p.name}: <b>{money ? formatMoney(p.value) : p.value}</b>
        </p>
      ))}
    </div>
  )
}

export default function Overview() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [params, setParams] = useUrlParams({ days: '14' })
  const days = Number(params.days)
  const summary = useQuery({ queryKey: ['dashboard', 'summary'], queryFn: api.dashboardSummary, refetchInterval: 30_000 })
  const activity = useQuery({ queryKey: ['dashboard', 'activity', days], queryFn: () => api.activity(days) })
  const dist = useQuery({ queryKey: ['dashboard', 'distribution'], queryFn: api.distribution })
  const exc = useQuery({ queryKey: ['dashboard', 'exceptions'], queryFn: api.exceptions })
  const recent = useQuery({ queryKey: ['dashboard', 'recent'], queryFn: () => api.recentRuns(8), refetchInterval: 15_000 })
  const pending = useQuery({ queryKey: ['reviews', 'top-pending'], queryFn: () => api.reviews({ status: 'ACTIVE', limit: 5, sort: 'grand_total', order: 'desc' }) })
  const runtimeInv = useQuery({ queryKey: ['invoices', 'runtime-latest'], queryFn: () => api.invoices({ origin: 'RUNTIME', limit: 100, sort: 'created_at', order: 'desc' }) })

  const s = summary.data
  const byType = s?.decisions_by_type
  const approvals = byType ? byType.APPROVE + byType.APPROVE_WITH_NOTE : 0
  const refresh = () => qc.invalidateQueries({ queryKey: ['dashboard'] }).then(() => qc.invalidateQueries({ queryKey: ['reviews'] }))

  const donut = DECISIONS.map((d) => ({ name: DECISION_META[d].label, key: d, value: byType?.[d] ?? 0 })).filter((x) => x.value > 0)
  const series = (activity.data?.series ?? []).map((p) => ({ ...p, label: formatDate(p.date).slice(0, 6) }))
  const hasActivity = series.some((p) => p.runs_created > 0)
  const cats = Object.entries(exc.data?.by_category ?? {}).map(([k, v]) => ({ name: CATEGORY_LABELS[k] ?? humanize(k), value: v }))
  const values = DECISIONS.map((d) => ({ name: DECISION_META[d].short, key: d, value: toNumber(dist.data?.value_by_decision_inr?.[d]?.total_inr) }))
    .filter((x) => x.value > 0)
  const insights = (codes: string[]) => (runtimeInv.data?.items ?? []).filter((i) => i.reason_codes.some((c) => codes.includes(c))).slice(0, 4)

  if (summary.isError) return <><PageHeader title="Accounts Payable Overview" /><Card><ErrorState error={summary.error} onRetry={() => summary.refetch()} /></Card></>
  const empty = s && s.processing_submissions.value === 0

  return (
    <div>
      <PageHeader title="Accounts Payable Overview"
        description="Live processing activity, decisions and exceptions for this workspace. Every figure is read from the system of record."
        actions={<>
          <FilterSelect label="Activity range" value={params.days} onChange={(v) => setParams({ days: v })}
            options={[['7', 'Last 7 days'], ['14', 'Last 14 days'], ['30', 'Last 30 days'], ['90', 'Last 90 days']]} />
          <Button size="md" onClick={refresh} icon={<RefreshCw className="h-4 w-4" />} aria-label="Refresh dashboard">Refresh</Button>
          <Button variant="primary" onClick={() => navigate('/process')} icon={<Upload className="h-4 w-4" />}>Process invoice</Button>
        </>} />

      {empty && (
        <Card className="mb-4">
          <EmptyState icon={Upload} title="No invoices processed yet"
            description="Upload an invoice or pick one of the dataset samples. Each one runs the full pipeline: extraction, vendor and PO checks, financial validation and a policy decision."
            action={<Button variant="primary" onClick={() => navigate('/process')} icon={<Upload className="h-4 w-4" />}>Process your first invoice</Button>} />
        </Card>
      )}

      <section aria-label="Key metrics" className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <MetricCard loading={!s} label="Submissions" icon={Layers} value={s?.processing_submissions.value}
          sub={s && `${s.unique_financial_invoices.value} unique invoices · ${s.retries.value} retries`} definition={s?.processing_submissions.definition} />
        <MetricCard loading={!s} label="Auto-approved" icon={CheckCircle2} tone="approve" value={approvals}
          sub={s && `${byType?.APPROVE_WITH_NOTE ?? 0} with a note · of ${s.decisions_recorded.value} decisions`} definition="APPROVE + APPROVE_WITH_NOTE runtime decisions" />
        <MetricCard loading={!s} label="Awaiting review" icon={Clock} tone="hold" value={s?.pending_reviews.value}
          sub={s && <>worth {formatMoney(s.value_awaiting_review_inr.value)}</>} definition={s?.pending_reviews.definition} />
        <MetricCard loading={!s} label="Rejected" icon={Ban} tone="reject" value={byType?.REJECT}
          sub={s && `${s.duplicate_detections.value} duplicate detections`} definition="REJECT runtime decisions (policy forbids payment)" />
        <MetricCard loading={!s} label="Straight-through" icon={Gauge} value={s?.auto_approval_rate_percent.value === null || s?.auto_approval_rate_percent.value === undefined ? '—' : `${s.auto_approval_rate_percent.value}%`}
          sub={s && `${s.auto_approval_rate_percent.numerator ?? 0} / ${s.auto_approval_rate_percent.denominator ?? 0} decisions`} definition={s?.auto_approval_rate_percent.definition} />
        <MetricCard loading={!s} label="Avg processing" icon={Timer} value={formatDuration(s?.average_processing_duration_ms.value ?? null)}
          sub={s && `over ${s.average_processing_duration_ms.denominator ?? 0} completed runs`} definition={s?.average_processing_duration_ms.definition} />
      </section>

      <section aria-label="Value metrics" className="mt-3 grid grid-cols-2 gap-3 xl:grid-cols-4">
        <MetricCard loading={!s} label="Approved value" icon={Wallet} tone="approve" value={<Money value={s?.approved_value_inr.value} />}
          sub={s && <>ex-GST {formatMoney(s.approved_value_ex_gst_inr.value)} committed against POs</>} definition={s?.approved_value_inr.definition} />
        <MetricCard loading={!s} label="Value awaiting review" icon={Landmark} tone="hold" value={<Money value={s?.value_awaiting_review_inr.value} />}
          sub="held, not consumed from PO authorisation" definition={s?.value_awaiting_review_inr.definition} />
        <MetricCard loading={!s} label="Duplicates detected" icon={Copy} tone="reject" value={s?.duplicate_detections.value} definition={s?.duplicate_detections.definition} />
        <MetricCard loading={!s} label="Technical failures" icon={AlertTriangle} tone="neutral" value={s?.technical_failures.value}
          sub={s && `${s.interrupted_runs.value} interrupted · separate from business rejections`} definition={s?.technical_failures.definition} />
      </section>
      {s && <p className="mt-2 text-xs text-muted">{s.seed_history_invoices.value} historical invoices were imported with the dataset; they are part of PO balances but are not counted as processed here.</p>}

      <div className="mt-4 grid gap-4 xl:grid-cols-3">
        <Card>
          <CardHeader title="Decision distribution" description="All runtime decisions" />
          <CardBody className="h-[260px]">
            {dist.isLoading ? <LoadingBlock /> : donut.length === 0 ? <EmptyState title="No decisions yet" /> : (
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie isAnimationActive={false} data={donut} dataKey="value" nameKey="name" innerRadius="55%" outerRadius="80%" paddingAngle={2} stroke="none">
                    {donut.map((d) => <Cell key={d.key} fill={DECISION_COLORS[d.key]} />)}
                  </Pie>
                  <Tooltip content={<ChartTip />} />
                  <Legend iconType="square" iconSize={9} wrapperStyle={{ fontSize: 12 }} />
                </PieChart>
              </ResponsiveContainer>
            )}
          </CardBody>
        </Card>
        <Card className="xl:col-span-2">
          <CardHeader title="Processing activity" description={`Runs and decisions per day, last ${days} days (UTC)`} />
          <CardBody className="h-[260px]">
            {activity.isLoading ? <LoadingBlock /> : !hasActivity ? <EmptyState title="No activity in this range" /> : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={series} margin={{ top: 4, right: 8, left: -18, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e3e8ef" vertical={false} />
                  <XAxis dataKey="label" tick={{ fontSize: 11, fill: '#5b6b80' }} tickLine={false} axisLine={{ stroke: '#e3e8ef' }} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: '#5b6b80' }} tickLine={false} axisLine={false} />
                  <Tooltip content={<ChartTip />} cursor={{ fill: '#eef3fb' }} />
                  <Legend iconType="square" iconSize={9} wrapperStyle={{ fontSize: 12 }} />
                  {DECISIONS.map((d) => <Bar isAnimationActive={false} key={d} dataKey={d} name={DECISION_META[d].short} stackId="d" fill={DECISION_COLORS[d]} maxBarSize={28} />)}
                  <Bar isAnimationActive={false} dataKey="runs_failed" name="Technical failure" stackId="d" fill="#8593a6" maxBarSize={28} />
                </BarChart>
              </ResponsiveContainer>
            )}
          </CardBody>
        </Card>
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-3">
        <Card>
          <CardHeader title="Exceptions by category" description="Reason codes on held and rejected invoices" />
          <CardBody className="h-[250px]">
            {exc.isLoading ? <LoadingBlock /> : cats.length === 0 ? <EmptyState title="No exceptions recorded" /> : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={cats} layout="vertical" margin={{ top: 0, right: 12, left: 8, bottom: 0 }}>
                  <XAxis type="number" allowDecimals={false} hide />
                  <YAxis type="category" dataKey="name" width={150} tick={{ fontSize: 11.5, fill: '#334155' }} tickLine={false} axisLine={false} />
                  <Tooltip content={<ChartTip />} cursor={{ fill: '#eef3fb' }} />
                  <Bar isAnimationActive={false} dataKey="value" name="Findings" fill="#2b4f9e" radius={[0, 3, 3, 0]} maxBarSize={18} />
                </BarChart>
              </ResponsiveContainer>
            )}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Invoice value by decision" description="Grand totals of runtime invoices (incl. GST)" />
          <CardBody className="h-[250px]">
            {dist.isLoading ? <LoadingBlock /> : values.length === 0 ? <EmptyState title="No invoice value yet" /> : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={values} margin={{ top: 4, right: 8, left: 4, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e3e8ef" vertical={false} />
                  <XAxis dataKey="name" tick={{ fontSize: 11, fill: '#5b6b80' }} tickLine={false} axisLine={{ stroke: '#e3e8ef' }} />
                  <YAxis tickFormatter={formatMoneyCompact} tick={{ fontSize: 11, fill: '#5b6b80' }} tickLine={false} axisLine={false} width={56} />
                  <Tooltip content={<ChartTip money />} cursor={{ fill: '#eef3fb' }} />
                  <Bar isAnimationActive={false} dataKey="value" name="Value" radius={[3, 3, 0, 0]} maxBarSize={40}>
                    {values.map((v) => <Cell key={v.key} fill={DECISION_COLORS[v.key]} />)}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            )}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Needs attention" description="Highest-value open reviews"
            actions={<Link to="/reviews?status=ACTIVE" className="text-xs font-medium text-brand-600 hover:underline">Review queue</Link>} />
          <div className="divide-y divide-line">
            {pending.isLoading ? <LoadingBlock /> : (pending.data?.items.length ?? 0) === 0 ? <EmptyState title="Review queue is clear" /> :
              pending.data!.items.map((r) => (
                <Link key={r.review_id} to={`/reviews/${r.review_id}`} className="flex items-center gap-3 px-4 py-2.5 hover:bg-slate-50">
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[13px] font-medium">{r.invoice_number ?? 'No invoice number'} · {r.vendor_name ?? 'Unknown vendor'}</p>
                    <p className="truncate text-xs text-muted">{CATEGORY_LABELS[r.category] ?? r.category} · waiting {timeAgo(r.created_at).replace(' ago', '')}</p>
                  </div>
                  <Money value={r.grand_total} className="text-[13px]" />
                  <ArrowRight className="h-4 w-4 text-subtle" aria-hidden />
                </Link>
              ))}
          </div>
        </Card>
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-3">
        <Card className="xl:col-span-2">
          <CardHeader title="Recent processing" description="Latest runs; select a row for the full timeline and evidence"
            actions={<Link to="/runs" className="text-xs font-medium text-brand-600 hover:underline">All runs</Link>} />
          <DataTable data={recent.data ?? []} columns={recentColumns} loading={recent.isLoading} error={recent.error}
            onRetry={() => recent.refetch()} onRowClick={(r) => navigate(`/runs/${r.run_id}`)} getRowId={(r) => r.run_id} dense
            empty={<EmptyState title="No runs yet" description="Processed invoices appear here." />} caption="Recent processing runs" />
        </Card>
        <Card>
          <CardHeader title="Actionable insights" description="From the latest 100 runtime invoices" />
          <CardBody className="space-y-4">
            <InsightList title="Top exception reasons">
              {Object.entries(exc.data?.by_reason_code ?? {}).slice(0, 5).map(([code, n]) => (
                <li key={code} className="flex items-center justify-between gap-2"><ReasonCode code={code} /><span className="num text-xs text-muted">{n}×</span></li>
              ))}
            </InsightList>
            <InsightGroup title="Duplicate detections" rows={insights(['DUPLICATE_INVOICE', 'SUSPECTED_DUPLICATE'])} />
            <InsightGroup title="Overbilling warnings" rows={insights(['PO_BALANCE_EXCEEDED', 'QUANTITY_EXCEEDED'])} />
            <InsightGroup title="Bank detail mismatches" rows={insights(['BANK_DETAILS_CHANGED'])} />
            <Callout tone="neutral">Blocked or held amounts are not "savings": they are invoices waiting for, or excluded from, payment.</Callout>
          </CardBody>
        </Card>
      </div>
    </div>
  )
}

function InsightList({ title, children }: { title: string; children: React.ReactNode }) {
  const items = Array.isArray(children) ? children : [children]
  return (
    <div>
      <p className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted">{title}</p>
      {items.length === 0 || (Array.isArray(children) && children.length === 0) ? <p className="text-xs text-subtle">None recorded.</p>
        : <ul className="space-y-1.5">{children}</ul>}
    </div>
  )
}

function InsightGroup({ title, rows }: { title: string; rows: InvoiceRow[] }) {
  return (
    <InsightList title={title}>
      {rows.map((r) => (
        <li key={r.invoice_id}>
          <Link to={`/invoices/${r.invoice_id}`} className="flex items-center justify-between gap-2 rounded text-[13px] hover:text-brand-700">
            <span className="truncate">{r.invoice_number_raw ?? r.invoice_id} · {r.vendor_name ?? r.vendor_name_raw ?? '—'}</span>
            <DecisionBadge decision={r.decision} />
          </Link>
        </li>
      ))}
    </InsightList>
  )
}
