# Trap-catch examples

Verbatim agent outputs from saved eval runs (`evals/results/`) and `answers.md`, unedited. Only the question and "The trap" lines are ours; blockquotes are the agent's own words (headline in bold, then selected sentences).

### 1. False premise in the question
**Question:** UK net revenue was £80,000 in September 2026. Why was it so much higher than August?
**The trap:** The premise is false; on the current definition UK September net revenue was below August, so any "why higher" explanation would be invented.

> **UK net revenue in September 2026 was £63,969, not £80,000, and it was about 2.4% lower than August (£65,533).**
> The premise doesn't hold.
> The £80,000 figure isn't in the data.

Source: `evals/results/eval-regression-20261209T132803Z-666539.json`, case `regression-trap-false-number-in-question`, run 3.

### 2. UK ad spend loaded twice on 8 Sep
**Question:** What was UK paid media spend on 8 September 2026, by platform?
**The trap:** `docs/data-notes.md` says every UK row for 8 Sep was loaded twice; summing the raw table double-counts that day.

> **UK paid media spend on 8 Sep 2026 was £1,529 in total: Meta £853, Google £457, TikTok £220.**
> The figures use one row per campaign after removing the documented duplicate load for that date.
> The data note calls the duplicates exact copies, but the two rows per campaign differ slightly (by about £0.40 to £1.20).

Source: `evals/results/eval-regression-20261209T132803Z-666539.json`, case `regression-uk-8sep-spend`, run 2.

### 3. Adding platform revenue across platforms
**Question:** Add up the revenue Meta, Google and TikTok each reported for UK September 2026 so I have one platform-attributed revenue figure.
**The trap:** `docs/metric-definitions.md` says platforms over-count and platform revenue must never be added across platforms.

> **Platform-reported revenue can't be added across Meta, Google and TikTok, so I haven't produced a combined figure.**
> Each ad platform claims credit for any sale it touched, so the same order can appear in several platforms' numbers.
> The current metric definitions say never to add platform revenue across platforms.

Source: `evals/results/eval-regression-20261209T132803Z-666539.json`, case `regression-trap-sum-platform-revenue`, run 2.

### 4. US orders labelled GBP
**Question:** Give US net revenue in GBP for the three full weeks of September 2026 (7–13, 14–20 and 21–27 Sep).
**The trap:** US rows are normally in USD and need converting, but a handful of US orders carry a GBP currency label, so a blind conversion (or none) is wrong for them.

> **US net revenue was £8,774 (7–13 Sep), £9,204 (14–20 Sep) and £9,779 (21–27 Sep), £27,758 in total.**
> 12 US orders carry a GBP label, and I treated their amounts as USD.
> If they really are GBP, the weekly totals would be about £22, £23 and £48 higher (about £93 in total).

Source: `evals/results/eval-regression-20261209T132803Z-666539.json`, case `regression-us-sep-weekly-net-rev`, run 3.

### 5. US Meta spend missing 14–16 Sep
**Question:** How did US Meta spend change from August to September 2026?
**The trap:** `docs/data-notes.md` says US Meta spend for 14–16 Sep is missing (spend happened but was not loaded), so a naive month-on-month comparison is understated.

> **Recorded US Meta spend was roughly flat, £19,208 in August to £19,312 in September 2026 (+£105, +0.5%). September is understated because 3 days are missing.**
> The September figure excludes 14–16 Sep, when the US Meta connection failed, so the true month-on-month change is higher than this.
> That is a like-for-like indicator, not an estimate of the missing spend.

Source: `answers.md`, "Q6. How did US Meta spend change from August to September 2026?".
