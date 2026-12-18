export function logKey(entry) {
  return `${entry.timestamp_ns || entry.timestamp}-${entry.request_id || ''}-${(entry.raw || '').slice(0, 48)}`
}

export function formatLogTimestamp(timestamp, includeDate = false) {
  if (!timestamp) return '--:--:--.---'
  const date = new Date(timestamp)
  if (Number.isNaN(date.getTime())) return String(timestamp)
  const hh = String(date.getHours()).padStart(2, '0')
  const mm = String(date.getMinutes()).padStart(2, '0')
  const ss = String(date.getSeconds()).padStart(2, '0')
  const ms = String(date.getMilliseconds()).padStart(3, '0')
  const time = `${hh}:${mm}:${ss}.${ms}`
  if (!includeDate) return time
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${month}-${day} ${time}`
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
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  const hh = String(date.getHours()).padStart(2, '0')
  const mm = String(date.getMinutes()).padStart(2, '0')
  const ss = String(date.getSeconds()).padStart(2, '0')
  return `${year}-${month}-${day}T${hh}:${mm}:${ss}`
}

export function parseLocalDateTimeToIso(value) {
  if (!value || !String(value).trim()) return null
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return null
  return date.toISOString()
}

export function getLocalTimeZoneLabel() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Local time'
  } catch {
    return 'Local time'
  }
}
