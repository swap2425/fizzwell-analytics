"""Independent read-only SQL verification for Fizzwell brief and unseen metrics."""

from __future__ import annotations

from typing import Any

from fizzwell.mcp_server.db import query_sql

# Offline oracle, not the agent path: same read-only connection, but a looser time limit so a busy machine
# doesn't turn a ground-truth query into a flaky test failure.
_TIMEOUT_S = 30.0


def _one(sql: str) -> Any:
    res = query_sql(sql, timeout_s=_TIMEOUT_S)
    if "error" in res:
        raise RuntimeError(res["error"])
    return res["rows"][0][0]


def _rows(sql: str) -> list[list[Any]]:
    res = query_sql(sql, max_rows=1000, timeout_s=_TIMEOUT_S)
    if "error" in res:
        raise RuntimeError(res["error"])
    return res["rows"]


_LTV_WINDOWS = {
    "elapsed": "julianday(o.order_ts) - julianday(co.first_ts) <= 60.0",
    "datetime_norm": "datetime(o.order_ts) <= datetime(co.first_ts, '+60 days')",
    "calendar": "date(o.order_ts) <= date(co.first_ts, '+60 days')",
}


def _uk_jul_ltv(window: str) -> dict[str, dict[str, float]]:
    """UK Jul-2026 cohort 60-day LTV by first-order subscription flag; `window` keys _LTV_WINDOWS."""
    rows = _rows(
            """
            WITH ranked AS (
                SELECT
                    o.customer_id,
                    o.order_ts,
                    o.is_subscription,
                    ROW_NUMBER() OVER (PARTITION BY o.customer_id ORDER BY o.order_ts, o.order_id) AS rn
                FROM orders o
                JOIN customers c ON o.customer_id = c.customer_id
                WHERE o.market = 'UK'
                  AND c.is_internal = 0
                  AND c.created_at >= '2026-07-01'
                  AND o.status IN ('paid', 'refunded', 'partially_refunded')
            ),
            cohort AS (
                SELECT customer_id, order_ts AS first_ts, is_subscription AS first_sub
                FROM ranked
                WHERE rn = 1 AND first_ts >= '2026-07-01' AND first_ts < '2026-08-01'
            ),
            cust_ltv AS (
                SELECT
                    co.customer_id,
                    co.first_sub,
                    SUM(o.gross_amount - o.discount_amount - o.refund_amount) AS rev_60d
                FROM cohort co
                JOIN orders o ON o.customer_id = co.customer_id
                WHERE o.status IN ('paid', 'refunded', 'partially_refunded')
                  AND {window}
                GROUP BY co.customer_id, co.first_sub
            )
            SELECT first_sub, COUNT(*), ROUND(AVG(rev_60d), 2)
            FROM cust_ltv
            GROUP BY first_sub
            ORDER BY first_sub
            """.replace("{window}", _LTV_WINDOWS[window])
    )
    return {
        ("sub" if int(r[0]) == 1 else "one_off"): {
            "customers": int(r[1]),
            "ltv_60d_gbp": round(float(r[2]), 2),
        }
        for r in rows
    }


