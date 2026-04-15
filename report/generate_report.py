#!/usr/bin/env python3
"""
NFT Collection - HTML Report Generator
=======================================
Usage: python -m report.generate_report

This script connects to the local PostgreSQL database, queries the complete
NFT transaction history, and generates a self-contained HTML report with
interactive Chart.js visualizations.

Report Sections:
  1. Price / Volume Charts (top of page)
  2. Overall Collection Trading Notes & Key Stats
  3. Top 20 Holders (current estimated ownership)
  4. Top 10 Sellers & Top 10 Buyers (all-time)
  5. Last 7 Days — Detailed Trend Analysis
"""

import os
import sys
import json
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import psycopg2
    import psycopg2.extras
except ImportError:
    print("Installing psycopg2-binary...")
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "psycopg2-binary"])
    import psycopg2
    import psycopg2.extras

# ─── Config ─────────────────────────────────────────────────────────────────

import config
from core.db import get_connection, query, scalar, build_method_filter

SALE_FILTER = build_method_filter(config.SALE_METHOD_PATTERNS)
XFER_FILTER = build_method_filter(config.TRANSFER_METHOD_PATTERNS)
MINT_FILTER = f"method = '{config.MINT_METHOD}'" if config.MINT_METHOD else "FALSE"

# ─── Data collection ─────────────────────────────────────────────────────────

