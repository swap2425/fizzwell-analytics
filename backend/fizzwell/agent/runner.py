"""LangChain 1.4+ create_agent runner over in-process FastMCP via MCPAdapter."""

from __future__ import annotations

import asyncio
import copy
import json
import time
import uuid
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pydantic_core

from langchain.agents import create_agent
from langchain.agents.middleware import wrap_tool_call
from langchain.chat_models import init_chat_model
from langchain.messages import AIMessage, HumanMessage, ToolMessage
from langchain.tools.tool_node import ToolCallRequest
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError

from fizzwell.agent.prompts import build_system_prompt
from fizzwell.config import DEFAULT_RECURSION_LIMIT, get_model_name, get_reasoning_effort
from fizzwell.mcp_server.server import mcp
from fizzwell.models import AnswerCard, Caveat

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from langchain.mcp import MCPAdapter

_CHECKPOINTER = InMemorySaver()
# shortcut: in-memory, so after a restart earlier turns' SQL no longer counts as executed; persist with threads if that matters
_EXECUTED_SQL: dict[str, set[str]] = {}
_ANSWER_CARD_KEYS = frozenset(AnswerCard.model_fields.keys())
_VISIBLE_PARTIAL_KEYS = (
    "status",
    "headline",
    "summary",
    "period",
    "market",
    "metrics",
    "table",
    "caveats",
)


def has_thread_memory(thread_id: str) -> bool:
    """True if the agent already holds this thread's conversation in memory."""
    return thread_id in _CHECKPOINTER.storage


def history_messages(turns: list[dict[str, Any]]) -> list[Any]:
    """Rebuild a thread's conversation from saved turns (question + final card), e.g. after a server restart.

    Tool calls are not replayed; the card's working, SQL and caveats carry what a follow-up needs.
    """
    messages: list[Any] = []
    for turn in turns:
        card = turn.get("card")
        if not turn.get("question") or not isinstance(card, dict):
            continue
        messages.append(HumanMessage(content=str(turn["question"])))
        messages.append(AIMessage(content=json.dumps(card, ensure_ascii=False)))
    return messages


def delete_thread_checkpoint(thread_id: str) -> None:
    """Remove all saved checkpoints for a thread."""
    _CHECKPOINTER.delete_thread(thread_id)
    _EXECUTED_SQL.pop(thread_id, None)


def _norm_sql(sql: str) -> str:
    return " ".join(sql.strip().rstrip(";").split()).lower()


def _drop_unexecuted_sql(card: AnswerCard, executed: set[str]) -> AnswerCard:
    """The card may only list SQL that `query_sql` actually ran in this thread."""
    kept = [q for q in card.sql_queries if _norm_sql(q.sql) in executed]
    return card if len(kept) == len(card.sql_queries) else card.model_copy(update={"sql_queries": kept})


def _snapshot_thread(thread_id: str) -> tuple[Any, dict[Any, Any], dict[Any, Any]] | None:
    """Capture a copy of a thread's checkpointer state for abort rollback."""
    if thread_id not in _CHECKPOINTER.storage:
        return None
    return (
        copy.deepcopy(_CHECKPOINTER.storage[thread_id]),
        {k: copy.deepcopy(v) for k, v in _CHECKPOINTER.writes.items() if k[0] == thread_id},
        {k: copy.deepcopy(v) for k, v in _CHECKPOINTER.blobs.items() if k[0] == thread_id},
    )


def _restore_thread(
    thread_id: str,
    snapshot: tuple[Any, dict[Any, Any], dict[Any, Any]] | None,
) -> None:
    """Restore a thread's checkpointer state after an aborted run."""
    _CHECKPOINTER.delete_thread(thread_id)
    if snapshot is None:
        return
    storage_entry, writes_entries, blobs_entries = snapshot
    _CHECKPOINTER.storage[thread_id] = storage_entry
    _CHECKPOINTER.writes.update(writes_entries)
    _CHECKPOINTER.blobs.update(blobs_entries)


