# MCP Server Guide (`backend/fizzwell/mcp_server/`)

`fastmcp` server exposing read-only SQLite and `docs/` tools. The same server instance is used in-process by the agent (`MCPAdapter`) and over stdio by external MCP hosts (`uv run fizzwell mcp`). Exact schemas: `SPEC.md` §5.

## Tools
1. `list_docs()` — `filename`, `title`, `status` (`current | superseded`, detected from the doc's own title/first line, not a hard-coded filename), `summary`.
2. `read_doc(name)` — full Markdown; reject anything resolving outside `docs/`.
3. `get_schema()` — per table: DDL, row count, date ranges, distinct values of low-cardinality text columns (detected generically), null counts, exact-duplicate row count, daily date gaps. Generic code only: no per-table or per-anomaly logic.
4. `query_sql(sql, max_rows=200)` — returns `{columns, rows, row_count, truncated, elapsed_ms}`; on any rejection or SQL error returns `{"error": "..."}` rather than raising.
5. `present_answer(card)` — for external MCP hosts; returns `card.to_markdown()`. (MCP App `_meta.ui.resourceUri` is stretch only.)

## 4-Layer Read-Only SQLite (`db.py`)
1. `file:<path>?mode=ro` with `uri=True`.
2. `PRAGMA query_only = ON`.
3. `conn.set_authorizer(...)` allowing only read actions.
4. Single-statement `SELECT` / `WITH` / `EXPLAIN` check; `max_rows` cap.

## Completion Criterion
- `uv run pytest backend/tests/` passes: `INSERT`/`UPDATE`/`DELETE`/`DROP`/`ALTER`/`ATTACH`/PRAGMA writes/stacked statements fail, path traversal fails, `metric-definitions-v1.md` is `superseded`, and bad SQL returns `{"error"}`.
