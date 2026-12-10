# Fizzwell Analytics & Safety Rules

- **Read-only data**: Treat `fizzwell.db` and `docs/` as immutable. Enforce SQLite `mode=ro`, `PRAGMA query_only = ON`, a SQLite authorizer callback permitting only read opcodes, and `SELECT`/`WITH`/`EXPLAIN` query validation.
- **No hard-coding or leakage**: Never hard-code answers, expected numbers, or specific undocumented database anomalies in code, prompts, or rules. Build general analytical hygiene: read relevant `docs/` first, prefer current definitions over superseded ones, verify currency/market consistency, check date continuity and duplicate keys, and cross-check platform metrics against store orders when investigating anomalies.
- **Required answer structure**: Every answer must state the number(s), period, market, working/SQL logic, doc note(s) relied on, and any data caveats. Explicitly decline unanswerable questions and challenge false or misleading premises.
- **Live-call maintainability**: Keep functions small, shallow, and well-typed so any single behavior can be explained and modified live in a 30-minute walkthrough.
