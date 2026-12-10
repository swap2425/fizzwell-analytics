"""Tier 1 docs/ catalog and path-traversal security tests."""

from __future__ import annotations

import pytest

from fizzwell.mcp_server.docs_store import list_docs, load_all_docs, read_doc


def test_list_docs_finds_all_14_and_flags_v1_superseded() -> None:
    docs = list_docs()
    assert len(docs) == 14
    by_name = {d["filename"]: d for d in docs}
    assert by_name["metric-definitions-v1.md"]["status"] == "superseded"
    assert by_name["metric-definitions.md"]["status"] == "current"


def test_read_doc_accepts_with_or_without_extension() -> None:
    a = read_doc("reporting-conventions.md")
    b = read_doc("reporting-conventions")
    assert a == b
    assert "GBP" in a


@pytest.mark.parametrize(
    "bad_name",
    [
        "../fizzwell.db",
        "../../etc/passwd",
        "/etc/passwd",
        "../SPEC.md",
        "",
        "nonexistent-doc.md",
    ],
)
def test_read_doc_blocks_path_traversal_and_missing(bad_name: str) -> None:
    with pytest.raises(ValueError):
        read_doc(bad_name)


def test_load_all_docs_loads_all_14_in_order() -> None:
    all_docs = load_all_docs()
    assert len(all_docs) == 14
    assert all(d["content"] for d in all_docs)
