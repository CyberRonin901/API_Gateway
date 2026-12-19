import { ArrowDown, Pause, Play, Trash2 } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { subscribeLogs } from '../api/sse.js'
import { logKey } from '../utils/format.js'
import LogEntryRow from './LogEntryRow.jsx'
import LogFilterControls from './LogFilterControls.jsx'

const MAX_LOGS = 500
const LEVELS = ['ALL', 'ERROR', 'WARN', 'INFO', 'DEBUG']
const STATUS_OPTIONS = ['ALL', '5xx', '4xx', '2xx', 'custom']

const INITIAL_FILTERS = {
  routeFilter: '',
  customRoute: '',
  levelFilter: 'ALL',
  statusOption: 'ALL',
  customStatus: '',
}

function getStatusPill(paused, bufferedCount, connectionState) {
  if (paused) {
    return {
      dot: 'bg-amber-500',
      label: bufferedCount > 0 ? `Paused (+${bufferedCount} buffered)` : 'Paused',
      classes: 'border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-300',
    }
  }
  if (connectionState === 'live') {
    return {
      dot: 'bg-emerald-500',
      label: 'Live',
      classes: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
    }
  }
  return {
    dot: 'bg-amber-500',
    label: connectionState === 'connecting' ? 'Connecting' : 'Reconnecting',
    classes: 'border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-300',
  }
}

export default function LiveLogsTab({ knownRoutes = [] }) {
  const [filters, setFilters] = useState(INITIAL_FILTERS)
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

  const effectiveRoute =
    filters.routeFilter === '__custom__' ? filters.customRoute.trim() : filters.routeFilter
  const effectiveStatus =
    filters.statusOption === 'custom' ? filters.customStatus.trim() : filters.statusOption
  const filterKey = `${effectiveRoute}|${filters.levelFilter}|${effectiveStatus}`
  const connectionState = streamStatus.key === filterKey ? streamStatus.state : 'connecting'

  const updateFilters = (patch) => setFilters((prev) => ({ ...prev, ...patch }))

  const routeOptions = useMemo(() => {
    const set = new Set(knownRoutes)
    for (const item of logs) {
      if (item.route) set.add(item.route)
    }
    return Array.from(set).sort()
  }, [knownRoutes, logs])

  useEffect(() => {
    return subscribeLogs({
      route: effectiveRoute || undefined,
      level: filters.levelFilter,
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
          seenKeysRef.current = new Set(Array.from(seenKeysRef.current).slice(-MAX_LOGS * 2))
        }

        if (pausedRef.current) {
          bufferRef.current = [...bufferRef.current, ...fresh].slice(-MAX_LOGS)
          setBufferedCount(bufferRef.current.length)
          return
        }

        setLogs((prev) => [...prev, ...fresh].slice(-MAX_LOGS))
      },
    })
  }, [effectiveRoute, filters.levelFilter, effectiveStatus, filterKey])

  useEffect(() => {
    if (!autoScroll || paused || !containerRef.current) return
    containerRef.current.scrollTop = containerRef.current.scrollHeight
  }, [logs, autoScroll, paused])

  const handleScroll = () => {
    const el = containerRef.current
    if (!el) return
    setAutoScroll(el.scrollHeight - el.scrollTop - el.clientHeight < 36)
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
    if (!containerRef.current) return
    containerRef.current.scrollTop = containerRef.current.scrollHeight
    setAutoScroll(true)
  }

  const statusPill = getStatusPill(paused, bufferedCount, connectionState)

  return (
    <div className="space-y-3">
      <div className="surface-card flex flex-wrap items-center justify-between gap-3 rounded-xl bg-white p-3 dark:bg-zinc-900">
        <div className="flex flex-wrap items-center gap-2.5">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium tabular-nums ${statusPill.classes}`}
          >
            <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${statusPill.dot}`} />
            {statusPill.label}
          </span>

          <LogFilterControls
            filters={filters}
            onChange={updateFilters}
            routeOptions={routeOptions}
            levels={LEVELS}
            statusOptions={STATUS_OPTIONS}
          />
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
                <Play size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
                Resume
              </>
            ) : (
              <>
                <Pause size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
                Pause
              </>
            )}
          </button>

          <button
            type="button"
            onClick={handleClear}
            className="tap-clean inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white ps-2.5 pe-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-200 dark:hover:bg-zinc-800"
          >
            <Trash2 size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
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
                <LogEntryRow
                  key={entry._key}
                  entry={entry}
                  isExpanded={isExpanded}
                  onToggle={() => setExpandedKey(isExpanded ? null : entry._key)}
                />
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
            <ArrowDown size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
            Jump to latest
          </button>
        )}
      </div>
    </div>
  )
}
