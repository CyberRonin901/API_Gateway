import {
  AlertOctagon,
  AlertTriangle,
  ArrowLeft,
  Bot,
  CheckCircle2,
  Clock,
  Loader2,
  RefreshCw,
  ShieldAlert,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { formatDateTime, getIncident, resolveIncident } from '../api/client.js'

const STATUS_FILTERS = ['ALL', 'OPEN', 'RESOLVED']

function SeverityBadge({ severity }) {
  const isSev1 = severity === 'SEV1'
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold ${
        isSev1
          ? 'bg-rose-500/15 text-rose-700 dark:text-rose-300'
          : 'bg-amber-500/15 text-amber-800 dark:text-amber-300'
      }`}
    >
      <ShieldAlert size={11} strokeWidth={2.2} absoluteStrokeWidth />
      {severity}
    </span>
  )
}

function StatusBadge({ status }) {
  const isOpen = status === 'OPEN'
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold ${
        isOpen
          ? 'bg-rose-600 text-white dark:bg-rose-500/20 dark:text-rose-300'
          : 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
      }`}
    >
      {isOpen ? (
        <AlertOctagon size={11} strokeWidth={2.2} absoluteStrokeWidth />
      ) : (
        <CheckCircle2 size={11} strokeWidth={2.2} absoluteStrokeWidth />
      )}
      {status}
    </span>
  )
}

