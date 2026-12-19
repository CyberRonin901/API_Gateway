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
import { useCallback, useEffect, useMemo, useState } from 'react'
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
import { getMetricsOverview, getMetricsRange } from '../api/client.js'
import { usePolling } from '../hooks/usePolling.js'
import { formatTime } from '../utils/format.js'
import {
  buildLatencyChart,
  buildSingleMetricChart,
  computeOverviewErrorPercent,
  isFractionalErrorRate,
  maxSelected,
  sumSelected,
  toErrorRatePercent,
} from '../utils/metrics.js'

const WINDOWS = ['5m', '15m', '1h', '6h']

const BREAKER_CONFIG = {
  OPEN: {
    Icon: XOctagon,
    classes: 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300',
  },
  HALF_OPEN: {
    Icon: AlertCircle,
    classes: 'border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-300',
  },
  DEFAULT: {
    Icon: CheckCircle2,
    classes: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
  },
}

const RULE_CONFIG = {
  breach: {
    Icon: XOctagon,
    label: 'breach',
    classes: 'bg-rose-500/15 font-semibold text-rose-700 dark:text-rose-300',
  },
  healthy: {
    Icon: CheckCircle2,
    label: 'healthy',
    classes: 'bg-emerald-500/15 font-semibold text-emerald-700 dark:text-emerald-300',
  },
  default: {
    Icon: Clock,
    classes: 'bg-slate-200 font-medium text-slate-700 dark:bg-zinc-800 dark:text-zinc-300',
  },
}

function KpiCard({ label, value, valueClass = 'text-slate-900 dark:text-zinc-100', subtext }) {
  return (
    <div className="surface-card rounded-xl bg-white p-4 dark:bg-zinc-900">
      <p className="text-xs font-medium text-slate-500 dark:text-zinc-400">{label}</p>
      <p className={`mt-1.5 text-2xl font-semibold tracking-tight tabular-nums ${valueClass}`}>
        {value}
      </p>
      <p className="mt-1 text-xs text-slate-500 tabular-nums dark:text-zinc-400">{subtext}</p>
    </div>
  )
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
  const { Icon, classes } = BREAKER_CONFIG[upper] || BREAKER_CONFIG.DEFAULT
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${classes}`}>
      <Icon size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
      <span className="font-mono">{name}</span>
      <span className="font-semibold">{upper}</span>
    </span>
  )
}

function RuleStateBadge({ state }) {
  const lower = String(state || 'unknown').toLowerCase()
  const key =
    lower === 'breach' || lower === 'tripped' || lower === 'open'
      ? 'breach'
      : lower === 'healthy' || lower === 'ok' || lower === 'closed'
        ? 'healthy'
        : 'default'
  const { Icon, label, classes } = RULE_CONFIG[key]

  return (
    <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs ${classes}`}>
      <Icon size={12} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
      {label || lower}
    </span>
  )
}

