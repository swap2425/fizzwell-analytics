"""FastAPI server for Fizzwell Performance Assistant."""

from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import json
import os
import re
import socket
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from pydantic import BaseModel, Field

from fizzwell.agent.runner import ask_stream, delete_thread_checkpoint, generate_thread_title
from fizzwell.api.thread_db import ThreadDB
from fizzwell.config import BRIEF_QUESTIONS, DB_PATH, DOCS_DIR, THREADS_DB_PATH, get_model_name

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"

app = FastAPI(title="Fizzwell Performance Assistant")


class AskRequest(BaseModel):
    question: str = Field(..., max_length=10_000)
    thread_id: str | None = Field(default=None, max_length=128)


class ExportRequest(BaseModel):
    rows: list[list[str | int | float | None]] = Field(..., min_length=1, max_length=5_000)
    filename: str = Field(default="fizzwell-table", max_length=80)
    format: str = Field(default="csv", pattern="^(csv|xlsx)$")


_NUM_RE = re.compile(r"^-?[£$]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?%?x?$")
_SCI_RE = re.compile(r"^[+-]?\d+(\.\d+)?[eE][+-]?\d+$")


def _is_number(text: str) -> bool:
    """Grouped thousands or plain digits (with £/$/%/x decoration) or plain scientific notation; '007' stays text."""
    if _SCI_RE.match(text):
        return True
    return bool(_NUM_RE.match(text)) and not re.match(r"^-?[£$]?0\d", text)


def _safe_text(cell: Any) -> str:
    """Stringify a cell; prefix ' to text starting with =,+,-,@ so spreadsheets don't run it as a formula."""
    text = "" if cell is None else str(cell).strip()
    return "'" + text if text[:1] in ("=", "+", "-", "@") and not _is_number(text) else text


def _excel_value(cell: Any) -> str | float:
    """Turn '£1,234.50' / '-£2,923' / '39.9%' / '4.02x' into numbers so Excel can sum them; keep other text."""
    if isinstance(cell, (int, float)):
        return cell
    text = _safe_text(cell)
    if not _is_number(text):
        return text
    value = float(re.sub(r"[£$%x,]", "", text))
    return value / 100 if text.endswith("%") else value


def _xlsx_clean(value: str | float) -> str | float:
    """openpyxl raises IllegalCharacterError on control characters; drop them."""
    return ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value


def _table_file(rows: list[list[Any]], fmt: str) -> bytes:
    if fmt == "csv":
        buf = io.StringIO()
        csv.writer(buf).writerows([_safe_text(c) for c in row] for row in rows)
        return ("\ufeff" + buf.getvalue()).encode("utf-8")  # BOM so Excel shows £ correctly
    wb = Workbook()
    ws = wb.active
    ws.append([_xlsx_clean(_safe_text(c)) for c in rows[0]])
    for row in rows[1:]:
        ws.append([_xlsx_clean(_excel_value(c)) for c in row])
        for cell, raw in zip(ws[ws.max_row], row):
            if str(raw).strip().endswith("%") and isinstance(cell.value, float):
                cell.number_format = "0.0%"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_substantive_card(card: dict[str, Any] | None) -> bool:
    """Return True if the card contains analytical/doc substance worth naming the thread from."""
    if not isinstance(card, dict):
        return False
    if card.get("status") not in (None, "", "answered"):
        return True
    for field in ("sql_queries", "metrics", "table", "doc_citations"):
        val = card.get(field)
        if val:
            return True
    for scope_field in ("period", "market"):
        val = str(card.get(scope_field) or "").strip().lower()
        if val and val not in ("n/a", "na", "none", "null", "-", "—", "not applicable"):
            return True
    return False


def _make_thread_title(question: str, max_len: int = 34) -> str:
    """Format the initial first-turn title as 'Query <shortened prefix>'."""
    collapsed = " ".join(question.split())
    if not collapsed:
        return "Query"
    budget = max(8, max_len - 6)
    if len(collapsed) <= budget:
        return f"Query {collapsed}"
    cut = collapsed[: budget - 1].rsplit(" ", 1)[0].strip()
    if not cut:
        cut = collapsed[: budget - 1].strip()
    return f"Query {cut}…"


