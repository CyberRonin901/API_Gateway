import { AlertTriangle, RefreshCw } from 'lucide-react'

export default function TelemetryBanner({ alert, onCheckStatus }) {
  if (!alert?.active) return null

  return (
    <div
      role="alert"
      className="border-b border-amber-500/30 bg-amber-500/10 text-amber-950 dark:bg-amber-500/15 dark:text-amber-100"
    >
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-2.5 sm:px-6">
        <div className="flex min-w-0 items-center gap-2.5">
          <AlertTriangle
            size={17}
            strokeWidth={2}
            absoluteStrokeWidth
            aria-hidden="true"
            className="shrink-0 text-amber-600 dark:text-amber-400"
          />
          <p className="text-xs sm:text-sm">
            <span className="font-semibold">Telemetry missing:</span>{' '}
            <span className="text-amber-900/90 dark:text-amber-100/90">
              {alert.reason || 'Prometheus or Loki is unreachable, or gateway metrics are stale.'}
            </span>
          </p>
        </div>

        <button
          type="button"
          onClick={onCheckStatus}
          className="tap-clean inline-flex shrink-0 items-center gap-1.5 rounded-md border border-amber-600/30 bg-white/70 ps-2.5 pe-3 py-1 text-xs font-medium text-amber-900 transition-colors hover:bg-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-500 dark:border-amber-400/30 dark:bg-zinc-900/70 dark:text-amber-200 dark:hover:bg-zinc-900"
        >
          <RefreshCw size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
          Check status
        </button>
      </div>
    </div>
  )
}
