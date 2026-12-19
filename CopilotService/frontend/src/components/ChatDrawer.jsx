import {
  Bot,
  Loader2,
  Plus,
  SendHorizontal,
  Sparkles,
  Square,
  User,
  Wrench,
  X,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { getChatHistory } from '../api/client.js'
import { streamChat } from '../api/sse.js'

const SESSION_STORAGE_KEY = 'copilot_chat_session_id'

const STARTER_PROMPTS = [
  'Summarize current gateway health',
  'Why are 5xx errors spiking?',
  'Check open circuit breakers and relevant runbooks',
  'Inspect recent ERROR logs',
]

function createSessionId() {
  return (
    crypto?.randomUUID?.() ||
    `session-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`
  )
}

function getOrCreateSessionId() {
  const saved = localStorage.getItem(SESSION_STORAGE_KEY)
  if (saved) return saved
  const next = createSessionId()
  localStorage.setItem(SESSION_STORAGE_KEY, next)
  return next
}

function dropEmptyAssistant(messages) {
  const last = messages[messages.length - 1]
  return last?.role === 'assistant' && !last.content ? messages.slice(0, -1) : messages
}

export default function ChatDrawer({ open, draft, onClose }) {
  const [sessionId, setSessionId] = useState(getOrCreateSessionId)
  const [loadedSessionId, setLoadedSessionId] = useState(null)
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [prevDraft, setPrevDraft] = useState(draft)
  const [streaming, setStreaming] = useState(false)
  const [toolStatus, setToolStatus] = useState('')
  const [chatError, setChatError] = useState('')

  const abortRef = useRef(null)
  const endRef = useRef(null)
  const textareaRef = useRef(null)
  const openerRef = useRef(null)
  const onCloseRef = useRef(onClose)

  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  if (draft !== prevDraft) {
    setPrevDraft(draft)
    if (draft?.text) setInput(draft.text)
  }

  const historyLoading = loadedSessionId !== sessionId

  useEffect(() => {
    if (!draft?.text) return
    requestAnimationFrame(() => textareaRef.current?.focus())
  }, [draft])

  useEffect(() => {
    if (loadedSessionId === sessionId) return
    let cancelled = false
    getChatHistory(sessionId, 50)
      .then((data) => {
        if (cancelled) return
        if (Array.isArray(data?.messages)) {
          setMessages(
            data.messages.map((m) => ({
              id: m.id ?? `${m.role}-${m.created_at}`,
              role: m.role,
              content: m.content,
            })),
          )
        }
      })
      .catch(() => {
        if (!cancelled) setMessages([])
      })
      .finally(() => {
        if (!cancelled) setLoadedSessionId(sessionId)
      })
    return () => {
      cancelled = true
    }
  }, [sessionId, loadedSessionId])

  useEffect(() => {
    if (!open) return
    openerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    requestAnimationFrame(() => textareaRef.current?.focus())

    const onKeyDown = (e) => {
      if (e.key === 'Escape') onCloseRef.current()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      const opener = openerRef.current
      requestAnimationFrame(() => opener?.focus())
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    endRef.current?.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'end' })
  }, [messages, toolStatus, open])

  useEffect(() => () => abortRef.current?.abort(), [])

  const handleStop = () => {
    abortRef.current?.abort()
    abortRef.current = null
    setStreaming(false)
    setToolStatus('')
    setMessages(dropEmptyAssistant)
  }

  const handleNewChat = () => {
    handleStop()
    const next = createSessionId()
    localStorage.setItem(SESSION_STORAGE_KEY, next)
    setSessionId(next)
    setLoadedSessionId(next)
    setMessages([])
    setChatError('')
    setInput('')
  }

  const sendMessage = async (rawText) => {
    const text = rawText.trim()
    if (!text || streaming) return

    setChatError('')
    setInput('')
    setStreaming(true)
    setToolStatus('')

    const now = Date.now()
    const assistantId = `a-${now}`
    setMessages((prev) => [
      ...prev,
      { id: `u-${now}`, role: 'user', content: text },
      { id: assistantId, role: 'assistant', content: '' },
    ])

    const controller = new AbortController()
    abortRef.current = controller

    await streamChat({
      message: text,
      sessionId,
      signal: controller.signal,
      onTool: ({ event, data }) => {
        if (event === 'tool_result') {
          setToolStatus('')
          return
        }
        const toolName = data?.tool || data?.name || data?.tool_name
        setToolStatus(toolName ? `Calling ${toolName}...` : 'Checking telemetry tools...')
      },
      onToken: (chunk) => {
        setToolStatus('')
        setMessages((prev) =>
          prev.map((msg) =>
            msg.id === assistantId ? { ...msg, content: msg.content + chunk } : msg,
          ),
        )
      },
      onDone: (meta) => {
        setStreaming(false)
        setToolStatus('')
        abortRef.current = null
        if (meta?.session_id && meta.session_id !== sessionId) {
          localStorage.setItem(SESSION_STORAGE_KEY, meta.session_id)
          setSessionId(meta.session_id)
        }
      },
      onError: (err) => {
        setStreaming(false)
        setToolStatus('')
        abortRef.current = null
        setMessages(dropEmptyAssistant)
        setChatError(err?.message || 'Failed to stream response from Copilot.')
      },
    })
  }

  const handleSubmit = (e) => {
    e.preventDefault()
    sendMessage(input)
  }

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      sendMessage(input)
    }
  }

  return (
    <div
      aria-hidden={!open}
      className={`fixed inset-0 z-50 flex justify-end transition-opacity duration-150 ${
        open ? 'pointer-events-auto opacity-100' : 'pointer-events-none opacity-0'
      }`}
    >
      <div
        onClick={onClose}
        className="fixed inset-0 bg-slate-950/40 backdrop-blur-[1px] dark:bg-black/60"
      />

      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Copilot Chat"
        inert={!open}
        className={`relative z-10 flex h-full w-full max-w-lg flex-col border-l border-slate-200 bg-white shadow-2xl transition-transform duration-150 dark:border-zinc-800 dark:bg-zinc-950 ${
          open ? 'translate-x-0' : 'translate-x-full'
        }`}
      >
        <div className="flex items-center justify-between gap-2 border-b border-slate-200 px-4 py-3 dark:border-zinc-800">
          <div className="flex min-w-0 items-center gap-2">
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-sky-500/15 text-sky-600 dark:text-sky-400">
              <Bot size={16} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
            </div>
            <div className="min-w-0">
              <h2 className="truncate text-sm font-semibold text-slate-900 dark:text-zinc-100">
                Ops Copilot
              </h2>
              <p className="truncate font-mono text-[11px] text-slate-500 dark:text-zinc-400">
                {sessionId.slice(0, 8)}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={handleNewChat}
              className="tap-clean inline-flex items-center gap-1 rounded-lg border border-slate-200 ps-2 pe-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:text-zinc-300 dark:hover:bg-zinc-900"
            >
              <Plus size={14} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
              New Chat
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close Copilot Chat"
              className="tap-clean inline-flex h-7 w-7 items-center justify-center rounded-lg text-slate-500 hover:bg-slate-100 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:text-zinc-400 dark:hover:bg-zinc-900 dark:hover:text-zinc-100"
            >
              <X size={16} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
            </button>
          </div>
        </div>

        <div className="flex-1 space-y-4 overflow-y-auto overscroll-contain p-4">
          {historyLoading && messages.length === 0 ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-slate-500 dark:text-zinc-400">
              <Loader2 size={16} aria-hidden="true" className="animate-spin" />
              Loading chat history...
            </div>
          ) : messages.length === 0 ? (
            <div className="space-y-4 py-6">
              <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-4 dark:border-zinc-800 dark:bg-zinc-900/50">
                <div className="flex items-center gap-2 text-sm font-medium text-slate-900 dark:text-zinc-100">
                  <Sparkles size={15} aria-hidden="true" className="text-sky-500" />
                  Ask about gateway metrics, logs, incidents, or runbooks
                </div>
                <p className="mt-1 text-xs text-slate-600 dark:text-zinc-400">
                  Copilot queries Prometheus, Loki, circuit breakers, and indexed Markdown runbooks.
                </p>
              </div>

              <div className="space-y-2">
                <p className="text-xs font-medium text-slate-500 dark:text-zinc-400">
                  Suggested prompts
                </p>
                <div className="flex flex-col gap-2">
                  {STARTER_PROMPTS.map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      onClick={() => sendMessage(prompt)}
                      className="tap-clean rounded-lg border border-slate-200 bg-white px-3 py-2 text-left text-xs font-medium text-slate-700 transition-colors hover:border-sky-500/40 hover:bg-sky-50/50 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-300 dark:hover:border-sky-500/40 dark:hover:bg-zinc-800/80 dark:hover:text-zinc-100"
                    >
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            messages.map((msg, idx) => {
              const isUser = msg.role === 'user'
              const isLastStreaming = streaming && idx === messages.length - 1 && !isUser

              return (
                <div key={msg.id} className={`flex gap-2.5 ${isUser ? 'justify-end' : ''}`}>
                  {!isUser && (
                    <div className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-sky-500/15 text-sky-600 dark:text-sky-400">
                      <Bot size={14} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
                    </div>
                  )}

                  <div
                    className={`min-w-0 max-w-[85%] rounded-xl px-3.5 py-2.5 text-sm ${
                      isUser
                        ? 'bg-sky-600 text-white dark:bg-sky-500 dark:text-zinc-950'
                        : 'border border-slate-200 bg-slate-50 text-slate-900 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100'
                    }`}
                  >
                    {isUser ? (
                      <p className="whitespace-pre-wrap break-words">{msg.content}</p>
                    ) : msg.content ? (
                      <div className="markdown-body">
                        <ReactMarkdown>{msg.content}</ReactMarkdown>
                      </div>
                    ) : isLastStreaming ? (
                      <span className="inline-flex items-center gap-1.5 text-xs text-slate-500 dark:text-zinc-400">
                        <Loader2 size={13} aria-hidden="true" className="animate-spin" />
                        Thinking...
                      </span>
                    ) : null}
                  </div>

                  {isUser && (
                    <div className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-slate-200 text-slate-700 dark:bg-zinc-800 dark:text-zinc-300">
                      <User size={14} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
                    </div>
                  )}
                </div>
              )
            })
          )}

          {toolStatus && (
            <div className="inline-flex items-center gap-1.5 rounded-full border border-sky-500/30 bg-sky-500/10 px-2.5 py-1 text-xs font-medium text-sky-700 dark:text-sky-300">
              <Wrench size={12} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
              <span>{toolStatus}</span>
            </div>
          )}

          {chatError && (
            <div
              role="alert"
              className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-700 dark:text-rose-300"
            >
              {chatError}
            </div>
          )}

          <div ref={endRef} />
        </div>

        <form
          onSubmit={handleSubmit}
          className="border-t border-slate-200 bg-slate-50/60 p-3 dark:border-zinc-800 dark:bg-zinc-900/40"
        >
          <div className="flex items-end gap-2">
            <textarea
              ref={textareaRef}
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder="Ask about errors, latency, breakers, or runbooks..."
              aria-label="Chat message"
              className="min-h-[44px] max-h-36 flex-1 resize-y rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-sky-500 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-100 dark:placeholder:text-zinc-500"
            />
            {streaming ? (
              <button
                type="button"
                onClick={handleStop}
                aria-label="Stop streaming"
                className="tap-clean inline-flex h-10 shrink-0 items-center gap-1.5 rounded-lg bg-rose-600 px-3 text-xs font-semibold text-white hover:bg-rose-500 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-500"
              >
                <Square size={13} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
                Stop
              </button>
            ) : (
              <button
                type="submit"
                disabled={!input.trim()}
                aria-label="Send message"
                className="tap-clean inline-flex h-10 shrink-0 items-center gap-1.5 rounded-lg bg-sky-600 ps-3 pe-2.5 text-xs font-semibold text-white transition-colors hover:bg-sky-500 disabled:cursor-not-allowed disabled:opacity-45 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:bg-sky-500 dark:text-zinc-950 dark:hover:bg-sky-400"
              >
                Send
                <SendHorizontal size={14} strokeWidth={2} absoluteStrokeWidth aria-hidden="true" />
              </button>
            )}
          </div>
        </form>
      </aside>
    </div>
  )
}
