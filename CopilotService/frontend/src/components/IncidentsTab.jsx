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
  X,
} from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { getIncident, resolveIncident, retryIncidentRca } from '../api/client.js'
import { formatDateTime } from '../utils/format.js'

const STATUS_FILTERS = ['ALL', 'OPEN', 'RESOLVED']
const RULE_PLURAL_RULES = new Intl.PluralRules('en')

function formatRuleCount(count) {
  return RULE_PLURAL_RULES.select(count) === 'one' ? `${count} rule` : `${count} rules`
}

function isRcaBusy(rcaStatus) {
  return rcaStatus === 'pending' || rcaStatus === 'running'
}

function formatRetryError(err) {
  if (err?.status === 409) {
    return 'RCA is already queued or running. Wait for it to finish, then try again.'
  }
  const detail = err?.message?.trim().replace(/\.$/, '')
  return detail
    ? `Unable to retry RCA (${detail}). Try again in a moment.`
    : 'Unable to retry RCA. Check your connection and try again.'
}

const RCA_PILL_STYLES = {
  pending: 'bg-slate-200 text-slate-700 dark:bg-zinc-800 dark:text-zinc-300',
  running: 'bg-sky-500/15 text-sky-700 dark:text-sky-300',
  done: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
  failed: 'bg-amber-500/15 text-amber-800 dark:text-amber-300',
}

function SeverityBadge({ severity }) {
  const isSev1 = severity === 'SEV1'
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold ${
        isSev1
          ? 'bg-rose-500/15 text-rose-700 dark:text-rose-300'
          : 'bg-amber-500/15 text-amber-800 dark:text-amber-300'
      }`}
    >
      <ShieldAlert size={11} strokeWidth={2.2} absoluteStrokeWidth aria-hidden="true" />
      {severity}
    </span>
  )
}

function StatusBadge({ status }) {
  const isOpen = status === 'OPEN'
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold ${
        isOpen
          ? 'bg-rose-600 text-white dark:bg-rose-500/20 dark:text-rose-300'
          : 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
      }`}
    >
      {isOpen ? (
        <AlertOctagon size={11} strokeWidth={2.2} absoluteStrokeWidth aria-hidden="true" />
      ) : (
        <CheckCircle2 size={11} strokeWidth={2.2} absoluteStrokeWidth aria-hidden="true" />
      )}
      {status}
    </span>
  )
}

