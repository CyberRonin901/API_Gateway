const rawBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim()
if (!rawBaseUrl) {
  throw new Error('Missing required environment variable: VITE_API_BASE_URL')
}
const BASE_URL = rawBaseUrl.replace(/\/+$/, '')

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
    let detail = `Request failed (${response.status})`
    try {
      const body = await response.json()
      if (typeof body?.detail === 'string') {
        detail = body.detail
      } else if (Array.isArray(body?.detail) && body.detail[0]?.msg) {
        detail = body.detail[0].msg
      } else if (typeof body?.message === 'string') {
        detail = body.message
      }
    } catch {
      // Keep status fallback when response is not JSON.
    }
    const err = new Error(detail)
    err.status = response.status
    throw err
  }

  return response.json()
}

export function getMetricsOverview() {
  return apiFetch('/api/metrics/overview')
}

export function getMetricsRange({ metric, route, window }) {
  return apiFetch('/api/metrics/range', {
    params: {
      metric,
      route: route || undefined,
      window: window || '15m',
    },
  })
}

export function getIncidents({ status, limit = 50 } = {}) {
  return apiFetch('/api/incidents', {
    params: {
      status: status && status !== 'ALL' ? status : undefined,
      limit,
    },
  })
}

export function getIncident(incidentId) {
  return apiFetch(`/api/incidents/${incidentId}`)
}

export function resolveIncident(incidentId) {
  return apiFetch(`/api/incidents/${incidentId}/resolve`, {
    method: 'POST',
  })
}

export function getDetectorStatus() {
  return apiFetch('/api/detector/status')
}

export function getLogs({
  route,
  level,
  status,
  limit = 100,
  window,
  start,
  end,
  direction,
  signal,
} = {}) {
  return apiFetch('/api/logs', {
    signal,
    params: {
      route: route || undefined,
      level: level && level !== 'ALL' ? level : undefined,
      status: status && status !== 'ALL' ? status : undefined,
      limit,
      window: window || undefined,
      start: start || undefined,
      end: end || undefined,
      direction: direction || undefined,
    },
  })
}

export function getRunbooks() {
  return apiFetch('/api/rag/runbooks')
}

export function ingestRunbooks() {
  return apiFetch('/api/rag/ingest', {
    method: 'POST',
  })
}

export function getChatHistory(sessionId, limit = 50) {
  return apiFetch('/api/chat/history', {
    params: {
      session_id: sessionId,
      limit,
    },
  })
}

export function isFractionalErrorRate(values) {
  const nums = values.filter((v) => typeof v === 'number' && Number.isFinite(v))
  if (nums.length === 0) return true
  const positive = nums.filter((v) => v > 0)
  if (positive.length === 0) return true
  return Math.max(...positive) <= 1
}

export function toErrorRatePercent(value, fractional) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 0
  return fractional ? value * 100 : value
}

export function formatTime(isoOrDate) {
  if (!isoOrDate) return '—'
  const date = isoOrDate instanceof Date ? isoOrDate : new Date(isoOrDate)
  if (Number.isNaN(date.getTime())) return String(isoOrDate)
  return date.toLocaleTimeString([], {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

export function formatDateTime(iso) {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return String(iso)
  return date.toLocaleString([], {
    hour12: false,
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function normalizeRuleState(value) {
  if (typeof value === 'string') return value.toLowerCase()
  if (value && typeof value === 'object') {
    const candidate = value.state || value.status || value.result
    if (typeof candidate === 'string') return candidate.toLowerCase()
  }
  return 'unknown'
}

export function parseDetectorStatus(raw) {
  if (!raw || typeof raw !== 'object') {
    return {
      telemetryMissing: false,
      telemetryReason: '',
      healthy: null,
      lastCheck: null,
      rules: [],
    }
  }

  const telemetryAlertObj =
    raw.telemetry_alert && typeof raw.telemetry_alert === 'object' ? raw.telemetry_alert : null

  const activeAlerts = Array.isArray(raw.alerts)
    ? raw.alerts.filter((a) => {
        if (typeof a === 'string') return a.toLowerCase().includes('telemetry')
        return a && (a.active === true || String(a.type || a.name || '').includes('telemetry'))
      })
    : []

  const telemetryMissing = Boolean(
    raw.telemetry_missing ||
      raw.stale_telemetry ||
      raw.telemetry_stale ||
      raw.telemetry_alert === true ||
      telemetryAlertObj?.active ||
      telemetryAlertObj?.missing ||
      activeAlerts.length > 0,
  )

  const telemetryReason =
    raw.telemetry_reason ||
    raw.reason ||
    telemetryAlertObj?.reason ||
    telemetryAlertObj?.message ||
    (typeof activeAlerts[0] === 'string'
      ? activeAlerts[0]
      : activeAlerts[0]?.message || activeAlerts[0]?.reason) ||
    ''

  const healthy =
    typeof raw.healthy === 'boolean'
      ? raw.healthy
      : typeof raw.status === 'string'
        ? raw.status.toLowerCase() === 'ok' || raw.status.toLowerCase() === 'healthy'
        : null

  const lastCheck = raw.last_check || raw.last_run || raw.updated_at || raw.timestamp || null

  const rules = []
  const ruleSource = raw.rules || raw.rule_states || raw.states || raw.routes

  if (Array.isArray(ruleSource)) {
    for (const item of ruleSource) {
      if (!item || typeof item !== 'object') continue
      rules.push({
        route: item.route || '*',
        rule: item.rule || item.name || 'rule',
        state: normalizeRuleState(item),
        detail: item.detail || item.message || '',
      })
    }
  } else if (ruleSource && typeof ruleSource === 'object') {
    for (const [outerKey, outerVal] of Object.entries(ruleSource)) {
      if (
        outerVal &&
        typeof outerVal === 'object' &&
        !Array.isArray(outerVal) &&
        !('state' in outerVal) &&
        !('status' in outerVal)
      ) {
        for (const [innerKey, innerVal] of Object.entries(outerVal)) {
          rules.push({
            route: outerKey,
            rule: innerKey,
            state: normalizeRuleState(innerVal),
            detail:
              innerVal && typeof innerVal === 'object'
                ? innerVal.detail || innerVal.message || ''
                : '',
          })
        }
      } else {
        rules.push({
          route: outerVal?.route || '*',
          rule: outerKey,
          state: normalizeRuleState(outerVal),
          detail:
            outerVal && typeof outerVal === 'object'
              ? outerVal.detail || outerVal.message || ''
              : '',
        })
      }
    }
  }

  return {
    telemetryMissing,
    telemetryReason,
    healthy,
    lastCheck,
    rules,
  }
}
