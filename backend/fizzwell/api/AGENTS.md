# Web API & Page Guide (`backend/fizzwell/api/`)

FastAPI server for `uv run fizzwell serve`, plus the only UI: `static/index.html` (HTML + CSS + vanilla JS, no build step).

## Skills & Rules
- `.claude/rules/frontend-craft.md`.

## Endpoints
- `GET /api/health` — status, active `MODEL`.
- `GET /api/questions` — Q1–Q10 presets from `config.BRIEF_QUESTIONS`.
- `POST /api/ask` `{question, thread_id?}` — SSE: `tool_start`, `tool_end`, `answer` (AnswerCard JSON), `usage`, `error`, `done`.
- `GET /` — `static/index.html`.

## Page
- Question box (Enter / Cmd+Enter), Q1–Q10 preset list, "New conversation" button (resets `thread_id`).
- Live tool-call trace (tool name, short args, duration) while the agent runs.
- Answer card: status, headline, summary, period/market, metrics, optional table, caveats, collapsible working/SQL/doc citations.

## Port
- Default `8420`; `--port` / `PORT` override; if busy, try the next free port and print the URL.

## Completion Criterion
- `uv run fizzwell serve` starts with one command, `/api/health` returns 200, and a question streams a trace then an answer card.
