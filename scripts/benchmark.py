"""Latency/cost benchmark over ask_stream. Run from the repo root: `uv run python -m scripts.benchmark`.
Real-model runs are paid; default concurrency 1
so parallel requests do not distort latency (raise --concurrency only to measure throughput)."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from datetime import datetime, timezone
from typing import Any

from evals.datasets import get_cases
from evals.run_evals import estimate_cost_usd
from fizzwell.agent.runner import _recursion_limit_card, ask_stream
from fizzwell.config import BRIEF_QUESTIONS, REPO_ROOT, get_model_name

RESULTS_DIR = REPO_ROOT / "evals" / "results"


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile (pct in 0-100); None for empty input."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(pct / 100 * len(ordered)), 1) - 1]


async def time_question(question: str, model: str) -> dict[str, Any]:
    """Consume ask_stream for one question; timestamps in seconds from request start."""
    t0 = time.perf_counter()
    row: dict[str, Any] = {"question": question, "tool_calls": 0, "status": None, "error": None, "step_limit": False}
    usage: dict[str, Any] = {}

    def mark(key: str) -> None:
        row.setdefault(key, time.perf_counter() - t0)

    try:
        async for ev in ask_stream(question):
            kind = ev.get("type")
            mark("ttfe_s")
            if kind in ("thinking", "answer_partial"):
                mark("ttft_s")
            if kind == "answer_partial":
                mark("ttfa_s")
            elif kind == "tool_start":
                mark("first_tool_s")
                row["tool_calls"] += 1
            elif kind == "answer":
                mark("total_s")
                card = ev.get("card") or {}
                row["status"] = card.get("status")
                row["step_limit"] = card.get("headline") == _recursion_limit_card().headline
            elif kind == "error":
                mark("total_s")
                row["error"] = str(ev.get("message") or ev.get("error") or ev)
            elif kind == "usage":
                usage = ev
    except Exception as exc:  # noqa: BLE001 - a failed question is a data point
        mark("total_s")
        row["error"] = f"{type(exc).__name__}: {exc}"
    row.setdefault("total_s", time.perf_counter() - t0)
    row["model_turns"] = row["tool_calls"]  # approximation: one model turn per tool_start
    row["input_tokens"] = int(usage.get("input_tokens") or 0)
    row["cache_read_tokens"] = int(usage.get("cache_read_tokens") or 0)
    row["cache_write_tokens"] = int(usage.get("cache_creation_tokens") or 0)
    row["output_tokens"] = int(usage.get("output_tokens") or 0)
    row["cost_usd"] = estimate_cost_usd(model, usage) if usage else 0.0
    return row


async def run_all(questions: list[str], runs: int, concurrency: int, model: str) -> list[dict[str, Any]]:
    sem = asyncio.Semaphore(concurrency)

    async def one(q: str) -> dict[str, Any]:
        async with sem:
            return await time_question(q, model)

    return list(await asyncio.gather(*(one(q) for q in questions for _ in range(runs))))


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"n": len(rows)}
    for key in ("total_s", "ttft_s", "ttfa_s"):
        vals = [r[key] for r in rows if key in r]
        out[key] = {f"p{p}": percentile(vals, p) for p in (50, 90, 95)} | {"max": max(vals, default=None)}
    costs = [r["cost_usd"] for r in rows]
    out["cost"] = {"mean": sum(costs) / len(costs) if costs else 0.0, "p50": percentile(costs, 50),
                   "p95": percentile(costs, 95), "total": sum(costs)}
    out["mean_tool_calls"] = sum(r["tool_calls"] for r in rows) / len(rows) if rows else 0.0
    total_in = sum(r["input_tokens"] for r in rows)  # LangChain input_tokens already includes cache reads/writes
    # shortcut: assumes input_tokens excludes cache tokens (as estimate_cost_usd does); verify on first real run
    out["cache_hit_ratio"] = sum(r["cache_read_tokens"] for r in rows) / total_in if total_in else 0.0
    out["error_rate"] = sum(1 for r in rows if r["error"]) / len(rows) if rows else 0.0
    out["step_limit_rate"] = sum(1 for r in rows if r.get("step_limit")) / len(rows) if rows else 0.0
    return out


def _f(v: float | None) -> str:
    return "-" if v is None else f"{v:.2f}"


def render(summary: dict[str, Any]) -> str:
    lines = ["| metric | p50 | p90 | p95 | max |", "|---|---|---|---|---|"]
    for key in ("total_s", "ttft_s", "ttfa_s"):
        s = summary[key]
        lines.append(f"| {key} | {_f(s['p50'])} | {_f(s['p90'])} | {_f(s['p95'])} | {_f(s['max'])} |")
    c = summary["cost"]
    lines += [
        "",
        f"- queries: {summary['n']}; error rate: {summary['error_rate']:.1%}; step-limit rate: {summary['step_limit_rate']:.1%}",
        f"- cost USD: mean {c['mean']:.4f}, p50 {c['p50'] or 0:.4f}, p95 {c['p95'] or 0:.4f}, total {c['total']:.4f}",
        f"- mean tool calls: {summary['mean_tool_calls']:.2f}; cache hit ratio: {summary['cache_hit_ratio']:.1%}",
        "- percentiles: nearest-rank; times in seconds",
    ]
    return "\n".join(lines)


def load_questions(suite: str) -> list[str]:
    if suite == "brief":
        return list(BRIEF_QUESTIONS)
    return [c.question for c in get_cases(suite) if not c.turns]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--suite", default="brief")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--out", default=str(RESULTS_DIR), help="output directory")
    args = ap.parse_args()
    model = get_model_name()
    rows = asyncio.run(run_all(load_questions(args.suite), args.runs, args.concurrency, model))
    summary = summarize(rows)
    table = render(summary)
    print(table)
    out = REPO_ROOT / args.out if not args.out.startswith("/") else __import__("pathlib").Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = out / f"bench-{args.suite}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    stem.with_suffix(".md").write_text(
        f"# Benchmark {args.suite} ({model}, concurrency {args.concurrency})\n\n{table}\n")
    stem.with_suffix(".json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=2))
    print(f"wrote {stem}.md/.json")


if __name__ == "__main__":
    main()
