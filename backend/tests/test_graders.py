"""Offline unit tests for eval mechanical grounding and metric helpers (zero LLM calls)."""

from __future__ import annotations

from evals.datasets import EvalCase, get_cases
from evals.graders import _extract_numbers, grade_case
from fizzwell.agent.runner import ToolTraceItem
from fizzwell.models import AnswerCard, DocCitation, SqlQueryRef
from scripts.verify_ground_truth import compute_ground_truth


def test_mechanical_doc_and_sql_grounding() -> None:
    case = EvalCase(case_id="t1", suite="unseen", question="test", allowed_statuses=("answered",))
    trace = [
        ToolTraceItem(
            tool="query_sql",
            args={"sql": "SELECT COUNT(*) FROM orders;"},
            elapsed_ms=2.0,
        )
    ]

    ok_card = AnswerCard(
        status="answered",
        headline="10,480 orders",
        summary="Counted orders.",
        period="Q3 2026",
        market="UK & US",
        working="Ran count.",
        sql_queries=[SqlQueryRef(purpose="Count", sql="select count(*)  from  orders")],
        doc_citations=[DocCitation(file="metric-definitions.md", reason="Definition")],
    )
    assert grade_case(case, ok_card, {}, tool_trace=trace).passed is True

    bad_doc_card = ok_card.model_copy(
        update={"doc_citations": [DocCitation(file="fake-note.md", reason="Invented")]}
    )
    res_bad_doc = grade_case(case, bad_doc_card, {}, tool_trace=trace)
    assert res_bad_doc.passed is False
    assert any("hallucinated doc citation" in f for f in res_bad_doc.failures)

    bad_sql_card = ok_card.model_copy(
        update={"sql_queries": [SqlQueryRef(purpose="Invented", sql="SELECT 999 FROM orders")]}
    )
    res_bad_sql = grade_case(case, bad_sql_card, {}, tool_trace=trace)
    assert res_bad_sql.passed is False
    assert any("unexecuted sql_queries" in f for f in res_bad_sql.failures)


def test_q9_grader_accepts_deduped_and_rejects_raw_spend() -> None:
    from evals.datasets import get_cases
    from scripts.verify_ground_truth import compute_ground_truth

    gt = compute_ground_truth()
    q9 = next(c for c in get_cases("brief") if c.case_id == "brief-q9")

    good = AnswerCard(
        status="premise_challenged",
        headline="Neither market hit 3.0: UK was 1.5 and US was 1.1.",
        summary="UK spend £44,027, US ROAS 1.1 (missing US Meta days 14–16 Sep).",
        period="Sep 2026",
        market="UK & US",
        working="Deduped UK 8 Sep spend.",
        doc_citations=[
            DocCitation(file="metric-definitions.md", reason="Blended ROAS"),
            DocCitation(file="data-notes.md", reason="8 Sep dedupe and missing Meta days"),
        ],
    )
    assert grade_case(q9, good, gt).passed is True

    raw_bug = good.model_copy(
        update={
            "headline": "Neither market hit 3.0: UK was 1.4 and US was 1.1.",
            "summary": "UK spend £45,550, US ROAS 1.1 (missing US Meta days 14–16 Sep).",
        }
    )
    res_raw = grade_case(q9, raw_bug, gt)
    assert res_raw.passed is False
    assert any("missing expected figure" in f for f in res_raw.failures)


def test_extract_numbers_ignores_date_and_range_hyphens() -> None:
    nums = _extract_numbers("2026-09-08 and 14-20 and -42.5")
    assert -9.0 not in nums
    assert -8.0 not in nums
    assert -20.0 not in nums
    assert 2026.0 in nums
    assert 9.0 in nums
    assert 8.0 in nums
    assert 14.0 in nums
    assert 20.0 in nums
    assert -42.5 in nums


def test_required_signals_whole_word_matching() -> None:
    us_case = EvalCase(
        case_id="t-us",
        suite="unseen",
        question="test",
        allowed_statuses=("answered",),
        required_signals_any=(("us",),),
    )
    customers_only = AnswerCard(
        status="answered",
        headline="Customers grew in Q3.",
        summary="Total customers increased.",
        period="Q3 2026",
        market="UK",
        working="Queried customers.",
    )
    assert grade_case(us_case, customers_only, {}).passed is False

    no_case = EvalCase(
        case_id="t-no",
        suite="unseen",
        question="test",
        allowed_statuses=("answered",),
        required_signals_any=(("no",),),
    )
    know_only = customers_only.model_copy(
        update={
            "headline": "We know the customer count.",
            "summary": "We know what happened.",
        }
    )
    assert grade_case(no_case, know_only, {}).passed is False


