import { useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'

/** Filters, sort and page kept in the URL so lists are shareable and survive refresh / back-forward. */
export function useUrlParams<K extends string>(defaults: Record<K, string>) {
  const [sp, setSp] = useSearchParams()
  const get = (key: K): string => sp.get(key) ?? defaults[key]
  const values = Object.fromEntries((Object.keys(defaults) as K[]).map((k) => [k, get(k)])) as Record<K, string>
  const set = useCallback((patch: Partial<Record<K, string | null>>, resetPage = true) => {
    setSp((prev) => {
      const next = new URLSearchParams(prev)
      for (const [k, v] of Object.entries(patch) as [K, string | null | undefined][]) {
        if (v === null || v === undefined || v === '' || v === defaults[k]) next.delete(k)
        else next.set(k, v)
      }
      if (resetPage && !('page' in patch)) next.delete('page')
      return next
    }, { replace: true })
  }, [setSp, defaults])
  return [values, set] as const
}
