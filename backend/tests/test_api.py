"""Offline FastAPI endpoint and port-finder tests (no LLM calls)."""

from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from fizzwell.api.app import STATIC_INDEX, _THREADS, app, find_free_port


def test_health_questions_and_index() -> None:
    client = TestClient(app)

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    body = r_health.json()
    assert body["status"] == "ok"
    assert body["db_ready"] is True
    assert body["docs_count"] == 14

    r_q = client.get("/api/questions")
    assert r_q.status_code == 200
    assert len(r_q.json()["questions"]) == 10

    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "Fizzwell Analytics" in r_idx.text


def test_index_html_guards() -> None:
    html = STATIC_INDEX.read_text(encoding="utf-8")
    assert "!resp.ok" in html
    assert "e.isComposing" in html
    assert "Stream ended without an answer. Check server logs or try again." in html
    assert "This conversation ended when the server restarted" in html
    assert "function renderCard(" in html
    assert "model-pill" not in html
    assert "/api/health" not in html


def test_find_free_port_returns_valid_port() -> None:
    port = find_free_port(8420)
    assert isinstance(port, int) and port >= 8420


def test_find_free_port_skips_bound_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bound:
        bound.bind(("127.0.0.1", 0))
        bound.listen(1)
        busy_port = bound.getsockname()[1]
        next_port = find_free_port(busy_port)
        assert next_port != busy_port
        assert next_port > busy_port


def test_threads_crud_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    _THREADS.reset()

    async def fake_ask_stream(question: str, thread_id: str | None = None, history=None):
        tid = thread_id or "thread-fallback"
        yield {"type": "thinking", "delta": "Checking metrics."}
        yield {"type": "token", "delta": " Then querying."}  # plain model text shown live as thinking
        yield {
            "type": "tool_end",
            "tool": "query_sql",
            "args": {"sql": "SELECT 1"},
            "elapsed_ms": 12.5,
            "preview": "1",
        }
        yield {
            "type": "answer",
            "thread_id": tid,
            "card": {
                "status": "answered",
                "headline": f"Answered: {question[:20]}",
                "summary": "Done.",
                "period": "Sep 2026",
                "market": "UK",
                "working": "SQL",
            },
        }
        yield {"type": "done", "thread_id": tid}

    title_calls = 0

    async def fake_title(_question: str, _headline: str) -> str | None:
        nonlocal title_calls
        title_calls += 1
        return "Sep 2026 new customers"

    monkeypatch.setattr("fizzwell.api.app.ask_stream", fake_ask_stream)
    monkeypatch.setattr("fizzwell.api.app.generate_thread_title", fake_title)
    client = TestClient(app)

    assert client.get("/api/threads").json() == {"threads": []}

    long_q = "How many new customers did each market get in September 2026 across UK and US?"
    with client.stream("POST", "/api/ask", json={"question": long_q, "thread_id": "thread-crud-1"}) as r:
        assert r.status_code == 200
        body = "".join(r.iter_text())
        assert '"type": "thread"' in body
        assert '"title": "Query ' in body
        assert '"type": "answer"' in body
        assert '"type": "thread_title"' in body
        assert '"title": "Sep 2026 new customers"' in body

    listed = client.get("/api/threads").json()["threads"]
    assert len(listed) == 1
    assert listed[0]["thread_id"] == "thread-crud-1"
    assert listed[0]["turn_count"] == 1
    assert listed[0]["title"] == "Sep 2026 new customers"
    assert title_calls == 1

    # Second turn on the same thread keeps the AI title without calling generate_thread_title again
    with client.stream("POST", "/api/ask", json={"question": "And what about US?", "thread_id": "thread-crud-1"}) as r2:
        assert r2.status_code == 200
        body2 = "".join(r2.iter_text())
        assert '"type": "thread_title"' not in body2
    assert title_calls == 1

    detail = client.get("/api/threads/thread-crud-1")
    assert detail.status_code == 200
    assert len(detail.json()["turns"]) == 2
    assert detail.json()["turns"][0]["thinking"] == "Checking metrics. Then querying."

    # Fallback when generate_thread_title returns None: keeps "Query …" title cleanly
    async def fake_title_none(_question: str, _headline: str) -> str | None:
        return None

    monkeypatch.setattr("fizzwell.api.app.generate_thread_title", fake_title_none)
    with client.stream("POST", "/api/ask", json={"question": long_q, "thread_id": "thread-crud-2"}) as r3:
        assert r3.status_code == 200
        body3 = "".join(r3.iter_text())
        assert '"type": "thread_title"' not in body3
    fallback_thread = client.get("/api/threads/thread-crud-2").json()
    assert fallback_thread["title"].startswith("Query ")
    assert fallback_thread["title"].endswith("…")
    assert len(fallback_thread["title"]) <= 34

    deleted = client.delete("/api/threads/thread-crud-1")
    assert deleted.status_code == 200
    assert client.get("/api/threads/thread-crud-1").status_code == 404
    _THREADS.reset()


