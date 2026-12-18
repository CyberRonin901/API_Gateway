import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getIncidents, getMetricsOverview } from './api/client.js'
import ChatDrawer from './components/ChatDrawer.jsx'
import Header from './components/Header.jsx'
import IncidentsTab from './components/IncidentsTab.jsx'
import LiveLogsTab from './components/LiveLogsTab.jsx'
import OverviewTab from './components/OverviewTab.jsx'
import RunbooksTab from './components/RunbooksTab.jsx'
import TelemetryBanner from './components/TelemetryBanner.jsx'
import ToastContainer from './components/ToastContainer.jsx'
import { useEvents } from './hooks/useEvents.js'
import { usePolling } from './hooks/usePolling.js'
import { useTheme } from './hooks/useTheme.js'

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
  const [knownRoutes, setKnownRoutes] = useState([])
  const chatRef = useRef(null)

  const fetchIncidents = useCallback(() => getIncidents({ limit: 50 }), [])
  const {
    data: incidentsData,
    error: incidentsError,
    loading: incidentsLoading,
    refresh: refreshIncidents,
  } = usePolling(fetchIncidents, 30000, [incidentSignal])

  const incidents = useMemo(
    () => (Array.isArray(incidentsData) ? incidentsData : []),
    [incidentsData],
  )

  const openIncidentCount = useMemo(
    () => incidents.filter((item) => item.status === 'OPEN').length,
    [incidents],
  )

  useEffect(() => {
    let active = true
    getMetricsOverview()
      .then((overview) => {
        if (active && Array.isArray(overview?.routes)) {
          setKnownRoutes(overview.routes)
        }
      })
      .catch(() => {
        // OverviewTab surfaces metrics fetch errors when active.
      })
    return () => {
      active = false
    }
  }, [])

  const allKnownRoutes = useMemo(() => {
    const set = new Set(knownRoutes)
    for (const inc of incidents) {
      if (inc.route && inc.route !== '*') set.add(inc.route)
    }
    return Array.from(set).sort()
  }, [knownRoutes, incidents])

  const handleSelectIncidentFromToast = useCallback((incidentId) => {
    setActiveTab('incidents')
    setSelectedIncidentId(incidentId)
  }, [])

  const handleAskCopilot = useCallback((text) => {
    setChatOpen(true)
    chatRef.current?.prefill(text)
  }, [])

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900 dark:bg-zinc-950 dark:text-zinc-100">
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

        {activeTab === 'logs' && <LiveLogsTab knownRoutes={allKnownRoutes} />}

        {activeTab === 'runbooks' && <RunbooksTab />}
      </main>

      <ToastContainer
        toasts={toasts}
        onSelectIncident={handleSelectIncidentFromToast}
        onDismiss={dismissToast}
      />

      <ChatDrawer ref={chatRef} open={chatOpen} onClose={() => setChatOpen(false)} />
    </div>
  )
}
