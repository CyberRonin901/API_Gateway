# CopilotService Technical Explanation

This document explains the architecture, technology choices, and internal mechanics of **`CopilotService`** only. External systems (Prometheus, Loki, and the Google Gemini API) are treated strictly as integration boundaries that `CopilotService` consumes.

---

## 1. System Architecture Overview

`CopilotService` is built around four core design principles:

1. **Off the request path** — The service never handles live gateway traffic. It passively reads telemetry from Prometheus and Loki over HTTP.
2. **Strictly read-only** — All tools and endpoints are observational. The LLM cannot generate raw PromQL/LogQL queries, mutate gateway configuration, or restart services.
3. **Deterministic detection, AI explanation** — Plain Python threshold rules open and resolve incidents continuously at zero LLM cost. The LLM is invoked only for post-incident Root Cause Analysis (RCA) and interactive operator questions.
4. **No raw telemetry duplication** — Prometheus and Loki remain the sources of truth for metrics and logs. PostgreSQL stores only operational state (`incidents`), conversation history (`chat_messages`), and indexed runbook vectors (`doc_chunks`).

```mermaid
flowchart LR
    subgraph UI["Frontend (React 19 + Vite)"]
        DASH["Dashboard SPA (Overview / Incidents / Logs / Runbooks / ChatDrawer)"]
    end

    subgraph BE["Backend (FastAPI :8090)"]
        subgraph ROUTERS["Routers"]
            RM["metrics.py"]
            RL["logs.py"]
            RI["incidents.py"]
            RE["events.py"]
            RR["rag.py"]
            RC["chat.py"]
        end

        subgraph SERVICES["Services & Background Workers"]
            MS["MetricsService"]
            LS["LogsService"]
            DET["IncidentDetector (15s loop)"]
            BUS["EventBus (Bounded SSE Queues)"]
            RCA["RCAScheduler (TaskGroup + Agent)"]
            RAG["RagService (Chunker + Embedder)"]
            CHAT["ChatService (Streaming Agent)"]
            TOOLS["COPILOT_TOOLS (6 Read-Only + BudgetedToolset)"]
        end

        RM --> MS
        RL --> LS
        RI --> DET
        RI --> RCA
        RE --> BUS
        RR --> RAG
        RC --> CHAT

        DET --> MS
        DET --> LS
        DET --> BUS
        DET --> RCA
        RCA --> TOOLS
        RCA --> BUS
        CHAT --> TOOLS
        TOOLS --> MS
        TOOLS --> LS
        TOOLS --> RAG
    end

    subgraph STORAGE["Persistence & Docs"]
        PG[("copilot-postgres (PostgreSQL 17 + pgvector)")]
        DOCS["backend/docs/rag/*.md"]
    end

    subgraph EXT["External Boundaries"]
        PROM["Prometheus HTTP API"]
        LOKI["Loki HTTP API"]
        GEMINI["Google Gemini API (LLM & Embeddings)"]
    end

    DASH -- "REST JSON" --> RM & RL & RI & RR & RC
    DASH <-- "SSE /api/events" --> RE
    DASH <-- "SSE /api/logs/stream" --> RL
    DASH <-- "SSE POST /api/chat" --> RC

    MS -- "PromQL" --> PROM
    LS -- "LogQL" --> LOKI
    DET --> PG
    RCA --> PG
    CHAT --> PG
    RAG --> PG
    DOCS -- "POST /api/rag/ingest" --> RAG
    RAG -- "Embeddings" --> GEMINI
    RCA -- "PromptedOutput(RCAReport)" --> GEMINI
    CHAT -- "run_stream_events" --> GEMINI
```

---

## 2. Backend (Detailed Deep Dive)

### 2.1 Backend Tech Stack — What, How, and Why

| Technology | How It Is Used | Why It Was Chosen |
| --- | --- | --- |
| **Python 3.12+** | Native `asyncio.TaskGroup` for parallel RCA pre-fetching, `asyncio.timeout` for hard chat/RCA deadlines, stdlib `zoneinfo.ZoneInfo` for timezone-aware prompt grounding, and `@dataclass(slots=True)` for lightweight internal records. | Modern structured concurrency and timeout primitives avoid manual task cancellation boilerplate and keep memory overhead low. |
| **FastAPI + Uvicorn** | Async HTTP routers, `StreamingResponse` for all 3 SSE endpoints, `lifespan` context manager for deterministic startup/shutdown, CORS middleware, and Pydantic-backed OpenAPI docs. | Non-blocking async I/O handles concurrent Prometheus/Loki queries alongside long-lived SSE streams without thread-per-connection overhead. |
| **Pydantic v2 + `pydantic-settings`** | Request/response schemas, tool input/output models, `RCAReport` structured LLM output, and centralized `Settings(BaseSettings)` in `app/core/config.py` with `extra="ignore"` and `Field` bounds (`ge`, `gt`, `le`). | Guarantees type-safe boundaries across HTTP, DB rows, tool payloads, LLM outputs, and environment variables. Properties like `resolved_llm_api_key`, `resolved_llm_model`, and `resolved_embedding_api_key` normalize whitespace and fallback keys cleanly. |
| **Pydantic AI (`pydantic-ai`) + Google Gemini** | `GoogleModel` (default `gemini-3.5-flash-lite`) powers `ChatService` and `RCAScheduler`. `GoogleEmbeddingModel` (default `gemini-embedding-2`) powers `RagService`. Uses `FunctionToolset`, custom `WrapperToolset`, `RunContext[AppServices]`, `ModelRetry`, `run_stream_events()`, and `PromptedOutput(RCAReport)`. | Provides typed dependency injection into tools, composable middleware around tool execution (for budgets), native streaming of both text deltas and tool events, automatic retry on tool input errors, and schema-validated structured outputs without vendor-locked boilerplate. |
| **`httpx` (`AsyncClient`)** | Wrapped by `TelemetryHttpClient` (`app/services/http_client.py`) and subclassed by `PrometheusClient` and `LokiClient`. | Shares a persistent async connection pool with a 10s timeout and normalizes HTTP failures, invalid JSON, and non-`"success"` API envelopes into `UpstreamTelemetryError`. |
| **PostgreSQL 17 + `pgvector` + `psycopg[binary]` v3** | Single relational + vector database (`pgvector/pgvector:pg17-trixie`). Async connections opened via `open_async_conn(..., vector=...)` in `app/db/database.py` using `dict_row` and optional `register_vector_async(conn)`. | Eliminates operating a separate vector DB for a small runbook corpus. Gives transactional consistency, partial unique indexes, `SELECT ... FOR UPDATE` row locking, `JSONB` for flexible rule/RCA payloads, and `<=>` cosine distance search in one place. |
| **`uv` + Docker (`python:3.12-slim`)** | `Dockerfile` copies `uv` from `ghcr.io/astral-sh/uv:latest` and runs `uv sync --frozen --no-dev --no-install-project`. `docker-compose.copilot.yml` runs `copilot-postgres` and `copilot-service` with healthchecks (`pg_isready`, `/health`) and mounts `backend/docs` read-only (`:ro`). | Fast, deterministic, lockfile-pinned builds with minimal runtime image size and explicit startup ordering via `condition: service_healthy`. |

