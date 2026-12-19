import { AlertOctagon, Info, X } from 'lucide-react'

export default function ToastContainer({ toasts, onSelectIncident, onDismiss }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="pointer-events-none fixed inset-x-4 bottom-4 z-40 flex flex-col gap-2.5 sm:start-auto sm:end-4 sm:w-full sm:max-w-sm"
    >
      {toasts.map((toast) => {
        const isIncident = toast.kind === 'incident'
        const Icon = isIncident ? AlertOctagon : Info

        return (
          <div
            key={toast.id}
            className="surface-card pointer-events-auto flex items-start gap-3 rounded-xl bg-white p-3.5 shadow-lg dark:bg-zinc-900"
          >
            <div
              aria-hidden="true"
              className={`mt-0.5 shrink-0 ${
                isIncident
                  ? 'text-rose-600 dark:text-rose-400'
                  : 'text-sky-600 dark:text-sky-400'
              }`}
            >
              <Icon size={17} strokeWidth={2} absoluteStrokeWidth />
            </div>

            <button
              type="button"
              onClick={() => {
                if (toast.incidentId) onSelectIncident(toast.incidentId)
                onDismiss(toast.id)
              }}
              className="min-w-0 flex-1 text-start focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500"
            >
              <p className="text-sm font-semibold text-slate-900 dark:text-zinc-100">
                {toast.title}
              </p>
              <p className="mt-0.5 text-xs text-slate-600 dark:text-zinc-400">{toast.message}</p>
            </button>

            <button
              type="button"
              onClick={() => onDismiss(toast.id)}
              aria-label="Dismiss notification"
              className="tap-clean shrink-0 rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
            >
              <X size={14} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
            </button>
          </div>
        )
      })}
    </div>
  )
}
