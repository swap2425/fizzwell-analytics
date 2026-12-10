"""Eval suite runner with SHA-256 immutability verification, pass^k, and parallel execution."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from evals.datasets import EvalCase, get_cases
from evals.graders import grade_case, hash_data_assets, judge_answer
from fizzwell.agent.runner import TokenUsage, ask_once, delete_thread_checkpoint
from fizzwell.config import REPO_ROOT, get_model_name
from scripts.verify_ground_truth import compute_ground_truth

RESULTS_DIR = REPO_ROOT / "evals" / "results"


def _model_rates_per_m(model_name: str) -> tuple[float, float, float, float]:
    """Return list-price (uncached_in, cache_read, 5-min cache_write, out) USD per 1M tokens."""
    low = (model_name or "").lower()
    # Claude 5.5 list prices; other providers are estimates (check your deployment's pricing).
    if "claude-opus" in low:
        return (4.00, 0.20, 5.00, 20.00)
    if "claude-haiku" in low:
        return (0.10, 0.01, 0.125, 0.50)
    if low.startswith("openai:") or "gpt-" in low:
        return (2.50, 0.625, 2.50, 10.00)
    return (2.00, 0.10, 2.50, 10.00)  # claude-sonnet-5-5


def estimate_cost_usd(model_name: str, usage: TokenUsage | dict[str, Any]) -> float:
    """Estimate USD cost without double-counting cached input tokens."""
    if isinstance(usage, dict):
        inp = int(usage.get("input_tokens") or 0)
        out = int(usage.get("output_tokens") or 0)
        cache_r = int(usage.get("cache_read_tokens") or 0)
        cache_w = int(usage.get("cache_creation_tokens") or 0)
    else:
        inp = int(usage.input_tokens or 0)
        out = int(usage.output_tokens or 0)
        cache_r = int(usage.cache_read_tokens or 0)
        cache_w = int(usage.cache_creation_tokens or 0)

    uncached_in = max(0, inp - cache_r - cache_w)
    r_in, r_cr, r_cw, r_out = _model_rates_per_m(model_name)
    cost = (
        (uncached_in * r_in)
        + (cache_r * r_cr)
        + (cache_w * r_cw)
        + (out * r_out)
    ) / 1_000_000.0
    return round(cost, 4)


async def run_suite(
    suite: str = "brief",
    runs: int = 1,
    use_judge: bool = False,
    concurrency: int = 7,
    judge_model: str | None = None,
) -> int:
    before_hashes = hash_data_assets()
    ground_truth = compute_ground_truth()
    cases = get_cases(suite)
    num_runs = max(1, runs)
    total_executions = len(cases) * num_runs
    sem = asyncio.Semaphore(max(1, concurrency))

    print(
        f"Running eval suite={suite} ({len(cases)} cases x {num_runs} run(s), "
        f"concurrency={max(1, concurrency)}) on {get_model_name()}",
        file=sys.stderr,
    )

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    partial_path = RESULTS_DIR / f"eval-{suite}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.partial.jsonl"

    async def _run_one(case: EvalCase, run_idx: int) -> tuple[bool, TokenUsage, dict[str, Any]]:
        outcome = await _run_one_inner(case, run_idx)
        with partial_path.open("a", encoding="utf-8") as fh:  # survives Ctrl-C
            fh.write(json.dumps(outcome[2], default=str) + "\n")
        return outcome

    async def _run_one_inner(case: EvalCase, run_idx: int) -> tuple[bool, TokenUsage, dict[str, Any]]:
        async with sem:
            spent = TokenUsage()  # usage so far, kept if a later step raises
            try:
                if case.turns:
                    thread_id = f"eval-{case.case_id}-r{run_idx}-{uuid.uuid4().hex[:6]}"
                    agg_usage = spent
                    all_failures: list[str] = []
                    turn_records: list[dict[str, Any]] = []
                    final_card = None
                    turn_error: Exception | None = None
                    conversation_trace: list[Any] = []  # SQL executed in earlier turns stays citable
                    try:
                        for turn_idx, turn in enumerate(case.turns, start=1):
                            try:
                                res = await ask_once(turn.question, thread_id=thread_id)
                            except Exception as exc:
                                turn_error = exc
                                all_failures.append(f"T{turn_idx}: Unhandled error: {exc}")
                                break
                            agg_usage.add(res.usage)
                            t_grade = grade_case(
                                turn,
                                res.card,
                                ground_truth,
                                tool_trace=res.tool_trace,
                                prior_trace=conversation_trace,
                            )
                            conversation_trace.extend(res.tool_trace)
                            if not t_grade.passed:
                                all_failures.extend(f"T{turn_idx}: {f}" for f in t_grade.failures)
                            turn_records.append(
                                {
                                    "turn": turn_idx,
                                    "question": turn.question,
                                    "passed": t_grade.passed,
                                    "failures": t_grade.failures,
                                    "card": res.card.model_dump(),
                                }
                            )
                            final_card = res.card
                    finally:
                        delete_thread_checkpoint(thread_id)

                    passed = len(all_failures) == 0 and turn_error is None
                    status_tag = "PASS" if passed else "FAIL"
                    print(
                        f"  [{status_tag}] {case.case_id} ({len(case.turns)} turns, run {run_idx}/{num_runs}) | "
                        f"status={final_card.status if final_card else 'error'} | in={agg_usage.input_tokens} "
                        f"(cache_read={agg_usage.cache_read_tokens}) out={agg_usage.output_tokens}"
                        + (f" | {'; '.join(all_failures)}" if all_failures else ""),
                        file=sys.stderr,
                    )
                    return (
                        passed,
                        agg_usage,
                        {
                            "case_id": case.case_id,
                            "suite": case.suite,
                            "tier": case.tier,
                            "is_answerable": case.is_answerable,
                            "allowed_statuses": list(case.allowed_statuses),
                            "run": run_idx,
                            "passed": passed,
                            "failures": all_failures,
                            "turns": turn_records,
                            "judge": None,
                            "usage": {
                                "input_tokens": agg_usage.input_tokens,
                                "output_tokens": agg_usage.output_tokens,
                                "total_tokens": agg_usage.total_tokens,
                                "cache_read_tokens": agg_usage.cache_read_tokens,
                                "cache_creation_tokens": agg_usage.cache_creation_tokens,
                            },
                            "card": final_card.model_dump() if final_card else {"status": "error"},
                            **({"error": str(turn_error)} if turn_error else {}),
                        },
                    )

                res = await ask_once(case.question)
                spent.add(res.usage)
                grade = grade_case(case, res.card, ground_truth, tool_trace=res.tool_trace)
                if use_judge:
                    try:
                        grade.judge_scores = await judge_answer(
                            case.question, res.card, judge_model=judge_model
                        )
                    except Exception as jexc:  # judge is advisory; keep the deterministic grade
                        grade.judge_scores = {"error": str(jexc)}

                status_tag = "PASS" if grade.passed else "FAIL"
                print(
                    f"  [{status_tag}] {case.case_id} (run {run_idx}/{num_runs}) | "
                    f"status={res.card.status} | in={res.usage.input_tokens} "
                    f"(cache_read={res.usage.cache_read_tokens}) out={res.usage.output_tokens}"
                    + (f" | {'; '.join(grade.failures)}" if grade.failures else ""),
                    file=sys.stderr,
                )
                return (
                    grade.passed,
                    res.usage,
                    {
                        "case_id": case.case_id,
                        "suite": case.suite,
                        "tier": case.tier,
                        "is_answerable": case.is_answerable,
                        "allowed_statuses": list(case.allowed_statuses),
                        "run": run_idx,
                        "passed": grade.passed,
                        "failures": grade.failures,
                        "judge": grade.judge_scores,
                        "usage": {
                            "input_tokens": res.usage.input_tokens,
                            "output_tokens": res.usage.output_tokens,
                            "total_tokens": res.usage.total_tokens,
                            "cache_read_tokens": res.usage.cache_read_tokens,
                            "cache_creation_tokens": res.usage.cache_creation_tokens,
                        },
                        "card": res.card.model_dump(),
                    },
                )
            except Exception as exc:
                print(
                    f"  [FAIL] {case.case_id} (run {run_idx}/{num_runs}) | error={exc}",
                    file=sys.stderr,
                )
                return (
                    False,
                    spent,
                    {
                        "case_id": case.case_id,
                        "suite": case.suite,
                        "tier": case.tier,
                        "is_answerable": case.is_answerable,
                        "allowed_statuses": list(case.allowed_statuses),
                        "run": run_idx,
                        "passed": False,
                        "failures": [f"Unhandled error: {exc}"],
                        "judge": None,
                        "usage": {
                            "input_tokens": spent.input_tokens,
                            "output_tokens": spent.output_tokens,
                            "total_tokens": spent.total_tokens,
                            "cache_read_tokens": spent.cache_read_tokens,
                            "cache_creation_tokens": spent.cache_creation_tokens,
                        },
                        "card": {"status": "error", "headline": str(exc)},
                    },
                )

    task_specs = [
        (case, run_idx)
        for case in cases
        for run_idx in range(1, num_runs + 1)
    ]
    if len(task_specs) > 1 and max(1, concurrency) > 1:
        first_case, first_run = task_specs[0]
        first_outcome = await _run_one(first_case, first_run)
        rest_outcomes = await asyncio.gather(
            *(_run_one(c, r) for c, r in task_specs[1:])
        )
        outcomes = [first_outcome, *rest_outcomes]
    else:
        outcomes = await asyncio.gather(*(_run_one(c, r) for c, r in task_specs))

    active_model = get_model_name()

    total_usage = TokenUsage()
    records: list[dict[str, Any]] = []
    passed_count = 0
    per_case_passes: dict[str, list[bool]] = defaultdict(list)
    by_tier: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "total": 0})

    answerable_total = 0
    over_refusals = 0
    unanswerable_total = 0
    abstention_tp = 0
    abstention_fp = 0

    for passed, usage, rec in outcomes:
        if passed:
            passed_count += 1
        tier = rec.get("tier", "core")
        by_tier[tier]["total"] += 1
        if passed:
            by_tier[tier]["passed"] += 1
        total_usage.add(usage)
        rec["estimated_cost_usd"] = estimate_cost_usd(active_model, usage)
        records.append(rec)
        per_case_passes[rec["case_id"]].append(passed)

        pred_status = rec["card"].get("status")
        if rec["is_answerable"]:
            answerable_total += 1
            if pred_status == "unanswerable" and "unanswerable" not in rec["allowed_statuses"]:
                over_refusals += 1
                abstention_fp += 1
        else:
            unanswerable_total += 1
            if pred_status == "unanswerable":
                abstention_tp += 1

    pass_at_k = sum(1 for v in per_case_passes.values() if any(v))
    pass_pow_k = sum(1 for v in per_case_passes.values() if all(v))
    flaky_cases = [cid for cid, v in per_case_passes.items() if any(v) and not all(v)]
    over_refusal_rate = round(100.0 * over_refusals / answerable_total, 1) if answerable_total else 0.0
    abstention_recall = round(100.0 * abstention_tp / unanswerable_total, 1) if unanswerable_total else 100.0
    abstention_prec = (
        round(100.0 * abstention_tp / (abstention_tp + abstention_fp), 1)
        if (abstention_tp + abstention_fp)
        else 100.0
    )

    after_hashes = hash_data_assets()
    hashes_ok = before_hashes == after_hashes

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    uid = uuid.uuid4().hex[:6]
    json_path = RESULTS_DIR / f"eval-{suite}-{ts}-{uid}.json"
    md_path = RESULTS_DIR / f"eval-{suite}-{ts}-{uid}.md"

    total_cost_usd = estimate_cost_usd(active_model, total_usage)
    payload = {
        "suite": suite,
        "model": active_model,
        "runs": num_runs,
        "concurrency": max(1, concurrency),
        "passed": passed_count,
        "total": total_executions,
        "pass_at_k": f"{pass_at_k}/{len(cases)}",
        "pass_pow_k": f"{pass_pow_k}/{len(cases)}",
        "flaky_cases": flaky_cases,
        "over_refusal_rate_pct": over_refusal_rate,
        "abstention_precision_pct": abstention_prec,
        "abstention_recall_pct": abstention_recall,
        "by_tier": dict(by_tier),
        "hashes_unchanged": hashes_ok,
        "estimated_cost_usd": total_cost_usd,
        "total_usage": {
            "input_tokens": total_usage.input_tokens,
            "output_tokens": total_usage.output_tokens,
            "total_tokens": total_usage.total_tokens,
            "cache_read_tokens": total_usage.cache_read_tokens,
            "cache_creation_tokens": total_usage.cache_creation_tokens,
        },
        "results": records,
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    tier_summary = ", ".join(
        f"{t}: {stats['passed']}/{stats['total']}" for t, stats in by_tier.items()
    )
    md_lines = [
        f"# Eval Report ({suite}) — {ts}",
        f"- **Model:** `{active_model}`",
        f"- **Score:** {passed_count}/{total_executions} | **pass@{num_runs}:** {pass_at_k}/{len(cases)} | **pass^{num_runs}:** {pass_pow_k}/{len(cases)}",
        f"- **By tier:** {tier_summary or 'n/a'}",
        f"- **Flaky cases:** {', '.join(flaky_cases) or 'none'}",
        f"- **Over-refusal rate:** {over_refusal_rate}% | **Abstention P/R:** {abstention_prec}% / {abstention_recall}%",
        f"- **Data hashes unchanged:** {hashes_ok}",
        f"- **Tokens:** in={total_usage.input_tokens} (cache_read={total_usage.cache_read_tokens}, cache_create={total_usage.cache_creation_tokens}), out={total_usage.output_tokens}, total={total_usage.total_tokens}",
        f"- **Estimated cost (USD):** ${total_cost_usd:.4f}",
        "",
        "| Case | Run | Result | Status | Failures |",
        "|---|---:|---|---|---|",
    ]
    for r in records:
        md_lines.append(
            f"| {r['case_id']} | {r['run']} | {'PASS' if r['passed'] else 'FAIL'} | "
            f"{r['card']['status']} | {'; '.join(r['failures']) or '-'} |"
        )
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print(
        f"\nSummary: {passed_count}/{total_executions} passed | pass@{num_runs}={pass_at_k}/{len(cases)} | "
        f"pass^{num_runs}={pass_pow_k}/{len(cases)} | tiers=[{tier_summary}] | over_refusal={over_refusal_rate}% | "
        f"hashes={hashes_ok} | in={total_usage.input_tokens} (cache_read={total_usage.cache_read_tokens}) "
        f"out={total_usage.output_tokens} | est_cost=${total_cost_usd:.4f} | Report: {md_path}",
        file=sys.stderr,
    )
    return 0 if (passed_count == total_executions and hashes_ok) else 1