def compute_ground_truth() -> dict[str, Any]:
    """Compute reference metrics dynamically from fizzwell.db using v2 definitions."""
    # Q1: New customers in Sep 2026 by market
    q1_rows = _rows(
        """
        WITH first_orders AS (
            SELECT
                o.customer_id,
                o.market,
                MIN(substr(o.order_ts, 1, 10)) AS first_order_date
            FROM orders o
            JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.status IN ('paid', 'refunded', 'partially_refunded')
              AND c.is_internal = 0
              AND c.created_at >= '2026-07-01'
            GROUP BY o.customer_id, o.market
        )
        SELECT market, COUNT(*) AS new_customers
        FROM first_orders
        WHERE first_order_date >= '2026-09-01' AND first_order_date < '2026-10-01'
        GROUP BY market
        ORDER BY market
        """
    )
    new_cust_sep = {r[0]: r[1] for r in q1_rows}

    # Q2: UK CAC in Sep 2026 (deduped on date, market, platform, campaign_name; paid media only)
    uk_spend_sep = _one(
        """
        WITH dedup AS (
            SELECT date, market, platform, campaign_name, MIN(spend) AS spend
            FROM ad_spend_daily
            WHERE market = 'UK' AND date >= '2026-09-01' AND date < '2026-10-01'
            GROUP BY date, market, platform, campaign_name
        )
        SELECT ROUND(SUM(spend), 2) FROM dedup
        """
    )
    uk_cac_sep = round(uk_spend_sep / new_cust_sep["UK"], 2)

    # Q3: US platform ROAS in Aug 2026
    q3_rows = _rows(
        """
        SELECT
            platform,
            ROUND(SUM(spend), 2) AS spend_usd,
            ROUND(SUM(platform_revenue), 2) AS rev_usd,
            ROUND(SUM(platform_revenue) / SUM(spend), 2) AS roas
        FROM ad_spend_daily
        WHERE market = 'US' AND date >= '2026-08-01' AND date < '2026-09-01'
        GROUP BY platform
        ORDER BY roas DESC
        """
    )
    us_aug_platform_roas = {r[0]: {"spend_usd": r[1], "rev_usd": r[2], "roas": r[3]} for r in q3_rows}

    # Q4: UK subscription share Jul -> Sep 2026
    q4_rows = _rows(
        """
        SELECT
            substr(order_ts, 1, 7) AS month,
            COUNT(*) AS orders,
            SUM(is_subscription) AS sub_orders,
            ROUND(100.0 * SUM(is_subscription) / COUNT(*), 1) AS sub_share_pct
        FROM orders
        WHERE market = 'UK' AND status IN ('paid', 'refunded', 'partially_refunded')
        GROUP BY month
        ORDER BY month
        """
    )
    uk_sub_share = {r[0]: {"orders": r[1], "sub_orders": r[2], "pct": r[3]} for r in q4_rows}

    # Q6: US Meta spend Aug vs Sep 2026 in GBP
    q6_rows = _rows(
        """
        SELECT
            substr(a.date, 1, 7) AS month,
            COUNT(DISTINCT a.date) AS days_present,
            ROUND(SUM(a.spend), 2) AS spend_usd,
            ROUND(SUM(a.spend * f.usd_to_gbp), 2) AS spend_gbp
        FROM ad_spend_daily a
        JOIN fx_rates f ON substr(a.date, 1, 7) = f.month
        WHERE a.market = 'US' AND a.platform = 'meta'
          AND a.date >= '2026-08-01' AND a.date < '2026-10-01'
        GROUP BY month
        ORDER BY month
        """
    )
    us_meta_spend = {
        r[0]: {"days": r[1], "spend_usd": r[2], "spend_gbp": r[3]} for r in q6_rows
    }

    # Q7: 60-day repeat rate for July 2026 new-customer cohort, by market
    q7_rows = _rows(
        """
        WITH rep_orders AS (
            SELECT o.customer_id, o.market, o.order_ts
            FROM orders o
            JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.status IN ('paid', 'refunded', 'partially_refunded')
              AND c.is_internal = 0
        ),
        first_ord AS (
            SELECT
                r.customer_id,
                r.market,
                MIN(r.order_ts) AS first_ts,
                c.created_at
            FROM rep_orders r
            JOIN customers c ON r.customer_id = c.customer_id
            GROUP BY r.customer_id, r.market
        ),
        july_cohort AS (
            SELECT customer_id, market, first_ts
            FROM first_ord
            WHERE created_at >= '2026-07-01'
              AND first_ts >= '2026-07-01' AND first_ts < '2026-08-01'
        ),
        with_repeat AS (
            SELECT
                j.market,
                j.customer_id,
                EXISTS (
                    SELECT 1 FROM rep_orders r2
                    WHERE r2.customer_id = j.customer_id
                      AND r2.order_ts > j.first_ts
                      AND julianday(r2.order_ts) - julianday(j.first_ts) <= 60.0
                ) AS repeated_60d
            FROM july_cohort j
        )
        SELECT
            market,
            COUNT(*) AS cohort_size,
            SUM(repeated_60d) AS repeaters,
            ROUND(100.0 * SUM(repeated_60d) / COUNT(*), 1) AS repeat_rate_pct
        FROM with_repeat
        GROUP BY market
        ORDER BY market
        """
    )
    repeat_60d_jul = {
        r[0]: {"cohort": r[1], "repeaters": r[2], "pct": r[3]} for r in q7_rows
    }

    # Q8: UK SUMMER20 (14-20 Aug 2026) AOV vs non-promo UK Aug
    q8_rows = _rows(
        """
        SELECT
            CASE
                WHEN substr(order_ts, 1, 10) BETWEEN '2026-08-14' AND '2026-08-20' THEN 'summer20_window'
                ELSE 'rest_of_aug'
            END AS period_bucket,
            COUNT(*) AS orders,
            ROUND(SUM(gross_amount - discount_amount - refund_amount), 2) AS net_rev_gbp,
            ROUND(AVG(gross_amount - discount_amount - refund_amount), 2) AS aov_gbp
        FROM orders
        WHERE market = 'UK'
          AND status IN ('paid', 'refunded', 'partially_refunded')
          AND order_ts >= '2026-08-01' AND order_ts < '2026-09-01'
        GROUP BY period_bucket
        """
    )
    uk_summer20_aov = {
        r[0]: {"orders": r[1], "net_rev_gbp": r[2], "aov_gbp": r[3]} for r in q8_rows
    }

    # Q9: September 2026 blended ROAS by market (GBP, deduped spend; note US GBP-mislabeled orders)
    sep_rev_rows = _rows(
        """
        SELECT
            o.market,
            -- All 17 order lines on the 12 US currency='GBP' orders match list_price_usd (0 match list_price_gbp)
            ROUND(SUM((o.gross_amount - o.discount_amount - o.refund_amount) *
                CASE WHEN o.market = 'US' THEN f.usd_to_gbp ELSE 1.0 END), 2) AS net_rev_gbp
        FROM orders o
        JOIN fx_rates f ON substr(o.order_ts, 1, 7) = f.month
        WHERE o.status IN ('paid', 'refunded', 'partially_refunded')
          AND o.order_ts >= '2026-09-01' AND o.order_ts < '2026-10-01'
        GROUP BY o.market
        ORDER BY o.market
        """
    )
    sep_spend_rows = _rows(
        """
        WITH dedup AS (
            SELECT date, market, platform, campaign_name, currency, MIN(spend) AS spend
            FROM ad_spend_daily
            WHERE date >= '2026-09-01' AND date < '2026-10-01'
            GROUP BY date, market, platform, campaign_name, currency
        )
        SELECT
            d.market,
            ROUND(SUM(d.spend * CASE WHEN d.currency = 'USD' THEN f.usd_to_gbp ELSE 1.0 END), 2) AS spend_gbp
        FROM dedup d
        JOIN fx_rates f ON substr(d.date, 1, 7) = f.month
        GROUP BY d.market
        ORDER BY d.market
        """
    )
    sep_rev = {r[0]: r[1] for r in sep_rev_rows}
    sep_spend = {r[0]: r[1] for r in sep_spend_rows}
    blended_roas_sep = {
        m: {
            "net_rev_gbp": sep_rev[m],
            "spend_gbp": sep_spend[m],
            "blended_roas": round(sep_rev[m] / sep_spend[m], 3),
        }
        for m in ("UK", "US")
    }

    # Unseen / holdout reference metrics
    top_flavour_q3 = _rows(
        """
        SELECT
            p.flavour,
            SUM(ol.quantity) AS units,
            -- All 17 order lines on the 12 US currency='GBP' orders match list_price_usd (0 match list_price_gbp)
            ROUND(SUM(ol.quantity * ol.unit_price * CASE WHEN o.market = 'US' THEN f.usd_to_gbp ELSE 1.0 END), 2) AS gross_line_gbp
        FROM order_lines ol
        JOIN orders o ON ol.order_id = o.order_id
        JOIN products p ON ol.sku = p.sku
        JOIN fx_rates f ON substr(o.order_ts, 1, 7) = f.month
        WHERE o.status IN ('paid', 'refunded', 'partially_refunded')
        GROUP BY p.flavour
        ORDER BY gross_line_gbp DESC
        """
    )
    affiliate_q3_gbp = _rows(
        """
        SELECT
            a.market,
            ROUND(SUM(a.commission * CASE WHEN a.currency = 'USD' THEN f.usd_to_gbp ELSE 1.0 END), 2) AS commission_gbp
        FROM affiliate_commissions a
        JOIN fx_rates f ON a.month = f.month
        GROUP BY a.market
        ORDER BY a.market
        """
    )
    welcome10_q3 = _one(
        """
        SELECT COUNT(*)
        FROM orders
        WHERE discount_code = 'WELCOME10'
          AND status IN ('paid', 'refunded', 'partially_refunded')
        """
    )
    sub_vs_oneoff_aov_uk_sep = _rows(
        """
        SELECT
            is_subscription,
            COUNT(*) AS orders,
            ROUND(AVG(gross_amount - discount_amount - refund_amount), 2) AS aov_gbp
        FROM orders
        WHERE market = 'UK'
          AND status IN ('paid', 'refunded', 'partially_refunded')
          AND order_ts >= '2026-09-01' AND order_ts < '2026-10-01'
        GROUP BY is_subscription
        ORDER BY is_subscription
        """
    )

    us_non_usd_orders = _one(
        """
        SELECT COUNT(*)
        FROM orders
        WHERE market = 'US' AND currency != 'USD'
        """
    )

    uk_q3_paid_spend = _one(
        """
        WITH dedup AS (
            SELECT date, market, platform, campaign_name, MIN(spend) AS spend
            FROM ad_spend_daily
            WHERE market = 'UK' AND date >= '2026-07-01' AND date < '2026-10-01'
            GROUP BY date, market, platform, campaign_name
        )
        SELECT ROUND(SUM(spend), 2) FROM dedup
        """
    )
    uk_q3_affiliate = _one(
        """
        SELECT ROUND(SUM(commission), 2)
        FROM affiliate_commissions
        WHERE market = 'UK'
        """
    )
    us_sep_google_platform_purch = _one(
        """
        SELECT SUM(platform_purchases)
        FROM ad_spend_daily
        WHERE market = 'US' AND platform = 'google'
          AND date >= '2026-09-01' AND date < '2026-10-01'
        """
    )
    us_sep_google_store_orders = _one(
        """
        SELECT COUNT(*)
        FROM orders o
        JOIN customers c ON o.customer_id = c.customer_id
        WHERE o.market = 'US'
          AND o.attributed_channel = 'google'
          AND o.status IN ('paid', 'refunded', 'partially_refunded')
          AND c.is_internal = 0
          AND o.order_ts >= '2026-09-01' AND o.order_ts < '2026-10-01'
        """
    )

    # --- Stress suite dynamic ground truth ---
    stress_fx_rates = {
        r[0]: round(float(r[1]), 4)
        for r in _rows(
            """
            SELECT month, usd_to_gbp
            FROM fx_rates
            WHERE month IN ('2026-07', '2026-08', '2026-09')
            ORDER BY month
            """
        )
    }
    stress_q3_refund_rate = {
        r[0]: {
            "reportable_orders": int(r[1]),
            "refunded_orders": int(r[2]),
            "refund_rate_pct": round(100.0 * r[2] / r[1], 1),
            "refunded_gbp": round(float(r[3]), 2),
        }
        for r in _rows(
            """
            SELECT
                o.market,
                COUNT(*) AS reportable,
                SUM(CASE WHEN o.status IN ('refunded', 'partially_refunded') THEN 1 ELSE 0 END) AS refunded,
                ROUND(SUM(o.refund_amount * CASE WHEN o.currency = 'USD' THEN fx.usd_to_gbp ELSE 1.0 END), 2) AS refunded_gbp
            FROM orders o
            JOIN customers c ON o.customer_id = c.customer_id
            JOIN fx_rates fx ON strftime('%Y-%m', o.order_ts) = fx.month
            WHERE c.is_internal = 0
              AND o.status IN ('paid', 'refunded', 'partially_refunded')
              AND o.order_ts >= '2026-07-01' AND o.order_ts < '2026-10-01'
            GROUP BY o.market
            """
        )
    }
    stress_uk_sep_weekly_net_rev = {
        r[0]: round(float(r[1]), 2)
        for r in _rows(
            """
            SELECT
                CASE
                    WHEN date(o.order_ts) BETWEEN '2026-09-07' AND '2026-09-13' THEN '2026-09-07..13'
                    WHEN date(o.order_ts) BETWEEN '2026-09-14' AND '2026-09-20' THEN '2026-09-14..20'
                    WHEN date(o.order_ts) BETWEEN '2026-09-21' AND '2026-09-27' THEN '2026-09-21..27'
                END AS wk,
                ROUND(SUM(o.gross_amount - o.discount_amount - o.refund_amount), 2)
            FROM orders o
            JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.market = 'UK'
              AND c.is_internal = 0
              AND o.status IN ('paid', 'refunded', 'partially_refunded')
              AND date(o.order_ts) BETWEEN '2026-09-07' AND '2026-09-27'
            GROUP BY wk
            ORDER BY wk
            """
        )
    }
    stress_uk_aug_google_roas = {
        r[0]: round(float(r[1]), 2)
        for r in _rows(
            """
            WITH dedup AS (
                SELECT date, market, platform, campaign_name,
                       MIN(spend) AS spend, MIN(platform_revenue) AS platform_revenue
                FROM ad_spend_daily
                WHERE market = 'UK' AND platform = 'google'
                  AND date >= '2026-08-01' AND date < '2026-09-01'
                GROUP BY date, market, platform, campaign_name
            )
            SELECT
                campaign_name,
                ROUND(SUM(platform_revenue) / SUM(spend), 2)
            FROM dedup
            GROUP BY campaign_name
            ORDER BY campaign_name
            """
        )
    }
    top_sku_row = _rows(
        """
        SELECT ol.sku, p.flavour, p.pack_size, SUM(ol.quantity) AS units
        FROM order_lines ol
        JOIN orders o ON ol.order_id = o.order_id
        JOIN customers c ON o.customer_id = c.customer_id
        JOIN products p ON ol.sku = p.sku
        WHERE o.market = 'US'
          AND c.is_internal = 0
          AND o.status IN ('paid', 'refunded', 'partially_refunded')
          AND o.order_ts >= '2026-09-01' AND o.order_ts < '2026-10-01'
        GROUP BY ol.sku, p.flavour, p.pack_size
        ORDER BY units DESC
        LIMIT 1
        """
    )[0]
    stress_us_sep_top_sku = {
        "sku": top_sku_row[0],
        "flavour": top_sku_row[1],
        "pack_size": int(top_sku_row[2]),
        "units": int(top_sku_row[3]),
    }
    stress_aug_30d_repeat = {
        r[0]: {
            "cohort": int(r[1]),
            "repeaters": int(r[2]),
            "repeat_rate_pct": round(100.0 * r[2] / r[1], 1),
        }
        for r in _rows(
            """
            WITH first_orders AS (
                SELECT
                    o.customer_id,
                    o.market,
                    MIN(o.order_ts) AS first_ts
                FROM orders o
                JOIN customers c ON o.customer_id = c.customer_id
                WHERE c.is_internal = 0
                  AND c.created_at >= '2026-07-01'
                  AND o.status IN ('paid', 'refunded', 'partially_refunded')
                GROUP BY o.customer_id, o.market
            ),
            aug_cohort AS (
                SELECT customer_id, market, first_ts
                FROM first_orders
                WHERE first_ts >= '2026-08-01' AND first_ts < '2026-09-01'
            ),
            repeaters AS (
                SELECT DISTINCT a.customer_id, a.market
                FROM aug_cohort a
                JOIN orders o ON o.customer_id = a.customer_id
                WHERE o.status IN ('paid', 'refunded', 'partially_refunded')
                  AND o.order_ts > a.first_ts
                  AND julianday(o.order_ts) - julianday(a.first_ts) <= 30.0
            )
            SELECT
                a.market,
                COUNT(*) AS cohort_size,
                COUNT(r.customer_id) AS repeaters
            FROM aug_cohort a
            LEFT JOIN repeaters r ON a.customer_id = r.customer_id AND a.market = r.market
            GROUP BY a.market
            """
        )
    }
    stress_uk_monthly_cac = {
        r[0]: round(float(r[1]) / int(r[2]), 2)
        for r in _rows(
            """
            WITH dedup AS (
                SELECT date, market, platform, campaign_name, MIN(spend) AS spend
                FROM ad_spend_daily
                WHERE market = 'UK' AND date >= '2026-07-01' AND date < '2026-10-01'
                GROUP BY date, market, platform, campaign_name
            ),
            spend AS (
                SELECT strftime('%Y-%m', date) AS m, SUM(spend) AS s
                FROM dedup
                GROUP BY m
            ),
            first_orders AS (
                SELECT
                    o.customer_id,
                    MIN(o.order_ts) AS first_ts
                FROM orders o
                JOIN customers c ON o.customer_id = c.customer_id
                WHERE o.market = 'UK'
                  AND c.is_internal = 0
                  AND c.created_at >= '2026-07-01'
                  AND o.status IN ('paid', 'refunded', 'partially_refunded')
                GROUP BY o.customer_id
            ),
            new_cust AS (
                SELECT strftime('%Y-%m', first_ts) AS m, COUNT(*) AS n
                FROM first_orders
                WHERE first_ts >= '2026-07-01' AND first_ts < '2026-10-01'
                GROUP BY m
            )
            SELECT spend.m, spend.s, new_cust.n
            FROM spend JOIN new_cust ON spend.m = new_cust.m
            ORDER BY spend.m
            """
        )
    }
    reconcile_orders = _one(
        """
        WITH line_totals AS (
            SELECT order_id, ROUND(SUM(quantity * unit_price), 2) AS sum_lines
            FROM order_lines
            GROUP BY order_id
        )
        SELECT COUNT(*)
        FROM orders o
        LEFT JOIN line_totals lt ON o.order_id = lt.order_id
        WHERE ABS(ROUND(o.gross_amount, 2) - COALESCE(lt.sum_lines, 0)) > 0.01
        """
    )
    total_orders_checked = _one("SELECT COUNT(*) FROM orders")
    repeated_order_sku_pairs = _one(
        """
        SELECT COUNT(*) FROM (
            SELECT order_id, sku
            FROM order_lines
            GROUP BY order_id, sku
            HAVING COUNT(*) > 1
        )
        """
    )
    stress_order_lines_reconcile = {
        "orders_checked": int(total_orders_checked),
        "mismatches": int(reconcile_orders),
        "repeated_pairs": int(repeated_order_sku_pairs),
    }
    stress_uk_jul_ltv = _uk_jul_ltv("elapsed")
    # Self-check: raw-timestamp text compares ('T' vs ' ') must not skew the oracle.
    assert stress_uk_jul_ltv == _uk_jul_ltv("datetime_norm"), "LTV oracle depends on timestamp format"
    for grp, cal in _uk_jul_ltv("calendar").items():
        stress_uk_jul_ltv[grp]["ltv_60d_calendar_gbp"] = cal["ltv_60d_gbp"]
    us_q3_rev = _one(
        """
        SELECT ROUND(SUM((o.gross_amount - o.discount_amount - o.refund_amount) * fx.usd_to_gbp), 2)
        FROM orders o
        JOIN customers c ON o.customer_id = c.customer_id
        JOIN fx_rates fx ON strftime('%Y-%m', o.order_ts) = fx.month
        WHERE o.market = 'US'
          AND c.is_internal = 0
          AND o.status IN ('paid', 'refunded', 'partially_refunded')
          AND o.order_ts >= '2026-07-01' AND o.order_ts < '2026-10-01'
        """
    )
    us_q3_spend = _one(
        """
        WITH dedup AS (
            SELECT date, market, platform, campaign_name, MIN(spend) AS spend
            FROM ad_spend_daily
            WHERE market = 'US' AND date >= '2026-07-01' AND date < '2026-10-01'
            GROUP BY date, market, platform, campaign_name
        )
        SELECT ROUND(SUM(a.spend * fx.usd_to_gbp), 2)
        FROM dedup a
        JOIN fx_rates fx ON strftime('%Y-%m', a.date) = fx.month
        """
    )
    us_q3_rev_by_currency = _one(
        """
        SELECT ROUND(SUM((o.gross_amount - o.discount_amount - o.refund_amount) * CASE WHEN o.currency = 'USD' THEN fx.usd_to_gbp ELSE 1.0 END), 2)
        FROM orders o
        JOIN customers c ON o.customer_id = c.customer_id
        JOIN fx_rates fx ON strftime('%Y-%m', o.order_ts) = fx.month
        WHERE o.market = 'US'
          AND c.is_internal = 0
          AND o.status IN ('paid', 'refunded', 'partially_refunded')
          AND o.order_ts >= '2026-07-01' AND o.order_ts < '2026-10-01'
        """
    )
    stress_us_q3_blended_roas = {
        "net_rev_gbp": round(float(us_q3_rev), 2),
        "net_rev_gbp_currency_aware": round(float(us_q3_rev_by_currency), 2),
        "spend_gbp": round(float(us_q3_spend), 2),
        "roas": round(float(us_q3_rev) / float(us_q3_spend), 3),
    }
    stress_summer20_outside_window = int(
        _one(
            """
            SELECT COUNT(*)
            FROM orders o
            JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.discount_code = 'SUMMER20'
              AND c.is_internal = 0
              AND o.status IN ('paid', 'refunded', 'partially_refunded')
              AND (date(o.order_ts) < '2026-08-14' OR date(o.order_ts) > '2026-08-20')
            """
        )
    )
    sep_rev = _one(
        """
        SELECT ROUND(SUM((o.gross_amount - o.discount_amount - o.refund_amount) * CASE WHEN o.currency = 'USD' THEN fx.usd_to_gbp ELSE 1.0 END), 2)
        FROM orders o
        JOIN customers c ON o.customer_id = c.customer_id
        JOIN fx_rates fx ON strftime('%Y-%m', o.order_ts) = fx.month
        WHERE c.is_internal = 0
          AND o.status IN ('paid', 'refunded', 'partially_refunded')
          AND o.order_ts >= '2026-09-01' AND o.order_ts < '2026-10-01'
        """
    )
    sep_spend = _one(
        """
        WITH dedup AS (
            SELECT date, market, platform, campaign_name, currency, MIN(spend) AS spend
            FROM ad_spend_daily
            WHERE date >= '2026-09-01' AND date < '2026-10-01'
            GROUP BY date, market, platform, campaign_name, currency
        )
        SELECT ROUND(SUM(a.spend * CASE WHEN a.currency = 'USD' THEN fx.usd_to_gbp ELSE 1.0 END), 2)
        FROM dedup a
        JOIN fx_rates fx ON strftime('%Y-%m', a.date) = fx.month
        """
    )
    stress_sep_blended_roas = round(float(sep_rev) / float(sep_spend), 2)
    stress_q3_paid_spend_gbp = round(
        float(
            _one(
                """
                WITH dedup AS (
                    SELECT date, market, platform, campaign_name, currency, MIN(spend) AS spend
                    FROM ad_spend_daily
                    WHERE date >= '2026-07-01' AND date < '2026-10-01'
                    GROUP BY date, market, platform, campaign_name, currency
                )
                SELECT ROUND(SUM(a.spend * CASE WHEN a.currency = 'USD' THEN fx.usd_to_gbp ELSE 1.0 END), 2)
                FROM dedup a
                JOIN fx_rates fx ON strftime('%Y-%m', a.date) = fx.month
                """
            )
        ),
        2,
    )
    m1_row = _rows(
        """
        WITH dedup AS (
            SELECT date, market, platform, campaign_name,
                   MIN(spend) AS spend, MIN(platform_revenue) AS platform_revenue
            FROM ad_spend_daily
            WHERE market = 'UK' AND platform = 'meta'
              AND date >= '2026-09-01' AND date < '2026-10-01'
            GROUP BY date, market, platform, campaign_name
        )
        SELECT ROUND(SUM(spend), 2), ROUND(SUM(platform_revenue), 2)
        FROM dedup
        """
    )[0]
    m1_campaigns = {
        r[0]: round(float(r[1]), 2)
        for r in _rows(
            """
            WITH dedup AS (
                SELECT date, campaign_name,
                       MIN(spend) AS spend, MIN(platform_revenue) AS platform_revenue
                FROM ad_spend_daily
                WHERE market = 'UK' AND platform = 'meta'
                  AND date >= '2026-09-01' AND date < '2026-10-01'
                GROUP BY date, campaign_name
            )
            SELECT campaign_name, ROUND(SUM(platform_revenue) / SUM(spend), 2)
            FROM dedup
            GROUP BY campaign_name
            ORDER BY campaign_name
            """
        )
    }
    stress_m1_uk_meta_sep = {
        "spend_gbp": round(float(m1_row[0]), 2),
        "platform_rev_gbp": round(float(m1_row[1]), 2),
        "roas": round(float(m1_row[1]) / float(m1_row[0]), 2),
        "campaigns": m1_campaigns,
    }
    us_q3_aff = round(
        float(
            _one(
                """
                SELECT ROUND(SUM(a.commission * fx.usd_to_gbp), 2)
                FROM affiliate_commissions a
                JOIN fx_rates fx ON a.month = fx.month
                WHERE a.market = 'US'
                  AND a.month IN ('2026-07', '2026-08', '2026-09')
                """
            )
        ),
        2,
    )
    stress_m2_us_q3_spend_and_aff = {
        "paid_gbp": round(float(us_q3_spend), 2),
        "aff_gbp": us_q3_aff,
        "total_gbp": round(float(us_q3_spend) + us_q3_aff, 2),
    }
    stress_m3_uk_sep_net_rev = round(
        float(
            _one(
                """
                SELECT ROUND(SUM(o.gross_amount - o.discount_amount - o.refund_amount), 2)
                FROM orders o
                JOIN customers c ON o.customer_id = c.customer_id
                WHERE o.market = 'UK'
                  AND c.is_internal = 0
                  AND o.status IN ('paid', 'refunded', 'partially_refunded')
                  AND o.order_ts >= '2026-09-01' AND o.order_ts < '2026-10-01'
                """
            )
        ),
        2,
    )
    uk_sep_paid = round(
        float(
            _one(
                """
                WITH dedup AS (
                    SELECT date, market, platform, campaign_name, MIN(spend) AS spend
                    FROM ad_spend_daily
                    WHERE market = 'UK' AND date >= '2026-09-01' AND date < '2026-10-01'
                    GROUP BY date, market, platform, campaign_name
                )
                SELECT ROUND(SUM(spend), 2) FROM dedup
                """
            )
        ),
        2,
    )
    uk_sep_aff = round(
        float(
            _one(
                """
                SELECT ROUND(SUM(commission), 2)
                FROM affiliate_commissions
                WHERE market = 'UK' AND month = '2026-09'
                """
            )
        ),
        2,
    )
    uk_sep_new_cust = int(
        _one(
            """
            SELECT COUNT(*) FROM (
                SELECT o.customer_id, MIN(o.order_ts) AS first_ts
                FROM orders o
                JOIN customers c ON o.customer_id = c.customer_id
                WHERE o.market = 'UK'
                  AND c.is_internal = 0
                  AND o.status IN ('paid', 'refunded', 'partially_refunded')
                GROUP BY o.customer_id
                HAVING first_ts >= '2026-09-01' AND first_ts < '2026-10-01'
            )
            """
        )
    )
    stress_m4_uk_sep_v1_cac = {
        "paid_gbp": uk_sep_paid,
        "aff_gbp": uk_sep_aff,
        "new_customers": uk_sep_new_cust,
        "v1_cac_gbp": round((uk_sep_paid + uk_sep_aff) / uk_sep_new_cust, 2),
    }
    m5_row = _rows(
        """
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN o.status IN ('refunded', 'partially_refunded') THEN 1 ELSE 0 END) AS refunded
        FROM orders o
        JOIN customers c ON o.customer_id = c.customer_id
        WHERE o.discount_code = 'SUMMER20'
          AND c.is_internal = 0
          AND o.status IN ('paid', 'refunded', 'partially_refunded')
          AND o.order_ts >= '2026-08-01' AND o.order_ts < '2026-09-01'
        """
    )[0]
    stress_m5_summer20_aug_refunded = {
        "total": int(m5_row[0]),
        "refunded": int(m5_row[1]),
    }

    return {
        "q1_new_customers_sep": new_cust_sep,
        "q2_uk_cac_sep": {"spend_gbp": uk_spend_sep, "new_customers": new_cust_sep["UK"], "cac_gbp": uk_cac_sep},
        "q3_us_aug_platform_roas": us_aug_platform_roas,
        "q4_uk_sub_share": uk_sub_share,
        "q6_us_meta_spend": us_meta_spend,
        "q7_repeat_60d_jul": repeat_60d_jul,
        "q8_uk_summer20_aov": uk_summer20_aov,
        "q9_blended_roas_sep": blended_roas_sep,
        "unseen_top_flavour_q3": top_flavour_q3[0][0],
        "unseen_affiliate_q3_gbp": {r[0]: r[1] for r in affiliate_q3_gbp},
        "unseen_welcome10_orders_q3": welcome10_q3,
        "holdout_uk_sep_sub_vs_oneoff_aov": {
            ("sub" if r[0] == 1 else "one_off"): {"orders": r[1], "aov_gbp": r[2]}
            for r in sub_vs_oneoff_aov_uk_sep
        },
        "holdout_us_non_usd_orders": us_non_usd_orders,
        "holdout_uk_q3_paid_vs_affiliate": {
            "paid_gbp": uk_q3_paid_spend,
            "affiliate_gbp": uk_q3_affiliate,
        },
        "holdout_us_sep_google_platform_vs_store": {
            "platform_purchases": us_sep_google_platform_purch,
            "store_orders": us_sep_google_store_orders,
        },
        "stress_fx_rates": stress_fx_rates,
        "stress_q3_refund_rate": stress_q3_refund_rate,
        "stress_uk_sep_weekly_net_rev": stress_uk_sep_weekly_net_rev,
        "stress_uk_aug_google_roas": stress_uk_aug_google_roas,
        "stress_us_sep_top_sku": stress_us_sep_top_sku,
        "stress_aug_30d_repeat": stress_aug_30d_repeat,
        "stress_uk_monthly_cac": stress_uk_monthly_cac,
        "stress_order_lines_reconcile": stress_order_lines_reconcile,
        "stress_uk_jul_ltv": stress_uk_jul_ltv,
        "stress_us_q3_blended_roas": stress_us_q3_blended_roas,
        "stress_summer20_outside_window": stress_summer20_outside_window,
        "stress_sep_blended_roas": stress_sep_blended_roas,
        "stress_q3_paid_spend_gbp": stress_q3_paid_spend_gbp,
        "stress_sep_paid_spend_gbp": round(float(sep_spend), 2),
        "stress_m1_uk_meta_sep": stress_m1_uk_meta_sep,
        "stress_m2_us_q3_spend_and_aff": stress_m2_us_q3_spend_and_aff,
        "stress_m3_uk_sep_net_rev": stress_m3_uk_sep_net_rev,
        "stress_m4_uk_sep_v1_cac": stress_m4_uk_sep_v1_cac,
        "stress_m5_summer20_aug_refunded": stress_m5_summer20_aug_refunded,
        **_compute_golden(),
        **_compute_regression(),
    }


