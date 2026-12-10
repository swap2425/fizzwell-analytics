"""SQL validator single-scan and streaming size-cap tests (zero LLM calls)."""

from __future__ import annotations

from fizzwell.mcp_server.db import MAX_RESULT_BYTES, _strip_comments_and_strings, _validate_sql, query_sql


def test_comment_marker_inside_string_cannot_hide_statement() -> None:
    assert _validate_sql("SELECT '/*'; DELETE FROM orders; SELECT '*/'") is not None
    assert _validate_sql("SELECT '--'; DROP TABLE orders; --'") is not None


def test_legit_comment_markers_in_strings_pass() -> None:
    assert _validate_sql("SELECT '--' AS a, '/*' AS b") is None
    assert _validate_sql("SELECT 1 /* note */ -- tail") is None
    assert query_sql("SELECT '--', '/*'")["rows"] == [["--", "/*"]]
    assert _strip_comments_and_strings('SELECT "a--b" /* x */') == 'SELECT ""  '.rstrip()


def test_first_wide_row_obeys_byte_cap() -> None:
    cols = ", ".join(f"printf('%.2000c', 'x') AS c{i}" for i in range(80))
    res = query_sql(f"SELECT {cols}")
    assert res["rows"] == [] and res["truncated"] is True and res["truncated_reason"] == "size_limit"


def test_size_cap_stops_midway_and_row_limit_shape() -> None:
    res = query_sql(
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 500) "
        "SELECT printf('%.2000c', 'x') AS c FROM n"
    )
    assert 0 < res["row_count"] < 500 and res["truncated_reason"] == "size_limit"
    assert len(str(res["rows"])) < MAX_RESULT_BYTES * 2
    small = query_sql("SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3", max_rows=2)
    assert small["row_count"] == 2 and small["truncated"] is True and "truncated_reason" not in small