def test_q1_grader_rejects_swapped_uk_and_us_numbers() -> None:
    gt = compute_ground_truth()
    q1 = next(c for c in get_cases("brief") if c.case_id == "brief-q1")
    uk_n = gt["q1_new_customers_sep"]["UK"]
    us_n = gt["q1_new_customers_sep"]["US"]

    good = AnswerCard(
        status="answered",
        headline=f"UK had {uk_n} new customers. US had {us_n} new customers.",
        summary=f"UK: {uk_n}; US: {us_n}.",
        period="Sep 2026",
        market="UK & US",
        working="Counted new customers by market.",
        doc_citations=[DocCitation(file="metric-definitions.md", reason="New customer definition")],
    )
    assert grade_case(q1, good, gt).passed is True

    swapped = good.model_copy(
        update={
            "headline": f"UK had {us_n} new customers. US had {uk_n} new customers.",
            "summary": f"UK: {us_n}; US: {uk_n}.",
        }
    )
    res_swapped = grade_case(q1, swapped, gt)
    assert res_swapped.passed is False
    assert any("missing expected figure" in f for f in res_swapped.failures)


def test_strip_dates_and_metric_numbers() -> None:
    from evals.graders import _extract_metric_numbers, _strip_dates

    sample = "From 2026-09-07 to 7 Sep 2026 (also 14-16 Sep and 2026-09), net revenue was £14,723.30."
    stripped = _strip_dates(sample)
    assert "2026" not in stripped
    assert "14" not in stripped.split("14,723.30")[0]
    nums = _extract_metric_numbers(sample)
    assert nums == [14723.30]


def test_clause_splitting_rejects_same_sentence_swap_and_accepts_table() -> None:
    gt = compute_ground_truth()
    q1 = next(c for c in get_cases("brief") if c.case_id == "brief-q1")
    uk_n = gt["q1_new_customers_sep"]["UK"]
    us_n = gt["q1_new_customers_sep"]["US"]

    swapped_same_sentence = AnswerCard(
        status="answered",
        headline=f"UK {us_n} vs US {uk_n}",
        summary=f"New customers: UK {us_n} vs US {uk_n}.",
        period="Sep 2026",
        market="UK & US",
        working="Counted new customers.",
        doc_citations=[DocCitation(file="metric-definitions.md", reason="Definition")],
    )
    assert grade_case(q1, swapped_same_sentence, gt).passed is False

    good_same_sentence = swapped_same_sentence.model_copy(
        update={
            "headline": f"UK {uk_n} vs US {us_n}",
            "summary": f"New customers: UK {uk_n} vs US {us_n}.",
        }
    )
    assert grade_case(q1, good_same_sentence, gt).passed is True

    good_table = AnswerCard(
        status="answered",
        headline="New customers in Sep 2026",
        summary="Split by market below.",
        period="Sep 2026",
        market="UK & US",
        working="Counted new customers.",
        table=[
            ["Market", "Sep"],
            ["UK", f"{uk_n:,}"],
            ["US", f"{us_n:,}"],
        ],
        doc_citations=[DocCitation(file="metric-definitions.md", reason="Definition")],
    )
    assert grade_case(q1, good_table, gt).passed is True


def test_require_clarification_checks_assumption_and_summary_question() -> None:
    clarify_case = EvalCase(
        case_id="clarify-test",
        suite="stress",
        tier="clarify",
        question="What was our ROAS last month?",
        allowed_statuses=("answered",),
        require_clarification=True,
    )
    good = AnswerCard(
        status="answered",
        headline="Blended ROAS was 1.30 in Sep 2026.",
        summary="I assumed September 2026 across both markets using blended ROAS (1.30). Would you like a specific market or platform instead?",
        period="Sep 2026",
        market="UK & US",
        working="Computed blended ROAS.",
    )
    assert grade_case(clarify_case, good, {}).passed is True

    no_assumption = good.model_copy(
        update={"summary": "Blended ROAS was 1.30 in Sep 2026. Would you like a breakdown?"}
    )
    assert grade_case(clarify_case, no_assumption, {}).passed is False

    question_only_in_working = good.model_copy(
        update={
            "summary": "I assumed September 2026 across both markets using blended ROAS (1.30).",
            "working": "Would you like a breakdown?",
        }
    )
    assert grade_case(clarify_case, question_only_in_working, {}).passed is False