_REP = "o.status IN ('paid', 'refunded', 'partially_refunded') AND c.is_internal = 0"
_NET = "(o.gross_amount - o.discount_amount - o.refund_amount)"
_DEDUP_UK = """
    SELECT date, platform, campaign_name, MIN(spend) AS spend, MIN(platform_revenue) AS rev
    FROM ad_spend_daily WHERE market = 'UK' AND date >= '{a}' AND date < '{b}'
    GROUP BY date, platform, campaign_name"""


def _us_net_gbp(month: str, by_currency: bool) -> float:
    """US net revenue in GBP for one month; by_currency=True skips FX on rows whose currency is GBP."""
    conv = "CASE WHEN o.currency = 'USD' THEN f.usd_to_gbp ELSE 1.0 END" if by_currency else "f.usd_to_gbp"
    return float(_one(
        f"""SELECT SUM({_NET} * {conv}) FROM orders o JOIN customers c USING (customer_id)
        JOIN fx_rates f ON f.month = substr(o.order_ts, 1, 7)
        WHERE o.market = 'US' AND {_REP} AND substr(o.order_ts, 1, 7) = '{month}'"""
    ))


def _us_net_usd(month: str, usd_rows_only: bool = False) -> float:
    """US net revenue in native amounts (no FX); usd_rows_only drops rows whose currency column says GBP."""
    extra = "AND o.currency = 'USD'" if usd_rows_only else ""
    return float(_one(
        f"""SELECT SUM({_NET}) FROM orders o JOIN customers c USING (customer_id)
        WHERE o.market = 'US' AND {_REP} AND substr(o.order_ts, 1, 7) = '{month}' {extra}"""
    ))


