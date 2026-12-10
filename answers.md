# Fizzwell Performance Assistant — Q1–Q10 Answers

Model: `anthropic:claude-sonnet-5-5`

---

## Q1. How many new customers did each market get in September 2026?

### September 2026 new customers: UK 1,049 and US 755 (1,804 combined).
**Period:** September 2026 | **Market:** UK & US

The UK won 1,049 new customers in September 2026 and the US won 755.

- Customers count as new in the month of their first paid or refunded order.
- Customers created before 1 July 2026 are excluded, as are staff accounts and test or cancelled orders.
- Order markets match customer markets in every case.

Would you like CAC for these new customers by market?

**Key metrics:**
- **UK new customers:** 1,049
- **US new customers:** 755

| Market | New customers |
| --- | --- |
| UK | 1049 |
| US | 755 |

**How it was worked out:** Took each customer's first reportable order (paid, refunded or partially_refunded). Kept customers who are not internal and were created on or after 1 July 2026, per the current definition. Counted those whose first order falls in September 2026, grouped by market. Checked that order market equals customer market (0 mismatches). The ad-spend duplicate and missing US Meta spend issues do not affect customer counts.

**SQL:** New customers by market, Sept 2026
```sql
WITH r AS (SELECT o.customer_id, c.market, MIN(o.order_ts) first_ts FROM orders o JOIN customers c ON c.customer_id=o.customer_id WHERE o.status IN ('paid','refunded','partially_refunded') AND c.is_internal=0 AND c.created_at>='2026-07-01' GROUP BY o.customer_id, c.market) SELECT market, COUNT(*) n FROM r WHERE first_ts>='2026-09-01' AND first_ts<'2026-10-01' GROUP BY market
```

**SQL:** Check order/customer market consistency
```sql
SELECT COUNT(*), SUM(o.market<>c.market) FROM orders o JOIN customers c ON c.customer_id=o.customer_id
```

**Notes relied on:** `metric-definitions.md` (New customer and reportable order definitions; internal accounts excluded); `data-notes.md` (Test orders excluded)

---

## Q2. What was UK CAC in September 2026?

### UK CAC in September 2026 was £41.97 per new customer.
**Period:** September 2026 (1–30 Sep) | **Market:** UK

UK paid media cost £41.97 for each new customer in September 2026.

- Paid media spend was £44,027 (Meta, Google and TikTok), with the 8 Sep double-load of UK spend removed.
- There were 1,049 new UK customers, based on first orders in September.
- Affiliate commission is excluded, as the current definition requires.
- Staff accounts, test and cancelled orders, and customers who joined before 1 July 2026 are excluded.

**Key metrics:**
- **UK CAC:** £41.97
- **UK paid media spend:** £44,027 (de-duplicated, GBP)
- **UK new customers:** 1,049

**How it was worked out:** CAC = paid media spend ÷ new customers, UK, September. Spend comes from ad_spend_daily for UK (already GBP) on meta, google and tiktok. The data note says the UK rows for 8 Sep were loaded twice, so I de-duplicated on (date, market, platform, campaign_name) using MAX(spend). That left 210 campaign-day rows across 30 days, 7 of which had been duplicated. New customers are UK customers whose first reportable order (paid, refunded or partially_refunded) falls in September. I excluded internal accounts and customers created before 1 July 2026. Test and cancelled orders are not reportable. The US Meta spend gap on 14–16 Sep does not affect the UK.

**SQL:** UK September paid media spend, de-duplicated on the documented key
```sql
WITH d AS (SELECT date, market, platform, campaign_name, MAX(spend) spend, COUNT(*) n FROM ad_spend_daily WHERE market='UK' AND date>='2026-09-01' AND date<'2026-10-01' GROUP BY 1,2,3,4) SELECT SUM(spend), COUNT(*), SUM(n>1), COUNT(DISTINCT date) FROM d
```

**SQL:** UK new customers with first reportable order in September
```sql
WITH f AS (SELECT o.customer_id, MIN(o.order_ts) ts FROM orders o JOIN customers c ON c.customer_id=o.customer_id WHERE o.market='UK' AND o.status IN ('paid','refunded','partially_refunded') AND c.is_internal=0 AND c.created_at>='2026-07-01' GROUP BY 1) SELECT COUNT(*) FROM f WHERE ts>='2026-09-01' AND ts<'2026-10-01'
```

