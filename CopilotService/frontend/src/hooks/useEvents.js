import { useCallback, useEffect, useRef, useState } from 'react'
import { getDetectorStatus, parseDetectorStatus } from '../api/client.js'
import { subscribeEvents } from '../api/sse.js'
import { usePolling } from './usePolling.js'

const TOAST_TTL_MS = 8000

export function useEvents() {
  const [toasts, setToasts] = useState([])
  const [incidentSignal, setIncidentSignal] = useState(0)
  const [lastIncidentEvent, setLastIncidentEvent] = useState(null)
  const [sseTelemetryAlert, setSseTelemetryAlert] = useState(null)
  const [eventsConnected, setEventsConnected] = useState(false)
  const timersRef = useRef(new Map())

  const {
    data: rawDetectorStatus,
    error: detectorError,
    refresh: refreshDetector,
  } = usePolling(getDetectorStatus, 10000)

  const detectorStatus = parseDetectorStatus(rawDetectorStatus)

  const dismissToast = useCallback((id) => {
    const timer = timersRef.current.get(id)
    if (timer) {
      clearTimeout(timer)
      timersRef.current.delete(id)
    }
    setToasts((prev) => prev.filter((t) => t.id !== id))
  }, [])

  const pushToast = useCallback(
    (toast) => {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`
      setToasts((prev) => [...prev.slice(-4), { ...toast, id, createdAt: Date.now() }])
      const timer = setTimeout(() => {
        timersRef.current.delete(id)
        setToasts((prev) => prev.filter((t) => t.id !== id))
      }, TOAST_TTL_MS)
      timersRef.current.set(id, timer)
    },
    [],
  )

  useEffect(() => {
    const timers = timersRef.current
    const unsubscribe = subscribeEvents({
      onOpen: () => setEventsConnected(true),
      onError: () => setEventsConnected(false),
      onEvent: ({ type, data }) => {
        const lower = String(type || '').toLowerCase()

        if (lower.includes('telemetry')) {
          const restored =
            lower.includes('restored') ||
            lower.includes('clear') ||
            data?.active === false ||
            data?.missing === false
          setSseTelemetryAlert(
            restored
              ? { active: false, reason: '' }
              : {
                  active: true,
                  reason: data?.reason || data?.message || 'Gateway metrics or logs are missing.',
                },
          )
          refreshDetector()
          return
        }

        if (lower.includes('incident')) {
          const incident = data?.incident || data
          const incidentId = incident?.id ?? data?.incident_id ?? null
          const route = incident?.route || data?.route || 'unknown route'

          setIncidentSignal((n) => n + 1)
          setLastIncidentEvent({ type: lower, incident })

          if (lower.includes('open')) {
            pushToast({
              kind: 'incident',
              title: `Incident opened on ${route}`,
              message: incident?.severity
                ? `${incident.severity} — click to inspect rules & RCA`
                : 'Click to view incident details',
              incidentId,
            })
          } else if (lower.includes('rca_ready') || lower.includes('rca')) {
            pushToast({
              kind: 'info',
              title: `RCA ready for ${route}`,
              message: 'AI root cause analysis completed. Click to view report.',
              incidentId,
            })
          }
        }
      },
    })

    return () => {
      unsubscribe()
      for (const timer of timers.values()) {
        clearTimeout(timer)
      }
      timers.clear()
    }
  }, [pushToast, refreshDetector])

  const telemetryAlert = detectorStatus.telemetryMissing
    ? {
        active: true,
        reason:
          detectorStatus.telemetryReason ||
          sseTelemetryAlert?.reason ||
          'Prometheus or Loki is unreachable, or gateway metrics have stopped arriving.',
      }
    : sseTelemetryAlert?.active
      ? sseTelemetryAlert
      : { active: false, reason: '' }

  return {
    toasts,
    dismissToast,
    incidentSignal,
    lastIncidentEvent,
    telemetryAlert,
    detectorStatus,
    detectorError,
    refreshDetector,
    eventsConnected,
  }
}
