# AI Operations Copilot — Build Plan & TODO

Extends the Reactive API Gateway (Spring Boot 4.0.5, Spring Cloud Gateway/WebFlux, Resilience4j, Redis, Eureka, Postgres) with an AI-powered monitoring and troubleshooting platform.

**Golden rule:** the gateway only *emits* telemetry (metrics + logs). It never calls the copilot. Nothing in this project may sit on the gateway's request path.

Legend: `[ ]` todo · size tags **S** (hours) / **M** (a day or two) / **L** (several days)

---

## 0. Architecture at a glance

```mermaid
flowchart LR
  subgraph Existing["Existing system (request path)"]
    CL[Clients] --> GW["API Gateway :8080"]
    GW --> SVC["Service A / B"]
  end
  GW -- "/actuator/prometheus (mgmt :8081)" --> PROM[(Prometheus)]
  GW -- "JSON logs on stdout" --> ALLOY[Grafana Alloy] --> LOKI[(Loki)]
  subgraph Copilot["AI Copilot service :8090"]
    DET[Detector]
    TOOLS[Read-only tools]
    ORCH["Orchestrator (Python AI)"]
    RAG[("pgvector RAG")]
    API["REST + SSE API"]
  end
  PROM --> DET
  PROM --> TOOLS
  LOKI --> TOOLS
  LOKI -- "live tail" --> API
  DET --> PG[("Postgres: incidents, chat")]
  ORCH <--> LLM["LLM provider"]
  ORCH --> TOOLS
  ORCH --> RAG
  API <--> UI["React dashboard :5173"]
```

### Data flows

| Flow | Path |
|---|---|
| Metrics (charts) | Gateway `/actuator/prometheus` → Prometheus (scrape) → Copilot `query_range` → REST/SSE → React |
| Live logs | Gateway JSON stdout → Alloy → Loki → Copilot (Loki tail, bounded buffer) → SSE → React log viewer |
| Incident alerts | Detector polls Prometheus → incident row in Postgres → SSE push (timestamped toast) → async RCA agent → report saved → dashboard updates |
| Chat | React → `POST /api/chat` (SSE) → Orchestrator → RAG chunks + LLM tool calls → Prometheus/Loki/incidents → streamed answer with evidence |

```mermaid
sequenceDiagram
  participant U as React UI
  participant A as Copilot API
  participant O as Orchestrator
  participant L as LLM
  participant T as Tools
  U->>A: POST /api/chat (SSE)
  A->>O: question + session id
  O->>O: retrieve runbook chunks (RAG)
  O->>L: prompt + tool definitions
  loop until enough evidence (max N calls)
    L-->>O: tool call
    O->>T: execute (read-only)
    T-->>O: result
    O->>L: tool result
  end
  L-->>O: final answer (structured)
  O-->>A: stream tokens
  A-->>U: SSE events
```

### Key design decisions

- **Prometheus is the metric store; Loki is the log store.** The copilot queries them, it does not duplicate them.
- **Copilot is a separate Python (FastAPI) service** (own repo folder, own container, own port). Not a module inside the gateway.
- **Dashboard talks to the copilot directly, not through the gateway.** Routing it through the gateway would put copilot traffic on the request path.
- **The LLM runs only on incidents and user questions**, never on every scrape. This controls cost and latency.
- **Tools are typed and read-only.** The LLM never writes free-form PromQL/LogQL in v1, and never performs remediation. It recommends; a human acts.
- **Detection is rule/baseline based, not LLM based.** The LLM explains; deterministic code decides *when* something is an incident.

---

## 1. Phase 0 — Baseline & audit (do this first) — S

- [ ] Run the existing stack (`docker-compose up --build -d`) and confirm everything works.
- [ ] Capture a **performance baseline** with k6/wrk (RPS, P50/P95/P99, error rate, CPU/heap). Save results in `docs/baseline.md`.
- [ ] Audit the gateway for what already exists (open `/actuator/prometheus` and note the exact metric names it exposes):
  - [ ] `micrometer-registry-prometheus` on the classpath?
  - [ ] Actuator exposure includes `prometheus`, and the endpoint is reachable (not blocked by the JWT/Role filters)?
  - [ ] Gateway request metrics present (route id, status, outcome tags)?
  - [ ] Resilience4j circuit-breaker and retry metrics present?
  - [ ] Is the Global Logging Filter output structured, or free text?