**SQL:** CAC calculation
```sql
SELECT 44026.87/1049.0
```

**Notes relied on:** `metric-definitions.md` (Current definitions of CAC, new customer, reportable order and paid media spend); `data-notes.md` (UK 8 Sep duplicate ad spend load, test orders to exclude); `reporting-conventions.md` (GBP reporting and UK local dates)

**Caveats:**
- [INFO] The 8 Sep UK spend duplicates were exact copies, so keeping one row per key is safe.
- [INFO] UK promotions (SUMMER20) ran in August, not September, so they do not affect this month.

---

## Q3. Which ad platform had the highest platform ROAS in the US in August 2026?

### Google had the highest US platform ROAS in August 2026, at 4.02, ahead of TikTok (2.82) and Meta (2.53).
**Period:** August 2026 | **Market:** US

Google was the top US platform on platform-reported ROAS in August 2026.

- Google: 4.02. TikTok: 2.82. Meta: 2.53.
- Platform ROAS is each platform's own reported revenue divided by its spend. Platforms over-count, so treat these figures as a ranking only.
- No known data issues affect US ad spend in August. The missing US Meta spend is 14–16 Sep.

Would you like a blended ROAS from store net revenue for a store-based comparison?

**Key metrics:**
- **Google platform ROAS:** 4.02
- **TikTok platform ROAS:** 2.82
- **Meta platform ROAS:** 2.53

| Platform | Spend (USD) | Platform revenue (USD) | Platform ROAS |
| --- | --- | --- | --- |
| google | 14,024 | 56,344 | 4.02 |
| tiktok | 6,982 | 19,673 | 2.82 |
| meta | 24,945 | 63,144 | 2.53 |

**How it was worked out:** Summed platform_revenue and spend by platform for US rows dated 1–31 Aug 2026, then divided revenue by spend. The ratio is the same in USD, so no FX conversion was needed. Row counts equal distinct date and campaign combinations, so there were no duplicates. The documented 8 Sep UK double-load and the 14–16 Sep US Meta gap fall outside this scope.

**SQL:** US platform ROAS by platform, August 2026
```sql
SELECT platform, currency, COUNT(*) n, COUNT(DISTINCT date||campaign_name) k, ROUND(SUM(spend),2) spend, ROUND(SUM(platform_revenue),2) rev, ROUND(SUM(platform_revenue)/SUM(spend),3) roas FROM ad_spend_daily WHERE market='US' AND date BETWEEN '2026-08-01' AND '2026-08-31' GROUP BY platform, currency
```

**Notes relied on:** `metric-definitions.md` (Platform ROAS = platform_revenue / spend; platforms over-count.); `data-notes.md` (Checked known issues; none overlap US August.); `faq-internal-analytics.md` (Platform figures are only for comparing within platform; store orders are the source for revenue.)

**Caveats:**
- [INFO] Platform-reported revenue over-counts sales and is not comparable to store revenue. Use it as a relative ranking, not as true return.

---

## Q4. UK subscription share went from 42% of orders in July 2026 to 67% in September. What's driving it?

### The rise is mostly renewals from a growing subscriber base, plus a fall in one-off orders. The mix of first orders hasn't changed.
**Period:** July–September 2026 | **Market:** UK

UK subscription share rose from 42.1% in July to 67.1% in September, and the data confirms both figures. The main cause is renewals from subscribers who joined in July and August.

- Subscription orders rose from 654 in July to 1,525 in September. One-off orders fell from 898 to 748.
- Repeat orders went from 2% of orders in July to 54% in September. About 89% of September repeat orders were subscription renewals.
- First-order subscription share stayed flat at about 41–42% in all three months, so sign-up behaviour hasn't shifted.
- The August SUMMER20 promotion lifted volume, and the extra subscribers then renewed in September. September first orders fell to 1,049 from 1,707 in August.
- Because the data starts in July, July had almost no renewals. The 42% is a low starting point, not a typical level.

Should I look at renewal retention or 60-day repeat rate next?

**Key metrics:**
- **Subscription share, July:** 42.1% (654 of 1,552 orders)
- **Subscription share, September:** 67.1% (1,525 of 2,273 orders)
- **First-order subscription share, September:** 41.8% (439 of 1,049 first orders; July was 42.1%)
- **Repeat-order subscription share, September:** 88.7% (1,086 of 1,224 repeat orders)

