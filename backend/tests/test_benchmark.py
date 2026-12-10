"""Offline tests for scripts/benchmark.py: percentile helper and timing extraction."""

from __future__ import annotations

import asyncio

import pytest

from scripts import benchmark


def test_percentile_nearest_rank() -> None:
    vals = [5.0, 1.0, 3.0, 2.0, 4.0]
    assert benchmark.percentile(vals, 50) == 3.0
    assert benchmark.percentile(vals, 90) == 5.0
    assert benchmark.percentile([7.0], 95) == 7.0
    assert benchmark.percentile([], 50) is None


def test_time_question_scripted_timeline(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(question: str):  # noqa: ANN202
        await asyncio.sleep(0.01)
        yield {"type": "thinking", "delta": "hm"}
        await asyncio.sleep(0.01)
        yield {"type": "tool_start", "tool": "sql", "args": {}}
        yield {"type": "tool_end", "tool": "sql"}
        await asyncio.sleep(0.01)
        yield {"type": "answer_partial", "card": {}}
        await asyncio.sleep(0.01)
        yield {"type": "answer", "card": {"status": "answered"}}
        yield {"type": "usage", "input_tokens": 1000, "output_tokens": 100,
               "cache_read_tokens": 500, "cache_creation_tokens": 0}
        yield {"type": "done"}

    monkeypatch.setattr(benchmark, "ask_stream", fake)
    row = asyncio.run(benchmark.time_question("q", "claude-sonnet-5-5"))
    assert 0 < row["ttfe_s"] <= row["ttft_s"] < row["first_tool_s"] < row["ttfa_s"] < row["total_s"]
    assert row["tool_calls"] == 1 and row["status"] == "answered" and row["error"] is None
    assert row["cache_read_tokens"] == 500 and row["cost_usd"] > 0
    s = benchmark.summarize([row])
    assert s["cache_hit_ratio"] == pytest.approx(500 / 1000)  # input_tokens includes cache reads


def test_step_limit_card_flagged_and_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    from fizzwell.agent.runner import _recursion_limit_card

    async def fake(question: str):  # noqa: ANN202
        yield {"type": "answer", "card": _recursion_limit_card().model_dump()}

    monkeypatch.setattr(benchmark, "ask_stream", fake)
    row = asyncio.run(benchmark.time_question("q", "claude-sonnet-5-5"))
    assert row["step_limit"] is True and row["error"] is None
    s = benchmark.summarize([row])
    assert s["error_rate"] == 0.0 and s["step_limit_rate"] == 1.0
    assert "step-limit rate: 100.0%" in benchmark.render(s)
