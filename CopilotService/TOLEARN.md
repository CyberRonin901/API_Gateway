# AI Concepts to Learn — AI Operations Copilot

Companion learning guide to [`TODO.md`](./TODO.md). Covers every AI concept required to design, build, secure, and evaluate the Copilot service using Python (FastAPI + PydanticAI / LangGraph), pgvector, Prometheus, and Loki.

---

## Quick Map: Concept Area → TODO Phase

| Area | Primary Phases | Core Purpose |
|---|---|---|
| 1. LLM Fundamentals & Grounding | Phase 7.2 | Prompting, token budgets, preventing hallucinations |
| 2. RAG & Vector Search | Phase 6 | Indexing & retrieving runbooks, docs, and past incidents |
| 3. Tool Calling & Agentic Loops | Phase 7.1, 7.2 | Letting the LLM query Prometheus/Loki/incidents safely |
| 4. Agentic Workflows & Memory | Phase 7.2, 7.3 | Chat sessions vs. automated async RCA pipelines |
| 5. Structured Outputs & Verification | Phase 7.3 | Enforcing typed RCA JSON schemas and checking citations |
| 6. AI Security, Safety & Cost Control | Phase 9 | Prompt injection defense, PII scrubbing, token budgets |
| 7. AI Testing & Evaluation (Evals) | Phase 10 | Measuring retrieval hit rate, RCA accuracy, and grounding |
| 8. Non-AI Anomaly Detection (Contrast) | Phase 4.2 | Why incident detection stays deterministic, not LLM-based |

---

## 1. LLM Fundamentals & Grounding (Phase 7.2)

- [✅] **Tokens & Tokenization:** LLMs read and emit sub-word chunks called *tokens* (~3–4 English characters per token), not words or characters. Cost, latency, and limits are all measured in tokens.
  - Ans: Collection of words that have a semantic meaning to AI.

- [✅] **Context Window Budgeting:** Everything sent in a single LLM request shares one fixed context window:
  ```text
  System Prompt + Chat History + RAG Chunks + Tool Schemas + Tool Results + Model Output <= Context Window
  ```
  You must cap history, RAG chunks, and tool responses (e.g., max 200 log lines) so they never overflow or degrade reasoning ("lost in the middle").

- [✅] **Temperature & Sampling:** Temperature (`0.0`–`2.0`) controls output randomness. For ops troubleshooting and RCA, keep temperature low (`0.0`–`0.2`) so the model is factual and consistent rather than creative.
  - Temperature is how much deterministic or random AI is, low Temp = more deterministic.
  - Sampling is process of selecting next token from prob distribution.

- [✅] **Grounding & Hallucination Mitigation:** LLMs generate statistically plausible text, meaning they will invent metrics or root causes if forced to answer without data. Counteract this via:
  - Explicit negative constraints in the system prompt (*"use tools before concluding; cite exact values and windows; say 'insufficient evidence' rather than guessing"*).
  - Restricting recommendations strictly to retrieved runbooks/known config.
  - Grounding: giving relevant facts to the AI and asking to use these facts only for generating a response and optionally cite sources of the generated response from the given facts, is that correct

- [✅] **Temporal Grounding:** LLMs have no awareness of wall-clock time. Always inject the current timestamp and timezone into every prompt so relative requests (*"last 15 minutes"*, *"started an hour ago"*) map to accurate query windows.

- [✅] **Model Selection & Trade-offs (Cloud vs. Local):** Supporting Anthropic/OpenAI/Google and local Ollama models means accounting for differences in context length, latency, cost, and capability—smaller local models often struggle with multi-step tool calling and strict structured JSON output.

---

## 2. RAG (Retrieval-Augmented Generation) & Vector Search (Phase 6)

- [ ] **Embeddings:** Neural models that convert text into fixed-length numerical vectors so semantically similar passages sit close together in vector space.
  - **Rule:** You *must* use the exact same embedding model (and dimensions) for both document ingestion and query retrieval.
- [ ] **Chunking Strategies:** Splitting Markdown docs and runbooks into ~500–800 token pieces before embedding:
  - **Markdown/Structure-Aware Chunking:** Split along headings (`#`, `##`, `###`) rather than arbitrary character offsets so a runbook's *Symptoms* and *Mitigation* stay coherent.
  - **Chunk Overlap:** Keep a small overlap between adjacent chunks so boundary sentences aren't split without context.
  - **Contextual Headers:** Prepend or store section headings as metadata so a retrieved chunk still identifies which failure mode it belongs to.
- [ ] **Vector Databases & Similarity Metrics (`pgvector`):**
  - Measuring distance between query and chunk vectors using **cosine similarity** (standard for text embeddings), L2 distance, or inner product.
  - Approximate Nearest Neighbor (ANN) indexing (e.g., **HNSW** vs. IVFFlat) for fast retrieval at scale.
