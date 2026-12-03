import { useQuery } from '@tanstack/react-query'
import { CheckCircle2, Cpu, Database, FileScan, HardDrive, RefreshCw, ServerCog, ShieldAlert, Sparkles, XCircle } from 'lucide-react'
import type { ReactNode } from 'react'
import { Callout, ErrorState, LoadingBlock, PageHeader } from '@/components/common'
import { Badge, Button, Card, CardBody, CardHeader, Dl, Mono } from '@/components/ui/primitives'
import { api } from '@/lib/api'
import { formatBytes, formatDateTime } from '@/lib/format'
import { PROVIDER_LABELS } from '@/lib/labels'

function Check({ ok, label, detail, icon }: { ok: boolean; label: string; detail: ReactNode; icon: ReactNode }) {
  return (
    <Card className="flex items-start gap-3 px-4 py-3">
      <div className="mt-0.5 text-muted">{icon}</div>
      <div className="min-w-0 flex-1">
        <p className="flex items-center gap-2 text-sm font-medium">{label}
          {ok ? <Badge tone="approve" icon={<CheckCircle2 className="h-3 w-3" />}>OK</Badge> : <Badge tone="reject" icon={<XCircle className="h-3 w-3" />}>Unavailable</Badge>}</p>
        <p className="mt-0.5 text-xs text-muted">{detail}</p>
      </div>
    </Card>
  )
}

export default function SystemStatus() {
  const st = useQuery({ queryKey: ['system-status', 'page'], queryFn: api.systemStatus, refetchInterval: 15_000 })
  if (st.isError) return <><PageHeader title="System status" /><Card><ErrorState error={st.error} title="Backend unreachable" onRetry={() => st.refetch()} /></Card></>
  if (!st.data) return <LoadingBlock rows={10} />
  const s = st.data
  const ex = s.extraction
  return (
    <div>
      <PageHeader title="System status" description="Live health of the services this workspace depends on. Secrets are never displayed."
        actions={<Button onClick={() => st.refetch()} loading={st.isFetching} icon={<RefreshCw className="h-4 w-4" />}>Refresh</Button>} />
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        <Check ok icon={<ServerCog className="h-5 w-5" />} label="Backend API" detail={`${s.app} ${s.version} · ${s.environment} · up since ${formatDateTime(s.started_at)}`} />
        <Check ok={s.database.connected} icon={<Database className="h-5 w-5" />} label="Database" detail="SQLite (WAL) · migrations applied at startup" />
        <Check ok={s.storage.available} icon={<HardDrive className="h-5 w-5" />} label="Document storage" detail={s.storage.free_bytes !== undefined ? `${formatBytes(s.storage.free_bytes)} free` : 'not writable'} />
        <Check ok={s.ocr.enabled && s.ocr.available} icon={<FileScan className="h-5 w-5" />} label="OCR (Tesseract)" detail={s.ocr.available ? `version ${s.ocr.version}` : 'not installed: scanned PDFs cannot be read'} />
        <Check ok icon={<Sparkles className="h-5 w-5" />} label="Structured extraction" detail={<>{PROVIDER_LABELS[ex.active_provider] ?? ex.active_provider}{ex.active_model ? ` · model ${ex.active_model}` : ''}</>} />
        <Check ok={s.executor.accepting} icon={<Cpu className="h-5 w-5" />} label="Background workers" detail={`${s.executor.running} running · ${s.executor.queued} queued · ${s.executor.max_workers} workers`} />
      </div>
      {!ex.is_ai && <div className="mt-3"><Callout tone="hold" title="No AI provider key configured">Invoices are read by the deterministic rules extractor. Configure GEMINI_API_KEY or OPENAI_API_KEY in the backend environment (never in the frontend) to use an AI provider.</Callout></div>}
      {ex.warnings.length > 0 && <p className="mt-2 text-xs text-muted">Provider notes: {ex.warnings.join(' · ')}</p>}
      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader title="Configuration" />
          <CardBody><Dl cols={2} items={[
            ['Policy version', s.policy.version], ['Policy SHA-256', <Mono>{s.policy.sha256.slice(0, 24)}…</Mono>],
            ['Environment', s.environment], ['Demo mode', s.demo_mode ? 'Yes' : 'No'],
            ['Upload limit', `${s.limits.max_upload_mb} MB · ${s.limits.max_pdf_pages} pages · PDF`], ['Authentication', s.authentication],
            ['Runs by status', Object.entries(s.runs_by_status).map(([k, v]) => `${k.toLowerCase()} ${v}`).join(' · ') || 'none'],
            ['Recovered at startup', `${s.recovered_at_startup.count} run(s) marked interrupted`],
          ]} /></CardBody>
        </Card>
        <Card>
          <CardHeader title="Demo reset" icon={<ShieldAlert className="h-4 w-4 text-hold" />} />
          <CardBody className="space-y-2 text-[13px]">
            <p>There is deliberately no reset button or API: resetting deletes all runtime data. Use the command line on the server:</p>
            <pre className="overflow-x-auto rounded-md border border-line bg-slate-50 p-3 font-mono text-xs">python scripts/reset_demo.py --yes --purge-files</pre>
            <p className="text-xs text-muted">{s.demo_reset.instructions}</p>
          </CardBody>
        </Card>
      </div>
    </div>
  )
}