### 2.2 Layered Architecture & Application Lifespan

The backend separates responsibilities into four packages under `backend/app/`:

- **`app/routers/`** — Thin HTTP/SSE adapters (`metrics`, `logs`, `incidents`, `events`, `rag`, `chat`). They validate query/body inputs, call services, and translate domain errors into HTTP status codes (`400`, `404`, `409`, `502`, `503`).
- **`app/services/`** — All domain logic, upstream clients, database stores, background workers, and AI agents.
- **`app/core/`** — Shared configuration (`config.py`), DI container (`state.py`), SSE framing (`sse.py`), and validation/parsing helpers (`validation.py`).
- **`app/db/`** — Connection helpers, schema bootstrapping (`database.py`), and SQL DDL (`schema.sql`).

#### Dependency Container (`app/core/state.py`)

Rather than importing module-level mutable singletons, `lifespan` constructs a single `AppServices` dataclass and attaches it to `app.state.services`. Routers obtain it via `get_services(request)`, and Pydantic AI agents receive the exact same instance as `deps=services` (`RunContext[AppServices]`).

#### Startup & Graceful Shutdown (`app/main.py`)

```text
Startup (lifespan enter):
  1. init_db()                        — executes schema.sql with {{EMBEDDING_DIM}} replaced
  2. Instantiate clients & services   — PrometheusClient, LokiClient, IncidentStore, EventBus,
                                        RCAScheduler, MetricsService, LogsService,
                                        IncidentDetector, RagService, ChatService
  3. rca.bind_services(services)      — breaks circular reference between store/scheduler/services
  4. app.state.services = services
  5. await rca.requeue_incomplete()   — recovers interrupted 'running' & 'pending' RCA rows
  6. asyncio.create_task(detector.run_forever())  — if settings.detector_enabled is True

Shutdown (lifespan finally):
  1. logs.request_shutdown()          — wakes all sleeping log tail streams immediately
  2. events.close()                   — enqueues None sentinel to close /api/events streams
  3. Cancel & gather detector_task
  4. await rca.shutdown()             — cancels & gathers active RCA background tasks
  5. await prom.close() & await loki.close()
```

Readiness is exposed at `GET /health`, which runs a synchronous `SELECT 1` (`check_db()`, 3s connect timeout) and returns HTTP `503` if PostgreSQL is unreachable.

### 2.3 Database Schema & Concurrency Patterns

`app/db/schema.sql` is idempotent (`CREATE EXTENSION IF NOT EXISTS vector`, `CREATE TABLE IF NOT EXISTS ...`) and interpolates `{{EMBEDDING_DIM}}` at startup from `settings.embedding_dim` (default `1536`).

#### Tables

1. **`incidents`**
   - `id BIGSERIAL PRIMARY KEY`, `route TEXT NOT NULL DEFAULT '*'`, `status TEXT` (`CHECK IN ('OPEN', 'RESOLVED')`), `severity TEXT`, `triggered_rules JSONB`, `window_start TIMESTAMPTZ`, `window_end TIMESTAMPTZ`, `opened_at TIMESTAMPTZ`, `resolved_at TIMESTAMPTZ`, `rca_status TEXT` (`CHECK IN ('pending', 'running', 'done', 'failed')`), `rca_json JSONB`.
   - Partial unique index: `CREATE UNIQUE INDEX IF NOT EXISTS uq_open_incident_route ON incidents (route) WHERE status = 'OPEN';` — enforces **at most one `OPEN` incident per route** at the database level while allowing unlimited `RESOLVED` historical incidents for the same route.

2. **`chat_messages`**
   - `id BIGSERIAL PRIMARY KEY`, `session_id TEXT NOT NULL`, `role TEXT` (`CHECK IN ('user', 'assistant')`), `content TEXT NOT NULL`, `created_at TIMESTAMPTZ`.
   - Composite index: `idx_chat_session ON chat_messages (session_id, id)` — makes recent-window session history queries index-only ordered scans.

3. **`doc_chunks`**
   - `id BIGSERIAL PRIMARY KEY`, `source TEXT NOT NULL`, `heading TEXT NOT NULL DEFAULT ''`, `content TEXT NOT NULL`, `embedding vector({{EMBEDDING_DIM}}) NOT NULL`, `UNIQUE (source, heading)`.

#### SQL Concurrency & State-Machine Safeguards

