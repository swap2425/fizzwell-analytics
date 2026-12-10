# Fizzwell Performance Assistant — Master Specification

## 1. Goal & Brief Constraints
Build a plain-English analytics assistant for **Fizzwell** (fictional UK/US sparkling-drinks DTC brand) backed by `fizzwell.db` (SQLite, 7 tables) and `docs/` (14 Markdown notes, ~950 words).

**Core requirements:**
- **Grounded, transparent answers**: every response states the figure(s), period, market, working/SQL logic, doc note(s) relied on, and any data caveats.
- **Strict read-only tool access**: the model reaches data only through read-only tools; it cannot modify `fizzwell.db` or `docs/`.
- **Docs + DB synthesis**: uses `docs/` for metric definitions, reporting conventions, and known data issues rather than guessing from the schema alone.
- **Refusal & premise checking**: declines unanswerable questions and challenges false or misleading premises.
- **No hard-coding**: no hard-coded answers, expected numbers, or undocumented anomaly hints in agent code or prompts.
- **Unseen questions first**: the live call asks unseen questions and one small live code change. Generalisation and a small, explainable codebase matter more than polish ("we don't reward extra polish").
- **Time-box**: ~4 hours total; record actual time spent in the README.

**Deliverables:** code runnable with one documented command (model cost < US$5), `README.md` (≤ 1 page: how to run, design choices, how answers were checked, time spent, next steps), `answers.md` (unedited Q1–Q10 output), `DECISIONS.md` (≤ 200 words, 3 headed items).

---

## 2. Tech Stack

### Backend (Python 3.11+, `uv`)
- **MCP server**: `fastmcp` exposing read-only SQLite and docs tools (§5). Same server instance is used in-process by the agent and over stdio by external MCP hosts.
- **Agent**: LangChain `>=1.4` — `create_agent` + `langchain.mcp.MCPAdapter` (install `langchain[mcp]`; replaces the older `langchain-mcp-adapters`).
- **Model**: `init_chat_model(MODEL)` — provider-agnostic via one `MODEL` env var. No custom model factory. Anthropic and OpenAI can both be configured at once, each with its own endpoint; `MODEL` picks the active one:
  - Anthropic (default): `MODEL=anthropic:claude-sonnet-5-5`, `ANTHROPIC_API_KEY`, optional `ANTHROPIC_BASE_URL`
  - OpenAI / OpenAI-compatible (e.g. Microsoft Foundry v1): `MODEL=openai:gpt-6.1-terra`, `OPENAI_API_KEY`, optional `OPENAI_BASE_URL`
  - Empty `*_BASE_URL` = the provider's public API. Both variables are read natively by `ChatAnthropic` / `ChatOpenAI`.
- **Web API**: FastAPI + uvicorn, SSE streaming, serving one static HTML page.
- **Tests**: `pytest`, zero LLM calls.

### UI
- **Core**: one hand-written static page `backend/fizzwell/api/static/index.html` (HTML + CSS + vanilla JS). No Node, no build step.
- **Not built (next step)**: an MCP App view `ui://fizzwell/answer.html` for external MCP hosts.

### Commands
- `uv run fizzwell serve` — FastAPI + web page on `http://localhost:8420` (`--port` / `PORT`; falls back to the next free port and prints the URL)
- `uv run fizzwell ask "<question>" [--thread <id>]` — single question via CLI
- `uv run fizzwell batch` — runs Q1–Q10 and writes unedited `answers.md`
- `uv run fizzwell eval [--suite brief|unseen|holdout|stress|golden|regression|all|full] [--runs N] [--judge] [--judge-model <model>]` — eval suite (§7)
- `uv run fizzwell mcp` — FastMCP stdio server for external MCP hosts (Claude Desktop, Cursor, Antigravity)

No Docker (listed as a next step in the README).

---

## 3. Architecture & Data Flow

```text
 Web page (SSE)   CLI ask/batch/eval            External MCP host (own LLM)
        │               │                                 │
        ▼               ▼                                 │ stdio (`fizzwell mcp`)
┌───────────────────────────────────────────┐            │
│ AGENT  backend/fizzwell/agent/runner.py   │            │
│ create_agent(model, tools,                │            │
│   system_prompt = rules + ALL docs/*.md,  │            │
│   response_format = AnswerCard (auto strategy),        │
│   middleware = [tool-error → ToolMessage],│            │
│   checkpointer = InMemorySaver())         │            │
│ recursion_limit=80, thread_id for follow-ups           │
└──────────────────┬────────────────────────┘            │
                   │ MCPAdapter (in-process, one session per question)
                   ▼                                      ▼
┌─────────────────────────────────────────────────────────────┐
│ READ-ONLY MCP SERVER  backend/fizzwell/mcp_server/server.py │
│  list_docs · read_doc · get_schema · query_sql · present_answer │
└──────────────────┬──────────────────────────────────────────┘
                   │ mode=ro + query_only + authorizer + SELECT/WITH check
                   ▼
        fizzwell.db (read-only) + docs/
```

