import { formatTime } from './format.js'

export const SERIES_COLORS = ['#0ea5e9', '#f59e0b', '#10b981', '#f43f5e', '#8b5cf6', '#06b6d4']

const isFiniteNum = (v) => typeof v === 'number' && Number.isFinite(v)

function selectedNumbers(map, selectedRoute) {
  if (!map || typeof map !== 'object') return []
  const values = selectedRoute ? [map[selectedRoute]] : Object.values(map)
  return values.filter(isFiniteNum)
}

export function sumSelected(map, selectedRoute) {
  return selectedNumbers(map, selectedRoute).reduce((acc, v) => acc + v, 0)
}

export function maxSelected(map, selectedRoute) {
  const nums = selectedNumbers(map, selectedRoute)
  return nums.length > 0 ? Math.max(...nums) : 0
}

export function isFractionalErrorRate(values) {
  const positive = values.filter((v) => isFiniteNum(v) && v > 0)
  return positive.length === 0 || Math.max(...positive) <= 1
}

export function toErrorRatePercent(value, fractional) {
  if (!isFiniteNum(value)) return 0
  return fractional ? value * 100 : value
}

export function computeOverviewErrorPercent(overview, selectedRoute) {
  const errMap = overview?.error_rate
  if (!errMap || typeof errMap !== 'object') return 0

  const fractional = isFractionalErrorRate(Object.values(errMap))
  if (selectedRoute) {
    return toErrorRatePercent(errMap[selectedRoute] ?? 0, fractional)
  }

  const entries = Object.entries(errMap).filter(([, val]) => isFiniteNum(val))
  if (entries.length === 0) return 0

  const throughputMap = overview?.throughput || {}
  let weightedSum = 0
  let totalWeight = 0
  let simpleSum = 0

  for (const [route, val] of entries) {
    const pct = toErrorRatePercent(val, fractional)
    const weight = isFiniteNum(throughputMap[route]) && throughputMap[route] > 0 ? throughputMap[route] : 0
    weightedSum += pct * weight
    totalWeight += weight
    simpleSum += pct
  }

  return totalWeight > 0 ? weightedSum / totalWeight : simpleSum / entries.length
}

function mergeSeries(seriesEntries, { transformValue, decimals = 3 } = {}) {
  const byTs = new Map()

  for (const { key, points } of seriesEntries) {
    if (!Array.isArray(points)) continue
    for (const pt of points) {
      let row = byTs.get(pt.timestamp)
      if (!row) {
        row = {
          ts: pt.timestamp,
          _ms: new Date(pt.timestamp).getTime(),
          label: formatTime(pt.timestamp),
        }
        byTs.set(pt.timestamp, row)
      }
      const val = transformValue ? transformValue(pt.value) : pt.value
      row[key] = isFiniteNum(val) ? Number(val.toFixed(decimals)) : null
    }
  }

  return Array.from(byTs.values()).sort((a, b) => a._ms - b._ms)
}

export function buildSingleMetricChart(rangeResponse, options) {
  const seriesMap = rangeResponse?.series
  if (!seriesMap || typeof seriesMap !== 'object') return { data: [], lines: [] }

  const keys = Object.keys(seriesMap).sort()
  if (keys.length === 0) return { data: [], lines: [] }

  const data = mergeSeries(
    keys.map((key) => ({ key, points: seriesMap[key] })),
    options,
  )
  const lines = keys.map((dataKey, idx) => ({
    dataKey,
    color: SERIES_COLORS[idx % SERIES_COLORS.length],
  }))

  return { data, lines }
}

export function buildLatencyChart(p95Response, p99Response) {
  const p95Series = p95Response?.series || {}
  const p99Series = p99Response?.series || {}
  const routes = Array.from(new Set([...Object.keys(p95Series), ...Object.keys(p99Series)])).sort()
  if (routes.length === 0) return { data: [], lines: [] }

  const entries = []
  const lines = []

  routes.forEach((route, idx) => {
    const color = SERIES_COLORS[idx % SERIES_COLORS.length]
    entries.push({ key: `${route} (P99)`, points: p99Series[route] })
    entries.push({ key: `${route} (P95)`, points: p95Series[route] })
    lines.push({ dataKey: `${route} (P99)`, color, dashed: false })
    lines.push({ dataKey: `${route} (P95)`, color, dashed: true })
  })

  return { data: mergeSeries(entries, { decimals: 2 }), lines }
}