- **Idempotent incident creation (`IncidentStore.create_incident`)** — Uses `INSERT ... ON CONFLICT (route) WHERE status = 'OPEN' DO NOTHING RETURNING *`. If the insert conflicts, it queries and returns the existing `OPEN` row with `created=False`, retrying up to twice to handle a simultaneous resolve race.
- **Locked rule attachment (`IncidentStore.append_triggered_rules`)** — Wraps the read-modify-write inside `SELECT ... WHERE id = %s AND status = 'OPEN' FOR UPDATE`, deduplicates by `rule` name, and updates `triggered_rules` and escalated `severity` atomically.
- **Conditional RCA transitions** —
  - `start_rca()`: `WHERE id = %s AND rca_status = 'pending'`, locking `window_start`/`window_end` via `COALESCE(window_start, %s)` so pre-existing windows are never overwritten.
  - `update_rca_status()`: accepts `expected_statuses` (`AND rca_status = ANY(%s)`) so late/stale workers cannot clobber a newer retry or already-completed state.
  - `reset_rca_for_retry()`: only resets rows where `rca_status IN ('failed', 'done')`, preventing double-queued retries.
  - `get_incomplete_rca()`: atomically flips interrupted `'running'` rows back to `'pending'` (`RETURNING id`), then fetches all `'pending'` rows ordered by `opened_at ASC`.
- **Atomic runbook replacement (`RagService.ingest_runbooks`)** — Executes `DELETE FROM doc_chunks` followed by `executemany INSERT` inside a single `conn.transaction()` so concurrent readers never observe an empty or partially indexed knowledge base.

### 2.4 Telemetry Query Layer — Prometheus Metrics & Loki Logs

#### Prometheus (`app/services/prometheus.py`, `app/services/metrics_service.py`, `app/core/validation.py`)

- **Whitelisted PromQL Templates** — `build_promql()` formats predefined templates in `_QUERY_TEMPLATES` (`request_count`, `throughput`, `p50_latency`, `p95_latency`, `p99_latency`, `error_5xx_count`, `error_rate`, `circuit_breaker`, `circuit_breaker_window`, `rate_limit_rejections`, `configured_routes`, `configured_routes_window`) using configured metric names:
  - `spring_cloud_gateway_requests_seconds_count`
  - `spring_cloud_gateway_requests_seconds_bucket`
  - `resilience4j_circuitbreaker_state`
  - `gateway_ratelimit_rejected_total`
  - `gateway_route_info`
- **Injection Prevention** — `validate_route()` enforces `^[A-Za-z0-9_-]+$`, and `parse_window()` enforces `^(\d+)(s|m|h)$` with a 24-hour maximum. No arbitrary PromQL is accepted from users or the LLM.
- **Fault-Tolerant Overview (`MetricsService.overview`)** — Fires all 6 public metric queries plus `fetch_configured_routes()` concurrently via `asyncio.gather(..., return_exceptions=True)`. Individual query failures are recorded in `overview.errors` rather than failing the whole response; HTTP `502` (`UpstreamTelemetryError`) is raised only if *all 6* queries fail.
- **Route Discovery** — Queries `gateway_route_info == 1` first; if empty, falls back to `/api/v1/label/routeId/values` scoped to `spring_cloud_gateway_requests_seconds_count` over the past 24 hours.
- **Unit & Circuit-Breaker Normalization** — Latency histograms are scaled from seconds to milliseconds (`scale=1000.0`). Circuit-breaker names are mapped to routes via `settings.circuit_breaker_route_map` (default `{"SERVICE-A": "CIRCUIT-BREAKER"}`). When multiple states report `1`, `_CB_STATE_PRIORITY` picks the worst state (`OPEN`/`FORCED_OPEN` = 4 > `HALF_OPEN` = 3 > `DISABLED`/`METRICS_ONLY` = 2 > `CLOSED` = 1).
- **Range Queries (`MetricsService.range_query`)** — Calls `/api/v1/query_range` with a fixed `step="15s"` and converts `[unix_ts, raw_val]` pairs into UTC ISO-8601 `MetricPoint` arrays.

#### Loki (`app/services/loki.py`, `app/services/logs_service.py`)

- **LogQL Builder (`LogFilter.to_logql`)** — Scopes queries to `{container="api-gateway"}` (escaping quotes and backslashes).
  - For *level-only* filters, it matches both structured JSON (`__error__="" and level="<LVL>"`) and unstructured fallback lines (`__error__!="" and detected_level="<lvl>"`).
  - For *route* or *status* filters, it enforces `| json | __error__=""` and expands status classes like `5xx` into regex `status=~"5[0-9]{2}"`.
- **Stream Parsing (`parse_loki_streams`)** — Converts Loki nanosecond epoch timestamps to UTC ISO-8601 (`ns_to_iso`), parses JSON lines with alias resolution (`route`/`routeId`, `latencyMs`/`latency_ms`/`durationMs`, `requestId`/`request_id`/`X-Request-Id`, `logger_name`/`logger`), falls back to Loki's `detected_level` label (normalizing `WARNING` → `WARN`, `CRITICAL` → `FATAL`), and sorts strictly by integer nanosecond timestamp.
- **Historical Search (`LogsService.search_logs`)** — Accepts either a relative `window` (default `15m`) or explicit ISO-8601 `start`/`end` (max 7-day range), `limit` 1..500, and `direction` (`backward` or `forward`).
- **Live Tail (`LogsService.tail_logs`)** — Polls `/loki/api/v1/query_range` in `forward` order every `2.0s` (`logs_stream_batch_limit = 100`) instead of maintaining brittle Loki WebSocket connections:
  - Advances cursor strictly to `int(entries[-1].timestamp_ns) + 1` to avoid duplicate lines.
  - Emits each entry's `timestamp_ns` as the SSE `id:` field so reconnecting clients resume cleanly via `Last-Event-ID` (exclusive `+1ns`) or `since` (clamped/validated within 24h past and 60s future skew; default 30s initial lookback).
  - Caps idle lookback at 300s (`_MAX_IDLE_LOOKBACK_NS`) so quiet streams don't repeatedly scan stale ranges.
  - Emits `status` error/recovery frames on transient Loki failures without dropping the SSE stream, sends `: keepalive` after `15.0s` of inactivity, and exits immediately when `_shutdown_event` is set.

### 2.5 Deterministic Incident Detection Engine (`app/services/detector.py`)

`IncidentDetector` runs inside `run_forever()`, catching and logging any unexpected exception per cycle and sleeping `max(0.5, detector_interval_seconds - elapsed)` so one failed tick never kills monitoring.