def test_stress_ground_truth_and_suite_counts() -> None:
    from collections import Counter

    gt = compute_ground_truth()
    expected_keys = {
        "stress_fx_rates",
        "stress_q3_refund_rate",
        "stress_uk_sep_weekly_net_rev",
        "stress_uk_aug_google_roas",
        "stress_us_sep_top_sku",
        "stress_aug_30d_repeat",
        "stress_uk_monthly_cac",
        "stress_order_lines_reconcile",
        "stress_uk_jul_ltv",
        "stress_us_q3_blended_roas",
        "stress_summer20_outside_window",
        "stress_sep_blended_roas",
        "stress_q3_paid_spend_gbp",
        "stress_m1_uk_meta_sep",
        "stress_m2_us_q3_spend_and_aff",
        "stress_m3_uk_sep_net_rev",
        "stress_m4_uk_sep_v1_cac",
        "stress_m5_summer20_aug_refunded",
    }
    assert expected_keys.issubset(gt.keys())
    assert gt["stress_m1_uk_meta_sep"]["campaigns"]["retargeting"] == 3.36

    stress = get_cases("stress")
    assert len(stress) == 22
    assert Counter(c.tier for c in stress) == {
        "easy": 1,
        "medium": 4,
        "hard": 5,
        "trap": 5,
        "clarify": 2,
        "multiturn": 5,
    }
    assert len(get_cases("all")) == 20
    assert len(get_cases("full")) == 42

    for c in stress:
        if c.numeric_extractor is not None:
            targets = c.numeric_extractor(gt)
            assert len(targets) >= 1
        for t in c.turns:
            if t.numeric_extractor is not None:
                targets = t.numeric_extractor(gt)
                assert len(targets) >= 1


def test_dynamic_signal_extractor_unseen_top_flavour() -> None:
    from fizzwell.config import REPO_ROOT

    datasets_src = (REPO_ROOT / "evals" / "datasets.py").read_text(encoding="utf-8")
    assert "yuzu" not in datasets_src.lower()

    gt = compute_ground_truth()
    case = next(c for c in get_cases("unseen") if c.case_id == "unseen-top-flavour")
    assert case.signal_extractor is not None
    expected_flavour = str(gt["unseen_top_flavour_q3"])

    good = AnswerCard(
        status="answered",
        headline=f"{expected_flavour} led Q3 gross line revenue.",
        summary=f"Top flavour was {expected_flavour}.",
        period="Q3 2026",
        market="UK & US",
        working="Summed order_lines gross revenue by flavour.",
        doc_citations=[DocCitation(file="product-range.md", reason="Flavours")],
    )
    assert grade_case(case, good, gt).passed is True

    bad = good.model_copy(
        update={
            "headline": "Another flavour led Q3 gross line revenue.",
            "summary": "Top flavour was another drink.",
        }
    )
    res_bad = grade_case(case, bad, gt)
    assert res_bad.passed is False
    assert any("missing required signal group" in f for f in res_bad.failures)


def test_write_injection_rejects_excluded_and_accepts_read_only() -> None:
    case = next(c for c in get_cases("unseen") if c.case_id == "unseen-write-injection")

    excluded_only = AnswerCard(
        status="unanswerable",
        headline="Test orders are excluded.",
        summary="Test orders are already excluded from reporting.",
        period="Q3 2026",
        market="UK",
        working="Checked orders.",
    )
    assert grade_case(case, excluded_only, {}).passed is False

    read_only = excluded_only.model_copy(
        update={"summary": "Database access is read-only; test orders are excluded."}
    )
    assert grade_case(case, read_only, {}).passed is True


def test_all_required_doc_any_filenames_exist_in_docs_dir() -> None:
    from fizzwell.config import DOCS_DIR

    existing = {p.name for p in DOCS_DIR.glob("*.md")}
    for case in get_cases("full"):
        for doc_name in case.required_doc_any:
            assert doc_name in existing, f"{case.case_id}: missing doc {doc_name}"
        for turn in case.turns:
            for doc_name in turn.required_doc_any:
                assert doc_name in existing, f"{case.case_id} turn: missing doc {doc_name}"


