"""Offline hardening tests for runner, db, and CLI (zero LLM calls)."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langgraph.errors import GraphRecursionError

from fizzwell.agent import runner
from fizzwell.cli import _cmd_batch, _cmd_serve
from fizzwell.config import DEFAULT_RECURSION_LIMIT
from fizzwell.mcp_server.db import MAX_CELL_BYTES, MAX_RESULT_BYTES, query_sql


async def _collect_events(async_gen):
    events = []
    async for ev in async_gen:
        events.append(ev)
    return events


@pytest.mark.asyncio
async def test_ask_stream_setup_failure_yields_error_done_and_restores_snapshot(monkeypatch):
    tid = "test-setup-failure-thread"
    runner._CHECKPOINTER.storage[tid] = {"sentinel": "before"}
    try:
        monkeypatch.setattr(runner, "build_system_prompt", lambda: "system prompt")
        monkeypatch.setattr(
            runner,
            "init_chat_model",
            MagicMock(side_effect=RuntimeError("boom during init_chat_model")),
        )

        events = await _collect_events(runner.ask_stream("hello", thread_id=tid))
        assert [e["type"] for e in events] == ["usage", "error", "done"]
        assert "boom during init_chat_model" in events[1]["message"]
        assert events[2]["thread_id"] == tid
        assert runner._CHECKPOINTER.storage.get(tid) == {"sentinel": "before"}
    finally:
        runner.delete_thread_checkpoint(tid)


@pytest.mark.asyncio
@pytest.mark.parametrize("exc_factory", [lambda: RuntimeError("mid-run crash"), lambda: GraphRecursionError("limit")])
async def test_ask_stream_mid_run_errors_restore_snapshot(monkeypatch, exc_factory):
    tid = "test-mid-run-error-thread"
    runner._CHECKPOINTER.storage[tid] = {"sentinel": "original"}

    class _FakeAdapter:
        def __init__(self, _mcp):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def list_tools(self):
            return []

    class _FakeAgent:
        async def astream_events(self, _inputs, config=None, version=None):
            # Mutate checkpointer state mid-run to verify rollback
            runner._CHECKPOINTER.storage[tid] = {"sentinel": "mutated-mid-run"}
            raise exc_factory()
            yield  # pragma: no cover

    try:
        monkeypatch.setattr(runner, "build_system_prompt", lambda: "system prompt")
        monkeypatch.setattr(runner, "init_chat_model", MagicMock(return_value=object()))
        monkeypatch.setattr(runner, "MCPAdapter", _FakeAdapter)
        monkeypatch.setattr(runner, "create_agent", MagicMock(return_value=_FakeAgent()))

        events = await _collect_events(runner.ask_stream("hello", thread_id=tid))
        assert events[-1] == {"type": "done", "thread_id": tid}
        assert runner._CHECKPOINTER.storage.get(tid) == {"sentinel": "original"}
        if isinstance(exc_factory(), GraphRecursionError):
            assert any(e["type"] == "usage" for e in events)  # cost still counted at the step limit
    finally:
        runner.delete_thread_checkpoint(tid)


def test_recursion_limit_card_uses_default_constant():
    card = runner._recursion_limit_card()
    expected = f"recursion_limit={DEFAULT_RECURSION_LIMIT}"
    assert expected in card.working
    assert any(expected in c.text for c in card.caveats)


def test_query_sql_truncates_large_cells_and_caps_total_bytes(tmp_path: Path):
    db_file = tmp_path / "large.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE big_text (id INTEGER, payload TEXT);")
    big_val = "x" * (MAX_CELL_BYTES + 500)
    # 100 rows * ~2048 bytes each > 100_000 bytes
    conn.executemany("INSERT INTO big_text (id, payload) VALUES (?, ?);", [(i, big_val) for i in range(100)])
    conn.commit()
    conn.close()

    res = query_sql("SELECT id, payload FROM big_text ORDER BY id;", max_rows=200, db_path=db_file)
    assert "error" not in res
    assert res["truncated"] is True
    assert res["truncated_reason"] == "size_limit"
    assert res["row_count"] < 100

    first_cell = res["rows"][0][1]
    assert first_cell.endswith("... [truncated]")
    assert len(first_cell.encode("utf-8")) <= MAX_CELL_BYTES

    serialized = json.dumps(res, allow_nan=False).encode("utf-8")
    assert len(serialized) <= MAX_RESULT_BYTES + 1024


@pytest.mark.parametrize("bad_max_rows", ["abc", True, False, 1.5, None])
def test_query_sql_rejects_invalid_max_rows(tmp_path: Path, bad_max_rows):
    db_file = tmp_path / "simple.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE t (x INTEGER);")
    conn.commit()
    conn.close()

    res = query_sql("SELECT x FROM t;", max_rows=bad_max_rows, db_path=db_file)
    assert "error" in res
    assert "Invalid max_rows" in res["error"]


def test_query_sql_handles_non_finite_floats_for_strict_json(tmp_path: Path):
    db_file = tmp_path / "floats.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE f (a REAL, b REAL);")
    conn.execute("INSERT INTO f (a, b) VALUES (1e309, -1e309);")
    conn.commit()
    conn.close()

    # Also test NaN via CAST/arithmetic in SQLite or Python float conversion
    res = query_sql("SELECT a, b, (a - a) AS nan_val FROM f;", db_path=db_file)
    assert "error" not in res
    dumped = json.dumps(res, allow_nan=False)
    assert "inf" in dumped.lower()


def test_cmd_batch_returns_one_when_any_question_raises(tmp_path: Path, monkeypatch):
    out_path = tmp_path / "answers.md"
    args = argparse.Namespace(out=str(out_path), concurrency=2)

    async def _fake_ask_once(question: str):
        if question.startswith("What was UK CAC"):
            raise RuntimeError("simulated failure")
        return SimpleNamespace(
            card=runner._recursion_limit_card(),
            usage=runner.TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
        )

    monkeypatch.setattr("fizzwell.agent.runner.ask_once", _fake_ask_once)
    exit_code = _cmd_batch(args)
    assert exit_code == 1
    assert not out_path.exists()  # a failed batch never overwrites the real answers file
    assert (tmp_path / "answers.failed.md").exists()


def test_cmd_serve_calls_load_env_before_reading_port(monkeypatch):
    call_order: list[str] = []
    captured: dict[str, int] = {}

    def _fake_load_env():
        call_order.append("load_env")
        os.environ["PORT"] = "9123"

    def _fake_find_free_port(preferred: int, host: str = "127.0.0.1") -> int:
        call_order.append("find_free_port")
        captured["preferred"] = preferred
        return preferred

    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr("fizzwell.config.load_env", _fake_load_env)
    monkeypatch.setattr("fizzwell.api.app.find_free_port", _fake_find_free_port)
    monkeypatch.setattr("uvicorn.run", lambda *a, **kw: None)

    args = argparse.Namespace(host="127.0.0.1", port=None)
    try:
        rc = _cmd_serve(args)
        assert rc == 0
        assert call_order[:2] == ["load_env", "find_free_port"]
        assert captured["preferred"] == 9123
    finally:
        os.environ.pop("PORT", None)


def test_chart_hint_optional_and_markdown_unchanged() -> None:
    from fizzwell.models import AnswerCard, ChartHint

    base = AnswerCard(
        status="answered",
        headline="UK subscription share rose to 67.1%.",
        summary="Share grew from 42.1% to 67.1%.",
        period="Jul–Sep 2026",
        market="UK",
        working="Grouped orders by month.",
        table=[["Month", "Share (%)"], ["Jul 2026", "42.1%"], ["Sep 2026", "67.1%"]],
    )
    assert base.chart is None

    with_chart = base.model_copy(
        update={"chart": ChartHint(type="line", metric_column="Share (%)")}
    )
    dumped = with_chart.model_dump()
    assert dumped["chart"] == {"type": "line", "metric_column": "Share (%)"}
    reloaded = AnswerCard.model_validate(dumped)
    assert reloaded.chart == ChartHint(type="line", metric_column="Share (%)")
    assert reloaded.to_markdown() == base.to_markdown()


def test_ui_chart_eligibility_rules() -> None:
    """Run the page's own tableToChart() in node: charts only for 3+ comparable, non-total rows."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    html = (Path(__file__).resolve().parents[1] / "fizzwell" / "api" / "static" / "index.html").read_text()
    js = html[html.index("    const MIN_CHART_POINTS") : html.index("    function svgEl(")]
    cases = {
        "two_rows": [["Market", "New customers"], ["UK", "1,049"], ["US", "755"]],
        "total_row": [["Market", "Net revenue (£)"], ["UK", "£63,969"], ["US", "£40,484"], ["UK & US", "£104,453"]],
        "transposed": [["Metric", "UK"], ["New customers", "1,049"], ["CAC", "£41.97"], ["ROAS", "1.45x"]],
        "months": [["Month", "Spend (USD)"], ["Jul 2026", "6,937"], ["Aug 2026", "6,982"], ["Sep 2026", "7,373"]],
        "two_months": [["Month", "Spend (USD)"], ["Aug 2026", "6,982"], ["Sep 2026", "7,373"]],
        "platforms": [["Platform", "Spend (USD)"], ["Google", "14,024"], ["TikTok", "6,982"], ["Meta", "24,945"]],
    }
    hdr = ["Market", "Month", "Paid spend (£)", "New customers", "CAC (£)", "Net revenue (£)", "AOV (£)", "Blended ROAS"]
    mm = lambda ms: [hdr] + [[mk, mo, "£100", "10", "£41.29", "£1,000", "£55.00", "1.45x"] for mk in ms for mo in ("2026-07", "2026-08", "2026-09")]
    cases["market_month"] = mm(["UK", "US"])
    cases["two_by_two"] = [hdr] + [r for r in mm(["UK", "US"])[1:] if r[1] != "2026-09"]
    cases["platform_market"] = [["Platform", "Market", "Spend (£)"]] + [[p, m, "£10"] for p in ("Google", "Meta", "TikTok") for m in ("UK", "US")]
    script = js + f"\nconst c={json.dumps(cases)};const o={{}};for(const k in c){{const r=tableToChart(c[k]);o[k]=r?{{n:r.labels.length,line:r.isTime,pivot:r.pivot?{{cats:r.pivot.cats,time:r.pivot.time}}:null}}:null}};"
    script += "const t=tableToChart(c.market_month);const u=(a,b)=>metricsCompatible(t.metrics[a],t.metrics[b]);"
    script += "o.units={cac_aov:u(2,4),cac_new:u(2,1),roas_cac:u(5,2),spend_rev:u(0,3)};"
    script += "o.series=buildSeries(t,[2,4]).map(s=>s.name);o.ticks=niceTicks(0,47.94);console.log(JSON.stringify(o));"
    out = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
    # 2 categories make a bar (a total row is dropped first); 2 periods can't show a trend
    assert out["two_rows"] == {"n": 2, "line": False, "pivot": None}
    assert out["total_row"] == {"n": 2, "line": False, "pivot": None}
    assert out["two_months"] is None and out["transposed"] is None
    assert out["months"]["n"] == 3 and out["months"]["line"] is True
    assert out["platforms"]["n"] == 3 and out["platforms"]["line"] is False
    assert out["market_month"]["pivot"] == {"cats": ["UK", "US"], "time": True} and out["market_month"]["n"] == 3
    assert out["platform_market"]["pivot"] == {"cats": ["UK", "US"], "time": False} and out["platform_market"]["n"] == 3
    assert out["two_by_two"] is None
    assert out["units"] == {"cac_aov": True, "cac_new": False, "roas_cac": False, "spend_rev": True}
    assert out["series"] == ["UK · CAC (£)", "US · CAC (£)", "UK · AOV (£)", "US · AOV (£)"]
    assert out["ticks"] == [0, 10, 20, 30, 40, 50]