```mermaid
flowchart TD
    TICK["Tick every 15s (run_once)"] --> GATHER["Concurrent Fetch: Prometheus freshness, Loki counts (1m), open incidents"]
    GATHER --> FRESH{"Prometheus fresh (age <= 60s)?"}
    FRESH -- "Yes" --> PROMQ["Concurrent PromQL: request_count, error_rate, p99_latency, circuit_breaker, configured_routes"]
    FRESH -- "No" --> EMPTY["Metric vectors = None"]
    PROMQ --> ALERT["Update telemetry_missing flag (emit telemetry.missing / telemetry.restored)"]
    EMPTY --> ALERT
    ALERT --> EVAL["Evaluate 4 tri-state rules per route (breach / healthy / unknown)"]
    EVAL --> BREACH{"Rule streak >= 3 consecutive breaches?"}
    BREACH -- "No" --> RESOLVE{"Open incident, all triggered rules healthy for 4 ticks, telemetry OK?"}
    BREACH -- "Yes, no OPEN incident" --> CREATE["Create OPEN incident in Postgres (window = first_breach - 5m .. now)"]
    CREATE --> PUBOPEN["Publish incident.opened SSE + rca.schedule(incident.id)"]
    BREACH -- "Yes, OPEN exists and new rule" --> APPEND["Append rule (FOR UPDATE), escalate severity, publish incident.updated"]
    APPEND --> RESOLVE
    RESOLVE -- "Yes" --> AUTORES["Resolve incident in Postgres + publish incident.resolved"]
    RESOLVE -- "No" --> DONE["Update last_routes and last_check_at"]
    AUTORES --> DONE
    PUBOPEN --> DONE
```

#### Key Mechanics

- **Freshness & Missing Telemetry Guard** — `_check_prometheus_freshness()` queries `up{job="api-gateway"}` and `timestamp(up{job="api-gateway"} == 1)` concurrently. It flags `prometheus_unreachable`, `gateway_metrics_missing`, `gateway_target_down`, or `gateway_metrics_stale` (sample age `> detector_stale_seconds`, default `60s`), and separately records `loki_unreachable` if Loki fails. State transitions trigger edge-based `telemetry.missing` / `telemetry.restored` SSE events without ever calling the LLM.
- **4 Detection Rules** (evaluated over `detector_window = "1m"`):

  | Rule | Breach Condition | Traffic / Availability Guard |
  | --- | --- | --- |
  | `error_rate` | 5xx ratio `> 0.05` (5%) | Requires `request_count >= 20`, else `unknown` |
  | `p99_latency` | P99 `> 1000.0` ms | Requires `request_count >= 20`, else `unknown` |
  | `circuit_breaker` | `OPEN` or `FORCED_OPEN` | `CLOSED` → `healthy`; `HALF_OPEN` or missing → `unknown` |
  | `error_logs` | `> 10` `ERROR` logs in Loki | Distinguishes zero-error traffic from silent routes (see below) |

  **Silent-log distinction**: `LogsService.query_error_counts_by_route()` runs two parallel LogQL `count_over_time` queries — total logs grouped by route and `ERROR` logs grouped by route. Routes present in total logs with zero errors get `0.0` (`healthy`), whereas routes absent from both queries remain absent and evaluate to `unknown` (`no_traffic_silent_logs`).

- **Tri-State Semantics** — Every rule returns `breach`, `healthy`, or `unknown`. Missing telemetry, empty query results, or low traffic always produce `unknown` — never `healthy`.
- **Hysteresis (Anti-Flapping)** —
  - `_breach_streaks[(route, rule)]` tracks `(count, started_at)`. A rule becomes eligible only at `count >= detector_breach_consecutive` (`3` ticks = ~45s).
  - `_resolve_streaks[route]` increments only when `not telemetry_missing` **and** every rule recorded in `incident.triggered_rules` is `healthy`. Any `unknown` or `breach` resets it to `0`. Auto-resolution triggers at `detector_resolve_consecutive` (`4` ticks = ~60s).
- **Severity & Deduplication** — `compute_severity()` assigns `SEV1` if `circuit_breaker` or `error_rate` triggered *or* `>= 2` rules are active; otherwise `SEV2`. Secondary rules breaching on an already-open route are appended (`incident.updated`) and can escalate `SEV2` → `SEV1` without creating a new incident or triggering another RCA.
- **Evidence Window Initialization** — `window_start = min(first_breach) - 5 minutes`, `window_end = now`.
- **Manual Resolution** — `resolve_incident()` marks the row `RESOLVED`, clears in-memory breach/resolve streaks via `reset_route_streaks(route)`, and broadcasts `incident.resolved`.

### 2.6 In-Memory Event Bus & SSE Infrastructure

`EventBus` (`app/services/events.py`) keeps a `set` of per-subscriber bounded `asyncio.Queue(maxsize=100)` instances. If a slow client's queue fills, `_enqueue()` drops the oldest item (`get_nowait()`) before inserting the newest event, ensuring stalled browser tabs never block the detector or grow memory unbounded.

`GET /api/events` (`app/routers/events.py`) uses `app/core/sse.py`:
- Immediately sends a `connected` event carrying the current `telemetry_missing` boolean and `reasons` list so newly loaded tabs sync state without waiting for the next detector tick.
- Emits `: keepalive\n\n` every `15.0s` of idle time.
- Sets `Cache-Control: no-cache`, `Connection: keep-alive`, and `X-Accel-Buffering: no` (disabling reverse-proxy buffering).
- Unsubscribes cleanly in `finally` on disconnect or shutdown.

Published event types: `connected`, `incident.opened`, `incident.updated`, `incident.rca_ready`, `incident.resolved`, `telemetry.missing`, `telemetry.restored`.

### 2.7 Runbook RAG Pipeline (`app/services/rag_service.py`, `backend/docs/rag/`)

The knowledge base consists of 6 Markdown files under `backend/docs/rag/`: `5xx-spike.md`, `circuit-breaker-open.md`, `downstream-latency-5xx.md`, `gateway-architecture.md`, `high-latency.md`, and `rate-limit-429.md`.