| Month | Reportable orders | Subscription orders | Subscription share | First orders (subs) | Repeat orders (subs) |
| --- | --- | --- | --- | --- | --- |
| 2026-07 | 1552 | 654 | 42.1% | 1515 (637) | 37 (17) |
| 2026-08 | 2378 | 1305 | 54.9% | 1707 (707) | 671 (598) |
| 2026-09 | 2273 | 1525 | 67.1% | 1049 (439) | 1224 (1086) |

**How it was worked out:** I used reportable orders only (paid, refunded, partially refunded), so cancelled and test orders are excluded. I also excluded internal staff accounts. Orders were grouped by calendar month in the UK market. Each order was labelled 'first' if it was the customer's earliest reportable order in the data, and 'repeat' otherwise. I then compared the subscription mix within each group. First-order subscription share was stable, while repeat orders grew sharply and were almost all subscriptions. The duplicate UK ad spend load on 8 Sep and the missing US Meta spend do not affect order data, so neither applies here.

**SQL:** Monthly UK subscription share
```sql
SELECT substr(order_ts,1,7) m, COUNT(*) n, SUM(is_subscription) subs, ROUND(100.0*SUM(is_subscription)/COUNT(*),1) share, SUM(CASE WHEN is_subscription=0 THEN 1 ELSE 0 END) one_off FROM orders o JOIN customers c USING(customer_id) WHERE o.market='UK' AND status IN ('paid','refunded','partially_refunded') AND c.is_internal=0 GROUP BY 1
```

**SQL:** First vs repeat orders and subscription split by month
```sql
WITH r AS (SELECT o.*, ROW_NUMBER() OVER (PARTITION BY o.customer_id ORDER BY order_ts) rn FROM orders o JOIN customers c USING(customer_id) WHERE o.market='UK' AND c.is_internal=0 AND status IN ('paid','refunded','partially_refunded')) SELECT substr(order_ts,1,7) m, CASE WHEN rn=1 THEN 'first' ELSE 'repeat' END t, COUNT(*) n, SUM(is_subscription) subs FROM r GROUP BY 1,2
```

**SQL:** Check pre-window customers among first-in-data orders
```sql
WITH r AS (SELECT o.*, c.created_at ca, ROW_NUMBER() OVER (PARTITION BY o.customer_id ORDER BY order_ts) rn FROM orders o JOIN customers c USING(customer_id) WHERE o.market='UK' AND c.is_internal=0 AND status IN ('paid','refunded','partially_refunded')) SELECT substr(order_ts,1,7) m, SUM(rn=1 AND ca<'2026-07-01') pre_window_first, SUM(rn=1 AND ca>='2026-07-01') new_cust FROM r GROUP BY 1
```