function RcaPill({ rcaStatus }) {
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium ${
        RCA_PILL_STYLES[rcaStatus] || RCA_PILL_STYLES.pending
      }`}
    >
      {rcaStatus === 'running' && (
        <Loader2 size={11} aria-hidden="true" className="shrink-0 animate-spin" />
      )}
      RCA: {rcaStatus}
    </span>
  )
}

function RcaList({ title, items, ordered = false }) {
  if (!Array.isArray(items) || items.length === 0) return null
  const ListTag = ordered ? 'ol' : 'ul'
  const listStyle = ordered ? 'list-decimal' : 'list-disc'

  return (
    <div>
      <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
        {title}
      </h4>
      <ListTag className={`${listStyle} space-y-1.5 pl-5 text-sm text-slate-700 dark:text-zinc-300`}>
        {items.map((item, idx) => (
          <li key={idx} className="markdown-body">
            <ReactMarkdown>{typeof item === 'string' ? item : JSON.stringify(item)}</ReactMarkdown>
          </li>
        ))}
      </ListTag>
    </div>
  )
}

function RcaSection({ incident }) {
  const { rca_status: status, rca_json: rca } = incident

  if (status === 'pending') {
    return (
      <div className="flex items-center gap-2.5 rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm text-slate-600 dark:border-zinc-800 dark:bg-zinc-900/60 dark:text-zinc-300">
        <Clock size={16} aria-hidden="true" className="shrink-0 text-slate-400" />
        <span>Queued — waiting for evidence window before starting RCA...</span>
      </div>
    )
  }

  if (status === 'running') {
    return (
      <div className="flex items-center gap-2.5 rounded-xl border border-sky-500/30 bg-sky-500/10 p-4 text-sm text-sky-800 dark:text-sky-200">
        <Loader2 size={16} aria-hidden="true" className="shrink-0 animate-spin" />
        <span>Analyzing metrics, logs, and runbooks...</span>
      </div>
    )
  }

  if (status === 'failed') {
    const errDetail = rca?.error || rca?.detail || rca?.message
    return (
      <div className="space-y-1.5 rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-sm text-amber-900 dark:text-amber-200">
        <div className="flex items-center gap-2 font-semibold">
          <AlertTriangle size={16} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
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

      <RcaList title="Evidence" items={rca.evidence} />
      <RcaList title="Recommended Steps" items={rca.recommended_steps} ordered />
    </div>
  )
}

function IncidentDetailPanel({
  incidentId,
  fallbackIncident,
  incidentSignal,
  onBack,
  onRefresh,
  onAskCopilot,
}) {
  const [detail, setDetail] = useState(null)
  const [detailError, setDetailError] = useState('')
  const [detailReloadTick, setDetailReloadTick] = useState(0)
  const [loadedKey, setLoadedKey] = useState('')
  const [confirmResolve, setConfirmResolve] = useState(false)
  const [resolving, setResolving] = useState(false)
  const [resolveError, setResolveError] = useState('')

  const fetchKey = `${incidentId}:${incidentSignal}:${detailReloadTick}`
  const detailLoading = loadedKey !== fetchKey

  useEffect(() => {
    let cancelled = false
    getIncident(incidentId)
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
        if (!cancelled) setLoadedKey(fetchKey)
      })
    return () => {
      cancelled = true
    }
  }, [incidentId, fetchKey])

  const activeIncident = detail?.id === incidentId ? detail : fallbackIncident

  if (!activeIncident) {
    return (
      <div className="flex min-h-[320px] items-center justify-center gap-2 text-sm text-slate-500 dark:text-zinc-400">
        {detailError ? (
          <span>{detailError}</span>
        ) : (
          <>
            <Loader2 size={16} aria-hidden="true" className="animate-spin" />
            <span>Loading incident #{incidentId}...</span>
          </>
        )}
      </div>
    )
  }

  const handleResolve = async () => {
    if (resolving) return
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
    const rules = (activeIncident.triggered_rules || []).map((r) => r.rule).join(', ')
    const ruleClause = rules ? `, rules: ${rules}` : ''
    onAskCopilot(
      `Investigate incident #${activeIncident.id} on route ${activeIncident.route} (${activeIncident.severity}${ruleClause}). What caused it and what should I do?`,
    )
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-200 pb-4 dark:border-zinc-800">
        <div className="min-w-0 space-y-1.5">
          <button
            type="button"
            onClick={onBack}
            className="mb-1 inline-flex items-center gap-1 rounded text-xs font-medium text-sky-600 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 md:hidden dark:text-sky-400"
          >
            <ArrowLeft size={14} aria-hidden="true" />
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
            <Bot size={14} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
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
                  {resolving && <Loader2 size={13} aria-hidden="true" className="animate-spin" />}
                  Confirm Resolve
                </button>
                <button
                  type="button"
                  disabled={resolving}
                  onClick={() => setConfirmResolve(false)}
                  className="tap-clean rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800"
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
                <CheckCircle2 size={14} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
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
            onClick={() => setDetailReloadTick((n) => n + 1)}
            className="rounded font-semibold underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-500"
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
              <Loader2 size={12} aria-hidden="true" className="animate-spin" />
              Syncing...
            </span>
          )}
        </div>

        {!activeIncident.triggered_rules?.length ? (
          <p className="text-xs text-slate-500 dark:text-zinc-400">No triggered rules recorded.</p>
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
  const [retryingIds, setRetryingIds] = useState(() => new Set())
  const [retryErrors, setRetryErrors] = useState({})
  const [retrySignal, setRetrySignal] = useState(0)
  const [statusAnnouncement, setStatusAnnouncement] = useState('')

  const filteredIncidents = useMemo(() => {
    const filtered =
      statusFilter === 'ALL' ? incidents : incidents.filter((item) => item.status === statusFilter)
    return [...filtered].sort((a, b) => new Date(b.opened_at) - new Date(a.opened_at))
  }, [incidents, statusFilter])

  const effectiveSelectedId = selectedIncidentId ?? filteredIncidents[0]?.id ?? null
  const selectedIncident =
    filteredIncidents.find((i) => i.id === effectiveSelectedId) ||
    incidents.find((i) => i.id === effectiveSelectedId) ||
    null

  const showDetailOnMobile = Boolean(selectedIncidentId)

  const clearRetryError = (incidentId) => {
    setRetryErrors((prev) => {
      if (!(incidentId in prev)) return prev
      const next = { ...prev }
      delete next[incidentId]
      return next
    })
  }

  const handleRetryRca = async (incident) => {
    const id = incident.id
    if (retryingIds.has(id) || isRcaBusy(incident.rca_status)) return

    setRetryingIds((prev) => new Set(prev).add(id))
    clearRetryError(id)
    setStatusAnnouncement('')

    try {
      await retryIncidentRca(id)
      setStatusAnnouncement(`RCA retry queued for incident #${id}.`)
      setRetrySignal((n) => n + 1)
      await onRefresh()
    } catch (err) {
      setRetryErrors((prev) => ({ ...prev, [id]: formatRetryError(err) }))
      if (err?.status === 409) {
        setRetrySignal((n) => n + 1)
        await onRefresh()
      }
    } finally {
      setRetryingIds((prev) => {
        const next = new Set(prev)
        next.delete(id)
        return next
      })
    }
  }

  return (
    <>
      <p role="status" className="sr-only">
        {statusAnnouncement}
      </p>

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
                    className={`tap-clean rounded-md px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-600 dark:focus-visible:outline-sky-400 ${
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
              className="tap-clean inline-flex h-7 w-7 items-center justify-center rounded-lg border border-slate-200 text-slate-600 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-600 dark:border-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:focus-visible:outline-sky-400"
            >
              <RefreshCw
                size={13}
                strokeWidth={2}
                absoluteStrokeWidth
                aria-hidden="true"
                className={loading ? 'animate-spin' : ''}
              />
            </button>
          </div>

          <div className="max-h-[70vh] flex-1 overflow-y-auto overscroll-contain">
            {error ? (
              <div className="space-y-2 p-4 text-xs text-rose-600 dark:text-rose-400">
                <p>Failed to load incidents: {error.message}</p>
                <button
                  type="button"
                  onClick={onRefresh}
                  className="tap-clean rounded-md border border-rose-500/40 px-2.5 py-1 font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-500"
                >
                  Retry
                </button>
              </div>
            ) : loading && filteredIncidents.length === 0 ? (
              <div className="flex items-center justify-center gap-2 py-12 text-xs text-slate-500 dark:text-zinc-400">
                <Loader2 size={14} aria-hidden="true" className="animate-spin" />
                Loading incidents...
              </div>
            ) : filteredIncidents.length === 0 ? (
              <div className="px-4 py-12 text-center text-xs text-slate-500 dark:text-zinc-400">
                No incidents match this filter.
              </div>
            ) : (
              <ul
                aria-label="Incidents"
                className="divide-y divide-slate-100 dark:divide-zinc-800/80"
              >
                {filteredIncidents.map((inc) => {
                  const selected = inc.id === effectiveSelectedId
                  const ruleCount = inc.triggered_rules?.length ?? 0
                  const retrying = retryingIds.has(inc.id)
                  const retryDisabled = retrying || isRcaBusy(inc.rca_status)
                  const rowRetryError = retryErrors[inc.id]

                  return (
                    <li
                      key={inc.id}
                      className={`flex flex-col gap-2 border-s-2 px-3.5 py-3 transition-colors duration-150 ease-out ${
                        selected
                          ? 'border-s-sky-600 bg-sky-50/90 dark:border-s-sky-400 dark:bg-sky-500/10'
                          : 'border-s-transparent hover:bg-slate-50 dark:hover:bg-zinc-800/50'
                      }`}
                    >
                      <button
                        type="button"
                        aria-current={selected ? 'true' : undefined}
                        onClick={() => onSelectIncident(inc.id)}
                        className="tap-clean flex w-full min-w-0 flex-col gap-2 rounded-md text-start focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-600 dark:focus-visible:outline-sky-400"
                      >
                        <div className="flex w-full min-w-0 items-center justify-between gap-2">
                          <span className="min-w-0 truncate font-mono text-sm font-semibold text-slate-900 dark:text-zinc-100">
                            #{inc.id} · {inc.route}
                          </span>
                          <SeverityBadge severity={inc.severity} />
                        </div>

                        <div className="flex w-full flex-wrap items-center gap-1.5">
                          <StatusBadge status={inc.status} />
                          <RcaPill rcaStatus={inc.rca_status} />
                          <span className="ms-auto text-[11px] text-slate-500 tabular-nums dark:text-zinc-400">
                            {formatRuleCount(ruleCount)}
                          </span>
                        </div>
                      </button>

                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-[11px] text-slate-500 tabular-nums dark:text-zinc-400">
                          Opened {formatDateTime(inc.opened_at)}
                        </span>

                        <button
                          type="button"
                          disabled={retryDisabled}
                          onClick={() => handleRetryRca(inc)}
                          aria-label={
                            retrying
                              ? `Retrying RCA for incident #${inc.id}`
                              : `Retry RCA for incident #${inc.id}`
                          }
                          className="tap-clean inline-flex min-h-7 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-slate-500 bg-white ps-2 pe-2.5 py-1 text-xs font-medium text-slate-700 transition-colors duration-150 ease-out hover:bg-slate-100 hover:text-slate-900 disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-600 dark:border-zinc-500 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800 dark:hover:text-zinc-100 dark:focus-visible:outline-sky-400"
                        >
                          {retrying ? (
                            <Loader2
                              size={13}
                              strokeWidth={2}
                              absoluteStrokeWidth
                              aria-hidden="true"
                              className="shrink-0 animate-spin"
                            />
                          ) : (
                            <RefreshCw
                              size={13}
                              strokeWidth={2}
                              absoluteStrokeWidth
                              aria-hidden="true"
                              className="shrink-0"
                            />
                          )}
                          {retrying ? 'Retrying RCA' : 'Retry RCA'}
                        </button>
                      </div>

                      {rowRetryError && (
                        <div
                          role="alert"
                          className="flex items-start justify-between gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-xs text-rose-700 dark:text-rose-300"
                        >
                          <span>{rowRetryError}</span>
                          <button
                            type="button"
                            onClick={() => clearRetryError(inc.id)}
                            aria-label={`Dismiss retry error for incident #${inc.id}`}
                            className="tap-clean inline-flex h-6 w-6 shrink-0 items-center justify-center rounded hover:bg-rose-500/15 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-600 dark:focus-visible:outline-rose-400"
                          >
                            <X size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
                          </button>
                        </div>
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
        </section>

        <section
          className={`surface-card rounded-xl bg-white p-4 sm:p-5 md:col-span-7 lg:col-span-8 dark:bg-zinc-900 ${
            showDetailOnMobile ? 'block' : 'hidden md:block'
          }`}
        >
          {!effectiveSelectedId ? (
            <div className="flex min-h-[320px] flex-col items-center justify-center gap-2 text-center text-sm text-slate-500 dark:text-zinc-400">
              <AlertOctagon size={24} aria-hidden="true" className="text-slate-400 dark:text-zinc-600" />
              <p>Select an incident to inspect triggered rules and AI RCA.</p>
            </div>
          ) : (
            <IncidentDetailPanel
              key={effectiveSelectedId}
              incidentId={effectiveSelectedId}
              fallbackIncident={selectedIncident}
              incidentSignal={`${incidentSignal}:${retrySignal}`}
              onBack={() => onSelectIncident(null)}
              onRefresh={onRefresh}
              onAskCopilot={onAskCopilot}
            />
          )}
        </section>
      </div>
    </>
  )
}