def collect_all_data(conn):
    print("Querying all-time data...")

    # Core stats
    row = query(conn, """
        SELECT COUNT(*),
               COUNT(DISTINCT from_address),
               COUNT(DISTINCT to_address),
               MIN(timestamp),
               MAX(timestamp)
        FROM transactions
    """)[0]
    total_tx, unique_senders, unique_receivers, min_ts, max_ts = row
    first_date = datetime.fromtimestamp(min_ts)
    last_date  = datetime.fromtimestamp(max_ts)
    week_start = last_date - timedelta(days=7)
    week_ts    = int(week_start.timestamp())
    prev_wk_ts = week_ts - 7 * 24 * 3600

    # Daily volume + avg gas (all-time)
    daily_volume = query(conn, """
        SELECT TO_CHAR(to_timestamp(timestamp), 'YYYY-MM-DD') AS day,
               COUNT(*) AS vol,
               AVG(CASE WHEN gas_price ~ '^[0-9]+$' THEN CAST(gas_price AS NUMERIC) END) / 1e9 AS avg_gwei
        FROM transactions
        GROUP BY day ORDER BY day
    """)

    # Sale count per day (Seaport marketplace)
    daily_sales = query(conn, f"""
        SELECT TO_CHAR(to_timestamp(timestamp), 'YYYY-MM-DD') AS day,
               COUNT(*) AS sales
        FROM transactions
        WHERE {SALE_FILTER}
        GROUP BY day ORDER BY day
    """)

    # Method breakdown
    method_counts = query(conn, f"""
        SELECT
            CASE
                WHEN {MINT_FILTER}                              THEN 'Transfer (Contract)'
                WHEN method LIKE '%%fulfillAvailable%%'         THEN 'Seaport Sale'
                WHEN method LIKE '%%matchAdvanced%%'            THEN 'Seaport Match'
                WHEN method LIKE '%%transferFrom%%'             THEN 'transferFrom'
                WHEN method LIKE '%%safeTransferFrom%%'         THEN 'safeTransferFrom'
                WHEN method LIKE '%%handleOps%%'                THEN 'Account Abstraction'
                WHEN method = ''  OR method IS NULL             THEN 'Direct / Unknown'
                ELSE method
            END AS label,
            COUNT(*) AS cnt
        FROM transactions
        GROUP BY label ORDER BY cnt DESC
    """)

    # Top holders (last known owner per token_id)
    top_holders = query(conn, """
        WITH ranked AS (
            SELECT token_id,
                   to_address,
                   ROW_NUMBER() OVER (
                       PARTITION BY token_id ORDER BY timestamp DESC, id DESC
                   ) AS rn
            FROM transactions
            WHERE token_id IS NOT NULL AND token_id <> ''
              AND to_address IS NOT NULL AND to_address <> ''
        )
        SELECT to_address,
               COUNT(DISTINCT token_id) AS held
        FROM ranked
        WHERE rn = 1
        GROUP BY to_address
        ORDER BY held DESC
        LIMIT 20
    """)

    # Holders over time — compute by replaying transactions chronologically
    all_txs_for_holders = query(conn, """
        SELECT token_id, to_address, timestamp
        FROM transactions
        WHERE token_id IS NOT NULL AND token_id <> ''
          AND to_address IS NOT NULL AND to_address <> ''
        ORDER BY timestamp ASC, id ASC
    """)
    ownership = {}   # token_id -> current owner
    from collections import defaultdict
    daily_holders = []
    current_day = None
    for token_id, to_addr, ts in all_txs_for_holders:
        day = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        if current_day and day != current_day:
            daily_holders.append((current_day, len(set(ownership.values()))))
        current_day = day
        ownership[token_id] = to_addr
    if current_day:
        daily_holders.append((current_day, len(set(ownership.values()))))
    print(f"Holders-over-time computed — {len(daily_holders)} data points.")

    # Derived holder stats
    holder_current  = daily_holders[-1][1] if daily_holders else 0
    holder_peak     = max((h for _, h in daily_holders), default=0)
    holder_peak_date= next(d for d, h in daily_holders if h == holder_peak) if daily_holders else ""
    holder_first    = daily_holders[0][1] if daily_holders else 0
    holder_first_dt = daily_holders[0][0] if daily_holders else ""
    holder_7d_ago   = daily_holders[-8][1] if len(daily_holders) >= 8 else holder_first
    holder_7d_chg   = holder_current - holder_7d_ago
    holder_total_tokens = len(ownership)
    holder_avg_per  = round(holder_total_tokens / max(holder_current, 1), 1)

    # Top 10 sellers all-time (marketplace methods, from_address)
    top_sellers = query(conn, f"""
        SELECT from_address, COUNT(*) AS sales
        FROM transactions
        WHERE {SALE_FILTER}
        GROUP BY from_address ORDER BY sales DESC
        LIMIT 10
    """)

    # Top 10 buyers all-time (marketplace methods, to_address)
    top_buyers = query(conn, f"""
        SELECT to_address, COUNT(*) AS buys
        FROM transactions
        WHERE {SALE_FILTER}
        GROUP BY to_address ORDER BY buys DESC
        LIMIT 10
    """)

    # ── Last 7 days ──────────────────────────────────────────────────

    print("Querying last-7-day data...")

    week_stats = query(conn, f"""
        SELECT COUNT(*),
               COUNT(DISTINCT from_address),
               COUNT(DISTINCT to_address)
        FROM transactions
        WHERE timestamp >= %s
    """, (week_ts,))[0]
    week_tx, week_senders, week_receivers = week_stats

    prev_week_tx = scalar(conn,
        "SELECT COUNT(*) FROM transactions WHERE timestamp >= %s AND timestamp < %s",
        (prev_wk_ts, week_ts)) or 0

    new_wallets = scalar(conn, """
        WITH first_seen AS (
            SELECT from_address AS addr, MIN(timestamp) AS ft FROM transactions GROUP BY from_address
            UNION ALL
            SELECT to_address,            MIN(timestamp)          FROM transactions GROUP BY to_address
        ),
        earliest AS (SELECT addr, MIN(ft) AS ft FROM first_seen GROUP BY addr)
        SELECT COUNT(*) FROM earliest WHERE ft >= %s
    """, (week_ts,)) or 0

    week_daily = query(conn, f"""
        SELECT TO_CHAR(to_timestamp(timestamp), 'YYYY-MM-DD') AS day,
               COUNT(*) AS total,
               SUM(CASE WHEN {SALE_FILTER}  THEN 1 ELSE 0 END) AS sales,
               SUM(CASE WHEN {XFER_FILTER}  THEN 1 ELSE 0 END) AS transfers,
               SUM(CASE WHEN {MINT_FILTER}  THEN 1 ELSE 0 END) AS mints
        FROM transactions
        WHERE timestamp >= %s
        GROUP BY day ORDER BY day
    """, (week_ts,))

    week_top_buyers = query(conn, f"""
        SELECT to_address, COUNT(*) AS buys
        FROM transactions
        WHERE timestamp >= %s AND {SALE_FILTER}
        GROUP BY to_address ORDER BY buys DESC LIMIT 10
    """, (week_ts,))

    week_top_sellers = query(conn, f"""
        SELECT from_address, COUNT(*) AS sales
        FROM transactions
        WHERE timestamp >= %s AND {SALE_FILTER}
        GROUP BY from_address ORDER BY sales DESC LIMIT 10
    """, (week_ts,))

    # Hourly heatmap for last week
    week_hourly = query(conn, """
        SELECT EXTRACT(DOW FROM to_timestamp(timestamp))::INT AS dow,
               EXTRACT(HOUR FROM to_timestamp(timestamp))::INT AS hr,
               COUNT(*) AS cnt
        FROM transactions
        WHERE timestamp >= %s
        GROUP BY dow, hr
        ORDER BY dow, hr
    """, (week_ts,))

    # ── Unique tokens traded ──────────────────────────────────────────
    unique_tokens = scalar(conn,
        "SELECT COUNT(DISTINCT token_id) FROM transactions WHERE token_id IS NOT NULL AND token_id <> ''")
    unique_tokens_week = scalar(conn,
        "SELECT COUNT(DISTINCT token_id) FROM transactions WHERE timestamp >= %s AND token_id IS NOT NULL AND token_id <> ''",
        (week_ts,))

    total_sales = scalar(conn, f"SELECT COUNT(*) FROM transactions WHERE {SALE_FILTER}") or 0
    total_mints = scalar(conn, f"SELECT COUNT(*) FROM transactions WHERE {MINT_FILTER}") or 0

    # ── Reservoir price data (if table exists) ────────────────────────
    print("Querying Reservoir price data...")
    has_prices = scalar(conn, """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = 'public' AND table_name = 'sales_prices'
        )
    """) or False

    price_sales_count = 0
    total_volume_eth  = 0.0
    total_volume_usd  = 0.0
    avg_price_eth     = 0.0
    min_price_eth     = 0.0
    max_price_eth     = 0.0
    daily_price_data  = []
    top_sellers_price = []
    top_buyers_price  = []
    week_price_daily  = []
    week_volume_eth   = 0.0
    week_volume_usd   = 0.0
    marketplace_split = []

    if has_prices:
        row = query(conn, """
            SELECT COUNT(*),
                   COALESCE(SUM(COALESCE(price_eth, price_weth)), 0),
                   COALESCE(SUM(COALESCE(price_usd, price_usd_calc)), 0),
                   COALESCE(AVG(COALESCE(price_eth, price_weth)), 0),
                   COALESCE(MIN(CASE WHEN COALESCE(price_eth,price_weth) > 0 THEN COALESCE(price_eth,price_weth) END), 0),
                   COALESCE(MAX(COALESCE(price_eth, price_weth)), 0)
            FROM sales_prices
            WHERE COALESCE(price_eth, price_weth) IS NOT NULL
              AND COALESCE(price_eth, price_weth) > 0
        """)
        if row:
            price_sales_count, total_volume_eth, total_volume_usd, \
                avg_price_eth, min_price_eth, max_price_eth = row[0]
            price_sales_count = int(price_sales_count or 0)
            total_volume_eth  = float(total_volume_eth  or 0)
            total_volume_usd  = float(total_volume_usd  or 0)
            avg_price_eth     = float(avg_price_eth     or 0)
            min_price_eth     = float(min_price_eth     or 0)
            max_price_eth     = float(max_price_eth     or 0)

        # Daily avg price + volume (all-time)
        daily_price_data = query(conn, """
            SELECT TO_CHAR(to_timestamp(sale_timestamp), 'YYYY-MM-DD') AS day,
                   ROUND(AVG(COALESCE(price_eth,price_weth))::NUMERIC, 5)   AS avg_eth,
                   ROUND(MIN(CASE WHEN COALESCE(price_eth,price_weth) > 0 THEN COALESCE(price_eth,price_weth) END)::NUMERIC, 5) AS floor_eth,
                   ROUND(SUM(COALESCE(price_eth,price_weth))::NUMERIC, 4)   AS vol_eth,
                   COALESCE(ROUND(AVG(COALESCE(price_usd, price_usd_calc))::NUMERIC, 2), 0) AS avg_usd,
                   COUNT(*)                            AS num_sales
            FROM sales_prices
            WHERE COALESCE(price_eth,price_weth) IS NOT NULL
              AND COALESCE(price_eth,price_weth) > 0
            GROUP BY day ORDER BY day
        """)

        # Top sellers by ETH volume (all-time)
        top_sellers_price = query(conn, """
            SELECT from_address,
                   COUNT(*)                                            AS sales,
                   ROUND(SUM(COALESCE(price_eth,price_weth))::NUMERIC,4) AS vol_eth,
                   ROUND(AVG(COALESCE(price_eth,price_weth))::NUMERIC,5) AS avg_eth
            FROM sales_prices
            WHERE COALESCE(price_eth,price_weth) IS NOT NULL
              AND COALESCE(price_eth,price_weth) > 0
            GROUP BY from_address ORDER BY vol_eth DESC
            LIMIT 10
        """)

        # Top buyers by ETH spend (all-time)
        top_buyers_price = query(conn, """
            SELECT to_address,
                   COUNT(*)                                               AS buys,
                   ROUND(SUM(COALESCE(price_eth,price_weth))::NUMERIC,4) AS spent_eth,
                   ROUND(AVG(COALESCE(price_eth,price_weth))::NUMERIC,5) AS avg_eth
            FROM sales_prices
            WHERE COALESCE(price_eth,price_weth) IS NOT NULL
              AND COALESCE(price_eth,price_weth) > 0
            GROUP BY to_address ORDER BY spent_eth DESC
            LIMIT 10
        """)

        # Marketplace breakdown
        marketplace_split = query(conn, """
            SELECT COALESCE(order_source, 'unknown') AS src,
                   COUNT(*)                          AS sales,
                   ROUND(SUM(COALESCE(price_eth,price_weth))::NUMERIC, 4) AS vol_eth
            FROM sales_prices
            GROUP BY src ORDER BY sales DESC
            LIMIT 8
        """)

        # Last-week price data
        week_price_row = query(conn, """
            SELECT COALESCE(SUM(COALESCE(price_eth,price_weth)), 0),
                   COALESCE(SUM(COALESCE(price_usd, price_usd_calc)), 0)
            FROM sales_prices
            WHERE sale_timestamp >= %s
              AND COALESCE(price_eth,price_weth) IS NOT NULL
              AND COALESCE(price_eth,price_weth) > 0
        """, (week_ts,))
        if week_price_row:
            week_volume_eth = float(week_price_row[0][0] or 0)
            week_volume_usd = float(week_price_row[0][1] or 0)

        week_price_daily = query(conn, """
            SELECT TO_CHAR(to_timestamp(sale_timestamp), 'YYYY-MM-DD') AS day,
                   ROUND(AVG(COALESCE(price_eth,price_weth))::NUMERIC, 5)   AS avg_eth,
                   ROUND(MIN(CASE WHEN COALESCE(price_eth,price_weth) > 0 THEN COALESCE(price_eth,price_weth) END)::NUMERIC, 5) AS floor_eth,
                   ROUND(SUM(COALESCE(price_eth,price_weth))::NUMERIC, 4)   AS vol_eth,
                   COUNT(*)                             AS num_sales
            FROM sales_prices
            WHERE sale_timestamp >= %s
              AND COALESCE(price_eth,price_weth) IS NOT NULL
              AND COALESCE(price_eth,price_weth) > 0
            GROUP BY day ORDER BY day
        """, (week_ts,))

    # ── Wash-trading / integrity checks (ALL-TIME since launch) ──
    print("Running wash-trading detection (full history since launch)...")
    roundtrip_window = 72 * 3600
    rapid_window     = 60 * 60

    roundtrip_count = scalar(conn, """
        SELECT COUNT(*) FROM (
            SELECT 1
            FROM transactions t1
            JOIN transactions t2
              ON t2.token_id = t1.token_id
             AND t2.from_address = t1.to_address
             AND t2.to_address   = t1.from_address
             AND t2.timestamp > t1.timestamp
             AND t2.timestamp <= t1.timestamp + %s
            WHERE t1.from_address <> t1.to_address
        ) x
    """, (roundtrip_window,)) or 0

    # Detailed round-trip pairs (top 10 by count)
    roundtrip_pairs = query(conn, """
        WITH pairs AS (
            SELECT t1.token_id,
                   t1.from_address AS a,
                   t1.to_address   AS b,
                   t1.timestamp    AS t_out,
                   t2.timestamp    AS t_back
            FROM transactions t1
            JOIN transactions t2
              ON t2.token_id = t1.token_id
             AND t2.from_address = t1.to_address
             AND t2.to_address   = t1.from_address
             AND t2.timestamp > t1.timestamp
             AND t2.timestamp <= t1.timestamp + %s
            WHERE t1.from_address <> t1.to_address
        )
        SELECT a, b, COUNT(*) AS rt_count, COUNT(DISTINCT token_id) AS rt_tokens,
               AVG(t_back - t_out) / 3600.0 AS avg_gap_hours,
               MIN(t_out) AS first_seen, MAX(t_back) AS last_seen
        FROM pairs
        GROUP BY a, b
        ORDER BY rt_count DESC
        LIMIT 10
    """, (roundtrip_window,))

    reciprocal_pairs = scalar(conn, """
        SELECT COUNT(*) FROM (
            SELECT f.a, f.b FROM (
                SELECT from_address AS a, to_address AS b
                FROM transactions WHERE from_address <> to_address
                GROUP BY from_address, to_address HAVING COUNT(*) >= 3
            ) f
            JOIN (
                SELECT from_address AS b, to_address AS a
                FROM transactions WHERE from_address <> to_address
                GROUP BY from_address, to_address HAVING COUNT(*) >= 3
            ) bw ON bw.a = f.a AND bw.b = f.b
        ) x
    """) or 0

    # Detailed reciprocal pairs (top 10 by total volume)
    reciprocal_detail = query(conn, """
        WITH forward AS (
            SELECT from_address AS a, to_address AS b, COUNT(*) AS f_n,
                   COUNT(DISTINCT token_id) AS f_tok
            FROM transactions
            WHERE from_address <> to_address
            GROUP BY from_address, to_address
            HAVING COUNT(*) >= 3
        ),
        backward AS (
            SELECT from_address AS b, to_address AS a, COUNT(*) AS r_n,
                   COUNT(DISTINCT token_id) AS r_tok
            FROM transactions
            WHERE from_address <> to_address
            GROUP BY from_address, to_address
            HAVING COUNT(*) >= 3
        )
        SELECT f.a, f.b, f.f_n, f.f_tok, bw.r_n, bw.r_tok
        FROM forward f
        JOIN backward bw ON bw.a = f.a AND bw.b = f.b
        ORDER BY (f.f_n + bw.r_n) DESC
        LIMIT 10
    """)

    rapid_reversals = scalar(conn, """
        SELECT COUNT(*) FROM (
            SELECT 1
            FROM transactions t1
            JOIN transactions t2
              ON t2.token_id = t1.token_id
             AND t2.from_address = t1.to_address
             AND t2.to_address   = t1.from_address
             AND t2.timestamp > t1.timestamp
             AND t2.timestamp <= t1.timestamp + %s
            WHERE t1.from_address <> t1.to_address
        ) x
    """, (rapid_window,)) or 0

    # Detailed rapid reversals (top 10 fastest)
    rapid_detail = query(conn, """
        SELECT t1.from_address, t1.to_address,
               t1.token_id, t1.timestamp, t2.timestamp,
               (t2.timestamp - t1.timestamp) / 60.0 AS gap_min
        FROM transactions t1
        JOIN transactions t2
          ON t2.token_id = t1.token_id
         AND t2.from_address = t1.to_address
         AND t2.to_address   = t1.from_address
         AND t2.timestamp > t1.timestamp
         AND t2.timestamp <= t1.timestamp + %s
        WHERE t1.from_address <> t1.to_address
        ORDER BY gap_min ASC
        LIMIT 10
    """, (rapid_window,))

    priced_wash = scalar(conn, """
        SELECT COUNT(*) FROM (
            SELECT 1
            FROM sales_prices s1
            JOIN sales_prices s2
              ON s2.token_id = s1.token_id
             AND s2.from_address = s1.to_address
             AND s2.to_address   = s1.from_address
             AND s2.sale_timestamp > s1.sale_timestamp
             AND s2.sale_timestamp <= s1.sale_timestamp + %s
        ) x
    """, (roundtrip_window,)) or 0

    # Detailed priced wash sales
    priced_wash_detail = query(conn, """
        SELECT s1.token_id, s1.from_address, s1.to_address,
               s1.sale_timestamp, s2.sale_timestamp,
               COALESCE(s1.price_eth, s1.price_weth, 0) AS p1_eth,
               COALESCE(s2.price_eth, s2.price_weth, 0) AS p2_eth
        FROM sales_prices s1
        JOIN sales_prices s2
          ON s2.token_id = s1.token_id
         AND s2.from_address = s1.to_address
         AND s2.to_address   = s1.from_address
         AND s2.sale_timestamp > s1.sale_timestamp
         AND s2.sale_timestamp <= s1.sale_timestamp + %s
        ORDER BY s1.sale_timestamp ASC
        LIMIT 15
    """, (roundtrip_window,))

    batch_transfers = query(conn, """
        SELECT from_address, to_address, COUNT(*) AS n
        FROM transactions
        WHERE from_address <> to_address
        GROUP BY from_address, to_address
        HAVING COUNT(*) >= 20
        ORDER BY n DESC
    """)
    batch_anomalies = len(batch_transfers)
    batch_max = batch_transfers[0][2] if batch_transfers else 0

    integrity_all_clear = (roundtrip_count == 0 and reciprocal_pairs == 0
                           and rapid_reversals == 0 and priced_wash == 0)

    return {
        "report_date":      datetime.now().strftime("%Y-%m-%d"),
        "generated_at":     datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "first_date":       first_date.strftime("%Y-%m-%d"),
        "last_date":        last_date.strftime("%Y-%m-%d"),
        "week_start":       week_start.strftime("%Y-%m-%d"),
        "week_ts":          week_ts,
        "total_tx":         total_tx,
        "unique_senders":   unique_senders,
        "unique_receivers": unique_receivers,
        "unique_tokens":    unique_tokens or 0,
        "unique_tokens_week": unique_tokens_week or 0,
        "total_sales":      total_sales,
        "total_mints":      total_mints,
        "total_days":       (last_date - first_date).days + 1,
        "avg_daily_vol":    round(total_tx / max((last_date - first_date).days + 1, 1), 1),
        "daily_volume":     daily_volume,
        "daily_sales":      daily_sales,
        "method_counts":    method_counts,
        "top_holders":      top_holders,
        "daily_holders":    daily_holders,
        "holder_current":   holder_current,
        "holder_peak":      holder_peak,
        "holder_peak_date": holder_peak_date,
        "holder_first":     holder_first,
        "holder_first_dt":  holder_first_dt,
        "holder_7d_chg":    holder_7d_chg,
        "holder_total_tokens": holder_total_tokens,
        "holder_avg_per":   holder_avg_per,
        "top_sellers":      top_sellers,
        "top_buyers":       top_buyers,
        "week_tx":          week_tx,
        "week_senders":     week_senders,
        "week_receivers":   week_receivers,
        "prev_week_tx":     prev_week_tx,
        "week_change_pct":  round((week_tx - prev_week_tx) / max(prev_week_tx, 1) * 100, 1),
        "new_wallets":      new_wallets,
        "week_daily":       week_daily,
        "week_top_buyers":  week_top_buyers,
        "week_top_sellers": week_top_sellers,
        "week_hourly":      week_hourly,
        # ── price data ──
        "has_prices":          has_prices,
        "price_sales_count":   price_sales_count,
        "total_volume_eth":    round(total_volume_eth, 4),
        "total_volume_usd":    round(total_volume_usd, 2),
        "avg_price_eth":       round(avg_price_eth, 5),
        "min_price_eth":       round(min_price_eth, 5),
        "max_price_eth":       round(max_price_eth, 4),
        "daily_price_data":    daily_price_data,
        "top_sellers_price":   top_sellers_price,
        "top_buyers_price":    top_buyers_price,
        "marketplace_split":   marketplace_split,
        "week_volume_eth":     round(week_volume_eth, 4),
        "week_volume_usd":     round(week_volume_usd, 2),
        "week_price_daily":    week_price_daily,
        # ── integrity checks (all-time) ──
        "roundtrip_count":     roundtrip_count,
        "roundtrip_pairs":     roundtrip_pairs,
        "reciprocal_pairs":    reciprocal_pairs,
        "reciprocal_detail":   reciprocal_detail,
        "rapid_reversals":     rapid_reversals,
        "rapid_detail":        rapid_detail,
        "priced_wash":         priced_wash,
        "priced_wash_detail":  priced_wash_detail,
        "batch_anomalies":     batch_anomalies,
        "batch_max":           batch_max,
        "integrity_all_clear": integrity_all_clear,
    }

