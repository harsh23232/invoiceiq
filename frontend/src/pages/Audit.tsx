import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { AuditTimeline } from '@/components/domain/AuditTimeline'
import { ErrorState, LoadingBlock, PageHeader } from '@/components/common'
import { DateInput, FilterBar, FilterSelect, SearchInput } from '@/components/Filters'
import { Button, Card, CardBody } from '@/components/ui/primitives'
import { useUrlParams } from '@/hooks/useUrlParams'
import { api } from '@/lib/api'

const PAGE = 50
const ACTIONS = ['DOCUMENT_INGESTED', 'RUN_QUEUED', 'RUN_RETRY_REQUESTED', 'RUN_COMPLETED', 'RUN_FAILED', 'RUN_INTERRUPTED',
  'LEDGER_ROW_CREATED', 'DECISION_RECORDED', 'COMMITMENT_RECORDED', 'PO_STATUS_CHANGED', 'INVOICE_SUPERSEDED', 'LEDGER_STATUS_CHANGED',
  'REVIEW_CREATED', 'REVIEW_NOTE', 'REVIEW_CONFIRM_PO', 'REVIEW_REQUEST_CORRECTION', 'REVIEW_EXTERNAL_VERIFICATION', 'REVIEW_REJECT',
  'REVIEW_REVALIDATE', 'REVIEW_CORRECTED_INVOICE', 'REVIEW_RUN_DECIDED', 'REVIEW_SUPERSEDED']

export default function Audit() {
  const [p, set] = useUrlParams({ type: '', action: '', entity: '', run: '', from: '', to: '', page: '0' })
  const page = Number(p.page)
  const params = { entity_type: p.type, action: p.action, entity_id: p.entity, run_id: p.run, date_from: p.from, date_to: p.to }
  const audit = useQuery({ queryKey: ['audit', params, page], queryFn: ({ signal }) => api.audit({ ...params, limit: PAGE, offset: page * PAGE }, signal),
    placeholderData: keepPreviousData })
  const total = audit.data?.total ?? 0
  return (
    <div>
      <PageHeader title="Audit trail" description="Append-only record of ingestion, runs, decisions, financial commitments, PO status changes and every review action. Bank account numbers are never logged in full." />
      <Card>
        <FilterBar>
          <FilterSelect label="Event category" value={p.type} onChange={(v) => set({ type: v })}
            options={[['', 'All categories'], ['document', 'Documents'], ['run', 'Processing runs'], ['invoice', 'Invoices'], ['purchase_order', 'Purchase orders'], ['review', 'Reviews']]} />
          <FilterSelect label="Action" value={p.action} onChange={(v) => set({ action: v })} options={[['', 'All actions'], ...ACTIONS.map((a) => [a, a.replace(/_/g, ' ').toLowerCase()] as [string, string])]} />
          <SearchInput value={p.entity} onChange={(v) => set({ entity: v })} placeholder="Invoice, PO or review id (exact)" label="Entity id" className="sm:w-56" />
          <SearchInput value={p.run} onChange={(v) => set({ run: v })} placeholder="Run id (exact)" label="Run id" className="sm:w-56" />
          <DateInput label="From" value={p.from} onChange={(v) => set({ from: v })} />
          <DateInput label="To" value={p.to} onChange={(v) => set({ to: v })} />
        </FilterBar>
        <CardBody>
          {audit.isLoading ? <LoadingBlock rows={8} /> : audit.isError ? <ErrorState error={audit.error} onRetry={() => audit.refetch()} /> : <AuditTimeline entries={audit.data?.items ?? []} />}
        </CardBody>
        {total > PAGE && (
          <div className="flex items-center justify-between border-t border-line px-3 py-2 text-xs text-muted">
            <span className="num">{page * PAGE + 1}–{Math.min(total, (page + 1) * PAGE)} of {total}</span>
            <div className="flex gap-1">
              <Button size="sm" variant="ghost" disabled={page === 0} onClick={() => set({ page: String(page - 1) }, false)} icon={<ChevronLeft className="h-4 w-4" />}>Newer</Button>
              <Button size="sm" variant="ghost" disabled={(page + 1) * PAGE >= total} onClick={() => set({ page: String(page + 1) }, false)}>Older<ChevronRight className="h-4 w-4" /></Button>
            </div>
          </div>
        )}
      </Card>
    </div>
  )
}