- [ ] Write down the metric names you will depend on (they vary by Spring Cloud Gateway version) in `docs/metrics-inventory.md`.

---

## 2. Phase 1 — Gateway preparation (the "setup before the copilot") — M

Goal: every signal the copilot needs is exposed cheaply, and none of it can slow the request path.

### 2.1 Metrics

- [ ] Add `micrometer-registry-prometheus` (if missing) and expose `/actuator/prometheus`.
- [ ] Move actuator to a **separate management port** (`management.server.port=8081`) and keep it off the public routes. Do not publish it via Eureka routes.
- [ ] Add common tags: `management.metrics.tags.application=api-gateway` (and `instance` via Prometheus).
- [ ] Enable **histogram buckets** (not client-side percentiles) for gateway/server request timers, so P50/P95/P99 can be computed with `histogram_quantile` and aggregated across instances.
  - [ ] Define a small custom bucket set (e.g. 5ms … 5s) to limit series count.
- [ ] Confirm per-route tags exist on request metrics (route id, status, method, outcome). **Never tag by raw IP, user id or full path** (cardinality explosion).
- [ ] Confirm Resilience4j metrics are exported (add `resilience4j-micrometer` if needed): circuit-breaker state, failure rate, calls (successful/failed/not-permitted), retry calls.
- [ ] **Add custom metrics** (small Micrometer counters/gauges in existing filters):
  - [ ] `gateway_ratelimit_rejected_total{route}` — increment where the 429 is produced.
  - [ ] `gateway_retry_attempts_total{route}` — if retry metrics don't already give attempt counts.
  - [ ] `gateway_downstream_instances{service}` — gauge from the Eureka/discovery client (healthy instance count per service). This is your "downstream health" signal, since only gateway metrics are used.
  - [ ] Optional: Redis rate-limiter errors/fail-open counter.
- [ ] Optional but valuable: enable Reactor Netty / HTTP client connection-pool metrics (pending acquires, active connections) — these reveal bottlenecks. Property names differ across Spring Cloud Gateway versions; check the docs for your version.
- [ ] Keep default JVM/process metrics (heap, GC, threads, CPU).

### 2.2 Logs