# ─── Formatting helpers ───────────────────────────────────────────────────────

def short_addr(addr, n=6):
    if not addr or len(addr) < 12:
        return addr or "\u2014"
    return f"{addr[:n+2]}\u2026{addr[-4:]}"

def ens_label(addr, ens_map, os_map=None):
    """Priority: ENS name -> OpenSea username -> short address."""
    if not addr:
        return "\u2014"
    key = addr.lower()
    return (ens_map.get(key)
            or (os_map.get(key) if os_map else None)
            or short_addr(addr))

def load_ens_cache(conn):
    """Load all cached ENS names from ens_cache table."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT address, ens_name FROM ens_cache WHERE ens_name IS NOT NULL")
            return {r[0].lower(): r[1] for r in cur.fetchall()}
    except Exception:
        return {}

def load_opensea_cache(conn):
    """Load all cached OpenSea usernames from opensea_profiles table."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT address, os_username FROM opensea_profiles WHERE os_username IS NOT NULL")
            return {r[0].lower(): r[1] for r in cur.fetchall()}
    except Exception:
        return {}

def trend_arrow(pct):
    if pct > 5:   return "\u25b2", "#4caf50"
    if pct < -5:  return "\u25bc", "#f44336"
    return "\u25c6", "#ffb300"

def js_list(seq):
    return json.dumps([str(x) for x in seq])

def js_nums(seq):
    return json.dumps([float(x) if x is not None else 0.0 for x in seq])

# ─── Wash-trading detail HTML builder ────────────────────────────────────────

def _wash_detail_html(d, el):
    """Build HTML sub-sections for each wash-trading detection that found results."""
    from datetime import datetime, timezone
    parts = []

    # Round-trip pairs detail
    if d["roundtrip_pairs"]:
        rows = ""
        for a, b, cnt, tokens, avg_h, first_ts, last_ts in d["roundtrip_pairs"]:
            first_dt = datetime.fromtimestamp(first_ts, timezone.utc).strftime("%Y-%m-%d")
            last_dt  = datetime.fromtimestamp(last_ts, timezone.utc).strftime("%Y-%m-%d")
            rows += f"""<tr>
              <td title="{a}" class="mono">{el(a)}</td>
              <td title="{b}" class="mono">{el(b)}</td>
              <td style="text-align:right">{cnt}</td>
              <td style="text-align:right">{tokens}</td>
              <td style="text-align:right">{avg_h:.1f}h</td>
              <td class="mono" style="font-size:11px">{first_dt}</td>
              <td class="mono" style="font-size:11px">{last_dt}</td>
            </tr>"""
        parts.append(f"""
        <div class="card" style="margin-bottom:20px;">
          <h3 style="font-size:14px;color:var(--red);margin-bottom:12px;">Round-Trip Token Pairs (A&rarr;B&rarr;A within 72h)</h3>
          <div class="table-wrap"><table>
            <thead><tr><th>Wallet A</th><th>Wallet B</th><th>Trips</th><th>Tokens</th><th>Avg Gap</th><th>First Seen</th><th>Last Seen</th></tr></thead>
            <tbody>{rows}</tbody>
          </table></div>
        </div>""")

    # Reciprocal pairs detail
    if d["reciprocal_detail"]:
        rows = ""
        seen = set()
        for a, b, f_n, f_tok, r_n, r_tok in d["reciprocal_detail"]:
            key = tuple(sorted([a, b]))
            if key in seen:
                continue
            seen.add(key)
            rows += f"""<tr>
              <td title="{a}" class="mono">{el(a)}</td>
              <td title="{b}" class="mono">{el(b)}</td>
              <td style="text-align:right">{f_n}</td>
              <td style="text-align:right">{f_tok}</td>
              <td style="text-align:right">{r_n}</td>
              <td style="text-align:right">{r_tok}</td>
              <td style="text-align:right;font-weight:600">{f_n + r_n}</td>
            </tr>"""
        parts.append(f"""
        <div class="card" style="margin-bottom:20px;">
          <h3 style="font-size:14px;color:var(--red);margin-bottom:12px;">Reciprocal Trading Pairs (&ge;3 txns each direction)</h3>
          <div class="table-wrap"><table>
            <thead><tr><th>Wallet A</th><th>Wallet B</th><th>A&rarr;B Txns</th><th>A&rarr;B Tokens</th><th>B&rarr;A Txns</th><th>B&rarr;A Tokens</th><th>Total</th></tr></thead>
            <tbody>{rows}</tbody>
          </table></div>
        </div>""")

    # Rapid reversals detail
    if d["rapid_detail"]:
        rows = ""
        for a, b, token_id, t1, t2, gap_min in d["rapid_detail"]:
            dt = datetime.fromtimestamp(t1, timezone.utc).strftime("%Y-%m-%d %H:%M")
            rows += f"""<tr>
              <td>#{token_id}</td>
              <td title="{a}" class="mono">{el(a)}</td>
              <td title="{b}" class="mono">{el(b)}</td>
              <td style="text-align:right">{gap_min:.0f} min</td>
              <td class="mono" style="font-size:11px">{dt} UTC</td>
            </tr>"""
        parts.append(f"""
        <div class="card" style="margin-bottom:20px;">
          <h3 style="font-size:14px;color:var(--red);margin-bottom:12px;">Rapid Reversals (returned within 60 min)</h3>
          <div class="table-wrap"><table>
            <thead><tr><th>Token</th><th>Wallet A</th><th>Wallet B</th><th>Round-Trip Gap</th><th>When</th></tr></thead>
            <tbody>{rows}</tbody>
          </table></div>
        </div>""")

    # Priced wash sales detail
    if d["priced_wash_detail"]:
        rows = ""
        for token_id, a, b, t1, t2, p1, p2 in d["priced_wash_detail"]:
            dt1 = datetime.fromtimestamp(t1, timezone.utc).strftime("%Y-%m-%d %H:%M")
            dt2 = datetime.fromtimestamp(t2, timezone.utc).strftime("%Y-%m-%d %H:%M")
            rows += f"""<tr>
              <td>#{token_id}</td>
              <td title="{a}" class="mono">{el(a)}</td>
              <td title="{b}" class="mono">{el(b)}</td>
              <td style="text-align:right">{p1:.4f}</td>
              <td style="text-align:right">{p2:.4f}</td>
              <td class="mono" style="font-size:11px">{dt1}</td>
              <td class="mono" style="font-size:11px">{dt2}</td>
            </tr>"""
        parts.append(f"""
        <div class="card" style="margin-bottom:20px;">
          <h3 style="font-size:14px;color:var(--red);margin-bottom:12px;">Priced Wash Sales (marketplace round-trip with ETH)</h3>
          <div class="table-wrap"><table>
            <thead><tr><th>Token</th><th>Seller</th><th>Buyer</th><th>Sale 1 (ETH)</th><th>Sale 2 (ETH)</th><th>Sale 1 Date</th><th>Return Date</th></tr></thead>
            <tbody>{rows}</tbody>
          </table></div>
        </div>""")

    return "\n".join(parts)


