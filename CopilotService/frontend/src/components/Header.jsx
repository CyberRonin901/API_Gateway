import {
  Activity,
  AlertOctagon,
  BookOpen,
  MessageSquare,
  Moon,
  ScrollText,
  ShieldAlert,
  Sun,
} from 'lucide-react'

const TABS = [
  { id: 'overview', label: 'Overview', icon: Activity },
  { id: 'incidents', label: 'Incidents', icon: AlertOctagon },
  { id: 'logs', label: 'Logs', icon: ScrollText },
  { id: 'runbooks', label: 'Runbooks', icon: BookOpen },
]

export default function Header({
  activeTab,
  onTabChange,
  openIncidentCount,
  isDark,
  onToggleTheme,
  chatOpen,
  onToggleChat,
  eventsConnected,
}) {
  return (
    <header className="sticky top-0 z-30 border-b border-slate-200/80 bg-white/90 backdrop-blur dark:border-zinc-800/80 dark:bg-zinc-950/90">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-2 px-4 py-2 sm:h-14 sm:flex-nowrap sm:py-0 sm:px-6">
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-sky-500/10 text-sky-600 ring-1 ring-sky-500/20 dark:bg-sky-500/15 dark:text-sky-400">
            <ShieldAlert size={17} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
          </div>
          <div className="flex min-w-0 items-center gap-2">
            <span className="truncate text-sm font-semibold tracking-tight text-slate-900 dark:text-zinc-100">
              API Gateway Ops Copilot
            </span>
            <span
              className="hidden items-center gap-1 rounded-full border border-slate-200 px-2 py-0.5 text-[11px] font-medium text-slate-600 sm:inline-flex dark:border-zinc-800 dark:text-zinc-400"
              title={eventsConnected ? 'SSE /api/events connected' : 'SSE /api/events disconnected'}
            >
              <span
                aria-hidden="true"
                className={`h-1.5 w-1.5 rounded-full ${
                  eventsConnected ? 'bg-emerald-500' : 'bg-amber-500'
                }`}
              />
              {eventsConnected ? 'Live' : 'Connecting'}
            </span>
          </div>
        </div>

        <nav
          aria-label="Dashboard sections"
          className="order-3 flex w-full items-center gap-1 overflow-x-auto pb-1 sm:order-2 sm:w-auto sm:pb-0"
        >
          {TABS.map((tab) => {
            const Icon = tab.icon
            const isActive = activeTab === tab.id
            const showBadge = tab.id === 'incidents' && openIncidentCount > 0

            return (
              <button
                key={tab.id}
                type="button"
                aria-current={isActive ? 'page' : undefined}
                onClick={() => onTabChange(tab.id)}
                className={`tap-clean inline-flex shrink-0 items-center gap-1.5 rounded-lg ps-2.5 pe-3 py-1.5 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 ${
                  isActive
                    ? 'bg-slate-900 text-white dark:bg-zinc-100 dark:text-zinc-950'
                    : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-zinc-400 dark:hover:bg-zinc-900 dark:hover:text-zinc-100'
                }`}
              >
                <Icon
                  size={15}
                  strokeWidth={isActive ? 2.2 : 1.75}
                  absoluteStrokeWidth
                  aria-hidden="true"
                />
                <span>{tab.label}</span>
                {showBadge && (
                  <span
                    className={`ms-0.5 inline-flex min-w-5 items-center justify-center rounded-full px-1.5 py-0.5 text-[11px] font-semibold leading-none tabular-nums ${
                      isActive
                        ? 'bg-rose-500 text-white'
                        : 'bg-rose-500/15 text-rose-600 dark:bg-rose-500/20 dark:text-rose-400'
                    }`}
                  >
                    {openIncidentCount}
                  </span>
                )}
              </button>
            )
          })}
        </nav>

        <div className="order-2 flex items-center gap-2 sm:order-3">
          <button
            type="button"
            onClick={onToggleTheme}
            aria-label={isDark ? 'Switch to light mode' : 'Switch to dark mode'}
            title={isDark ? 'Switch to light mode' : 'Switch to dark mode'}
            className="tap-clean inline-flex h-8 w-8 items-center justify-center rounded-lg border border-slate-200 bg-white text-slate-600 transition-colors hover:bg-slate-100 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
          >
            {isDark ? (
              <Sun size={16} strokeWidth={1.75} absoluteStrokeWidth aria-hidden="true" />
            ) : (
              <Moon size={16} strokeWidth={1.75} absoluteStrokeWidth aria-hidden="true" />
            )}
          </button>

          <button
            type="button"
            onClick={onToggleChat}
            aria-expanded={chatOpen}
            className={`tap-clean inline-flex h-8 items-center gap-1.5 rounded-lg ps-2.5 pe-3 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 ${
              chatOpen
                ? 'bg-sky-600 text-white hover:bg-sky-500 dark:bg-sky-500 dark:text-zinc-950'
                : 'border border-slate-200 bg-white text-slate-700 hover:bg-slate-100 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800'
            }`}
          >
            <MessageSquare size={15} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
            <span className="hidden sm:inline">Copilot Chat</span>
            <span className="sm:hidden">Chat</span>
          </button>
        </div>
      </div>
    </header>
  )
}
