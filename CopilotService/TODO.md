# AI Operations Copilot — MVP Build Plan

Minimal, end-to-end plan to add an AI-powered monitoring & troubleshooting copilot (Python + FastAPI) to the Reactive API Gateway.

**Golden rule:** the gateway only *emits* telemetry (metrics + logs). It never calls the copilot.

Legend: `[ ]` todo · **S** (hours) / **M** (1–2 days)

---

## 0. Architecture at a glance

```mermaid
flowchart LR
  subgraph Existing["Existing system (request path)"]
    CL[Clients] --> GW["API Gateway :8080"]
    GW --> SVC["Service A / B"]
  end
  GW -- "metrics: /actuator/prometheus (:8081), scraped by Alloy" --> ALLOY[Grafana Alloy]
  GW -- "JSON logs on stdout" --> ALLOY
  ALLOY -- "remote_write" --> PROM[(Prometheus)]
  ALLOY -- "push" --> LOKI[(Loki)]
  subgraph Copilot["Python AI Copilot :8090"]
    DET[Simple Detector Loop]
    TOOLS[Read-only Tools]
    ORCH["Orchestrator (FastAPI + Python AI)"]
    RAG[("pgvector RAG")]
  end
  PROM --> DET
  PROM --> TOOLS
  LOKI --> DET
  LOKI --> TOOLS
  DET --> PG[("Postgres: incidents, chat")]
  ORCH <--> LLM["LLM Provider"]
  ORCH --> TOOLS
  ORCH --> RAG
  ORCH <--> UI["React Dashboard :5173"]
```

### Core MVP decisions
- **Alloy = the only collector.** It scrapes gateway metrics and reads container stdout logs, then forwards them.
- **Prometheus = metrics store, Loki = log store.** Prometheus only receives (remote write); it does not scrape the gateway. Copilot queries both via HTTP and doesn't store raw telemetry.
- **Separate Python service (`CopilotService/`):** FastAPI on port `8090`, completely off the gateway request path.
- **Deterministic detection, AI explanation:** Simple Python threshold rules on metrics and error logs open incidents; the LLM explains them and answers chat questions.
- **Read-only, bounded tools:** The LLM calls fixed Python functions (no raw PromQL/LogQL generation, no mutations).

---

## 1. Phase 0 — Verify existing stack — S

- [✅] Run `docker-compose up --build -d` and confirm Gateway (`:8080`) + Service A/B work.
- [✅] Check `http://localhost:8080/actuator/prometheus` (or management port) to see what gateway & Resilience4j metrics are already exposed.

---

## 2. Phase 1 — Gateway telemetry prep — S/M

Goal: expose clean metrics and JSON logs from the gateway so Alloy can collect them.

### Metrics
- [✅] Ensure `micrometer-registry-prometheus` is in `APIGatewayService` and `/actuator/prometheus` is exposed on a separate management port (`management.server.port=8081`).
- [✅] Enable histogram buckets for gateway HTTP request timers (so Prometheus can compute P95/P99 with `histogram_quantile`).
- [✅] Confirm Resilience4j circuit-breaker & retry metrics are exported (`resilience4j-micrometer`).
- [✅] Add 1–2 custom counters if missing (e.g., `gateway_ratelimit_rejected_total` where 429s happen).

### Logs
- [✅] Enable Spring Boot structured JSON console logging (`logging.structured.format.console=logstash` or `ecs`).
- [✅] Ensure the Global Logging Filter logs: timestamp, level, `X-Request-Id`, route id, method, path, status, latency ms.
- [✅] Log circuit-breaker state transitions and rate-limit rejections so Loki captures them.

### Test failure endpoints (in Service A/B)
- [✅] Add simple `/slow?ms=2000` and `/fail` endpoints to Service A/B so you can trigger real incidents later.
- [✅] Add `/500Error` endpoint for server error with logs
---

## 3. Phase 2 — Observability infra (`docker-compose.copilot.yml`) — S/M

Create `Observability/` (`prometheus.yml`, `loki-config.yml`, `alloy/config.alloy`) and a `docker-compose.copilot.yml` override:
- [✅] **Prometheus** (host port `9091`) as the metrics store, started with `--web.enable-remote-write-receiver` (no gateway scrape job).

- [✅] **Loki** (port `3100`) with local filesystem storage.
- [✅] **Grafana Alloy** collecting both signals:
  - [✅] Metrics: `prometheus.scrape` (`job_name = "api-gateway"`, gateway `:8081`, path `/actuator/prometheus`, every 10–15s) → `prometheus.remote_write` to `http://prometheus:9090/api/v1/write`.
  - [✅] Logs: `loki.source.docker` (Docker socket mounted) → `loki.write` to Loki.

- [✅] **pgvector Postgres** (host port `5433`, e.g., `pgvector/pgvector:pg16`) for copilot incidents, chat history, and RAG vectors.
- [✅] Verify: Prometheus UI (`:9091`) shows `up{job="api-gateway"} == 1` (delivered through Alloy) and Loki (`:3100`) receives gateway JSON logs.

---

## 4. Phase 3 — Python Copilot skeleton (`CopilotService/`) — S

