"""Safe, read-only access to the Fizzwell docs/ Markdown notes."""

from __future__ import annotations

from pathlib import Path
from fizzwell.config import DOCS_DIR


def _detect_status(lines: list[str]) -> str:
    """Detect doc status from its own title or opening lines (never hard-coded)."""
    head_text = "\n".join(lines[:4]).lower()
    if "superseded" in head_text:
        return "superseded"
    return "current"


def _extract_title_and_summary(text: str, fallback_name: str) -> tuple[str, str, str]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    title = fallback_name
    summary = ""
    for ln in lines:
        if ln.startswith("# "):
            title = ln[2:].strip()
            break
    for ln in lines:
        if not ln.startswith("#"):
            summary = ln
            break
    status = _detect_status(lines)
    return title, status, summary


def list_docs(docs_dir: Path = DOCS_DIR) -> list[dict[str, str]]:
    """Return metadata for all Markdown notes in docs/."""
    root = docs_dir.resolve()
    items: list[dict[str, str]] = []
    for path in sorted(root.glob("*.md")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        title, status, summary = _extract_title_and_summary(text, path.name)
        items.append(
            {
                "filename": path.name,
                "title": title,
                "status": status,
                "summary": summary,
            }
        )
    return items


def read_doc(name: str, docs_dir: Path = DOCS_DIR) -> str:
    """Read a Markdown note from docs/ with strict path-traversal protection."""
    clean = name.strip()
    if not clean:
        raise ValueError("Document name cannot be empty.")
    if not clean.endswith(".md"):
        clean = f"{clean}.md"

    root = docs_dir.resolve()
    candidate = (root / clean).resolve()

    if candidate.parent != root or not candidate.is_file():
        raise ValueError(f"Document not found or outside docs/: {name}")

    return candidate.read_text(encoding="utf-8")


def load_all_docs(docs_dir: Path = DOCS_DIR) -> list[dict[str, str]]:
    """Return all docs with full content and status for system prompt injection."""
    root = docs_dir.resolve()
    docs: list[dict[str, str]] = []
    for item in list_docs(root):
        content = (root / item["filename"]).read_text(encoding="utf-8").strip()
        docs.append({**item, "content": content})
    return docs
