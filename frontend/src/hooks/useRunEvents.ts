import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { api, urls } from '@/lib/api'
import type { RunEvent, StageSummary, StageViewStatus, Json, JsonObject } from '@/lib/types'

export type Connection = 'connecting' | 'live' | 'reconnecting' | 'polling' | 'closed'

/**
 * Live run events from the backend (persisted stage_events rows).
 * - Server-Sent Events first. The browser resends Last-Event-ID on reconnect, so the server replays only
 *   what was missed; events are additionally de-duplicated by sequence here.
 * - Falls back to polling (?after=<last sequence>) if the stream fails repeatedly or EventSource is unavailable.
 * - A refresh simply re-reads the history of the same run: it never starts processing again.
 */
export function useRunEvents(runId: string | undefined) {
  const [events, setEvents] = useState<RunEvent[]>([])
  const [connection, setConnection] = useState<Connection>('connecting')
  const [terminal, setTerminal] = useState(false)
  const lastSeq = useRef(0)
  const qc = useQueryClient()

  useEffect(() => {
    if (!runId) return
    lastSeq.current = 0
    setEvents([])
    setTerminal(false)
    setConnection('connecting')
    let es: EventSource | null = null
    let timer: ReturnType<typeof setTimeout> | undefined
    let stopped = false
    let failures = 0
    const batch: RunEvent[] = []
    let flushScheduled = false

    const flush = () => {
      flushScheduled = false
      // take the items out BEFORE the state update: updaters must be pure (StrictMode calls them twice)
      const items = batch.splice(0)
      if (items.length) setEvents((prev) => [...prev, ...items])
    }
    const add = (ev: RunEvent) => {
      if (!ev || typeof ev.sequence !== 'number' || ev.sequence <= lastSeq.current) return
      lastSeq.current = ev.sequence
      batch.push(ev)
      if (!flushScheduled) { flushScheduled = true; queueMicrotask(flush) }
      if (ev.terminal) setTerminal(true)
    }
    const startPolling = () => {
      setConnection('polling')
      const tick = async () => {
        try {
          const page = await api.runEvents(runId, lastSeq.current)
          page.events.forEach(add)
          if (page.terminal) { setTerminal(true); setConnection('closed'); return }
        } catch { /* keep polling; the page shows the last known state */ }
        if (!stopped) timer = setTimeout(tick, 1500)
      }
      void tick()
    }

    if (typeof EventSource === 'undefined') startPolling()
    else {
      es = new EventSource(urls.runStream(runId))
      const onMessage = (e: MessageEvent<string>) => {
        failures = 0
        setConnection('live')
        try { add(JSON.parse(e.data) as RunEvent) } catch { /* ignore malformed frame */ }
      }
      es.addEventListener('stage', onMessage as EventListener)
      es.addEventListener('run', onMessage as EventListener)
      es.addEventListener('end', () => { es?.close(); setTerminal(true); setConnection('closed') })
      es.onopen = () => setConnection('live')
      es.onerror = () => {
        failures += 1
        if (!es || es.readyState === EventSource.CLOSED || failures >= 3) { es?.close(); es = null; if (!stopped) startPolling() }
        else setConnection('reconnecting')
      }
    }
    return () => { stopped = true; es?.close(); if (timer) clearTimeout(timer) }
  }, [runId])

  // when the run finishes, everything derived from the ledger may have changed
  useEffect(() => {
    if (!terminal || !runId) return
    for (const key of [['run', runId], ['run-stages', runId], ['runs'], ['dashboard'], ['invoices'], ['invoice'], ['reviews'],
      ['purchase-orders'], ['purchase-order'], ['audit'], ['vendors']]) void qc.invalidateQueries({ queryKey: key })
  }, [terminal, runId, qc])

  return { events, connection, terminal }
}

// ------------------------------------------------------------------ stage view model (from persisted events)
export interface StageView {
  stage: string
  name: string
  description: string
  status: StageViewStatus
  startedAt: string | null
  finishedAt: string | null
  durationMs: number | null
  summary: string | null
  warnings: Json[]
  errors: Json[]
  evidence: Json[]
  results: JsonObject | null
}

export function deriveStages(plan: StageSummary[], events: RunEvent[], runStatus?: string): StageView[] {
  return plan.map((p) => {
    const v: StageView = { stage: p.stage, name: p.display_name, description: p.description, status: 'PENDING', startedAt: null,
      finishedAt: null, durationMs: null, summary: null, warnings: [], errors: [], evidence: [], results: null }
    let warned = false
    for (const e of events) {
      if (e.stage !== p.stage) continue
      if (e.status === 'STARTED') { v.status = 'RUNNING'; v.startedAt = e.timestamp }
      else if (e.status === 'WARNING') { warned = true; v.warnings = [...v.warnings, ...(e.warnings ?? [])] }
      else {
        v.status = e.status === 'COMPLETED' ? 'COMPLETED' : (e.status as StageViewStatus)
        v.finishedAt = e.timestamp
        v.durationMs = e.duration_ms
        v.summary = e.summary
        v.results = e.results
        v.evidence = e.evidence ?? []
        v.errors = e.errors ?? []
        if (e.warnings?.length) v.warnings = e.warnings
      }
    }
    if (v.status === 'COMPLETED' && (warned || v.warnings.length)) v.status = 'COMPLETED_WITH_WARNINGS'
    if ((v.status === 'PENDING' || v.status === 'RUNNING') && (runStatus === 'FAILED' || runStatus === 'INTERRUPTED'))
      v.status = runStatus === 'INTERRUPTED' ? 'INTERRUPTED' : v.status === 'RUNNING' ? 'FAILED' : 'SKIPPED'
    return v
  })
}

/** Result of the latest COMPLETED event of a stage (only once the stage really returned it). */
export function stageResult(events: RunEvent[], stage: string): JsonObject | null {
  for (let i = events.length - 1; i >= 0; i--) {
    const e = events[i]
    if (e.stage === stage && e.status === 'COMPLETED') return e.results ?? {}
  }
  return null
}
