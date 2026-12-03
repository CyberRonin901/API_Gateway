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
  GW -- "/actuator/prometheus (:8081)" --> PROM[(Prometheus)]
  GW -- "JSON logs on stdout" --> ALLOY[Grafana Alloy] --> LOKI[(Loki)]
  subgraph Copilot["Python AI Copilot :8090"]
    DET[Simple Detector Loop]
    TOOLS[Read-only Tools]
    ORCH["Orchestrator (FastAPI + Python AI)"]
    RAG[("pgvector RAG")]
  end
  PROM --> DET
  PROM --> TOOLS
  LOKI --> TOOLS
  DET --> PG[("Postgres: incidents, chat")]
  ORCH <--> LLM["LLM Provider"]
  ORCH --> TOOLS
  ORCH --> RAG
  ORCH <--> UI["React Dashboard :5173"]
```

### Core MVP decisions
- **Prometheus = metrics, Loki = logs.** Copilot queries them via HTTP; it doesn't store raw telemetry.
- **Separate Python service (`CopilotService/`):** FastAPI on port `8090`, completely off the gateway request path.
- **Deterministic detection, AI explanation:** Simple Python threshold rules open incidents; the LLM explains them and answers chat questions.
- **Read-only, bounded tools:** The LLM calls fixed Python functions (no raw PromQL/LogQL generation, no mutations).

---

## 1. Phase 0 — Verify existing stack — S

- [✅] Run `docker-compose up --build -d` and confirm Gateway (`:8080`) + Service A/B work.
- [✅] Check `http://localhost:8080/actuator/prometheus` (or management port) to see what gateway & Resilience4j metrics are already exposed.

---

## 2. Phase 1 — Gateway telemetry prep — S/M

Goal: expose clean metrics and JSON logs from the gateway so Prometheus and Loki can read them.

### Metrics
- [✅] Ensure `micrometer-registry-prometheus` is in `APIGatewayService` and `/actuator/prometheus` is exposed on a separate management port (`management.server.port=8081`).
- [ ] Enable histogram buckets for gateway HTTP request timers (so Prometheus can compute P95/P99 with `histogram_quantile`).
- [✅] Confirm Resilience4j circuit-breaker & retry metrics are exported (`resilience4j-micrometer`).
- [ ] Add 1–2 custom counters if missing (e.g., `gateway_ratelimit_rejected_total` where 429s happen).

### Logs
- [✅] Enable Spring Boot structured JSON console logging (`logging.structured.format.console=logstash` or `ecs`).
- [✅] Ensure the Global Logging Filter logs: timestamp, level, `X-Request-Id`, route id, method, path, status, latency ms.
- [] Log circuit-breaker state transitions and rate-limit rejections so Loki captures them.

### Test failure endpoints (in Service A/B)
- [ ] Add simple `/slow?ms=2000` and `/fail` endpoints to Service A/B so you can trigger real incidents later.

---

## 3. Phase 2 — Observability infra (`docker-compose.copilot.yml`) — S/M

Create `Observability/` (`prometheus.yml`, `loki-config.yml`, `alloy/config.alloy`) and a `docker-compose.copilot.yml` override:
- [ ] **Prometheus** (host port `9091`, since `9090` is Spring Boot Admin) scraping gateway `:8081/actuator/prometheus` every 10–15s.
- [ ] **Loki** (port `3100`) with local filesystem storage.
- [ ] **Grafana Alloy** shipping Docker container stdout logs to Loki.
- [ ] **pgvector Postgres** (host port `5433`, e.g., `pgvector/pgvector:pg16`) for copilot incidents, chat history, and RAG vectors.
- [ ] Verify: Prometheus UI (`:9091`) shows `up{job="api-gateway"} == 1` and Loki (`:3100`) receives gateway JSON logs.

---

## 4. Phase 3 — Python Copilot skeleton (`CopilotService/`) — S

Keep the structure flat and simple — no heavy boilerplate.