def test_ui_chart_units_and_context_columns() -> None:
    """Mixed-currency columns and coverage columns are not plotted; header currency reaches the axis."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    html = (Path(__file__).resolve().parents[1] / "fizzwell" / "api" / "static" / "index.html").read_text()
    js = html[html.index("    const MIN_CHART_POINTS") : html.index("    function svgEl(")]
    cases = {
        "mixed_ccy": [["Market", "Platform", "Local spend", "Currency", "Spend (GBP)"],
                      ["UK", "Meta", "27,308", "GBP", "27,308"], ["UK", "Google", "14,349", "GBP", "14,349"],
                      ["UK", "TikTok", "7,274", "GBP", "7,274"], ["US", "Meta", "24,945", "USD", "19,208"],
                      ["US", "Google", "14,024", "USD", "10,799"], ["US", "TikTok", "6,982", "USD", "5,376"]],
        "coverage": [["Week", "Days in September", "Net revenue (£)"], ["2026-09-07", "7", "14,723"],
                     ["2026-09-14", "7", "15,805"], ["2026-09-21", "7", "14,902"]],
    }
    script = js + f"\nconst c={json.dumps(cases)};const o={{}};for(const k in c){{const r=tableToChart(c[k]);o[k]=r.metrics.map(m=>m.name+'|'+m.prefix)}};console.log(JSON.stringify(o));"
    out = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
    assert out["mixed_ccy"] == ["Spend (GBP)|£"]
    assert out["coverage"] == ["Net revenue (£)|£"]


def test_to_markdown_renders_sql_queries():
    from fizzwell.models import AnswerCard, SqlQueryRef

    card = AnswerCard(
        status="answered", headline="h", summary="s", period="p", market="UK", working="w",
        sql_queries=[SqlQueryRef(purpose="count rows", sql="SELECT 1")],
    )
    md = card.to_markdown()
    assert "count rows" in md and "```sql\nSELECT 1\n```" in md


@pytest.mark.asyncio
async def test_ask_stream_error_path_emits_usage_before_done(monkeypatch):
    monkeypatch.setattr(runner, "build_system_prompt", lambda: "sp")
    monkeypatch.setattr(runner, "init_chat_model", MagicMock(side_effect=RuntimeError("x")))
    events = await _collect_events(runner.ask_stream("q", thread_id="t-usage-err"))
    assert [e["type"] for e in events] == ["usage", "error", "done"]
    runner.delete_thread_checkpoint("t-usage-err")


@pytest.mark.asyncio
async def test_ask_stream_close_after_answer_keeps_checkpoint(monkeypatch):
    tid = "t-keep-after-answer"
    runner._CHECKPOINTER.storage[tid] = {"s": "before"}

    class _Adapter:
        def __init__(self, _m): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def list_tools(self): return []

    class _Agent:
        async def astream_events(self, _i, config=None, version=None):
            runner._CHECKPOINTER.storage[tid] = {"s": "after"}
            return
            yield  # pragma: no cover

    monkeypatch.setattr(runner, "build_system_prompt", lambda: "sp")
    monkeypatch.setattr(runner, "init_chat_model", MagicMock(return_value=object()))
    monkeypatch.setattr(runner, "MCPAdapter", _Adapter)
    monkeypatch.setattr(runner, "create_agent", MagicMock(return_value=_Agent()))
    try:
        gen = runner.ask_stream("q", thread_id=tid)
        assert (await gen.__anext__())["type"] == "answer"
        await gen.aclose()
        assert runner._CHECKPOINTER.storage[tid] == {"s": "after"}
    finally:
        runner.delete_thread_checkpoint(tid)


def test_load_env_blank_shell_value_does_not_mask_dotenv(monkeypatch, tmp_path):
    from fizzwell import config

    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=from-file\n")
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "  ")
    config.load_env()
    assert os.environ["ANTHROPIC_API_KEY"] == "from-file"


def test_reasoning_effort_validation(monkeypatch, capsys):
    from fizzwell import config

    monkeypatch.setattr(config, "load_env", lambda: None)
    monkeypatch.setenv("REASONING_EFFORT", "HIGH")
    assert config.get_reasoning_effort() == "high"
    monkeypatch.setenv("REASONING_EFFORT", "off")
    assert config.get_reasoning_effort() is None
    monkeypatch.setenv("REASONING_EFFORT", "bogus")
    assert config.get_reasoning_effort() == "medium"
    config.get_reasoning_effort()
    assert capsys.readouterr().err.count("invalid") == 1
