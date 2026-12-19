# API Gateway Ops Copilot (`CopilotService`)

A strictly read-only, off-request-path AI operations assistant and dashboard for monitoring an API Gateway using Prometheus metrics and Loki logs. It deterministically detects incidents, produces automated structured Root Cause Analysis (RCA) grounded in Markdown runbooks (RAG), and answers interactive troubleshooting questions over streaming chat.

For a deep technical walkthrough of the architecture, backend internals, and frontend design, see [EXPLANATION.md](./EXPLANATION.md).

---

## What the Copilot Does

- **Metrics Aggregation & Time-Series Querying**
  Queries Prometheus for per-route throughput (RPS), P95/P99 latency, 5xx error rate, Resilience4j circuit-breaker states, and rate-limit rejections (`GET /api/metrics/overview`, `GET /api/metrics/range`). Tolerates partial Prometheus query failures and reports them inline rather than failing the whole overview.

- **Historical Log Search & Live Tail**
  Searches structured JSON logs in Loki by route, log level, HTTP status/class, and time range (`GET /api/logs`), and streams new entries in real time over Server-Sent Events (`GET /api/logs/stream`) with nanosecond cursor progression and `Last-Event-ID` / `since` resumption.

- **Deterministic Incident Detection**
  Runs a background `asyncio` loop every 15 seconds evaluating 4 configurable rules (`error_rate`, `p99_latency`, `circuit_breaker`, `error_logs`) over a 1-minute window. Enforces minimum traffic gating (`>= 20` requests for ratio/latency rules), tri-state evaluation (`breach` / `healthy` / `unknown`), anti-flapping hysteresis (`3` consecutive breaches to open, `4` consecutive healthy checks to auto-resolve), per-route deduplication, and stale-telemetry alerting (`telemetry.missing` / `telemetry.restored`) with zero LLM cost.

- **Automated Structured RCA**
  When a new incident opens, a background `RCAScheduler` waits 18 seconds for correlated rules to attach, locks an immutable evidence window (`window_start` = first breach − 5m, `window_end` = RCA start), pre-fetches metrics, circuit-breaker history, up to 20 `ERROR` logs, and matching runbooks concurrently, then invokes a budgeted Pydantic AI agent to generate a schema-validated `RCAReport` JSON persisted in PostgreSQL and broadcast via SSE (`incident.rca_ready`).

- **Runbook RAG (`pgvector`)**
  Splits Markdown runbooks in `backend/docs/rag/` by `##` headings (respecting fenced code blocks), embeds them with Google Gemini embeddings, stores them transactionally in PostgreSQL (`pgvector`), and serves cosine-similarity retrieval (`POST /api/rag/ingest`, `GET /api/rag/runbooks`).

- **Interactive Streaming Chat & Web Dashboard**
  Provides session-persisted multi-turn chat (`POST /api/chat` over SSE, `GET /api/chat/history`) backed by 6 read-only, bounded investigation tools (`get_gateway_overview`, `get_latency_percentiles`, `get_error_rate`, `get_circuit_breaker_states`, `search_logs`, `search_runbooks`). Paired with a React dashboard featuring Overview KPIs/charts, Incidents + RCA detail (Resolve, Retry RCA, Ask Copilot), Live & Query Logs, Runbooks browser, live SSE toast alerts, and a slide-over Chat drawer.

---

## Architecture & Workflow Diagrams

### System Architecture

High-level view of how `CopilotService` stays off the request path while reading Prometheus metrics and Loki logs, persisting state and vectors in `pgvector`, and serving the React dashboard.

![CopilotService System Architecture](./Diagrams/copilot_architecture.svg)

### Incident Detection & RCA Pipeline

End-to-end flow from the 15-second deterministic detector loop through incident persistence, instant SSE toast alerting, and asynchronous AI Root Cause Analysis.

![Incident Detection and RCA Pipeline](./Diagrams/incident_detection_pipeline.svg)

### Copilot Question & Tool-Calling Loop

Interactive troubleshooting loop showing how the orchestrator pairs runbook context (RAG) with LLM-selected read-only tools until enough evidence is gathered to answer.

![Copilot Question and Tool-Calling Loop](./Diagrams/copilot_question_tool_loop.svg)

---

## Tech Stack

### Backend

