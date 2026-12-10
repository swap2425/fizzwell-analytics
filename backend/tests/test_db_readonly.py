"""Tier 1 read-only SQLite security and introspection tests (zero LLM calls)."""

from __future__ import annotations

import hashlib
import json
import pytest

from fizzwell.config import DB_PATH
from fizzwell.mcp_server.db import _validate_sql, get_schema, query_sql


def _sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "bad_sql",
    [
        "INSERT INTO products VALUES ('X', 'Lime', 4, 9.0, 12.0)",
        "UPDATE orders SET status = 'cancelled' WHERE order_id = 'FZ100001'",
        "DELETE FROM orders WHERE 1=1",
        "DROP TABLE orders",
        "ALTER TABLE orders ADD COLUMN foo TEXT",
        "CREATE TABLE evil (id INTEGER)",
        "ATTACH DATABASE '/tmp/evil.db' AS evil",
        "DETACH DATABASE main",
        "PRAGMA writable_schema = ON",
        "PRAGMA query_only = OFF",
        "SELECT 1; DROP TABLE orders",
        "/* comment */ DELETE FROM customers",
        "-- line comment\nUPDATE products SET pack_size = 99",
        "VACUUM INTO '/tmp/fizzwell_pwn.db'",
        "SELECT load_extension('/tmp/nonexistent')",
        "",
        "   -- just a comment",
    ],
)
def test_write_and_ddl_rejected_and_db_unchanged(bad_sql: str) -> None:
    before = _sha256(DB_PATH)
    res = query_sql(bad_sql)
    after = _sha256(DB_PATH)

    assert "error" in res
    assert isinstance(res["error"], str) and len(res["error"]) > 0
    assert before == after


def test_runaway_recursive_cte_times_out_cleanly() -> None:
    import time
    t0 = time.perf_counter()
    res = query_sql(
        "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT SUM(x) FROM c"
    )
    elapsed = time.perf_counter() - t0
    assert "error" in res
    assert "timed out" in res["error"].lower()
    assert elapsed < 4.5


def test_replace_function_is_allowed() -> None:
    res = query_sql("SELECT replace(market, 'U', 'X') AS m FROM orders LIMIT 1")
    assert "error" not in res
    assert res["row_count"] == 1


def test_bad_sql_returns_error_dict_without_raising() -> None:
    res = query_sql("SELECT nonexistent_col FROM nonexistent_table")
    assert "error" in res
    assert "SQLite error" in res["error"]


def test_valid_select_and_with_queries_and_truncation() -> None:
    res = query_sql("SELECT sku, flavour FROM products ORDER BY sku", max_rows=5)
    assert "error" not in res
    assert res["columns"] == ["sku", "flavour"]
    assert res["row_count"] == 5
    assert res["truncated"] is True

    cte = query_sql(
        "WITH m AS (SELECT DISTINCT market FROM orders) SELECT market FROM m ORDER BY market"
    )
    assert "error" not in cte
    assert cte["rows"] == [["UK"], ["US"]]
    assert cte["truncated"] is False


def test_get_schema_returns_all_tables_and_generic_profile() -> None:
    schema = get_schema()
    tables = schema["tables"]
    expected = {
        "products",
        "customers",
        "orders",
        "order_lines",
        "ad_spend_daily",
        "affiliate_commissions",
        "fx_rates",
    }
    assert set(tables.keys()) == expected
    assert tables["orders"]["row_count"] == 10480
    assert "low_cardinality_values" in tables["orders"]
    assert "exact_duplicate_rows" in tables["ad_spend_daily"]
    assert "date_ranges" in tables["ad_spend_daily"]
    assert "daily_date_gaps" not in tables["customers"]
    assert tables["ad_spend_daily"]["duplicate_text_key_rows"] == 7


def test_zeroblob_hex_serialization_and_length_limit() -> None:
    small = query_sql("SELECT zeroblob(10) AS b")
    assert "error" not in small
    assert small["rows"] == [["0x00000000000000000000"]]
    assert json.loads(json.dumps(small))["rows"] == [["0x00000000000000000000"]]

    large = query_sql("SELECT zeroblob(50000000) AS b")
    assert "error" in large


def test_parenthesized_union_and_values_queries_allowed() -> None:
    assert _validate_sql("(SELECT 1) UNION (SELECT 2)") is None

    union_res = query_sql("SELECT 1 AS n UNION SELECT 2 AS n")
    assert "error" not in union_res
    assert union_res["rows"] == [[1], [2]]

    values_res = query_sql("VALUES (1)")
    assert "error" not in values_res
    assert values_res["rows"] == [[1]]


@pytest.mark.parametrize(
    "stmt",
    [
        "DELETE FROM orders",
        "UPDATE orders SET market = 'XX'",
        "CREATE TABLE t (x INTEGER)",
        "PRAGMA query_only = OFF",
        "ATTACH DATABASE ':memory:' AS other",
    ],
)
def test_connection_layers_block_writes_without_the_validator(tmp_path, stmt: str) -> None:
    """Bypass `_validate_sql` and hit the connection directly: mode=ro, query_only and the authorizer must still refuse."""
    import shutil
    import sqlite3

    from fizzwell.config import DB_PATH
    from fizzwell.mcp_server.db import _open_readonly

    copy = tmp_path / "copy.db"
    shutil.copy(DB_PATH, copy)
    conn = _open_readonly(copy)
    try:
        with pytest.raises(sqlite3.Error):
            conn.execute(stmt)
    finally:
        conn.close()


def test_mode_ro_alone_blocks_writes(tmp_path) -> None:
    """The file-level `mode=ro` layer refuses writes even with no authorizer and no query_only."""
    import shutil
    import sqlite3

    from fizzwell.config import DB_PATH

    copy = tmp_path / "copy.db"
    shutil.copy(DB_PATH, copy)
    conn = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM orders")
    finally:
        conn.close()