class _ThreadStore:
    """In-memory thread history and per-thread locks matching InMemorySaver lifetime."""

    def __init__(self, db: ThreadDB) -> None:
        self._db = db
        self._threads: dict[str, dict[str, Any]] = db.load_all()
        self._locks: dict[str, asyncio.Lock] = {}

    def get_lock(self, thread_id: str) -> asyncio.Lock:
        lock = self._locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[thread_id] = lock
        return lock

    def list_summaries(self) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for tid, thread in self._threads.items():
            turns = thread["turns"]
            last_card = next(
                (t["card"] for t in reversed(turns) if isinstance(t.get("card"), dict)),
                None,
            )
            lock = self._locks.get(tid)
            summaries.append(
                {
                    "thread_id": tid,
                    "title": thread["title"],
                    "turn_count": len(turns),
                    "created_at": thread["created_at"],
                    "updated_at": thread["updated_at"],
                    "last_status": last_card.get("status") if last_card else None,
                    "last_market": last_card.get("market") if last_card else None,
                    "busy": bool(lock and lock.locked()),
                }
            )
        summaries.sort(key=lambda item: item["updated_at"], reverse=True)
        return summaries

    def get(self, thread_id: str) -> dict[str, Any] | None:
        return self._threads.get(thread_id)

    def snapshot(self, thread_id: str) -> dict[str, Any] | None:
        thread = self._threads.get(thread_id)
        return None if thread is None else {**thread, "turns": list(thread["turns"])}

    def ensure_thread(self, thread_id: str, first_question: str) -> dict[str, Any]:
        existing = self._threads.get(thread_id)
        if existing is not None:
            return existing
        now = _utc_now()
        created: dict[str, Any] = {
            "thread_id": thread_id,
            "title": _make_thread_title(first_question),
            "needs_topic_title": True,
            "created_at": now,
            "updated_at": now,
            "turns": [],
        }
        self._threads[thread_id] = created
        return created

    def append_turn(self, thread_id: str, turn: dict[str, Any]) -> None:
        thread = self._threads.get(thread_id)
        if thread is None:
            return
        thread["turns"].append(turn)
        thread["updated_at"] = turn.get("created_at") or _utc_now()
        self._db.save(thread)

    def set_title(self, thread_id: str, title: str, *, needs_topic_title: bool | None = None) -> None:
        thread = self._threads.get(thread_id)
        cleaned = title.strip()
        if thread is not None and cleaned:
            thread["title"] = cleaned
            if needs_topic_title is not None:
                thread["needs_topic_title"] = needs_topic_title
            if thread["turns"]:
                self._db.save(thread)

    def remove_if_empty(self, thread_id: str) -> None:
        thread = self._threads.get(thread_id)
        if thread is not None and not thread["turns"]:
            self._threads.pop(thread_id, None)
            lock = self._locks.get(thread_id)
            if lock is not None and not lock.locked():
                self._locks.pop(thread_id, None)

    def cleanup_lock_if_unused(self, thread_id: str) -> None:
        if thread_id not in self._threads:
            lock = self._locks.get(thread_id)
            if lock is not None and not lock.locked():
                self._locks.pop(thread_id, None)

    def delete(self, thread_id: str) -> bool:
        lock = self._locks.get(thread_id)
        if lock is not None and lock.locked():
            raise HTTPException(
                status_code=409,
                detail="This thread is currently answering a question. Stop it before deleting.",
            )
        existed = thread_id in self._threads
        self._threads.pop(thread_id, None)
        self._locks.pop(thread_id, None)
        delete_thread_checkpoint(thread_id)
        self._db.delete(thread_id)
        return existed

    def reset(self) -> None:
        for tid in list(self._threads):
            delete_thread_checkpoint(tid)
        self._threads.clear()
        self._locks.clear()
        self._db.clear()


def _threads_db_path() -> Path | None:
    """FIZZWELL_THREADS_DB overrides the file; set it to an empty string to keep threads in memory only."""
    raw = os.environ.get("FIZZWELL_THREADS_DB")
    if raw is None:
        return THREADS_DB_PATH
    return Path(raw) if raw.strip() else None


_THREADS = _ThreadStore(ThreadDB(_threads_db_path()))


def _family(host: str) -> socket.AddressFamily:
    return socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)[0][0]


def _port_in_use(host: str, port: int) -> bool:
    """Bind check (SO_REUSEADDR keeps TIME_WAIT ports usable) plus a connect probe: on macOS a
    127.0.0.1 bind succeeds even when another process listens on 0.0.0.0."""
    family = _family(host)
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return True
    probe = "::1" if family == socket.AF_INET6 and host in ("::", "::1") else host
    if probe in ("0.0.0.0", "localhost"):
        probe = "127.0.0.1"
    try:
        with socket.create_connection((probe, port), timeout=0.5):
            return True
    except OSError:
        return False


def find_free_port(preferred: int, host: str = "127.0.0.1", max_tries: int = 50) -> int:
    """Return preferred port if free, else scan upward (never past 65535) for the next free port."""
    last = min(preferred + max_tries - 1, 65535)
    for candidate in range(preferred, last + 1):
        if not _port_in_use(host, candidate):
            return candidate
    raise RuntimeError(f"No free port found in range {preferred}..{last}")


@app.get("/api/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "model": get_model_name(),
        "db_ready": DB_PATH.is_file(),
        "docs_count": len(list(DOCS_DIR.glob("*.md"))),
    }


@app.get("/api/questions")
def questions() -> dict[str, list[str]]:
    return {"questions": BRIEF_QUESTIONS}


@app.get("/api/threads")
async def list_threads() -> dict[str, list[dict[str, Any]]]:
    return {"threads": _THREADS.list_summaries()}


