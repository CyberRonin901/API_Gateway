import {
  ArrowDown,
  ChevronDown,
  ChevronRight,
  Pause,
  Play,
  Trash2,
} from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { subscribeLogs } from '../api/sse.js'

const MAX_LOGS = 500
const LEVELS = ['ALL', 'ERROR', 'WARN', 'INFO', 'DEBUG']
const STATUS_OPTIONS = ['ALL', '5xx', '4xx', '2xx', 'custom']

function formatMsTime(timestamp) {
  if (!timestamp) return '--:--:--.---'
  const date = new Date(timestamp)
  if (Number.isNaN(date.getTime())) return String(timestamp)
  const hh = String(date.getHours()).padStart(2, '0')
  const mm = String(date.getMinutes()).padStart(2, '0')
  const ss = String(date.getSeconds()).padStart(2, '0')
  const ms = String(date.getMilliseconds()).padStart(3, '0')
  return `${hh}:${mm}:${ss}.${ms}`
}

function logKey(entry) {
  return `${entry.timestamp_ns || entry.timestamp}-${entry.request_id || ''}-${(entry.raw || '').slice(0, 48)}`
}

function LevelBadge({ level }) {
  const upper = String(level || 'INFO').toUpperCase()
  let classes = 'bg-slate-200 text-slate-700 dark:bg-zinc-800 dark:text-zinc-300'
  if (upper === 'ERROR' || upper === 'FATAL') {
    classes = 'bg-rose-500/15 text-rose-700 dark:text-rose-300'
  } else if (upper === 'WARN' || upper === 'WARNING') {
    classes = 'bg-amber-500/15 text-amber-800 dark:text-amber-300'
  } else if (upper === 'INFO') {
    classes = 'bg-sky-500/15 text-sky-700 dark:text-sky-300'
  }
  return (
    <span
      className={`inline-block w-14 shrink-0 rounded px-1.5 py-0.5 text-center font-mono text-[11px] font-semibold ${classes}`}
    >
      {upper}
    </span>
  )
}

function statusClass(status) {
  if (typeof status !== 'number') return 'text-slate-500 dark:text-zinc-400'
  if (status >= 500) return 'text-rose-600 dark:text-rose-400 font-semibold'
  if (status >= 400) return 'text-amber-700 dark:text-amber-300 font-semibold'
  if (status >= 200 && status < 300) return 'text-emerald-600 dark:text-emerald-400'
  return 'text-slate-600 dark:text-zinc-300'
}

