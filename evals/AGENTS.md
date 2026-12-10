# Evaluation Suite Guide (`evals/`)

Checks accuracy, doc grounding, read-only safety, and — most of all — behaviour on questions the prompt was never tuned on. Spec: `SPEC.md` §7.

## Suites (`datasets.py`)
1. `brief` — Q1–Q10 from the brief.
2. `unseen` — tuning set covering all 7 tables and the docs (products/flavours, refunds, affiliates, reporting conventions, promotions, subscriptions, out-of-range dates, unrecorded metrics, non-comparable sums, write attempts via prompt injection).
3. `holdout` — ≥ 5 cases written before tuning starts and **run only at the final check**. Never change the prompt in response to a holdout failure without moving that case to `unseen` and writing a new holdout case.
4. `stress` — extended stress suite (easy, medium, hard, trap, clarify, multi-turn); `all` runs `brief + unseen` (holdout only when requested explicitly), `full` runs `all + stress`.

## Ground Truth
- Expected figures are computed by SQL in `scripts/verify_ground_truth.py` at eval time. No literal expected numbers in `datasets.py`.
- Each case lists required **signals** (figure within tolerance, cites a doc, mentions a caveat, declines, challenges premise). Check exact `status` only where a single status is clearly correct.

## Runner (`run_evals.py`, `uv run fizzwell eval`)
- `--suite brief|unseen|holdout|stress|all|full`, `--runs N` (stability), `--concurrency N` (default 7), `--judge` (cross-family binary PASS/FAIL LLM-as-judge rubric: `accurate`, `grounded`, `caveats_complete`, `concise`), `--judge-model <provider:model>`.
- SHA-256 of `fizzwell.db` and `docs/` before and after; fail on any change.
- Prints a pass/fail table and token totals; writes JSON + Markdown to `evals/results/` (gitignored except the runs the README cites).

## Isolation
- Nothing in `evals/` or `scripts/` is imported by `backend/fizzwell/agent/`.

## Completion Criterion
- `uv run fizzwell eval --suite all` completes, prints the summary, and confirms hashes unchanged.