@app.get("/api/threads/{thread_id}")
async def get_thread(thread_id: str) -> dict[str, Any]:
    thread = _THREADS.snapshot(thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    return thread


@app.delete("/api/threads/{thread_id}")
async def delete_thread(thread_id: str) -> dict[str, str]:
    if not _THREADS.delete(thread_id):
        raise HTTPException(status_code=404, detail="Thread not found")
    return {"deleted": thread_id}


class _LockedStreamingResponse(StreamingResponse):
    """Runs `release` when the response ends, even if the body generator never started."""

    def __init__(self, release: Callable[[], None], *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._release = release

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


@app.post("/api/ask")
async def ask(req: AskRequest) -> StreamingResponse:
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question cannot be empty.")

    tid = (req.thread_id or "").strip() or f"thread-{uuid.uuid4().hex[:12]}"
    lock = _THREADS.get_lock(tid)
    if lock.locked():
        raise HTTPException(
            status_code=409,
            detail="This thread is already answering a question. Wait for it to finish or stop it first.",
        )
    await lock.acquire()

    existed = _THREADS.get(tid) is not None
    thread = _THREADS.ensure_thread(tid, question)
    is_first_turn = len(thread["turns"]) == 0

    released = False
    appended = False

    def release() -> None:
        """Idempotent via closure flag, so we never release a lock a later request acquired."""
        nonlocal released
        if released:
            return
        released = True
        lock.release()
        if not existed:
            _THREADS.remove_if_empty(tid)
        _THREADS.cleanup_lock_if_unused(tid)

    async def event_stream() -> AsyncIterator[str]:
        turn_trace: list[dict[str, Any]] = []
        thinking_parts: list[str] = []
        final_card: dict[str, Any] | None = None
        final_usage: dict[str, Any] | None = None
        final_error: str | None = None
        completed = False

        def persist() -> None:
            nonlocal appended
            if appended:
                return
            appended = True
            _THREADS.append_turn(
                tid,
                {
                    "question": question,
                    "thinking": "".join(thinking_parts).strip(),
                    "trace": turn_trace,
                    "card": final_card,
                    "usage": final_usage,
                    "error": final_error,
                    "created_at": _utc_now(),
                },
            )

        try:
            yield f"data: {json.dumps({'type': 'thread', 'thread_id': tid, 'title': thread['title']})}\n\n"
            history = list(thread["turns"])  # used by the agent only if it lost this thread's memory (restart)
            async with contextlib.aclosing(ask_stream(question, thread_id=tid, history=history)) as stream:
                async for ev in stream:
                    etype = ev.get("type")
                    if etype in ("thinking", "token"):  # the UI shows both as thinking, so a reload must too
                        delta = ev.get("delta") or ""
                        if delta:
                            thinking_parts.append(delta)
                    elif etype == "tool_end":
                        turn_trace.append(
                            {
                                "tool": ev.get("tool", ""),
                                "args": ev.get("args", {}),
                                "elapsed_ms": ev.get("elapsed_ms", 0.0),
                                "preview": ev.get("preview", ""),
                            }
                        )
                    elif etype == "answer":
                        final_card = ev.get("card")
                    elif etype == "usage":
                        final_usage = ev
                    elif etype == "error":
                        final_error = str(ev.get("message") or "Unknown error")
                    elif etype == "done":
                        completed = True
                        continue

                    yield f"data: {json.dumps(ev)}\n\n"

            if completed and (final_card is not None or final_error is not None):
                persist()

            if completed:
                yield f"data: {json.dumps({'type': 'done', 'thread_id': tid})}\n\n"
                release()

            if (
                completed
                and (final_card is not None or final_error is not None)
                and thread.get("needs_topic_title")
                and isinstance(final_card, dict)
                and final_card.get("headline")
            ):
                if _is_substantive_card(final_card):
                    try:
                        ai_title = await asyncio.wait_for(
                            generate_thread_title(question, str(final_card["headline"])),
                            timeout=4.0,
                        )
                    except Exception:
                        ai_title = None
                    if ai_title and ai_title.lower() != "new chat":
                        _THREADS.set_title(tid, ai_title, needs_topic_title=False)
                        yield f"data: {json.dumps({'type': 'thread_title', 'thread_id': tid, 'title': ai_title})}\n\n"
                elif is_first_turn:
                    _THREADS.set_title(tid, "New chat", needs_topic_title=True)
                    yield f"data: {json.dumps({'type': 'thread_title', 'thread_id': tid, 'title': 'New chat'})}\n\n"
        finally:
            if final_card is not None:  # answer reached the client; keep history consistent without `done`
                persist()
            release()

    return _LockedStreamingResponse(
        release,
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/export")
def export_table(req: ExportRequest) -> Response:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", req.filename).strip("-.") or "fizzwell-table"
    media = {
        "csv": "text/csv; charset=utf-8",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }[req.format]
    return Response(
        _table_file(req.rows, req.format),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}.{req.format}"'},
    )


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_INDEX, media_type="text/html")