def test_greeting_keeps_new_chat_until_first_real_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _THREADS.reset()
    title_calls = 0

    async def fake_ask_stream(question: str, thread_id: str | None = None, history=None):
        tid = thread_id or "thread-greet"
        if question.lower() == "hi":
            card = {
                "status": "answered",
                "headline": "Hi — how can I help?",
                "summary": "Ask about UK or US revenue, CAC, ROAS, or repeat rates.",
                "period": "",
                "market": "",
                "working": "",
            }
        else:
            card = {
                "status": "answered",
                "headline": "UK CAC was £42 in September 2026.",
                "summary": "Computed from £44,027 spend and 1,049 new customers.",
                "period": "Sep 2026",
                "market": "UK",
                "working": "Queried ad_spend and orders.",
            }
        yield {"type": "answer", "thread_id": tid, "card": card}
        yield {"type": "done", "thread_id": tid}

    async def fake_title(_question: str, _headline: str) -> str | None:
        nonlocal title_calls
        title_calls += 1
        return "UK CAC September 2026"

    monkeypatch.setattr("fizzwell.api.app.ask_stream", fake_ask_stream)
    monkeypatch.setattr("fizzwell.api.app.generate_thread_title", fake_title)
    client = TestClient(app)

    # Turn 1: greeting -> "New chat", generate_thread_title NOT called yet
    with client.stream("POST", "/api/ask", json={"question": "hi", "thread_id": "thread-greet-1"}) as r1:
        assert r1.status_code == 200
        body1 = "".join(r1.iter_text())
        assert '"title": "New chat"' in body1
    assert title_calls == 0
    assert client.get("/api/threads/thread-greet-1").json()["title"] == "New chat"

    # Turn 2: real analytical question -> triggers generate_thread_title
    with client.stream("POST", "/api/ask", json={"question": "What was UK CAC in Sep 2026?", "thread_id": "thread-greet-1"}) as r2:
        assert r2.status_code == 200
        body2 = "".join(r2.iter_text())
        assert '"type": "thread_title"' in body2
        assert '"title": "UK CAC September 2026"' in body2
    assert title_calls == 1
    assert client.get("/api/threads/thread-greet-1").json()["title"] == "UK CAC September 2026"
    _THREADS.reset()


@pytest.mark.asyncio
async def test_per_thread_lock_returns_409_and_abort_leaves_thread_usable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _THREADS.reset()
    entered = asyncio.Event()
    disconnect_event = asyncio.Event()
    cancelled_first = False
    call_count = 0

    async def fake_ask_stream(question: str, thread_id: str | None = None, history=None):
        nonlocal call_count, cancelled_first
        call_count += 1
        tid = thread_id or "thread-lock"
        if call_count == 1:
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled_first = True
                raise
        yield {
            "type": "answer",
            "thread_id": tid,
            "card": {
                "status": "answered",
                "headline": f"OK: {question}",
                "summary": "Recovered.",
                "period": "Sep 2026",
                "market": "UK",
                "working": "SQL",
            },
        }
        yield {"type": "done", "thread_id": tid}

    async def fake_title_none(_question: str, _headline: str) -> str | None:
        return None

    monkeypatch.setattr("fizzwell.api.app.ask_stream", fake_ask_stream)
    monkeypatch.setattr("fizzwell.api.app.generate_thread_title", fake_title_none)

    body_bytes = json.dumps({"question": "First question", "thread_id": "thread-lock-1"}).encode()
    sent_messages: list[dict[str, object]] = []
    req_sent = False

    async def receive() -> dict[str, object]:
        nonlocal req_sent
        if not req_sent:
            req_sent = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(msg: dict[str, object]) -> None:
        sent_messages.append(msg)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/ask",
        "raw_path": b"/api/ask",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 12345),
        "server": ("test", 80),
    }

    first_task = asyncio.create_task(app(scope, receive, send))
    await asyncio.wait_for(entered.wait(), timeout=2.0)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Concurrent request on the same thread_id must return 409
        conflict = await client.post(
            "/api/ask",
            json={"question": "Second overlapping", "thread_id": "thread-lock-1"},
        )
        assert conflict.status_code == 409

        # Trigger client disconnect -> Starlette cancels server work and releases lock
        disconnect_event.set()
        await asyncio.wait_for(first_task, timeout=2.0)
        assert cancelled_first is True

        # Follow-up request on the same thread_id must succeed
        retry_resp = await client.post(
            "/api/ask",
            json={"question": "Retry after abort", "thread_id": "thread-lock-1"},
        )
        assert retry_resp.status_code == 200
        assert '"headline": "OK: Retry after abort"' in retry_resp.text

        detail = await client.get("/api/threads/thread-lock-1")
        assert detail.status_code == 200
        assert len(detail.json()["turns"]) == 1
        assert detail.json()["turns"][0]["question"] == "Retry after abort"

    _THREADS.reset()


