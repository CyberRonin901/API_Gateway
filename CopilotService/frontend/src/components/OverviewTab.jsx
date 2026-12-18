import {
  Activity,
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  XOctagon,
} from 'lucide-react'
import { useCallback, useMemo, useState } from 'react'
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import {
  formatTime,
  getMetricsOverview,
  getMetricsRange,
  isFractionalErrorRate,
  toErrorRatePercent,
} from '../api/client.js'
import { usePolling } from '../hooks/usePolling.js'

const WINDOWS = ['5m', '15m', '1h', '6h']
const SERIES_COLORS = ['#0ea5e9', '#f59e0b', '#10b981', '#f43f5e', '#8b5cf6', '#06b6d4']

function sumSelected(map, selectedRoute) {
  if (!map || typeof map !== 'object') return 0
  if (selectedRoute) {
    const val = map[selectedRoute]
    return typeof val === 'number' && Number.isFinite(val) ? val : 0
  }
  return Object.values(map).reduce(
    (acc, val) => (typeof val === 'number' && Number.isFinite(val) ? acc + val : acc),
    0,
  )
}

function maxSelected(map, selectedRoute) {
  if (!map || typeof map !== 'object') return 0
  if (selectedRoute) {
    const val = map[selectedRoute]
    return typeof val === 'number' && Number.isFinite(val) ? val : 0
  }
  const nums = Object.values(map).filter((v) => typeof v === 'number' && Number.isFinite(v))
  return nums.length > 0 ? Math.max(...nums) : 0
}

function computeOverviewErrorPercent(overview, selectedRoute) {
  const errMap = overview?.error_rate
  if (!errMap || typeof errMap !== 'object') return 0
  const allValues = Object.values(errMap)
  const fractional = isFractionalErrorRate(allValues)

  if (selectedRoute) {
    return toErrorRatePercent(errMap[selectedRoute] ?? 0, fractional)
  }

  const entries = Object.entries(errMap).filter(
    ([, val]) => typeof val === 'number' && Number.isFinite(val),
  )
  if (entries.length === 0) return 0

  const throughputMap = overview?.throughput || {}
  let weightedSum = 0
  let totalWeight = 0
  for (const [route, val] of entries) {
    const weight =
      typeof throughputMap[route] === 'number' && throughputMap[route] > 0
        ? throughputMap[route]
        : 0
    weightedSum += toErrorRatePercent(val, fractional) * weight
    totalWeight += weight
  }

  if (totalWeight > 0) return weightedSum / totalWeight
  const simpleSum = entries.reduce(
    (acc, [, val]) => acc + toErrorRatePercent(val, fractional),
    0,
  )
  return simpleSum / entries.length
}

function buildSingleMetricSeries(rangeResponse, { transformValue } = {}) {
  const seriesMap = rangeResponse?.series
  if (!seriesMap || typeof seriesMap !== 'object') return { data: [], keys: [] }

  const keys = Object.keys(seriesMap).sort()
  if (keys.length === 0) return { data: [], keys: [] }

  const byTs = new Map()
  for (const key of keys) {
    const points = Array.isArray(seriesMap[key]) ? seriesMap[key] : []
    for (const pt of points) {
      const ts = pt.timestamp
      if (!byTs.has(ts)) {
        byTs.set(ts, { ts, label: formatTime(ts) })
      }
      const val = transformValue ? transformValue(pt.value) : pt.value
      byTs.get(ts)[key] = typeof val === 'number' && Number.isFinite(val) ? Number(val.toFixed(3)) : null
    }
  }

  const data = Array.from(byTs.values()).sort((a, b) => new Date(a.ts) - new Date(b.ts))
  return { data, keys }
}

function buildLatencySeries(p95Response, p99Response) {
  const p95Series = p95Response?.series || {}
  const p99Series = p99Response?.series || {}
  const routes = Array.from(new Set([...Object.keys(p95Series), ...Object.keys(p99Series)])).sort()
  if (routes.length === 0) return { data: [], lines: [] }

  const byTs = new Map()
  const addMetric = (seriesObj, suffix) => {
    for (const route of routes) {
      const points = Array.isArray(seriesObj[route]) ? seriesObj[route] : []
      const dataKey = `${route} (${suffix})`
      for (const pt of points) {
        const ts = pt.timestamp
        if (!byTs.has(ts)) {
          byTs.set(ts, { ts, label: formatTime(ts) })
        }
        byTs.get(ts)[dataKey] =
          typeof pt.value === 'number' && Number.isFinite(pt.value)
            ? Number(pt.value.toFixed(2))
            : null
      }
    }
  }

  addMetric(p99Series, 'P99')
  addMetric(p95Series, 'P95')

  const lines = []
  routes.forEach((route, idx) => {
    const color = SERIES_COLORS[idx % SERIES_COLORS.length]
    lines.push({ dataKey: `${route} (P99)`, color, dashed: false })
    lines.push({ dataKey: `${route} (P95)`, color, dashed: true })
  })

  const data = Array.from(byTs.values()).sort((a, b) => new Date(a.ts) - new Date(b.ts))
  return { data, lines }
}