- [ ] Initialize `CopilotService/` with Python 3.12+, `fastapi`, `uvicorn`, `httpx`, `pydantic`, `pydantic-settings`, `psycopg[binary]`, `pgvector`, and your AI SDK (`pydantic-ai` or `openai`/`google-genai`/`litellm`).
- [ ] Env config (`.env`): `PROMETHEUS_URL`, `LOKI_URL`, `DATABASE_URL`, `LLM_API_KEY`, `LLM_MODEL`.
- [ ] Simple startup `schema.sql` (`CREATE TABLE IF NOT EXISTS ...`) for:
  - `incidents` (`id`, `rule_name`, `route`, `status`, `severity`, `opened_at`, `resolved_at`, `rca_json`)
  - `chat_messages` (`id`, `session_id`, `role`, `content`, `created_at`)
  - `doc_chunks` (`id`, `source`, `heading`, `content`, `embedding vector(...)`)
- [ ] `GET /health` endpoint + `Dockerfile` added to `docker-compose.copilot.yml`.

---

## 5. Phase 4 — Metrics API & simple incident detector — M

### 5.1 Metrics client & endpoints
- [ ] `PrometheusClient` using `httpx.AsyncClient` (`/api/v1/query`, `/api/v1/query_range`).
- [ ] 4–5 core PromQL queries:
  - [ ] Throughput (RPS) per route
  - [ ] P95 / P99 latency per route (`histogram_quantile`)
  - [ ] 5xx error rate per route
  - [ ] Circuit-breaker state
  - [ ] Rate-limit rejections (429s)
- [ ] Endpoints: `GET /api/metrics/overview` and `GET /api/metrics/range?metric=&route=&window=`.

### 5.2 Simple detector loop
- [ ] Background `asyncio` task running every ~15s on FastAPI `lifespan`:
  - [ ] **Rule 1:** 5xx error rate > threshold (e.g., 5%) for a route
  - [ ] **Rule 2:** P99 latency > threshold (e.g., 1000ms) for a route
  - [ ] **Rule 3:** Circuit breaker state is `OPEN`
- [ ] Simple dedupe: if an `OPEN` incident already exists for `(rule_name, route)`, don't create a duplicate. Auto-resolve when healthy again.
- [ ] When a new incident opens: save to Postgres, push an SSE event (`GET /api/events`), and trigger the async RCA function.

---

## 6. Phase 5 — Live logs — S

- [ ] `LokiClient` using `httpx.AsyncClient` calling `/loki/api/v1/query_range`.
- [ ] `GET /api/logs?route=&level=&status=&limit=100` for log search/history.
- [ ] `GET /api/logs/stream` (SSE): poll Loki every 2s using the last seen timestamp and push new log lines to the UI. *(Much simpler than WebSocket tailing for an MVP.)*

---

## 7. Phase 6 — Simple RAG over runbooks — S/M

- [ ] Write 4–5 short Markdown runbooks in `docs/rag/` (e.g., `circuit-breaker-open.md`, `high-latency.md`, `5xx-spike.md`, `rate-limit-429.md`, `gateway-architecture.md`).
- [ ] Ingestion script/endpoint (`POST /api/rag/ingest`):
  - [ ] Read `.md` files, split by `##` headings into chunks.
  - [ ] Generate embeddings using your LLM/embedding provider.
  - [ ] Upsert into `doc_chunks` in `pgvector`.
- [ ] `search_runbooks(query)` function: embed query, run cosine similarity (`<=>`) in Postgres, return top 3 chunks with source filenames.

---

## 8. Phase 7 — Tools, chat orchestrator & RCA — M

### 8.1 Read-only Python tools (5–6 core tools)
- [ ] `get_gateway_overview(window="15m")`
- [ ] `get_latency_percentiles(route, window="15m")`
- [ ] `get_error_rate(route, window="15m")`
- [ ] `get_circuit_breaker_states()`
- [ ] `search_logs(route=None, level=None, limit=50)` (hard cap at 50–100 lines)
- [ ] `search_runbooks(query)`

