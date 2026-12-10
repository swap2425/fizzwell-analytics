"""Threads survive a server restart (SQLite), and the agent's memory is rebuilt from saved turns."""

from __future__ import annotations

import json

from fizzwell.agent import runner
from fizzwell.api.app import _ThreadStore
from fizzwell.api.thread_db import ThreadDB


def _turn(question: str, headline: str) -> dict:
    card = {"status": "answered", "headline": headline, "summary": "s", "period": "Sep 2026", "market": "UK",
            "working": "w", "metrics": [], "sql_queries": [], "doc_citations": [], "caveats": []}
    return {"question": question, "thinking": "", "trace": [], "card": card, "usage": None, "error": None,
            "created_at": "2026-12-09T10:00:00+00:00"}


def test_threads_survive_restart_and_delete_is_persisted(tmp_path) -> None:
    db_path = tmp_path / "threads.db"
    store = _ThreadStore(ThreadDB(db_path))
    store.ensure_thread("t1", "UK CAC?")
    store.append_turn("t1", _turn("UK CAC?", "UK CAC was £41.97"))
    store.set_title("t1", "UK CAC September", needs_topic_title=False)
    store.ensure_thread("t2", "never answered")  # no turns -> not persisted

    restarted = _ThreadStore(ThreadDB(db_path))  # simulates a fresh server process
    thread = restarted.get("t1")
    assert thread is not None and thread["title"] == "UK CAC September"
    assert thread["turns"][0]["card"]["headline"] == "UK CAC was £41.97"
    assert restarted.get("t2") is None

    restarted.delete("t1")
    assert _ThreadStore(ThreadDB(db_path)).get("t1") is None


def test_corrupt_row_is_skipped_not_fatal(tmp_path) -> None:
    import sqlite3

    db = ThreadDB(tmp_path / "threads.db")
    with sqlite3.connect(db.path) as conn:
        conn.execute("INSERT INTO threads VALUES ('bad', '{not json')")
    assert ThreadDB(db.path).load_all() == {}


def test_history_messages_rebuild_conversation_from_cards() -> None:
    turns = [_turn("UK CAC?", "£41.97"), {"question": "stopped", "card": None}, _turn("And US?", "£38.10")]
    msgs = runner.history_messages(turns)
    assert [type(m).__name__ for m in msgs] == ["HumanMessage", "AIMessage", "HumanMessage", "AIMessage"]
    assert msgs[0].content == "UK CAC?" and json.loads(msgs[1].content)["headline"] == "£41.97"


def test_history_seeds_only_when_agent_has_no_memory() -> None:
    tid = "test-seed-thread"
    runner.delete_thread_checkpoint(tid)
    assert not runner.has_thread_memory(tid)
    runner._CHECKPOINTER.storage[tid] = {"sentinel": {}}
    try:
        assert runner.has_thread_memory(tid)
    finally:
        runner.delete_thread_checkpoint(tid)


async def test_ask_stream_seeds_history_only_for_a_forgotten_thread(monkeypatch) -> None:
    seen: list[list] = []

    class _FakeAgent:
        async def astream_events(self, inputs, config=None, version=None):
            seen.append(inputs["messages"])
            runner._CHECKPOINTER.storage[config["configurable"]["thread_id"]] = {"x": {}}  # agent now remembers
            yield {"event": "on_chain_end", "name": "LangGraph",
                   "data": {"output": {"messages": [], "structured_response": _turn("q", "h")["card"]}}}

    class _FakeAdapter:
        def __init__(self, _mcp) -> None: ...
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return False
        async def list_tools(self): return []

    monkeypatch.setattr(runner, "build_system_prompt", lambda: "sys")
    monkeypatch.setattr(runner, "init_chat_model", lambda *a, **kw: object())
    monkeypatch.setattr(runner, "MCPAdapter", _FakeAdapter)
    monkeypatch.setattr(runner, "create_agent", lambda **_kw: _FakeAgent())

    tid = "test-forgotten-thread"
    runner.delete_thread_checkpoint(tid)
    history = [_turn("UK CAC?", "£41.97")]
    try:
        [ev async for ev in runner.ask_stream("And US?", thread_id=tid, history=history)]
        [ev async for ev in runner.ask_stream("And by week?", thread_id=tid, history=history)]
    finally:
        runner.delete_thread_checkpoint(tid)
    assert [m.content for m in seen[0]][::2] == ["UK CAC?", "And US?"]  # restart: earlier turn replayed first
    assert [m.content for m in seen[1]] == ["And by week?"]  # agent already remembers: no duplicate replay
