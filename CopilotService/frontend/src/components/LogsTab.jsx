import { Radio, Search } from 'lucide-react'
import { useRef, useState } from 'react'
import LiveLogsTab from './LiveLogsTab.jsx'
import QueryLogsTab from './QueryLogsTab.jsx'

const MODES = [
  { id: 'live', label: 'Live Logs', icon: Radio },
  { id: 'query', label: 'Query Logs', icon: Search },
]

export default function LogsTab({ knownRoutes = [] }) {
  const [mode, setMode] = useState('live')
  const tabRefs = useRef({})

  const handleKeyDown = (e, index) => {
    let nextIndex = null
    if (e.key === 'ArrowRight') {
      nextIndex = (index + 1) % MODES.length
    } else if (e.key === 'ArrowLeft') {
      nextIndex = (index - 1 + MODES.length) % MODES.length
    } else if (e.key === 'Home') {
      nextIndex = 0
    } else if (e.key === 'End') {
      nextIndex = MODES.length - 1
    }
    if (nextIndex === null) return

    e.preventDefault()
    const nextMode = MODES[nextIndex].id
    setMode(nextMode)
    tabRefs.current[nextMode]?.focus()
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="Log view mode"
          className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white p-1 dark:border-zinc-800 dark:bg-zinc-900"
        >
          {MODES.map((item, idx) => {
            const Icon = item.icon
            const isActive = mode === item.id
            return (
              <button
                key={item.id}
                ref={(el) => {
                  tabRefs.current[item.id] = el
                }}
                id={`logs-tab-${item.id}`}
                type="button"
                role="tab"
                aria-selected={isActive}
                aria-controls={`logs-panel-${item.id}`}
                tabIndex={isActive ? 0 : -1}
                onClick={() => setMode(item.id)}
                onKeyDown={(e) => handleKeyDown(e, idx)}
                className={`tap-clean inline-flex items-center gap-1.5 rounded ps-2.5 pe-3 py-1 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 ${
                  isActive
                    ? 'bg-slate-900 text-white dark:bg-zinc-100 dark:text-zinc-950'
                    : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100'
                }`}
              >
                <Icon
                  size={13}
                  strokeWidth={isActive ? 2.2 : 1.75}
                  absoluteStrokeWidth
                  aria-hidden="true"
                />
                <span>{item.label}</span>
              </button>
            )
          })}
        </div>
      </div>

      <div
        id={`logs-panel-${mode}`}
        role="tabpanel"
        aria-labelledby={`logs-tab-${mode}`}
      >
        {mode === 'live' ? (
          <LiveLogsTab knownRoutes={knownRoutes} />
        ) : (
          <QueryLogsTab knownRoutes={knownRoutes} />
        )}
      </div>
    </div>
  )
}
