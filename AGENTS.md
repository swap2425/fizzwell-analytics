# Fizzwell Performance Assistant — Agent Guide

Plain-English analytics assistant for Fizzwell (`fizzwell.db` + `docs/`). Built for strict read-only safety, doc-grounded accuracy on unseen questions, and easy live modification.

## Hard Invariants
- **Read-only data**: `fizzwell.db` and `docs/` are immutable. All DB access goes through `backend/fizzwell/mcp_server/db.py` (4-layer read-only).
- **No hard-coding or anomaly leakage**: never put expected answers, numbers, or specific undocumented DB quirks in agent code or prompts. Teach general analytical checks instead.
- **Provider-agnostic**: model comes from the `MODEL` env var via `init_chat_model` (default `anthropic:claude-sonnet-5-5`; alternative `openai:gpt-6.1-terra`). Each provider has its own key and optional base URL in `.env`.
- **Small and explainable**: prefer fewer files and fewer layers. Every behaviour should be explainable and changeable live in minutes.
- **Contracts** (`AnswerCard`, MCP tools, CLI, API) live in `SPEC.md`. Read it before changing any interface.

## Context Pointers
- Architecture, contracts, folder tree → `SPEC.md`
- Python backend & `uv` → `backend/AGENTS.md`
- MCP server, read-only SQLite, docs tools → `backend/fizzwell/mcp_server/AGENTS.md`
- Agent, prompts, CLI → `backend/fizzwell/agent/AGENTS.md`
- FastAPI + static web page → `backend/fizzwell/api/AGENTS.md`
- Evals → `evals/AGENTS.md`

## Docs Lookup
- For LangChain / LangGraph API questions, query the `docs-langchain` and `reference-langchain` MCP servers rather than relying on memory. APIs changed in LangChain 1.4 (e.g. `langchain.mcp.MCPAdapter`).

## Local Rules & Skills
- Rules: `.claude/rules/` (`fizzwell-analytics.md`, `frontend-craft.md`).
