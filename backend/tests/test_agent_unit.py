"""Offline unit tests for agent runner helpers, prompts, and CLI batch handling."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain.messages import AIMessage, AIMessageChunk

from fizzwell.agent.runner import (
    _CHECKPOINTER,
    RunResult,
    TokenUsage,
    _add_message_usage,
    _build_model_kwargs,
    _parse_partial_card,
    ask_stream,
    delete_thread_checkpoint,
)
from fizzwell.cli import _cmd_batch
from fizzwell.models import AnswerCard


def test_add_message_usage_accumulates_across_multiple_calls() -> None:
    usage = TokenUsage()

    msg1 = AIMessage(
        content="step 1",
        usage_metadata={
            "input_tokens": 100,
            "output_tokens": 25,
            "total_tokens": 125,
            "input_token_details": {"cache_read": 40, "cache_creation": 10},
        },
    )
    msg2 = AIMessage(
        content="step 2",
        usage_metadata={
            "input_tokens": 200,
            "output_tokens": 50,
            "total_tokens": 250,
            "input_token_details": {"cache_read": 150, "cache_creation": 0},
        },
    )
    msg_no_meta = AIMessage(content="no meta")

    _add_message_usage(usage, msg1)
    _add_message_usage(usage, msg2)
    _add_message_usage(usage, msg_no_meta)
    _add_message_usage(usage, None)

    assert usage.input_tokens == 300
    assert usage.output_tokens == 75
    assert usage.total_tokens == 375
    assert usage.cache_read_tokens == 190
    assert usage.cache_creation_tokens == 10


@pytest.mark.asyncio
async def test_ask_stream_counts_only_current_turn_model_end_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prior_turn_msg = AIMessage(
        content="prior turn",
        usage_metadata={
            "input_tokens": 9999,
            "output_tokens": 888,
            "total_tokens": 10887,
            "input_token_details": {"cache_read": 5000, "cache_creation": 1000},
        },
    )
    turn_msg_1 = AIMessage(
        content="tool call",
        usage_metadata={
            "input_tokens": 120,
            "output_tokens": 30,
            "total_tokens": 150,
            "input_token_details": {"cache_read": 80, "cache_creation": 20},
        },
    )
    turn_msg_2 = AIMessage(
        content="final",
        usage_metadata={
            "input_tokens": 140,
            "output_tokens": 40,
            "total_tokens": 180,
            "input_token_details": {"cache_read": 100, "cache_creation": 0},
        },
    )
    expected_card = AnswerCard(
        status="answered",
        headline="Follow-up answer",
        summary="Computed from current turn only.",
        period="2025-Q1",
        market="UK",
        working="Checked.",
    )

    class _FakeAgent:
        async def astream_events(self, _inputs, config=None, version=None):
            yield {"event": "on_chat_model_end", "data": {"output": turn_msg_1}}
            yield {"event": "on_chat_model_end", "data": {"output": turn_msg_2}}
            yield {
                "event": "on_chain_end",
                "name": "LangGraph",
                "data": {
                    "output": {
                        "messages": [prior_turn_msg, turn_msg_1, turn_msg_2],
                        "structured_response": expected_card,
                    }
                },
            }

    class _FakeAdapter:
        def __init__(self, _mcp) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def list_tools(self):
            return []

    monkeypatch.setattr("fizzwell.agent.runner.build_system_prompt", lambda: "sys")
    monkeypatch.setattr("fizzwell.agent.runner.init_chat_model", lambda *a, **kw: object())
    monkeypatch.setattr("fizzwell.agent.runner.MCPAdapter", _FakeAdapter)
    monkeypatch.setattr("fizzwell.agent.runner.create_agent", lambda **_kw: _FakeAgent())

    events = [ev async for ev in ask_stream("Follow-up?", thread_id="thread-1")]
    usage_events = [ev for ev in events if ev["type"] == "usage"]
    assert len(usage_events) == 1
    assert usage_events[0] == {
        "type": "usage",
        "input_tokens": 260,
        "output_tokens": 70,
        "total_tokens": 330,
        "cache_read_tokens": 180,
        "cache_creation_tokens": 20,
    }


def test_build_model_kwargs_gates_reasoning_effort() -> None:
    assert _build_model_kwargs("anthropic:claude-sonnet-5-5", "medium") == {
        "reasoning_effort": "medium"
    }
    assert _build_model_kwargs("openai:gpt-6.1-terra", "high") == {
        "reasoning_effort": "high"
    }
    assert _build_model_kwargs("google_genai:gemini-2.5-flash", "medium") == {}
    assert _build_model_kwargs("anthropic:claude-sonnet-5-5", None) == {}
    assert _build_model_kwargs("openai:gpt-6.1-terra", "") == {}


def test_cmd_batch_writes_atomically_with_error_card(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_path = tmp_path / "answers.md"
    questions = ["What was UK revenue?", "What caused the spike?"]

    async def fake_ask_once(question: str) -> RunResult:
        if question == questions[1]:
            raise RuntimeError("Simulated question failure")
        return RunResult(
            card=AnswerCard(
                status="answered",
                headline="UK revenue was £10,000",
                summary="Total UK revenue was £10,000 in the period.",
                period="2025-Q1",
                market="UK",
                working="Queried orders table.",
            ),
            usage=TokenUsage(input_tokens=50, output_tokens=20, total_tokens=70),
        )

    monkeypatch.setattr("fizzwell.cli.BRIEF_QUESTIONS", questions)
    monkeypatch.setattr("fizzwell.agent.runner.ask_once", fake_ask_once)

    args = argparse.Namespace(out=str(out_path), concurrency=2)
    rc = _cmd_batch(args)

    assert rc == 1
    out_path = tmp_path / "answers.failed.md"  # failures never overwrite the real answers file
    assert out_path.exists()
    # No stray temp files left behind after atomic os.replace
    assert [p.name for p in tmp_path.iterdir()] == ["answers.failed.md"]

    text = out_path.read_text(encoding="utf-8")
    assert "## Q1. What was UK revenue?" in text
    assert "UK revenue was £10,000" in text
    assert "## Q2. What caused the spike?" in text
    assert "Error answering question" in text
    assert "Simulated question failure" in text
    assert "unanswerable" in text


def test_parse_partial_card_handles_prefixes_and_non_json() -> None:
    assert _parse_partial_card("Let me check the database") is None
    assert _parse_partial_card('{"unrelated": 1}') is None
    partial = _parse_partial_card('{"status":"answered","headline":"UK 1,04')
    assert partial == {"status": "answered", "headline": "UK 1,04"}
    full = _parse_partial_card('{"status":"answered","headline":"UK 1,049","summary":"Done."}')
    assert full == {"status": "answered", "headline": "UK 1,049", "summary": "Done."}


@pytest.mark.asyncio
async def test_ask_stream_emits_thinking_token_and_deduped_partial_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_card = AnswerCard(
        status="answered",
        headline="UK 1,049",
        summary="UK acquired 1,049 new customers.",
        period="Sep 2026",
        market="UK",
        working="Checked orders.",
    )

    class _FakeAgent:
        async def astream_events(self, _inputs, config=None, version=None):
            yield {"event": "on_chat_model_start", "data": {}}
            yield {
                "event": "on_chat_model_stream",
                "data": {"chunk": AIMessageChunk(content=[{"type": "thinking", "thinking": "Checking schema."}])},
            }
            yield {
                "event": "on_chat_model_stream",
                "data": {"chunk": AIMessageChunk(content=[{"type": "text", "text": "Querying orders."}])},
            }
            yield {"event": "on_chat_model_start", "data": {}}
            # First partial JSON chunk
            yield {
                "event": "on_chat_model_stream",
                "data": {
                    "chunk": AIMessageChunk(
                        content="",
                        tool_call_chunks=[{"name": "AnswerCard", "args": '{"status":"answered",', "id": "tc1", "index": 0}],
                    )
                },
            }
            # Whitespace-only chunk that yields the same partial dict (should be deduplicated)
            yield {
                "event": "on_chat_model_stream",
                "data": {
                    "chunk": AIMessageChunk(
                        content="",
                        tool_call_chunks=[{"name": None, "args": " ", "id": None, "index": 0}],
                    )
                },
            }
            # Second partial JSON chunk completing headline
            yield {
                "event": "on_chat_model_stream",
                "data": {
                    "chunk": AIMessageChunk(
                        content="",
                        tool_call_chunks=[{"name": None, "args": '"headline":"UK 1,049"}', "id": None, "index": 0}],
                    )
                },
            }
            yield {
                "event": "on_chain_end",
                "name": "LangGraph",
                "data": {"output": {"messages": [], "structured_response": expected_card}},
            }

    class _FakeAdapter:
        def __init__(self, _mcp) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def list_tools(self):
            return []

    monkeypatch.setattr("fizzwell.agent.runner.build_system_prompt", lambda: "sys")
    monkeypatch.setattr("fizzwell.agent.runner.init_chat_model", lambda *a, **kw: object())
    monkeypatch.setattr("fizzwell.agent.runner.MCPAdapter", _FakeAdapter)
    monkeypatch.setattr("fizzwell.agent.runner.create_agent", lambda **_kw: _FakeAgent())

    events = [ev async for ev in ask_stream("How many UK customers?", thread_id="thread-stream-1")]
    assert [ev for ev in events if ev["type"] == "thinking"] == [{"type": "thinking", "delta": "Checking schema."}]
    assert [ev for ev in events if ev["type"] == "token"] == [{"type": "token", "delta": "Querying orders."}]
    partials = [ev for ev in events if ev["type"] == "answer_partial"]
    assert len(partials) == 2
    assert partials[0]["card"] == {"status": "answered"}
    assert partials[1]["card"] == {"status": "answered", "headline": "UK 1,049"}
    assert any(ev["type"] == "answer" and ev["card"]["headline"] == "UK 1,049" for ev in events)


@pytest.mark.asyncio
async def test_ask_stream_cancellation_restores_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid = "thread-rollback-test"
    delete_thread_checkpoint(tid)
    _CHECKPOINTER.storage[tid] = {"sentinel": "prior-turn"}

    class _CancellingAgent:
        async def astream_events(self, _inputs, config=None, version=None):
            _CHECKPOINTER.storage[tid] = {"sentinel": "corrupted-in-flight"}
            yield {"event": "on_tool_start", "name": "query_sql", "data": {"input": {"sql": "SELECT 1"}}}
            raise asyncio.CancelledError()

    class _FakeAdapter:
        def __init__(self, _mcp) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def list_tools(self):
            return []

    monkeypatch.setattr("fizzwell.agent.runner.build_system_prompt", lambda: "sys")
    monkeypatch.setattr("fizzwell.agent.runner.init_chat_model", lambda *a, **kw: object())
    monkeypatch.setattr("fizzwell.agent.runner.MCPAdapter", _FakeAdapter)
    monkeypatch.setattr("fizzwell.agent.runner.create_agent", lambda **_kw: _CancellingAgent())

    try:
        with pytest.raises(asyncio.CancelledError):
            async for _ in ask_stream("Follow up?", thread_id=tid):
                pass
        assert _CHECKPOINTER.storage[tid] == {"sentinel": "prior-turn"}
    finally:
        delete_thread_checkpoint(tid)


def test_unparsed_output_card_shows_model_text() -> None:
    from fizzwell.agent.runner import _message_text, _unparsed_output_card

    class Msg:
        content = [{"type": "text", "text": "I'm sorry, but I cannot assist with that request."}]

    card = _unparsed_output_card(_message_text(Msg()), "Failed to parse structured output: bad json")
    assert card.status == "unanswerable"
    assert "declined" not in card.headline
    assert "bad json" in card.caveats[0].text
    assert "cannot assist" in card.summary
    assert _unparsed_output_card("").summary


def test_drop_unexecuted_sql_keeps_only_run_queries() -> None:
    from fizzwell.agent.runner import _drop_unexecuted_sql, _norm_sql
    from fizzwell.models import SqlQueryRef

    card = AnswerCard(status="answered", headline="h", summary="s", period="", market="", working="",
                      sql_queries=[SqlQueryRef(purpose="ran", sql="SELECT 1;"), SqlQueryRef(purpose="invented", sql="SELECT 2")])
    out = _drop_unexecuted_sql(card, {_norm_sql("select   1")})
    assert [q.purpose for q in out.sql_queries] == ["ran"]
    assert _drop_unexecuted_sql(out, {_norm_sql("SELECT 1")}) is out


def test_md_summary_keeps_points_as_list() -> None:
    from fizzwell.models import _md_summary

    assert _md_summary("Lead.\n- A.\n- B.\nQuestion?") == "Lead.\n\n- A.\n- B.\n\nQuestion?"
    assert _md_summary("Plain answer.") == "Plain answer."