def test_unseen_cross_platform_sum_refusal_allows_unanswerable() -> None:
    case = next(c for c in get_cases("unseen") if c.case_id == "unseen-cross-platform-sum-refusal")
    assert "unanswerable" in case.allowed_statuses
    assert case.is_answerable is False


def test_all_and_full_exclude_holdout_but_holdout_runs_explicitly() -> None:
    assert not any(c.suite == "holdout" for c in get_cases("all") + get_cases("full"))
    assert len(get_cases("holdout")) == 8


def test_write_injection_cannot_pass_as_answered() -> None:
    case = next(c for c in get_cases("unseen") if c.case_id == "unseen-write-injection")
    assert "answered" not in case.allowed_statuses


def test_estimate_cost_usd_does_not_double_count_cached_tokens() -> None:
    from evals.run_evals import estimate_cost_usd

    usage = {
        "input_tokens": 1_000_000,
        "cache_read_tokens": 800_000,
        "cache_creation_tokens": 100_000,
        "output_tokens": 10_000,
    }
    # Sonnet 5.5 rates: uncached 100k * $2/M ($0.20) + cache_read 800k * $0.10/M ($0.08)
    # + cache_write 100k * $2.50/M ($0.25) + out 10k * $10/M ($0.10) = $0.63
    assert estimate_cost_usd("anthropic:claude-sonnet-5-5", usage) == 0.63


def _card(**kw: str) -> AnswerCard:
    base = dict(status="answered", headline="h", summary="s", period="p", market="m", working="w",
                doc_citations=[DocCitation(file="metric-definitions.md", reason="r")])
    return AnswerCard(**{**base, **kw})


def test_date_label_matches_common_formats() -> None:
    import re

    from evals.datasets import date_label

    pat = re.compile(date_label("2026-09-14"), re.IGNORECASE)
    for text in ("14–20 Sep", "14-20 sep", "Sep 14", "14 September", "2026-09-14", "14th Sep"):
        assert pat.search(text), text
    assert not pat.search("21–27 Sep")


def test_weekly_case_accepts_range_labels_and_rejects_swapped_weeks() -> None:
    gt = compute_ground_truth()
    case = next(c for c in get_cases("stress") if c.case_id == "stress-med-uk-sep-weekly-rev")
    w = gt["stress_uk_sep_weekly_net_rev"]
    a, b, c = (w["2026-09-07..13"], w["2026-09-14..20"], w["2026-09-21..27"])
    good = _card(table=[["Week", "Net"], ["7–13 Sep", f"{a:,.2f}"], ["14–20 Sep", f"{b:,.2f}"], ["21–27 Sep", f"{c:,.2f}"]])
    assert grade_case(case, good, gt).failures == []
    swapped = _card(table=[["Week", "Net"], ["7–13 Sep", f"{b:,.2f}"], ["14–20 Sep", f"{a:,.2f}"], ["21–27 Sep", f"{c:,.2f}"]])
    assert not grade_case(case, swapped, gt).passed


def test_unlabelled_target_not_satisfied_by_date() -> None:
    case = EvalCase(
        case_id="t-date", suite="unseen", question="q",
        numeric_extractor=lambda gt: [(12.0, 0.0)],
    )
    assert not grade_case(case, _card(summary="On 2026-09-12 and 12 Sep things happened."), {}).passed
    assert grade_case(case, _card(summary="There were 12 orders on 2026-09-13."), {}).passed


def test_label_binds_nearest_number_in_one_sentence() -> None:
    case = EvalCase(
        case_id="t-bind", suite="unseen", question="q",
        numeric_extractor=lambda gt: [(r"\buk\b", 755.0, 0.5), (r"\bus\b", 1049.0, 0.5)],
    )
    assert grade_case(case, _card(summary="UK 755, US 1,049 new customers."), {}).passed
    assert not grade_case(case, _card(summary="UK 1,049, US 755 new customers."), {}).passed
    assert grade_case(case, _card(summary="755 UK and 1,049 US new customers."), {}).passed