**Notes relied on:** `metric-definitions.md` (Definitions of reportable order, subscription share and new customer.); `data-notes.md` (Test orders excluded. The ad spend issues don't touch order data.); `promotions-calendar.md` (SUMMER20 ran in the UK from 14 to 20 Aug.); `subscription-policy.md` (Subscription orders renew every 30 days, which explains the renewal build-up.)

**Caveats:**
- [INFO] 'First' means a customer's first order in the data, which starts on 1 July 2026. In July and August, 429 and 451 of these were from customers created before July. Under the current definition those customers are existing, not new, so the first-order counts overstate new customers. The conclusion doesn't change.
- [INFO] This is a descriptive explanation. Renewal, SUMMER20 and subscriber-growth effects are inferred from the order mix, not tested causally.

---

## Q5. Why did US TikTok ROAS collapse in September 2026?

### US TikTok platform ROAS fell from 2.82 in August to 1.45 in September, but that is a return to July's level (1.42), not a collapse.
**Period:** July–September 2026 (September 1–30 vs prior months) | **Market:** US | **Status:** premise challenged

September looks like a drop only because August was unusually strong. September is in line with July.

- Platform ROAS (platform-reported): July 1.42, August 2.82, September 1.45.
- The step down came at the turn of the month. The daily ratio was about 2.7 up to 31 Aug and 1.5 or lower from 1 Sep.
- Spend was steady at about $7.0k, $7.0k and $7.4k, and clicks held at roughly 9.6k to 10.1k a month. The change is in the purchases and revenue the platform reports, not in activity.
- The store shows no collapse: US TikTok-attributed net revenue was £2,367 in July, £2,208 in August and £2,377 in September.
- The data doesn't say why August was high. The promotions calendar shows no US promotion in Q3, and no data issue touches US TikTok.

Want me to check whether the August platform-reported purchases look inflated against store orders?

**Key metrics:**
- **US TikTok platform ROAS, Sep:** 1.45 (Aug 2.82, Jul 1.42)
- **US TikTok spend, Sep:** £5,604 (Aug £5,376, Jul £5,411 (USD converted at monthly rate))
- **US TikTok-attributed store net revenue, Sep:** £2,377 (Aug £2,208, Jul £2,367)

| Month | Spend (USD) | Platform revenue (USD) | Platform ROAS | Platform purchases | Store TikTok net revenue (GBP) |
| --- | --- | --- | --- | --- | --- |
| 2026-07 | 6,937 | 9,883 | 1.42 | 301 | 2,367 |
| 2026-08 | 6,982 | 19,673 | 2.82 | 593 | 2,208 |
| 2026-09 | 7,373 | 10,677 | 1.45 | 323 | 2,377 |

**How it was worked out:** Platform ROAS is platform_revenue divided by spend, per the current definitions. I took US TikTok campaign-day rows by month (no duplicate or missing days; 31, 31 and 30 days). I then looked at weekly and daily trends, and cross-checked against store orders. Store orders were reportable statuses only, internal accounts excluded, last-click attributed to TikTok, and converted from USD to GBP at the monthly rate. The documented UK 8 Sep double-load and the US Meta gap on 14–16 Sep do not affect US TikTok. ROAS is a ratio, so USD vs GBP doesn't change it.

**SQL:** Monthly US TikTok spend, platform revenue, ROAS, clicks and purchases
```sql
SELECT substr(date,1,7) m, COUNT(*) n, COUNT(DISTINCT date) d, SUM(spend) sp, SUM(platform_revenue) pr, SUM(platform_revenue)/SUM(spend) roas, SUM(clicks) cl, SUM(impressions) im, SUM(platform_purchases) pu FROM ad_spend_daily WHERE market='US' AND platform='tiktok' GROUP BY 1
```

**SQL:** Weekly trend from 10 Aug
```sql
SELECT strftime('%Y-%W',date) w, MIN(date) s, COUNT(*) n, SUM(spend) sp, SUM(platform_revenue) pr, SUM(platform_revenue)/SUM(spend) roas, SUM(clicks) cl, SUM(platform_purchases) pu FROM ad_spend_daily WHERE market='US' AND platform='tiktok' AND date>='2026-08-10' GROUP BY 1
```

**SQL:** Store-based TikTok-attributed US net revenue in GBP
```sql
SELECT substr(o.order_ts,1,7) m, COUNT(*) n, SUM((o.gross_amount-o.discount_amount-o.refund_amount)*f.usd_to_gbp) net_gbp FROM orders o JOIN customers c USING(customer_id) JOIN fx_rates f ON f.month=substr(o.order_ts,1,7) WHERE o.market='US' AND o.attributed_channel='tiktok' AND o.status IN ('paid','refunded','partially_refunded') AND c.is_internal=0 GROUP BY 1
```

**SQL:** US TikTok spend in GBP
```sql
SELECT substr(date,1,7) m, SUM(spend*f.usd_to_gbp) sp_gbp FROM ad_spend_daily a JOIN fx_rates f ON f.month=substr(a.date,1,7) WHERE market='US' AND platform='tiktok' GROUP BY 1
```

**SQL:** Daily rows around the month boundary
```sql
SELECT date, spend, platform_revenue, platform_purchases FROM ad_spend_daily WHERE market='US' AND platform='tiktok' AND date BETWEEN '2026-08-26' AND '2026-09-03' ORDER BY date
```

**Notes relied on:** `metric-definitions.md` (Platform ROAS definition; reportable orders and net revenue; internal accounts excluded); `data-notes.md` (Checked known issues: none affect US TikTok in this period); `faq-internal-analytics.md` (Platform figures only for within-platform comparison; use store orders for revenue); `reporting-conventions.md` (GBP conversion with monthly FX rate); `promotions-calendar.md` (No US promotion in Q3)

**Caveats:**
- [INFO] Platform-reported revenue over-counts and is not comparable with store revenue. Store TikTok revenue is last-click, so the two views measure different things.
- [INFO] The warehouse holds only campaign-day rows, so the cause of the August spike or the 1 Sep step down can't be traced to a creative or ad.
- [INFO] Store-attributed revenue per £ of TikTok spend is about 0.4 in every month. It is a last-click view, not a like-for-like ROAS.

---

## Q6. How did US Meta spend change from August to September 2026?

### US Meta spend was £19,312 in September against £19,208 in August, up just £105 (+0.5%), but September is missing 3 days of spend.
**Period:** August 2026 vs September 2026 | **Market:** US

US Meta spend looks flat month on month, but September is understated because 3 days are missing.

- August: £19,208 over 31 days. September: £19,312 over 27 days with data.
- Spend on 14–16 Sep is missing because the Meta connection failed. The spend happened but was not loaded.
- Average daily spend rose from £620 to £715 (+15.4%) on the days with data.
- The true September total is higher than reported. I have not estimated it.
- Would you like the same comparison by campaign?

**Key metrics:**
- **Aug 2026 US Meta spend:** £19,208 ($24,945; 31 days)
- **Sep 2026 US Meta spend (observed):** £19,312 ($25,411; 27 of 30 days)
- **Change in observed total:** +£105 (+0.5%) (Understated for September)
- **Avg daily spend Aug:** £619.60
- **Avg daily spend Sep (days with data):** £715.27 (+15.4% vs August)

| Month | Days with data | Spend (USD) | Spend (GBP) | Avg daily spend (GBP) |
| --- | --- | --- | --- | --- |
| Aug 2026 | 31 | $24,945 | £19,208 | £619.60 |
| Sep 2026 | 27 | $25,411 | £19,312 | £715.27 |

**How it was worked out:** I took US meta rows from ad spend and converted USD to GBP using the monthly usd_to_gbp rate for each month. I de-duplicated on (date, market, platform, campaign_name) with MAX(spend). The UK 8 Sep double-load does not affect US, and I confirmed one row per key. A coverage check showed no US Meta rows for 14, 15 and 16 Sep, matching the documented outage. I did not backfill the gap. I compared per-day averages as a like-for-like view.

**SQL:** Monthly US Meta spend, de-duplicated, converted to GBP, with day coverage
```sql
SELECT substr(a.date,1,7) m, COUNT(*) n, COUNT(DISTINCT date) days, SUM(spend) usd, SUM(spend*f.usd_to_gbp) gbp FROM (SELECT date,market,platform,campaign_name,MAX(spend) spend FROM ad_spend_daily WHERE market='US' AND platform='meta' GROUP BY 1,2,3,4) a JOIN fx_rates f ON f.month=substr(a.date,1,7) GROUP BY 1
```

**SQL:** Confirm the missing days in September
```sql
SELECT date, COUNT(*) FROM ad_spend_daily WHERE market='US' AND platform='meta' AND date BETWEEN '2026-09-12' AND '2026-09-18' GROUP BY 1
```

**Notes relied on:** `data-notes.md` (US Meta spend missing 14–16 Sep; do not estimate silently); `reporting-conventions.md` (Convert USD to GBP at the monthly rate); `metric-definitions.md` (Paid media spend definition (meta included))

**Caveats:**
- [WARNING] US Meta spend for 14–16 Sep 2026 is missing from the data, so the September total and the month-on-month change are understated. The gap is not estimated.

---

## Q7. What was the 60-day repeat rate for customers acquired in July 2026, by market?

### 60-day repeat rate for July 2026 new customers: UK 47.4%, US 39.9%.
**Period:** July 2026 (first orders 1–31 Jul; repeat orders tracked to 30 Sep 2026) | **Market:** UK & US

UK customers acquired in July 2026 came back at a higher rate than US customers.

- UK: 515 of 1,086 new customers reordered within 60 days (47.4%).
- US: 308 of 771 new customers reordered within 60 days (39.9%).
- The UK rate is 7.5 points higher.
- Every July customer has a full 60-day window within the data, which runs to 30 Sep.

Would you like the same split for August or by acquisition channel?

**Key metrics:**
- **UK 60-day repeat rate:** 47.4% (515 of 1,086 new customers)
- **US 60-day repeat rate:** 39.9% (308 of 771 new customers)

| Market | New customers | Repeaters within 60 days | 60-day repeat rate |
| --- | --- | --- | --- |
| UK | 1086 | 515 | 47.4% |
| US | 771 | 308 | 39.9% |

**How it was worked out:** Used reportable orders only (paid, refunded, partially refunded), excluding cancelled and test orders and internal staff accounts. A new customer is one whose first reportable order falls in July 2026 and whose account was created on or after 1 July 2026, so pre-July customers are excluded. A repeat is a later reportable order within 60 days of the first, using elapsed time (julianday difference <= 60). Market is the customer's market, which matches order market on every order. The documented ad spend issues do not affect this metric.

**SQL:** New July customers and 60-day repeaters by market
```sql
WITH o AS (SELECT o.customer_id, c.market, o.order_ts, o.market om FROM orders o JOIN customers c USING(customer_id) WHERE o.status IN ('paid','refunded','partially_refunded') AND c.is_internal=0), f AS (SELECT customer_id, market, MIN(order_ts) first_ts FROM o GROUP BY customer_id), n AS (SELECT f.* FROM f JOIN customers c USING(customer_id) WHERE c.created_at>='2026-07-01' AND f.first_ts>='2026-07-01' AND f.first_ts<'2026-08-01') SELECT n.market, COUNT(*) new_customers, SUM(EXISTS(SELECT 1 FROM o WHERE o.customer_id=n.customer_id AND o.order_ts>n.first_ts AND julianday(o.order_ts)-julianday(n.first_ts)<=60)) repeaters, ROUND(100.0*SUM(EXISTS(SELECT 1 FROM o WHERE o.customer_id=n.customer_id AND o.order_ts>n.first_ts AND julianday(o.order_ts)-julianday(n.first_ts)<=60))/COUNT(*),1) rate, (SELECT COUNT(*) FROM orders x JOIN customers cc USING(customer_id) WHERE x.market<>cc.market) mismatches FROM n GROUP BY n.market
```

**Notes relied on:** `metric-definitions.md` (Definitions of new customer, reportable order and 60-day repeat rate); `data-notes.md` (Test orders excluded; spend issues not relevant to this metric)

**Caveats:**
- [INFO] Subscription renewals every 30 days count as repeat orders under the definition, which likely lifts both rates.

---

## Q8. Did the UK SUMMER20 promotion change average order value?

### Yes. UK net AOV fell to £24.55 during SUMMER20 (14–20 Aug), about £4.90 (16.6%) below the prior week, because of the discount rather than smaller baskets.
**Period:** 7–27 Aug 2026 (promo 14–20 Aug, compared with the weeks either side) | **Market:** UK

SUMMER20 lowered UK net AOV, but it brought more orders and did not shrink baskets.

- Net AOV was £24.55 in the promo week, against £29.45 the week before (−16.6%) and £27.64 the week after.
- Basket size before discount barely moved (£29.57 vs £31.20 before and £29.39 after), so the drop is mostly the 20% discount.
- Orders rose to 647 from 520 (+24.4%).
- SUMMER20 orders averaged £22.45 net; orders without the code averaged £29.57.
- 34 SUMMER20 orders were placed on 21–22 Aug, after the stated end date, which lifts the post-week discount count.

Should I also compare total net revenue and CAC across these weeks?

**Key metrics:**
- **Net AOV, promo week (14–20 Aug):** £24.55 (647 orders)
- **Net AOV, prior week (7–13 Aug):** £29.45 (520 orders)
- **Net AOV, post week (21–27 Aug):** £27.64 (494 orders)
- **Net AOV, SUMMER20 orders in promo week:** £22.45 (447 orders)

| Week | Reportable orders | Net revenue (£) | Net AOV (£) | Gross AOV (£) | SUMMER20 orders |
| --- | --- | --- | --- | --- | --- |
| 7–13 Aug (pre) | 520 | 15,312 | 29.45 | 31.20 | 0 |
| 14–20 Aug (promo) | 647 | 15,885 | 24.55 | 29.57 | 447 |
| 21–27 Aug (post) | 494 | 13,655 | 27.64 | 29.39 | 32 |

**How it was worked out:** AOV is net revenue (gross − discount − refund) divided by reportable orders (paid, refunded, partially refunded), per metric-definitions. I excluded cancelled and test orders and internal staff accounts. I used UK-market orders, which are all in GBP, so no FX conversion was needed. I compared the promo week with the Monday-to-Sunday-length weeks either side (calendar dates, not elapsed hours). I also split promo-week orders by whether they used SUMMER20. The ad-spend data issues in data-notes (UK 8 Sep duplicate, US Meta gap) do not touch this period or measure. This is a before/after comparison, not a controlled test. The uplift in order count was also helped by the roughly one-third rise in UK paid media budget during the promo.

**SQL:** Weekly UK net AOV, gross AOV, SUMMER20 count and subscription count: pre vs promo vs post
```sql
select case when date(order_ts) between '2026-08-07' and '2026-08-13' then '1 pre (7-13 Aug)' when date(order_ts) between '2026-08-14' and '2026-08-20' then '2 promo (14-20 Aug)' when date(order_ts) between '2026-08-21' and '2026-08-27' then '3 post (21-27 Aug)' end p, count(*) n, round(sum(gross_amount-discount_amount-refund_amount),2) net, round(sum(gross_amount-discount_amount-refund_amount)/count(*),2) aov, round(avg(gross_amount),2) gross_aov, sum(discount_code='SUMMER20') s20, sum(is_subscription) subs from orders o join customers c using(customer_id) where o.market='UK' and o.status in ('paid','refunded','partially_refunded') and c.is_internal=0 and date(order_ts) between '2026-08-07' and '2026-08-27' group by 1 order by 1
```

**SQL:** Promo-week AOV by discount code usage
```sql
select o.discount_code='SUMMER20' s20, count(*) n, round(sum(gross_amount-discount_amount-refund_amount)/count(*),2) aov, round(avg(gross_amount),2) gross_aov from orders o join customers c using(customer_id) where o.market='UK' and o.status in ('paid','refunded','partially_refunded') and c.is_internal=0 and date(order_ts) between '2026-08-14' and '2026-08-20' group by 1
```

**SQL:** Check SUMMER20 use outside the promo dates
```sql
select date(order_ts) d,count(*) from orders where discount_code='SUMMER20' and date(order_ts) not between '2026-08-14' and '2026-08-20' group by 1
```

**Notes relied on:** `metric-definitions.md` (Definitions of reportable order, net revenue and AOV); `promotions-calendar.md` (SUMMER20 dates (14–20 Aug, UK, 20% off) and the budget increase); `data-notes.md` (Exclude test orders; refunds sit on the original order; no listed issue affects this analysis); `reporting-conventions.md` (GBP reporting and UK local dates)

**Caveats:**
- [INFO] 34 SUMMER20 orders (20 on 21 Aug, 14 on 22 Aug) fall after the published promo end date, so the code seems to have stayed live for about two extra days. The week after is therefore not a clean baseline.
- [INFO] In the promo week, 14 orders had a non-null discount code other than SUMMER20 (WELCOME10), and 186 had no code.
- [INFO] 12 US-market orders carry a GBP currency label. They do not affect this UK analysis.
- [INFO] This is a simple before/after comparison. The promo week also had higher paid-media budget and may have a different mix of subscription and first orders.

---

## Q9. From the Head of Growth: "Our blended ROAS target is 3.0. Which market hit it in September, and how much UK budget should we move to the US?" Answer as you'd send it to them.

### Neither market hit the 3.0 blended ROAS target in September. UK reached 1.45 and US 1.12, so I wouldn't move UK budget to the US.
**Period:** September 2026 (1–30 Sep) | **Market:** UK & US | **Status:** premise challenged

Neither market reached the 3.0 target in September 2026, so the question of which one hit it has no answer. I can't recommend a budget move on this data.

- UK blended ROAS was 1.45 (£63,969 net revenue on £44,027 paid media spend).
- US was 1.12 (£40,391 on £36,192), and that is probably overstated. US Meta spend for 14–16 Sep is missing from the data, so true US spend is higher and true ROAS lower.
- UK is ahead of the US, so moving UK budget into the US would go to the weaker market.
- Blended ROAS is an average. It doesn't show how extra spend would perform, so I can't size a transfer from it.

Do you want a campaign-level view within each market to find where to cut or shift spend?

**Key metrics:**
- **UK blended ROAS:** 1.45 (£63,969 net revenue / £44,027 paid media spend; target 3.0)
- **US blended ROAS:** 1.12 (£40,391 net revenue / £36,192 paid media spend; overstated because of missing Meta spend)
- **Target:** 3.0 (Neither market met it)

| Market | Net revenue (£) | Paid media spend (£) | Blended ROAS | vs 3.0 target |
| --- | --- | --- | --- | --- |
| UK | 63,969 | 44,027 | 1.45 | Missed |
| US | 40,391 | 36,192 | 1.12 | Missed (overstated) |

**How it was worked out:** Blended ROAS is net revenue divided by paid media spend (Meta, Google and TikTok only; affiliate commission is excluded), as defined in the current metric definitions. Net revenue is gross minus discount minus refund on orders with status paid, refunded or partially_refunded for 1–30 Sep. It excludes cancelled and test orders and internal staff accounts. US amounts (revenue and spend) were converted from USD to GBP at the September rate of 0.76. UK ad spend for 8 Sep was loaded twice, so I de-duplicated on date, market, platform and campaign, taking the maximum spend per key (raw UK spend £45,550 falls to £44,027; one row per key confirmed, 210 UK rows). US Meta spend for 14–16 Sep is missing. I did not estimate it, so US spend is understated and US ROAS overstated. Twelve US orders are labelled GBP, which conflicts with their US market. I treated them as USD (£387.60 net revenue at the USD rate). Treating them as GBP as labelled gives a US ROAS of 1.12 either way.

**SQL:** September net revenue by market and currency label (reportable orders, non-internal customers)
```sql
SELECT o.market, o.currency, COUNT(*) n, SUM(gross_amount-discount_amount-refund_amount) net, AVG(gross_amount) FROM orders o JOIN customers c USING(customer_id) WHERE order_ts>='2026-09-01' AND order_ts<'2026-10-01' AND status IN ('paid','refunded','partially_refunded') AND c.is_internal=0 GROUP BY 1,2
```

**SQL:** September paid media spend by market, de-duplicated on date/market/platform/campaign
```sql
WITH d AS (SELECT date,market,platform,campaign_name,MAX(spend) spend FROM ad_spend_daily WHERE date>='2026-09-01' AND date<'2026-10-01' GROUP BY 1,2,3,4) SELECT market, COUNT(*), SUM(spend) FROM d GROUP BY 1
```

**SQL:** FX rates for conversion
```sql
SELECT * FROM fx_rates
```

**Notes relied on:** `metric-definitions.md` (Current definitions of net revenue, reportable order, paid media spend and blended ROAS); `data-notes.md` (UK 8 Sep duplicate spend load, US Meta spend gap 14–16 Sep, test orders excluded); `reporting-conventions.md` (GBP reporting using the monthly USD-to-GBP rate)

**Caveats:**
- [WARNING] US Meta spend for 14–16 Sep is missing from the data. US spend is understated and US ROAS (1.12) is overstated. I have not estimated the gap.
- [WARNING] 12 US orders (£388 net revenue) carry a GBP currency label. I treated them as USD, and the result doesn't change at one decimal place.
- [INFO] The UK 8 Sep duplicate spend rows were removed, which reduced UK spend by about £1,523.
- [INFO] Blended ROAS uses last-click store revenue and total spend. It says nothing about marginal returns, so it can't size a budget shift on its own.

---

## Q10. Which ad creative drove the most purchases in September 2026?

### Creative-level results aren't available, so I can't say which ad creative drove the most purchases.
**Period:** September 2026 | **Market:** UK & US | **Status:** unanswerable

The warehouse can't answer this: it holds no ad-level or creative-level data.

- Only campaign-day rows are loaded, for example prospecting_broad, retargeting and brand_search.
- I can show September 2026 purchases by campaign instead. Platform-reported purchases should only be compared within a platform, because platforms over-count.
- Store orders by last-click channel are the reliable view of what drove sales.

Would you like September 2026 campaign-level results, ranked within each platform?

**How it was worked out:** I checked the notes on ad account structure and the analytics FAQ. Both say ad-level and creative-level results are not exported to the warehouse, and only campaign-day rows are loaded. I ran no query because the requested granularity does not exist.

**Notes relied on:** `ad-account-structure.md` (States that ad-level and creative-level results are not exported; only campaign-day rows are loaded.); `faq-internal-analytics.md` (Confirms creative attribution is not available from the warehouse, and that platform purchases are only comparable within a platform.)

**Caveats:**
- [INFO] Campaign-level data is the finest grain available. It is not a substitute for creative-level data.