export default function OverviewTab({ isDark, detectorStatus, detectorError, onRoutes }) {
  const [selectedRoute, setSelectedRoute] = useState('')
  const [windowVal, setWindowVal] = useState('15m')
  const [panelOpen, setPanelOpen] = useState(true)

  const fetchAllMetrics = useCallback(async () => {
    const route = selectedRoute || undefined
    const [overview, throughput, p95, p99, errorRate, rateLimit] = await Promise.all([
      getMetricsOverview(),
      getMetricsRange({ metric: 'throughput', route, window: windowVal }),
      getMetricsRange({ metric: 'p95_latency', route, window: windowVal }),
      getMetricsRange({ metric: 'p99_latency', route, window: windowVal }),
      getMetricsRange({ metric: 'error_rate', route, window: windowVal }),
      getMetricsRange({ metric: 'rate_limit_rejections', route, window: windowVal }),
    ])
    return { overview, throughput, p95, p99, errorRate, rateLimit }
  }, [selectedRoute, windowVal])

  const { data, error, loading, lastUpdated, refresh } = usePolling(
    fetchAllMetrics,
    10000,
    `${selectedRoute}|${windowVal}`,
  )

  const overview = data?.overview

  const routes = useMemo(() => {
    const set = new Set()
    for (const route of overview?.routes || []) {
      if (route && route !== '*') set.add(route)
    }
    for (const rule of detectorStatus?.rules || []) {
      if (rule?.route && rule.route !== '*') set.add(rule.route)
    }
    for (const range of [data?.throughput, data?.p95, data?.p99, data?.errorRate, data?.rateLimit]) {
      for (const key of Object.keys(range?.series || {})) {
        if (key && key !== '*') set.add(key)
      }
    }
    return Array.from(set).sort()
  }, [overview, detectorStatus, data])

  useEffect(() => {
    if (routes.length > 0) {
      onRoutes?.(routes)
    }
  }, [routes, onRoutes])

  const kpis = useMemo(() => {
    const breakerEntries = Object.entries(overview?.circuit_breaker || {})
    return {
      rps: sumSelected(overview?.throughput, selectedRoute),
      errPct: computeOverviewErrorPercent(overview, selectedRoute),
      p99: maxSelected(overview?.p99_latency_ms, selectedRoute),
      p95: maxSelected(overview?.p95_latency_ms, selectedRoute),
      openBreakers: breakerEntries.filter(([, s]) => String(s).toUpperCase() === 'OPEN').length,
      totalBreakers: breakerEntries.length,
      breakerEntries,
      rateLimits: sumSelected(overview?.rate_limit_rejections, selectedRoute),
    }
  }, [overview, selectedRoute])

  const charts = useMemo(() => {
    const rawErrorSeries = data?.errorRate?.series || {}
    const errFractional = isFractionalErrorRate(
      Object.values(rawErrorSeries)
        .flat()
        .map((pt) => pt?.value),
    )

    return {
      throughput: buildSingleMetricChart(data?.throughput),
      latency: buildLatencyChart(data?.p95, data?.p99),
      errorRate: buildSingleMetricChart(data?.errorRate, {
        transformValue: (v) => toErrorRatePercent(v, errFractional),
      }),
      rateLimit: buildSingleMetricChart(data?.rateLimit),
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
              className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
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
              <AlertTriangle size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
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
              aria-hidden="true"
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
            <AlertTriangle size={16} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
            <span>Failed to load gateway metrics: {error.message}</span>
          </div>
          <button
            type="button"
            onClick={refresh}
            className="tap-clean rounded-md border border-rose-500/40 bg-white/80 px-2.5 py-1 text-xs font-medium text-rose-900 hover:bg-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-500 dark:bg-zinc-900 dark:text-rose-100"
          >
            Retry
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <KpiCard
          label="Throughput (RPS)"
          value={overview ? kpis.rps.toFixed(1) : '—'}
          subtext={selectedRoute || `${routes.length} route${routes.length === 1 ? '' : 's'}`}
        />
        <KpiCard
          label="5xx Error Rate"
          value={overview ? `${kpis.errPct.toFixed(2)}%` : '—'}
          valueClass={
            kpis.errPct >= 5
              ? 'text-rose-600 dark:text-rose-400'
              : 'text-slate-900 dark:text-zinc-100'
          }
          subtext="Threshold 5.00%"
        />
        <KpiCard
          label="P99 Latency"
          value={overview ? `${Math.round(kpis.p99)} ms` : '—'}
          valueClass={
            kpis.p99 >= 1000
              ? 'text-rose-600 dark:text-rose-400'
              : 'text-slate-900 dark:text-zinc-100'
          }
          subtext={`P95: ${overview ? `${Math.round(kpis.p95)} ms` : '—'}`}
        />
        <KpiCard
          label="Open Breakers"
          value={overview ? `${kpis.openBreakers} / ${kpis.totalBreakers}` : '—'}
          valueClass={
            kpis.openBreakers > 0
              ? 'text-rose-600 dark:text-rose-400'
              : 'text-emerald-600 dark:text-emerald-400'
          }
          subtext={kpis.openBreakers > 0 ? 'Circuit tripped' : 'All breakers closed'}
        />
        <KpiCard
          label="Rate-Limit 429s"
          value={overview ? Math.round(kpis.rateLimits) : '—'}
          subtext="Rejections in snapshot"
        />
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
            <Activity
              size={16}
              strokeWidth={2}
              absoluteStrokeWidth
              aria-hidden="true"
              className="text-sky-500"
            />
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
                  <ShieldCheck size={12} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
                ) : (
                  <ShieldAlert size={12} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
                )}
                {detectorStatus.healthy ? 'Detector healthy' : 'Detector degraded'}
              </span>
            )}
          </div>
          {panelOpen ? (
            <ChevronUp size={16} aria-hidden="true" className="text-slate-400" />
          ) : (
            <ChevronDown size={16} aria-hidden="true" className="text-slate-400" />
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