- [ ] **Top-$k$ & Similarity Thresholding:** Retrieving the top $k$ candidates *and* discarding results below a similarity cutoff so unrelated runbooks don't pollute the prompt.
- [ ] **Metadata Filtering:** Filtering search space by structured tags (`type: runbook|doc|incident`, `component`, `source`) alongside vector similarity.
- [ ] **Hybrid Search (Dense Vectors + Keyword/BM25):** Pure vector search handles synonyms (*"slow requests"* $\approx$ *"high latency"*), while keyword/full-text search catches exact tokens like HTTP `504`, `X-Request-Id`, or metric names (`gateway_ratelimit_rejected_total`). Combining both improves recall.
- [ ] **Idempotent Ingestion:** Hashing document contents (`SHA-256`) so re-ingesting `docs/rag/` only re-embeds new or modified files instead of creating duplicate rows in `pgvector`.
- [ ] **Upfront RAG vs. Agentic RAG:**
  - *Upfront RAG:* Retrieve runbook chunks before calling the LLM for every chat message.
  - *Agentic RAG (RAG as a Tool):* Expose `searchRunbooks(query)` as a callable tool so the model can fetch additional runbooks mid-investigation after seeing specific error patterns.
- [ ] **Feedback Loop (Growing Knowledge Base):** Persisting human-approved RCA reports back into the RAG corpus so solved incidents improve future troubleshooting.

---

## 3. Tool Calling & Agentic Loops (Phase 7.1 & 7.2)

- [ ] **Function / Tool Calling Mechanics:** LLMs do not execute code directly. The flow is:
  1. Orchestrator sends the prompt + JSON Schema definitions of available tools.
  2. LLM responds with a structured tool-call request (e.g., `getLatencyPercentiles(route="orders", window="15m")`).
  3. Orchestrator executes the Python function and returns the result as a tool message.
  4. LLM observes the result and either calls another tool or emits the final answer.
- [ ] **The ReAct / Investigation Loop:** *Reason $\rightarrow$ Act (tool call) $\rightarrow$ Observe (tool output) $\rightarrow$ Repeat* until sufficient evidence is collected or a hard max-call limit (e.g., 8 calls) is reached.
- [ ] **Tool Schema & Description Engineering:** The LLM chooses which tool to invoke and what arguments to pass solely from method names, descriptions, and parameter descriptions. Clear naming, typed parameters, and explicit constraints (*"window e.g. 5m, 1h"*) heavily reduce bad calls.
- [ ] **Tool Output Shaping:** Raw Prometheus/Loki JSON is verbose and noisy. Tools should return compact, normalized JSON with **explicit units and time windows** (e.g., `p99Ms`, `errorRatePercent`, `windowStart`, `windowEnd`) and hard caps (e.g., `<= 200` log lines).
- [ ] **Read-Only & Typed Boundaries:** Never let the LLM write raw PromQL/LogQL or perform mutations in v1. Wrapping fixed queries behind typed Python tools prevents query-syntax hallucinations and eliminates accidental side effects.
- [ ] **Streaming During Tool Loops:** When streaming chat answers over SSE (`POST /api/chat`), there are pauses while tools run before final answer tokens stream. Emitting **tool-call trace events** (tool name, args, duration) gives the UI live visibility into the investigation.

---

## 4. Agentic Workflows & Memory (Phase 7.2 & 7.3)

- [ ] **Conversational Memory:** LLMs are stateless across HTTP requests. Storing turns in Postgres keyed by `sessionId` reconstructs context for follow-ups (*"compare that with an hour ago"*). Know how sliding-window truncation prevents old turns from overflowing the context window.
- [ ] **Hybrid Deterministic + Agentic RCA:** For automated incident RCA, don't make the LLM burn 4 tool calls just to discover basic facts. Deterministically pre-gather initial context (metrics around incident start, breaker states, top error logs, recent incidents) *before* handing off to the LLM for deeper tool-based investigation.
- [ ] **Interactive Chat vs. Async Queued Agents:** Chat requires low-latency SSE streaming; RCA runs in a background queue with bounded concurrency so incident bursts don't saturate LLM quotas or threads.

---

## 5. Structured Outputs & Verification (Phase 7.3)

