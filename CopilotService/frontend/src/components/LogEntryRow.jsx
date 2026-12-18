import { ChevronDown, ChevronRight } from 'lucide-react'
import { formatDateTime } from '../api/client.js'
import { formatLogTimestamp, statusClass } from '../utils/logFormat.js'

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

export default function LogEntryRow({ entry, isExpanded, onToggle, showDate = false }) {
  const methodPath = [entry.method, entry.path].filter(Boolean).join(' ')

  return (
    <div className="bg-white dark:bg-zinc-950">
      <button
        type="button"
        aria-expanded={isExpanded}
        onClick={onToggle}
        className="tap-clean flex w-full items-center gap-2.5 px-3 py-2 text-start transition-colors hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sky-500 dark:hover:bg-zinc-900/70"
      >
        <span aria-hidden="true" className="shrink-0 text-slate-400">
          {isExpanded ? (
            <ChevronDown size={13} strokeWidth={2} absoluteStrokeWidth />
          ) : (
            <ChevronRight size={13} strokeWidth={2} absoluteStrokeWidth className="rtl:-scale-x-100" />
          )}
        </span>
        <span className="shrink-0 text-slate-500 tabular-nums dark:text-zinc-400">
          {formatLogTimestamp(entry.timestamp, showDate)}
        </span>
        <LevelBadge level={entry.level} />
        <span className="w-24 shrink-0 truncate text-sky-700 dark:text-sky-400">
          {entry.route || '*'}
        </span>
        <span className="hidden w-48 shrink-0 truncate text-slate-700 sm:inline dark:text-zinc-300">
          {methodPath || '—'}
        </span>
        <span className={`w-10 shrink-0 text-end tabular-nums ${statusClass(entry.status)}`}>
          {entry.status ?? '—'}
        </span>
        <span className="w-16 shrink-0 text-end text-slate-500 tabular-nums dark:text-zinc-400">
          {typeof entry.latency_ms === 'number' ? `${Math.round(entry.latency_ms)}ms` : '—'}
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
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <span className="text-[11px] text-slate-500 dark:text-zinc-400">timestamp</span>
              <p className="break-all tabular-nums text-slate-900 dark:text-zinc-100">
                {formatDateTime(entry.timestamp)}
              </p>
            </div>
            <div>
              <span className="text-[11px] text-slate-500 dark:text-zinc-400">request_id</span>
              <p className="break-all text-slate-900 dark:text-zinc-100">
                {entry.request_id || '—'}
              </p>
            </div>
            <div>
              <span className="text-[11px] text-slate-500 dark:text-zinc-400">method &amp; path</span>
              <p className="break-all text-slate-900 dark:text-zinc-100">{methodPath || '—'}</p>
            </div>
            <div>
              <span className="text-[11px] text-slate-500 dark:text-zinc-400">event</span>
              <p className="break-all text-slate-900 dark:text-zinc-100">
                {entry.event || '—'}
              </p>
            </div>
            <div>
              <span className="text-[11px] text-slate-500 dark:text-zinc-400">logger</span>
              <p className="break-all text-slate-900 dark:text-zinc-100">
                {entry.logger || '—'}
              </p>
            </div>
            <div>
              <span className="text-[11px] text-slate-500 dark:text-zinc-400">timestamp_ns</span>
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
}
