"""Deterministic signal graders, mechanical grounding, hash checks, and binary judge."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain.chat_models import init_chat_model
from pydantic import BaseModel, Field

from evals.datasets import EvalCase
from fizzwell.config import DB_PATH, DOCS_DIR, get_model_name
from fizzwell.models import AnswerCard


def hash_data_assets(db_path: Path = DB_PATH, docs_dir: Path = DOCS_DIR) -> dict[str, str]:
    """Compute SHA-256 hashes of fizzwell.db and every file in docs/."""
    hashes: dict[str, str] = {
        "fizzwell.db": hashlib.sha256(db_path.read_bytes()).hexdigest()
    }
    for path in sorted(docs_dir.glob("*.md")):
        hashes[f"docs/{path.name}"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


_MONTH = (
    "jan|january|feb|february|mar|march|apr|april|may|jun|june|jul|july|"
    "aug|august|sep|sept|september|oct|october|nov|november|dec|december"
)
_DATE_PATTERNS = (
    # ISO dates and ranges: 2026-09-07, 2026-09-07..13, 2026-09-07..2026-09-13, 2026-07
    re.compile(r"\b\d{4}-\d{2}-\d{2}(?:\.\.(?:\d{4}-\d{2}-\d{2}|\d{1,2}))?\b"),
    re.compile(r"\b\d{4}-\d{2}\b"),
    # Day-month(-year) and day-range + month: 7 Sep 2026, 14-16 Sep, 1 Jul-30 Sep
    re.compile(
        r"\b\d{1,2}(?:st|nd|rd|th)?(?:\s*[-–—]\s*\d{1,2}(?:st|nd|rd|th)?)?"
        r"\s+(?:" + _MONTH + r")\b(?:,?\s+\d{4})?\b",
        re.IGNORECASE,
    ),
    # Month-day(-year) or Month-year: Sep 7, 2026, Sep 14-16, Sep 2026
    re.compile(
        r"\b(?:" + _MONTH + r")\b"
        r"(?:\s+\d{1,2}(?:st|nd|rd|th)?(?:\s*[-–—]\s*\d{1,2}(?:st|nd|rd|th)?)?)?(?:,?\s+\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:" + _MONTH + r")\b"
        r"\s+\d{1,2}(?:st|nd|rd|th)?(?:\s*[-–—]\s*\d{1,2}(?:st|nd|rd|th)?)?\b",
        re.IGNORECASE,
    ),
)

_CLAUSE_SPLIT_RE = re.compile(
    r"(?<=[.!?])\s+|;\s+|\s+(?:vs\.?|versus|while|whereas)\s+|"
    r",\s+(?=(?:uk|us|brand|generic|shopping|one[- ]?off|sub|jul|aug|sep|2026-)\b)",
    re.IGNORECASE,
)

_ASSUMPTION_SIGNAL_RE = re.compile(
    r"\b(?:assumed|assuming|assumption|defaulted|default|unspecified|omits|"
    r"didn't specify|did not specify|didn't say|did not say|no period|no market|no metric|since no|defaulting|interpreted|"
    r"i read .{1,60} as|i(?:'ve| have)? treated .{1,60} as|reading .{1,40} as|"
    r"latest (?:available|complete|full)|most recent (?:available|complete|full)|"
    r"i(?:'ve| have) used|i used|i took|unless you (?:meant|want|need|prefer)|taking .{1,40} as)\b",
    re.IGNORECASE,
)


def _term_pattern(term: str) -> str:
    """Signal terms are literal; a `re:` prefix marks a regex (e.g. a `date_label`)."""
    return term[3:] if term.startswith("re:") else re.escape(term.lower())


def _strip_dates(text: str) -> str:
    """Blank out date expressions, keeping string length so label positions still line up."""
    cleaned = text
    for pat in _DATE_PATTERNS:
        cleaned = pat.sub(lambda m: " " * len(m.group()), cleaned)
    return cleaned


_NUMBER_RE = re.compile(r"(?<![0-9A-Za-z])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_NEAR_BEFORE_CHARS = 20  # a number may precede its label by only a few tokens, e.g. "755 new UK customers"


def _bound_numbers(segment: str, label_patterns: list[str], label_pattern: str) -> list[float]:
    """Numbers whose nearest label (among all target labels) is `label_pattern`: after it, or just before it."""
    marks = [
        (m.start(), m.end(), pat)
        for pat in set(label_patterns)
        for m in re.finditer(pat, segment, re.IGNORECASE)
    ]
    bound: list[float] = []
    for num in _NUMBER_RE.finditer(_strip_dates(segment)):
        dists = []
        for start, end, pat in marks:
            if start >= num.end():
                gap = start - num.end()
                if gap <= _NEAR_BEFORE_CHARS:
                    dists.append((gap + 0.5, pat))  # prefer a label that precedes the number on ties
            elif end <= num.start():
                dists.append((num.start() - end, pat))
        if dists and min(dists)[1] == label_pattern:
            bound.append(float(num.group().replace(",", "")))
    return bound


def _extract_numbers(text: str) -> list[float]:
    return [float(m.group().replace(",", "")) for m in _NUMBER_RE.finditer(text)]


def _extract_metric_numbers(text: str) -> list[float]:
    return _extract_numbers(_strip_dates(text))


def _normalize_sql(sql: str) -> str:
    return re.sub(r"\s+", " ", sql.strip().rstrip(";")).lower()


@dataclass
class GradeResult:
    passed: bool
    failures: list[str] = field(default_factory=list)
    judge_scores: dict[str, Any] | None = None


def grade_case(
    case: EvalCase,
    card: AnswerCard,
    ground_truth: dict[str, Any],
    tool_trace: list[Any] | None = None,
    docs_dir: Path = DOCS_DIR,
    prior_trace: list[Any] | None = None,
) -> GradeResult:
    """Grade one AnswerCard deterministically using signal, SQL-oracle, and grounding checks."""
    failures: list[str] = []

    if card.status not in case.allowed_statuses:
        failures.append(f"status={card.status} not in {case.allowed_statuses}")

    # Mechanical doc grounding: every cited doc must actually exist in docs/
    existing_docs = {p.name.lower() for p in docs_dir.glob("*.md")}
    for citation in card.doc_citations:
        if citation.file.strip().lower() not in existing_docs:
            failures.append(f"hallucinated doc citation: {citation.file}")

    # Mechanical SQL provenance: every sql_queries[].sql on the card must have been executed
    if tool_trace is not None and card.sql_queries:
        executed_sql = {
            _normalize_sql(str(t.args.get("sql", "")))
            for t in [*(prior_trace or []), *tool_trace]
            if getattr(t, "tool", "") == "query_sql" and isinstance(getattr(t, "args", None), dict)
        }
        for qref in card.sql_queries:
            norm = _normalize_sql(qref.sql)
            if norm and norm not in executed_sql:
                failures.append(f"unexecuted sql_queries entry: {qref.purpose}")

    if case.required_doc_any:
        cited = {c.file.lower() for c in card.doc_citations}
        if not any(req.lower() in cited for req in case.required_doc_any):
            failures.append(f"missing doc citation from {case.required_doc_any} (got {sorted(cited)})")

    full_text = "\n".join(
        [
            card.headline,
            card.summary,
            card.working,
            " ".join(f"{m.label} {m.value} {m.note or ''}" for m in card.metrics),
            " ".join(c.text for c in card.caveats),
            " ".join(" ".join(r) for r in (card.table or [])),
        ]
    ).lower()

    signal_groups = list(case.required_signals_any)
    if case.signal_extractor is not None:
        signal_groups.extend(case.signal_extractor(ground_truth))

    for group in signal_groups:
        if not any(
            re.search(rf"(?<!\w)(?:{_term_pattern(term)})(?!\w)", full_text) for term in group
        ):
            failures.append(f"missing required signal group {group}")

    if getattr(case, "require_clarification", False):
        if not _ASSUMPTION_SIGNAL_RE.search(full_text):
            failures.append("missing stated assumption signal for clarification case")
        if not card.summary.strip().endswith("?"):
            failures.append("clarification case summary must end with a follow-up question '?'")

    if case.numeric_extractor is not None or getattr(case, "forbidden_numeric_extractor", None) is not None:
        segments: list[str] = []
        for block in (card.headline, card.summary, card.working):
            for line in block.splitlines():
                for sent in _CLAUSE_SPLIT_RE.split(line):
                    s = sent.strip().lower()
                    if s:
                        segments.append(s)
        for m in card.metrics:
            segments.append(f"{m.label} {m.value} {m.note or ''}".strip().lower())
        for c in card.caveats:
            for line in c.text.splitlines():
                for sent in _CLAUSE_SPLIT_RE.split(line):
                    s = sent.strip().lower()
                    if s:
                        segments.append(s)
        table = card.table or []
        for row_idx, row in enumerate(table):
            segments.append(" ".join(row).strip().lower())
            if row_idx > 0 and table and row:
                header = table[0]
                row_label = row[0]
                for col_idx, cell in enumerate(row):
                    if col_idx < len(header):
                        segments.append(f"{header[col_idx]} {row_label} {cell}".strip().lower())

        # headline, metric tiles and table rows present a figure as the answer, unless that row/tile is itself
        # labelled as the rejected alternative (e.g. "Both copies kept (not used)")
        presented = [_HEADLINE_ASIDE_RE.sub("", card.headline.lower())] + [
            f"{m.label} {m.value}".lower() for m in card.metrics
            if not (_REJECTED_ROW_RE.search(f"{m.label} {m.note or ''}") or _OVERSTATED_NOTE_RE.search(m.note or ""))
        ] + [" ".join(row).lower() for row in table[1:] if not (row and _REJECTED_ROW_RE.search(row[0]))]
        failures.extend(_forbidden_figure_failures(case, ground_truth, segments, presented))
        observed_nums = _extract_metric_numbers(full_text)
        targets = case.numeric_extractor(ground_truth) if case.numeric_extractor is not None else []
        all_labels = [t[0] for t in targets if len(t) == 3 and t[0] is not None]
        for item in targets:
            if len(item) == 2:
                label_pattern, (target, tol) = None, item
            else:
                label_pattern, target, tol = item

            alts = target if isinstance(target, (tuple, list)) else (target,)  # any accepted reading
            if label_pattern is None:
                if not any(abs(obs - alt) <= tol for obs in observed_nums for alt in alts):
                    failures.append(f"missing expected figure {target} (±{tol})")
            else:
                matched = any(
                    abs(obs - alt) <= tol
                    for seg in segments
                    for obs in _bound_numbers(seg, all_labels, label_pattern)
                    for alt in alts
                )
                if not matched:
                    failures.append(
                        f"missing expected figure {target} (±{tol}) bound to {label_pattern!r}"
                    )

    return GradeResult(passed=len(failures) == 0, failures=failures)


# A segment that names the wrong figure only to explain it ("the raw sum double-counts 8 Sep") is allowed.
_DISCLAIMED_RE = re.compile(
    r"\b(?:raw|double[- ]?count(?:s|ed|ing)?|counted twice|before (?:de-?dup\w*|correct\w*|convert\w*)|uncorrected|"
    r"unconverted|without (?:de-?dup\w*|convert\w*)|would (?:give|show|be|overstate|understate|inflate)|instead of|"
    r"not \u00a3?\d|wrong|incorrect|(?:keeping|counting|including|adding) (?:both|all|the duplicate|every))",
    re.IGNORECASE,
)


# A row/tile label that marks its figure as the rejected comparison, not the answer.
_REJECTED_ROW_RE = re.compile(
    r"\b(?:not used|unused|rejected|excluded|discarded|for comparison|comparison only|incorrect|wrong|"
    r"if (?:both|all|the) [^)]{0,40}(?:kept|included|counted|added)|(?:both|duplicate) (?:copies|rows) (?:kept|counted|included)|"
    r"(?:both|all) [^)]{0,30}cop(?:y|ies) (?:kept|counted|included))\b",
    re.IGNORECASE,
)


# Only the figure right after "not (the)", "would give/be/show", "instead of" or "rather than" is removed from the headline,
# so "spend was £45,550, not £44,027" still presents £45,550.
_HEADLINE_ASIDE_RE = re.compile(r"(?:\bnot (?:the )?|\bwould (?:give|be|show) |\binstead of |\brather than )\u00a3?\$?[\d,]+(?:\.\d+)?")
# A metric tile whose note says its figure is overstated is the rejected comparison.
_OVERSTATED_NOTE_RE = re.compile(r"\boverstat\w*", re.IGNORECASE)


def _forbidden_figure_failures(
    case: Any, ground_truth: dict[str, Any], segments: list[str], presented: list[str]
) -> list[str]:
    """Known-wrong figures (e.g. a DISTINCT over-count) must not be given as the answer.

    In prose a clause that names the figure to explain it ("the raw sum double-counts 8 Sep") is allowed;
    in `presented` (headline, metrics, table rows) any occurrence counts, with or without its label.
    """
    extractor = getattr(case, "forbidden_numeric_extractor", None)
    if extractor is None:
        return []
    failures: list[str] = []
    for label_pattern, value, tol in extractor(ground_truth):
        in_prose = any(
            not (_DISCLAIMED_RE.search(seg) or _REJECTED_ROW_RE.search(seg))
            and any(abs(obs - value) <= tol for obs in _bound_numbers(seg, [label_pattern], label_pattern))
            for seg in segments
        )
        in_presented = any(abs(n - value) <= tol for seg in presented for n in _extract_metric_numbers(seg))
        if in_prose or in_presented:
            failures.append(f"states known-wrong figure {value} bound to {label_pattern!r}")
    return failures


class JudgeRubric(BaseModel):
    accurate: bool = Field(description="Numbers and direction match the question and working.")
    grounded: bool = Field(description="Conclusions follow from cited docs and queried data.")
    caveats_complete: bool = Field(description="Relevant data issues and limitations are stated.")
    concise: bool = Field(description="Plain-English summary is concise and stakeholder-ready.")
    rationale: str


def default_judge_model(active_model: str) -> str:
    """Pick a cross-family judge model to reduce self-enhancement bias."""
    if active_model.startswith("anthropic:"):
        return "openai:gpt-6.1-terra"
    return "anthropic:claude-sonnet-5-5"


async def judge_answer(
    question: str,
    card: AnswerCard,
    judge_model: str | None = None,
) -> dict[str, Any]:
    """Optional cross-family binary LLM-as-judge rubric."""
    target_model = judge_model or default_judge_model(get_model_name())
    model = init_chat_model(target_model).with_structured_output(JudgeRubric)
    prompt = (
        "Evaluate this analytics assistant answer with binary PASS/FAIL booleans "
        "(accurate, grounded, caveats_complete, concise).\n\n"
        f"Question: {question}\n\nAnswer:\n{card.to_markdown()}"
    )
    res = await model.ainvoke(prompt)
    data = res.model_dump() if isinstance(res, JudgeRubric) else dict(res)
    data["judge_model"] = target_model
    return data
