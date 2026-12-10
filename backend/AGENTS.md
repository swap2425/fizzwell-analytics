# Backend Guide (`backend/`)

Python 3.11+ package managed with `uv` (`pyproject.toml` at repo root).

## Skills to Load First
- Check current LangChain APIs with the `docs-langchain` MCP server before writing agent code.

## Conventions
- Small, shallow, typed functions. Pydantic v2 schemas in `backend/fizzwell/models.py`.
- `fizzwell` CLI script in `pyproject.toml`: `serve`, `ask`, `batch`, `eval`, `mcp`.
- Load `.env` at startup (`python-dotenv`); never commit `.env`.
- Never hard-code answers or specific database anomalies.

## Module Guides
- MCP server & read-only SQLite: `backend/fizzwell/mcp_server/AGENTS.md`
- Agent & CLI: `backend/fizzwell/agent/AGENTS.md`
- FastAPI + web page: `backend/fizzwell/api/AGENTS.md`

## Completion Criterion
- `uv run pytest` passes with no API key set, and all modules import cleanly.