Keep the structure flat and simple — no heavy boilerplate.

- [✅] Initialize `CopilotService/` with Python 3.12+, `fastapi`, `uvicorn`, `httpx`, `pydantic`, `pydantic-settings`, `psycopg[binary]`, `pgvector`, and your AI SDK (`pydantic-ai` or `openai`/`google-genai`/`litellm`).

- [✅] Env config (`.env`): `PROMETHEUS_URL`, `LOKI_URL`, `DATABASE_URL`, `LLM_API_KEY`, `LLM_MODEL`.

- [✅] Simple startup `schema.sql` (`CREATE TABLE IF NOT EXISTS ...`) for:
  - `incidents` (`id`, `route`, `status`, `severity`, `triggered_rules` (JSON: rule, observed value, threshold), `window_start`, `window_end`, `opened_at`, `resolved_at`, `rca_status` (`pending`/`running`/`done`/`failed`), `rca_json`)
  
  - Partial unique index on `incidents(route) WHERE status = 'OPEN'` (use `route='*'` if a signal has no route)
  - `chat_messages` (`id`, `session_id`, `role`, `content`, `created_at`)
  - `doc_chunks` (`id`, `source`, `heading`, `content`, `embedding vector(...)`)
  
- [✅] `GET /health` endpoint + `Dockerfile` added to `docker-compose.copilot.yml`.

---

## 5. Phase 4 — Metrics API & simple incident detector — M

### 5.1 Metrics client & endpoints
- [✅] `PrometheusClient` using `httpx.AsyncClient` (`/api/v1/query`, `/api/v1/query_range`).
- [✅] 4–5 core PromQL queries:
  - [✅] Throughput (RPS) per route
  - [✅] P95 / P99 latency per route (`histogram_quantile`)
  - [✅] 5xx error rate per route
  - [✅] Circuit-breaker state
  - [✅] Rate-limit rejections (429s)
- [✅] Endpoints: `GET /api/metrics/overview` and `GET /api/metrics/range?metric=&route=&window=`.

### 5.2 Simple detector loop
- [✅] Background `asyncio` task running every ~15s on FastAPI `lifespan`; one failed check must not kill the loop.
- [✅] All thresholds and counts below come from config:
  - [✅] **Rule 1:** 5xx error rate > 5% for a route over 1m
  - [✅] **Rule 2:** P99 latency > 1000ms for a route over 1m
  - [✅] **Rule 3:** Circuit breaker state is `OPEN` (map each breaker name to its route)
  - [✅] **Rule 4:** more than 10 `ERROR` log lines for a route in 1m (LogQL count, using the field names your JSON log format really emits)
- [✅] **Minimum traffic:** evaluate Rules 1 and 2 only if the window has at least 20 requests; otherwise the result is `unknown`.
- [✅] Each rule returns `breach`, `healthy` or `unknown`. Query errors, empty results and stale samples are `unknown`, never `healthy`.
- [✅] **Stale telemetry:** if Prometheus or Loki is unreachable, or gateway metrics stop arriving for 1m, show a "telemetry missing" alert (no LLM call). Silent logs alone are not proof of failure when there is no traffic.
- [✅] **Flapping:** open after 3 consecutive breaches; auto-resolve only after every triggered rule is `healthy` for 4 consecutive checks. `unknown` never counts towards resolving; keep manual Resolve for routes whose traffic has stopped.
- [✅] **Dedupe and grouping:** one `OPEN` incident per route. Later rules that breach are appended to `triggered_rules`, with no new incident or LLM call.
- [✅] When a new incident opens: save it to Postgres **first** (`rca_status='pending'`), push an SSE event (`GET /api/events`), then schedule RCA as a separate task so the detector never waits on the LLM.
- [✅] On startup, re-queue incidents left in `pending` or `running`.

---

## 6. Phase 5 — Live logs — S

- [✅] `LokiClient` using `httpx.AsyncClient` calling `/loki/api/v1/query_range`.
- [✅] `GET /api/logs?route=&level=&status=&limit=100` for log search/history.
- [✅] `GET /api/logs/stream` (SSE): poll Loki every 2s using the last seen timestamp and push new log lines to the UI. *(Much simpler than WebSocket tailing for an MVP.)*

---

## 7. Phase 6 — Simple RAG over runbooks — S/M

- [✅] Write 4–5 short Markdown runbooks in `docs/rag/` (e.g., `circuit-breaker-open.md`, `high-latency.md`, `5xx-spike.md`, `rate-limit-429.md`, `gateway-architecture.md`).
- [✅] Ingestion script/endpoint (`POST /api/rag/ingest`):
  - [✅] Read `.md` files, split by `##` headings into chunks.
  - [✅] Generate embeddings using your LLM/embedding provider.
  - [✅] Upsert into `doc_chunks` in `pgvector`.
- [✅] `search_runbooks(query)` function: embed query, run cosine similarity (`<=>`) in Postgres, return top 3 chunks with source filenames.

---

## 8. Phase 7 — Tools, chat orchestrator & RCA — M

