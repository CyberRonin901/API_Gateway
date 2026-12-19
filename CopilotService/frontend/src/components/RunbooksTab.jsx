import {
  ArrowLeft,
  BookOpen,
  CheckCircle2,
  FileText,
  Loader2,
  RefreshCw,
  Search,
  X,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { getRunbooks, ingestRunbooks } from '../api/client.js'
import { usePolling } from '../hooks/usePolling.js'

export default function RunbooksTab() {
  const { data, error, loading, refresh: reloadRunbooks } = usePolling(getRunbooks, 0)
  const [search, setSearch] = useState('')
  const [selectedSource, setSelectedSource] = useState(null)
  const [mobileDetailOpen, setMobileDetailOpen] = useState(false)
  const [ingesting, setIngesting] = useState(false)
  const [ingestBanner, setIngestBanner] = useState(null)
  const [ingestError, setIngestError] = useState('')

  const grouped = useMemo(() => {
    const chunks = Array.isArray(data) ? data : []
    const query = search.trim().toLowerCase()
    const map = new Map()

    for (const chunk of chunks) {
      if (query) {
        const match =
          chunk.source.toLowerCase().includes(query) ||
          chunk.heading.toLowerCase().includes(query) ||
          chunk.content.toLowerCase().includes(query)
        if (!match) continue
      }
      if (!map.has(chunk.source)) map.set(chunk.source, [])
      map.get(chunk.source).push(chunk)
    }

    return Array.from(map.entries())
      .map(([source, items]) => ({
        source,
        sections: [...items].sort((a, b) => a.id - b.id),
      }))
      .sort((a, b) => a.source.localeCompare(b.source))
  }, [data, search])

  const activeDoc = grouped.find((g) => g.source === selectedSource) || grouped[0] || null

  const handleIngest = async () => {
    if (ingesting) return
    setIngesting(true)
    setIngestError('')
    setIngestBanner(null)
    try {
      const result = await ingestRunbooks()
      setIngestBanner(result)
      await reloadRunbooks()
    } catch (err) {
      setIngestError(err?.message || 'Runbook re-ingestion failed')
    } finally {
      setIngesting(false)
    }
  }

  return (
    <div className="space-y-4">
      {ingestBanner && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-800 dark:text-emerald-200"
        >
          <div className="flex items-center gap-2">
            <CheckCircle2 size={15} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
            <span>
              Ingested{' '}
              <strong className="tabular-nums">{ingestBanner.files_processed}</strong> file(s),{' '}
              stored <strong className="tabular-nums">{ingestBanner.chunks_stored}</strong> chunk(s)
              {ingestBanner.sources?.length > 0 ? `: ${ingestBanner.sources.join(', ')}` : ''}
            </span>
          </div>
          <button
            type="button"
            onClick={() => setIngestBanner(null)}
            aria-label="Dismiss ingest summary"
            className="rounded p-1 hover:bg-emerald-500/15 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-emerald-500"
          >
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      )}

      {ingestError && (
        <div
          role="alert"
          className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-700 dark:text-rose-300"
        >
          {ingestError}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-12">
        <aside
          className={`surface-card flex flex-col rounded-xl bg-white md:col-span-4 lg:col-span-3 dark:bg-zinc-900 ${
            mobileDetailOpen && activeDoc ? 'hidden md:flex' : 'flex'
          }`}
        >
          <div className="space-y-2.5 border-b border-slate-200 p-3 dark:border-zinc-800">
            <div className="relative">
              <Search
                size={14}
                aria-hidden="true"
                className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-slate-400"
              />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search runbooks..."
                aria-label="Search runbooks"
                className="w-full rounded-lg border border-slate-200 bg-slate-50 py-1.5 pr-7 pl-8 text-xs text-slate-900 placeholder:text-slate-400 focus:bg-white focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100 dark:placeholder:text-zinc-500"
              />
              {search && (
                <button
                  type="button"
                  onClick={() => setSearch('')}
                  aria-label="Clear search"
                  className="absolute top-1/2 right-2 -translate-y-1/2 rounded text-slate-400 hover:text-slate-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:hover:text-zinc-200"
                >
                  <X size={13} aria-hidden="true" />
                </button>
              )}
            </div>

            <button
              type="button"
              disabled={ingesting}
              onClick={handleIngest}
              className="tap-clean flex w-full items-center justify-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-slate-800 disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              {ingesting ? (
                <Loader2 size={13} aria-hidden="true" className="animate-spin" />
              ) : (
                <RefreshCw size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
              )}
              {ingesting ? 'Re-ingesting...' : 'Re-ingest Runbooks'}
            </button>
          </div>

          <div className="max-h-[64vh] flex-1 divide-y divide-slate-100 overflow-y-auto overscroll-contain dark:divide-zinc-800/80">
            {error ? (
              <div className="space-y-2 p-4 text-xs text-rose-600 dark:text-rose-400">
                <p>{error.message || 'Failed to load runbooks'}</p>
                <button
                  type="button"
                  onClick={reloadRunbooks}
                  className="tap-clean rounded border border-rose-500/40 px-2.5 py-1 font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-500"
                >
                  Retry
                </button>
              </div>
            ) : loading ? (
              <div className="flex items-center justify-center gap-2 py-10 text-xs text-slate-500 dark:text-zinc-400">
                <Loader2 size={14} aria-hidden="true" className="animate-spin" />
                Loading runbooks...
              </div>
            ) : grouped.length === 0 ? (
              <div className="px-4 py-10 text-center text-xs text-slate-500 dark:text-zinc-400">
                {search ? 'No matching runbook sections.' : 'No runbooks indexed yet.'}
              </div>
            ) : (
              grouped.map((doc) => {
                const active = activeDoc?.source === doc.source
                return (
                  <button
                    key={doc.source}
                    type="button"
                    onClick={() => {
                      setSelectedSource(doc.source)
                      setMobileDetailOpen(true)
                    }}
                    className={`tap-clean flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sky-500 ${
                      active
                        ? 'bg-sky-50/90 font-semibold text-sky-900 dark:bg-sky-500/10 dark:text-sky-200'
                        : 'text-slate-700 hover:bg-slate-50 dark:text-zinc-300 dark:hover:bg-zinc-800/50'
                    }`}
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      <FileText size={14} aria-hidden="true" className="shrink-0 text-slate-400" />
                      <span className="truncate font-mono">{doc.source}</span>
                    </span>
                    <span className="shrink-0 rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600 tabular-nums dark:bg-zinc-800 dark:text-zinc-400">
                      {doc.sections.length}
                    </span>
                  </button>
                )
              })
            )}
          </div>
        </aside>

        <section
          className={`surface-card rounded-xl bg-white p-4 sm:p-5 md:col-span-8 lg:col-span-9 dark:bg-zinc-900 ${
            mobileDetailOpen && activeDoc ? 'block' : 'hidden md:block'
          }`}
        >
          {!activeDoc ? (
            <div className="flex min-h-[320px] flex-col items-center justify-center gap-2 text-center text-sm text-slate-500 dark:text-zinc-400">
              <BookOpen size={24} aria-hidden="true" className="text-slate-400 dark:text-zinc-600" />
              <p>Select a runbook from the sidebar to inspect its indexed sections.</p>
            </div>
          ) : (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-3 dark:border-zinc-800">
                <div>
                  <button
                    type="button"
                    onClick={() => setMobileDetailOpen(false)}
                    className="mb-1 inline-flex items-center gap-1 rounded text-xs font-medium text-sky-600 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 md:hidden dark:text-sky-400"
                  >
                    <ArrowLeft size={14} aria-hidden="true" />
                    All runbooks
                  </button>
                  <h2 className="font-mono text-base font-semibold text-slate-900 dark:text-zinc-100">
                    {activeDoc.source}
                  </h2>
                </div>
                <span className="text-xs text-slate-500 tabular-nums dark:text-zinc-400">
                  {activeDoc.sections.length} section{activeDoc.sections.length === 1 ? '' : 's'}
                </span>
              </div>

              <div
                tabIndex={0}
                role="region"
                aria-label={`${activeDoc.source} sections`}
                className="max-h-[64vh] space-y-4 overflow-y-auto overscroll-contain rounded-lg pr-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500"
              >
                {activeDoc.sections.map((section) => (
                  <article
                    key={section.id}
                    className="rounded-xl border border-slate-200/80 bg-slate-50/50 p-4 dark:border-zinc-800 dark:bg-zinc-950/50"
                  >
                    <h3 className="mb-2 text-sm font-semibold text-slate-900 dark:text-zinc-100">
                      {section.heading || 'Section'}
                    </h3>
                    <div className="markdown-body text-slate-700 dark:text-zinc-300">
                      <ReactMarkdown>{section.content}</ReactMarkdown>
                    </div>
                  </article>
                ))}
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