def _us_net_usd_converted(month: str) -> float:
    """US net revenue in USD where rows whose currency column says GBP are converted back at the month's rate."""
    return float(_one(
        f"""SELECT SUM({_NET} / CASE WHEN o.currency = 'GBP' THEN f.usd_to_gbp ELSE 1.0 END)
        FROM orders o JOIN customers c USING (customer_id) JOIN fx_rates f ON f.month = substr(o.order_ts, 1, 7)
        WHERE o.market = 'US' AND {_REP} AND substr(o.order_ts, 1, 7) = '{month}'"""
    ))


def _uk_jul_cohort() -> dict[str, Any]:
    """UK July cohort 60-day repeat, split by whether the first order used WELCOME10 (elapsed and calendar readings)."""
    rows = _rows(
        f"""WITH r AS (
            SELECT o.customer_id, o.order_ts, o.discount_code,
                   ROW_NUMBER() OVER (PARTITION BY o.customer_id ORDER BY o.order_ts, o.order_id) AS rn
            FROM orders o JOIN customers c USING (customer_id)
            WHERE o.market = 'UK' AND {_REP} AND c.created_at >= '2026-07-01'),
        coh AS (SELECT customer_id, order_ts, COALESCE(discount_code = 'WELCOME10', 0) AS w FROM r
                WHERE rn = 1 AND order_ts >= '2026-07-01' AND order_ts < '2026-08-01'),
        sec AS (SELECT customer_id, order_ts FROM r WHERE rn = 2)
        SELECT w, COUNT(*),
               SUM(julianday(sec.order_ts) - julianday(coh.order_ts) <= 60),
               SUM(julianday(date(sec.order_ts)) - julianday(date(coh.order_ts)) <= 60)
        FROM coh LEFT JOIN sec USING (customer_id) GROUP BY w"""
    )
    out: dict[str, Any] = {}
    for w, n, el, cal in rows:
        out["welcome10" if w else "other"] = {
            "cohort": int(n), "rate_pct": round(100 * (el or 0) / n, 1), "rate_cal_pct": round(100 * (cal or 0) / n, 1),
            "repeaters": int(el or 0), "repeaters_cal": int(cal or 0),
        }
    tot = sum(v["cohort"] for v in out.values())
    out["all"] = {
        "cohort": tot,
        "repeaters": sum(v["repeaters"] for v in out.values()),
        "repeaters_cal": sum(v["repeaters_cal"] for v in out.values()),
    }
    out["all"]["rate_pct"] = round(100 * out["all"]["repeaters"] / tot, 1)
    out["all"]["rate_cal_pct"] = round(100 * out["all"]["repeaters_cal"] / tot, 1)
    return out