### 8.1 Read-only Python tools (5–6 core tools)
Time-based tools take explicit UTC `start` and `end`, never only "last N minutes".
- [✅] `get_gateway_overview(start, end)`
- [✅] `get_latency_percentiles(route, start, end)`
- [✅] `get_error_rate(route, start, end)`
- [✅] `get_circuit_breaker_states(start, end)` (state history, not just current state)
- [✅] `search_logs(start, end, route=None, level=None, limit=50)` (hard cap at 100 lines)
- [✅] `search_runbooks(query)`

### 8.2 Chat orchestrator (`POST /api/chat`)
- [✅] System prompt: *"You are an API Gateway ops copilot. Always use tools to check real metrics/logs before answering. Cite exact values and time windows. If data is missing, say 'insufficient evidence'. Recommend fixes from runbooks."*
- [✅] Inject current UTC/local timestamp into the prompt so relative times (*"last 15m"*) work.
- [✅] Cap tool calls per turn (e.g., max 6 calls).
- [✅] Load/save recent turns from `chat_messages` by `session_id`.
- [✅] Stream response tokens back to the UI over SSE.

### 8.3 Incident RCA (background task)
- [✅] Wait ~15-20s after the incident opens so related rules can attach, then set `rca_status='running'`.
- [✅] Fix the evidence window once and store it: `window_start` = first breach − 5m, `window_end` = RCA start. Retries reuse it.
- [✅] Pre-fetch metrics, breaker state and up to 20 error logs for that window deterministically.
- [✅] Pass the triggered rules, observed values, thresholds, window, pre-fetched data and runbook chunks to the LLM.
- [✅] Tool loop capped at k calls (config, default 6). At the cap, make one final LLM call with tools disabled.
- [✅] Request JSON matching a Pydantic `RCAReport` model (`summary`, `severity`, `likely_cause`, `evidence[]`, `recommended_steps[]`); allow "insufficient evidence". Retry once if validation fails.
- [✅] Put an overall timeout on the run (e.g., 90s). On timeout or error set `rca_status='failed'`; the incident stays visible.
- [✅] On success save `rca_json`, set `rca_status='done'` and push an `incident.rca_ready` SSE event.

---

## 9. Phase 8 — Minimal React dashboard (`CopilotDashboard/`) — M

Stack: Vite + React + Javascript, Tailwind, Recharts (or simple chart lib), `react-markdown`.

- [✅] **Overview section:** 4 summary cards (RPS, Error %, P99, Open Breakers) + 2–3 time-series charts polling `/api/metrics/overview` & `/api/metrics/range`.
- [✅] **Live Logs panel:** simple scrollable list connected to `/api/logs/stream` with pause/resume and basic route/level filter.
- [✅] **Incidents panel:** list of `OPEN` / `RESOLVED` incidents, click to view the AI RCA report (`summary`, `evidence`, `recommended_steps`), a `pending` / `failed` RCA state, and a Resolve button.
- [✅] **Copilot Chat drawer/tab:** streaming markdown responses from `POST /api/chat`, plus toast notification when an incident opens.

---

## 10. Phase 9 — Basic safety & testing — S

- [✅] Keep API keys in `.env` (never committed to git; document in `SAMPLE.env`).
- [✅] Keep all tools read-only with hard caps (max log lines, max tool calls).
- [✅] End-to-end smoke test using Service A/B failure endpoints:
  - [✅] Send steady traffic (at least 20 requests/min) to `/slow?ms=2000` → one incident open 789bs → RCA suggests latency runbook.
  - [✅] Send steady traffic to `/fail` → several rules trip but only **one** incident and one RCA → ask chat *"why is service-a failing?"* → cites real metrics, logs, and runbook fix.
  - [✅] Send a few failing requests (below minimum traffic and log threshold) → no incident.
  - [✅] Stop Alloy during an open incident → "telemetry missing" alert, incident stays `OPEN`.
  - [✅] Use a wrong LLM key → incident still opens, `rca_status='failed'`.

---

## 11. MVP build order

1. **Gateway prep + Observability infra (Phases 0–2):** Use Alloy to get metrics into Prometheus and JSON logs into Loki.
2. **Python Copilot skeleton + Metrics + Detector (Phases 3–4):** Serve `/api/metrics/*` and detect incidents.
3. **Live logs + RAG + Tools + Chat/RCA (Phases 5–7):** Build the AI core and verify via `curl`/Swagger (`/docs`).
4. **React Dashboard + End-to-end test (Phases 8–9):** Wire up the UI and trigger `/slow` and `/fail` to watch it all work together.

---

## 12. Tech stack (MVP)

| Layer | Choice |
|---|---|
| Gateway telemetry | Micrometer Prometheus + Resilience4j + Spring Boot JSON logging |
| Metrics / Logs | Grafana Alloy (collector) → Prometheus (`:9091`) + Loki (`:3100`) |
| Copilot backend | Python 3.12+, FastAPI, `uvicorn`, `httpx`, Pydantic v2 |
| AI & RAG | `pydantic-ai` (or `langgraph` / provider SDK) + `pgvector` + `psycopg` |
| Database | PostgreSQL + `pgvector` (`:5433`) |
| Frontend | Vite + React + TypeScript + Tailwind + Recharts |
