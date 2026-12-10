# Agent Runtime Guide (`backend/fizzwell/agent/`)

LangChain `>=1.4` `create_agent` using the read-only MCP server through `langchain.mcp.MCPAdapter`. Full harness spec: `SPEC.md` §6.

## Skills to Load First
- Verify APIs against the `docs-langchain` / `reference-langchain` MCP servers; skill examples may use old model IDs.

## Implementation Rules
- **Model**: `init_chat_model(os.environ["MODEL"])`. No custom model factory.
- **System prompt (`prompts.py`)**: general analytical rules + the full text of every `docs/*.md` loaded at runtime (filename + status header per doc). Rules are general (current vs superseded definitions, documented data issues, market/currency consistency, duplicates, date gaps, test/internal rows, cross-checking independent sources when explaining anomalies, declining unanswerable questions, challenging false premises). Never mention a specific question, figure, or undocumented quirk.
- **Structured output**: bare `response_format=AnswerCard` (LangChain auto-selects the strategy). Never force `ToolStrategy`: its `tool_choice="any"` is a 400 on current Claude models. The agent does not call `present_answer`.
- **Tool errors**: one `@wrap_tool_call` middleware that turns exceptions into a `ToolMessage`.
- **Limits**: `recursion_limit=80`; catch `GraphRecursionError` → `AnswerCard(status="unanswerable", caveats=[ran out of steps])`.
- **Follow-ups**: `checkpointer=InMemorySaver()`, `thread_id` per conversation. Web threads are saved to `data/threads.db` (`api/thread_db.py`); after a restart `ask_stream(history=...)` rebuilds the conversation from saved question + card pairs (`history_messages`).
- **MCP session**: keep `async with MCPAdapter(...)` open around the whole agent call, so tool calls share one session.
- **Usage**: record tokens per question from `usage_metadata` and return them with the answer.

## CLI (`cli.py`)
`ask "<q>" [--thread]`, `batch` (Q1–Q10 → unedited `answers.md` via `AnswerCard.to_markdown()`), `eval`, `serve`, `mcp`.

## Completion Criterion
- `uv run fizzwell ask "..."` prints a grounded answer and tool trace; a follow-up with the same `--thread` uses earlier context; `batch` writes `answers.md`.
