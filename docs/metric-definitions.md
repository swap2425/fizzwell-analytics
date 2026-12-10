# Metric definitions (v2, current)

Owner: Growth Analytics. Effective 1 July 2026. Replaces metric-definitions-v1.

- **Reportable order**: an order whose `status` is `paid`, `refunded` or `partially_refunded`. Orders with status `cancelled` or `test` are never reported.
- **Net revenue**: for reportable orders, `gross_amount - discount_amount - refund_amount`. Report in GBP (see reporting-conventions).
- **AOV (average order value)**: net revenue divided by the number of reportable orders.
- **New customer**: a customer counts as new in the period that holds their first reportable order. Customers with `created_at` before 1 July 2026 ordered before this data starts, so they are never new, even if their first order in the data falls in the period. Internal staff accounts (`customers.is_internal = 1`) are never customers.
- **Paid media spend**: spend on meta, google and tiktok from `ad_spend_daily`. Affiliate commission is *not* paid media.
- **CAC (customer acquisition cost)**: paid media spend divided by new customers, same market and period.
- **Platform ROAS**: `platform_revenue / spend`, as reported by each ad platform. Platforms over-count; never add platform revenue across platforms.
- **Blended ROAS**: net revenue divided by paid media spend.
- **Subscription share**: reportable orders with `is_subscription = 1` divided by all reportable orders.
- **60-day repeat rate**: of the new customers in a period, the share with a second reportable order within 60 days of their first.
