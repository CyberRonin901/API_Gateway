const pad2 = (n) => String(n).padStart(2, '0')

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

export function logKey(entry) {
  return `${entry.timestamp_ns || entry.timestamp}-${entry.request_id || ''}-${(entry.raw || '').slice(0, 48)}`
}

export function formatLogTimestamp(timestamp, includeDate = false) {
  if (!timestamp) return '--:--:--.---'
  const date = new Date(timestamp)
  if (Number.isNaN(date.getTime())) return String(timestamp)
  const time = `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}.${String(date.getMilliseconds()).padStart(3, '0')}`
  if (!includeDate) return time
  return `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${time}`
}

export function statusClass(status) {
  if (typeof status !== 'number') return 'text-slate-500 dark:text-zinc-400'
  if (status >= 500) return 'text-rose-600 dark:text-rose-400 font-semibold'
  if (status >= 400) return 'text-amber-700 dark:text-amber-300 font-semibold'
  if (status >= 200 && status < 300) return 'text-emerald-600 dark:text-emerald-400'
  return 'text-slate-600 dark:text-zinc-300'
}

export function toLocalDateTimeValue(date) {
  if (!(date instanceof Date) || Number.isNaN(date.getTime())) return ''
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}T${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`
}

export function parseLocalDateTimeToIso(value) {
  if (!value || !String(value).trim()) return null
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? null : date.toISOString()
}

export function getLocalTimeZoneLabel() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Local time'
  } catch {
    return 'Local time'
  }
}
