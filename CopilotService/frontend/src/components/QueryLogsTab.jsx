import { AlertCircle, Clock, Loader2, RotateCcw, Search } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { getLogs } from '../api/client.js'
import {
  formatDateTime,
  getLocalTimeZoneLabel,
  logKey,
  parseLocalDateTimeToIso,
  toLocalDateTimeValue,
} from '../utils/format.js'
import LogEntryRow from './LogEntryRow.jsx'
import LogFilterControls from './LogFilterControls.jsx'

const LEVELS = ['ALL', 'FATAL', 'ERROR', 'WARN', 'INFO', 'DEBUG', 'TRACE']
const STATUS_OPTIONS = ['ALL', '5xx', '4xx', '3xx', '2xx', 'custom']
const LIMIT_OPTIONS = [50, 100, 250, 500]
const RELATIVE_PRESETS = [
  { label: '5m', value: '5', unit: 'm' },
  { label: '15m', value: '15', unit: 'm' },
  { label: '30m', value: '30', unit: 'm' },
  { label: '1h', value: '1', unit: 'h' },
  { label: '6h', value: '6', unit: 'h' },
  { label: '24h', value: '24', unit: 'h' },
]

const MAX_ABSOLUTE_RANGE_MS = 7 * 86_400 * 1000
const DEFAULT_OFFSET_MS = 15 * 60 * 1000

const DEFAULT_FILTERS = {
  rangeMode: 'relative',
  relativeValue: '15',
  relativeUnit: 'm',
  startInput: '',
  endInput: '',
  routeFilter: '',
  customRoute: '',
  levelFilter: 'ALL',
  statusOption: 'ALL',
  customStatus: '',
  limit: 100,
  direction: 'backward',
}

function computeRelativeOffsetMs(rawValue, unit) {
  const num = Number.parseInt(String(rawValue).trim(), 10)
  if (!Number.isInteger(num) || num <= 0) return DEFAULT_OFFSET_MS
  if (unit === 'm' && num <= 1440) return num * 60 * 1000
  if (unit === 'h' && num <= 24) return num * 3600 * 1000
  return DEFAULT_OFFSET_MS
}

function computeShowDate(data) {
  if (!data?.start || !data?.end) return false
  const startDate = new Date(data.start)
  const endDate = new Date(data.end)
  if (Number.isNaN(startDate.getTime()) || Number.isNaN(endDate.getTime())) return false
  const todayStr = new Date().toDateString()
  return startDate.toDateString() !== endDate.toDateString() || startDate.toDateString() !== todayStr
}

function validateTimeRange(f) {
  if (f.rangeMode === 'relative') {
    const clean = String(f.relativeValue).trim()
    const num = /^\d+$/.test(clean) ? Number.parseInt(clean, 10) : NaN
    const max = f.relativeUnit === 'm' ? 1440 : 24
    if (!Number.isInteger(num) || num < 1 || num > max) {
      return {
        error: {
          field: 'relative',
          message:
            f.relativeUnit === 'm'
              ? 'Enter a whole number between 1 and 1440 minutes.'
              : 'Enter a whole number between 1 and 24 hours.',
        },
      }
    }
    return { params: { window: `${num}${f.relativeUnit}` } }
  }

  const startIso = parseLocalDateTimeToIso(f.startInput)
  if (!startIso) {
    return { error: { field: 'start', message: 'Enter a valid start date and time.' } }
  }
  const endIso = parseLocalDateTimeToIso(f.endInput)
  if (!endIso) {
    return { error: { field: 'end', message: 'Enter a valid end date and time.' } }
  }
  const startMs = Date.parse(startIso)
  const endMs = Date.parse(endIso)
  if (startMs >= endMs) {
    return { error: { field: 'start', message: 'Start time must be earlier than end time.' } }
  }
  if (endMs - startMs > MAX_ABSOLUTE_RANGE_MS) {
    return { error: { field: 'end', message: 'Time range cannot exceed 7 days.' } }
  }
  return { params: { start: startIso, end: endIso } }
}

const INITIAL_QUERY = {
  id: 0,
  params: {
    limit: DEFAULT_FILTERS.limit,
    window: `${DEFAULT_FILTERS.relativeValue}${DEFAULT_FILTERS.relativeUnit}`,
    direction: DEFAULT_FILTERS.direction,
  },
}