export default function LiveLogsTab({ knownRoutes = [] }) {
  const [routeFilter, setRouteFilter] = useState('')
  const [customRoute, setCustomRoute] = useState('')
  const [levelFilter, setLevelFilter] = useState('ALL')
  const [statusOption, setStatusOption] = useState('ALL')
  const [customStatus, setCustomStatus] = useState('')

  const [logs, setLogs] = useState([])
  const [paused, setPaused] = useState(false)
  const [bufferedCount, setBufferedCount] = useState(0)
  const [streamStatus, setStreamStatus] = useState({ key: '', state: 'connecting' })
  const [expandedKey, setExpandedKey] = useState(null)
  const [autoScroll, setAutoScroll] = useState(true)

  const pausedRef = useRef(false)
  const bufferRef = useRef([])
  const seenKeysRef = useRef(new Set())
  const containerRef = useRef(null)

  const effectiveRoute = routeFilter === '__custom__' ? customRoute.trim() : routeFilter
  const effectiveStatus = statusOption === 'custom' ? customStatus.trim() : statusOption
  const filterKey = `${effectiveRoute}|${levelFilter}|${effectiveStatus}`
  const connectionState =
    streamStatus.key === filterKey ? streamStatus.state : 'connecting'

  const routeOptions = useMemo(() => {
    const set = new Set(knownRoutes)
    for (const item of logs) {
      if (item.route) set.add(item.route)
    }
    return Array.from(set).sort()
  }, [knownRoutes, logs])

  useEffect(() => {
    const unsubscribe = subscribeLogs({
      route: effectiveRoute || undefined,
      level: levelFilter,
      status: effectiveStatus,
      onOpen: () => setStreamStatus({ key: filterKey, state: 'live' }),
      onError: () => setStreamStatus({ key: filterKey, state: 'reconnecting' }),
      onLogs: (incoming) => {
        const fresh = []
        for (const entry of incoming) {
          const key = logKey(entry)
          if (seenKeysRef.current.has(key)) continue
          seenKeysRef.current.add(key)
          fresh.push({ ...entry, _key: key })
        }
        if (fresh.length === 0) return

        if (seenKeysRef.current.size > MAX_LOGS * 3) {
          const keep = Array.from(seenKeysRef.current).slice(-MAX_LOGS * 2)
          seenKeysRef.current = new Set(keep)
        }

        if (pausedRef.current) {
          bufferRef.current = [...bufferRef.current, ...fresh].slice(-MAX_LOGS)
          setBufferedCount(bufferRef.current.length)
          return
        }

        setLogs((prev) => [...prev, ...fresh].slice(-MAX_LOGS))
      },
    })

    return () => {
      unsubscribe()
    }
  }, [effectiveRoute, levelFilter, effectiveStatus, filterKey])

  useEffect(() => {
    if (!autoScroll || paused) return
    const el = containerRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [logs, autoScroll, paused])

  const handleScroll = () => {
    const el = containerRef.current
    if (!el) return
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    setAutoScroll(distanceFromBottom < 36)
  }

  const handleTogglePause = () => {
    if (paused) {
      const queued = bufferRef.current
      bufferRef.current = []
      setBufferedCount(0)
      if (queued.length > 0) {
        setLogs((prev) => [...prev, ...queued].slice(-MAX_LOGS))
      }
      pausedRef.current = false
      setPaused(false)
      return
    }
    pausedRef.current = true
    setPaused(true)
  }

  const handleClear = () => {
    setLogs([])
    bufferRef.current = []
    seenKeysRef.current.clear()
    setBufferedCount(0)
    setExpandedKey(null)
  }

  const jumpToLatest = () => {
    const el = containerRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
    setAutoScroll(true)
  }

  const statusPill = paused
    ? {
        dot: 'bg-amber-500',
        label: bufferedCount > 0 ? `Paused (+${bufferedCount} buffered)` : 'Paused',
        classes:
          'border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-300',
      }
    : connectionState === 'live'
      ? {
          dot: 'bg-emerald-500',
          label: 'Live',
          classes:
            'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
        }
      : {
          dot: 'bg-amber-500',
          label: 'Reconnecting',
          classes:
            'border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-300',
        }

  return (
    <div className="space-y-3">
      <div className="surface-card flex flex-wrap items-center justify-between gap-3 rounded-xl bg-white p-3 dark:bg-zinc-900">
        <div className="flex flex-wrap items-center gap-2.5">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium tabular-nums ${statusPill.classes}`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${statusPill.dot}`} />
            {statusPill.label}
          </span>

          <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
            <span>Route</span>
            <select
              value={routeFilter}
              onChange={(e) => setRouteFilter(e.target.value)}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-slate-900 focus:border-sky-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
            >
              <option value="">All routes</option>
              {routeOptions.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
              <option value="__custom__">Custom route...</option>
            </select>
          </label>

          {routeFilter === '__custom__' && (
            <input
              type="text"
              value={customRoute}
              onChange={(e) => setCustomRoute(e.target.value)}
              placeholder="route-id"
              aria-label="Custom route filter"
              className="w-32 rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-mono text-xs text-slate-900 focus:border-sky-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
            />
          )}

          <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
            <span>Level</span>
            <select
              value={levelFilter}
              onChange={(e) => setLevelFilter(e.target.value)}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-slate-900 focus:border-sky-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
            >
              {LEVELS.map((lvl) => (
                <option key={lvl} value={lvl}>
                  {lvl}
                </option>
              ))}
            </select>
          </label>

          <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
            <span>Status</span>
            <select
              value={statusOption}
              onChange={(e) => setStatusOption(e.target.value)}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-slate-900 focus:border-sky-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
            >
              {STATUS_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt === 'custom' ? 'Custom code...' : opt}
                </option>
              ))}
            </select>
          </label>

          {statusOption === 'custom' && (
            <input
              type="text"
              value={customStatus}
              onChange={(e) => setCustomStatus(e.target.value)}
              placeholder="e.g. 503"
              aria-label="Custom HTTP status filter"
              className="w-24 rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-mono text-xs text-slate-900 focus:border-sky-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
            />
          )}
        </div>

        <div className="flex items-center gap-2">
          <span className="text-xs text-slate-500 tabular-nums dark:text-zinc-400">
            {logs.length} / {MAX_LOGS}
          </span>

          <button
            type="button"
            onClick={handleTogglePause}
            className="tap-clean inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white ps-2.5 pe-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-200 dark:hover:bg-zinc-800"
          >
            {paused ? (
              <>
                <Play size={13} strokeWidth={2} absoluteStrokeWidth />
                Resume
              </>
            ) : (
              <>
                <Pause size={13} strokeWidth={2} absoluteStrokeWidth />
                Pause
              </>
            )}
          </button>

          <button
            type="button"
            onClick={handleClear}
            className="tap-clean inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white ps-2.5 pe-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-200 dark:hover:bg-zinc-800"
          >
            <Trash2 size={13} strokeWidth={2} absoluteStrokeWidth />
            Clear
          </button>
        </div>
      </div>

      <div className="surface-card relative overflow-hidden rounded-xl bg-white dark:bg-zinc-950">
        <div
          ref={containerRef}
          onScroll={handleScroll}
          className="h-[68vh] overflow-y-auto overscroll-contain divide-y divide-slate-100 font-mono text-xs dark:divide-zinc-900"
        >
          {logs.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center gap-1.5 px-4 text-center font-sans text-sm text-slate-500 dark:text-zinc-400">
              <p>Waiting for gateway log entries from /api/logs/stream...</p>
              <p className="text-xs text-slate-400 dark:text-zinc-500">
                Adjust route, level, or status filters above to narrow the tail.
              </p>
            </div>
          ) : (
            logs.map((entry) => {
              const isExpanded = expandedKey === entry._key
              return (
                <div key={entry._key} className="bg-white dark:bg-zinc-950">
                  <button
                    type="button"
                    aria-expanded={isExpanded}
                    onClick={() => setExpandedKey(isExpanded ? null : entry._key)}
                    className="tap-clean flex w-full items-center gap-2.5 px-3 py-2 text-left transition-colors hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sky-500 dark:hover:bg-zinc-900/70"
                  >
                    <span className="shrink-0 text-slate-400">
                      {isExpanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                    </span>
                    <span className="shrink-0 text-slate-500 tabular-nums dark:text-zinc-400">
                      {formatMsTime(entry.timestamp)}
                    </span>
                    <LevelBadge level={entry.level} />
                    <span className="w-24 shrink-0 truncate text-sky-700 dark:text-sky-400">
                      {entry.route || '*'}
                    </span>
                    <span className="hidden w-48 shrink-0 truncate text-slate-700 sm:inline dark:text-zinc-300">
                      {[entry.method, entry.path].filter(Boolean).join(' ') || '—'}
                    </span>
                    <span className={`w-10 shrink-0 text-right tabular-nums ${statusClass(entry.status)}`}>
                      {entry.status ?? '—'}
                    </span>
                    <span className="w-16 shrink-0 text-right text-slate-500 tabular-nums dark:text-zinc-400">
                      {typeof entry.latency_ms === 'number'
                        ? `${Math.round(entry.latency_ms)}ms`
                        : '—'}
                    </span>
                    <span
                      title={entry.message || entry.raw}
                      className="min-w-0 flex-1 truncate text-slate-800 dark:text-zinc-200"
                    >
                      {entry.message || entry.event || entry.raw}
                    </span>
                  </button>

                  {isExpanded && (
                    <div className="space-y-2 border-t border-slate-100 bg-slate-50/80 px-8 py-3 dark:border-zinc-900 dark:bg-zinc-900/50">
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
                        <div>
                          <span className="text-[11px] text-slate-500 dark:text-zinc-400">
                            request_id
                          </span>
                          <p className="break-all text-slate-900 dark:text-zinc-100">
                            {entry.request_id || '—'}
                          </p>
                        </div>
                        <div>
                          <span className="text-[11px] text-slate-500 dark:text-zinc-400">
                            event
                          </span>
                          <p className="break-all text-slate-900 dark:text-zinc-100">
                            {entry.event || '—'}
                          </p>
                        </div>
                        <div>
                          <span className="text-[11px] text-slate-500 dark:text-zinc-400">
                            logger
                          </span>
                          <p className="break-all text-slate-900 dark:text-zinc-100">
                            {entry.logger || '—'}
                          </p>
                        </div>
                        <div>
                          <span className="text-[11px] text-slate-500 dark:text-zinc-400">
                            timestamp_ns
                          </span>
                          <p className="break-all tabular-nums text-slate-900 dark:text-zinc-100">
                            {entry.timestamp_ns || '—'}
                          </p>
                        </div>
                      </div>
                      <div>
                        <span className="text-[11px] text-slate-500 dark:text-zinc-400">raw</span>
                        <pre className="mt-1 overflow-x-auto rounded-lg border border-slate-200 bg-white p-2.5 text-[11px] text-slate-800 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-200">
                          {entry.raw}
                        </pre>
                      </div>
                    </div>
                  )}
                </div>
              )
            })
          )}
        </div>

        {!autoScroll && logs.length > 0 && (
          <button
            type="button"
            onClick={jumpToLatest}
            className="tap-clean absolute right-4 bottom-4 inline-flex items-center gap-1.5 rounded-full bg-slate-900 px-3 py-1.5 text-xs font-medium text-white shadow-lg hover:bg-slate-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
          >
            <ArrowDown size={13} strokeWidth={2} absoluteStrokeWidth />
            Jump to latest
          </button>
        )}
      </div>
    </div>
  )
}
