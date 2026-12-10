"""FastMCP server exposing read-only Fizzwell SQLite and docs/ tools."""

from __future__ import annotations

from typing import Any
from fastmcp import FastMCP

from fizzwell.mcp_server import db, docs_store
from fizzwell.models import AnswerCard

mcp = FastMCP("fizzwell")


@mcp.tool()
def list_docs() -> list[dict[str, str]]:
    """List all Markdown notes in docs/ with title, status (current or superseded), and summary."""
    return docs_store.list_docs()


@mcp.tool()
def read_doc(name: str) -> str:
    """Read the full Markdown content of a note in docs/ (e.g. 'metric-definitions.md')."""
    return docs_store.read_doc(name)


@mcp.tool()
def get_schema() -> dict[str, Any]:
    """Return SQLite table DDL, row counts, date ranges, distinct low-cardinality values, and hygiene checks."""
    return db.get_schema()


@mcp.tool()
def query_sql(sql: str, max_rows: int = 200) -> dict[str, Any]:
    """Execute a read-only SQLite query (SELECT / WITH / EXPLAIN). Returns {error} on failure."""
    return db.query_sql(sql=sql, max_rows=max_rows)


@mcp.tool()
def present_answer(card: AnswerCard) -> str:
    """Format a structured AnswerCard as Markdown for external MCP hosts."""
    return card.to_markdown()


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