def test_export_table_csv_and_xlsx() -> None:
    import io

    from openpyxl import load_workbook

    client = TestClient(app)
    rows = [["Market", "Net revenue", "Share"], ["UK", "£63,969", "39.9%"], ["=HYPERLINK(\"x\")", "-£2,923", "4.02x"]]

    res = client.post("/api/export", json={"rows": rows, "filename": "UK net / revenue", "format": "csv"})
    assert res.status_code == 200
    assert 'filename="UK-net-revenue.csv"' in res.headers["content-disposition"]
    text = res.content.decode("utf-8-sig")
    assert "£63,969" in text and "'=HYPERLINK" in text  # formula injection neutralised

    res = client.post("/api/export", json={"rows": rows, "format": "xlsx"})
    assert res.status_code == 200
    ws = load_workbook(io.BytesIO(res.content)).active
    assert [c.value for c in ws[2]] == ["UK", 63969.0, 0.399]
    assert ws["C2"].number_format == "0.0%"
    assert [c.value for c in ws[3]] == ["'=HYPERLINK(\"x\")", -2923.0, 4.02]

    assert client.post("/api/export", json={"rows": rows, "format": "pdf"}).status_code == 422
    assert client.post("/api/export", json={"rows": [], "format": "csv"}).status_code == 422


def test_number_conversion_and_formula_guard() -> None:
    from fizzwell.api.app import _excel_value, _safe_text

    for text in ("1,5%", "1,2,3", "007"):
        assert _excel_value(text) == text
    assert _excel_value("1,234.5") == 1234.5
    assert _excel_value("39.9%") == pytest.approx(0.399)
    assert _safe_text("-1e-07") == "-1e-07"
    assert _safe_text("-£2,923") == "-£2,923"
    assert _safe_text("=1+1") == "'=1+1"
    assert _safe_text("-abc") == "'-abc"


def test_export_xlsx_strips_control_characters() -> None:
    res = TestClient(app).post("/api/export", json={"rows": [["a\x00b"], ["c\x07d"]], "format": "xlsx"})
    assert res.status_code == 200


def test_find_free_port_detects_wildcard_listener_and_caps() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("0.0.0.0", 0))
        s.listen(1)
        busy = s.getsockname()[1]
        assert find_free_port(busy) != busy
    with pytest.raises(RuntimeError):
        find_free_port(65536)


def test_find_free_port_ipv6_host() -> None:
    if not socket.has_ipv6:
        pytest.skip("no ipv6")
    assert find_free_port(8420, host="::") >= 8420


@pytest.mark.asyncio
async def test_lock_released_when_body_never_iterated() -> None:
    _THREADS.reset()
    tid = "thread-never-iterated"
    sent: list[dict] = []

    sent_body = False

    async def receive():
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": json.dumps({"question": "q", "thread_id": tid}).encode()}
        await asyncio.Event().wait()  # no disconnect; only send fails

    async def send(msg):
        raise OSError("client gone")  # fails before the body generator ever starts

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": "/api/ask", "raw_path": b"/api/ask", "query_string": b"",
        "headers": [(b"content-type", b"application/json")], "client": ("127.0.0.1", 1), "server": ("t", 80),
    }
    with pytest.raises(Exception):
        await app(scope, receive, send)
    assert not _THREADS.get_lock(tid).locked()
    assert _THREADS.get(tid) is None
    _THREADS.reset()


@pytest.mark.asyncio
async def test_answer_persisted_even_if_done_never_arrives(monkeypatch: pytest.MonkeyPatch) -> None:
    _THREADS.reset()

    async def fake_ask_stream(question: str, thread_id: str | None = None, history=None):
        yield {"type": "answer", "thread_id": thread_id, "card": {"status": "answered", "headline": "H"}}
        await asyncio.Event().wait()  # client "stops" before done

    monkeypatch.setattr("fizzwell.api.app.ask_stream", fake_ask_stream)
    resp = await app.router.routes[[r.path for r in app.router.routes].index("/api/ask")].endpoint(
        __import__("fizzwell.api.app", fromlist=["AskRequest"]).AskRequest(question="q", thread_id="t-nodone")
    )
    gen = resp.body_iterator
    await gen.__anext__()  # thread event
    await gen.__anext__()  # answer event
    await gen.aclose()  # disconnect
    thread = _THREADS.snapshot("t-nodone")
    assert thread is not None and len(thread["turns"]) == 1
    assert not _THREADS.get_lock("t-nodone").locked()
    _THREADS.reset()
