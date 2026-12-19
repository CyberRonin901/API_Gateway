import { apiUrl, omitAll, readErrorMessage } from './client.js'

const EVENT_NAMES = [
  'message',
  'incident.opened',
  'incident.updated',
  'incident.rca_ready',
  'incident.resolved',
  'telemetry.missing',
  'telemetry.restored',
  'telemetry.alert',
]

const LOG_EVENT_NAMES = ['message', 'log', 'logs']
const TOOL_EVENT_TYPES = new Set(['tool_call', 'tool_start', 'tool_result', 'tool', 'status'])

function openEventSource(url, eventNames, { onMessage, onOpen, onError }) {
  const source = new EventSource(url)
  source.onopen = () => onOpen?.()
  source.onerror = (err) => onError?.(err)

  const handleEvent = (event) => {
    const raw = event.data?.trim()
    if (!raw || raw === 'ping' || raw === 'heartbeat') return

    let payload
    try {
      payload = JSON.parse(raw)
    } catch {
      return
    }
    onMessage(event.type, payload)
  }

  for (const name of eventNames) {
    source.addEventListener(name, handleEvent)
  }

  return () => source.close()
}

export function subscribeEvents({ onEvent, onOpen, onError }) {
  return openEventSource(apiUrl('/api/events'), EVENT_NAMES, {
    onOpen,
    onError,
    onMessage: (eventType, payload) => {
      const type =
        eventType && eventType !== 'message'
          ? eventType
          : payload?.type || payload?.event || 'message'
      if (type === 'heartbeat' || type === 'ping') return
      onEvent?.({ type, data: payload })
    },
  })
}

export function subscribeLogs({ route, level, status, since, onLogs, onOpen, onError }) {
  const url = apiUrl('/api/logs/stream', {
    route: route || undefined,
    level: omitAll(level),
    status: omitAll(status),
    since: since || undefined,
  })

  return openEventSource(url, LOG_EVENT_NAMES, {
    onOpen,
    onError,
    onMessage: (_, parsed) => {
      if (Array.isArray(parsed)) {
        if (parsed.length > 0) onLogs?.(parsed)
      } else if (Array.isArray(parsed?.logs)) {
        if (parsed.logs.length > 0) onLogs?.(parsed.logs)
      } else if (parsed && typeof parsed === 'object' && (parsed.timestamp || parsed.raw)) {
        onLogs?.([parsed])
      }
    },
  })
}

function parseSseBlock(block) {
  let eventName = 'message'
  const dataLines = []

  for (const line of block.split('\n')) {
    if (!line || line.startsWith(':')) continue
    if (line.startsWith('event:')) {
      eventName = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart())
    }
  }

  if (dataLines.length === 0) return null
  return { eventName, dataStr: dataLines.join('\n') }
}

export async function streamChat({
  message,
  sessionId,
  signal,
  onToken,
  onTool,
  onDone,
  onError,
}) {
  let doneCalled = false
  const finish = (meta) => {
    if (doneCalled) return
    doneCalled = true
    onDone?.(meta)
  }

  const handleFrame = ({ eventName, dataStr }) => {
    if (dataStr === '[DONE]') {
      finish(null)
      return
    }

    let parsed
    try {
      parsed = JSON.parse(dataStr)
    } catch {
      if (eventName === 'done') finish(null)
      else if (eventName === 'error') onError?.(new Error(dataStr))
      else onToken?.(dataStr)
      return
    }

    const kind = parsed?.type || eventName
    if (kind === 'done' || eventName === 'done') {
      finish(parsed)
      return
    }
    if (kind === 'error' || eventName === 'error') {
      onError?.(new Error(parsed?.error || parsed?.message || 'Chat stream error'))
      return
    }
    if (TOOL_EVENT_TYPES.has(kind) || TOOL_EVENT_TYPES.has(eventName)) {
      onTool?.({ event: kind, data: parsed })
      return
    }

    const text =
      parsed?.delta ??
      parsed?.content ??
      parsed?.text ??
      parsed?.token ??
      (typeof parsed === 'string' ? parsed : '')
    if (text) onToken?.(text)
  }

  try {
    const response = await fetch(apiUrl('/api/chat'), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
      },
      body: JSON.stringify({ message, session_id: sessionId || null }),
      signal,
    })

    if (!response.ok) {
      throw new Error(await readErrorMessage(response, `Chat request failed (${response.status})`))
    }
    if (!response.body) {
      throw new Error('Streaming response body unavailable')
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    while (true) {
      const { value, done } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
      let idx = buffer.indexOf('\n\n')
      while (idx !== -1) {
        const frame = parseSseBlock(buffer.slice(0, idx))
        buffer = buffer.slice(idx + 2)
        if (frame) handleFrame(frame)
        idx = buffer.indexOf('\n\n')
      }
    }

    buffer += decoder.decode().replace(/\r\n/g, '\n')
    if (buffer.trim()) {
      const frame = parseSseBlock(buffer)
      if (frame) handleFrame(frame)
    }

    finish(null)
  } catch (err) {
    if (err?.name === 'AbortError') return
    onError?.(err)
  }
}
