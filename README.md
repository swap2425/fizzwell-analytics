# Fizzwell Performance Assistant

Ask a question in plain English; the assistant reads the docs, runs read-only SQL and returns an answer card: number, period, market, method, SQL, notes relied on and data caveats. It declines or challenges the question when that is the right answer. Output for Q1–Q10: [`answers.md`](answers.md). Decisions: [`DECISIONS.md`](DECISIONS.md).

## How to run it

```bash
cp .env.example .env   # set ANTHROPIC_API_KEY (other providers: see .env.example)
uv sync
uv run fizzwell serve  # web UI on http://127.0.0.1:8420
```

- `uv run fizzwell ask "What was UK CAC in September 2026?"`: terminal answer (`--thread <id>` for follow-ups). About $0.03.
- `uv run fizzwell batch`: re-runs Q1–Q10 into `answers.md`. About $0.60.
- `uv run fizzwell eval --suite regression`: live evals (`brief`, `unseen`, `holdout`, `stress`, `golden`, `regression`, `all`).
- `uv run fizzwell mcp`: the same read-only tools over stdio for any MCP host.
- `uv run pytest`: 193 offline tests (SQL safety, graders, API, UI logic), no model cost.

## Main design choices

- **MCP tools over a read-only database.** [`query_sql`, `get_schema`, `list_docs`, `read_doc`](backend/fizzwell/mcp_server/server.py) are the agent's only access. [`db.py`](backend/fizzwell/mcp_server/db.py) opens SQLite `mode=ro` with `query_only`, an allow-list authorizer (no writes, no `load_extension`), `SELECT`/`WITH` validation and a 3 s timeout. SQL errors come back as data so the agent corrects itself.
- **All 14 notes in the prompt, re-read on every question.** The notes are short (~950 words), so they go into the system prompt with a compact schema profile instead of a search step ([`prompts.py`](backend/fizzwell/agent/prompts.py)). Superseded definitions are flagged, and a doc edit applies on the next question.
- **General rules, no answers.** The prompt teaches checks (current definitions, currency, date gaps, duplicate keys, platform vs store figures), with no expected numbers or named anomalies. One [`AnswerCard`](backend/fizzwell/models.py) drives the UI, CLI and `answers.md`, and lists only SQL that actually ran.
- **SQLite as given, not PostgreSQL.** At 1.9 MB (31.7k rows) queries take ~5 ms ([benchmark](reports/SQLITE_BENCHMARK.md)). Querying the given file keeps one source of truth, a one-command setup and read-only enforced at the file; a server pays off only at warehouse scale.
- **LangChain `create_agent`, not Google ADK.** ADK is built around Gemini, which I don't have access to. LangChain gives a provider-neutral model switch (`MODEL`, default `anthropic:claude-sonnet-5-5`), an MCP adapter for the tools, and middleware for prompt caching, in a loop small enough to change live. Sonnet is the default because I tuned and evaluated on it; an OpenAI model ran on the same code but on an older prompt.
- **One-file UI, no build step** ([`index.html`](backend/fizzwell/api/static/index.html)): live tool trace, follow-up threads, charts, CSV/Excel export.

## How I checked the answers

- **Reference figures come from SQL, not from me.** [`verify_ground_truth.py`](scripts/verify_ground_truth.py) computes every expected figure from the database at eval time; the [eval cases](evals/datasets.py) hold no literal answers. Every run hashes `fizzwell.db` and `docs/` before and after.
- **Strict graders** ([`graders.py`](evals/graders.py)): each figure within tolerance and bound to the right label, plus required doc citations, caveats, declines and premise challenges.
- **Results on the final prompt** (Sonnet 5.5, one run each): [regression](evals/results/eval-regression-20261209T194337Z-f5f251.md) 17/17 (cases built from the agent's own past mistakes), [golden](evals/results/eval-golden-20261209T183439Z-9541bd.md) 18/18, [brief](evals/results/eval-brief-20261209T183538Z-d3160e.md) 10/10, [unseen](evals/results/eval-unseen-20261209T183630Z-e5db61.md) 10/10, [holdout](evals/results/eval-holdout-20261209T183716Z-18666a.md) 8/8 (never tuned on), [stress](evals/results/eval-stress-20261209T183238Z-5462ee.md) 21/22 (one count read a different way: 212 identical repeated lines vs 251 repeated order+SKU pairs). Earlier 3× runs ([regression](evals/results/eval-regression-20261209T132803Z-666539.md), [golden](evals/results/eval-golden-20261209T131611Z-915b61.md), [stress](evals/results/eval-stress-20261209T131152Z-191cd1.md)) were reviewed by hand; each miss led to a general prompt rule or, where the agent was right, a grader fix.
- **Read by hand:** [trap catches](reports/EXAMPLES.md), verbatim. Final runs and `answers.md` predate a one-phrase prompt wording change; only regression was re-run after it.
- **Speed and cost** ([report](reports/PERFORMANCE.md)): median 11.9 s per answer, first text after 2.9 s, ~$0.026 per question, 0 errors in 20.

## Limitations, time spent, next steps

- Agent memory is in-process: thread history survives a restart, but earlier turns' SQL does not.
- No per-campaign CAC: orders carry only a last-click channel ([`channel-glossary.md`](docs/channel-glossary.md)). Platform metrics are compared within a platform only ([`metric-definitions.md`](docs/metric-definitions.md)).
- **Time spent:** ~5 hours.
- **Next:** persist agent memory with the threads; 3× eval runs with an LLM judge per release (`--judge` exists); a read-only warehouse replica if the data outgrows SQLite (1.9 MB today).

Contracts and build notes: [`SPEC.md`](SPEC.md), [`AGENTS.md`](AGENTS.md).