### 8.2 Chat orchestrator (`POST /api/chat`)
- [ ] System prompt: *"You are an API Gateway ops copilot. Always use tools to check real metrics/logs before answering. Cite exact values and time windows. If data is missing, say 'insufficient evidence'. Recommend fixes from runbooks."*
- [ ] Inject current UTC/local timestamp into the prompt so relative times (*"last 15m"*) work.
- [ ] Cap tool calls per turn (e.g., max 6 calls).
- [ ] Load/save recent turns from `chat_messages` by `session_id`.
- [ ] Stream response tokens back to the UI over SSE.

### 8.3 Incident RCA (background task)
- [ ] On new incident: pre-fetch current metrics, breaker state, and last ~20 error logs deterministically.
- [ ] Pass that context + relevant runbook chunks to the LLM and request structured JSON matching a Pydantic `RCAReport` model (`summary`, `severity`, `likely_cause`, `evidence[]`, `recommended_steps[]`).
- [ ] Save `rca_json` on the incident row in Postgres and push an `incident.rca_ready` SSE event.

---

## 9. Phase 8 — Minimal React dashboard (`CopilotDashboard/`) — M

Stack: Vite + React + TypeScript, Tailwind, Recharts (or simple chart lib), `react-markdown`.

- [ ] **Overview section:** 4 summary cards (RPS, Error %, P99, Open Breakers) + 2–3 time-series charts polling `/api/metrics/overview` & `/api/metrics/range`.
- [ ] **Live Logs panel:** simple scrollable list connected to `/api/logs/stream` with pause/resume and basic route/level filter.
- [ ] **Incidents panel:** list of `OPEN` / `RESOLVED` incidents, click to view the AI RCA report (`summary`, `evidence`, `recommended_steps`), and a Resolve button.
- [ ] **Copilot Chat drawer/tab:** streaming markdown responses from `POST /api/chat`, plus toast notification when an incident opens.

---

## 10. Phase 9 — Basic safety & testing — S

- [ ] Keep API keys in `.env` (never committed to git; document in `SAMPLE.env`).
- [ ] Keep all tools read-only with hard caps (max log lines, max tool calls).
- [ ] End-to-end smoke test using Service A/B failure endpoints:
  - [ ] Hit `/slow?ms=2000` → P99 spikes → incident opens → RCA suggests latency runbook.
  - [ ] Hit `/fail` → 5xx spikes / breaker opens → incident opens → ask chat *"why is service-a failing?"* → cites real metrics, logs, and runbook fix.

---

## 11. MVP build order

1. **Gateway prep + Observability infra (Phases 0–2):** Get metrics into Prometheus and JSON logs into Loki.
2. **Python Copilot skeleton + Metrics + Detector (Phases 3–4):** Serve `/api/metrics/*` and detect incidents.
3. **Live logs + RAG + Tools + Chat/RCA (Phases 5–7):** Build the AI core and verify via `curl`/Swagger (`/docs`).
4. **React Dashboard + End-to-end test (Phases 8–9):** Wire up the UI and trigger `/slow` and `/fail` to watch it all work together.

---

## 12. Tech stack (MVP)

| Layer | Choice |
|---|---|
| Gateway telemetry | Micrometer Prometheus + Resilience4j + Spring Boot JSON logging |
| Metrics / Logs | Prometheus (`:9091`) + Loki (`:3100`) + Grafana Alloy |
| Copilot backend | Python 3.12+, FastAPI, `uvicorn`, `httpx`, Pydantic v2 |
| AI & RAG | `pydantic-ai` (or `langgraph` / provider SDK) + `pgvector` + `psycopg` |
| Database | PostgreSQL + `pgvector` (`:5433`) |
| Frontend | Vite + React + TypeScript + Tailwind + Recharts |
