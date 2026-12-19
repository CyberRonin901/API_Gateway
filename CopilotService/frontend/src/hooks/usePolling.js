import { useCallback, useEffect, useRef, useState } from 'react'

export function usePolling(fn, intervalMs, resetKey = '') {
  const fnRef = useRef(fn)
  const inFlightRef = useRef(false)
  const requestIdRef = useRef(0)

  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  const [lastUpdated, setLastUpdated] = useState(null)

  useEffect(() => {
    fnRef.current = fn
  }, [fn])

  const run = useCallback(async (force = false) => {
    if (!force && inFlightRef.current) return
    const id = ++requestIdRef.current
    inFlightRef.current = true
    try {
      const result = await fnRef.current()
      if (id !== requestIdRef.current) return
      setData(result)
      setError(null)
      setLastUpdated(new Date())
    } catch (err) {
      if (id !== requestIdRef.current) return
      setError(err instanceof Error ? err : new Error(String(err)))
    } finally {
      if (id === requestIdRef.current) {
        inFlightRef.current = false
        setLoading(false)
      }
    }
  }, [])

  useEffect(() => {
    run(true)
    const id = intervalMs > 0 ? setInterval(() => run(false), intervalMs) : null
    return () => {
      requestIdRef.current += 1
      inFlightRef.current = false
      if (id) clearInterval(id)
    }
  }, [intervalMs, resetKey, run])

  const refresh = useCallback(() => {
    setLoading(true)
    return run(true)
  }, [run])

  return { data, error, loading, lastUpdated, refresh }
}