function ChartCard({ title, unit, loading, data, lines, isDark }) {
  const gridStroke = isDark ? '#27272a' : '#e2e8f0'
  const axisStroke = isDark ? '#a1a1aa' : '#64748b'
  const tooltipStyle = {
    backgroundColor: isDark ? '#18181b' : '#ffffff',
    borderColor: isDark ? '#27272a' : '#e2e8f0',
    borderRadius: '0.5rem',
    fontSize: '12px',
    color: isDark ? '#f4f4f5' : '#0f172a',
  }

  return (
    <section className="surface-card rounded-xl bg-white p-4 dark:bg-zinc-900">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-slate-900 dark:text-zinc-100">{title}</h3>
        {unit && (
          <span className="text-xs font-medium text-slate-500 dark:text-zinc-400">{unit}</span>
        )}
      </div>

      {loading && data.length === 0 ? (
        <div className="flex h-[220px] items-center justify-center text-xs text-slate-500 dark:text-zinc-400">
          Loading series...
        </div>
      ) : data.length === 0 || lines.length === 0 ? (
        <div className="flex h-[220px] items-center justify-center rounded-lg border border-dashed border-slate-200 text-xs text-slate-500 dark:border-zinc-800 dark:text-zinc-400">
          No telemetry points in this window
        </div>
      ) : (
        <div className="h-[220px] w-full min-w-0">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={data} margin={{ top: 6, right: 10, left: -12, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={gridStroke} vertical={false} />
              <XAxis
                dataKey="label"
                stroke={axisStroke}
                fontSize={11}
                tickLine={false}
                minTickGap={24}
              />
              <YAxis stroke={axisStroke} fontSize={11} tickLine={false} width={48} />
              <Tooltip contentStyle={tooltipStyle} />
              <Legend wrapperStyle={{ fontSize: '11px', paddingTop: '6px' }} />
              {lines.map((line) => (
                <Line
                  key={line.dataKey}
                  type="monotone"
                  dataKey={line.dataKey}
                  stroke={line.color}
                  strokeWidth={2}
                  strokeDasharray={line.dashed ? '4 4' : undefined}
                  dot={false}
                  isAnimationActive={false}
                  connectNulls
                />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
    </section>
  )
}

function BreakerBadge({ name, state }) {
  const upper = String(state || 'UNKNOWN').toUpperCase()
  if (upper === 'OPEN') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full border border-rose-500/30 bg-rose-500/10 px-2.5 py-1 text-xs font-medium text-rose-700 dark:text-rose-300">
        <XOctagon size={13} strokeWidth={2} absoluteStrokeWidth />
        <span className="font-mono">{name}</span>
        <span className="font-semibold">OPEN</span>
      </span>
    )
  }
  if (upper === 'HALF_OPEN') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-xs font-medium text-amber-800 dark:text-amber-300">
        <AlertCircle size={13} strokeWidth={2} absoluteStrokeWidth />
        <span className="font-mono">{name}</span>
        <span className="font-semibold">HALF_OPEN</span>
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-700 dark:text-emerald-300">
      <CheckCircle2 size={13} strokeWidth={2} absoluteStrokeWidth />
      <span className="font-mono">{name}</span>
      <span className="font-semibold">{upper}</span>
    </span>
  )
}

function RuleStateBadge({ state }) {
  const lower = String(state || 'unknown').toLowerCase()
  if (lower === 'breach' || lower === 'tripped' || lower === 'open') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/15 px-2 py-0.5 text-xs font-semibold text-rose-700 dark:text-rose-300">
        <XOctagon size={12} strokeWidth={2} absoluteStrokeWidth />
        breach
      </span>
    )
  }
  if (lower === 'healthy' || lower === 'ok' || lower === 'closed') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-xs font-semibold text-emerald-700 dark:text-emerald-300">
        <CheckCircle2 size={12} strokeWidth={2} absoluteStrokeWidth />
        healthy
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-slate-200 px-2 py-0.5 text-xs font-medium text-slate-700 dark:bg-zinc-800 dark:text-zinc-300">
      <Clock size={12} strokeWidth={2} absoluteStrokeWidth />
      {lower}
    </span>
  )
}

export default function OverviewTab({ isDark, detectorStatus, detectorError }) {
  const [selectedRoute, setSelectedRoute] = useState('')
  const [windowVal, setWindowVal] = useState('15m')
  const [panelOpen, setPanelOpen] = useState(true)

  const fetchAllMetrics = useCallback(async () => {
    const routeArg = selectedRoute || undefined
    const [overview, throughput, p95, p99, errorRate, rateLimit] = await Promise.all([
      getMetricsOverview(),
      getMetricsRange({ metric: 'throughput', route: routeArg, window: windowVal }),
      getMetricsRange({ metric: 'p95_latency', route: routeArg, window: windowVal }),
      getMetricsRange({ metric: 'p99_latency', route: routeArg, window: windowVal }),
      getMetricsRange({ metric: 'error_rate', route: routeArg, window: windowVal }),
      getMetricsRange({ metric: 'rate_limit_rejections', route: routeArg, window: windowVal }),
    ])
    return { overview, throughput, p95, p99, errorRate, rateLimit }
  }, [selectedRoute, windowVal])

  const { data, error, loading, lastUpdated, refresh } = usePolling(
    fetchAllMetrics,
    10000,
    [selectedRoute, windowVal],
  )

  const overview = data?.overview
  const routes = useMemo(() => {
    const list = Array.isArray(overview?.routes) ? [...overview.routes] : []
    return list.sort()
  }, [overview])

  const kpis = useMemo(() => {
    const rps = sumSelected(overview?.throughput, selectedRoute)
    const errPct = computeOverviewErrorPercent(overview, selectedRoute)
    const p99 = maxSelected(overview?.p99_latency_ms, selectedRoute)
    const p95 = maxSelected(overview?.p95_latency_ms, selectedRoute)
    const breakers = overview?.circuit_breaker || {}
    const breakerEntries = Object.entries(breakers)
    const openBreakers = breakerEntries.filter(
      ([, state]) => String(state).toUpperCase() === 'OPEN',
    ).length
    const rateLimits = sumSelected(overview?.rate_limit_rejections, selectedRoute)

    return {
      rps,
      errPct,
      p99,
      p95,
      openBreakers,
      totalBreakers: breakerEntries.length,
      breakerEntries,
      rateLimits,
    }
  }, [overview, selectedRoute])

  const charts = useMemo(() => {
    const throughputChart = buildSingleMetricSeries(data?.throughput)
    const latencyChart = buildLatencySeries(data?.p95, data?.p99)

    const rawErrorSeries = data?.errorRate?.series || {}
    const allErrNums = Object.values(rawErrorSeries)
      .flat()
      .map((pt) => pt?.value)
    const errFractional = isFractionalErrorRate(allErrNums)
    const errorChart = buildSingleMetricSeries(data?.errorRate, {
      transformValue: (v) => toErrorRatePercent(v, errFractional),
    })

    const rateLimitChart = buildSingleMetricSeries(data?.rateLimit)

    const toLines = (keys) =>
      keys.map((key, idx) => ({
        dataKey: key,
        color: SERIES_COLORS[idx % SERIES_COLORS.length],
      }))

    return {
      throughput: { data: throughputChart.data, lines: toLines(throughputChart.keys) },
      latency: latencyChart,
      errorRate: { data: errorChart.data, lines: toLines(errorChart.keys) },
      rateLimit: { data: rateLimitChart.data, lines: toLines(rateLimitChart.keys) },
    }
  }, [data])

  const partialErrors = overview?.errors || []

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <label className="flex items-center gap-2 text-xs font-medium text-slate-600 dark:text-zinc-400">
            <span>Route</span>
            <select
              value={selectedRoute}
              onChange={(e) => setSelectedRoute(e.target.value)}
              className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-900 focus:border-sky-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
            >
              <option value="">All routes</option>
              {routes.map((route) => (
                <option key={route} value={route}>
                  {route}
                </option>
              ))}
            </select>
          </label>

          <div
            role="group"
            aria-label="Time window"
            className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5 dark:border-zinc-800 dark:bg-zinc-900"
          >
            {WINDOWS.map((win) => {
              const active = windowVal === win
              return (
                <button
                  key={win}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setWindowVal(win)}
                  className={`tap-clean rounded-md px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 ${
                    active
                      ? 'bg-slate-900 text-white dark:bg-zinc-100 dark:text-zinc-950'
                      : 'text-slate-600 hover:text-slate-900 dark:text-zinc-400 dark:hover:text-zinc-100'
                  }`}
                >
                  {win}
                </button>
              )
            })}
          </div>

          {partialErrors.length > 0 && (
            <span
              title={partialErrors.map((e) => `${e.metric}: ${e.error}`).join('\n')}
              className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-xs font-medium text-amber-800 dark:text-amber-300"
            >
              <AlertTriangle size={13} strokeWidth={2} absoluteStrokeWidth />
              Partial query errors: {partialErrors.map((e) => e.metric).join(', ')}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2.5">
          <span className="text-xs text-slate-500 tabular-nums dark:text-zinc-400">
            Updated {lastUpdated ? formatTime(lastUpdated) : '—'}
          </span>
          <button
            type="button"
            onClick={refresh}
            disabled={loading}
            className="tap-clean inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white ps-2.5 pe-3 py-1.5 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-100 disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800"
          >
            <RefreshCw
              size={13}
              strokeWidth={2}
              absoluteStrokeWidth
              className={loading ? 'animate-spin' : ''}
            />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-sm text-rose-800 dark:text-rose-200"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle size={16} strokeWidth={2} absoluteStrokeWidth />
            <span>Failed to load gateway metrics: {error.message}</span>
          </div>
          <button
            type="button"
            onClick={refresh}
            className="rounded-md border border-rose-500/40 bg-white/80 px-2.5 py-1 text-xs font-medium text-rose-900 hover:bg-white dark:bg-zinc-900 dark:text-rose-100"
          >
            Retry
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <div className="surface-card rounded-xl bg-white p-4 dark:bg-zinc-900">
          <p className="text-xs font-medium text-slate-500 dark:text-zinc-400">Throughput (RPS)</p>
          <p className="mt-1.5 text-2xl font-semibold tracking-tight text-slate-900 tabular-nums dark:text-zinc-100">
            {overview ? kpis.rps.toFixed(1) : '—'}
          </p>
          <p className="mt-1 text-xs text-slate-500 dark:text-zinc-400">
            {selectedRoute || `${routes.length} active route${routes.length === 1 ? '' : 's'}`}
          </p>
        </div>

        <div className="surface-card rounded-xl bg-white p-4 dark:bg-zinc-900">
          <p className="text-xs font-medium text-slate-500 dark:text-zinc-400">5xx Error Rate</p>
          <p
            className={`mt-1.5 text-2xl font-semibold tracking-tight tabular-nums ${
              kpis.errPct >= 5
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-slate-900 dark:text-zinc-100'
            }`}
          >
            {overview ? `${kpis.errPct.toFixed(2)}%` : '—'}
          </p>
          <p className="mt-1 text-xs text-slate-500 dark:text-zinc-400">Threshold 5.00%</p>
        </div>

        <div className="surface-card rounded-xl bg-white p-4 dark:bg-zinc-900">
          <p className="text-xs font-medium text-slate-500 dark:text-zinc-400">P99 Latency</p>
          <p
            className={`mt-1.5 text-2xl font-semibold tracking-tight tabular-nums ${
              kpis.p99 >= 1000
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-slate-900 dark:text-zinc-100'
            }`}
          >
            {overview ? `${Math.round(kpis.p99)} ms` : '—'}
          </p>
          <p className="mt-1 text-xs text-slate-500 tabular-nums dark:text-zinc-400">
            P95: {overview ? `${Math.round(kpis.p95)} ms` : '—'}
          </p>
        </div>

        <div className="surface-card rounded-xl bg-white p-4 dark:bg-zinc-900">
          <p className="text-xs font-medium text-slate-500 dark:text-zinc-400">Open Breakers</p>
          <p
            className={`mt-1.5 text-2xl font-semibold tracking-tight tabular-nums ${
              kpis.openBreakers > 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-emerald-600 dark:text-emerald-400'
            }`}
          >
            {overview ? `${kpis.openBreakers} / ${kpis.totalBreakers}` : '—'}
          </p>
          <p className="mt-1 text-xs text-slate-500 dark:text-zinc-400">
            {kpis.openBreakers > 0 ? 'Circuit tripped' : 'All breakers closed'}
          </p>
        </div>

        <div className="surface-card rounded-xl bg-white p-4 dark:bg-zinc-900">
          <p className="text-xs font-medium text-slate-500 dark:text-zinc-400">
            Rate-Limit 429s
          </p>
          <p className="mt-1.5 text-2xl font-semibold tracking-tight text-slate-900 tabular-nums dark:text-zinc-100">
            {overview ? Math.round(kpis.rateLimits) : '—'}
          </p>
          <p className="mt-1 text-xs text-slate-500 dark:text-zinc-400">Rejections in snapshot</p>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <ChartCard
          title="Throughput (RPS)"
          unit="req/s"
          loading={loading}
          data={charts.throughput.data}
          lines={charts.throughput.lines}
          isDark={isDark}
        />
        <ChartCard
          title="Latency P95 & P99"
          unit="ms"
          loading={loading}
          data={charts.latency.data}
          lines={charts.latency.lines}
          isDark={isDark}
        />
        <ChartCard
          title="5xx Error Rate"
          unit="%"
          loading={loading}
          data={charts.errorRate.data}
          lines={charts.errorRate.lines}
          isDark={isDark}
        />
        <ChartCard
          title="Rate-Limit Rejections (429s)"
          unit="count"
          loading={loading}
          data={charts.rateLimit.data}
          lines={charts.rateLimit.lines}
          isDark={isDark}
        />
      </div>

      <section className="surface-card rounded-xl bg-white dark:bg-zinc-900">
        <button
          type="button"
          aria-expanded={panelOpen}
          onClick={() => setPanelOpen((v) => !v)}
          className="tap-clean flex w-full items-center justify-between gap-3 px-4 py-3 text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500"
        >
          <div className="flex flex-wrap items-center gap-2.5">
            <Activity size={16} strokeWidth={2} absoluteStrokeWidth className="text-sky-500" />
            <span className="text-sm font-semibold text-slate-900 dark:text-zinc-100">
              Detector Rules &amp; Circuit Breakers
            </span>
            {detectorStatus?.healthy !== null && (
              <span
                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${
                  detectorStatus.healthy
                    ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                    : 'bg-rose-500/15 text-rose-700 dark:text-rose-300'
                }`}
              >
                {detectorStatus.healthy ? (
                  <ShieldCheck size={12} strokeWidth={2} absoluteStrokeWidth />
                ) : (
                  <ShieldAlert size={12} strokeWidth={2} absoluteStrokeWidth />
                )}
                {detectorStatus.healthy ? 'Detector healthy' : 'Detector degraded'}
              </span>
            )}
          </div>
          {panelOpen ? (
            <ChevronUp size={16} className="text-slate-400" />
          ) : (
            <ChevronDown size={16} className="text-slate-400" />
          )}
        </button>

        {panelOpen && (
          <div className="space-y-4 border-t border-slate-200/80 p-4 dark:border-zinc-800">
            <div>
              <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                Circuit Breakers
              </h4>
              {kpis.breakerEntries.length === 0 ? (
                <p className="text-xs text-slate-500 dark:text-zinc-400">
                  No circuit breaker metrics reported.
                </p>
              ) : (
                <div className="flex flex-wrap gap-2">
                  {kpis.breakerEntries.map(([name, state]) => (
                    <BreakerBadge key={name} name={name} state={state} />
                  ))}
                </div>
              )}
            </div>

            <div>
              <div className="mb-2 flex items-center justify-between gap-2">
                <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                  Detector Rule States
                </h4>
                {detectorStatus?.lastCheck && (
                  <span className="text-xs text-slate-500 tabular-nums dark:text-zinc-400">
                    Last check: {formatTime(detectorStatus.lastCheck)}
                  </span>
                )}
              </div>

              {detectorError ? (
                <p className="text-xs text-rose-600 dark:text-rose-400">
                  Unable to load detector status: {detectorError.message}
                </p>
              ) : !detectorStatus?.rules?.length ? (
                <p className="text-xs text-slate-500 dark:text-zinc-400">
                  No rule evaluation states reported yet.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="border-b border-slate-200 text-slate-500 dark:border-zinc-800 dark:text-zinc-400">
                        <th className="py-2 pr-4 font-medium">Route</th>
                        <th className="py-2 pr-4 font-medium">Rule</th>
                        <th className="py-2 pr-4 font-medium">State</th>
                        <th className="py-2 font-medium">Detail</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 dark:divide-zinc-800/70">
                      {detectorStatus.rules.map((item, idx) => (
                        <tr key={`${item.route}-${item.rule}-${idx}`}>
                          <td className="py-2 pr-4 font-mono text-slate-800 dark:text-zinc-200">
                            {item.route}
                          </td>
                          <td className="py-2 pr-4 font-medium text-slate-700 dark:text-zinc-300">
                            {item.rule}
                          </td>
                          <td className="py-2 pr-4">
                            <RuleStateBadge state={item.state} />
                          </td>
                          <td className="py-2 text-slate-500 dark:text-zinc-400">
                            {item.detail || '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        )}
      </section>
    </div>
  )
}
