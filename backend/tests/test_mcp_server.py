"""Tier 1 MCP server tool contract tests (no LLM calls)."""

from __future__ import annotations

import json

from fizzwell.mcp_server.server import get_schema, list_docs, present_answer, query_sql, read_doc
from fizzwell.models import AnswerCard, Caveat, DocCitation, MetricItem


def test_mcp_tool_functions_work_directly() -> None:
    docs = list_docs()
    assert len(docs) == 14
    assert "GBP" in read_doc("reporting-conventions")

    schema = get_schema()
    assert "orders" in schema["tables"]

    res = query_sql("SELECT COUNT(*) AS cnt FROM products")
    assert res["rows"] == [[12]]

    err = query_sql("DROP TABLE products")
    assert "error" in err


def test_present_answer_renders_markdown() -> None:
    card = AnswerCard(
        status="answered",
        headline="12 products in catalog",
        summary="Fizzwell sells 12 SKUs across 4 flavours and 3 pack sizes.",
        period="Q3 2026",
        market="UK & US",
        metrics=[MetricItem(label="SKU count", value="12")],
        working="Counted rows in products.",
        doc_citations=[DocCitation(file="product-range.md", reason="Product catalogue context")],
        caveats=[Caveat(severity="info", text="No caveats.")],
        table=[["Flavour", "Packs"], ["Yuzu Lime", "3"]],
    )
    md = present_answer(card)
    assert "### 12 products in catalog" in md
    assert "**Period:** Q3 2026 | **Market:** UK & US" in md
    assert "`product-range.md`" in md
    assert "| Flavour | Packs |" in md


def test_answer_card_to_markdown_normalizes_uneven_table_rows() -> None:
    card = AnswerCard(
        status="answered",
        headline="Uneven table test",
        summary="Checks row padding and trimming.",
        period="Q3 2026",
        market="UK",
        working="Constructed test table.",
        table=[
            ["A", "B", "C"],
            ["only_one"],
            ["one", "two", "three", "four", "five"],
        ],
    )
    md = card.to_markdown()
    assert "| A | B | C |" in md
    assert "| only_one |  |  |" in md
    assert "| one | two | three |" in md
    assert "four" not in md


async def test_concurrent_mcp_adapter_sessions() -> None:
    import asyncio
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from langchain.mcp import MCPAdapter

    from fizzwell.mcp_server.server import mcp

    async def _one(i: int) -> dict:
        async with MCPAdapter(mcp) as adapter:
            tools = await adapter.list_tools()
            q_tool = next(t for t in tools if t.name == "query_sql")
            out = await q_tool.ainvoke({"sql": f"SELECT {i} AS n, COUNT(*) AS cnt FROM products"})
            return json.loads(out[0]["text"])

    results = await asyncio.gather(*(_one(i) for i in range(7)))
    # each session must get its own result back, with no errors or cross-talk
    assert [r["rows"][0][0] for r in results] == list(range(7))
    assert len({r["rows"][0][1] for r in results}) == 1 and results[0]["rows"][0][1] > 0
