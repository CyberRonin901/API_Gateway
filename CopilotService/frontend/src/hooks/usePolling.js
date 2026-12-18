import { useCallback, useEffect, useRef, useState } from 'react'

export function usePolling(fn, intervalMs, deps = []) {
  const fnRef = useRef(fn)
  const inFlightRef = useRef(false)
  const mountedRef = useRef(true)

  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  const [lastUpdated, setLastUpdated] = useState(null)

  useEffect(() => {
    fnRef.current = fn
  }, [fn])

  const execute = useCallback(async () => {
    if (inFlightRef.current) return
    inFlightRef.current = true
    try {
      const result = await fnRef.current()
      if (!mountedRef.current) return
      setData(result)
      setError(null)
      setLastUpdated(new Date())
    } catch (err) {
      if (!mountedRef.current) return
      setError(err instanceof Error ? err : new Error(String(err)))
    } finally {
      inFlightRef.current = false
      if (mountedRef.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    mountedRef.current = true
    let cancelled = false

    const tick = async () => {
      if (inFlightRef.current) return
      inFlightRef.current = true
      try {
        const result = await fnRef.current()
        if (cancelled || !mountedRef.current) return
        setData(result)
        setError(null)
        setLastUpdated(new Date())
      } catch (err) {
        if (cancelled || !mountedRef.current) return
        setError(err instanceof Error ? err : new Error(String(err)))
      } finally {
        inFlightRef.current = false
        if (!cancelled && mountedRef.current) setLoading(false)
      }
    }

    tick()

    if (!intervalMs || intervalMs <= 0) {
      return () => {
        cancelled = true
        mountedRef.current = false
      }
    }

    const id = setInterval(tick, intervalMs)
    return () => {
      cancelled = true
      mountedRef.current = false
      clearInterval(id)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intervalMs, ...deps])

  const refresh = useCallback(() => {
    setLoading(true)
    return execute()
  }, [execute])

  return { data, error, loading, lastUpdated, refresh }
}