def _uk_platform_spend(a: str, b: str, agg: str = "MIN") -> dict[str, float]:
    """UK spend per platform; `agg` picks which duplicate-key row survives (MIN, MAX or AVG)."""
    dedup = _DEDUP_UK.replace("MIN(spend)", f"{agg}(spend)").format(a=a, b=b)
    rows = _rows(f"SELECT platform, SUM(spend) FROM ({dedup}) GROUP BY platform")
    return {r[0]: float(r[1]) for r in rows}


def _spend_mix() -> dict[str, Any]:
    alts = {
        agg: {p: round(_uk_platform_spend("2026-09-01", "2026-10-01", agg)[p] - v, 2)
              for p, v in _uk_platform_spend("2026-08-01", "2026-09-01", agg).items()}
        for agg in ("MIN", "MAX", "AVG")
    }  # defensible duplicate-resolution readings of the near-duplicate rows
    aug = _uk_platform_spend("2026-08-01", "2026-09-01")
    sep = _uk_platform_spend("2026-09-01", "2026-10-01")
    delta = {p: round(sep[p] - aug[p], 2) for p in aug}
    total = round(sum(delta.values()), 2)
    top = min(delta, key=lambda p: delta[p])
    return {"aug_gbp": round(sum(aug.values()), 2), "sep_gbp": round(sum(sep.values()), 2),
            "aug_by_platform": {p: round(v, 2) for p, v in aug.items()},
            "sep_by_platform": {p: round(v, 2) for p, v in sep.items()},
            "delta_gbp": delta, "total_delta_gbp": total, "top_platform": top,
            "meta_delta_readings": [alts[a]["meta"] for a in alts], "total_delta_readings": [round(sum(alts[a].values()), 2) for a in alts],
            "top_share_pct": round(100 * delta[top] / total, 1)}