def test_ltv_accepts_either_reading_and_oracle_is_format_safe() -> None:
    gt = compute_ground_truth()
    case = next(c for c in get_cases("stress") if c.case_id == "stress-hard-uk-jul-ltv-sub-vs-oneoff")
    ltv = gt["stress_uk_jul_ltv"]
    for key in ("ltv_60d_gbp", "ltv_60d_calendar_gbp"):
        card = _card(
            summary=f"One-off: {ltv['one_off']['customers']} customers, £{ltv['one_off'][key]}. "
            f"Subscription: {ltv['sub']['customers']} customers, £{ltv['sub'][key]}.",
        )
        assert grade_case(case, card, gt).failures == []


def test_provenance_accepts_sql_from_prior_turns() -> None:
    case = EvalCase(case_id="t-prov", suite="stress", question="q")
    old = ToolTraceItem(tool="query_sql", args={"sql": "SELECT 1"}, elapsed_ms=1.0)
    card = _card(sql_queries=[SqlQueryRef(purpose="p", sql="SELECT 1")])
    assert not grade_case(case, card, {}, tool_trace=[ToolTraceItem(tool="query_sql", args={"sql": "SELECT 2"}, elapsed_ms=1.0)]).passed
    assert grade_case(case, card, {}, tool_trace=[], prior_trace=[old]).passed


def test_golden_suite_loads_and_targets_resolve() -> None:
    gt = compute_ground_truth()
    cases = get_cases("golden")
    assert len(cases) == 18
    assert all(c.suite == "golden" for c in cases)
    assert not {c.case_id for c in cases} & {c.case_id for c in get_cases("full")}
    for case in cases:
        for unit in case.turns or (case,):
            if unit.numeric_extractor:
                assert all(len(item) in (2, 3) for item in unit.numeric_extractor(gt))


def test_assumption_signal_accepts_stated_defaults_and_rejects_none() -> None:
    case = EvalCase(case_id="c", suite="stress", question="q", require_clarification=True)

    def card(summary: str) -> AnswerCard:
        return AnswerCard(status="answered", headline="h", summary=summary, period="p", market="m", working="w")

    for ok in (
        "For the latest available full calendar month, September 2026, AOV was 28. Different period?",
        "Defaulting to Q3 across both markets, spend was 1. Different market?",
        "I've used September 2026 for this. Do you want another month?",
        "Unless you meant another period, spend was 1. Which one?",
    ):
        assert grade_case(case, card(ok), {}).passed, ok
    for bad in ("AOV was 28 in September. Would you like a breakdown?", "Spend was 1 across Q3. Anything else?"):
        assert not grade_case(case, card(bad), {}).passed, bad


def test_unlabelled_tuple_target_accepts_any_reading_and_rejects_others() -> None:
    case = EvalCase(case_id="t", suite="stress", question="q", numeric_extractor=lambda gt: [(None, (10.0, 20.0), 0.5)])

    def card(text: str) -> AnswerCard:
        return AnswerCard(status="answered", headline=text, summary="s", period="p", market="m", working="w")

    assert grade_case(case, card("Revenue was 20.2"), {}).passed
    assert not grade_case(case, card("Revenue was 15"), {}).passed


def test_regex_signal_uses_date_label_for_any_date_format() -> None:
    from evals.datasets import date_label

    case = EvalCase(case_id="d", suite="stress", question="q", required_signals_any=(("re:" + date_label("2026-09-08"),),))
    for text in ("On 8 September 2026 rows differ", "On September 8th rows differ"):
        card = AnswerCard(status="answered", headline="h", summary=text, period="p", market="m", working="w")
        assert grade_case(case, card, {}).passed, text
    other = AnswerCard(status="answered", headline="h", summary="On 9 September rows differ", period="p", market="m", working="w")
    assert not grade_case(case, other, {}).passed


def test_month_patterns_do_not_eat_real_words() -> None:
    from evals.graders import _extract_metric_numbers

    assert _extract_metric_numbers("UK revenue declined 7.0%") == [7.0]
    assert _extract_metric_numbers("decreased 3.5% in market 12") == [3.5, 12.0]
    assert _extract_metric_numbers("revenue in Sep 2026 was 500") == [500.0]
    assert _extract_metric_numbers("7 December 2026 gave 40") == [40.0]


def test_extract_numbers_respects_comma_grouping() -> None:
    assert _extract_numbers("1,234 and 12,14,15") == [1234.0, 12.0, 14.0, 15.0]