function RcaPill({ rcaStatus }) {
  const styles = {
    pending: 'bg-slate-200 text-slate-700 dark:bg-zinc-800 dark:text-zinc-300',
    running: 'bg-sky-500/15 text-sky-700 dark:text-sky-300',
    done: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
    failed: 'bg-amber-500/15 text-amber-800 dark:text-amber-300',
  }

  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${
        styles[rcaStatus] || styles.pending
      }`}
    >
      {rcaStatus === 'running' && <Loader2 size={11} className="animate-spin" />}
      RCA: {rcaStatus}
    </span>
  )
}

function RcaSection({ incident }) {
  const { rca_status: status, rca_json: rca } = incident

  if (status === 'pending') {
    return (
      <div className="flex items-center gap-2.5 rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm text-slate-600 dark:border-zinc-800 dark:bg-zinc-900/60 dark:text-zinc-300">
        <Clock size={16} className="shrink-0 text-slate-400" />
        <span>Queued — waiting for evidence window before starting RCA...</span>
      </div>
    )
  }

  if (status === 'running') {
    return (
      <div className="flex items-center gap-2.5 rounded-xl border border-sky-500/30 bg-sky-500/10 p-4 text-sm text-sky-800 dark:text-sky-200">
        <Loader2 size={16} className="shrink-0 animate-spin" />
        <span>Analyzing metrics, logs, and runbooks...</span>
      </div>
    )
  }

  if (status === 'failed') {
    const errDetail = rca?.error || rca?.detail || rca?.message
    return (
      <div className="space-y-1.5 rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-sm text-amber-900 dark:text-amber-200">
        <div className="flex items-center gap-2 font-semibold">
          <AlertTriangle size={16} strokeWidth={2} absoluteStrokeWidth />
          <span>AI Root Cause Analysis failed</span>
        </div>
        <p className="text-xs text-amber-800/90 dark:text-amber-200/80">
          {errDetail ||
            'The RCA worker could not complete analysis. Inspect triggered rules below or ask Copilot directly.'}
        </p>
      </div>
    )
  }

  if (!rca || typeof rca !== 'object') {
    return (
      <div className="rounded-xl border border-slate-200 p-4 text-xs text-slate-500 dark:border-zinc-800 dark:text-zinc-400">
        RCA completed without structured details.
      </div>
    )
  }

  const evidence = Array.isArray(rca.evidence) ? rca.evidence : []
  const steps = Array.isArray(rca.recommended_steps) ? rca.recommended_steps : []

  return (
    <div className="space-y-4">
      {rca.summary && (
        <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 dark:border-zinc-800 dark:bg-zinc-950/60">
          <div className="mb-1.5 flex items-center justify-between gap-2">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
              Summary
            </h4>
            {rca.severity && <SeverityBadge severity={rca.severity} />}
          </div>
          <div className="markdown-body text-slate-800 dark:text-zinc-200">
            <ReactMarkdown>{String(rca.summary)}</ReactMarkdown>
          </div>
        </div>
      )}

      {rca.likely_cause && (
        <div>
          <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
            Likely Cause
          </h4>
          <div className="markdown-body text-slate-800 dark:text-zinc-200">
            <ReactMarkdown>{String(rca.likely_cause)}</ReactMarkdown>
          </div>
        </div>
      )}

      {evidence.length > 0 && (
        <div>
          <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
            Evidence
          </h4>
          <ul className="list-disc space-y-1.5 pl-5 text-sm text-slate-700 dark:text-zinc-300">
            {evidence.map((item, idx) => (
              <li key={idx} className="markdown-body">
                <ReactMarkdown>{typeof item === 'string' ? item : JSON.stringify(item)}</ReactMarkdown>
              </li>
            ))}
          </ul>
        </div>
      )}

      {steps.length > 0 && (
        <div>
          <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
            Recommended Steps
          </h4>
          <ol className="list-decimal space-y-1.5 pl-5 text-sm text-slate-700 dark:text-zinc-300">
            {steps.map((step, idx) => (
              <li key={idx} className="markdown-body">
                <ReactMarkdown>{typeof step === 'string' ? step : JSON.stringify(step)}</ReactMarkdown>
              </li>
            ))}
          </ol>
        </div>
      )}
    </div>
  )
}

export default function IncidentsTab({
  incidents,
  loading,
  error,
  selectedIncidentId,
  onSelectIncident,
  onRefresh,
  onAskCopilot,
  incidentSignal,
}) {
  const [statusFilter, setStatusFilter] = useState('ALL')
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [confirmResolve, setConfirmResolve] = useState(false)
  const [resolving, setResolving] = useState(false)
  const [resolveError, setResolveError] = useState('')

  const filteredIncidents = useMemo(() => {
    const list = Array.isArray(incidents) ? incidents : []
    const filtered =
      statusFilter === 'ALL' ? list : list.filter((item) => item.status === statusFilter)
    return [...filtered].sort((a, b) => new Date(b.opened_at) - new Date(a.opened_at))
  }, [incidents, statusFilter])

  const effectiveSelectedId = selectedIncidentId ?? filteredIncidents[0]?.id ?? null

  const retryDetail = useCallback(async () => {
    if (!effectiveSelectedId) return
    setDetailLoading(true)
    setDetailError('')
    try {
      const record = await getIncident(effectiveSelectedId)
      setDetail(record)
    } catch (err) {
      setDetailError(err?.message || 'Failed to load incident details')
    } finally {
      setDetailLoading(false)
    }
  }, [effectiveSelectedId])

  useEffect(() => {
    if (!effectiveSelectedId) return
    let cancelled = false
    getIncident(effectiveSelectedId)
      .then((record) => {
        if (cancelled) return
        setDetail(record)
        setDetailError('')
      })
      .catch((err) => {
        if (cancelled) return
        setDetailError(err?.message || 'Failed to load incident details')
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [effectiveSelectedId, incidentSignal])

  const handleSelectRow = (id) => {
    setConfirmResolve(false)
    setResolveError('')
    setDetailError('')
    onSelectIncident(id)
  }

  const activeIncident = useMemo(() => {
    if (!effectiveSelectedId) return null
    if (detail && detail.id === effectiveSelectedId) return detail
    return filteredIncidents.find((i) => i.id === effectiveSelectedId) || null
  }, [detail, filteredIncidents, effectiveSelectedId])

  const handleResolve = async () => {
    if (!activeIncident || resolving) return
    setResolving(true)
    setResolveError('')
    try {
      const updated = await resolveIncident(activeIncident.id)
      setDetail(updated)
      setConfirmResolve(false)
      onRefresh()
    } catch (err) {
      setResolveError(err?.message || 'Failed to resolve incident')
    } finally {
      setResolving(false)
    }
  }

  const handleAskCopilot = () => {
    if (!activeIncident) return
    const rules = (activeIncident.triggered_rules || []).map((r) => r.rule).join(', ')
    const prompt = rules
      ? `Investigate incident #${activeIncident.id} on route ${activeIncident.route} (${activeIncident.severity}, rules: ${rules}). What caused it and what should I do?`
      : `Investigate incident #${activeIncident.id} on route ${activeIncident.route} (${activeIncident.severity}). What caused it and what should I do?`
    onAskCopilot(prompt)
  }

  const showDetailOnMobile = Boolean(selectedIncidentId && activeIncident)

  return (
    <div className="grid grid-cols-1 gap-4 md:grid-cols-12">
      <section
        className={`surface-card flex flex-col rounded-xl bg-white md:col-span-5 lg:col-span-4 dark:bg-zinc-900 ${
          showDetailOnMobile ? 'hidden md:flex' : 'flex'
        }`}
      >
        <div className="flex items-center justify-between gap-2 border-b border-slate-200 px-3.5 py-3 dark:border-zinc-800">
          <div
            role="group"
            aria-label="Filter incidents by status"
            className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5 dark:border-zinc-800 dark:bg-zinc-950"
          >
            {STATUS_FILTERS.map((status) => {
              const active = statusFilter === status
              return (
                <button
                  key={status}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setStatusFilter(status)}
                  className={`tap-clean rounded-md px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 ${
                    active
                      ? 'bg-slate-900 text-white dark:bg-zinc-100 dark:text-zinc-950'
                      : 'text-slate-600 hover:text-slate-900 dark:text-zinc-400 dark:hover:text-zinc-100'
                  }`}
                >
                  {status === 'ALL' ? 'All' : status}
                </button>
              )
            })}
          </div>

          <button
            type="button"
            onClick={onRefresh}
            aria-label="Refresh incidents"
            className="tap-clean inline-flex h-7 w-7 items-center justify-center rounded-lg border border-slate-200 text-slate-600 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-800"
          >
            <RefreshCw size={13} strokeWidth={2} className={loading ? 'animate-spin' : ''} />
          </button>
        </div>

        <div className="max-h-[70vh] flex-1 divide-y divide-slate-100 overflow-y-auto overscroll-contain dark:divide-zinc-800/80">
          {error ? (
            <div className="space-y-2 p-4 text-xs text-rose-600 dark:text-rose-400">
              <p>Failed to load incidents: {error.message}</p>
              <button
                type="button"
                onClick={onRefresh}
                className="rounded-md border border-rose-500/40 px-2.5 py-1 font-medium"
              >
                Retry
              </button>
            </div>
          ) : loading && filteredIncidents.length === 0 ? (
            <div className="flex items-center justify-center gap-2 py-12 text-xs text-slate-500 dark:text-zinc-400">
              <Loader2 size={14} className="animate-spin" />
              Loading incidents...
            </div>
          ) : filteredIncidents.length === 0 ? (
            <div className="px-4 py-12 text-center text-xs text-slate-500 dark:text-zinc-400">
              No incidents match this filter.
            </div>
          ) : (
            filteredIncidents.map((inc) => {
              const selected = inc.id === effectiveSelectedId
              const ruleCount = inc.triggered_rules?.length ?? 0

              return (
                <button
                  key={inc.id}
                  type="button"
                  onClick={() => handleSelectRow(inc.id)}
                  className={`tap-clean flex w-full flex-col gap-2 px-3.5 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sky-500 ${
                    selected
                      ? 'bg-sky-50/90 dark:bg-sky-500/10'
                      : 'hover:bg-slate-50 dark:hover:bg-zinc-800/50'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-sm font-semibold text-slate-900 dark:text-zinc-100">
                      #{inc.id} · {inc.route}
                    </span>
                    <SeverityBadge severity={inc.severity} />
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    <StatusBadge status={inc.status} />
                    <RcaPill rcaStatus={inc.rca_status} />
                    <span className="ms-auto text-[11px] text-slate-500 tabular-nums dark:text-zinc-400">
                      {ruleCount} rule{ruleCount === 1 ? '' : 's'}
                    </span>
                  </div>

                  <p className="text-[11px] text-slate-500 tabular-nums dark:text-zinc-400">
                    Opened {formatDateTime(inc.opened_at)}
                  </p>
                </button>
              )
            })
          )}
        </div>
      </section>

      <section
        className={`surface-card rounded-xl bg-white p-4 sm:p-5 md:col-span-7 lg:col-span-8 dark:bg-zinc-900 ${
          showDetailOnMobile ? 'block' : 'hidden md:block'
        }`}
      >
        {!activeIncident ? (
          <div className="flex min-h-[320px] flex-col items-center justify-center gap-2 text-center text-sm text-slate-500 dark:text-zinc-400">
            <AlertOctagon size={24} className="text-slate-400 dark:text-zinc-600" />
            <p>Select an incident to inspect triggered rules and AI RCA.</p>
          </div>
        ) : (
          <div className="space-y-5">
            <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-200 pb-4 dark:border-zinc-800">
              <div className="min-w-0 space-y-1.5">
                <button
                  type="button"
                  onClick={() => handleSelectRow(null)}
                  className="mb-1 inline-flex items-center gap-1 text-xs font-medium text-sky-600 md:hidden dark:text-sky-400"
                >
                  <ArrowLeft size={14} />
                  Back to incidents
                </button>
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="font-mono text-lg font-semibold text-slate-900 dark:text-zinc-100">
                    Incident #{activeIncident.id} · {activeIncident.route}
                  </h2>
                  <SeverityBadge severity={activeIncident.severity} />
                  <StatusBadge status={activeIncident.status} />
                  <RcaPill rcaStatus={activeIncident.rca_status} />
                </div>

                <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-500 tabular-nums dark:text-zinc-400">
                  <span>Opened: {formatDateTime(activeIncident.opened_at)}</span>
                  {activeIncident.resolved_at && (
                    <span>Resolved: {formatDateTime(activeIncident.resolved_at)}</span>
                  )}
                  {(activeIncident.window_start || activeIncident.window_end) && (
                    <span>
                      Evidence window: {formatDateTime(activeIncident.window_start)} →{' '}
                      {formatDateTime(activeIncident.window_end)}
                    </span>
                  )}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={handleAskCopilot}
                  className="tap-clean inline-flex items-center gap-1.5 rounded-lg border border-sky-500/30 bg-sky-500/10 ps-2.5 pe-3 py-1.5 text-xs font-semibold text-sky-700 hover:bg-sky-500/20 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:text-sky-300"
                >
                  <Bot size={14} strokeWidth={2} absoluteStrokeWidth />
                  Ask Copilot
                </button>

                {activeIncident.status === 'OPEN' &&
                  (confirmResolve ? (
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        disabled={resolving}
                        onClick={handleResolve}
                        className="tap-clean inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-emerald-500"
                      >
                        {resolving && <Loader2 size={13} className="animate-spin" />}
                        Confirm Resolve
                      </button>
                      <button
                        type="button"
                        disabled={resolving}
                        onClick={() => setConfirmResolve(false)}
                        className="tap-clean rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-100 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800"
                      >
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setConfirmResolve(true)}
                      className="tap-clean inline-flex items-center gap-1.5 rounded-lg bg-slate-900 ps-2.5 pe-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
                    >
                      <CheckCircle2 size={14} strokeWidth={2} absoluteStrokeWidth />
                      Resolve
                    </button>
                  ))}
              </div>
            </div>

            {resolveError && (
              <div
                role="alert"
                className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-700 dark:text-rose-300"
              >
                {resolveError}
              </div>
            )}

            {detailError && (
              <div
                role="alert"
                className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200"
              >
                <span>Could not refresh incident record: {detailError}</span>
                <button
                  type="button"
                  onClick={retryDetail}
                  className="font-semibold underline"
                >
                  Retry
                </button>
              </div>
            )}

            <div>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                  Triggered Rules
                </h3>
                {detailLoading && (
                  <span className="inline-flex items-center gap-1 text-xs text-slate-400">
                    <Loader2 size={12} className="animate-spin" />
                    Syncing...
                  </span>
                )}
              </div>

              {!activeIncident.triggered_rules?.length ? (
                <p className="text-xs text-slate-500 dark:text-zinc-400">
                  No triggered rules recorded.
                </p>
              ) : (
                <div className="overflow-x-auto rounded-lg border border-slate-200 dark:border-zinc-800">
                  <table className="w-full text-left text-xs">
                    <thead className="bg-slate-50 text-slate-500 dark:bg-zinc-950 dark:text-zinc-400">
                      <tr>
                        <th className="px-3 py-2 font-medium">Rule</th>
                        <th className="px-3 py-2 font-medium">Observed</th>
                        <th className="px-3 py-2 font-medium">Threshold</th>
                        <th className="px-3 py-2 font-medium">Detail</th>
                        <th className="px-3 py-2 font-medium">Triggered At</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-200 dark:divide-zinc-800">
                      {activeIncident.triggered_rules.map((rule, idx) => (
                        <tr key={`${rule.rule}-${idx}`}>
                          <td className="px-3 py-2 font-mono font-medium text-slate-900 dark:text-zinc-100">
                            {rule.rule}
                          </td>
                          <td className="px-3 py-2 font-mono text-rose-600 tabular-nums dark:text-rose-400">
                            {rule.observed ?? '—'}
                          </td>
                          <td className="px-3 py-2 font-mono text-slate-600 tabular-nums dark:text-zinc-300">
                            {rule.threshold ?? '—'}
                          </td>
                          <td className="px-3 py-2 text-slate-600 dark:text-zinc-400">
                            {rule.detail || '—'}
                          </td>
                          <td className="px-3 py-2 whitespace-nowrap text-slate-500 tabular-nums dark:text-zinc-400">
                            {formatDateTime(rule.triggered_at)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                AI Root Cause Analysis
              </h3>
              <RcaSection incident={activeIncident} />
            </div>
          </div>
        )}
      </section>
    </div>
  )
}
