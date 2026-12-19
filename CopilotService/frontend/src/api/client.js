const rawBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim()
if (!rawBaseUrl) {
  throw new Error('Missing required environment variable: VITE_API_BASE_URL')
}
const BASE_URL = rawBaseUrl.replace(/\/+$/, '')

export const omitAll = (value) => (value && value !== 'ALL' ? value : undefined)

export function apiUrl(path, params) {
  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  const url = `${BASE_URL}${normalizedPath}`
  if (!params) return url

  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') {
      search.set(key, String(value))
    }
  }
  const qs = search.toString()
  return qs ? `${url}?${qs}` : url
}

export async function readErrorMessage(response, fallback) {
  try {
    const body = await response.json()
    if (typeof body?.detail === 'string') return body.detail
    if (Array.isArray(body?.detail) && body.detail[0]?.msg) return body.detail[0].msg
    if (typeof body?.message === 'string') return body.message
  } catch {
    return fallback
  }
  return fallback
}

export async function apiFetch(path, options = {}) {
  const { params, ...fetchOptions } = options
  const response = await fetch(apiUrl(path, params), {
    ...fetchOptions,
    headers: {
      Accept: 'application/json',
      ...fetchOptions.headers,
    },
  })

  if (!response.ok) {
    const detail = await readErrorMessage(response, `Request failed (${response.status})`)
    const err = new Error(detail)
    err.status = response.status
    throw err
  }

  return response.json()
}

export const getMetricsOverview = () => apiFetch('/api/metrics/overview')

export const getMetricsRange = ({ metric, route, window = '15m' }) =>
  apiFetch('/api/metrics/range', { params: { metric, route: route || undefined, window } })

export const getIncidents = ({ status, limit = 50 } = {}) =>
  apiFetch('/api/incidents', { params: { status: omitAll(status), limit } })

export const getIncident = (incidentId) => apiFetch(`/api/incidents/${incidentId}`)

export const resolveIncident = (incidentId) =>
  apiFetch(`/api/incidents/${incidentId}/resolve`, { method: 'POST' })

export const retryIncidentRca = (incidentId) =>
  apiFetch(`/api/incidents/${incidentId}/rca/retry`, { method: 'POST' })

export const getDetectorStatus = () => apiFetch('/api/detector/status')

export const getLogs = ({
  route,
  level,
  status,
  limit = 100,
  window,
  start,
  end,
  direction,
  signal,
} = {}) =>
  apiFetch('/api/logs', {
    signal,
    params: {
      route: route || undefined,
      level: omitAll(level),
      status: omitAll(status),
      limit,
      window: window || undefined,
      start: start || undefined,
      end: end || undefined,
      direction: direction || undefined,
    },
  })

export const getRunbooks = () => apiFetch('/api/rag/runbooks')

export const ingestRunbooks = () => apiFetch('/api/rag/ingest', { method: 'POST' })

export const getChatHistory = (sessionId, limit = 50) =>
  apiFetch('/api/chat/history', { params: { session_id: sessionId, limit } })

function normalizeRuleState(value) {
  const candidate =
    typeof value === 'string' ? value : value?.state || value?.status || value?.result
  return typeof candidate === 'string' ? candidate.toLowerCase() : 'unknown'
}

function readDetail(value) {
  return value && typeof value === 'object' ? value.detail || value.message || '' : ''
}

function parseDetectorRules(source) {
  if (!source || typeof source !== 'object') return []

  if (Array.isArray(source)) {
    return source
      .filter((item) => item && typeof item === 'object')
      .map((item) => ({
        route: item.route || '*',
        rule: item.rule || item.name || 'rule',
        state: normalizeRuleState(item),
        detail: readDetail(item),
      }))
  }

  const rules = []
  for (const [outerKey, outerVal] of Object.entries(source)) {
    const isNestedRouteMap =
      outerVal &&
      typeof outerVal === 'object' &&
      !Array.isArray(outerVal) &&
      !('state' in outerVal) &&
      !('status' in outerVal)

    if (isNestedRouteMap) {
      for (const [rule, val] of Object.entries(outerVal)) {
        rules.push({
          route: outerKey,
          rule,
          state: normalizeRuleState(val),
          detail: readDetail(val),
        })
      }
    } else {
      rules.push({
        route: outerVal?.route || '*',
        rule: outerKey,
        state: normalizeRuleState(outerVal),
        detail: readDetail(outerVal),
      })
    }
  }
  return rules
}

export function parseDetectorStatus(raw) {
  if (!raw || typeof raw !== 'object') {
    return { telemetryMissing: false, telemetryReason: '', healthy: null, lastCheck: null, rules: [] }
  }

  const alertObj =
    raw.telemetry_alert && typeof raw.telemetry_alert === 'object' ? raw.telemetry_alert : null

  const activeAlerts = Array.isArray(raw.alerts)
    ? raw.alerts.filter((a) =>
        typeof a === 'string'
          ? a.toLowerCase().includes('telemetry')
          : a && (a.active === true || String(a.type || a.name || '').includes('telemetry')),
      )
    : []

  const firstAlert = activeAlerts[0]
  const firstAlertReason =
    typeof firstAlert === 'string' ? firstAlert : firstAlert?.message || firstAlert?.reason

  const telemetryMissing = Boolean(
    raw.telemetry_missing ||
      raw.stale_telemetry ||
      raw.telemetry_stale ||
      raw.telemetry_alert === true ||
      alertObj?.active ||
      alertObj?.missing ||
      activeAlerts.length > 0,
  )

  const telemetryReason =
    raw.telemetry_reason ||
    raw.reason ||
    alertObj?.reason ||
    alertObj?.message ||
    firstAlertReason ||
    ''

  let healthy = null
  if (typeof raw.healthy === 'boolean') {
    healthy = raw.healthy
  } else if (typeof raw.status === 'string') {
    const status = raw.status.toLowerCase()
    healthy = status === 'ok' || status === 'healthy'
  }

  return {
    telemetryMissing,
    telemetryReason,
    healthy,
    lastCheck: raw.last_check || raw.last_run || raw.updated_at || raw.timestamp || null,
    rules: parseDetectorRules(raw.rules || raw.rule_states || raw.states || raw.routes),
  }
}