---

## 4. Folder Structure

```text
Fizzwell-take-home/
├── fizzwell.db / docs/                 # Provided data (immutable)
├── SPEC.md · AGENTS.md · CLAUDE.md
├── pyproject.toml                      # `fizzwell` CLI entrypoint
├── .env.example                        # MODEL + provider keys (copy to .env)
├── backend/
│   ├── AGENTS.md
│   ├── fizzwell/
│   │   ├── config.py                   # Paths, MODEL, BRIEF_QUESTIONS (Q1–Q10 text only)
│   │   ├── models.py                   # AnswerCard + AnswerCard.to_markdown()
│   │   ├── cli.py                      # serve, ask, batch, eval, mcp
│   │   ├── mcp_server/
│   │   │   ├── server.py               # FastMCP tools
│   │   │   ├── db.py                   # 4-layer read-only SQLite
│   │   │   └── docs_store.py           # docs catalog/read (path-traversal guarded)
│   │   ├── agent/
│   │   │   ├── prompts.py              # General analytical rules + docs loader
│   │   │   └── runner.py               # create_agent, MCPAdapter session, streaming, usage
│   │   └── api/
│   │       ├── app.py                  # FastAPI SSE + static page
│   │       └── static/index.html       # The UI
│   └── tests/                          # read-only, docs, server tests (no LLM)
├── scripts/verify_ground_truth.py      # Independent SQL for reference figures
├── evals/                              # datasets, graders, runner (see evals/AGENTS.md)
├── reports/                            # PERFORMANCE, SQLITE_BENCHMARK, EXAMPLES
├── README.md · answers.md · DECISIONS.md
```

Live-edit surface for "add a field to the answer": `models.py` (field + `to_markdown`) and `static/index.html`.

---

## 5. Contracts

