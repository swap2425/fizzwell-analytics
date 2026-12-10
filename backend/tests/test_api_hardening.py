"""Offline API hardening tests (zero LLM calls)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from fizzwell.api.app import _THREADS, app


def test_ask_rejects_oversized_question_and_thread_id() -> None:
    _THREADS.reset()
    client = TestClient(app)

    r_q = client.post("/api/ask", json={"question": "x" * 10_001})
    assert r_q.status_code == 422

    r_tid = client.post("/api/ask", json={"question": "Valid question?", "thread_id": "t" * 129})
    assert r_tid.status_code == 422


@pytest.mark.asyncio
async def test_ask_stream_closed_before_lock_released_on_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _THREADS.reset()
    tid = "thread-disconnect-order"
    observed: dict[str, object] = {"closed": False, "locked_at_close": None}

    async def fake_ask_stream(question: str, thread_id: str | None = None, history=None):
        lock = _THREADS.get_lock(thread_id or tid)
        try:
            yield {"type": "thinking", "delta": "working"}
            await asyncio.sleep(10)
        finally:
            observed["closed"] = True
            observed["locked_at_close"] = lock.locked()

    monkeypatch.setattr("fizzwell.api.app.ask_stream", fake_ask_stream)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with client.stream(
            "POST",
            "/api/ask",
            json={"question": "How did UK perform?", "thread_id": tid},
        ) as resp:
            assert resp.status_code == 200
            async for line in resp.aiter_lines():
                if '"type": "thinking"' in line:
                    break

    assert observed["closed"] is True
    assert observed["locked_at_close"] is True
    assert tid not in _THREADS._threads
    assert tid not in _THREADS._locks


@pytest.mark.asyncio
async def test_done_emitted_and_lock_released_before_thread_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _THREADS.reset()
    tid = "thread-done-before-title"
    title_check: dict[str, object] = {"called": False, "locked_during_title": None}

    async def fake_ask_stream(question: str, thread_id: str | None = None, history=None):
        yield {
            "type": "answer",
            "thread_id": thread_id,
            "card": {
                "status": "answered",
                "headline": "UK grew 12% in Sep 2026",
                "summary": "Strong growth.",
                "period": "Sep 2026",
                "market": "UK",
                "working": "SQL",
            },
        }
        yield {"type": "done", "thread_id": thread_id}

    async def fake_title(_question: str, _headline: str) -> str | None:
        title_check["called"] = True
        title_check["locked_during_title"] = _THREADS.get_lock(tid).locked()
        return "UK Sep 2026 growth"

    monkeypatch.setattr("fizzwell.api.app.ask_stream", fake_ask_stream)
    monkeypatch.setattr("fizzwell.api.app.generate_thread_title", fake_title)

    events: list[str] = []
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with client.stream(
            "POST",
            "/api/ask",
            json={"question": "How did UK perform in Sep 2026?", "thread_id": tid},
        ) as resp:
            assert resp.status_code == 200
            async for line in resp.aiter_lines():
                if line.startswith("data: "):
                    ev = json.loads(line[6:])
                    events.append(ev["type"])

    assert title_check["called"] is True
    assert title_check["locked_during_title"] is False
    assert "done" in events
    assert "thread_title" in events
    assert events.index("done") < events.index("thread_title")
    assert not _THREADS.get_lock(tid).locked()


@pytest.mark.asyncio
async def test_empty_thread_and_lock_cleaned_up_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _THREADS.reset()
    tid = "thread-error-cleanup"

    async def failing_ask_stream(question: str, thread_id: str | None = None, history=None):
        yield {"type": "thinking", "delta": "starting"}
        raise RuntimeError("boom")

    monkeypatch.setattr("fizzwell.api.app.ask_stream", failing_ask_stream)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with pytest.raises(RuntimeError, match="boom"):
            async with client.stream(
                "POST",
                "/api/ask",
                json={"question": "Will this clean up?", "thread_id": tid},
            ) as resp:
                async for _ in resp.aiter_lines():
                    pass

    assert tid not in _THREADS._threads
    assert tid not in _THREADS._locks
