# AI Concepts to Learn — AI Operations Copilot (MVP)

Companion learning guide to [`TODO.md`](./TODO.md). Focused on the **minimum AI concepts** needed to build and run the Python MVP.

---

## Quick Map: Concept → TODO Phase

| Area | Phase | Core Purpose |
|---|---|---|
| 1. LLM Fundamentals & Grounding | Phase 7.2 | Prompting, token budgets, preventing hallucinations |
| 2. Simple RAG with `pgvector` | Phase 6 | Indexing & retrieving Markdown runbooks |
| 3. Tool Calling & Agent Loop | Phase 7.1, 7.2 | Letting the LLM query Prometheus, Loki, and runbooks |
| 4. Chat Memory & Hybrid RCA | Phase 7.2, 7.3 | Multi-turn chat + automated incident RCA |
| 5. Structured Outputs | Phase 7.3 | Getting typed Pydantic JSON for RCA reports |
| 6. Basic MVP Guardrails | Phase 9 | Read-only tools, hard caps, keeping keys safe |
| 7. Deterministic Detection | Phase 4.2 | Why simple Python threshold rules open incidents, not the LLM |

---

## 1. LLM Fundamentals & Grounding (Phase 7.2)

- [✅] **Tokens & Tokenization:** LLMs read and emit sub-word chunks called *tokens* (~3–4 English characters per token), not words or characters. Cost, latency, and limits are all measured in tokens.
  - Ans: Collection of words that have a semantic meaning to AI.

- [✅] **Context Window Budgeting:** Everything sent in a single LLM request shares one fixed context window:
  ```text
  System Prompt + Chat History + RAG Chunks + Tool Schemas + Tool Results + Model Output <= Context Window
  ```
  You must cap history, RAG chunks, and tool responses (e.g., max 50–100 log lines) so they never overflow or degrade reasoning ("lost in the middle").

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

## 2. Simple RAG with `pgvector` (Phase 6)

- [✅] **Embeddings:** Neural models that convert text into numerical vectors so similar passages sit close together.
  - **Rule:** Always use the *exact same* embedding model for both ingesting runbooks and querying them.
  
- [✅] **Heading-Based Chunking:** Split your Markdown runbooks by `##` headings so each chunk is a complete section (e.g., *Symptoms*, *Mitigation*) with its heading and filename kept as metadata.

- [✅] **Vector Search (`pgvector`):** Store chunks + embeddings in Postgres and retrieve the top $k$ (e.g., 3) most similar chunks using cosine distance (`<=>`).

- [✅] **RAG as a Tool:** Expose `search_runbooks(query)` as a tool the LLM can call whenever it needs troubleshooting steps.

---

## 3. Tool Calling & Agent Loop (Phase 7.1 & 7.2)

- [✅] **How Tool Calling Works:** The LLM doesn't run code directly:
  1. Your Python app sends the prompt + tool schemas (function names, docstrings, parameter types).
  2. The LLM replies with a tool call request (e.g., `get_latency_percentiles(route="service-a", window="15m")`).
  3. Your app runs the Python function and sends the JSON result back to the LLM.
  4. The LLM repeats until it has enough data, then writes the final answer.

- [✅] **Tool Descriptions Matter:** The LLM picks tools and arguments purely from your Python function names, docstrings, and type hints (`Literal`, `int`, `str`). Clear docstrings = fewer bad calls.

- [✅] **Compact Tool Outputs:** Return clean, small JSON with **units and time windows** (e.g., `{"route": "service-a", "p99_ms": 1420, "window": "15m"}`) rather than raw Prometheus/Loki dumps.

- [✅] **Read-Only Boundaries:** Never let the LLM write raw PromQL/LogQL or mutate anything. Fixed Python functions prevent syntax errors and accidental changes.

---

## 4. Chat Memory & Hybrid RCA (Phase 7.2 & 7.3)

- [✅] **Sliding-Window Chat History:** Store chat turns in Postgres keyed by `session_id` and pass only the last $N$ messages (e.g., last 10) so follow-ups (*"compare that with an hour ago"*) work without blowing up the context window.

- [✅] **Pre-Gathered RCA Context:** When an incident opens, fetch the current metrics, breaker states, and last ~20 error logs in Python *first*, then hand that bundle to the LLM to write the RCA. It's faster and cheaper than making the LLM do 5 tool calls from scratch.

---

## 5. Structured Outputs (Phase 7.3)

- [✅] **Pydantic Structured Output:** Define a Pydantic `BaseModel` (e.g., `RCAReport` with `summary`, `severity`, `likely_cause`, `evidence`, `recommended_steps`) and have the LLM return JSON validated against it. That way your React UI can render the RCA cleanly every time.

---

## 6. Basic MVP Guardrails (Phase 9)

- [✅] **Hard Caps:** Limit max tool calls per question (e.g., 6), max log lines returned (e.g., 50–100), and HTTP request timeouts.

- [✅] **Secrets Hygiene:** Keep LLM API keys in `.env` (gitignored) and never log them.

---

## 7. Contrast: Deterministic Incident Detection (Phase 4.2)

- [✅] **Why Not LLM Detection?** Running an LLM every 15 seconds on metrics is slow and expensive. Use simple Python threshold checks (e.g., `error_rate > 5%`, `p99 > 1000ms`, `breaker == OPEN`) with basic deduplication (one `OPEN` incident per `(rule, route)` at a time), and only call the LLM *after* an incident opens.

---

## Python MVP Building Blocks

| Concept | Python MVP Tooling |
|---|---|
| HTTP API & SSE streaming | `FastAPI` (`StreamingResponse`) |
| LLM calls, tools & structured output | `pydantic-ai` (or `langgraph` / official provider SDK) + `Pydantic` v2 |
| Prometheus & Loki queries | `httpx.AsyncClient` |
| Vector store & app DB | `PostgreSQL` + `pgvector` + `psycopg` |
| Background detector loop | `asyncio.create_task` in FastAPI `lifespan` |