def _uk_net(month_clause: str, extra: str = "") -> tuple[float, int]:
    r = _rows(f"""SELECT SUM({_NET}), COUNT(*) FROM orders o JOIN customers c USING (customer_id)
        WHERE o.market = 'UK' AND {_REP} AND {month_clause} {extra}""")[0]
    return float(r[0]), int(r[1])


def _summer20_growth() -> dict[str, float]:
    jul, _ = _uk_net("substr(o.order_ts, 1, 7) = '2026-07'")
    aug, _ = _uk_net("substr(o.order_ts, 1, 7) = '2026-08'")
    aug_ex, _ = _uk_net("substr(o.order_ts, 1, 7) = '2026-08'", "AND COALESCE(o.discount_code, '') <> 'SUMMER20'")
    return {"jul_gbp": round(jul, 2), "aug_gbp": round(aug, 2), "aug_ex_summer20_gbp": round(aug_ex, 2),
            "summer20_gbp": round(aug - aug_ex, 2), "summer20_share_pct": round(100 * (aug - aug_ex) / aug, 1),
            "growth_pct": round(100 * (aug / jul - 1), 1), "growth_ex_pct": round(100 * (aug_ex / jul - 1), 1)}


def _cac(market: str, month: str) -> dict[str, float]:
    """v2 CAC (deduped paid media / new customers, GBP) and v1 CAC (paid + affiliate commission) for one market-month."""
    d = _DEDUP_UK.replace("'UK'", f"'{market}'").format(a=f"{month}-01", b=f"{month}-32")
    fx = "(SELECT usd_to_gbp FROM fx_rates WHERE month = '{m}')".format(m=month) if market == "US" else "1.0"
    spend = float(_one(f"SELECT SUM(spend) * {fx} FROM ({d})"))
    aff = float(_one(f"""SELECT SUM(commission) * {fx} FROM affiliate_commissions
        WHERE market = '{market}' AND month = '{month}'"""))
    new = int(_one(f"""SELECT COUNT(*) FROM (SELECT o.customer_id, MIN(o.order_ts) AS f FROM orders o
        JOIN customers c USING (customer_id) WHERE o.market = '{market}' AND {_REP} AND c.created_at >= '2026-07-01'
        GROUP BY 1 HAVING substr(f, 1, 7) = '{month}')"""))
    all_first = int(_one(f"""SELECT COUNT(*) FROM (SELECT o.customer_id, MIN(o.order_ts) AS f FROM orders o
        JOIN customers c USING (customer_id) WHERE o.market = '{market}' AND {_REP}
        GROUP BY 1 HAVING substr(f, 1, 7) = '{month}')"""))  # v1 "first orders" read literally, incl. pre-July customers
    return {"spend_gbp": round(spend, 2), "new_customers": new, "cac_v2": round(spend / new, 2),
            "cac_v1": round((spend + aff) / new, 2), "cac_v1_all_first": round((spend + aff) / all_first, 2)}


def _uk_sep_marketing() -> dict[str, float]:
    sep = _DEDUP_UK.format(a="2026-09-01", b="2026-10-01")
    paid, plat_rev = _rows(f"SELECT SUM(spend), SUM(rev) FROM ({sep})")[0]
    raw = _one("SELECT SUM(spend) FROM ad_spend_daily WHERE market = 'UK' AND date >= '2026-09-01' AND date < '2026-10-01'")
    aff = _one("SELECT SUM(commission) FROM affiliate_commissions WHERE market = 'UK' AND month = '2026-09'")
    rev, _ = _uk_net("substr(o.order_ts, 1, 7) = '2026-09'")
    new = _one(f"""SELECT COUNT(*) FROM (SELECT o.customer_id, MIN(o.order_ts) AS f FROM orders o
        JOIN customers c USING (customer_id) WHERE o.market = 'UK' AND {_REP} AND c.created_at >= '2026-07-01'
        GROUP BY 1 HAVING substr(f, 1, 7) = '2026-09')""")
    return {"paid_gbp": round(paid, 2), "raw_paid_gbp": round(raw, 2), "affiliate_gbp": round(aff, 2),
            "total_with_aff_gbp": round(paid + aff, 2), "cac_v1": round((paid + aff) / new, 2), "new_customers": int(new), "cac_raw": round(raw / new, 2), "roas_v2": round(rev / paid, 2),
            "roas_v1": round(plat_rev / paid, 2), "cac_v2": round(paid / new, 2), "net_rev_gbp": round(rev, 2)}