- [ ] Switch to **structured JSON logging** (Spring Boot's built-in structured logging, e.g. `logging.structured.format.console=logstash` or `ecs`).
- [ ] Add a **request/correlation id** filter at the very start of the chain (`X-Request-Id`), propagated downstream and put into every log line (mind Reactor context vs MDC — use context propagation).
- [ ] Make the Global Logging Filter emit one structured line per request with: timestamp, level, requestId, route id, method, path (templated), status, latency ms, upstream service, outcome, error type.
- [ ] Emit **resilience events as log lines** with exact timestamps: circuit-breaker state transitions (`CLOSED→OPEN→HALF_OPEN`), retry attempts, rate-limit rejections, fallback invocations. These give second-level precision that a 15s scrape can't.
- [ ] **Redact secrets/PII at the source:** never log `Authorization`, JWTs, cookies, passwords, full emails. Log a hashed user id at most.
- [ ] Use an **async appender with `neverBlock=true`** (bounded queue, drop on overflow). A blocking log write on a Netty event loop thread hurts throughput.
- [ ] Log to stdout only (the collector reads container logs).

### 2.3 Failure injection for testing (downstream services)

- [ ] Add test endpoints to Service A/B: `/slow?ms=`, `/fail?rate=`, `/flaky`, and a way to kill/stop an instance.
- [ ] Prepare k6 scenarios: steady load, burst (trigger 429s), downstream failure (trigger retries + breaker), latency spike, Redis down, JWT expiry flood (401s).

### 2.4 Verify no regression

- [ ] Re-run the Phase 0 load test with all changes enabled.
- [ ] Budget: RPS and P99 within ~5% of baseline. If not, reduce histogram buckets / log volume before moving on.

---

## 3. Phase 2 — Observability infrastructure (docker-compose) — M

- [ ] Create `Observability/` folder: `prometheus.yml`, `alloy/config.alloy`, `loki-config.yml`.
- [ ] Add `docker-compose.copilot.yml` (override file, so the base compose stays untouched):
  - [ ] **Prometheus** — scrape gateway `:8081/actuator/prometheus`, 5–15s interval. Host port **9091** (9090 is already used by Spring Boot Admin).
  - [ ] **Loki** (single binary, filesystem storage, short retention like 3–7 days).
  - [ ] **Grafana Alloy** to ship container logs to Loki (needs docker socket or a shared log volume). Note: Promtail is end-of-life, use Alloy.
  - [ ] **pgvector Postgres** as a *separate* container/database for the copilot (port 5433), so the Auth DB is untouched.
  - [ ] Optional **Grafana** for debugging queries while you build (not the product UI).
- [ ] Put all new containers on the same Docker network as the gateway; set CPU/memory limits so telemetry can't starve the gateway.
- [ ] Verify in Prometheus UI: `up{job="api-gateway"} == 1`, and a `histogram_quantile` P99 query returns numbers.
- [ ] Verify in Loki (via Grafana Explore or `curl`): gateway logs arrive with parsed JSON fields.

---

## 4. Phase 3 — Copilot service skeleton — M

- [ ] New folder `CopilotService/` — Python 3.12+ + FastAPI.
  - Dependencies: `fastapi`, `uvicorn`, `httpx`, `pydantic` v2, AI framework (`pydantic-ai` or `langgraph` + `litellm`), `sqlalchemy` (async) + `psycopg` + `pgvector`, `alembic`, `pyjwt`, `prometheus-client`.
  - Why FastAPI + async: async I/O handles concurrent SSE streams, Prometheus/Loki HTTP/WebSocket calls, and LLM streaming cleanly.
- [ ] Config via env vars (`pydantic-settings`): Prometheus URL, Loki URL, LLM provider + key, DB URL, JWT secret.
- [ ] Package layout (`app/`): `metrics/`, `logs/`, `detector/`, `incident/`, `tools/`, `rag/`, `ai/` (orchestrator, prompts), `api/` (routers, SSE), `security/`.
- [ ] Postgres schema (Alembic): `incidents`, `incident_events`, `rca_reports`, chat memory tables, `pgvector` embeddings table.
- [ ] Health endpoint (`/health`) + own `/metrics` (`prometheus-client`) (monitor the monitor: LLM latency, token counts, tool-call counts, detector loop duration).
- [ ] Dockerfile + add to compose.

---

## 5. Phase 4 — Metrics service & incident detector — L

### 5.1 Metrics access layer
- [ ] `PrometheusClient` (HTTP API: `/api/v1/query`, `/api/v1/query_range`) with timeouts, retries, and a short cache.
- [ ] A catalog of **named, parameterized PromQL queries** (route, window) — one place, unit tested:
  - [ ] Throughput (RPS) total and per route
  - [ ] P50/P95/P99 latency per route (`histogram_quantile` over `rate(..._bucket[5m])`)
  - [ ] HTTP 4xx/5xx error rate per route
  - [ ] Rate-limit rejections per route
  - [ ] Circuit-breaker state per breaker (and recent transitions)
  - [ ] Retry attempts and retry success ratio
  - [ ] Downstream healthy instance count per service
  - [ ] JVM heap/GC/threads, connection-pool pressure
- [ ] REST endpoints for the UI: `GET /api/metrics/overview`, `GET /api/metrics/range?metric=&route=&from=&to=&step=`, plus an SSE stream `GET /api/metrics/stream` pushing a snapshot every 5–10s.

### 5.2 Detector
- [ ] Background `asyncio` loop (or `APScheduler`, every ~15s) evaluating rules against the query catalog. Initial rules:
  - [ ] 5xx error rate above threshold for N consecutive minutes (per route)
  - [ ] P99 above 2× the 1-hour baseline **and** above an absolute floor
  - [ ] Circuit breaker transitioned to OPEN (from log events or state metric)
  - [ ] Rate-limit rejections spike
  - [ ] Throughput cliff (traffic drops sharply vs. same window earlier)
  - [ ] Retry ratio high (retry storm risk)
  - [ ] Downstream instance count = 0
- [ ] Alert hygiene: dedupe by (rule, route), cooldown, flap suppression, auto-resolve after N healthy evaluations.
- [ ] Incident lifecycle: `OPEN → ACKNOWLEDGED → RESOLVED`, each change stored with a timestamp in `incident_events`.
- [ ] On new incident: persist, push SSE event (`incident.opened` with timestamp), enqueue RCA job.
- [ ] Unit tests with synthetic metric series (spike, slow ramp, flapping).

---

## 6. Phase 5 — Live logs — M

- [ ] `LokiClient`: `query_range` (history) and **live tail** (`/loki/api/v1/tail`, WebSocket) with reconnect/backoff.
  - Fallback if tail is awkward: poll `query_range` every 1–2s using the last seen timestamp.
- [ ] `GET /api/logs/stream` (SSE): server-side filters (level, route, status, text, requestId), **bounded per-client buffer with drop-oldest**, heartbeat events.
- [ ] `GET /api/logs?from=&to=&filters…&limit=` for history/scrollback, with a hard row cap.
- [ ] Optional: a request-id lookup endpoint (all log lines for one request).
- [ ] Load test: 1k+ log lines/s doesn't overload the service or the browser.

---

## 7. Phase 6 — RAG over docs & runbooks — M

- [ ] Create the corpus in `docs/rag/`:
  - [ ] Gateway architecture docs (README, filter chain, request flow, rate limiting, circuit breaker, retry, auth)
  - [ ] **Config reference** (thresholds, timeouts, rate limits, routes) in plain Markdown
  - [ ] **Runbooks** (one per failure mode), each with: symptoms, likely causes, how to verify (which metric/log), mitigation, escalation:
    - [ ] Circuit breaker open on a downstream service
    - [ ] High P99 latency
    - [ ] 5xx spike
    - [ ] 429 / rate-limit spike (legit surge vs abuse vs misconfig)
    - [ ] Redis unavailable (rate limiter behavior)
    - [ ] Eureka instance missing / no healthy instances
    - [ ] 401/403 spike (JWT expiry, key mismatch, bad deploy)
    - [ ] Retry storm / thundering herd
    - [ ] Memory/GC pressure, connection-pool exhaustion
  - [ ] Past incident reports (generated by the copilot and approved by you — a growing knowledge base)
- [ ] Ingestion pipeline: load Markdown → markdown-aware chunking (~500–800 tokens, small overlap, keep headings as metadata) → embed → store in pgvector (`psycopg`/`SQLAlchemy` + `pgvector`).
- [ ] Metadata on each chunk (`type: runbook|doc|incident`, `component`, `source`) so retrieval can filter.
- [ ] Re-ingest command/endpoint (idempotent, content-hash based).
- [ ] Retrieval: top-k with similarity threshold + metadata filtering; show sources in answers.
- [ ] Quick retrieval eval: 15–20 questions with the expected source doc; measure hit rate.

---

## 8. Phase 7 — Tools, orchestrator & RCA — L

### 8.1 Tools (Python typed tool calling; all **read-only**, bounded)
- [ ] `getGatewayOverview(window)`
- [ ] `getLatencyPercentiles(route, window)` (P50/P95/P99)
- [ ] `getErrorRate(route, window, statusClass)`
- [ ] `getThroughput(route, window)`
- [ ] `getRateLimitViolations(route, window)`
- [ ] `getCircuitBreakerStates()` and `getCircuitBreakerHistory(name, window)`
- [ ] `getRetryStats(route, window)`
- [ ] `getDownstreamHealth(service)`
- [ ] `compareWindows(metric, route, windowA, windowB)` (before/after an incident)
- [ ] `searchLogs(route, level, status, text, window, limit)` — hard cap on lines (e.g. ≤200) and window size
- [ ] `getRecentIncidents(limit)` / `getIncident(id)`
- [ ] `searchRunbooks(query)` (RAG as a tool)
- [ ] Each tool returns **compact JSON with units and the time window**, so the model can cite exact values.
- [ ] Limits: max tool calls per question (e.g. 8), per-tool timeout, result size cap.

### 8.2 Orchestrator (Python AI: PydanticAI / LangGraph + LiteLLM)
- [ ] System prompt: role, rules (use tools before concluding; cite evidence; say "insufficient evidence" instead of guessing; never invent metrics; recommendations only from runbooks/known config).
- [ ] Provider-agnostic config (Anthropic / OpenAI / Google / Ollama); keep keys in env vars. Use a small local model (Ollama) in dev if you want to avoid API cost.
- [ ] Chat memory (Postgres) keyed by session id.
- [ ] Streaming answers via SSE (`POST /api/chat`), including **tool-call trace events** (which tool, args, duration) so the UI can show the investigation.
- [ ] Inject current time and timezone into every prompt (the model can't know "now").

### 8.3 Incident RCA agent
- [ ] Triggered by a new incident (async, queued, one at a time or limited concurrency).
- [ ] Pre-gather context deterministically (metrics around incident start, circuit-breaker states, top error logs, recent incidents), *then* let the LLM investigate further with tools.
- [ ] **Structured output** (Pydantic `BaseModel` / JSON Schema validation):
  - summary, severity, affected routes/services, timeline
  - hypotheses[] each with: description, confidence (low/med/high), supporting evidence[] (metric/log, value, window), contradicting evidence
  - recommended actions[] each with: step, expected effect, risk, linked runbook
  - "what I couldn't determine"
- [ ] Validate the output (schema + evidence must reference real tool results); retry once on invalid output.
- [ ] Save to `rca_reports`; push `incident.rca_ready` SSE event.

---

## 9. Phase 8 — React dashboard — L

Stack: Vite + React + TypeScript, TanStack Query, React Router, Tailwind (+ shadcn/ui), Recharts (or uPlot/ECharts for dense charts), react-virtuoso (log list), react-markdown, zod.

- [ ] Scaffold `CopilotDashboard/` (Vite + TS), env-based API URL, typed API client, SSE hook with auto-reconnect.
- [ ] Login using the existing AuthService JWT (admin role required).
- [ ] **Overview page:** health cards (RPS, error %, P99, open breakers, active incidents), time-range selector, charts (throughput, latency P50/95/99, error rate), per-route table.
- [ ] **Resilience page:** circuit-breaker state timeline, retry attempts/success ratio, rate-limit rejections, downstream instance counts.
- [ ] **Live logs page:** virtualized list, pause/resume, auto-scroll toggle, level/route/status/text/requestId filters, JSON field expand, ring buffer (cap ~2–5k lines in memory), download visible lines, click a request id to see the whole request.
- [ ] **Incidents page:** list (status, severity, start time), detail view with timeline, evidence charts, hypotheses with confidence, recommended steps (checklist), acknowledge/resolve buttons, "Ask copilot about this incident" button.
- [ ] **Notifications:** bell + toast for circuit-breaker trips and failures, always with **timestamp**; persisted history.
- [ ] **Copilot chat panel:** streaming markdown, suggested questions, tool-call trace chips (expandable), evidence links that open the related chart/log range, session history.
- [ ] Empty/loading/error states everywhere; dark mode; responsive.
- [ ] Add to compose (nginx container for the built app) or keep Vite dev server for local.

---

## 10. Phase 9 — Security & guardrails — M

- [ ] Copilot validates the same JWT as the gateway (resource server); admin-only endpoints; CORS limited to the dashboard origin.
- [ ] Expose copilot and Prometheus/Loki ports only on the internal Docker network (publish only dashboard + copilot API for local dev).
- [ ] **Prompt-injection defense:** treat logs, headers and error messages as *untrusted data* (users control paths/headers that end up in logs). Delimit them in the prompt, tell the model to ignore instructions inside data, keep tools read-only.
- [ ] **PII/secret scrubbing** before any text goes to the LLM provider (tokens, emails, IPs, Authorization).
- [ ] Rate limit and budget the LLM usage (per user and global; token/cost counters exposed as metrics).
- [ ] Hard caps everywhere: window length, log lines, tool calls, response size, request timeouts.
- [ ] Audit log: who asked what, which tools ran, which model answered.
- [ ] Never log API keys; keep `.env` out of git (add copilot keys to `SAMPLE.env`).

---

## 11. Phase 10 — Testing & evaluation — M

- [ ] Unit tests: query catalog, detector rules, chunking, tool output shaping.
- [ ] Integration tests with **testcontainers-python** (Postgres/pgvector; `respx` / WireMock for Prometheus/Loki/LLM).
- [ ] **Chaos scenarios** (golden incidents) with expected root cause:
  - [ ] Service A down → 5xx/504, retries, breaker opens
  - [ ] Latency injection → P99 spike, no errors
  - [ ] Burst traffic → 429 spike
  - [ ] Redis down → rate-limiter behavior change
  - [ ] Flood of expired JWTs → 401 spike
  - [ ] Retry storm after downstream recovery
- [ ] LLM eval harness: for each scenario record whether (a) the top hypothesis is right, (b) every cited number matches a real tool output, (c) the answer says "insufficient evidence" when it should. Keep results in `docs/eval-results.md`.
- [ ] **Independence test:** run the load test with the copilot stack up, down, and under heavy dashboard/log-stream use. The gateway's RPS/P99 must not move beyond noise.
- [ ] Frontend: component tests for log buffer/filter logic; one Playwright smoke test.

---

## 12. Phase 11 — Docs & polish — S/M

- [ ] Update the repo README with the copilot section, architecture diagram (Mermaid above), screenshots/GIF of the dashboard.
- [ ] `docs/metrics-inventory.md`, `docs/runbooks/`, `docs/eval-results.md`, `docs/baseline.md`.
- [ ] Quick-start: one command brings up gateway + services + observability + copilot + dashboard.
- [ ] Record before/after benchmark numbers (shows the copilot costs the gateway nothing).

---

## 13. Suggested build order (MVP first)

1. Phase 0 → Phase 1 (gateway prep) → Phase 2 (infra). *You can now see data in Prometheus and Loki.*
2. Phase 3 → Phase 4 (metrics API + detector) → minimal React overview page. *First visible demo.*
3. Phase 5 (live logs) + notifications. *The "live" feel.*
4. Phase 6 (RAG) → Phase 7 (tools + chat, then RCA). *The AI layer.*
5. Rest of the dashboard (incidents, chat polish) → Phase 9 → Phase 10 → Phase 11.

**MVP cut:** Phases 0–5 + chat with 4–5 tools + 3 runbooks.

---

## 14. Concepts to learn first (just enough to build)

| Area | Learn | Needed for |
|---|---|---|
| Observability basics | Metrics vs logs vs traces; RED (rate, errors, duration) and golden signals | Choosing what to measure and explain |
| Prometheus | Data model (counter, gauge, histogram), labels and cardinality, pull/scrape model, scrape interval | Phase 1–2 |
| PromQL | `rate()`, `increase()`, `sum by`, `histogram_quantile()`, `avg_over_time`, `offset` | Query catalog, detector |
| Percentiles | Why P99 needs histograms; why you can't average percentiles | Latency panels |
| Micrometer & Actuator | Meters, tags, timers, `MeterFilter`, exposure/management port | Gateway prep |
| Resilience4j metrics | Breaker states, failure-rate threshold, retry kinds | Resilience signals |
| Structured logging | JSON logs, MDC/Reactor context, correlation ids, redaction | Phase 1, 5 |
| Loki | Labels vs content, LogQL basics, tail API | Live logs |
| Anomaly detection | Static thresholds, baselines (EWMA / same-time-yesterday), z-score, flap suppression | Detector |
| LLM basics | Tokens, context window, temperature, system prompts, hallucination, grounding | Orchestrator |
| Tool calling | The call → execute → feed-back loop, tool schemas, limiting calls | Phase 7 |
| RAG | Chunking, embeddings, cosine similarity, top-k, metadata filters, hybrid search, evaluation | Phase 6 |
| Structured output | JSON schema outputs, validation and retry | RCA reports |
| Prompt safety | Prompt injection through logs, data/instruction separation, PII scrubbing | Phase 9 |
| Streaming | SSE vs WebSocket, backpressure, bounded buffers | Logs, chat, alerts |
| Python AI stack | FastAPI (SSE, lifespan), Pydantic v2, async `httpx`, tool calling, `pgvector`, structured outputs | Whole copilot |
| React | Hooks, TanStack Query, EventSource, virtualized lists, charting | Dashboard |
| Gateway failure modes | Downstream down → 5xx → retries amplify → breaker opens; Redis down; JWT expiry; thundering herd | Writing runbooks, judging RCA quality |

---

## 15. Tools & tech

| Layer | Choice | Notes |
|---|---|---|
| Gateway telemetry | Micrometer + `micrometer-registry-prometheus`, Resilience4j-micrometer, Spring Boot structured logging | Separate management port |
| Metrics store | Prometheus | Host port 9091 (9090 is Spring Boot Admin) |
| Log store/shipping | Loki + Grafana Alloy | Promtail is EOL |
| Copilot backend | Python 3.12+, FastAPI, uvicorn, async `httpx` | |
| AI framework | PydanticAI / LangGraph + LiteLLM (or provider SDKs): tool calling, structured output, chat memory, `pgvector` RAG | Provider-agnostic |
| LLM provider | Anthropic / OpenAI / Google / Ollama (local) | Keep swappable via config |
| Embeddings | Provider embedding model or local `sentence-transformers` / ONNX | Pick one and stay consistent |
| Vector + app DB | PostgreSQL + pgvector (separate container) | Alembic migrations |
| Frontend | Vite, React, TypeScript, TanStack Query, React Router, Tailwind/shadcn, Recharts or uPlot, react-virtuoso, react-markdown | |
| Real-time | SSE (alerts, logs, chat) | WebSocket not needed |
| Load/chaos | k6 (or Gatling), failure endpoints in Service A/B | |
| Testing | pytest, testcontainers-python, `respx` (HTTP mocking), Playwright | |
| Packaging | Docker Compose override file | |
| Optional | Grafana (debugging), Alertmanager (not required) | |

### Ports (local)

| Service | Port |
|---|---|
| API Gateway | 8080 (management 8081) |
| Eureka / Spring Boot Admin | 8761 / 9090 (existing) |
| Prometheus | 9091 |
| Loki | 3100 |
| Copilot service | 8090 |
| Copilot Postgres (pgvector) | 5433 |
| React dashboard (dev) | 5173 |

---

## 16. Proposed repo layout

```
API_Gateway/
├── APIGatewayService/        (existing, + telemetry changes only)
├── ServiceA/ ServiceB/       (existing, + failure-injection endpoints)
├── CopilotService/           (new: Python + FastAPI + AI)
├── CopilotDashboard/         (new: React + Vite + TS)
├── Observability/            (new: prometheus.yml, alloy config, loki config)
├── docs/
│   ├── rag/                  (architecture docs + runbooks fed to RAG)
│   ├── baseline.md
│   ├── metrics-inventory.md
│   └── eval-results.md
├── docker-compose.yml
└── docker-compose.copilot.yml
```

---

## 17. Definition of done

- [ ] Gateway RPS/P99 unchanged (within noise) with the full copilot stack running.
- [ ] Dashboard shows live throughput, latency percentiles, error rates, breaker states, rate-limit violations.
- [ ] Live log stream works with filters and pause/resume.
- [ ] Breaker trips and failures appear as timestamped notifications within seconds.
- [ ] Asking "why is P99 high on route X?" produces an answer with cited metrics/logs and a runbook-based fix.
- [ ] Each chaos scenario yields a correct top hypothesis, or an honest "insufficient evidence".
- [ ] No secrets/PII reach the LLM provider; all tools are read-only and bounded.