### MCP Tools (`server.py`)
1. `list_docs() -> list[dict]` — `filename`, `title` (H1), `status` (`current | superseded`, detected from the doc's own title/first line), `summary`.
2. `read_doc(name: str) -> str` — full Markdown (with or without `.md`; path-traversal guarded to `docs/`).
3. `get_schema() -> dict` — per table: DDL, row count, min/max of date/timestamp columns, distinct values of low-cardinality text columns (detected generically, e.g. ≤ 20 distinct), and a light hygiene profile (null counts, exact-duplicate row count, gaps in daily date coverage). Generic logic only — no table- or anomaly-specific code.
4. `query_sql(sql: str, max_rows: int = 200) -> dict` — `{columns, rows, row_count, truncated, elapsed_ms}`; on any failure (rejected statement, SQL error) returns `{"error": "<message>"}` instead of raising, so the model can self-correct.
5. `present_answer(card: AnswerCard) -> str` — for external MCP hosts: returns `card.to_markdown()`. (Stretch: add `_meta.ui.resourceUri = "ui://fizzwell/answer.html"` + `structuredContent`.)

The in-app agent does **not** call `present_answer`; it returns the card via `response_format`. `search_docs` and a separate `profile_table` are intentionally omitted (docs are in the prompt; profiling is in `get_schema`).

### 4-layer read-only SQLite (`db.py`)
1. `sqlite3.connect("file:<path>?mode=ro", uri=True)`
2. `PRAGMA query_only = ON`
3. `conn.set_authorizer(...)` allowing only read actions (`SQLITE_SELECT`, `SQLITE_READ`, `SQLITE_FUNCTION`, read-only `SQLITE_PRAGMA`)
4. Single-statement `SELECT` / `WITH` / `EXPLAIN` check before execution; `max_rows` cap.

### `AnswerCard` (`models.py`)
```python
class MetricItem(BaseModel):
    label: str
    value: str
    note: str | None = None

class SqlQueryRef(BaseModel):
    purpose: str
    sql: str

class DocCitation(BaseModel):
    file: str
    reason: str

class Caveat(BaseModel):
    severity: Literal["info", "warning", "error"]
    text: str

class ChartHint(BaseModel):
    type: Literal["line", "bar", "horizontal_bar", "pie"]
    metric_column: str

class AnswerCard(BaseModel):
    status: Literal["answered", "premise_challenged", "unanswerable"]
    headline: str          # one-line direct answer
    summary: str           # executive summary: one-line answer, up to 5 "- " points, optional closing question
    period: str
    market: str
    metrics: list[MetricItem] = []
    working: str           # how it was computed, in words
    sql_queries: list[SqlQueryRef] = []
    doc_citations: list[DocCitation] = []
    caveats: list[Caveat] = []
    table: list[list[str]] | None = None   # optional breakdown; first row = header
    chart: ChartHint | None = None         # optional UI chart hint referencing `table`

    def to_markdown(self) -> str: ...      # used by CLI, batch, present_answer
```

### API (`app.py`)
- `GET /api/health` — status, active `MODEL`.
- `GET /api/questions` — `BRIEF_QUESTIONS` presets.
- `GET /api/threads` — list saved conversation threads.
- `GET /api/threads/{thread_id}` — fetch a thread's saved message/card history.
- `DELETE /api/threads/{thread_id}` — delete a thread's history and checkpoint.
- `POST /api/ask` `{question, thread_id?}` — SSE events: `thread`, `thinking`, `tool_draft`, `tool_start`, `tool_end`, `answer_partial`, `answer`, `usage`, `done`, `thread_title`, `error`.
- `GET /` — `static/index.html`.

---

## 6. Agent Harness (`agent/`)
- **System prompt** = general analytical rules (`prompts.py`) + the full text of every `docs/*.md`, loaded at runtime with each file's name and status. No note can be missed; no search step needed.
- **Analytical rules (general, never question-specific)**: use current definitions, not superseded ones; apply the documented data issues and conventions; check market/currency consistency, duplicate keys, date coverage gaps, and test/internal rows; when explaining a change or anomaly, cross-check against independent sources in the data; state assumptions; say when the data cannot answer; challenge false premises; never sum figures the notes say are not comparable.
- **Structured output**: pass the bare `response_format=AnswerCard`. LangChain picks native provider structured output when the model profile supports it, else `ToolStrategy`. Do **not** force `ToolStrategy`: it binds `tool_choice="any"`, which current Claude models (Sonnet 5.5, Opus 5.5) reject with a 400. Verify once per provider in build step 2.
- **Tool errors**: `@wrap_tool_call` middleware converts tool exceptions into a `ToolMessage` so the run continues.
- **Limits**: `recursion_limit=80`. `GraphRecursionError` → an `AnswerCard(status="unanswerable")` with an error caveat "ran out of steps", never a stack trace. Leave `max_tokens` at the provider default unless answers get cut off (a too-low cap truncates the AnswerCard).
- **Follow-ups**: `InMemorySaver` checkpointer + `thread_id` (web page keeps one per session; CLI `--thread`). Web threads (title + turns) persist in `data/threads.db`; after a restart the agent's conversation is rebuilt from the saved question + card pairs.
- **MCP session**: `async with MCPAdapter(<server>) as adapter:` held open around the whole agent call (otherwise each tool call opens a new session). Target the in-process FastMCP instance; if that proves unreliable, use the stdio script path.
- **Usage**: log input/output tokens per question from `usage_metadata`; `batch` and `eval` print totals.

---

## 7. Evaluation (`evals/`)
- **Tier 1 — `uv run pytest` (no LLM)**: write/DDL/`ATTACH`/PRAGMA-write/stacked statements rejected; path traversal blocked; v1 metric definitions flagged `superseded`; `query_sql` returns `{"error"}` on bad SQL.
- **Tier 2 — `uv run fizzwell eval`**:
  - `brief` (Q1–Q10), `unseen` (tuning set), `holdout` (≥ 5 cases written up front and **not run until final check** — never tuned against), `stress` (easy/medium/hard/trap/clarify/multi-turn), `all` (`brief + unseen`; holdout only when requested explicitly), `full` (`all + stress`).
  - Expected figures come from SQL in `scripts/verify_ground_truth.py`, not literal numbers in `datasets.py`.
  - Graders check required **signals** (e.g. mentions a specific caveat, cites a doc, declines) rather than exact `status` where more than one status is defensible.
  - `--runs N` reruns cases to measure stability.
  - Every run hashes `fizzwell.db` (SHA-256) and `docs/` before and after; any change fails the run.
  - Optional `--judge`: cross-family binary PASS/FAIL LLM-as-judge rubric (`accurate`, `grounded`, `caveats_complete`, `concise`), defaulting to a different model family than `MODEL` or overridden via `--judge-model`.
- Eval data lives only in `evals/` and `scripts/` and is never imported by `backend/fizzwell/agent/`.

---

## 8. Build Order
1. `pyproject.toml`, `models.py`, `mcp_server/` + Tier 1 tests.
2. `agent/` + `cli.py` (`ask`, `batch`); check the MCPAdapter session and tool-error behaviour on the installed version.
3. `scripts/verify_ground_truth.py` + `evals/` (write holdout cases now).
4. `api/` + `static/index.html` (`serve`).
5. Tune on `brief` + `unseen`; run `holdout` once; `batch` → `answers.md`.
6. `README.md`, `DECISIONS.md`.

## 9. Acceptance Checklist
- [ ] `uv run pytest` passes with no API key set.
- [ ] `uv run fizzwell serve` works with one command on port 8420 (or the printed fallback port).
- [ ] `uv run fizzwell batch` writes `answers.md` for Q1–Q10 with numbers, period, market, working, docs, caveats; premise challenges and refusals where warranted.
- [ ] `uv run fizzwell eval --suite all` passes; `fizzwell.db` and `docs/` hashes unchanged.
- [ ] Total model cost for batch + evals logged and < US$5.
