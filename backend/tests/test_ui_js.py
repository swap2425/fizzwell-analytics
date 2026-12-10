"""Run pure page JS helpers in node (same approach as test_core_hardening's UI tests)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parents[1] / "fizzwell" / "api" / "static" / "index.html").read_text()


def _run(expr: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    js = HTML[HTML.index("    function advanceLen(") : HTML.index("    function renderFormattedSql(")]
    js = js.replace("const SQL_KEYWORDS", "var SQL_KEYWORDS")
    out = subprocess.run([node, "-e", js + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_advance_len_never_regresses_and_frac_bounded() -> None:
    r = _run(
        "(()=>{const p={t:0,frac:0};const text='a'.repeat(400).replace(/a{5}/g,'abcd ');let cur=0,mono=true,t=0;"
        "for(let i=0;i<400;i++){t+=16;const n=advanceLen(p,t,cur,text,80);if(n<cur)mono=false;cur=n;}"
        "const q={t:0,frac:0};const shrunk=advanceLen(q,50,30,'short text',80);"
        "return {mono,minFrac:p.frac,done:cur===text.length,shrunk}})()"
    )
    assert r["mono"] and r["minFrac"] >= -4 and r["done"]
    assert r["shrunk"] == 10  # text genuinely shorter: clamp to its length


def test_format_sql_keeps_line_comments_from_swallowing_query() -> None:
    sql = "select a, 'x -- not a comment' as b -- trailing note\nfrom t /* block\ncomment */ where a = 1"
    out = _run(f"formatSql({json.dumps(sql)})")
    assert "-- trailing note\n" in out
    assert "'x -- not a comment'" in out
    assert "/* block\ncomment */" in out
    assert "\nFROM t" in out and "WHERE a = 1" in out
    assert out.index("-- trailing note") < out.index("FROM")


def test_axis_ticks_keep_precision_and_placeholders_dont_break_numeric_cols() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    js = HTML[HTML.index("    function isPlaceholderCell(") : HTML.index("    const MIN_CHART_POINTS")]
    js += HTML[HTML.index("    function formatAxisNum(") : HTML.index("    // Keyboard access: focusing")]
    expr = 'JSON.stringify([formatAxisNum(12500,"",""), formatAxisNum(15000,"£",""), formatAxisNum(2000000,"",""), isPlaceholderCell("n/a"), isPlaceholderCell("—"), isPlaceholderCell(""), isPlaceholderCell("12")])'
    out = subprocess.run([node, "-e", js + f"\nconsole.log({expr})"], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == ["12.5k", "£15k", "2M", True, True, True, False]


def _run_chart(expr: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    js = HTML[HTML.index("    const TIME_CELL_RE") : HTML.index("    const NON_ADDITIVE_HDR_RE")]
    js += HTML[HTML.index("    function parseCellNumber(") : HTML.index("    function detectRequestedChart(")]
    js += HTML[HTML.index("    // ---- chart motion helpers") : HTML.index("    // ---- end chart motion helpers")]
    out = subprocess.run([node, "-e", js + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_chart_tween_math_and_geometry_guards() -> None:
    r = _run_chart(
        "[easeOutCubic(0),easeOutCubic(1),easeOutCubic(2),easeOutCubic(-1),lerpGeo([0,10],[10,20],0.5),"
        "geoComparable([1,2],[1,2,3]),geoComparable([1,NaN],[1,2]),geoEqual([1,2],[1.001,2]),safeNum(NaN),safeNum(Infinity,5)]"
    )
    assert r == [0, 1, 1, 0, [5, 15], False, False, True, 0, 5]


def test_chart_keys_unique_for_duplicate_labels_and_label_thinning() -> None:
    assert _run_chart('uniqueKeys(["a","b","a","a"])') == ["a", "b", "a#1", "a#2"]
    assert _run_chart('clipLabel("abcdefghij",5)') == "abcd…"
    plan = _run_chart('axisLabelPlan(Array.from({length:45},(_, i)=>"Label "+i), 12)')
    assert plan["stride"] > 1 and plan["maxChars"] >= 3
    assert _run_chart('axisLabelPlan(["a","b","c"], 100)')["stride"] == 1


def test_chart_placeholders_pie_fallback_and_line_gaps() -> None:
    assert _run_chart('["n/a","N/A","-","—","","£1,200","-5"].map(v=>{const p=parseCellNumber(v);return p&&p.num})') == [None, None, None, None, None, 1200, -5]
    assert _run_chart("[pieUsable([1,2,null]),pieUsable([1,-2]),pieUsable([0,0]),pieUsable([null,null])]") == [True, False, False, False]
    segs = _run_chart("lineSegments([1,null,2,3,NaN,4],(i)=>i*10,(v)=>v)")
    assert segs == [[[0, 1]], [[20, 2], [30, 3]], [[50, 4]]]


def test_slice_path_has_no_nan_for_zero_and_full_sweeps() -> None:
    r = _run_chart("[sliceD(100,100,80,40,0,0),sliceD(100,100,80,40,-1.57,4.71),sliceD(100,100,80,40,0,1)]")
    assert all("NaN" not in d for d in r)


def test_split_summary_lead_and_points() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    start = HTML.index("    function splitSummary(")
    js = HTML[start : HTML.index("    function setSummaryText(")]
    text = "Neither market hit 2.0.\n- UK was 1.45.\n- US was 1.12,\n  and is understated.\nShould I split by campaign?"
    expr = f"[splitSummary({json.dumps(text)}), splitSummary('One plain paragraph. Two sentences.'), splitSummary('')]"
    out = json.loads(subprocess.run([node, "-e", js + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, check=True).stdout)
    assert out[0]["points"] == ["UK was 1.45.", "US was 1.12, and is understated."]
    assert out[0]["lead"] == "Neither market hit 2.0."
    assert out[0]["tail"] == "Should I split by campaign?"
    assert out[1] == {"lead": "One plain paragraph. Two sentences.", "points": [], "tail": ""}
    assert out[2] == {"lead": "", "points": [], "tail": ""}


def test_percent_header_is_its_own_unit_and_quarter_totals_dropped() -> None:
    r = _run_chart_data(
        "[unitKey('Subscription share (%)','',''), unitKey('New customers','',''), unitKey('Share','','%'),"
        " unitKey('Orders','',''), unitKey('Net revenue (£)','',''), unitKey('Repeat rate %','',''),"
        " (()=>{const rows=[['UK','Jul'],['UK','Aug'],['UK','Sep'],['UK','Q3'],['US','Q3 2026']]; dropQuarterTotals(rows,[0,1]); return rows.map(r=>r[1]);})(),"
        " (()=>{const rows=[['Q1'],['Q2'],['Q3']]; dropQuarterTotals(rows,[0]); return rows.length;})()]"
    )
    assert r[0] == "%" and r[1] == "count" and r[2] == "%" and r[3] == "count" and r[4] == "GBP"
    assert r[5].startswith("%")
    assert r[6] == ["Jul", "Aug", "Sep"]
    assert r[7] == 3  # a genuine quarterly series is kept


def _run_chart_data(expr: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    js = HTML[HTML.index("    const SUMMARY_ROW_RE") : HTML.index("    function parseCellNumber(")]
    js += HTML[HTML.index("    function headerCurrency(") : HTML.index("    function metricsCompatible(")]
    js += HTML[HTML.index("    const QUARTER_CELL_RE") : HTML.index("    function resolveChartConfig(")]
    out = subprocess.run([node, "-e", js + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_split_working_into_steps_and_issue_list() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    js = HTML[HTML.index("    // Splits the agent's working") : HTML.index("    function renderWorking(")]
    text = (
        "Reportable orders are paid, refunded and partially refunded. Net revenue is gross minus discount minus refund. "
        "Issues handled: (1) UK ad spend for 8 Sep was loaded twice. I used MAX(spend). (2) US Meta has 89 days of data. "
        "(3) 12 US orders are labelled GBP."
    )
    expr = f"[splitWorking({json.dumps(text)}), splitWorking('Summed spend. Converted at 0.76.'), splitWorking('One step only.'), splitWorking('See (1) below.')]"
    out = json.loads(subprocess.run([node, "-e", js + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, check=True).stdout)
    full, two, one, lone = out
    assert full["steps"] == ["Reportable orders are paid, refunded and partially refunded.", "Net revenue is gross minus discount minus refund."]
    assert full["heading"] == "Issues handled"
    assert full["items"] == ["UK ad spend for 8 Sep was loaded twice. I used MAX(spend).", "US Meta has 89 days of data.", "12 US orders are labelled GBP."]
    assert two == {"steps": ["Summed spend.", "Converted at 0.76."], "heading": "", "items": []}
    assert one["steps"] == ["One step only."] and one["items"] == []
    assert lone["items"] == []  # a single "(1)" is not a list