| Layer | Technology |
| --- | --- |
| Runtime & Packaging | Python `>=3.12`, [`uv`](https://github.com/astral-sh/uv) |
| Web & Streaming API | FastAPI (`fastapi[standard]>=0.168.0`), Uvicorn (`>=0.56.0`), Server-Sent Events (`StreamingResponse`) |
| Validation & Config | Pydantic v2 (`>=2.14.4`), `pydantic-settings` (`>=2.16.4`) |
| HTTP Telemetry Client | `httpx` (`>=0.29.0`, `AsyncClient`) |
| AI Orchestration | `pydantic-ai` (`>=2.81.0`) — `GoogleModel`, `GoogleEmbeddingModel`, `FunctionToolset`, `WrapperToolset`, `PromptedOutput` |
| LLM & Embeddings | Google Gemini API — default LLM `gemini-3.5-flash-lite`, default embeddings `gemini-embedding-2` (1536 dims) |
| Database & Vector Store | PostgreSQL 17 + `pgvector` (`pgvector/pgvector:pg17-trixie`), `psycopg[binary]` v3 (`>=3.3.10`), `pgvector` (`>=0.5.1`) |
| Dev Tooling | `pytest`, `pytest-asyncio`, `ruff` |

### Frontend

| Layer | Technology |
| --- | --- |
| UI Framework | React 19 (`react@^19.3.1`, `react-dom@^19.3.1`) — JavaScript / JSX |
| Build Tool & Dev Server | Vite 8 (`vite@^8.4.3`, `@vitejs/plugin-react@^6.3.1`) |
| Styling | Tailwind CSS v4 (`tailwindcss@^4.3.5`, `@tailwindcss/vite@^4.3.5`) |
| Charts | Recharts 3 (`recharts@^3.11.3`) |
| Markdown & Icons | `react-markdown@^10.1.0`, `lucide-react@^1.94.0` |
| Linting | Oxlint (`oxlint@^1.97.0`) |

### External Boundaries & Deployment

- **External Telemetry APIs**: Queries existing Prometheus (`/api/v1/*`) and Loki (`/loki/api/v1/*`) HTTP APIs. `CopilotService` does not store raw metrics or logs and never sits on the gateway request path.
- **Containerization**: Docker (`python:3.12-slim`) & Docker Compose (`backend/docker-compose.copilot.yml`).

---

## Project Layout

```text
CopilotService/
├── README.md
├── EXPLANATION.md
├── openapi.json
├── Diagrams/                          # Architecture and workflow SVG diagrams
├── backend/
│   ├── Dockerfile
│   ├── docker-compose.copilot.yml
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── docs/
│   │   └── rag/                       # Markdown operational runbooks (6 files)
│   └── app/
│       ├── main.py                    # FastAPI app, lifespan wiring, /health
│       ├── core/
│       │   ├── config.py              # pydantic-settings configuration
│       │   ├── sse.py                 # SSE framing & response helpers
│       │   ├── state.py               # AppServices DI container
│       │   └── validation.py          # Route/window validation & numeric parsing
│       ├── db/
│       │   ├── database.py            # Async psycopg/pgvector connection & init_db()
│       │   └── schema.sql             # incidents, chat_messages, doc_chunks tables
│       ├── routers/                   # HTTP & SSE route adapters
│       │   ├── chat.py
│       │   ├── events.py
│       │   ├── incidents.py
│       │   ├── logs.py
│       │   ├── metrics.py
│       │   └── rag.py
│       └── services/                  # Business logic, stores, clients & AI agents
│           ├── chat_service.py        # Streaming chat agent orchestrator
│           ├── chat_store.py          # chat_messages persistence
│           ├── detector.py            # Deterministic background incident detector
│           ├── events.py              # Bounded in-memory SSE EventBus
│           ├── http_client.py         # Shared async TelemetryHttpClient base
│           ├── incident_store.py      # incidents persistence & SQL state guards
│           ├── llm.py                 # GoogleModel factory & BudgetedToolset
│           ├── logs_service.py        # LogQL builder, search & SSE live tail
│           ├── loki.py                # Loki HTTP client
│           ├── metrics_service.py     # PromQL builder, overview & range queries
│           ├── prometheus.py          # Prometheus HTTP client
│           ├── rag_service.py         # Markdown chunking, embeddings & vector search
│           ├── rca_service.py         # RCAScheduler, TaskGroup prefetch & RCAReport
│           └── tools.py               # 6 read-only Copilot tools & pure fetch_* helpers
└── frontend/
    ├── index.html
    ├── package.json
    ├── vite.config.js                 # Env validation & /api, /health dev proxy
    └── src/
        ├── main.jsx
        ├── index.css                  # Tailwind v4 & markdown/dark styles
        ├── App.jsx                    # Tab navigation, state & SSE integration
        ├── api/                       # client.js (REST) & sse.js (EventSource + fetch stream)
        ├── components/                # Header, OverviewTab, IncidentsTab, LogsTab,
        │                              # LiveLogsTab, QueryLogsTab, RunbooksTab,
        │                              # ChatDrawer, TelemetryBanner, ToastContainer,
        │                              # LogEntryRow, LogFilterControls
        ├── hooks/                     # useEvents.js, usePolling.js, useTheme.js
        └── utils/                     # format.js, metrics.js
```

---

## API Endpoints

| Method | Path | Transport | Description |
| --- | --- | --- | --- |
| `GET` | `/health` | JSON | Liveness & PostgreSQL readiness check (`503` if DB unavailable) |
| `GET` | `/api/metrics/overview` | JSON | Per-route snapshot: throughput, P95/P99 latency, 5xx error rate, circuit breakers, 429s |
| `GET` | `/api/metrics/range` | JSON | Time-series range query (`metric`, optional `route`, `window`) at 15s step |
| `GET` | `/api/logs` | JSON | Historical Loki log search (`route`, `level`, `status`, `limit`, `window` or `start`/`end`, `direction`) |
| `GET` | `/api/logs/stream` | SSE | Live Loki tail polling every 2s with `Last-Event-ID` / `since` cursor resumption |
| `GET` | `/api/incidents` | JSON | List incidents (optional `status=OPEN\|RESOLVED`, `limit`) |
| `GET` | `/api/incidents/{incident_id}` | JSON | Fetch a single incident record including triggered rules and `rca_json` |
| `POST` | `/api/incidents/{incident_id}/resolve` | JSON | Manually resolve an `OPEN` incident and reset its detector streaks |
| `POST` | `/api/incidents/{incident_id}/rca/retry` | JSON | Re-queue RCA for a `failed` or `done` incident (`409` if already queued/running) |
| `GET` | `/api/detector/status` | JSON | Detector loop status, `telemetry_missing` flag/reasons, last check time, per-route rule states |
| `GET` | `/api/events` | SSE | Real-time broadcast stream for incident lifecycle and telemetry alert events |
| `GET` | `/api/rag/runbooks` | JSON | List indexed runbook chunks stored in `doc_chunks` |
| `POST` | `/api/rag/ingest` | JSON | Re-parse `backend/docs/rag/*.md`, generate embeddings, and replace `doc_chunks` transactionally |
| `POST` | `/api/chat` | SSE | Stream a tool-augmented copilot reply (`tool_call`, `tool_result`, `token`, `done`, `error`) |
| `GET` | `/api/chat/history` | JSON | Load persisted chat turns for a `session_id` |

---

## Configuration

### Backend (`backend/.env` or Container Environment)

| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_PORT` | `8090` | HTTP listen port for FastAPI / Uvicorn |
| `DATABASE_URL` | `postgresql://copilot:copilot@copilot-postgres:5432/copilot` | PostgreSQL connection string (in Compose, built from `COPILOT_DB_USER` & `COPILOT_DB_PASSWORD`) |
| `COPILOT_DB_USER` / `COPILOT_DB_PASSWORD` | *(required in Compose)* | Credentials for `copilot-postgres` |
| `PROMETHEUS_URL` | `http://prometheus:9090` | Base URL of the external Prometheus server |
| `LOKI_URL` | `http://loki:3100` | Base URL of the external Loki server |
| `LLM_API_KEY` | `""` *(required for chat/RCA)* | Google Gemini API key for LLM calls |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Gemini model name for chat and RCA |
| `EMBEDDING_API_KEY` | *(falls back to `LLM_API_KEY`)* | API key for runbook/query embeddings |
| `EMBEDDING_MODEL` | `gemini-embedding-2` | Gemini embedding model name |
| `EMBEDDING_DIM` | `1536` | Vector dimension stored in `doc_chunks.embedding` |
| `RUNBOOKS_DIR` | `docs/rag` | Directory containing Markdown runbooks |
| `CIRCUIT_BREAKER_ROUTE_MAP` | `'{"SERVICE-A":"CIRCUIT-BREAKER"}'` | JSON map linking gateway route IDs to Resilience4j breaker names |
| `APP_TIMEZONE` | `""` (server local) | Optional IANA timezone (e.g. `Asia/Kolkata`) injected into chat prompts |
| `DETECTOR_ENABLED` | `true` | Enable/disable the background incident detector loop |

Additional tuning parameters for chat/RCA tool caps, timeouts, Loki fields, log streaming intervals, and detector thresholds are defined in `backend/app/core/config.py`.

### Frontend (`frontend/.env`)

Both variables are required at build/dev time (`frontend/vite.config.js` throws if either is missing):

| Variable | Example | Purpose |
| --- | --- | --- |
| `FRONTEND_PORT` | `5173` | Vite dev/preview server port (`strictPort: true`) |
| `VITE_API_BASE_URL` | `http://localhost:8090` | Backend base URL used by API calls and Vite's `/api` & `/health` proxy |

---

Available frontend scripts: `npm run dev`, `npm run build`, `npm run preview`, `npm run lint`.
