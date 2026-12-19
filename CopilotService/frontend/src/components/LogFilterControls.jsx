const SELECT_CLASS =
  'rounded-lg border border-slate-200 bg-white px-2 py-1 text-base font-medium text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 sm:text-xs dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100'

const INPUT_CLASS =
  'rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-mono text-base text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 sm:text-xs dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100'

export default function LogFilterControls({
  filters,
  onChange,
  routeOptions,
  levels,
  statusOptions,
}) {
  return (
    <>
      <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
        <span>Route</span>
        <select
          value={filters.routeFilter}
          onChange={(e) => onChange({ routeFilter: e.target.value })}
          className={SELECT_CLASS}
        >
          <option value="">All routes</option>
          {routeOptions.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
          <option value="__custom__">Custom route…</option>
        </select>
      </label>

      {filters.routeFilter === '__custom__' && (
        <input
          type="text"
          value={filters.customRoute}
          onChange={(e) => onChange({ customRoute: e.target.value })}
          placeholder="SERVICE-A"
          aria-label="Custom route filter"
          className={`w-32 ${INPUT_CLASS}`}
        />
      )}

      <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
        <span>Level</span>
        <select
          value={filters.levelFilter}
          onChange={(e) => onChange({ levelFilter: e.target.value })}
          className={SELECT_CLASS}
        >
          {levels.map((lvl) => (
            <option key={lvl} value={lvl}>
              {lvl}
            </option>
          ))}
        </select>
      </label>

      <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-zinc-400">
        <span>Status</span>
        <select
          value={filters.statusOption}
          onChange={(e) => onChange({ statusOption: e.target.value })}
          className={SELECT_CLASS}
        >
          {statusOptions.map((opt) => (
            <option key={opt} value={opt}>
              {opt === 'custom' ? 'Custom code…' : opt}
            </option>
          ))}
        </select>
      </label>

      {filters.statusOption === 'custom' && (
        <input
          type="text"
          value={filters.customStatus}
          onChange={(e) => onChange({ customStatus: e.target.value })}
          placeholder="503"
          aria-label="Custom HTTP status filter"
          className={`w-24 ${INPUT_CLASS}`}
        />
      )}
    </>
  )
}