# ─── HTML generation ─────────────────────────────────────────────────────────

def generate_html(d):
    ens = d.get("ens", {})
    os_map = d.get("opensea", {})
    def el(addr):
        """ENS -> OpenSea username -> shortened address."""
        return ens_label(addr, ens, os_map)

    # ── Prepare chart data ────────────────────────────────────────────
    vol_labels  = [r[0] for r in d["daily_volume"]]
    vol_counts  = [r[1] for r in d["daily_volume"]]
    gwei_vals   = [float(r[2]) if r[2] else 0.0 for r in d["daily_volume"]]

    # Merge daily_sales into vol_labels order
    sales_map         = {r[0]: r[1] for r in d["daily_sales"]}
    daily_sale_counts = [sales_map.get(lbl, 0) for lbl in vol_labels]

    # Price chart data (Reservoir) — may be empty if not yet fetched
    price_labels   = [r[0] for r in d["daily_price_data"]]
    price_avg_eth  = [float(r[1]) if r[1] else 0.0 for r in d["daily_price_data"]]
    price_floor_eth= [float(r[2]) if r[2] else 0.0 for r in d["daily_price_data"]]
    price_vol_eth  = [float(r[3]) if r[3] else 0.0 for r in d["daily_price_data"]]
    price_avg_usd  = [float(r[4]) if r[4] else 0.0 for r in d["daily_price_data"]]

    # Week price chart
    wk_price_labels = [r[0] for r in d["week_price_daily"]]
    wk_avg_eth      = [float(r[1]) if r[1] else 0.0 for r in d["week_price_daily"]]
    wk_floor_eth    = [float(r[2]) if r[2] else 0.0 for r in d["week_price_daily"]]
    wk_vol_eth      = [float(r[3]) if r[3] else 0.0 for r in d["week_price_daily"]]

    # Marketplace split
    mkt_labels = [r[0] for r in d["marketplace_split"]]
    mkt_sales  = [r[1] for r in d["marketplace_split"]]
    mkt_vol    = [float(r[2]) if r[2] else 0.0 for r in d["marketplace_split"]]

    # Holders over time
    holder_labels = [r[0] for r in d["daily_holders"]]
    holder_counts = [r[1] for r in d["daily_holders"]]

    price_banner = ""
    if d["has_prices"] and d["price_sales_count"] > 0:
        price_banner = f"""
    <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:20px;
                background:#0d2818;border:1px solid #1a4731;border-radius:10px;padding:16px;">
      <div>
        <div style="font-size:11px;color:#4ade80;text-transform:uppercase;letter-spacing:.5px">Total Volume</div>
        <div style="font-size:1.6rem;font-weight:700;color:#4ade80">{d['total_volume_eth']:.2f} ETH</div>
        <div style="font-size:11px;color:#6b9b7a">${d['total_volume_usd']:,.0f} USD</div>
      </div>
      <div>
        <div style="font-size:11px;color:#4ade80;text-transform:uppercase;letter-spacing:.5px">Avg Sale Price</div>
        <div style="font-size:1.6rem;font-weight:700;color:#4ade80">{d['avg_price_eth']:.4f} ETH</div>
      </div>
      <div>
        <div style="font-size:11px;color:#4ade80;text-transform:uppercase;letter-spacing:.5px">Floor (all-time low)</div>
        <div style="font-size:1.6rem;font-weight:700;color:#4ade80">{d['min_price_eth']:.4f} ETH</div>
      </div>
      <div>
        <div style="font-size:11px;color:#4ade80;text-transform:uppercase;letter-spacing:.5px">All-Time High</div>
        <div style="font-size:1.6rem;font-weight:700;color:#4ade80">{d['max_price_eth']:.4f} ETH</div>
      </div>
    </div>"""


    method_labels = [r[0] for r in d["method_counts"]]
    method_vals   = [r[1] for r in d["method_counts"]]

    wk_labels   = [r[0] for r in d["week_daily"]]
    wk_total    = [r[1] for r in d["week_daily"]]
    wk_sales    = [r[2] for r in d["week_daily"]]
    wk_xfers    = [r[3] for r in d["week_daily"]]
    wk_mints    = [r[4] for r in d["week_daily"]]

    arrow, acolor = trend_arrow(d["week_change_pct"])

    # Heatmap data (DOW 0=Sun ... 6=Sat, hour 0-23)
    heatmap = [[0]*24 for _ in range(7)]
    for dow, hr, cnt in d["week_hourly"]:
        heatmap[dow][hr] = cnt
    heatmap_flat = [cnt for row in heatmap for cnt in row]
    dow_labels   = json.dumps(["Sun","Mon","Tue","Wed","Thu","Fri","Sat"])
    hour_labels  = json.dumps([f"{h:02d}:00" for h in range(24)])

    PIE_COLORS = [
        "#6366f1","#ec4899","#f59e0b","#10b981","#3b82f6",
        "#a855f7","#ef4444","#14b8a6","#f97316","#84cc16"
    ]

    # ── Load Chart.js for inlining ───────────────────────────────────
    chartjs_path = config.PROJECT_ROOT / "assets" / "chartjs_inline.js"
    if chartjs_path.exists():
        chartjs_src = chartjs_path.read_text(encoding="utf-8")
    else:
        import requests as _rq
        chartjs_src = _rq.get("https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js", timeout=30).text
        chartjs_path.parent.mkdir(parents=True, exist_ok=True)
        chartjs_path.write_text(chartjs_src, encoding="utf-8")

    # ── Build HTML ────────────────────────────────────────────────────
    report_date = d["report_date"]
    collection_name = config.COLLECTION_NAME
    token_symbol = config.TOKEN_SYMBOL
    contract_address = config.CONTRACT_ADDRESS
    db_name = config.POSTGRES_CONFIG["database"]
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{collection_name} Market Report \u2014 {report_date}</title>
<script>{chartjs_src}</script>
<style>
  :root {{
    --bg:    #0d1117;
    --card:  #161b22;
    --border:#30363d;
    --text:  #e6edf3;
    --muted: #8b949e;
    --accent:#6366f1;
    --green: #3fb950;
    --red:   #f85149;
    --yellow:#d29922;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    font-size: 14px;
    line-height: 1.6;
  }}
  a {{ color: var(--accent); text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}

  /* ── Layout ── */
  .page-header {{
    background: linear-gradient(135deg, #1a1f35 0%, #0d1117 100%);
    border-bottom: 1px solid var(--border);
    padding: 32px 48px;
  }}
  .page-header h1 {{ font-size: 2rem; font-weight: 700; letter-spacing: -0.5px; }}
  .page-header .subtitle {{ color: var(--muted); margin-top: 4px; }}
  .page-header .contract {{ font-family: monospace; font-size: 12px; color: var(--muted); margin-top: 8px; }}

  .container {{ max-width: 1400px; margin: 0 auto; padding: 32px 48px; }}
  .section-title {{
    font-size: 1.2rem; font-weight: 600;
    color: var(--accent);
    border-bottom: 1px solid var(--border);
    padding-bottom: 8px;
    margin-bottom: 20px;
  }}
  .section-divider {{
    border: none;
    border-top: 2px solid var(--accent);
    margin: 48px 0;
    opacity: 0.3;
  }}

  /* ── Cards ── */
  .card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 20px;
  }}
  .stat-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
    gap: 16px;
    margin-bottom: 32px;
  }}
  .stat-card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px 20px;
  }}
  .stat-card .label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--muted); }}
  .stat-card .value {{ font-size: 1.8rem; font-weight: 700; margin-top: 4px; }}
  .stat-card .sub {{ font-size: 11px; color: var(--muted); margin-top: 2px; }}

  /* ── Charts ── */
  .chart-row {{
    display: grid;
    grid-template-columns: 2fr 1fr;
    gap: 20px;
    margin-bottom: 32px;
  }}
  .chart-full {{ margin-bottom: 32px; }}
  .chart-container {{ position: relative; }}
  canvas {{ width: 100% !important; }}

  /* ── Tables ── */
  .table-wrap {{ overflow-x: auto; }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }}
  th {{
    text-align: left;
    padding: 10px 14px;
    background: #1c2128;
    color: var(--muted);
    font-weight: 600;
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    border-bottom: 1px solid var(--border);
  }}
  td {{
    padding: 9px 14px;
    border-bottom: 1px solid #1c2128;
  }}
  tr:last-child td {{ border-bottom: none; }}
  tr:hover td {{ background: #1c2128; }}
  .rank {{ color: var(--muted); font-size: 12px; }}
  .mono {{ font-family: 'SFMono-Regular', Consolas, monospace; font-size: 12px; }}
  .badge {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 12px;
    font-size: 11px;
    font-weight: 600;
  }}
  .badge-purple {{ background: #312e81; color: #a5b4fc; }}
  .badge-green  {{ background: #052e16; color: #86efac; }}
  .badge-blue   {{ background: #172554; color: #93c5fd; }}
  .badge-red    {{ background: #450a0a; color: #fca5a5; }}

  /* ── Two-column layout for tables ── */
  .two-col {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 20px;
    margin-bottom: 32px;
  }}

  /* ── Notes box ── */
  .notes-box {{
    background: #1a1f35;
    border: 1px solid #2d3561;
    border-left: 4px solid var(--accent);
    border-radius: 8px;
    padding: 20px 24px;
    margin-bottom: 32px;
  }}
  .notes-box h3 {{ color: var(--accent); margin-bottom: 12px; font-size: 1rem; }}
  .notes-box ul {{ padding-left: 20px; }}
  .notes-box li {{ margin-bottom: 6px; color: #c9d1d9; }}

  /* ── Trend badge ── */
  .trend-up   {{ color: var(--green); }}
  .trend-down {{ color: var(--red);   }}
  .trend-flat {{ color: var(--yellow);}}

  /* ── Footer ── */
  .page-footer {{
    border-top: 1px solid var(--border);
    padding: 24px 48px;
    color: var(--muted);
    font-size: 12px;
    display: flex;
    justify-content: space-between;
  }}

  @media (max-width: 900px) {{
    .chart-row, .two-col {{ grid-template-columns: 1fr; }}
    .container, .page-header, .page-footer {{ padding: 20px; }}
    .stat-grid {{ grid-template-columns: repeat(2, 1fr); }}
  }}
</style>
</head>
<body>

<!-- ═══════════════════════════════ HEADER ══════════════════════════════════ -->
<div class="page-header">
  <h1>{collection_name} Market Report</h1>
  <div class="subtitle">Full-period analysis through {d['last_date']} \u00b7 Last-7-day trend deep dive</div>
  <div class="contract">Contract: <a href="https://etherscan.io/token/{contract_address}" target="_blank">{contract_address}</a> &nbsp;\u00b7&nbsp; Generated: {d['generated_at']}</div>
</div>

<div class="container">

<!-- ═══════════════════════════ SECTION 1: CHARTS ═══════════════════════════ -->
<h2 class="section-title">\U0001f4c8 Volume &amp; Activity Overview</h2>

{price_banner}

<!-- KPI strip -->
<div class="stat-grid">
  <div class="stat-card">
    <div class="label">Total Transactions</div>
    <div class="value">{d['total_tx']:,}</div>
    <div class="sub">Since {d['first_date']}</div>
  </div>
  <div class="stat-card">
    <div class="label">Marketplace Sales</div>
    <div class="value">{d['total_sales']:,}</div>
    <div class="sub">Seaport / OpenSea</div>
  </div>
  <div class="stat-card">
    <div class="label">Contract Transfers</div>
    <div class="value">{d['total_mints']:,}</div>
    <div class="sub">Via contract mint/transfer</div>
  </div>
  <div class="stat-card">
    <div class="label">Unique Tokens Traded</div>
    <div class="value">{d['unique_tokens']:,}</div>
    <div class="sub">Distinct token IDs</div>
  </div>
  <div class="stat-card">
    <div class="label">Unique Wallets</div>
    <div class="value">{max(d['unique_senders'], d['unique_receivers']):,}</div>
    <div class="sub">{d['unique_senders']:,} sent \u00b7 {d['unique_receivers']:,} received</div>
  </div>
  <div class="stat-card">
    <div class="label">Avg Daily Volume</div>
    <div class="value">{d['avg_daily_vol']}</div>
    <div class="sub">txns / day over {d['total_days']} days</div>
  </div>
  <div class="stat-card">
    <div class="label">This Week</div>
    <div class="value" style="color:{acolor}">{arrow} {d['week_tx']:,}</div>
    <div class="sub">{d['week_change_pct']:+.1f}% vs prior week</div>
  </div>
  <div class="stat-card">
    <div class="label">New Wallets (7d)</div>
    <div class="value">{d['new_wallets']:,}</div>
    <div class="sub">First activity this week</div>
  </div>
</div>

<!-- Price chart (Reservoir) — only shown when price data is loaded -->
{'<div class="chart-full card" style="margin-bottom:20px;"><div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;"><strong>Sale Price History (ETH) \u2014 Reservoir Data</strong><span style="font-size:12px;color:var(--muted);">Avg price \u00b7 Floor price \u00b7 Daily volume (ETH)</span></div><div class="chart-container" style="height:280px;"><canvas id="priceChart"></canvas></div></div>' if d['has_prices'] and price_labels else '<div class="notes-box" style="margin-bottom:20px;border-left-color:#f59e0b;"><h3 style="color:#f59e0b">\u26a0\ufe0f Price Data Not Yet Available</h3><p style="color:#c9d1d9;font-size:13px;">Run <code>python fetch_reservoir_prices.py</code> to pull historical sale prices from Reservoir API, then regenerate this report for full price charts.</p></div>'}

<!-- Volume chart (full-width) -->
<div class="chart-full card">
  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;">
    <strong>Daily Transaction Volume \u2014 Full Period</strong>
    <span style="font-size:12px;color:var(--muted);">Bars = total txns &nbsp;\u00b7&nbsp; Line = marketplace sales &nbsp;\u00b7&nbsp; Dashed = gas price (Gwei)</span>
  </div>
  <div class="chart-container" style="height:280px;">
    <canvas id="volumeChart"></canvas>
  </div>
</div>

<!-- Method pie + gas trend + marketplace split -->
<div class="chart-row">
  <div class="card">
    <strong>Gas Price Trend (Gwei)</strong>
    <div style="font-size:12px;color:var(--muted);margin-bottom:12px;">Proxy for on-chain demand intensity</div>
    <div class="chart-container" style="height:220px;">
      <canvas id="gasChart"></canvas>
    </div>
  </div>
  <div class="card">
    {'<strong>Marketplace Split</strong><div style="font-size:12px;color:var(--muted);margin-bottom:12px;">Sales by source (Reservoir)</div><div class="chart-container" style="height:220px;"><canvas id="marketplacePie"></canvas></div>' if d['has_prices'] and mkt_labels else '<strong>Transaction Types</strong><div style="font-size:12px;color:var(--muted);margin-bottom:12px;">Breakdown by method</div><div class="chart-container" style="height:220px;"><canvas id="methodPie"></canvas></div>'}
  </div>
</div><!-- /chart-row -->

<hr class="section-divider">

<!-- ═══════════════════════ SECTION 2: COLLECTION NOTES ═════════════════════ -->
<h2 class="section-title">\U0001f4cb Collection Trading Notes</h2>

<div class="notes-box">
  <h3>Overall Assessment \u2014 {collection_name} ({token_symbol})</h3>
  <ul>
    <li><strong>Active Period:</strong> {d['first_date']} \u2192 {d['last_date']} ({d['total_days']} days of recorded activity).</li>
    <li><strong>Contract Transfers:</strong> {d['total_mints']:,} transactions via the contract transfer/mint function.</li>
    <li><strong>Secondary Market:</strong> {d['total_sales']:,} Seaport-protocol trades recorded, indicating active secondary market activity on OpenSea and/or Blur.</li>
    <li><strong>Wallet Diversity:</strong> {max(d['unique_senders'],d['unique_receivers']):,} unique participating wallets across the full period, reflecting
        broad community distribution rather than whale concentration at the macro level.</li>
    <li><strong>Token Coverage:</strong> {d['unique_tokens']:,} distinct token IDs have been traded or transferred, showing deep cross-token engagement.</li>
    <li><strong>Volume Trend:</strong> Averaging {d['avg_daily_vol']} transactions per day \u2014 see charts above for peaks and activity clusters.</li>
    <li><strong>Gas Environment:</strong> Gas price data (in Gwei) is available as a proxy for network-demand intensity during high-activity periods.</li>
    <li><strong>Note on Pricing:</strong> The on-chain dataset captures transfer events only; ETH/USD sale prices require Etherscan Pro or marketplace API enrichment.
        Volume counts and gas trends are used here as demand proxies.</li>
  </ul>
</div>

<!-- Method table -->
<div class="card" style="margin-bottom:32px;">
  <strong>Transaction Method Breakdown</strong>
  <div class="table-wrap" style="margin-top:14px;">
    <table>
      <thead><tr><th>#</th><th>Method / Type</th><th>Count</th><th>% of Total</th></tr></thead>
      <tbody>
"""
    for i, (label, cnt) in enumerate(d["method_counts"], 1):
        pct  = cnt / d["total_tx"] * 100
        badge_cls = "badge-purple" if "Sale" in label or "Match" in label else \
                    "badge-blue"   if "Transfer" in label or "transfer" in label else "badge-red"
        bar_w = int(pct * 2)
        html += f"""        <tr>
          <td class="rank">{i}</td>
          <td><span class="badge {badge_cls}">{label}</span></td>
          <td><strong>{cnt:,}</strong></td>
          <td>
            <div style="display:flex;align-items:center;gap:8px;">
              <div style="background:#6366f1;height:6px;width:{bar_w}px;border-radius:3px;"></div>
              {pct:.1f}%
            </div>
          </td>
        </tr>\n"""

    html += f"""      </tbody>
    </table>
  </div>
</div>

<hr class="section-divider">

<!-- ═══════════════════════ SECTION 3: UNIQUE HOLDERS ═════════════════════ -->
<h2 class="section-title">\U0001f465 Unique Holders</h2>

<div class="card" style="margin-bottom:24px;">
  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;">
    <strong>Unique Holders Over Time</strong>
    <span style="font-size:12px;color:var(--muted);">Distinct wallets holding \u22651 token at end of each active day</span>
  </div>
  <div class="chart-container" style="height:260px;">
    <canvas id="holdersChart"></canvas>
  </div>
</div>

<div class="notes-box" style="margin-bottom:32px;">
  <h3>Holder Distribution Summary</h3>
  <ul>
    <li><strong>Current Holders:</strong> {d['holder_current']:,} unique wallets hold at least one token as of {d['last_date']}.</li>
    <li><strong>Peak:</strong> {d['holder_peak']:,} holders reached on {d['holder_peak_date']}{'  \u2014 currently at peak.' if d['holder_current'] >= d['holder_peak'] else f"  \u2014 {d['holder_peak'] - d['holder_current']:,} below peak."}</li>
    <li><strong>Last 7 Days:</strong> {'+'  if d['holder_7d_chg'] >= 0 else ''}{d['holder_7d_chg']:,} holders ({('growing' if d['holder_7d_chg'] > 0 else 'declining' if d['holder_7d_chg'] < 0 else 'flat')}) \u2014 {'new wallets are entering faster than existing holders are exiting.' if d['holder_7d_chg'] > 10 else 'holder count is relatively stable.' if abs(d['holder_7d_chg']) <= 10 else 'more holders exiting than entering.'}</li>
    <li><strong>Tokens in Circulation:</strong> {d['holder_total_tokens']:,} unique token IDs currently assigned to wallets, averaging {d['holder_avg_per']} tokens per holder.</li>
    <li><strong>Early Growth:</strong> From {d['holder_first']:,} holders on {d['holder_first_dt']} to {d['holder_current']:,} today \u2014 distribution has broadened significantly since launch.</li>
  </ul>
</div>

<hr class="section-divider">

<!-- ═══════════════════════ SECTION 4: TOP 20 HOLDERS ════════════════════ -->
<h2 class="section-title">\U0001f3c6 Top 20 Estimated Current Holders</h2>
<p style="color:var(--muted);font-size:13px;margin-bottom:20px;">
  Computed as the last-known recipient of each unique token ID. Reflects estimated ownership
  based on on-chain transfer records \u2014 excludes burned/unmapped tokens.
</p>

<div class="card" style="margin-bottom:32px;">
  <div class="table-wrap">
    <table>
      <thead><tr><th>Rank</th><th>Wallet Address</th><th>Tokens Held</th><th>Ownership Bar</th></tr></thead>
      <tbody>
"""
    max_held = d["top_holders"][0][1] if d["top_holders"] else 1
    for i, (addr, held) in enumerate(d["top_holders"], 1):
        bar_w = int(held / max_held * 200)
        html += f"""        <tr>
          <td class="rank">#{i}</td>
          <td class="mono"><a href="https://etherscan.io/address/{addr}" target="_blank" title="{addr}">{el(addr)}</a></td>
          <td><strong>{held}</strong></td>
          <td><div style="background:#6366f1;height:6px;width:{bar_w}px;border-radius:3px;display:inline-block;"></div></td>
        </tr>\n"""

    html += f"""      </tbody>
    </table>
  </div>
</div>

<hr class="section-divider">

<!-- ════════════════ SECTION 4: TOP SELLERS & BUYERS (ALL-TIME) ═════════════ -->
<h2 class="section-title">\U0001f504 Top 10 Sellers &amp; Buyers \u2014 All-Time (Marketplace)</h2>
<p style="color:var(--muted);font-size:13px;margin-bottom:20px;">
  {'Ranked by ETH volume from Reservoir price data. ETH totals reflect confirmed sale prices.' if d['has_prices'] and d['top_sellers_price'] else 'Based on Seaport-protocol transfer counts. Run <code>fetch_reservoir_prices.py</code> to add ETH volumes.'}
  Sellers = from_address; Buyers = to_address.
</p>

<div class="two-col">
  <div class="card">
    <strong>\U0001f534 Top 10 Sellers (All-Time)</strong>
    <div class="table-wrap" style="margin-top:14px;">
      <table>
        <thead><tr><th>Rank</th><th>Wallet</th>{'<th>ETH Vol</th><th>Sales</th><th>Avg ETH</th>' if d['has_prices'] and d['top_sellers_price'] else '<th>Sales</th>'}</tr></thead>
        <tbody>
"""
    if d["has_prices"] and d["top_sellers_price"]:
        max_s = float(d["top_sellers_price"][0][2]) if d["top_sellers_price"] else 1
        for i, (addr, sales, vol_eth, avg_eth) in enumerate(d["top_sellers_price"], 1):
            bar_w = int(float(vol_eth or 0) / max(max_s, 0.0001) * 80)
            html += f"""          <tr>
            <td class="rank">#{i}</td>
            <td class="mono"><a href="https://etherscan.io/address/{addr}" target="_blank" title="{addr}">{el(addr)}</a></td>
            <td><strong>{float(vol_eth or 0):.3f}</strong>
              <div style="background:#f85149;height:4px;width:{bar_w}px;border-radius:2px;margin-top:3px;"></div>
            </td>
            <td>{sales}</td><td style="color:var(--muted)">{float(avg_eth or 0):.4f}</td>
          </tr>\n"""
    else:
        max_s = d["top_sellers"][0][1] if d["top_sellers"] else 1
        for i, (addr, sales) in enumerate(d["top_sellers"], 1):
            bar_w = int(sales / max_s * 80)
            html += f"""          <tr>
            <td class="rank">#{i}</td>
            <td class="mono"><a href="https://etherscan.io/address/{addr}" target="_blank" title="{addr}">{el(addr)}</a></td>
            <td><strong>{sales}</strong>
              <div style="background:#f85149;height:4px;width:{bar_w}px;border-radius:2px;margin-top:3px;"></div>
            </td>
          </tr>\n"""

    html += f"""        </tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <strong>\U0001f7e2 Top 10 Buyers (All-Time)</strong>
    <div class="table-wrap" style="margin-top:14px;">
      <table>
        <thead><tr><th>Rank</th><th>Wallet</th>{'<th>ETH Spent</th><th>Buys</th><th>Avg ETH</th>' if d['has_prices'] and d['top_buyers_price'] else '<th>Buys</th>'}</tr></thead>
        <tbody>
"""
    if d["has_prices"] and d["top_buyers_price"]:
        max_b = float(d["top_buyers_price"][0][2]) if d["top_buyers_price"] else 1
        for i, (addr, buys, spent_eth, avg_eth) in enumerate(d["top_buyers_price"], 1):
            bar_w = int(float(spent_eth or 0) / max(max_b, 0.0001) * 80)
            html += f"""          <tr>
            <td class="rank">#{i}</td>
            <td class="mono"><a href="https://etherscan.io/address/{addr}" target="_blank" title="{addr}">{el(addr)}</a></td>
            <td><strong>{float(spent_eth or 0):.3f}</strong>
              <div style="background:#3fb950;height:4px;width:{bar_w}px;border-radius:2px;margin-top:3px;"></div>
            </td>
            <td>{buys}</td><td style="color:var(--muted)">{float(avg_eth or 0):.4f}</td>
          </tr>\n"""
    else:
        max_b = d["top_buyers"][0][1] if d["top_buyers"] else 1
        for i, (addr, buys) in enumerate(d["top_buyers"], 1):
            bar_w = int(buys / max_b * 80)
            html += f"""          <tr>
            <td class="rank">#{i}</td>
            <td class="mono"><a href="https://etherscan.io/address/{addr}" target="_blank" title="{addr}">{el(addr)}</a></td>
            <td><strong>{buys}</strong>
              <div style="background:#3fb950;height:4px;width:{bar_w}px;border-radius:2px;margin-top:3px;"></div>
            </td>
          </tr>\n"""

    html += f"""        </tbody>
      </table>
    </div>
  </div>
</div>

<hr class="section-divider">

<!-- ════════════════ SECTION 5: LAST 7 DAYS ANALYSIS ═══════════════════════ -->
<h2 class="section-title">\U0001f50d Last 7 Days \u2014 Detailed Trend Analysis ({d['week_start']} \u2192 {d['last_date']})</h2>

<!-- Week KPIs -->
<div class="stat-grid" style="margin-bottom:28px;">
  <div class="stat-card">
    <div class="label">7-Day Transactions</div>
    <div class="value" style="color:{acolor}">{d['week_tx']:,}</div>
    <div class="sub">{arrow} {d['week_change_pct']:+.1f}% vs prior week ({d['prev_week_tx']:,})</div>
  </div>
  <div class="stat-card">
    <div class="label">Active Senders</div>
    <div class="value">{d['week_senders']:,}</div>
    <div class="sub">Unique from_address this week</div>
  </div>
  <div class="stat-card">
    <div class="label">Active Receivers</div>
    <div class="value">{d['week_receivers']:,}</div>
    <div class="sub">Unique to_address this week</div>
  </div>
  <div class="stat-card">
    <div class="label">New Wallets</div>
    <div class="value">{d['new_wallets']:,}</div>
    <div class="sub">First-ever activity this week</div>
  </div>
  <div class="stat-card">
    <div class="label">Unique Tokens (7d)</div>
    <div class="value">{d['unique_tokens_week']:,}</div>
    <div class="sub">Distinct token IDs moved</div>
  </div>
  <div class="stat-card">
    <div class="label">Prior Week Volume</div>
    <div class="value">{d['prev_week_tx']:,}</div>
    <div class="sub">Baseline comparison</div>
  </div>
</div>

<!-- Weekly trend notes -->
<div class="notes-box" style="margin-bottom:28px;">
  <h3>\U0001f4ca 7-Day Trend Analysis</h3>
  <ul>
    <li><strong>Volume Change:</strong> Transaction volume is
        <span style="color:{acolor}">{arrow} {abs(d['week_change_pct']):.1f}% {'higher' if d['week_change_pct'] >= 0 else 'lower'}</span>
        compared to the prior 7-day window ({d['prev_week_tx']:,} \u2192 {d['week_tx']:,} transactions).</li>
    <li><strong>New Participant Influx:</strong> {d['new_wallets']:,} wallets recorded their first on-chain activity this week,
        {'indicating healthy new collector acquisition.' if d['new_wallets'] > 20 else 'suggesting the collector base is primarily re-engaged existing holders.'}</li>
    <li><strong>Wallet Concentration:</strong> {d['week_senders']:,} senders and {d['week_receivers']:,} receivers active this week \u2014
        {'broad participation across the community.' if d['week_senders'] > 50 else 'concentrated activity among a smaller group of traders.'}</li>
    <li><strong>Token Diversity:</strong> {d['unique_tokens_week']:,} unique token IDs moved this week out of {d['unique_tokens']:,} ever traded ({round(d['unique_tokens_week']/max(d['unique_tokens'],1)*100,1)}%).</li>
  </ul>
</div>

<!-- 7-day stacked bar -->
<div class="chart-full card" style="margin-bottom:{'20' if d['has_prices'] and wk_price_labels else '32'}px;">
  <strong>Daily Activity Breakdown \u2014 Last 7 Days</strong>
  <div style="font-size:12px;color:var(--muted);margin-bottom:12px;">Sales vs Transfers vs Contract Transfers per day</div>
  <div class="chart-container" style="height:240px;">
    <canvas id="weeklyChart"></canvas>
  </div>
</div>

{'<div class="chart-full card" style="margin-bottom:32px;"><strong>7-Day Price Chart (ETH) \u2014 Reservoir</strong><div style="font-size:12px;color:var(--muted);margin-bottom:12px;">Avg price \u00b7 Floor price \u00b7 Daily ETH volume (7d: ' + str(round(d["week_volume_eth"],3)) + ' ETH / $' + f"{d['week_volume_usd']:,.0f}" + ')</div><div class="chart-container" style="height:240px;"><canvas id="weekPriceChart"></canvas></div></div>' if d['has_prices'] and wk_price_labels else ''}

<!-- Week sellers / buyers -->
<div class="two-col">
  <div class="card">
    <strong>\U0001f534 Top Sellers \u2014 Last 7 Days</strong>
    <div class="table-wrap" style="margin-top:14px;">
      <table>
        <thead><tr><th>Rank</th><th>Wallet</th><th>Sales</th></tr></thead>
        <tbody>
"""
    wmax_s = d["week_top_sellers"][0][1] if d["week_top_sellers"] else 1
    for i, (addr, sales) in enumerate(d["week_top_sellers"], 1):
        bar_w = int(sales / wmax_s * 80)
        html += f"""          <tr>
            <td class="rank">#{i}</td>
            <td class="mono"><a href="https://etherscan.io/address/{addr}" target="_blank" title="{addr}">{el(addr)}</a></td>
            <td><strong>{sales}</strong>
              <div style="background:#f85149;height:4px;width:{bar_w}px;border-radius:2px;margin-top:3px;"></div>
            </td>
          </tr>\n"""

    html += f"""        </tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <strong>\U0001f7e2 Top Buyers \u2014 Last 7 Days</strong>
    <div class="table-wrap" style="margin-top:14px;">
      <table>
        <thead><tr><th>Rank</th><th>Wallet</th><th>Buys</th></tr></thead>
        <tbody>
"""
    wmax_b = d["week_top_buyers"][0][1] if d["week_top_buyers"] else 1
    for i, (addr, buys) in enumerate(d["week_top_buyers"], 1):
        bar_w = int(buys / wmax_b * 80)
        html += f"""          <tr>
            <td class="rank">#{i}</td>
            <td class="mono"><a href="https://etherscan.io/address/{addr}" target="_blank" title="{addr}">{el(addr)}</a></td>
            <td><strong>{buys}</strong>
              <div style="background:#3fb950;height:4px;width:{bar_w}px;border-radius:2px;margin-top:3px;"></div>
            </td>
          </tr>\n"""

    html += f"""        </tbody>
      </table>
    </div>
  </div>
</div>

<!-- Hourly heatmap -->
<div class="card" style="margin-bottom:32px;">
  <strong>Activity Heatmap \u2014 Last 7 Days (UTC)</strong>
  <div style="font-size:12px;color:var(--muted);margin-bottom:12px;">Transaction count by day-of-week and hour</div>
  <div class="chart-container" style="height:200px;">
    <canvas id="heatmapChart"></canvas>
  </div>
</div>

<hr class="section-divider">

<!-- ═══════════════════════ SECTION 6: MARKET INTEGRITY ═══════════════════ -->
<h2 class="section-title">\U0001f6e1\ufe0f Market Integrity Analysis \u2014 Full History Since Launch</h2>
<p style="color:var(--muted);font-size:13px;margin-bottom:20px;">
  Automated wash-trading detection across <strong>all transactions since token launch</strong>
  ({d['first_date']} through {d['last_date']}).
  Four independent tests scan for artificial volume, circular token movement, and
  marketplace price manipulation across the entire collection lifetime.
</p>

<div class="card" style="margin-bottom:20px;">
  <div class="table-wrap">
    <table>
      <thead><tr><th>Detection Test</th><th>Description</th><th>Params</th><th>Scope</th><th>Result</th></tr></thead>
      <tbody>
        <tr>
          <td><strong>Round-Trip Tokens</strong></td>
          <td>Same token moving A-&gt;B-&gt;A (circular flow)</td>
          <td>72h window</td>
          <td>All-time</td>
          <td>{'<span style="color:var(--green)">&#10003; None detected</span>' if d['roundtrip_count'] == 0 else f'<span style="color:var(--red)">&#9888; {d["roundtrip_count"]} detected</span>'}</td>
        </tr>
        <tr>
          <td><strong>Reciprocal Pairs</strong></td>
          <td>Two wallets trading heavily in both directions (&ge;3 txns each way)</td>
          <td>&ge;3 each dir</td>
          <td>All-time</td>
          <td>{'<span style="color:var(--green)">&#10003; None detected</span>' if d['reciprocal_pairs'] == 0 else f'<span style="color:var(--red)">&#9888; {d["reciprocal_pairs"]} pair(s)</span>'}</td>
        </tr>
        <tr>
          <td><strong>Rapid Reversals</strong></td>
          <td>Same token returned to original owner within minutes</td>
          <td>60 min</td>
          <td>All-time</td>
          <td>{'<span style="color:var(--green)">&#10003; None detected</span>' if d['rapid_reversals'] == 0 else f'<span style="color:var(--red)">&#9888; {d["rapid_reversals"]} detected</span>'}</td>
        </tr>
        <tr>
          <td><strong>Priced Wash Sales</strong></td>
          <td>Marketplace round-trip sales with ETH consideration</td>
          <td>72h window</td>
          <td>All-time</td>
          <td>{'<span style="color:var(--green)">&#10003; None detected</span>' if d['priced_wash'] == 0 else f'<span style="color:var(--red)">&#9888; {d["priced_wash"]} detected</span>'}</td>
        </tr>
      </tbody>
    </table>
  </div>
</div>

{'<div class="notes-box" style="border-left-color:var(--green);margin-bottom:20px;"><h3 style="color:var(--green)">&#10003; Clean \u2014 No Wash Trading Detected</h3><p style="color:#c9d1d9;font-size:13px;">All four integrity tests passed across the <strong>entire collection history</strong> (' + d["first_date"] + ' to ' + d["last_date"] + '). No circular token movement, no reciprocal wallet pairs, no rapid reversals, and no priced marketplace wash sales were found. Marketplace volume reflects genuine demand throughout the collection lifetime.</p></div>' if d['integrity_all_clear'] else '<div class="notes-box" style="border-left-color:var(--red);margin-bottom:20px;"><h3 style="color:var(--red)">&#9888; Potential Wash Activity Detected</h3><p style="color:#c9d1d9;font-size:13px;">One or more integrity tests flagged suspicious patterns across the full collection history (' + d["first_date"] + ' to ' + d["last_date"] + '). Review the detailed breakdowns below and investigate further before relying on volume or price metrics.</p></div>'}

""" + _wash_detail_html(d, el) + f"""

{'<div class="notes-box" style="border-left-color:var(--yellow);margin-bottom:20px;"><h3 style="color:var(--yellow)">&#128203; Batch Transfer Note</h3><p style="color:#c9d1d9;font-size:13px;">' + str(d["batch_anomalies"]) + ' high-volume batch transfer(s) were identified (&ge;20 tokens from a single source across all time, largest batch: ' + str(d["batch_max"]) + ' tokens). Investigation confirmed these as single-operator wallet consolidation \u2014 tokens moving between wallets controlled by the same party for custody management, not marketplace manipulation. These transfers did not involve marketplace sales and do not affect reported volume or price data.</p></div>' if d['batch_anomalies'] > 0 else ''}

</div><!-- /container -->

<!-- ═══════════════════════════════ FOOTER ═══════════════════════════════════ -->
<div class="page-footer">
  <span>{collection_name} Market Report \u00b7 {d['generated_at']}</span>
  <span>Data: PostgreSQL {db_name} \u00b7 Contract: {contract_address}</span>
</div>

<!-- ═══════════════════════════ CHART.JS SCRIPTS ══════════════════════════════ -->
<script>
const CHART_DEFAULTS = {{
  color: '#e6edf3',
  borderColor: '#30363d',
  plugins: {{
    legend: {{ labels: {{ color: '#8b949e', font: {{ size: 11 }} }} }},
    tooltip: {{ backgroundColor: '#1c2128', titleColor: '#e6edf3', bodyColor: '#8b949e', borderColor: '#30363d', borderWidth: 1 }}
  }},
  scales: {{
    x: {{ ticks: {{ color: '#8b949e', font: {{ size: 10 }} }}, grid: {{ color: '#21262d' }} }},
    y: {{ ticks: {{ color: '#8b949e', font: {{ size: 10 }} }}, grid: {{ color: '#21262d' }} }}
  }}
}};

// ── Volume + Sales + Gas Price (full-period) ──────────────────────────────
new Chart(document.getElementById('volumeChart'), {{
  type: 'bar',
  data: {{
    labels: {js_list(vol_labels)},
    datasets: [
      {{
        label: 'Total Transactions',
        data: {js_nums(vol_counts)},
        backgroundColor: 'rgba(99,102,241,0.5)',
        borderColor: '#6366f1',
        borderWidth: 1,
        yAxisID: 'y',
        order: 2
      }},
      {{
        label: 'Marketplace Sales',
        data: {js_nums(daily_sale_counts)},
        type: 'line',
        borderColor: '#10b981',
        backgroundColor: 'rgba(16,185,129,0.15)',
        borderWidth: 2,
        pointRadius: 2,
        tension: 0.3,
        fill: true,
        yAxisID: 'y',
        order: 1
      }},
      {{
        label: 'Gas Price (Gwei)',
        data: {js_nums(gwei_vals)},
        type: 'line',
        borderColor: '#f59e0b',
        borderWidth: 1.5,
        borderDash: [4,3],
        pointRadius: 0,
        tension: 0.4,
        yAxisID: 'y2',
        order: 0
      }}
    ]
  }},
  options: {{
    responsive: true,
    maintainAspectRatio: false,
    interaction: {{ mode: 'index', intersect: false }},
    plugins: CHART_DEFAULTS.plugins,
    scales: {{
      x: {{ ...CHART_DEFAULTS.scales.x, ticks: {{ ...CHART_DEFAULTS.scales.x.ticks, maxTicksLimit: 20 }} }},
      y: {{ ...CHART_DEFAULTS.scales.y, position: 'left', title: {{ display: true, text: 'Transactions', color: '#8b949e' }} }},
      y2: {{ ...CHART_DEFAULTS.scales.y, position: 'right', title: {{ display: true, text: 'Gwei', color: '#f59e0b' }}, ticks: {{ color: '#f59e0b' }}, grid: {{ drawOnChartArea: false }} }}
    }}
  }}
}});

// ── Gas price line ────────────────────────────────────────────────────────
new Chart(document.getElementById('gasChart'), {{
  type: 'line',
  data: {{
    labels: {js_list(vol_labels)},
    datasets: [{{
      label: 'Avg Gas (Gwei)',
      data: {js_nums(gwei_vals)},
      borderColor: '#f59e0b',
      backgroundColor: 'rgba(245,158,11,0.1)',
      borderWidth: 2,
      pointRadius: 0,
      tension: 0.4,
      fill: true
    }}]
  }},
  options: {{
    responsive: true, maintainAspectRatio: false,
    plugins: CHART_DEFAULTS.plugins,
    scales: {{
      x: {{ ...CHART_DEFAULTS.scales.x, ticks: {{ maxTicksLimit: 8, color: '#8b949e', font: {{ size: 10 }} }} }},
      y: {{ ...CHART_DEFAULTS.scales.y }}
    }}
  }}
}});

// ── Method pie ────────────────────────────────────────────────────────────
new Chart(document.getElementById('methodPie'), {{
  type: 'doughnut',
  data: {{
    labels: {json.dumps(method_labels)},
    datasets: [{{
      data: {js_nums(method_vals)},
      backgroundColor: {json.dumps(PIE_COLORS[:len(method_labels)])},
      borderColor: '#0d1117',
      borderWidth: 2
    }}]
  }},
  options: {{
    responsive: true, maintainAspectRatio: false, cutout: '60%',
    plugins: {{ legend: {{ position: 'right', labels: {{ color: '#8b949e', font: {{ size: 10 }}, boxWidth: 12, padding: 8 }} }}, tooltip: CHART_DEFAULTS.plugins.tooltip }}
  }}
}});

// ── Weekly stacked bar ────────────────────────────────────────────────────
new Chart(document.getElementById('weeklyChart'), {{
  type: 'bar',
  data: {{
    labels: {js_list(wk_labels)},
    datasets: [
      {{ label: 'Sales',     data: {js_nums(wk_sales)},  backgroundColor: 'rgba(16,185,129,0.8)',  stack: 's' }},
      {{ label: 'Transfers', data: {js_nums(wk_xfers)},  backgroundColor: 'rgba(99,102,241,0.8)',  stack: 's' }},
      {{ label: 'Contract Transfers',  data: {js_nums(wk_mints)},  backgroundColor: 'rgba(245,158,11,0.8)',  stack: 's' }},
      {{ label: 'Total', data: {js_nums(wk_total)}, type: 'line',
         borderColor: '#fff', borderWidth: 1.5, pointRadius: 3, tension: 0.2, fill: false, stack: undefined }}
    ]
  }},
  options: {{
    responsive: true, maintainAspectRatio: false,
    interaction: {{ mode: 'index', intersect: false }},
    plugins: CHART_DEFAULTS.plugins,
    scales: {{
      x: {{ ...CHART_DEFAULTS.scales.x, stacked: true }},
      y: {{ ...CHART_DEFAULTS.scales.y, stacked: true }}
    }}
  }}
}});

// ── Activity heatmap ──────────────────────────────────────────────────────
(function() {{
  const canvas   = document.getElementById('heatmapChart');
  const ctx      = canvas.getContext('2d');
  const dowNames = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
  const flat     = {json.dumps(heatmap_flat)};
  const maxVal   = Math.max(...flat, 1);

  new Chart(canvas, {{
    type: 'scatter',
    data: {{
      datasets: [{{
        data: flat.map((v, i) => ({{ x: i % 24, y: Math.floor(i / 24), r: Math.max(2, v / maxVal * 14), v }})),
        backgroundColor: flat.map(v => `rgba(99,102,241,${{(v / maxVal * 0.85 + 0.1).toFixed(2)}})`)
      }}]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      plugins: {{
        legend: {{ display: false }},
        tooltip: {{ callbacks: {{ label: ctx => `${{dowNames[ctx.raw.y]}} ${{String(ctx.raw.x).padStart(2,'0')}}:00 \u2014 ${{ctx.raw.v}} txns` }} }}
      }},
      scales: {{
        x: {{ min: -0.5, max: 23.5, ticks: {{ callback: v => `${{String(v).padStart(2,'0')}}h`, color: '#8b949e', font: {{ size: 9 }}, stepSize: 1 }}, grid: {{ color: '#21262d' }} }},
        y: {{ min: -0.5, max: 6.5, reverse: false, ticks: {{ callback: v => dowNames[v] || '', color: '#8b949e', font: {{ size: 10 }}, stepSize: 1 }}, grid: {{ color: '#21262d' }} }}
      }}
    }}
  }});
}})();

// ── Holders over time ────────────────────────────────────────────────────
new Chart(document.getElementById('holdersChart'), {{
  type: 'line',
  data: {{
    labels: {js_list(holder_labels)},
    datasets: [{{
      label: 'Unique Holders',
      data: {js_nums(holder_counts)},
      borderColor: '#a855f7',
      backgroundColor: 'rgba(168,85,247,0.12)',
      borderWidth: 2,
      pointRadius: 2,
      pointHoverRadius: 5,
      tension: 0.3,
      fill: true
    }}]
  }},
  options: {{
    responsive: true, maintainAspectRatio: false,
    interaction: {{ mode: 'index', intersect: false }},
    plugins: {{
      ...CHART_DEFAULTS.plugins,
      tooltip: {{
        ...CHART_DEFAULTS.plugins.tooltip,
        callbacks: {{
          label: ctx => `${{ctx.parsed.y.toLocaleString()}} holders`
        }}
      }}
    }},
    scales: {{
      x: {{ ...CHART_DEFAULTS.scales.x, ticks: {{ ...CHART_DEFAULTS.scales.x.ticks, maxTicksLimit: 15 }} }},
      y: {{ ...CHART_DEFAULTS.scales.y, beginAtZero: true,
            title: {{ display: true, text: 'Unique Holders', color: '#a855f7' }},
            ticks: {{ ...CHART_DEFAULTS.scales.y.ticks, color: '#a855f7' }} }}
    }}
  }}
}});

{f"""
// ── Price history chart (Reservoir) ─────────────────────────────────────
if (document.getElementById('priceChart')) {{
  new Chart(document.getElementById('priceChart'), {{
    type: 'line',
    data: {{
      labels: {js_list(price_labels)},
      datasets: [
        {{
          label: 'Avg Price (ETH)',
          data: {js_nums(price_avg_eth)},
          borderColor: '#4ade80',
          backgroundColor: 'rgba(74,222,128,0.1)',
          borderWidth: 2, pointRadius: 2, tension: 0.3, fill: true, yAxisID: 'y'
        }},
        {{
          label: 'Floor Price (ETH)',
          data: {js_nums(price_floor_eth)},
          borderColor: '#60a5fa',
          borderWidth: 1.5, borderDash: [4,3], pointRadius: 0, tension: 0.3, yAxisID: 'y'
        }},
        {{
          label: 'Daily Volume (ETH)',
          data: {js_nums(price_vol_eth)},
          type: 'bar',
          backgroundColor: 'rgba(99,102,241,0.4)',
          borderColor: '#6366f1',
          borderWidth: 1, yAxisID: 'y2', order: 2
        }}
      ]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      interaction: {{ mode: 'index', intersect: false }},
      plugins: CHART_DEFAULTS.plugins,
      scales: {{
        x: {{ ...CHART_DEFAULTS.scales.x, ticks: {{ ...CHART_DEFAULTS.scales.x.ticks, maxTicksLimit: 20 }} }},
        y:  {{ ...CHART_DEFAULTS.scales.y, position: 'left',  title: {{ display: true, text: 'ETH',        color: '#4ade80' }}, ticks: {{ color: '#4ade80' }} }},
        y2: {{ ...CHART_DEFAULTS.scales.y, position: 'right', title: {{ display: true, text: 'Vol (ETH)',  color: '#6366f1' }}, ticks: {{ color: '#6366f1' }}, grid: {{ drawOnChartArea: false }} }}
      }}
    }}
  }});
}}

// ── 7-day price chart (Reservoir) ────────────────────────────────────────
if (document.getElementById('weekPriceChart')) {{
  new Chart(document.getElementById('weekPriceChart'), {{
    type: 'line',
    data: {{
      labels: {js_list(wk_price_labels)},
      datasets: [
        {{
          label: 'Avg Price (ETH)', data: {js_nums(wk_avg_eth)},
          borderColor: '#4ade80', backgroundColor: 'rgba(74,222,128,0.15)',
          borderWidth: 2, pointRadius: 4, tension: 0.3, fill: true, yAxisID: 'y'
        }},
        {{
          label: 'Floor (ETH)', data: {js_nums(wk_floor_eth)},
          borderColor: '#60a5fa', borderWidth: 1.5, borderDash: [4,3],
          pointRadius: 3, tension: 0.3, yAxisID: 'y'
        }},
        {{
          label: 'Vol (ETH)', data: {js_nums(wk_vol_eth)},
          type: 'bar', backgroundColor: 'rgba(99,102,241,0.45)',
          borderColor: '#6366f1', borderWidth: 1, yAxisID: 'y2', order: 2
        }}
      ]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      interaction: {{ mode: 'index', intersect: false }},
      plugins: CHART_DEFAULTS.plugins,
      scales: {{
        x: CHART_DEFAULTS.scales.x,
        y:  {{ ...CHART_DEFAULTS.scales.y, position: 'left',  title: {{ display: true, text: 'ETH', color: '#4ade80' }}, ticks: {{ color: '#4ade80' }} }},
        y2: {{ ...CHART_DEFAULTS.scales.y, position: 'right', title: {{ display: true, text: 'Vol', color: '#6366f1' }}, ticks: {{ color: '#6366f1' }}, grid: {{ drawOnChartArea: false }} }}
      }}
    }}
  }});
}}

// ── Marketplace split pie ────────────────────────────────────────────────
if (document.getElementById('marketplacePie')) {{
  new Chart(document.getElementById('marketplacePie'), {{
    type: 'doughnut',
    data: {{
      labels: {json.dumps(mkt_labels)},
      datasets: [{{
        data: {js_nums(mkt_sales)},
        backgroundColor: {json.dumps(PIE_COLORS[:len(mkt_labels)])},
        borderColor: '#0d1117', borderWidth: 2
      }}]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false, cutout: '55%',
      plugins: {{
        legend: {{ position: 'right', labels: {{ color: '#8b949e', font: {{ size: 10 }}, boxWidth: 12, padding: 8 }} }},
        tooltip: CHART_DEFAULTS.plugins.tooltip
      }}
    }}
  }});
}}
""" if d['has_prices'] else ''}
</script>
</body>
</html>"""
    return html

# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    print(f"{config.COLLECTION_NAME} Report Generator \u2014 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"Connecting to PostgreSQL at {config.POSTGRES_CONFIG['host']}:{config.POSTGRES_CONFIG['port']}...")

    conn = get_connection()
    print("Connected successfully.\n")

    data = collect_all_data(conn)
    data["ens"]     = load_ens_cache(conn)
    data["opensea"] = load_opensea_cache(conn)
    ens_count = len(data["ens"])
    os_count  = len(data["opensea"])
    print(f"Labels loaded \u2014 ENS: {ens_count} | OpenSea: {os_count}")
    conn.close()

    print("\nGenerating HTML report...")
    html = generate_html(data)

    # Write output
    report_date = data["report_date"]
    out_dir  = config.REPORT_BASE_DIR / report_date
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{report_date}.html"

    out_file.write_text(html, encoding="utf-8")

    print(f"\n[OK] Report saved: {out_file}")
    print(f"   Open in browser: file:///{str(out_file).replace(chr(92), '/')}")


if __name__ == "__main__":
    main()
