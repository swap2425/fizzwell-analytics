"""Canonical Pydantic schemas for Fizzwell structured answers."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


class MetricItem(BaseModel):
    label: str = Field(description="Metric name (e.g. 'UK New Customers').")
    value: str = Field(description="Formatted metric value with units (e.g. '£1,234', '42.1%').")
    note: str | None = Field(default=None, description="Optional short context or delta.")


class SqlQueryRef(BaseModel):
    purpose: str = Field(description="What this query computed or checked.")
    sql: str = Field(description="The exact SQLite query executed.")


class DocCitation(BaseModel):
    file: str = Field(description="Markdown filename in docs/, e.g. 'metric-definitions.md'.")
    reason: str = Field(description="Which definition, convention, or data issue it supplied.")


class Caveat(BaseModel):
    severity: Literal["info", "warning", "error"]
    text: str = Field(description="Plain-English data caveat or limitation.")


class ChartHint(BaseModel):
    type: Literal["line", "bar", "horizontal_bar", "pie"] = Field(
        description=(
            "Chart template matching the data shape: 'line' for time series, "
            "'bar' or 'horizontal_bar' for category comparisons, "
            "'pie' for positive parts-of-a-whole splits."
        )
    )
    metric_column: str = Field(
        description="Exact column header name from `table` to plot as the primary metric."
    )


def _md_summary(text: str) -> str:
    """Keep "- " points as a Markdown list, separated by blank lines from the lead and closing line."""
    out: list[str] = []
    prev_point = False
    for line in text.strip().splitlines():
        is_point = line.lstrip().startswith(("- ", "• ", "* "))
        if line.strip() and out and is_point != prev_point:
            out.append("")
        if line.strip():
            out.append(line.strip() if not is_point else "- " + line.lstrip()[2:].strip())
            prev_point = is_point
    return "\n".join(out)


def _md_cell(value: object) -> str:
    """Escape pipes and flatten newlines so a cell can't break the Markdown table."""
    return " ".join(str(value).split()).replace("|", "\\|")


class AnswerCard(BaseModel):
    status: Literal["answered", "premise_challenged", "unanswerable"]
    headline: str = Field(description="One-line direct answer.")
    summary: str = Field(description="Executive summary: one-sentence answer, then up to 5 short points each on its own line starting with \"- \", then any follow-up question alone on the last line.")
    period: str = Field(description="Calendar period covered; empty string when no reporting scope applies.")
    market: str = Field(description="Market(s) covered: UK, US, or UK & US; empty string when no reporting scope applies.")
    metrics: list[MetricItem] = Field(default_factory=list)
    working: str = Field(description="How the answer was worked out, in words.")
    sql_queries: list[SqlQueryRef] = Field(default_factory=list)
    doc_citations: list[DocCitation] = Field(default_factory=list)
    caveats: list[Caveat] = Field(default_factory=list)
    table: list[list[str]] | None = Field(
        default=None,
        description="Optional breakdown table where the first row is the column header.",
    )
    chart: ChartHint | None = Field(
        default=None,
        description=(
            "Optional chart hint rendered interactively by the web UI directly from `table`. "
            "Set when a visual clearly aids the answer or the user asks for a chart; leave null otherwise."
        ),
    )

    def to_markdown(self) -> str:
        """Render the AnswerCard as concise, readable Markdown."""
        lines: list[str] = [f"### {self.headline}"]
        meta = [f"**{k}:** {v.strip()}" for k, v in (("Period", self.period), ("Market", self.market)) if v.strip()]
        if self.status != "answered":
            meta.append(f"**Status:** {self.status.replace('_', ' ')}")
        if meta:
            lines.append(" | ".join(meta))
        lines.append("")
        lines.append(_md_summary(self.summary))

        if self.metrics:
            lines.append("")
            lines.append("**Key metrics:**")
            for m in self.metrics:
                suffix = f" ({m.note})" if m.note else ""
                lines.append(f"- **{m.label}:** {m.value}{suffix}")

        if self.table and len(self.table) >= 2:
            lines.append("")
            header = self.table[0]
            width = len(header)
            lines.append("| " + " | ".join(_md_cell(c) for c in header) + " |")
            lines.append("| " + " | ".join("---" for _ in header) + " |")
            for row in self.table[1:]:
                normalized = list(row[:width]) + [""] * max(0, width - len(row))
                lines.append("| " + " | ".join(_md_cell(c) for c in normalized) + " |")

        lines.append("")
        lines.append(f"**How it was worked out:** {self.working.strip()}")

        for q in self.sql_queries:
            lines.append(f"\n**SQL:** {q.purpose.strip()}\n```sql\n{q.sql.strip()}\n```")

        if self.doc_citations:
            cites = "; ".join(f"`{c.file}` ({c.reason})" for c in self.doc_citations)
            lines.append(f"\n**Notes relied on:** {cites}")

        if self.caveats:
            lines.append("\n**Caveats:**")
            for cav in self.caveats:
                tag = cav.severity.upper()
                lines.append(f"- [{tag}] {cav.text}")

        return "\n".join(lines).strip()
