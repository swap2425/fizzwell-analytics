# Known data issues

- **2026-09-08, UK ad spend loaded twice.** The ad loader re-ran on 9 Sep and duplicated every UK row for 8 Sep. Rows are exact duplicates; de-duplicate on (date, market, platform, campaign_name).
- **2026-09-14 to 2026-09-16, US Meta spend missing.** The Meta connection for the US account failed for three days. Spend did happen; it is not in the table. Any US Meta figure covering these days is understated. Flag it; don't estimate silently.
- **Test orders.** Staff place test orders on the live store using internal accounts. They carry status `test`. Exclude them.
- Refunds are recorded on the original order row, not as new rows.