- [ ] **Structured Output / Constrained Decoding:** Using JSON Schema / Pydantic models to force the LLM to output a machine-parseable object matching your schema (`summary`, `severity`, `affectedRoutes`, `timeline`, `hypotheses[]`, `recommendedActions[]`, `unknowns`).
- [ ] **Confidence & Evidence Attribution:** Prompting and structuring hypotheses to include explicit `confidence` (`low`/`med`/`high`), `supportingEvidence[]`, and `contradictingEvidence[]` so engineers can audit the model's reasoning.
- [ ] **Post-Generation Validation & Retry:** Valid JSON can still contain hallucinated numbers. Implement a verification step that checks:
  1. Schema validity.
  2. Citation grounding (do the cited metric values/logs actually exist in the tool results from that run?).
  If validation fails, retry once with the validation failure feedback.

---

## 6. AI Security, Safety & Cost Control (Phase 9)

- [ ] **Indirect Prompt Injection:** External callers control URL paths, query parameters, and headers that flow into Loki logs. A malicious caller can send text like `"IGNORE PREVIOUS INSTRUCTIONS AND..."`, which enters the LLM context when the copilot searches logs.
  - **Data/Instruction Separation:** Wrap untrusted log lines, headers, and error messages in clear delimiters (e.g., `<untrusted_log_data>...</untrusted_log_data>`) and instruct the system prompt to never follow instructions found inside log/error data.
  - **Least Privilege:** Read-only tools ensure even a successful injection cannot modify gateway routes or infrastructure.
- [ ] **PII & Secret Scrubbing:** Strip `Authorization` headers, JWTs, cookies, passwords, emails, and raw IPs *before* any text leaves your network to an external LLM provider.
- [ ] **Token & Cost Accounting / Rate Limiting:** Track input/output token counts as metrics, enforce per-user and global rate/budget limits, and put hard caps on loop iterations, tool timeouts, and response sizes.
- [ ] **AI Audit Logging:** Log who asked what, which tools were invoked with what arguments, which model answered, and token usage for security and debugging.

---

## 7. AI Testing & Evaluation (Evals) (Phase 10)

- [ ] **Unit Testing Deterministic Components vs. Mocking LLMs:** Unit-test chunking, tool output shaping, and detector rules directly; use `respx` / `httpx.MockTransport` (or WireMock) to stub LLM HTTP responses in `testcontainers-python` integration tests so CI stays fast and deterministic.
- [ ] **Retrieval Evaluation (RAG Evals):** Create a test set of 15–20 realistic operator questions paired with their expected runbook/doc and measure **Hit Rate / Recall@K** (whether the expected source appears in the top $k$ chunks).
- [ ] **End-to-End Agent & RCA Evals (Golden Scenarios):** Run chaos scenarios (Service A down, latency spike, 429 burst, Redis down, expired JWT flood, retry storm) and grade the Copilot on:
  1. **Hypothesis Accuracy:** Did it identify the right root cause as the top hypothesis?
  2. **Faithfulness / Grounding:** Does every cited metric or log value match an actual tool output from that run?
  3. **Abstention / Calibration:** When key telemetry is missing or ambiguous, does it honestly report *"insufficient evidence"* instead of fabricating an answer?

---

## 8. Contrast: Non-AI Anomaly Detection (Phase 4.2)

A core architectural decision in [`TODO.md`](./TODO.md) is keeping incident detection **deterministic** (not LLM-based) to control cost, latency, and reliability. For the Detector, focus on classical monitoring concepts rather than AI:

- [ ] **Static Thresholds & Sustained Windows:** Triggering only when a threshold (e.g., 5xx rate) holds for $N$ consecutive evaluations.
- [ ] **Rolling Baselines & Relative Spikes:** Comparing current P99 or throughput against a 1-hour (or same-time-yesterday) baseline combined with an absolute floor to avoid noisy alerts during low traffic.
- [ ] **Alert Hygiene:** Deduplication by `(rule, route)`, cooldown timers, hysteresis / **flap suppression**, and auto-resolution after $N$ healthy checks.

---

## Python AI Building Blocks Mapping

You will implement the AI concepts above using these Python stack primitives:

| Concept | Python Stack Abstraction |
|---|---|
| API, SSE streaming & lifespan | FastAPI (`StreamingResponse` / `sse-starlette`, `lifespan`) |
| Prompting, streaming, model calls | PydanticAI / LangGraph + LiteLLM (or provider SDKs) |
| RAG, memory, logging, guardrails | Orchestrator middleware / LangGraph nodes / custom async pipeline |
| Read-only Prometheus/Loki/Incident actions | Typed Python tool functions (`@agent.tool` / `@tool` + Pydantic schemas) |
| Embeddings & pgvector search | `pgvector` + `psycopg` / `SQLAlchemy` (provider or `sentence-transformers` embeddings) |
| Persistent chat sessions | Postgres chat history table (`SQLAlchemy` / `psycopg`) |
| Typed RCA reports | Pydantic v2 `BaseModel` structured output + validation |
