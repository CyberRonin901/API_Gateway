import { apiUrl } from './client.js'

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

export function subscribeEvents({ onEvent, onOpen, onError }) {
  const source = new EventSource(apiUrl('/api/events'))

  source.onopen = () => {
    onOpen?.()
  }

  source.onerror = (err) => {
    onError?.(err)
  }

  const handleMessage = (event) => {
    const raw = event.data?.trim()
    if (!raw || raw === 'ping' || raw === 'heartbeat') return

    let payload = null
    try {
      payload = JSON.parse(raw)
    } catch {
      return
    }

    const type =
      event.type && event.type !== 'message'
        ? event.type
        : payload?.type || payload?.event || 'message'

    if (type === 'heartbeat' || type === 'ping') return
    onEvent?.({ type, data: payload })
  }

  for (const name of EVENT_NAMES) {
    source.addEventListener(name, handleMessage)
  }

  return () => {
    source.close()
  }
}

export function subscribeLogs({ route, level, status, since, onLogs, onOpen, onError }) {
  const url = apiUrl('/api/logs/stream', {
    route: route || undefined,
    level: level && level !== 'ALL' ? level : undefined,
    status: status && status !== 'ALL' ? status : undefined,
    since: since || undefined,
  })

  const source = new EventSource(url)

  source.onopen = () => {
    onOpen?.()
  }

  source.onerror = (err) => {
    onError?.(err)
  }

  const handleLogs = (event) => {
    const raw = event.data?.trim()
    if (!raw || raw === 'ping' || raw === 'heartbeat') return

    let parsed = null
    try {
      parsed = JSON.parse(raw)
    } catch {
      return
    }

    if (Array.isArray(parsed)) {
      if (parsed.length > 0) onLogs?.(parsed)
      return
    }
    if (Array.isArray(parsed?.logs)) {
      if (parsed.logs.length > 0) onLogs?.(parsed.logs)
      return
    }
    if (parsed && typeof parsed === 'object' && (parsed.timestamp || parsed.raw)) {
      onLogs?.([parsed])
    }
  }

  source.addEventListener('message', handleLogs)
  source.addEventListener('log', handleLogs)
  source.addEventListener('logs', handleLogs)

  return () => {
    source.close()
  }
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

const TOOL_EVENT_TYPES = new Set(['tool_call', 'tool_start', 'tool_result', 'tool', 'status'])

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

  try {
    const response = await fetch(apiUrl('/api/chat'), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
      },
      body: JSON.stringify({
        message,
        session_id: sessionId || null,
      }),
      signal,
    })

    if (!response.ok) {
      let detail = `Chat request failed (${response.status})`
      try {
        const body = await response.json()
        if (typeof body?.detail === 'string') detail = body.detail
      } catch {
        // Keep status message.
      }
      throw new Error(detail)
    }

    if (!response.body) {
      throw new Error('Streaming response body unavailable')
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    const handleFrame = ({ eventName, dataStr }) => {
      if (dataStr === '[DONE]') {
        finish(null)
        return
      }

      let parsed = null
      try {
        parsed = JSON.parse(dataStr)
      } catch {
        if (eventName === 'done') {
          finish(null)
        } else if (eventName === 'error') {
          onError?.(new Error(dataStr))
        } else {
          onToken?.(dataStr)
        }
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

      if (text) {
        onToken?.(text)
      }
    }

    while (true) {
      const { value, done } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')

      let separatorIndex = buffer.indexOf('\n\n')
      while (separatorIndex !== -1) {
        const rawBlock = buffer.slice(0, separatorIndex)
        buffer = buffer.slice(separatorIndex + 2)
        const frame = parseSseBlock(rawBlock)
        if (frame) handleFrame(frame)
        separatorIndex = buffer.indexOf('\n\n')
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
