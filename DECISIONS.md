# Decisions

## 1. A first draft I rejected
The AI's first draft of `backend/fizzwell/mcp_server/db.py` blocked writes with a `_FORBIDDEN_KEYWORDS` regex (`REPLACE`, `UPDATE`, `CREATE`…). That also blocked SQLite's read-only `replace()` function. I deleted it and let SQLite enforce read-only: an allow-list authorizer (`db.py:22–42`) on a `mode=ro`, `query_only` connection (`db.py:44–60`). Test: `backend/tests/test_db_readonly.py:61`.

## 2. A note that is wrong
`docs/data-notes.md:3` calls the 8 Sep UK ad-spend rows "exact duplicates". In 7 pairs the copies differ in spend by £0.54–£1.23 (173.17 vs 173.86) and in impressions.

> **To Growth Analytics:** The 8 Sep UK re-load isn't an exact copy: 7 campaigns have slightly different spend in each copy. Which is right? Could you fix the load and the note? Also, 34 SUMMER20 orders are dated 21–22 Aug, after the calendar's end date, and 12 US orders are labelled GBP.

## 3. The answer I wouldn't send
**Q2 (UK CAC £41.97).** Its caveat repeats the wrong note, telling the Head of Growth the duplicates "were exact copies", which contradicts the data. The working says it kept the higher copy, but the caveat doesn't. The figure moves only £0.01; the stated reasoning is false, and that is how a wrong note spreads.