export default function QueryLogsTab({ knownRoutes = [] }) {
  const [filters, setFilters] = useState(DEFAULT_FILTERS)
  const [activeQuery, setActiveQuery] = useState(INITIAL_QUERY)
  const [loadedQueryId, setLoadedQueryId] = useState(-1)
  const [result, setResult] = useState(null)
  const [showDate, setShowDate] = useState(false)
  const [error, setError] = useState('')
  const [fieldError, setFieldError] = useState(null)
  const [expandedKey, setExpandedKey] = useState(null)

  const relativeInputRef = useRef(null)
  const startInputRef = useRef(null)
  const endInputRef = useRef(null)

  const loading = loadedQueryId !== activeQuery.id
  const tzLabel = useMemo(() => getLocalTimeZoneLabel(), [])

  const effectiveRoute =
    filters.routeFilter === '__custom__' ? filters.customRoute.trim() : filters.routeFilter
  const effectiveStatus =
    filters.statusOption === 'custom' ? filters.customStatus.trim() : filters.statusOption

  const routeOptions = useMemo(() => {
    const set = new Set(knownRoutes)
    for (const item of result?.logs || []) {
      if (item.route) set.add(item.route)
    }
    return Array.from(set).sort()
  }, [knownRoutes, result])

  const hasActiveFilters = Boolean(
    effectiveRoute ||
      filters.levelFilter !== 'ALL' ||
      (effectiveStatus && effectiveStatus !== 'ALL'),
  )

  const updateFilters = (patch) => setFilters((prev) => ({ ...prev, ...patch }))

  useEffect(() => {
    const controller = new AbortController()
    getLogs({ ...activeQuery.params, signal: controller.signal })
      .then((data) => {
        setResult(data)
        setShowDate(computeShowDate(data))
        setError('')
      })
      .catch((err) => {
        if (err?.name === 'AbortError') return
        setError(err?.message || 'Unable to query logs. Check your connection and try again.')
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadedQueryId(activeQuery.id)
      })
    return () => controller.abort()
  }, [activeQuery])

  const runQuery = (nextFilters) => {
    const validation = validateTimeRange(nextFilters)
    if (validation.error) {
      setFieldError(validation.error)
      const refMap = {
        relative: relativeInputRef,
        start: startInputRef,
        end: endInputRef,
      }
      refMap[validation.error.field]?.current?.focus()
      return
    }

    const resolvedRoute =
      nextFilters.routeFilter === '__custom__'
        ? nextFilters.customRoute.trim()
        : nextFilters.routeFilter
    const resolvedStatus =
      nextFilters.statusOption === 'custom'
        ? nextFilters.customStatus.trim()
        : nextFilters.statusOption

    setFieldError(null)
    setError('')
    setExpandedKey(null)
    setActiveQuery((prev) => ({
      id: prev.id + 1,
      params: {
        route: resolvedRoute || undefined,
        level: nextFilters.levelFilter,
        status: resolvedStatus,
        limit: nextFilters.limit,
        direction: nextFilters.direction,
        ...validation.params,
      },
    }))
  }

  const handleModeSwitch = (nextMode) => {
    if (nextMode === filters.rangeMode) return
    setFieldError(null)
    const patch = { rangeMode: nextMode }
    if (nextMode === 'absolute' && !filters.startInput && !filters.endInput) {
      const now = new Date()
      const offsetMs = computeRelativeOffsetMs(filters.relativeValue, filters.relativeUnit)
      patch.endInput = toLocalDateTimeValue(now)
      patch.startInput = toLocalDateTimeValue(new Date(now.getTime() - offsetMs))
    }
    updateFilters(patch)
  }

  const handlePresetClick = (preset) => {
    const next = {
      ...filters,
      rangeMode: 'relative',
      relativeValue: preset.value,
      relativeUnit: preset.unit,
    }
    setFilters(next)
    setFieldError(null)
    runQuery(next)
  }

  const handleReset = () => {
    setFilters(DEFAULT_FILTERS)
    setFieldError(null)
    runQuery(DEFAULT_FILTERS)
  }

  const handleClearFilters = () => {
    const next = {
      ...filters,
      routeFilter: '',
      customRoute: '',
      levelFilter: 'ALL',
      statusOption: 'ALL',
      customStatus: '',
    }
    setFilters(next)
    runQuery(next)
  }

  const logs = Array.isArray(result?.logs) ? result.logs : []

  return (
    <div className="space-y-3">
      <form
        onSubmit={(e) => {
          e.preventDefault()
          runQuery(filters)
        }}
        noValidate
        className="surface-card space-y-3 rounded-xl bg-white p-3.5 dark:bg-zinc-900"
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <div className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 p-1 dark:border-zinc-800 dark:bg-zinc-950">
              <button
                type="button"
                aria-pressed={filters.rangeMode === 'relative'}
                onClick={() => handleModeSwitch('relative')}
                className={`tap-clean rounded px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 ${
                  filters.rangeMode === 'relative'
                    ? 'bg-white text-slate-900 shadow-xs dark:bg-zinc-800 dark:text-zinc-100'
                    : 'text-slate-600 hover:text-slate-900 dark:text-zinc-400 dark:hover:text-zinc-100'
                }`}
              >
                Previous window
              </button>
              <button
                type="button"
                aria-pressed={filters.rangeMode === 'absolute'}
                onClick={() => handleModeSwitch('absolute')}
                className={`tap-clean rounded px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 ${
                  filters.rangeMode === 'absolute'
                    ? 'bg-white text-slate-900 shadow-xs dark:bg-zinc-800 dark:text-zinc-100'
                    : 'text-slate-600 hover:text-slate-900 dark:text-zinc-400 dark:hover:text-zinc-100'
                }`}
              >
                Start &amp; End
              </button>
            </div>

            {filters.rangeMode === 'relative' ? (
              <div className="flex flex-wrap items-center gap-2">
                <div
                  className="flex flex-wrap items-center gap-1"
                  role="group"
                  aria-label="Quick time presets"
                >
                  {RELATIVE_PRESETS.map((preset) => {
                    const isActive =
                      filters.relativeValue.trim() === preset.value &&
                      filters.relativeUnit === preset.unit
                    return (
                      <button
                        key={preset.label}
                        type="button"
                        aria-pressed={isActive}
                        onClick={() => handlePresetClick(preset)}
                        className={`tap-clean rounded-lg border px-2.5 py-1 text-xs font-medium tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 ${
                          isActive
                            ? 'border-sky-500/40 bg-sky-500/10 text-sky-700 dark:border-sky-400/40 dark:bg-sky-500/15 dark:text-sky-300'
                            : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50 hover:text-slate-900 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-300 dark:hover:bg-zinc-800'
                        }`}
                      >
                        {preset.label}
                      </button>
                    )
                  })}
                </div>

                <div className="flex items-center gap-1.5">
                  <label
                    htmlFor="query-relative-value"
                    className="text-xs text-slate-600 dark:text-zinc-400"
                  >
                    Last
                  </label>
                  <input
                    ref={relativeInputRef}
                    id="query-relative-value"
                    type="number"
                    min={1}
                    max={filters.relativeUnit === 'm' ? 1440 : 24}
                    inputMode="numeric"
                    value={filters.relativeValue}
                    onChange={(e) => {
                      updateFilters({ relativeValue: e.target.value })
                      if (fieldError?.field === 'relative') setFieldError(null)
                    }}
                    aria-invalid={fieldError?.field === 'relative' ? 'true' : undefined}
                    aria-describedby={
                      fieldError?.field === 'relative' ? 'query-range-error' : undefined
                    }
                    className="w-20 rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-mono text-base tabular-nums text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 sm:text-xs dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
                  />
                  <select
                    aria-label="Relative time unit"
                    value={filters.relativeUnit}
                    onChange={(e) => {
                      updateFilters({ relativeUnit: e.target.value })
                      if (fieldError?.field === 'relative') setFieldError(null)
                    }}
                    className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-base font-medium text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 sm:text-xs dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
                  >
                    <option value="m">minutes</option>
                    <option value="h">hours</option>
                  </select>
                </div>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-2.5">
                <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
                  <span>Start</span>
                  <input
                    ref={startInputRef}
                    type="datetime-local"
                    step="1"
                    value={filters.startInput}
                    onChange={(e) => {
                      updateFilters({ startInput: e.target.value })
                      if (fieldError?.field === 'start') setFieldError(null)
                    }}
                    aria-invalid={fieldError?.field === 'start' ? 'true' : undefined}
                    aria-describedby={fieldError?.field === 'start' ? 'query-range-error' : undefined}
                    className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-mono text-base tabular-nums text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 sm:text-xs dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
                  />
                </label>

                <div className="flex items-center gap-1.5">
                  <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
                    <span>End</span>
                    <input
                      ref={endInputRef}
                      type="datetime-local"
                      step="1"
                      value={filters.endInput}
                      onChange={(e) => {
                        updateFilters({ endInput: e.target.value })
                        if (fieldError?.field === 'end') setFieldError(null)
                      }}
                      aria-invalid={fieldError?.field === 'end' ? 'true' : undefined}
                      aria-describedby={
                        fieldError?.field === 'end' ? 'query-range-error' : undefined
                      }
                      className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-mono text-base tabular-nums text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 sm:text-xs dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
                    />
                  </label>
                  <button
                    type="button"
                    onClick={() => {
                      updateFilters({ endInput: toLocalDateTimeValue(new Date()) })
                      if (fieldError?.field === 'end') setFieldError(null)
                    }}
                    className="tap-clean rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-200 dark:hover:bg-zinc-800"
                  >
                    Now
                  </button>
                </div>

                <span className="inline-flex items-center gap-1 text-[11px] text-slate-500 dark:text-zinc-400">
                  <Clock size={12} strokeWidth={1.75} absoluteStrokeWidth aria-hidden="true" />
                  <span>{tzLabel}</span>
                </span>
              </div>
            )}
          </div>
        </div>

        {fieldError && (
          <p id="query-range-error" className="text-xs font-medium text-rose-600 dark:text-rose-400">
            {fieldError.message}
          </p>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <div className="flex flex-wrap items-center gap-2.5">
            <LogFilterControls
              filters={filters}
              onChange={updateFilters}
              routeOptions={routeOptions}
              levels={LEVELS}
              statusOptions={STATUS_OPTIONS}
            />

            <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
              <span>Limit</span>
              <select
                value={filters.limit}
                onChange={(e) => updateFilters({ limit: Number(e.target.value) })}
                className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-base font-medium tabular-nums text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 sm:text-xs dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
              >
                {LIMIT_OPTIONS.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
              <span>Order</span>
              <select
                value={filters.direction}
                onChange={(e) => updateFilters({ direction: e.target.value })}
                className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-base font-medium text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 sm:text-xs dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
              >
                <option value="backward">Newest first</option>
                <option value="forward">Oldest first</option>
              </select>
            </label>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleReset}
              className="tap-clean inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white ps-2.5 pe-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-200 dark:hover:bg-zinc-800"
            >
              <RotateCcw size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
              <span>Reset</span>
            </button>

            <button
              type="submit"
              disabled={loading}
              className="tap-clean inline-flex items-center gap-1.5 rounded-lg bg-sky-600 ps-2.5 pe-3 py-1.5 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:bg-sky-500 dark:text-zinc-950 dark:hover:bg-sky-400"
            >
              {loading ? (
                <Loader2
                  size={13}
                  strokeWidth={2}
                  absoluteStrokeWidth
                  aria-hidden="true"
                  className="animate-spin"
                />
              ) : (
                <Search size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
              )}
              <span>{loading ? 'Querying…' : 'Run query'}</span>
            </button>
          </div>
        </div>
      </form>

      <div
        role="status"
        className="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-slate-600 dark:text-zinc-400"
      >
        <span className="tabular-nums">
          {loading
            ? 'Querying logs…'
            : result
              ? `${result.count} ${result.count === 1 ? 'log' : 'logs'}${
                  result.count >= result.limit ? ` (limit ${result.limit} reached)` : ''
                }`
              : 'Ready to query logs'}
        </span>
        {result?.start && result?.end && (
          <span className="font-mono tabular-nums text-[11px] text-slate-500 dark:text-zinc-400">
            {formatDateTime(result.start)} – {formatDateTime(result.end)}
          </span>
        )}
      </div>

      <div className="surface-card overflow-hidden rounded-xl bg-white dark:bg-zinc-950">
        <div className="h-[62vh] min-h-[320px] overflow-y-auto overscroll-contain divide-y divide-slate-100 font-mono text-xs dark:divide-zinc-900">
          {loading && logs.length === 0 ? (
            <div className="flex h-full items-center justify-center gap-2 px-4 font-sans text-sm text-slate-500 dark:text-zinc-400">
              <Loader2
                size={16}
                strokeWidth={2}
                absoluteStrokeWidth
                aria-hidden="true"
                className="animate-spin text-sky-500"
              />
              <span>Querying logs…</span>
            </div>
          ) : error ? (
            <div
              role="alert"
              className="flex h-full flex-col items-center justify-center gap-2.5 px-4 text-center font-sans"
            >
              <div className="inline-flex items-center gap-1.5 text-sm font-medium text-rose-600 dark:text-rose-400">
                <AlertCircle size={16} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
                <span>Unable to load logs</span>
              </div>
              <p className="max-w-md text-xs text-slate-600 dark:text-zinc-400">{error}</p>
              <button
                type="button"
                onClick={() => runQuery(filters)}
                className="tap-clean rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800"
              >
                Retry
              </button>
            </div>
          ) : logs.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center gap-2 px-4 text-center font-sans">
              <p className="text-sm font-medium text-slate-700 dark:text-zinc-200">
                No logs found in this time range
              </p>
              <p className="max-w-md text-xs text-slate-500 dark:text-zinc-400">
                Try widening the time window or adjusting your route, level, or status filters.
              </p>
              {hasActiveFilters ? (
                <button
                  type="button"
                  onClick={handleClearFilters}
                  className="tap-clean mt-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800"
                >
                  Clear filters
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => handlePresetClick({ label: '1h', value: '1', unit: 'h' })}
                  className="tap-clean mt-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800"
                >
                  Try last 1 hour
                </button>
              )}
            </div>
          ) : (
            logs.map((entry, idx) => {
              const rowKey = `${logKey(entry)}-${idx}`
              const isExpanded = expandedKey === rowKey
              return (
                <LogEntryRow
                  key={rowKey}
                  entry={entry}
                  isExpanded={isExpanded}
                  showDate={showDate}
                  onToggle={() => setExpandedKey(isExpanded ? null : rowKey)}
                />
              )
            })
          )}
        </div>
      </div>
    </div>
  )
}
