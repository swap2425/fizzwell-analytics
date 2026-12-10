"""Times representative analytical queries through query_sql (10 runs each). Run: `uv run python -m scripts.sqlite_benchmark`.
The SQL is representative of the queries named in reports/SQLITE_BENCHMARK.md, not a byte-for-byte copy of the original set."""

from __future__ import annotations

import statistics

from fizzwell.mcp_server.db import query_sql

RUNS = 10
QUERIES = {
    "fx_rates lookup": "SELECT month, usd_to_gbp FROM fx_rates ORDER BY month",
    "new customers by market (orders JOIN customers)": (
        "SELECT o.market, COUNT(DISTINCT o.customer_id) FROM orders o JOIN customers c USING(customer_id) "
        "WHERE c.is_internal = 0 AND substr(c.created_at,1,7) = '2026-09' GROUP BY o.market"
    ),
    "4-table join top SKU": (
        "SELECT p.sku, SUM(l.quantity) q FROM order_lines l JOIN orders o USING(order_id) "
        "JOIN customers c USING(customer_id) JOIN products p USING(sku) "
        "WHERE o.market = 'US' AND substr(o.order_ts,1,7) = '2026-09' GROUP BY p.sku ORDER BY q DESC LIMIT 1"
    ),
    "ad spend dedup + new customers": (
        "SELECT SUM(spend) FROM (SELECT DISTINCT date, market, platform, campaign_name, spend "
        "FROM ad_spend_daily WHERE market = 'UK' AND substr(date,1,7) = '2026-09')"
    ),
    "window ROW_NUMBER + join": (
        "SELECT COUNT(*) FROM (SELECT customer_id, ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_ts) rn "
        "FROM orders WHERE market = 'UK') WHERE rn = 1"
    ),
    "order_lines vs gross_amount reconciliation": (
        "SELECT COUNT(*) FROM orders o JOIN (SELECT order_id, SUM(quantity*unit_price) t FROM order_lines "
        "GROUP BY order_id) l USING(order_id) WHERE ABS(o.gross_amount - l.t) > 0.01"
    ),
    "cohort repeat rate (CTE + self-join)": (
        "WITH f AS (SELECT customer_id, MIN(order_ts) t0 FROM orders GROUP BY customer_id) "
        "SELECT o.market, COUNT(DISTINCT o.customer_id) FROM orders o JOIN f USING(customer_id) "
        "WHERE o.order_ts > f.t0 GROUP BY o.market"
    ),
}


def time_query(sql: str) -> list[float]:
    times = []
    for _ in range(RUNS):
        res = query_sql(sql)
        assert "error" not in res, res
        times.append(res["elapsed_ms"])
    return times


def main() -> None:
    print(f"{'query':<48} {'mean':>8} {'min':>8} {'max':>8}  (ms, {RUNS} runs)")
    for name, sql in QUERIES.items():
        t = time_query(sql)
        print(f"{name:<48} {statistics.mean(t):8.2f} {min(t):8.2f} {max(t):8.2f}")


if __name__ == "__main__":
    main()
