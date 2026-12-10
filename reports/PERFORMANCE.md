# Performance

Measured on 2026-12-10 (final, frozen prompt) with `anthropic:claude-sonnet-5-5` and `REASONING_EFFORT=medium`. The set is 20 single-turn questions: the 10 `brief` and 10 `unseen` eval questions. Questions ran one at a time on a laptop, with no other load.

## Headline numbers

| Metric | p50 | p90 | p95 | max | mean |
|---|---|---|---|---|---|
| Total latency, question → final card (s) | 11.9 | 23.2 | 23.4 | 26.5 | 14.0 |
| **Time to first streamed text, TTFS (s)** | 2.9 | 5.6 | 10.4 | 10.5 | 3.7 |
| Time to first answer text (s) | 10.5 | 18.1 | 19.0 | 21.1 | 11.3 |
| Time to first tool call (s)¹ | 3.8 | 5.4 | 5.8 | 5.8 | 3.9 |
| **Cost per question / turn (USD)** | 0.024 | 0.045 | 0.046 | 0.048 | 0.026 |
| Tool calls per question | 2 | 6 | 6 | 9 | 2.8 |
| Input tokens per question (includes cache) | 25.7k | 66.8k | 87.1k | 122.4k | 40.1k |
| Output tokens per question | 1.7k | 3.0k | 3.0k | 3.2k | 1.8k |

¹ 17 of 20 questions; the other 3 answered from the docs without a tool call.

- **Error rate:** 0% (0/20) crashed or returned an error. **Step-limit rate:** 0% (0/20). The benchmark reports this separately, because a step-limit card is a clean "unanswerable" rather than an error and would otherwise hide inside the success count. A correct decline (e.g. the delete-orders request) counts as success; correctness itself is measured by the eval suites, not here.
- **Cache hit ratio:** 95.5% of input tokens were read from the prompt cache.
- **Total spend for the run:** $0.53 for 20 queries.
- **By suite:**
  - `brief`: p50 14.8s, p95 26.5s, mean $0.032.
  - `unseen`: p50 10.0s, p95 23.2s, mean $0.021.
  - Declines and doc-only questions (delete request, reporting week, refunds, unrecorded creative data) finish in about 3–8s with 0–1 tool calls.
- **Versus the 9 Dec run (older prompt):** p50 latency 15.6s → 11.9s and p95 33.4s → 23.4s; mean cost $0.024 → $0.026, because the longer final prompt adds cached input to every model call. Single runs on a laptop, so treat the latency change as indicative.

### Metric definitions

- **TTFS:** the first thinking or answer text that reaches the UI. This is when the user sees the agent working. Tool-trace events can appear earlier.
- **Time to first answer text:** when the answer card starts streaming. Most of the time before it is SQL work.
- **Cost:** per user question, i.e. one turn from question to final card, summing every model call in that turn. SQL itself is free (local SQLite); each tool call adds cost only because it triggers another model round trip. Estimated from token usage at Claude 5.5 list prices: Sonnet $2 input, $0.10 cache read, $2.50 cache write and $10 output per million tokens (`evals/run_evals.py::estimate_cost_usd`). It is not taken from an invoice.
- **Percentiles:** nearest-rank. With n=20, p95 is the second-slowest query, so treat the tails as indicative, not precise.

## Finding: step limit (fixed)

The first benchmark run used the old `recursion_limit=50`. Results:

- 1 of 20 queries (US Meta spend) used 27 tool calls and hit the step limit.
- That query recorded $0 cost because the step-limit path emitted no usage event.
- Across that run, p95 tool calls was 18 and p95 latency 36.4s.

Re-running the same question alone took 3 tool calls, so the long tool loops are intermittent, not tied to a particular question.

Fixes:

- The limit is now 80, which allows about 39 tool calls (`backend/fizzwell/config.py`).
- The step-limit path now emits a `usage` event, so spend is counted. `backend/tests/test_core_hardening.py` covers this.

Both later runs (9 and 10 Dec) are after the fix: at most 9 tool calls, 0 errors.

## What drives latency

- Each tool call is a full model round trip, and the median query needs 2 of them.
- SQLite is not a factor: queries average under 5 ms ([`SQLITE_BENCHMARK.md`](SQLITE_BENCHMARK.md)).
- The gap between first tool call (mean 3.9s) and first answer text (mean 11.3s) is the model working through tool results before it writes the card.
- Most of the variance comes from multi-step reconciliations (ROAS cross-checks, CAC with docs), not from SQL.

## Re-run

```bash
uv run python -m scripts.benchmark --suite brief      # ~$0.32, ~2.5 min
uv run python -m scripts.benchmark --suite unseen     # ~$0.21, ~2 min
# options: --runs N  --concurrency N  --out DIR
```

Each run writes `evals/results/bench-<suite>-<UTC>.md` and a `.json` file with per-question rows. This report uses [`bench-brief-20261210T040613Z`](../evals/results/bench-brief-20261210T040613Z.md) and [`bench-unseen-20261210T040814Z`](../evals/results/bench-unseen-20261210T040814Z.md); the 9 Dec comparison uses `bench-brief-20261209T070812Z` and `bench-unseen-20261209T071218Z`.

## Limits of this measurement

- **Correctness is not measured here.** The eval suites check answers.
- **Single-user load only:** concurrency 1, one run per question, one machine and network.
- **Multi-turn and trap suites (`stress`, `golden`) are excluded.** They cost more per conversation: about $0.07–0.08 per case at the same rates.
