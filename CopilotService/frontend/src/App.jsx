import { useCallback, useMemo, useState } from 'react'
import { getIncidents } from './api/client.js'
import ChatDrawer from './components/ChatDrawer.jsx'
import Header from './components/Header.jsx'
import IncidentsTab from './components/IncidentsTab.jsx'
import LogsTab from './components/LogsTab.jsx'
import OverviewTab from './components/OverviewTab.jsx'
import RunbooksTab from './components/RunbooksTab.jsx'
import TelemetryBanner from './components/TelemetryBanner.jsx'
import ToastContainer from './components/ToastContainer.jsx'
import { useEvents } from './hooks/useEvents.js'
import { usePolling } from './hooks/usePolling.js'
import { useTheme } from './hooks/useTheme.js'

const EMPTY_INCIDENTS = []
const fetchIncidents = () => getIncidents({ limit: 50 })

export default function App() {
  const { isDark, toggleTheme } = useTheme()
  const {
    toasts,
    dismissToast,
    incidentSignal,
    telemetryAlert,
    detectorStatus,
    detectorError,
    refreshDetector,
    eventsConnected,
  } = useEvents()

  const [activeTab, setActiveTab] = useState('overview')
  const [selectedIncidentId, setSelectedIncidentId] = useState(null)
  const [chatOpen, setChatOpen] = useState(false)
  const [chatDraft, setChatDraft] = useState(null)
  const [knownRoutes, setKnownRoutes] = useState([])

  const {
    data: incidentsData,
    error: incidentsError,
    loading: incidentsLoading,
    refresh: refreshIncidents,
  } = usePolling(fetchIncidents, 30000, incidentSignal)

  const incidents = Array.isArray(incidentsData) ? incidentsData : EMPTY_INCIDENTS
  const openIncidentCount = incidents.filter((item) => item.status === 'OPEN').length

  const allKnownRoutes = useMemo(() => {
    const set = new Set(knownRoutes)
    for (const inc of incidents) {
      if (inc.route && inc.route !== '*') set.add(inc.route)
    }
    for (const rule of detectorStatus?.rules || []) {
      if (rule?.route && rule.route !== '*') set.add(rule.route)
    }
    return Array.from(set).sort()
  }, [knownRoutes, incidents, detectorStatus])

  const handleRoutes = useCallback((nextRoutes) => {
    setKnownRoutes((prev) =>
      prev.length === nextRoutes.length && prev.every((r, i) => r === nextRoutes[i])
        ? prev
        : nextRoutes,
    )
  }, [])

  const handleSelectIncidentFromToast = (incidentId) => {
    setActiveTab('incidents')
    setSelectedIncidentId(incidentId)
  }

  const handleAskCopilot = (text) => {
    setChatOpen(true)
    setChatDraft({ text })
  }

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900 dark:bg-zinc-950 dark:text-zinc-100">
      <div inert={chatOpen}>
        <Header
          activeTab={activeTab}
          onTabChange={setActiveTab}
          openIncidentCount={openIncidentCount}
          isDark={isDark}
          onToggleTheme={toggleTheme}
          chatOpen={chatOpen}
          onToggleChat={() => setChatOpen((prev) => !prev)}
          eventsConnected={eventsConnected}
        />

        <TelemetryBanner alert={telemetryAlert} onCheckStatus={refreshDetector} />

        <main className="mx-auto max-w-7xl px-4 py-5 sm:px-6">
          {activeTab === 'overview' && (
            <OverviewTab
              isDark={isDark}
              detectorStatus={detectorStatus}
              detectorError={detectorError}
              onRoutes={handleRoutes}
            />
          )}

          {activeTab === 'incidents' && (
            <IncidentsTab
              incidents={incidents}
              loading={incidentsLoading}
              error={incidentsError}
              selectedIncidentId={selectedIncidentId}
              onSelectIncident={setSelectedIncidentId}
              onRefresh={refreshIncidents}
              onAskCopilot={handleAskCopilot}
              incidentSignal={incidentSignal}
            />
          )}

          {activeTab === 'logs' && <LogsTab knownRoutes={allKnownRoutes} />}

          {activeTab === 'runbooks' && <RunbooksTab />}
        </main>

        <ToastContainer
          toasts={toasts}
          onSelectIncident={handleSelectIncidentFromToast}
          onDismiss={dismissToast}
        />
      </div>

      <ChatDrawer open={chatOpen} draft={chatDraft} onClose={() => setChatOpen(false)} />
    </div>
  )
}