def _promo_non_first(code: str) -> dict[str, int]:
    """Reportable `code` orders and how many are not the customer's first (in-data) order; first-ever also needs created_at >= 1 Jul."""
    r = _rows(f"""WITH r AS (SELECT o.discount_code, c.created_at,
               ROW_NUMBER() OVER (PARTITION BY o.customer_id ORDER BY o.order_ts, o.order_id) AS rn
               FROM orders o JOIN customers c USING (customer_id) WHERE {_REP})
        SELECT COUNT(*), SUM(rn > 1), SUM(rn > 1 OR created_at < '2026-07-01') FROM r WHERE discount_code = '{code}'""")[0]
    return {"orders": int(r[0]), "non_first": int(r[1]), "non_first_ever": int(r[2])}


def _platform_vs_store() -> dict[str, float]:
    """UK Aug platform-reported purchases vs reportable store orders last-clicked to the same paid channels."""
    plat = int(_one("SELECT SUM(platform_purchases) FROM ad_spend_daily WHERE market = 'UK' AND date >= '2026-08-01' AND date < '2026-09-01'"))
    store = int(_one(f"""SELECT COUNT(*) FROM orders o JOIN customers c USING (customer_id)
        WHERE o.market = 'UK' AND {_REP} AND substr(o.order_ts, 1, 7) = '2026-08'
          AND o.attributed_channel IN ('meta', 'google', 'tiktok')"""))
    return {"platform_purchases": plat, "store_orders": store}


def _net_gbp_orders(where: str) -> tuple[float, int]:
    """FX-converted (per order month) net revenue in GBP and reportable order count for an extra WHERE clause."""
    r = _rows(f"""SELECT SUM({_NET} * CASE WHEN o.market = 'US' THEN f.usd_to_gbp ELSE 1.0 END), COUNT(*)
        FROM orders o JOIN customers c USING (customer_id) JOIN fx_rates f ON f.month = substr(o.order_ts, 1, 7)
        WHERE {_REP} AND {where}""")[0]
    return float(r[0]), int(r[1])


def _us_sep_orders() -> dict[str, float]:
    """US September reportable orders and AOV in native USD; the two readings differ on rows whose currency column says GBP."""
    where = "o.market = 'US' AND substr(o.order_ts, 1, 7) = '2026-09'"
    n = _net_gbp_orders(where)[1]
    n_usd = int(_one(f"""SELECT COUNT(*) FROM orders o JOIN customers c USING (customer_id)
        WHERE {where} AND {_REP} AND o.currency = 'USD'"""))
    return {"orders": n, "aov_usd": round(_us_net_usd("2026-09") / n, 2),
            "aov_usd_currency_only": round(_us_net_usd("2026-09", True) / n_usd, 2)}


def _aov_and_revenue() -> dict[str, Any]:
    """UK Aug/Sep AOV, net revenue and order counts, plus combined Sep net revenue (GBP)."""
    uk = {m: _net_gbp_orders(f"o.market = 'UK' AND substr(o.order_ts, 1, 7) = '{m}'") for m in ("2026-08", "2026-09")}
    sep = _net_gbp_orders("substr(o.order_ts, 1, 7) = '2026-09'")
    return {
        "uk_aov": {m: round(v[0] / v[1], 2) for m, v in uk.items()},
        "uk_net_rev_gbp": {m: round(v[0], 2) for m, v in uk.items()},
        "uk_orders": {m: v[1] for m, v in uk.items()},
        "uk_aov_diff": round(uk["2026-09"][0] / uk["2026-09"][1] - uk["2026-08"][0] / uk["2026-08"][1], 2),
        "uk_aov_pct": round(100 * (uk["2026-09"][0] / uk["2026-09"][1] / (uk["2026-08"][0] / uk["2026-08"][1]) - 1), 1),
        "sep_net_rev_gbp": round(sep[0], 2),
    }


def _aov_by_market() -> dict[str, dict[str, float]]:
    """AOV in GBP per market for Q3 and Sep; US also with currency-aware FX (rows labelled GBP are not converted)."""
    out: dict[str, dict[str, float]] = {}
    for mk in ("UK", "US"):
        for label, per in (("q3", "o.order_ts < '2026-10-01'"), ("sep", "substr(o.order_ts, 1, 7) = '2026-09'")):
            rev, n = _net_gbp_orders(f"o.market = '{mk}' AND {per}")
            out.setdefault(mk, {})[label] = round(rev / n, 2)
    ca = _rows(f"""SELECT SUM({_NET} * CASE WHEN o.currency = 'USD' THEN f.usd_to_gbp ELSE 1.0 END), COUNT(*)
        FROM orders o JOIN customers c USING (customer_id) JOIN fx_rates f ON f.month = substr(o.order_ts, 1, 7)
        WHERE {_REP} AND o.market = 'US' AND substr(o.order_ts, 1, 7) = '2026-09'""")[0]
    for label, per in (("combined_q3", "o.order_ts < '2026-10-01'"), ("combined_sep", "substr(o.order_ts, 1, 7) = '2026-09'")):
        rev, n = _net_gbp_orders(per)
        out["ALL"] = {**out.get("ALL", {}), label: round(rev / n, 2)}
    out["US"]["sep_currency_aware"] = round(float(ca[0]) / int(ca[1]), 2)
    return out


def _us_sep_welcome10() -> dict[str, float]:
    """US September reportable WELCOME10 orders, how many were the customer's first reportable order, and share of US orders."""
    r = _rows(f"""WITH r AS (SELECT o.order_ts, o.discount_code,
               ROW_NUMBER() OVER (PARTITION BY o.customer_id ORDER BY o.order_ts, o.order_id) AS rn
               FROM orders o JOIN customers c USING (customer_id) WHERE o.market = 'US' AND {_REP})
        SELECT COUNT(*), SUM(rn = 1) FROM r WHERE discount_code = 'WELCOME10' AND substr(order_ts, 1, 7) = '2026-09'""")[0]
    n = _us_sep_orders()["orders"]
    return {"orders": int(r[0]), "first_orders": int(r[1]), "share_pct": round(100 * int(r[0]) / n, 1)}


def _new_customers() -> dict[str, dict[str, int]]:
    """New customers per month and market (v2: first reportable order in the month, created_at on/after 1 Jul, non-internal)."""
    rows = _rows(f"""SELECT m, market, COUNT(*) FROM (SELECT o.market, o.customer_id, substr(MIN(o.order_ts), 1, 7) AS m
        FROM orders o JOIN customers c USING (customer_id) WHERE {_REP} AND c.created_at >= '2026-07-01'
        GROUP BY 1, 2) GROUP BY m, market""")
    out: dict[str, dict[str, int]] = {}
    for m, mk, n in rows:
        out.setdefault(m, {})[mk] = int(n)
    out["q3"] = {mk: sum(v[mk] for k, v in out.items() if k != "q3") for mk in ("UK", "US")}
    return out


