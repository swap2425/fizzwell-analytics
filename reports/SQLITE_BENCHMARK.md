# Why SQLite (and No Secondary Indexes) for Fizzwell

**Summary:** `fizzwell.db` is **1.93 MB** (1,929,216 bytes; 31,704 rows across 7 tables). Across 70 read-only query executions through `backend/fizzwell/mcp_server/db.py` (`query_sql`, 10 runs each across 7 representative analytical queries), average execution time is **4.78 ms** (range **0.18 ms – 7.71 ms**). Migrating to PostgreSQL or modifying the database to add secondary indexes is unnecessary at this scale.

## Measured Query Benchmark (`query_sql`, 10 runs each = 70 executions)

Reproduce with `uv run python -m scripts.sqlite_benchmark` (representative queries of the same shapes; absolute timings vary by machine, and the table below was not re-measured with that script).

Timings include opening the read-only SQLite connection, applying `PRAGMA` / `setlimit` / authorizer guards, running the SQL, and serializing JSON rows:

| Query | Mean | Median | Min | Max |
|---|---:|---:|---:|---:|
| FX rates lookup (`fx_rates`) | **0.18 ms** | 0.08 ms | 0.07 ms | 1.01 ms |
| Q2: UK Sep CAC (deduped `ad_spend_daily` + new customers) | **2.96 ms** | 2.75 ms | 2.63 ms | 3.94 ms |
| Top SKU in US Sep (4-table join: `order_lines`, `orders`, `customers`, `products`) | **3.17 ms** | 3.05 ms | 2.87 ms | 4.09 ms |
| Q1: Sep new customers by market (`orders` JOIN `customers`) | **5.51 ms** | 4.47 ms | 3.94 ms | 14.39 ms |
| UK Jul 60-day LTV sub vs one-off (`ROW_NUMBER()` window + join) | **6.74 ms** | 6.51 ms | 6.23 ms | 8.16 ms |
| Full `order_lines` vs `orders.gross_amount` reconciliation (all 10,480 orders) | **7.22 ms** | 7.10 ms | 6.61 ms | 8.61 ms |
| Q7: Jul cohort 60-day repeat rate by market (CTE + self-join on `orders`) | **7.71 ms** | 7.80 ms | 7.17 ms | 8.44 ms |
| **Overall average (70 runs)** | **4.78 ms** | — | — | — |

## Architectural Reasons

1. **SQL is ~0.1% of turn latency:** A 2–3 query analytical turn spends ~15 ms in SQLite inside a 5–15 s LLM call. Indexing or switching to PostgreSQL would save ~10 ms — imperceptible to users.
2. **Entire DB fits in OS page cache:** At 1.93 MB (`order_lines`: 12,597 rows; `orders`: 10,480; `customers`: 7,320; `ad_spend_daily`: 1,286), SQLite in-memory page scans are faster than a network round-trip to a remote database server.
3. **Immutability & one-command local run:** `fizzwell.db` is treated as strictly immutable (SHA-256 verified before and after every eval run), so altering it to add secondary indexes would violate that guarantee — and requiring PostgreSQL or Docker would break the one-command local startup (`uv run fizzwell serve`).
4. **Clean production migration seam:** All DB access is isolated behind `backend/fizzwell/mcp_server/db.py` (`get_schema()` + `query_sql()`). Moving to production (tens of millions of rows or multi-writer ingestion) is a single-module swap to a read-only PostgreSQL or warehouse replica (`SELECT`-only role, `default_transaction_read_only = on`, `statement_timeout`, and composite indexes on `(market, order_ts)`, `(customer_id, order_ts)`, and `(date, market, platform)`) with zero changes to the MCP contract, agent, prompts, or UI.