def _parse_partial_card(raw_json: str) -> dict[str, Any] | None:
    """Parse an incomplete JSON object prefix into visible partial AnswerCard fields."""
    stripped = raw_json.lstrip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = pydantic_core.from_json(stripped, allow_partial="trailing-strings")
    except ValueError:
        return None
    if not isinstance(parsed, dict) or not (parsed.keys() & _ANSWER_CARD_KEYS):
        return None
    visible = {k: parsed[k] for k in _VISIBLE_PARTIAL_KEYS if k in parsed}
    return visible or None


def _extract_chunk_deltas(
    chunk: Any,
    in_answer_tool: bool,
) -> tuple[str, str, str, bool, str]:
    """Extract (thinking_delta, text_delta, answer_tool_args_delta, in_answer_tool, draft_tool_name)."""
    if chunk is None:
        return "", "", "", in_answer_tool, ""

    thinking_parts: list[str] = []
    text_parts: list[str] = []
    tool_args_parts: list[str] = []
    draft_tool_name = ""

    blocks = getattr(chunk, "content_blocks", None)
    raw_content = getattr(chunk, "content", None)
    if isinstance(blocks, list) and blocks:
        items: Any = blocks
    elif isinstance(raw_content, list):
        items = raw_content
    else:
        items = None

    if items is not None:
        for block in items:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "reasoning":
                val = block.get("reasoning") or block.get("text") or ""
                if val:
                    thinking_parts.append(str(val))
            elif btype == "thinking":
                val = block.get("thinking") or block.get("text") or ""
                if val:
                    thinking_parts.append(str(val))
            elif btype == "text":
                val = block.get("text") or ""
                if val:
                    text_parts.append(str(val))
    elif isinstance(raw_content, str) and raw_content:
        text_parts.append(raw_content)

    for tc in getattr(chunk, "tool_call_chunks", None) or []:
        if not isinstance(tc, dict):
            continue
        tc_name = tc.get("name")
        if tc_name == "AnswerCard":
            in_answer_tool = True
        elif tc_name:
            in_answer_tool = False
            draft_tool_name = str(tc_name)
        if in_answer_tool:
            args_piece = tc.get("args") or ""
            if args_piece:
                tool_args_parts.append(str(args_piece))

    return (
        "".join(thinking_parts),
        "".join(text_parts),
        "".join(tool_args_parts),
        in_answer_tool,
        draft_tool_name,
    )