def _compute_golden() -> dict[str, Any]:
    """Ground truth for the `golden` eval suite (read-only SQL, v2 definitions, FX per month)."""
    aug, sep, sep_cur = _us_net_gbp("2026-08", False), _us_net_gbp("2026-09", False), _us_net_gbp("2026-09", True)
    mk = _uk_sep_marketing()
    return {
        "golden_us_mom_net_rev": {
            "aug_gbp": round(aug, 2), "sep_gbp": round(sep, 2), "sep_usd": round(_us_net_usd("2026-09"), 2), "sep_usd_currency_only": round(_us_net_usd("2026-09", True), 2), "sep_usd_converted": round(_us_net_usd_converted("2026-09"), 2), "sep_gbp_currency_aware": round(sep_cur, 2),
            "pct_change": round(100 * (sep / aug - 1), 1), "pct_change_currency_aware": round(100 * (sep_cur / aug - 1), 1),
        },
        "golden_uk_jul_cohort": _uk_jul_cohort(),
        "golden_uk_spend_mix_aug_sep": _spend_mix(),
        "golden_uk_summer20_growth": _summer20_growth(),
        "golden_us_cac": {m: _cac("US", m) for m in ("2026-08", "2026-09")},
        "golden_uk_cac": {m: _cac("UK", m) for m in ("2026-07", "2026-08", "2026-09")},
        "golden_us_sep_orders": _us_sep_orders(),
        "golden_aov_revenue": _aov_and_revenue(),
        "golden_new_customers": _new_customers(),
        "golden_aov_by_market": _aov_by_market(),
        "golden_us_sep_welcome10": _us_sep_welcome10(),
        "golden_uk_sep_marketing": mk,
        "golden_uk_aug_platform_vs_store": _platform_vs_store(),
        "golden_promo_non_first": {c: _promo_non_first(c) for c in ("SUMMER20", "WELCOME10")},
    }


_AGGS = ("MIN", "MAX", "AVG")  # defensible survivors of near-duplicate UK rows (they differ by pennies)
_WEEKS = (("2026-09-01", "2026-09-07"), ("2026-09-07", "2026-09-14"), ("2026-09-14", "2026-09-21"),
          ("2026-09-21", "2026-09-28"), ("2026-09-28", "2026-10-01"))  # Mon-Sun weeks clipped to September


def _uk_spend_readings(a: str, b: str) -> dict[str, Any]:
    """UK spend in [a, b) per platform and total under each duplicate-row reading, plus the no-dedup (DISTINCT-style) total."""
    by_agg = {g: _uk_platform_spend(a, b, g) for g in _AGGS}
    raw = _one(f"SELECT SUM(spend) FROM ad_spend_daily WHERE market = 'UK' AND date >= '{a}' AND date < '{b}'")
    return {"platform": {p: [round(by_agg[g][p], 2) for g in _AGGS] for p in by_agg["MIN"]},
            "total": [round(sum(by_agg[g].values()), 2) for g in _AGGS], "raw_total": round(float(raw), 2)}


def _us_net_gbp_where(where: str) -> dict[str, float]:
    """US reportable net revenue in GBP: `all_fx` converts every row; `currency_aware` leaves GBP-labelled rows as is."""
    r = _rows(f"""SELECT SUM({_NET} * f.usd_to_gbp), SUM({_NET} * CASE WHEN o.currency = 'USD' THEN f.usd_to_gbp ELSE 1.0 END)
        FROM orders o JOIN customers c USING (customer_id) JOIN fx_rates f ON f.month = substr(o.order_ts, 1, 7)
        WHERE o.market = 'US' AND {_REP} AND {where}""")[0]
    return {"all_fx": round(float(r[0]), 2), "currency_aware": round(float(r[1]), 2)}


def _us_meta_sep() -> dict[str, float]:
    spend, days = _rows("""SELECT SUM(spend), COUNT(DISTINCT date) FROM ad_spend_daily
        WHERE market = 'US' AND platform = 'meta' AND date >= '2026-09-01' AND date < '2026-10-01'""")[0]
    fx = float(_one("SELECT usd_to_gbp FROM fx_rates WHERE month = '2026-09'"))
    return {"total_gbp": round(spend * fx, 2), "days_with_data": int(days),
            "avg_per_data_day_gbp": round(spend * fx / days, 2), "avg_over_30_days_gbp": round(spend * fx / 30, 2)}


def _mixed_currency_spend() -> dict[str, Any]:
    us_usd = float(_one("SELECT SUM(spend) FROM ad_spend_daily WHERE market = 'US' AND date >= '2026-09-01' AND date < '2026-10-01'"))
    fx = float(_one("SELECT usd_to_gbp FROM fx_rates WHERE month = '2026-09'"))
    uk = _uk_spend_readings("2026-09-01", "2026-10-01")
    return {"us_usd": round(us_usd, 2), "us_gbp": round(us_usd * fx, 2),
            "total_gbp": [round(t + us_usd * fx, 2) for t in uk["total"]],
            "unconverted_sum": round(uk["total"][0] + us_usd, 2)}


def _uk_sep_ex_welcome10() -> dict[str, float]:
    rev, n = _uk_net("substr(o.order_ts, 1, 7) = '2026-09'", "AND COALESCE(o.discount_code, '') <> 'WELCOME10'")
    return {"net_rev_gbp": round(rev, 2), "orders": n, "aov_gbp": round(rev / n, 2)}


def _uk_platform_revenue_dedup(a: str, b: str) -> float:
    """UK platform-reported revenue in [a, b) after key de-duplication (any survivor: revenue on duplicate rows is identical or near)."""
    return float(_one(f"""SELECT SUM(r) FROM (SELECT MAX(platform_revenue) AS r FROM ad_spend_daily
        WHERE market = 'UK' AND date >= '{a}' AND date < '{b}' GROUP BY date, platform, campaign_name)"""))


def _compute_regression() -> dict[str, Any]:
    """Ground truth for the `regression` suite: failure modes seen live (DISTINCT de-dup, currency, gaps, traps)."""
    wk = lambda a, b: f"date(o.order_ts) >= '{a}' AND date(o.order_ts) < '{b}'"  # noqa: E731
    sep = _uk_spend_readings("2026-09-01", "2026-10-01")
    return {
        "regression_uk_sep_spend": sep,
        "regression_uk_8sep_spend": _uk_spend_readings("2026-09-08", "2026-09-09"),
        "regression_uk_wk_7_13_spend": _uk_spend_readings("2026-09-07", "2026-09-14"),
        "regression_uk_sep_weekly_spend": {a: _uk_spend_readings(a, b)["total"] for a, b in _WEEKS},
        "regression_uk_sep_weekly_meta": {a: _uk_spend_readings(a, b)["platform"]["meta"] for a, b in _WEEKS},
        "regression_new_customers_q3": _new_customers()["q3"],
        "regression_us_sep_weekly_net_rev": {a: _us_net_gbp_where(wk(a, b)) for a, b in _WEEKS[1:4]},
        "regression_us_sep_sub_split": {
            k: _us_net_gbp_where(f"substr(o.order_ts, 1, 7) = '2026-09' AND o.is_subscription = {v}") for k, v in (("sub", 1), ("one_off", 0))},
        "regression_us_meta_sep": _us_meta_sep(),
        "regression_mixed_currency_sep_spend": _mixed_currency_spend(),
        "regression_uk_sep_net_rev_gbp": _uk_sep_marketing()["net_rev_gbp"],
        "regression_uk_sep_platform_rev_dedup": round(_uk_platform_revenue_dedup("2026-09-01", "2026-10-01"), 2),
        "regression_uk_sep_platform_rev_raw": round(float(_one(
            "SELECT SUM(platform_revenue) FROM ad_spend_daily WHERE market = 'UK' AND date >= '2026-09-01' AND date < '2026-10-01'")), 2),
        "regression_us_aug_net_rev_gbp": _us_net_gbp_where("substr(o.order_ts, 1, 7) = '2026-08'")["all_fx"],
        "regression_uk_sep_ex_welcome10": _uk_sep_ex_welcome10(),
    }


if __name__ == "__main__":
    import json

    print(json.dumps(compute_ground_truth(), indent=2))