- **Heading-Aware Chunking (`chunk_markdown`)** — Splits documents on `## ` headings while tracking fenced code blocks (` ``` `) so shell/config comments starting with `##` inside code blocks are never treated as section boundaries. Prepends the document's `# Title` to every chunk to preserve document-level context during embedding.
- **Embedding & Validation** — Uses `Embedder(GoogleEmbeddingModel(settings.embedding_model))` with `EmbeddingSettings(dimensions=settings.embedding_dim)`. Verifies each returned vector matches `settings.embedding_dim` before wrapping it in `pgvector.Vector`.
- **Transactional Ingestion (`POST /api/rag/ingest`)** — Replaces `doc_chunks` inside a single DB transaction (`DELETE` + `executemany INSERT`). Returns `{files_processed, chunks_stored, sources}`.
- **Semantic Retrieval (`search_runbooks`)** — Embeds the query via `embed_query()` and runs cosine similarity search in PostgreSQL:
  ```sql
  SELECT source, heading, content, 1 - (embedding <=> %s) AS score
  FROM doc_chunks
  ORDER BY embedding <=> %s
  LIMIT %s
  ```
  Defaults to `top_k = 3` (`rag_default_top_k`) and rounds scores to 4 decimal places.

### 2.8 Read-Only Tool Layer & Budget Guardrails (`app/services/tools.py`, `app/services/llm.py`)

`tools.py` uses a **dual-layer design**:
- Pure `fetch_*` coroutines perform validation, upstream queries, and payload compaction. They are called directly by `RCAScheduler._prefetch_evidence()` without LLM overhead.
- Thin `RunContext[AppServices]` tool wrappers (`COPILOT_TOOLS`) expose docstrings and typed schemas to Pydantic AI, catching `ToolInputError` and raising `ModelRetry` so the model can self-correct malformed timestamps or route names.

| Tool | Inputs | Source | Compaction & Safety Bounds |
| --- | --- | --- | --- |
| `get_gateway_overview` | `start`, `end` | Prometheus | 8 concurrent summary queries evaluated at `time=end` over `duration_seconds` (max 24h). |
| `get_latency_percentiles` | `route`, `start`, `end` | Prometheus | P50/P95/P99 summary + adaptive buckets (~20 target buckets, min 15s step, min 60s window). |
| `get_error_rate` | `route`, `start`, `end` | Prometheus | 5xx count, total requests, clamped `[0, 1]` error rate + adaptive buckets (absent 5xx with traffic → `0.0`). |
| `get_circuit_breaker_states` | `start`, `end` | Prometheus | Adaptive sampling (~120 target samples). When `step > 15s`, uses `max_over_time(...[step]) == 1` plus an exact endpoint query so brief trips aren't missed, then compresses runs of equal states into `{state, start, end}` intervals (`_compress_cb_history`). |
| `search_logs` | `start`, `end`, `route?`, `level?`, `limit=50` | Loki | Hard-clamps `limit` to `1..100` (sets `capped=True` if higher requested) and truncates each `message` to 500 chars. |
| `search_runbooks` | `query` | `pgvector` | Top-k semantic cosine search (`rag_default_top_k = 3`). |

#### Tool-Call Budget Enforcement (`BudgetedToolset` in `app/services/llm.py`)

`prepare_budgeted_run()` wraps `FunctionToolset(COPILOT_TOOLS)` inside a stateful `BudgetedToolset(WrapperToolset[AppServices])` with `UsageLimits(request_limit=max_calls + 4)`:
- Chat limit: `chat_max_tool_calls = 10`
- RCA limit: `rca_max_tool_calls = 6`

Every call increments `calls_used`. Once `budget.exhausted` is `True`:
1. Any further tool call immediately returns `ToolResult(has_data=False, error="Tool call limit reached...")`.
2. Dynamic `model_settings` switches to `ModelSettings(tool_choice="none")`.
3. Dynamic `instructions` appends a synthesis prompt (`_SYNTHESIS_PROMPT` / `_RCA_SYNTHESIS_PROMPT`).

This ensures the model always terminates cleanly by synthesizing gathered evidence instead of looping or crashing on a limit exception.

### 2.9 Interactive Streaming Chat Orchestrator (`app/services/chat_service.py`, `chat_store.py`, `routers/chat.py`)

```mermaid
sequenceDiagram
    participant UI as Frontend ChatDrawer
    participant RT as POST /api/chat
    participant CS as ChatService
    participant DB as copilot-postgres
    participant AI as Pydantic AI (Gemini)
    participant TL as COPILOT_TOOLS

    UI->>RT: {message, session_id?}
    RT->>CS: prepare_turn(session_id)
    CS->>DB: SELECT last 20 chat_messages
    DB-->>CS: recent_records
    Note over RT,CS: Validates LLM_API_KEY & DB before opening SSE (HTTP 503 on failure)
    RT-->>UI: 200 text/event-stream
    CS->>AI: agent.run_stream_events(message, history, instructions, BudgetedToolset)
    loop Streaming Events (90s timeout)
        AI-->>CS: FunctionToolCallEvent
        CS-->>UI: event: tool_call {tool, args}
        AI->>TL: Execute read-only tool
        TL-->>AI: Compact ToolResult
        AI-->>CS: FunctionToolResultEvent
        CS-->>UI: event: tool_result {tool, has_data, error}
        AI-->>CS: PartStartEvent / PartDeltaEvent (TextPartDelta)
        CS-->>UI: event: token {text}
    end
    CS->>DB: INSERT user + assistant rows (save_turn)
    CS-->>UI: event: done {session_id, tool_calls_used}
```

Key design details:
- **Pre-stream validation** — `prepare_turn()` initializes the agent (verifying `LLM_API_KEY`) and loads chat history *before* returning `StreamingResponse`, so configuration or database outages return clean HTTP `503` instead of an abruptly broken SSE stream.
- **Temporal grounding** — `build_chat_instructions()` injects both current UTC time and local/configured `APP_TIMEZONE` on every turn so relative requests (*"last 15m"*) convert accurately into explicit UTC ISO-8601 tool arguments.
- **History alignment** — `_to_model_messages()` loads up to `chat_history_limit` (`20`) rows and skips any leading `assistant` row if slicing lands mid-exchange.
- **Clean multi-step streaming** — When text resumes after a tool call (`saw_tool_since_text`), the streamer inserts `\n\n` so consecutive prose blocks don't run together.
- **Safety & persistence** — Enforces `chat_timeout_seconds = 90s`, stops early on client disconnect, rejects empty model responses, and persists both user and assistant messages atomically (`ChatStore.save_turn`) only after a successful full response.

### 2.10 Automated Root Cause Analysis Pipeline (`app/services/rca_service.py`)

```mermaid
flowchart TD
    OPEN["Incident Opened (rca_status='pending')"] --> WAIT["Wait attach delay (18s from opened_at; skipped on retry / recovery)"]
    WAIT --> STILLOPEN{"Still OPEN and pending?"}
    STILLOPEN -- "No" --> FAILWAIT["Mark rca_status='failed' (skip LLM)"]
    STILLOPEN -- "Yes" --> START["start_rca(): pending to running, lock window, publish incident.updated"]
    START --> PREFETCH["asyncio.TaskGroup pre-fetch: overview, breakers, 20 ERROR logs, runbooks, route latency/error_rate"]
    PREFETCH --> ERR{"Any telemetry prefetch error?"}
    ERR -- "Yes" --> FAIL["Mark rca_status='failed', publish incident.updated"]
    ERR -- "No" --> AGENT["Budgeted Pydantic AI Agent: PromptedOutput(RCAReport), max 6 tools, retries(1,1), 90s"]
    AGENT -- "Success" --> DONE["Save rca_json, rca_status='done', publish incident.rca_ready"]
    AGENT -- "Timeout / Error" --> FAIL
    FAIL -. "POST /api/incidents/{id}/rca/retry (409 if pending/running)" .-> START
    DONE -. "Manual retry (same window)" .-> START
```

Each phase solves a specific operational problem:
1. **Attach delay (`rca_attach_delay_seconds = 18s`)** — Lets cascading secondary rules (e.g., latency → 5xx → circuit breaker) attach before RCA runs, reducing redundant LLM work and giving the model the complete failure picture.
2. **Immutable evidence window** — `start_rca()` locks `window_start` and `window_end` via `COALESCE`. Retries always analyze the *original* incident window rather than drifting into recovery data.
3. **Parallel deterministic pre-fetch** — `asyncio.TaskGroup` executes up to 6 `fetch_*` calls concurrently (overview, circuit-breaker history, up to `rca_prefetch_log_limit = 20` `ERROR` logs, semantic runbook lookup seeded with route + `_RULE_QUERY_HINTS`, plus route-specific latency and error rate when `route != '*'`). Missing/failing telemetry raises `RCAPrefetchError` and aborts cleanly to prevent hallucinated root causes; missing runbooks do *not* abort RCA and instead attach an explicit `runbooks_note` telling the model not to invent procedures.
4. **Structured output (`RCAReport`)** — Enforced via `PromptedOutput(RCAReport)` with `summary`, `severity` (`SEV1` | `SEV2` | `SEV3` | `unknown`), `likely_cause`, `evidence[]`, and `recommended_steps[]`, allowing up to `AgentRetries(tools=1, output=1)` inside a `90s` `asyncio.timeout`.
5. **Failure isolation, retry & crash recovery** — Failures mark `rca_status='failed'` while keeping the incident visible. `POST /api/incidents/{id}/rca/retry` rejects active/`pending`/`running` jobs with HTTP `409` and re-schedules with `skip_wait=True`. On startup, `requeue_incomplete()` resets any interrupted `'running'` rows back to `'pending'` and re-schedules them immediately (`skip_wait=True`).

---

## 3. Frontend (Concise & To the Point)

### 3.1 Tech Stack

| Technology | Why & How |
| --- | --- |
| **React 19 (JSX)** | Lightweight SPA for a 4-tab ops console; local state + custom hooks avoid Redux or client-side routing overhead. |
| **Vite 8** | Fast dev/build toolchain. `vite.config.js` validates required `FRONTEND_PORT` and `VITE_API_BASE_URL` env vars and proxies `/api` and `/health` to the backend. |
| **Tailwind CSS v4** | Utility-first styling via `@tailwindcss/vite` with class-based dark mode (`@custom-variant dark`) and a pre-render script in `index.html` to prevent theme flash. |
| **Recharts 3** | Responsive `LineChart` graphs for metrics with multi-route palettes and solid P99 / dashed P95 pairing (`src/utils/metrics.js`). |
| **`react-markdown`** | Renders Markdown in streamed chat replies, RCA reports, and runbook sections. |
| **`lucide-react` & `oxlint`** | Consistent icons and fast React/hooks linting. |

### 3.2 Architecture, API Layer & Hooks

- **State Hub (`src/App.jsx`)** — Manages the 4 tabs (`overview`, `incidents`, `logs`, `runbooks`), selected incident ID, `ChatDrawer` open/draft state, aggregated `knownRoutes`, and 30s incident polling triggered immediately whenever `incidentSignal` increments.
- **REST Client (`src/api/client.js`)** — `apiFetch()` handles JSON requests and FastAPI error extraction; `parseDetectorStatus()` normalizes detector payloads into rule rows and telemetry alert state.
- **SSE Client (`src/api/sse.js`)** — Uses native `EventSource` for `GET /api/events` and `GET /api/logs/stream`. For `POST /api/chat`, it uses `fetch()` + `ReadableStream` (`TextDecoder` + `\n\n` frame splitter) because `EventSource` only supports `GET`, wired to `AbortController` for mid-stream cancellation.
- **Hooks (`src/hooks/`)**:
  - `useEvents.js`: Pairs `/api/events` SSE with 10s `/api/detector/status` polling to drive `TelemetryBanner`, 8s auto-dismissing `ToastContainer` alerts, and `incidentSignal`.
  - `usePolling.js`: Prevents overlapping in-flight fetches and drops stale responses via `requestIdRef`.
  - `useTheme.js`: Syncs dark/light preference to `localStorage` (`copilot-theme`).

### 3.3 Dashboard Views

- **Chrome (`Header`, `TelemetryBanner`, `ToastContainer`)** — Top nav with live SSE badge and open-incident count; sticky warning banner on missing/stale telemetry; clickable toasts jumping directly to opened or RCA-ready incidents.
- **`OverviewTab`** — Route filter, `5m`/`15m`/`1h`/`6h` window switcher, 5 KPI cards, 4 Recharts graphs (10s polling), and a collapsible Detector Rules & Circuit Breakers panel.
- **`IncidentsTab`** — Filterable (`ALL` / `OPEN` / `RESOLVED`) master-detail view showing triggered rules, live RCA status (`pending`/`running`/`done`/`failed`) and report, **Resolve** (with inline confirm), **Retry RCA** (handles `409` conflicts), and **Ask Copilot** (pre-fills and opens `ChatDrawer`).
- **`LogsTab` (`LiveLogsTab` & `QueryLogsTab`)** — Live SSE tail (500-line cap, pause with buffering, jump-to-latest) and historical Loki query (relative presets or local datetime range up to 7 days, `AbortController`), sharing `LogFilterControls` and expandable `LogEntryRow`.
- **`RunbooksTab`** — Groups indexed `doc_chunks` by Markdown file with instant client-side search and a **Re-ingest Runbooks** button.
- **`ChatDrawer`** — Slide-over dialog (`inert` background lock, Escape-to-close) persisting `session_id` in `localStorage`, loading history on mount, showing live tool-call pills while streaming Markdown tokens, and supporting **Stop** and **New Chat**.

---

## 4. Fault Injection Evaluation & AI RCA Limitations

An evaluation benchmark for `CopilotService` (for example, *"correct cause in 27/30 injected faults, 0 false alarms in 10 healthy runs, median 9s detection to diagnosis"*) tests three distinct properties: root-cause attribution accuracy across fault types, false-positive suppression under normal/noisy traffic, and end-to-end RCA latency.

### 4.1 Injected Fault Taxonomy (30-Fault Suite & 10 Healthy Baselines)

A 30-fault suite spans 6 fault families (~4–6 variants each across routes, severities, and endpoints), combining `ServiceA`'s built-in fault endpoints (`ServiceA/.../DemoController.java`) with container and dependency chaos:

| Category | Example Injected Faults (~30 total) | Trigger Mechanism in This Stack |
| --- | --- | --- |
| **1. Downstream 5xx Errors (5–6)** | Unhandled `500`, `502`, `503`, `504` bursts; partial/flaky 5xx (`10%`, `30%`, `60%`); single-endpoint 5xx mixed with healthy traffic on the same route | `ServiceA` `/500Error`, `/fail?status=500\|502\|503\|504`, `/fail/flaky?rate=0.3` |
| **2. Downstream Latency (5–6)** | Moderate steady latency (`1200–1800ms`, under the `2s` timeout); severe latency (`2500–5000ms`, triggers `TimeLimiter`); bimodal/tail latency (`P50` normal, `P99 > 1000ms`); `ServiceB` latency on `/data` | `ServiceA` `/slow?ms=1500`, `/slow?ms=2500`, `/slow/random?minMs=200&maxMs=3000`, or `tc netem delay` on `service-b` |
| **3. Circuit Breaker Cascades (4)** | Breaker tripped by high 5xx rate (`> 80%`); breaker tripped by `> 2s` timeouts; `FORCED_OPEN` override; breaker tripping under `POST`/`PUT` traffic (hitting `405` fallback) | Sustained `/fail` or `/slow?ms=3000` (100+ calls), or forcing breaker state |
| **4. Infrastructure & Dependency Outages (6)** | `api-gateway-redis` stopped/paused or auth mismatch; `api-gateway-postgres` stopped/paused (breaks `auth-service`); `discovery-service` (Eureka) down or `service-a` deregistered; `service-a` container killed/OOM | `docker compose stop/pause` on `api-gateway-redis`, `api-gateway-postgres`, `service-a`, `auth-service`, `discovery-service` |
| **5. Resource Contention & Gateway Self-Faults (4)** | CPU throttling on `api-gateway` or `auth-service` (BCrypt saturation); memory/GC pauses; `service-a` thread-pool exhaustion; gateway network jitter | `docker update --cpus` / `stress-ng` / `tc netem` on `api-gateway`, `auth-service`, `service-a` |
| **6. Compound / Multi-Factor Faults (5)** | Fast `502`/`503` + retry backoff breaching both `error_rate` and `p99_latency`; `429` rate-limit storm alongside moderate latency; simultaneous faults on `SERVICE-A` and `Auth-Public-Service`; short transient spike recovering mid-RCA | Combine `/fail?status=502` (triggers `FilterChainConfig.java` 3x retries) with high-RPS single-user bursts |

The **10 healthy baseline runs** (targeting `0` false alarms) cover steady normal traffic, idle/low traffic (`< 20` req/min), brief single-scrape blips shorter than the 3-check hysteresis (`45s`), expected `401`/`403` auth errors, legitimate `429` rate-limit bursts, and normal BCrypt login load staying below `P99 = 1000ms`.

### 4.2 Faults That Cause Incorrect AI Root Cause Detection (and Why)

RCA misdiagnoses (the failing cases in a 27/30 score) rarely occur on isolated single-symptom faults. They happen when distinct root causes collapse into identical gateway telemetry or when the evidence pipeline omits the differentiating signal:

1. **`api-gateway-redis` failure misdiagnosed as a `service-a` 500 error**
   - When `RequestRateLimiter` fails on Redis, `GlobalLoggingFilter.handleGatewayError()` logs `event="gateway_exception"` with the Redis exception **without a `route` field**, while `logRequestSummary()` logs a separate `event="gateway_5xx_error"` line *with* `route="SERVICE-A"` and `status=500` (no exception message).
   - `RCAScheduler._prefetch_evidence()` (`app/services/rca_service.py`) queries Loki filtered by `route=clean_route` and `level="ERROR"`, silently excluding the `gateway_exception` line.
   - Additionally, `parse_loki_streams()` (`app/services/logs_service.py`) and `ToolLogEntry` (`app/services/tools.py`) drop `targetUri`, `clientIp`, and `serviceError`, even though `docs/rag/5xx-spike.md` instructs the model to check `targetUri` to separate gateway filter errors (`none`) from downstream `500`s. Unless the agent calls `search_logs(route=None, level="ERROR")`, it blames `service-a`.

2. **Multi-hop downstream ambiguity (`ServiceB` vs. `ServiceA`, `api-gateway-postgres` vs. `AuthService`)**
   - Grafana Alloy (`config.alloy`) scrapes metrics only from `api-gateway` and ships Docker stdout logs only from `/api-gateway`; downstream services emit neither Prometheus metrics nor Loki logs to `CopilotService`.
   - When `service-b` slows down `/data` or `api-gateway-postgres` stalls `auth-service`, gateway telemetry only identifies the first-hop route (`SERVICE-A` or `Auth-Public-Service`). LLMs tend to exhibit specificity bias and over-attribute the fault to the first-hop service instead of reporting `"insufficient evidence"` for deeper hops.
   - *(Related blind spot: stopping `service-b` completely triggers `ServiceBFallback`, which returns HTTP `200`, making the outage invisible at the gateway.)*

3. **Slow downstream (`> 2000ms`) tripping `CIRCUIT-BREAKER` — symptom confused with cause**
   - Calls exceeding `TimeLimiterConfig.timeoutDuration = 2s` (`CircuitBreakerConfig.java`) are aborted and routed to `FallbackController` (`503`). Once `80%` fail, `CIRCUIT-BREAKER` opens and rejects calls fast (`5–20ms`) with `503`.
   - After `3 × 15s` detection hysteresis plus `18s` attach wait, `_prefetch_evidence()` fetches the `20` most recent (`direction="backward"`) `ERROR` logs — which are now exclusively fast `503` fallback entries. The onset `>= 2000ms` timeout logs are pushed out of the top-20 slice, causing the AI to diagnose *"circuit breaker open"* (symptom) or *"Service A down / missing in Eureka"* instead of downstream latency exceeding the `2s` timeout.

4. **Fast `502`/`503` errors amplified by retries misdiagnosed as downstream slowness**
   - `FilterChainConfig.java` retries `GET`/`PUT` up to `3` times on `502`/`503`/`504` (`100ms`–`1s` exponential backoff). Fast `5ms` upstream `502`/`503` responses accumulate `~700–1400ms` of gateway retry wait, breaching both `error_rate` and `p99_latency`.
   - Because Spring Cloud Gateway's built-in `Retry` filter does not emit Resilience4j retry counters to Prometheus, the AI can misattribute the `p99_latency` breach to downstream CPU/thread saturation rather than retry backoff amplification.

5. **Moderate latency (`1000ms < latency < 2000ms`) returning `200` — zero pre-fetched logs**
   - A fault such as `/slow?ms=1500` breaches `p99_latency > 1000ms` without hitting the `2s` `TimeLimiter`, so requests return HTTP `200` and are logged at `level="INFO"`.
   - `_prefetch_evidence()` only fetches `level="ERROR"` logs (`0` rows returned), and Prometheus queries (`app/services/metrics_service.py`) aggregate by `routeId` rather than `path`. Unless the agent proactively calls `search_logs(level="INFO")`, it lacks endpoint-level evidence and may guess the wrong endpoint or blame `ServiceB`.

6. **`503` cause collapse (`service-a` crash vs. Eureka missing vs. upstream `503` vs. `FORCED_OPEN`)**
   - `metrics_service.py` aggregates all `5xx` statuses (`httpStatusCode=~"5.."`) rather than separating `500`/`502`/`503`/`504`, and `CopilotService` has no tool to query Eureka (`/eureka/apps`) or container status (`docker ps`).
   - Once `CIRCUIT-BREAKER` opens, a killed `service-a` container, an Eureka registration gap, an explicit `/fail?status=503` response, and a forced-open breaker all produce nearly indistinguishable `503` signatures at the gateway.

7. **Missing metrics, `WARN`-only signals, and RAG retrieval bias**
   - **Unemitted 429 counter:** `APIGatewayService` does not increment `gateway_ratelimit_rejected_total` (documented in `docs/rag/rate-limit-429.md`), and `429` responses log at `WARN`, leaving concurrent rate-limiting invisible in both `get_gateway_overview` and `ERROR` log prefetch.
   - **Non-`GET` breaker fallback (`405`):** `FallbackController.java` only maps `@GetMapping("/message")`, so `POST`/`PUT` fallbacks return HTTP `405` (`WARN`), which an AI can misclassify as a client or routing error.
   - **Runbook anchoring bias:** The sample template `docs/rag/downstream-latency-5xx.md` remains alongside the real runbooks in `backend/docs/rag/`. With `rag_default_top_k = 3`, retrieving generic chunks can bias the LLM toward a documented runbook cause (e.g., `ServiceA -> ServiceB`) even when the injected fault is an unindexed infrastructure issue.

### 4.3 Benchmark Calibration Notes

- **Detection-to-diagnosis latency (`9s` target vs. current config):** `app/core/config.py` defaults to `rca_attach_delay_seconds = 18.0`, meaning wall-clock time from `incident.opened` to `incident.rca_ready` is currently `>= 18s` plus prefetch and LLM time (`~21–27s`). Reaching a `~9s` median requires measuring specifically from `rca_status='running'` to `done`.
- **False-alarm resistance (`0` in 10 healthy runs):** `IncidentDetector` (`app/services/detector.py`) is structurally well-suited for zero false positives thanks to the `>= 20` requests/min traffic gate, tri-state `unknown` evaluation, `3`-check breach hysteresis, and exclusion of `4xx`/`429` from 5xx rules.