@dataclass
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0

    def add(self, other: TokenUsage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.total_tokens += other.total_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_creation_tokens += other.cache_creation_tokens


@dataclass
class ToolTraceItem:
    tool: str
    args: dict[str, Any]
    elapsed_ms: float
    preview: str = ""


@dataclass
class RunResult:
    card: AnswerCard
    tool_trace: list[ToolTraceItem] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    thread_id: str = ""


@wrap_tool_call
async def _handle_tool_errors(
    request: ToolCallRequest,
    handler: Callable[[ToolCallRequest], Awaitable[ToolMessage]],
) -> ToolMessage:
    """Convert any tool exception into a ToolMessage so the agent can self-correct."""
    try:
        return await handler(request)
    except Exception as exc:
        return ToolMessage(
            content=f"Tool error: {exc}",
            tool_call_id=request.tool_call["id"],
        )


def _add_message_usage(usage: TokenUsage, msg: Any) -> None:
    """Accumulate token usage from a single chat model output message."""
    meta = getattr(msg, "usage_metadata", None)
    if not isinstance(meta, dict):
        return
    usage.input_tokens += int(meta.get("input_tokens", 0) or 0)
    usage.output_tokens += int(meta.get("output_tokens", 0) or 0)
    usage.total_tokens += int(meta.get("total_tokens", 0) or 0)
    details = meta.get("input_token_details") or {}
    if isinstance(details, dict):
        usage.cache_read_tokens += int(details.get("cache_read", 0) or 0)
        usage.cache_creation_tokens += int(details.get("cache_creation", 0) or 0)


def _usage_event(usage: TokenUsage) -> dict[str, Any]:
    return {
        "type": "usage",
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "total_tokens": usage.total_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_creation_tokens": usage.cache_creation_tokens,
    }


def _build_model_kwargs(resolved_model: str, effort: str | None) -> dict[str, Any]:
    """Return provider-specific kwargs for init_chat_model."""
    kwargs: dict[str, Any] = {}
    if effort and resolved_model.startswith(("anthropic:", "openai:")):
        kwargs["reasoning_effort"] = effort
    return kwargs


def _recursion_limit_card() -> AnswerCard:
    return AnswerCard(
        status="unanswerable",
        headline="Ran out of investigation steps",
        summary="The assistant hit its step limit before completing the analysis.",
        period="",
        market="",
        working=f"Stopped after reaching recursion_limit={DEFAULT_RECURSION_LIMIT}.",
        caveats=[
            Caveat(
                severity="error",
                text=f"Ran out of steps (recursion_limit={DEFAULT_RECURSION_LIMIT}). Try narrowing the question.",
            )
        ],
    )


def _message_text(msg: Any) -> str:
    content = getattr(msg, "content", "")
    if isinstance(content, list):
        content = "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return str(content or "").strip()


def _unparsed_output_card(text: str, parse_error: str = "") -> AnswerCard:
    detail = f" Parse error: {parse_error.strip()[:200]}" if parse_error.strip() else ""
    return AnswerCard(
        status="unanswerable",
        headline="The model returned no structured answer",
        summary=text or "The model returned no structured answer. Try rephrasing the question.",
        period="",
        market="",
        working="",
        caveats=[Caveat(severity="warning", text="The model returned plain text or malformed output instead of an answer card (for example a refusal or a schema error)." + detail)],
    )


def _coerce_card(raw: Any, fallback_text: str = "") -> AnswerCard:
    if isinstance(raw, AnswerCard):
        return raw
    if isinstance(raw, dict):
        return AnswerCard.model_validate(raw)
    return AnswerCard(
        status="unanswerable",
        headline="Structured output unavailable",
        summary=fallback_text or "The model did not return a structured AnswerCard.",
        period="",
        market="",
        working="Fallback response constructed because structured_response was missing.",
        caveats=[Caveat(severity="warning", text="Model returned unstructured text.")],
    )


async def ask_stream(
    question: str,
    thread_id: str | None = None,
    model_name: str | None = None,
    reasoning_effort: str | None = None,
    history: list[dict[str, Any]] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run one question through the agent, yielding SSE-friendly trace and answer events.

    `history` (saved turns) seeds the conversation when the agent has no memory of the thread.
    """
    resolved_model = model_name or get_model_name()
    effort = reasoning_effort if reasoning_effort is not None else get_reasoning_effort()
    tid = thread_id or f"thread-{uuid.uuid4().hex[:12]}"
    snapshot = _snapshot_thread(tid)
    usage = TokenUsage()
    last_model_text = ""
    answer_yielded = False  # once the user has seen the answer, a late close must not roll it back

    try:
        system_prompt = build_system_prompt()
        model_kwargs = _build_model_kwargs(resolved_model, effort)
        model = init_chat_model(resolved_model, streaming=True, **model_kwargs)

        async with MCPAdapter(mcp) as adapter:
            all_tools = await adapter.list_tools()
            tools = [t for t in all_tools if t.name != "present_answer"]

            agent = create_agent(
                model=model,
                tools=tools,
                system_prompt=system_prompt,
                response_format=AnswerCard,
                middleware=[
                    AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore"),
                    _handle_tool_errors,
                ],
                checkpointer=_CHECKPOINTER,
            )

            config = {
                "configurable": {"thread_id": tid},
                "recursion_limit": DEFAULT_RECURSION_LIMIT,
            }
            seed = history_messages(history or []) if not has_thread_memory(tid) else []
            inputs = {"messages": [*seed, HumanMessage(content=question)]}

            tool_starts: dict[str, tuple[str, dict[str, Any], float]] = {}
            executed_sql = set(_EXECUTED_SQL.get(tid, set()))
            final_messages: list[Any] = []
            structured_response: Any = None
            json_buf = ""
            last_partial: dict[str, Any] | None = None
            in_answer_tool = False

            async for event in agent.astream_events(inputs, config=config, version="v2"):
                kind = event.get("event")
                run_id = event.get("run_id", "")
                name = event.get("name", "")

                if kind == "on_chat_model_start":
                    json_buf = ""
                    last_partial = None
                    in_answer_tool = False

                elif kind == "on_chat_model_stream":
                    chunk = event.get("data", {}).get("chunk")
                    thinking_delta, text_delta, tool_args_delta, in_answer_tool, draft_tool_name = (
                        _extract_chunk_deltas(chunk, in_answer_tool)
                    )
                    if thinking_delta:
                        yield {"type": "thinking", "delta": thinking_delta}
                    if draft_tool_name:
                        yield {"type": "tool_draft", "tool": draft_tool_name}
                    if tool_args_delta:
                        json_buf += tool_args_delta
                        partial = _parse_partial_card(json_buf)
                        if partial is not None and partial != last_partial:
                            last_partial = partial
                            yield {"type": "answer_partial", "card": partial, "thread_id": tid}
                    elif text_delta:
                        if json_buf or text_delta.lstrip().startswith("{"):
                            json_buf += text_delta
                            partial = _parse_partial_card(json_buf)
                            if partial is not None and partial != last_partial:
                                last_partial = partial
                                yield {"type": "answer_partial", "card": partial, "thread_id": tid}
                        else:
                            yield {"type": "token", "delta": text_delta}

                elif kind == "on_tool_start":
                    raw_input = event.get("data", {}).get("input", {})
                    args = raw_input if isinstance(raw_input, dict) else {"input": str(raw_input)}
                    tool_starts[run_id] = (name, args, time.perf_counter())
                    yield {"type": "tool_start", "tool": name, "args": args}

                elif kind == "on_tool_end":
                    t_name, t_args, started = tool_starts.pop(run_id, (name, {}, time.perf_counter()))
                    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
                    out = event.get("data", {}).get("output", "")
                    preview = str(getattr(out, "content", out))[:200]
                    if t_name == "query_sql" and isinstance(t_args.get("sql"), str):
                        executed_sql.add(_norm_sql(t_args["sql"]))
                    yield {
                        "type": "tool_end",
                        "tool": t_name,
                        "args": t_args,
                        "elapsed_ms": elapsed_ms,
                        "preview": preview,
                    }

                elif kind == "on_chat_model_end":
                    msg = event.get("data", {}).get("output")
                    _add_message_usage(usage, msg)
                    last_model_text = _message_text(msg) or last_model_text

                elif kind == "on_chain_end" and name == "LangGraph":
                    out = event.get("data", {}).get("output", {})
                    if isinstance(out, dict):
                        msgs = out.get("messages", [])
                        if isinstance(msgs, list):
                            final_messages = msgs
                        if "structured_response" in out:
                            structured_response = out["structured_response"]

            fallback_text = ""
            if final_messages:
                last = final_messages[-1]
                fallback_text = _message_text(last)
            card = _drop_unexecuted_sql(_coerce_card(structured_response, fallback_text=fallback_text), executed_sql)
            _EXECUTED_SQL[tid] = executed_sql

            answer_yielded = True
            yield {"type": "answer", "card": card.model_dump(), "thread_id": tid}
            yield _usage_event(usage)
            yield {"type": "done", "thread_id": tid}

    except (asyncio.CancelledError, GeneratorExit):
        if not answer_yielded:
            _restore_thread(tid, snapshot)
        raise
    except GraphRecursionError:
        _restore_thread(tid, snapshot)
        card = _recursion_limit_card()
        yield {"type": "answer", "card": card.model_dump(), "thread_id": tid}
        yield _usage_event(usage)  # the steps already taken were billed
        yield {"type": "done", "thread_id": tid}
    except Exception as exc:
        _restore_thread(tid, snapshot)
        yield _usage_event(usage)  # tokens spent before the failure were billed
        if "Failed to parse structured output" in str(exc):
            # Provider refusals/content filters return plain text instead of the card; surface it as a decline.
            card = _unparsed_output_card(last_model_text, str(exc))
            yield {"type": "answer", "card": card.model_dump(), "thread_id": tid}
        else:
            yield {"type": "error", "message": str(exc)}
        yield {"type": "done", "thread_id": tid}


async def ask_once(
    question: str,
    thread_id: str | None = None,
    model_name: str | None = None,
    reasoning_effort: str | None = None,
) -> RunResult:
    """Run one question and return the structured RunResult."""
    return await _ask_once_attempt(question, thread_id, model_name, reasoning_effort)


async def _ask_once_attempt(
    question: str,
    thread_id: str | None,
    model_name: str | None,
    reasoning_effort: str | None,
) -> RunResult:
    """Run one question synchronously-from-caller and return the structured RunResult."""
    card: AnswerCard | None = None
    trace: list[ToolTraceItem] = []
    usage = TokenUsage()
    tid = thread_id or ""

    async for ev in ask_stream(
        question,
        thread_id=thread_id,
        model_name=model_name,
        reasoning_effort=reasoning_effort,
    ):
        etype = ev.get("type")
        if etype == "tool_end":
            trace.append(
                ToolTraceItem(
                    tool=ev["tool"],
                    args=ev.get("args", {}),
                    elapsed_ms=ev.get("elapsed_ms", 0.0),
                    preview=ev.get("preview", ""),
                )
            )
        elif etype == "answer":
            card = AnswerCard.model_validate(ev["card"])
            tid = ev.get("thread_id", tid)
        elif etype == "usage":
            usage = TokenUsage(
                input_tokens=ev.get("input_tokens", 0),
                output_tokens=ev.get("output_tokens", 0),
                total_tokens=ev.get("total_tokens", 0),
                cache_read_tokens=ev.get("cache_read_tokens", 0),
                cache_creation_tokens=ev.get("cache_creation_tokens", 0),
            )
        elif etype == "error":
            raise RuntimeError(ev.get("message", "Unknown agent error"))

    if card is None:
        card = _coerce_card(None)
    return RunResult(card=card, tool_trace=trace, usage=usage, thread_id=tid)


async def generate_thread_title(
    question: str,
    headline: str,
    model_name: str | None = None,
) -> str | None:
    """Generate a concise 3-5 word title for a conversation after its first turn."""
    q = question.strip()[:240]
    h = headline.strip()[:240]
    if not q:
        return None
    resolved_model = model_name or get_model_name()
    prompt = (
        "Write a concise 3 to 5 word topic title for this chat. "
        "Sentence case, plain text only, no quotes, no trailing punctuation. "
        "If the message is just a greeting or small talk with no topic yet, reply with exactly: New chat\n"
        f"Message: {q}\n"
        f"Reply: {h}"
    )
    try:
        model = init_chat_model(resolved_model, max_tokens=24)
        res = await model.ainvoke(prompt)
        raw = getattr(res, "text", None)
        if not isinstance(raw, str) or not raw.strip():
            content = getattr(res, "content", "")
            raw = content if isinstance(content, str) else ""
        cleaned = " ".join(raw.strip().strip("\"'").split()).rstrip(".?!:")
        if not cleaned:
            return None
        if len(cleaned) > 52:
            cleaned = cleaned[:51].rsplit(" ", 1)[0].strip() or cleaned[:51]
            cleaned = f"{cleaned}…"
        return cleaned
    except Exception:
        return None
