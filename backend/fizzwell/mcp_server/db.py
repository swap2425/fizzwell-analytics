"""4-layer read-only SQLite access and generic schema/hygiene introspection."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fizzwell.config import DB_PATH

MAX_ROWS_CEILING = 1000
MAX_CELL_BYTES = 2048
MAX_RESULT_BYTES = 100_000
DEFAULT_QUERY_TIMEOUT_S = 3.0
_ALLOWED_LEADING = ("SELECT", "WITH", "EXPLAIN", "VALUES")
_READ_ONLY_PRAGMAS = {"table_info", "table_xinfo", "table_list", "index_list", "foreign_key_list"}
_ALLOWED_AUTH_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_AUTH_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)


def _authorizer(action: int, arg1: str | None, arg2: str | None, db_name: str | None, trigger: str | None) -> int:
    if action == sqlite3.SQLITE_FUNCTION:
        fn_name = (arg2 or arg1 or "").lower()
        if fn_name == "load_extension":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    if action in _ALLOWED_AUTH_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and arg1 and arg1.lower() in _READ_ONLY_PRAGMAS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _open_readonly(db_path: Path, timeout_s: float | None = None) -> sqlite3.Connection:
    resolved = db_path.resolve()
    conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON;")
    conn.execute("PRAGMA trusted_schema = OFF;")
    if hasattr(sqlite3, "SQLITE_DBCONFIG_DEFENSIVE"):
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
    conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
    conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 50_000)
    conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 200)
    conn.setlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 20)
    if timeout_s is not None:
        deadline = time.perf_counter() + timeout_s
        conn.set_progress_handler(lambda: 1 if time.perf_counter() > deadline else 0, 10_000)
    conn.set_authorizer(_authorizer)
    return conn


# One left-to-right scan so a comment marker inside a string (or vice versa) can't hide a statement.
_SQL_TOKEN_RE = re.compile(
    r"(?P<str>'(?:''|[^'])*')|(?P<ident>\"(?:\"\"|[^\"])*\")|(?P<line>--[^\n]*)|(?P<block>/\*.*?(?:\*/|\Z))",
    re.DOTALL,
)


def _blank_token(m: re.Match[str]) -> str:
    return {"str": "''", "ident": '""'}.get(m.lastgroup or "", " ")


def _strip_comments_and_strings(sql: str) -> str:
    """Remove SQL comments and quoted literals for statement-shape validation."""
    return _SQL_TOKEN_RE.sub(_blank_token, sql).strip()


def _validate_sql(sql: str) -> str | None:
    """Return an error string if SQL is not a single read-only query, else None."""
    if not sql or not sql.strip():
        return "SQL query is empty."

    cleaned = _strip_comments_and_strings(sql)
    if not cleaned:
        return "SQL query contains only comments."

    # Allow at most one trailing semicolon
    without_trailing = cleaned[:-1].strip() if cleaned.endswith(";") else cleaned
    if ";" in without_trailing:
        return "Only a single SQL statement is allowed."

    stripped = without_trailing.lstrip("(").strip()
    if not stripped:
        return f"Only {', '.join(_ALLOWED_LEADING)} statements are allowed."
    first_word = re.split(r"[\s(]+", stripped, maxsplit=1)[0].upper()
    if first_word not in _ALLOWED_LEADING:
        return f"Only {', '.join(_ALLOWED_LEADING)} statements are allowed (got {first_word})."

    return None


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _json_safe_cell(val: Any) -> Any:
    if isinstance(val, (bytes, bytearray, memoryview)):
        h = bytes(val).hex()
        if len(h) > 256:
            h = h[:256] + "..."
        return "0x" + h
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return str(val)
    if isinstance(val, str):
        encoded = val.encode("utf-8")
        if len(encoded) > MAX_CELL_BYTES:
            suffix = "... [truncated]"
            budget = max(0, MAX_CELL_BYTES - len(suffix.encode("utf-8")))
            return encoded[:budget].decode("utf-8", errors="ignore") + suffix
    return val


def _parse_max_rows(max_rows: Any) -> int | None:
    if isinstance(max_rows, bool):
        return None
    if isinstance(max_rows, int):
        return max(1, min(max_rows, MAX_ROWS_CEILING))
    if isinstance(max_rows, str):
        try:
            return max(1, min(int(max_rows), MAX_ROWS_CEILING))
        except ValueError:
            return None
    return None


def _collect_rows(cur: sqlite3.Cursor, limit: int, columns: list[str]) -> tuple[list[list[Any]], bool, bool]:
    """Stream rows, stopping at the row limit or byte cap; returns (rows, row_limit_hit, size_hit)."""
    rows: list[list[Any]] = []
    total = len(json.dumps({"columns": columns, "rows": []}, allow_nan=False).encode("utf-8"))
    for raw_row in cur:
        if len(rows) >= limit:
            return rows, True, False
        safe_row = [_json_safe_cell(c) for c in raw_row]
        total += len(json.dumps(safe_row, allow_nan=False).encode("utf-8")) + (2 if rows else 0)
        if total > MAX_RESULT_BYTES:
            return rows, False, True  # the over-cap row is dropped, even if it is the first
        rows.append(safe_row)
    return rows, False, False


def query_sql(
    sql: str, max_rows: int = 200, db_path: Path = DB_PATH, timeout_s: float = DEFAULT_QUERY_TIMEOUT_S
) -> dict[str, Any]:
    """Execute a read-only SQLite query; return {"error": ...} on any failure."""
    validation_err = _validate_sql(sql)
    if validation_err:
        return {"error": validation_err}

    limit = _parse_max_rows(max_rows)
    if limit is None:
        return {"error": f"Invalid max_rows: {max_rows!r}"}

    started = time.perf_counter()
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_readonly(db_path, timeout_s=timeout_s)
        cur = conn.cursor()
        cur.execute(sql.strip().rstrip(";"))
        columns = [desc[0] for desc in (cur.description or [])]
        rows, row_limit_truncated, size_truncated = _collect_rows(cur, limit, columns)

        truncated = row_limit_truncated or size_truncated
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        result: dict[str, Any] = {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
            "elapsed_ms": elapsed_ms,
        }
        if size_truncated:
            result["truncated_reason"] = "size_limit"
        return result
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc).lower():
            return {"error": f"Query timed out after {timeout_s:.1f}s."}
        return {"error": f"SQLite error: {exc}"}
    except sqlite3.Error as exc:
        return {"error": f"SQLite error: {exc}"}
    except Exception as exc:
        return {"error": f"Query error: {exc}"}
    finally:
        if conn is not None:
            conn.close()


def _find_daily_gaps(min_s: str, max_s: str, distinct_dates: list[str]) -> list[str]:
    """Detect missing calendar days if values look like YYYY-MM-DD."""
    iso_day = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    if not (iso_day.match(min_s) and iso_day.match(max_s)):
        return []
    start = date.fromisoformat(min_s)
    end = date.fromisoformat(max_s)
    span = (end - start).days
    if span < 1 or span > 3660:
        return []
    present = {d[:10] for d in distinct_dates if iso_day.match(d[:10])}
    missing: list[str] = []
    cur = start
    while cur <= end:
        iso = cur.isoformat()
        if iso not in present:
            missing.append(iso)
        cur += timedelta(days=1)
    return missing


def get_schema(db_path: Path = DB_PATH) -> dict[str, Any]:
    """Return generic DDL, row counts, date ranges, distinct values, and hygiene profile."""
    conn = _open_readonly(db_path)
    try:
        cur = conn.cursor()
        tables = cur.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;"
        ).fetchall()

        result: dict[str, Any] = {}
        for table_name, ddl in tables:
            qt = _quote_ident(table_name)
            row_count = cur.execute(f"SELECT COUNT(*) FROM {qt}").fetchone()[0]
            col_rows = cur.execute(f"PRAGMA table_info({qt})").fetchall()
            col_names = [c[1] for c in col_rows]
            col_types = {c[1]: (c[2] or "").upper() for c in col_rows}

            null_counts: dict[str, int] = {}
            distinct_values: dict[str, list[dict[str, Any]]] = {}
            date_ranges: dict[str, dict[str, str]] = {}
            date_gaps: dict[str, list[str]] = {}

            for col in col_names:
                qc = _quote_ident(col)
                nulls = cur.execute(f"SELECT COUNT(*) FROM {qt} WHERE {qc} IS NULL").fetchone()[0]
                if nulls > 0:
                    null_counts[col] = nulls

                distinct_cnt = cur.execute(f"SELECT COUNT(DISTINCT {qc}) FROM {qt} WHERE {qc} IS NOT NULL").fetchone()[0]
                is_date_col = any(tok in col.lower() for tok in ("date", "_ts", "_at", "month"))

                if is_date_col and distinct_cnt > 0:
                    mn, mx = cur.execute(f"SELECT MIN({qc}), MAX({qc}) FROM {qt} WHERE {qc} IS NOT NULL").fetchone()
                    if mn is not None and mx is not None:
                        date_ranges[col] = {"min": str(mn), "max": str(mx)}
                        col_lower = col.lower()
                        if (
                            (col_lower == "date" or col_lower.endswith("_date"))
                            and isinstance(mn, str)
                            and re.match(r"^\d{4}-\d{2}-\d{2}$", mn)
                        ):
                            days = [r[0] for r in cur.execute(f"SELECT DISTINCT {qc} FROM {qt} WHERE {qc} IS NOT NULL").fetchall()]
                            gaps = _find_daily_gaps(str(mn), str(mx), [str(d) for d in days])
                            if gaps:
                                date_gaps[col] = gaps

                if 1 <= distinct_cnt <= 20 and (col_types[col] in ("TEXT", "INTEGER", "") or is_date_col):
                    # Skip pure date columns with many values; keep flags/categories/small enums
                    if not (is_date_col and distinct_cnt > 12):
                        grouped = cur.execute(
                            f"SELECT {qc}, COUNT(*) FROM {qt} WHERE {qc} IS NOT NULL GROUP BY {qc} ORDER BY COUNT(*) DESC, {qc} ASC"
                        ).fetchall()
                        distinct_values[col] = [{"value": val, "count": cnt} for val, cnt in grouped]

            # Exact duplicate rows across all columns
            all_cols = ", ".join(_quote_ident(c) for c in col_names)
            dup_extra = cur.execute(
                f"SELECT COALESCE(SUM(cnt - 1), 0) FROM (SELECT COUNT(*) AS cnt FROM {qt} GROUP BY {all_cols} HAVING cnt > 1)"
            ).fetchone()[0]

            table_info: dict[str, Any] = {
                "ddl": ddl,
                "row_count": row_count,
                "low_cardinality_values": distinct_values,
                "exact_duplicate_rows": dup_extra,
            }
            if all(c[5] == 0 for c in col_rows):
                text_cols = [c[1] for c in col_rows if col_types[c[1]] == "TEXT"]
                if text_cols:
                    q_text_cols = ", ".join(_quote_ident(c) for c in text_cols)
                    dup_text_keys = cur.execute(
                        f"SELECT COALESCE(SUM(cnt - 1), 0) FROM (SELECT COUNT(*) AS cnt FROM {qt} GROUP BY {q_text_cols} HAVING cnt > 1)"
                    ).fetchone()[0]
                    table_info["duplicate_text_key_rows"] = dup_text_keys
            if date_ranges:
                table_info["date_ranges"] = date_ranges
            if null_counts:
                table_info["null_counts"] = null_counts
            if date_gaps:
                table_info["daily_date_gaps"] = date_gaps

            result[table_name] = table_info

        return {"tables": result}
    finally:
        conn.close()
