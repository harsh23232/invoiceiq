import { useQuery } from '@tanstack/react-query'
import { CheckCircle2, Download, FlaskConical, XCircle } from 'lucide-react'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Callout, EmptyState, ErrorState, LoadingBlock, MetricCard, PageHeader } from '@/components/common'
import { Badge, Button, Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { api } from '@/lib/api'
import { downloadCsv, stamp } from '@/lib/csv'
import { cn, formatDateTime, formatDuration, humanize } from '@/lib/format'
import { DECISION_META } from '@/lib/labels'
import type { Decision, Json, JsonObject } from '@/lib/types'

const obj = (v: Json | undefined): JsonObject => (v && typeof v === 'object' && !Array.isArray(v) ? v : {})
const arr = (v: Json | undefined): JsonObject[] => (Array.isArray(v) ? v.map(obj) : [])
const s = (v: Json | undefined): string => (v === null || v === undefined ? '—' : String(v))
const ratio = (v: Json | undefined): number | null => {
  const m = /^(\d+)\/(\d+)/.exec(s(v))
  return m && Number(m[2]) > 0 ? (Number(m[1]) / Number(m[2])) * 100 : null
}
const DECS: Decision[] = ['APPROVE', 'APPROVE_WITH_NOTE', 'HOLD', 'REJECT']

function Ok({ v }: { v: Json | undefined }) {
  if (v === true) return <CheckCircle2 className="h-4 w-4 text-approve" aria-label="correct" />
  if (v === false) return <XCircle className="h-4 w-4 text-reject" aria-label="incorrect" />
  return <span className="text-subtle">—</span>
}

export default function Evaluation() {
  const q = useQuery({ queryKey: ['evaluation'], queryFn: api.evaluation })
  if (q.isError) return <Card><ErrorState error={q.error} onRetry={() => q.refetch()} /></Card>
  if (!q.data) return <LoadingBlock rows={10} />
  const reps = q.data.reports
  if (!q.data.available) {
    return (
      <div>
        <PageHeader title="Evaluation" />
        <Card><EmptyState icon={FlaskConical} title="No evaluation report yet"
          description={<>Run <code className="font-mono text-xs">python scripts/evaluate_decisions.py</code> and <code className="font-mono text-xs">python scripts/evaluate_invoice_analysis.py</code>; their reports appear here. Metrics are never computed or estimated in the UI.</>} /></Card>
      </div>
    )
  }
  const dec = obj(reps.decisions?.data)
  const ext = obj(reps.extraction?.data)
  const doc = obj(reps.document_extraction?.data)
  const gen = obj(reps.generalization?.data)
  const gs = obj(gen.summary)
  const ds = obj(dec.summary), es = obj(ext.summary), xs = obj(doc.summary)
  const extByFile = Object.fromEntries(arr(ext.documents).map((d) => [s(d.filename), d]))
  const docByFile = Object.fromEntries(arr(doc.documents).map((d) => [s(d.filename), d]))
  const rows = arr(dec.invoices).map((r) => {
    const f = s(r.filename), e = extByFile[f] ?? {}, dd = docByFile[f] ?? {}
    return { r, e, dd, f, stateOk: Object.keys(obj(r.metric_mismatches)).length === 0 && r.decision !== undefined }
  })
  const matrix: Record<string, Record<string, number>> = {}
  for (const { r } of rows) { const ex = s(r.expected_decision), ac = s(r.decision); matrix[ex] = matrix[ex] ?? {}; matrix[ex][ac] = (matrix[ex][ac] ?? 0) + 1 }
  const fieldAcc = Object.entries(obj(es.field_accuracy_by_field)).map(([k, v]) => ({ field: humanize(k.replace('line.', 'line ')), pct: ratio(v) ?? 0, label: s(v) }))
  const byType: Record<string, { n: number; ms: number; correct: number }> = {}
  for (const { r, dd } of rows) {
    const t = s(dd.document_type)
    byType[t] = byType[t] ?? { n: 0, ms: 0, correct: 0 }
    byType[t].n += 1; byType[t].ms += Number(dd.processing_ms ?? 0); byType[t].correct += r.decision_correct === true ? 1 : 0
  }
  const provider = s(ds.extraction_provider ?? es.provider)
  const isAi = ds.is_ai === true || es.is_ai === true
  const exportCsv = () => downloadCsv(`invoiceiq-evaluation-${stamp()}.csv`, rows, [
    { header: 'file', value: (x) => x.f }, { header: 'expected_decision', value: (x) => s(x.r.expected_decision) }, { header: 'actual_decision', value: (x) => s(x.r.decision) },
    { header: 'decision_correct', value: (x) => s(x.r.decision_correct) }, { header: 'reason_codes_correct', value: (x) => s(x.r.codes_correct) },
    { header: 'vendor_correct', value: (x) => s(x.e.vendor_correct) }, { header: 'po_correct', value: (x) => s(x.e.po_correct) },
    { header: 'fields_correct', value: (x) => s(x.e.fields_correct) }, { header: 'metrics_match', value: (x) => x.stateOk },
    { header: 'document_type', value: (x) => s(x.dd.document_type) }, { header: 'text_extraction_ms', value: (x) => s(x.dd.processing_ms) },
  ])
  return (
    <div>
      <PageHeader title="Evaluation" description="Offline evaluation of the real pipeline against the dataset's expected outcomes. Expected values are test inputs only: the decision engine never reads them."
        meta={<>{(['decisions', 'extraction', 'document_extraction', 'generalization'] as const).map((k) => reps[k] && <Badge key={k} tone="neutral">{humanize(k)} report · {formatDateTime(reps[k]!.generated_at)}</Badge>)}</>}
        actions={<Button onClick={exportCsv} icon={<Download className="h-4 w-4" />}>Export CSV</Button>} />
      <div className="mb-4">
        <Callout tone={isAi ? 'info' : 'hold'} title={`Execution: real pipeline · extraction provider "${provider}"${isAi ? '' : ' (deterministic rules, not AI)'}`}>
          These are actual end-to-end results with this provider on the 16 dataset invoices (plus the corrected resubmission in the sequences). {isAi ? 'Every field was read by the AI model and then checked against the document text; the rules (not the model) made each decision. The generalisation section below shows the same pipeline on layouts it was never built against.' : 'Mocked-LLM tests are integration tests and are not reported here. The rules extractor was written against these layouts, so 100% here measures fit to this dataset, not generalisation.'}
        </Callout>
      </div>
      <section className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
        <MetricCard label="Invoices tested" value={s(ds.invoices)} sub={`${arr(ds.technical_failures as Json).length} technical failures`} />
        <MetricCard label="Field extraction" value={s(es.field_accuracy_overall).split(' ')[0]} sub={s(es.field_accuracy_overall).split(' ').slice(1).join(' ')} />
        <MetricCard label="Vendor matching" value={s(es.vendor_accuracy)} />
        <MetricCard label="PO matching" value={s(es.po_accuracy)} />
        <MetricCard label="Decision accuracy" value={s(ds.decision_accuracy)} />
        <MetricCard label="Reason codes" value={s(ds.reason_code_set_exact)} sub={`exact set · primary ${s(ds.primary_reason_accuracy)}`} />
        <MetricCard label="Rule fixtures" value={s(ds.fixtures_correct)} sub={`state changes ${s(ds.fixture_state_changes_correct)}`} />
        <MetricCard label="Sequence steps" value={s(ds.sequence_steps_correct)} sub={`PO state ${s(ds.sequence_states_correct)}`} />
        <MetricCard label="Text coverage" value={xs.text_coverage_percent !== undefined ? `${s(xs.text_coverage_percent)}%` : '—'} sub={`${s(xs.text_coverage_found)}/${s(xs.text_coverage_checked)} reference strings`} />
        <MetricCard label="Avg text extraction" value={formatDuration(Number(xs.avg_processing_ms_all ?? NaN) || null)} sub="digital + OCR (full-run timings are on Processing Runs)" />
        <MetricCard label="Reason-code recall" value={s(ds.reason_code_recall)} sub={`precision ${s(ds.reason_code_precision)}`} />
        <MetricCard label="Metric mismatches" value={arr(ds.invoices_with_metric_mismatch as Json).length} sub="variance / balance vs expected" />
      </section>

      {reps.generalization && (
        <Card className="mt-4">
          <CardHeader title="Generalisation: invoice layouts never seen during development"
            description={`Provider "${s(gs.provider)}" · key fields ${s(gs.key_fields_found)} · vendor ${s(gs.vendor_accuracy)} · PO ${s(gs.po_accuracy)} · decision ${s(gs.decision_accuracy)}`} />
          <CardBody className="space-y-3">
            <Callout tone={gs.is_ai === true ? 'info' : 'hold'} title={gs.is_ai === true ? 'AI extraction on unseen layouts' : 'Rules extractor on unseen layouts (baseline)'}>
              The dataset invoices above measure fit; these measure generalisation. {gs.is_ai === true ? '' : 'The rules extractor was written for the dataset layouts, so it misreads new ones - but no misread invoice was approved: missing or inconsistent fields route to HOLD/REJECT. Real generalisation needs the AI extraction path.'}
            </Callout>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[820px] text-[13px]">
                <thead><tr className="border-b border-line text-left text-[11.5px] uppercase tracking-wide text-muted">
                  <th className="py-2 pr-3">Invoice</th><th className="py-2 pr-3">Scenario</th><th className="py-2 pr-3">Key fields</th>
                  <th className="py-2 pr-3">Expected</th><th className="py-2 pr-3">Actual</th><th className="py-2 pr-3 text-center">Correct</th><th className="py-2">Reason codes</th></tr></thead>
                <tbody>{arr(gen.invoices).map((r) => (
                  <tr key={s(r.file)} className="border-b border-line align-top last:border-0">
                    <td className="py-2 pr-3 font-mono text-xs">{s(r.file)}</td>
                    <td className="max-w-[260px] py-2 pr-3 text-muted">{s(r.why)}</td>
                    <td className="num py-2 pr-3">{s(r.fields_found)}/6</td>
                    <td className="py-2 pr-3">{s(r.expected_decision)}</td><td className="py-2 pr-3">{s(r.decision)}</td>
                    <td className="py-2 pr-3"><span className="flex justify-center"><Ok v={r.decision_correct === true && r.codes_correct === true} /></span></td>
                    <td className="py-2 text-xs text-muted">{Array.isArray(r.reason_codes) ? r.reason_codes.join(', ') : '—'}</td>
                  </tr>))}</tbody>
              </table>
            </div>
          </CardBody>
        </Card>
      )}

      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader title="Decision confusion matrix" description="Rows: expected · columns: actual" />
          <CardBody className="overflow-x-auto">
            <table className="w-full min-w-[460px] text-center text-[13px]">
              <thead><tr><th className="p-2 text-left text-xs text-muted">Expected \ Actual</th>{DECS.map((d) => <th key={d} className="p-2 text-xs font-medium">{DECISION_META[d].short}</th>)}</tr></thead>
              <tbody>{DECS.map((ex) => (
                <tr key={ex}><th className="p-2 text-left text-xs font-medium">{DECISION_META[ex].short}</th>
                  {DECS.map((ac) => { const n = matrix[ex]?.[ac] ?? 0; return (
                    <td key={ac} className={cn('num p-2', n && (ex === ac ? 'bg-approve-bg font-semibold text-approve' : 'bg-reject-bg font-semibold text-reject'))}>{n || '·'}</td>) })}
                </tr>))}</tbody>
            </table>
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Field-level extraction accuracy" description={`Against ground truth · provider ${s(es.provider)}`} />
          <CardBody className="h-[480px]">
            {fieldAcc.length === 0 ? <EmptyState title="No field report" /> : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={fieldAcc} layout="vertical" margin={{ left: 10, right: 16 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e3e8ef" horizontal={false} />
                  <XAxis type="number" domain={[0, 100]} tickFormatter={(v) => `${v}%`} tick={{ fontSize: 11 }} />
                  <YAxis type="category" dataKey="field" width={120} tick={{ fontSize: 11 }} interval={0} />
                  <Tooltip formatter={(_v, _n, item) => [(item?.payload as { label: string }).label, 'correct']} />
                  <Bar isAnimationActive={false} dataKey="pct" fill="#2b4f9e" maxBarSize={12} radius={[0, 3, 3, 0]} />
                </BarChart>
              </ResponsiveContainer>
            )}
          </CardBody>
        </Card>
      </div>

      <Card className="mt-4">
        <CardHeader title="Digital versus scanned documents" description="From the text-extraction and decision reports" />
        <CardBody className="grid gap-3 sm:grid-cols-3">
          {Object.entries(byType).map(([t, v]) => (
            <div key={t} className="rounded-md border border-line px-3 py-2">
              <p className="text-sm font-medium">{humanize(t)} <span className="text-xs text-muted">({v.n} invoices)</span></p>
              <p className="text-xs text-muted">Decision accuracy {v.correct}/{v.n} · mean text extraction {formatDuration(v.n ? v.ms / v.n : null)}</p>
            </div>
          ))}
        </CardBody>
      </Card>

      <Card className="mt-4">
        <CardHeader title="Per-invoice results" description="Expected vs actual for every dataset invoice" />
        <div className="overflow-x-auto">
          <table className="w-full min-w-[1000px] text-[13px]">
            <thead><tr className="border-b border-line bg-slate-50/80 text-left text-[11.5px] uppercase tracking-wide text-muted">
              <th className="px-3 py-2">Invoice file</th><th className="px-3 py-2">Expected</th><th className="px-3 py-2">Actual</th>
              <th className="px-3 py-2 text-center">Decision</th><th className="px-3 py-2 text-center">Reasons</th><th className="px-3 py-2 text-center">Matching</th>
              <th className="px-3 py-2">Extraction</th><th className="px-3 py-2 text-center">Metrics</th><th className="px-3 py-2">Type</th><th className="px-3 py-2 text-right">Text ms</th><th className="px-3 py-2">Details</th></tr></thead>
            <tbody>{rows.map(({ r, e, dd, f, stateOk }) => (
              <tr key={f} className="border-b border-line last:border-0">
                <td className="px-3 py-2 font-mono text-xs">{f}</td>
                <td className="px-3 py-2">{s(r.expected_decision)}</td><td className="px-3 py-2">{s(r.decision)}</td>
                <td className="px-3 py-2"><span className="flex justify-center"><Ok v={r.decision_correct} /></span></td>
                <td className="px-3 py-2"><span className="flex justify-center"><Ok v={r.codes_correct} /></span></td>
                <td className="px-3 py-2"><span className="flex justify-center"><Ok v={e.vendor_correct === undefined ? null : e.vendor_correct === true && e.po_correct === true} /></span></td>
                <td className="px-3 py-2 num">{s(e.fields_correct)}</td>
                <td className="px-3 py-2"><span className="flex justify-center"><Ok v={stateOk} /></span></td>
                <td className="px-3 py-2">{humanize(s(dd.document_type))}</td>
                <td className="num px-3 py-2 text-right">{s(dd.processing_ms)}</td>
                <td className="max-w-[240px] px-3 py-2 text-xs text-muted">{r.error ? s(r.error) : arr(r.metric_mismatches as Json).length ? 'metric mismatch' : (r.reason_codes as Json[] | undefined)?.join(', ')}</td>
              </tr>))}</tbody>
          </table>
        </div>
      </Card>

      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader title="Isolated rule fixtures" description={`${s(ds.fixtures_correct)} correct`} />
          <ul className="max-h-[360px] divide-y divide-line overflow-y-auto text-[13px]">{arr(dec.fixtures).map((x) => (
            <li key={s(x.fixture_id)} className="flex items-center gap-3 px-4 py-2"><Ok v={x.correct} /><span className="font-mono text-xs">{s(x.fixture_id)}</span>
              <span className="min-w-0 flex-1 truncate">{s(x.name)}</span><span className="text-xs text-muted">{s(x.decision)}</span></li>))}</ul>
        </Card>
        <Card>
          <CardHeader title="Stateful sequences" description="Ledger rows and PO state checked after every step" />
          <ul className="divide-y divide-line text-[13px]">{arr(dec.sequences).map((x) => (
            <li key={`${s(x.sequence)}-${s(x.step)}`} className="flex flex-wrap items-center gap-3 px-4 py-2"><Ok v={x.correct === true && x.state_correct === true} />
              <span className="font-mono text-xs">{s(x.sequence)} #{s(x.step)}</span><span className="min-w-0 flex-1 truncate">{s(x.input)}</span>
              <span className="text-xs text-muted">{s(x.decision)} · rows {s(x.ledger_rows)}/{s(x.expected_ledger_rows)}</span></li>))}</ul>
        </Card>
      </div>
    </div>
  )
}
