#!/usr/bin/env python3
"""
analyze_top_holders.py
======================
Cross-references the top N current holders against their last-7-day
transaction activity to surface buying/selling patterns.

Time window: last 7 days anchored on MAX(transactions.timestamp).

Run:
    python -m analysis.analyze_top_holders
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg2
from datetime import datetime, timezone

import config
from core.db import get_connection

TOP_N = config.TOP_HOLDERS_COUNT


def main():
    conn = get_connection()
    cur  = conn.cursor()

    # 1. Anchor the window on the newest transaction
    cur.execute("SELECT MAX(timestamp) FROM transactions")
    max_ts = cur.fetchone()[0]
    week_start_ts = max_ts - 7 * 24 * 3600
    print(f"Analysis window: "
          f"{datetime.fromtimestamp(week_start_ts, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
          f"  ->  {datetime.fromtimestamp(max_ts, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")

    # 2. Top holders -- last known recipient per token
    cur.execute("""
        WITH ranked AS (
            SELECT token_id, to_address,
                   ROW_NUMBER() OVER (
                       PARTITION BY token_id ORDER BY timestamp DESC, id DESC
                   ) AS rn
            FROM transactions
            WHERE token_id IS NOT NULL AND token_id <> ''
              AND to_address IS NOT NULL AND to_address <> ''
        )
        SELECT to_address, COUNT(DISTINCT token_id) AS held
        FROM ranked WHERE rn = 1
        GROUP BY to_address
        ORDER BY held DESC
        LIMIT %s
    """, (TOP_N,))
    top = cur.fetchall()
    addrs = [a for a, _ in top]
    held_map = {a: h for a, h in top}

    # 3. Labels
    cur.execute("SELECT address, ens_name FROM ens_cache WHERE address = ANY(%s)", (addrs,))
    ens = {a: n for a, n in cur.fetchall() if n}
    cur.execute("SELECT address, os_username FROM opensea_profiles WHERE address = ANY(%s)", (addrs,))
    osn = {a: n for a, n in cur.fetchall() if n}

    def label(addr):
        return ens.get(addr) or osn.get(addr) or (addr[:6] + "..." + addr[-4:])

    # 4. Inflows & outflows
    cur.execute("""
        SELECT to_address AS addr, COUNT(*) AS n_in
        FROM transactions WHERE timestamp >= %s AND to_address = ANY(%s)
        GROUP BY to_address
    """, (week_start_ts, addrs))
    inflows = dict(cur.fetchall())

    cur.execute("""
        SELECT from_address AS addr, COUNT(*) AS n_out
        FROM transactions WHERE timestamp >= %s AND from_address = ANY(%s)
        GROUP BY from_address
    """, (week_start_ts, addrs))
    outflows = dict(cur.fetchall())

    # 5. Priced buys & sells
    cur.execute("""
        SELECT to_address AS addr,
               COUNT(*) AS n,
               SUM(COALESCE(price_eth, price_weth, 0)) AS eth_total,
               SUM(COALESCE(price_usd_calc, 0)) AS usd_total
        FROM sales_prices
        WHERE sale_timestamp >= %s AND to_address = ANY(%s)
        GROUP BY to_address
    """, (week_start_ts, addrs))
    buys_priced = {r[0]: (r[1], float(r[2] or 0), float(r[3] or 0)) for r in cur.fetchall()}

    cur.execute("""
        SELECT from_address AS addr,
               COUNT(*) AS n,
               SUM(COALESCE(price_eth, price_weth, 0)) AS eth_total,
               SUM(COALESCE(price_usd_calc, 0)) AS usd_total
        FROM sales_prices
        WHERE sale_timestamp >= %s AND from_address = ANY(%s)
        GROUP BY from_address
    """, (week_start_ts, addrs))
    sells_priced = {r[0]: (r[1], float(r[2] or 0), float(r[3] or 0)) for r in cur.fetchall()}

    # 6. Mints received in window
    mints_in = {}
    if config.MINT_METHOD:
        cur.execute("""
            SELECT to_address, COUNT(*)
            FROM transactions
            WHERE timestamp >= %s AND method = %s AND to_address = ANY(%s)
            GROUP BY to_address
        """, (week_start_ts, config.MINT_METHOD, addrs))
        mints_in = dict(cur.fetchall())

    # 7. Corpus-wide totals for context
    cur.execute("""
        SELECT COUNT(*), SUM(COALESCE(price_eth, price_weth, 0))
        FROM sales_prices WHERE sale_timestamp >= %s
    """, (week_start_ts,))
    corpus_sales_n, corpus_sales_eth = cur.fetchone()
    corpus_sales_eth = float(corpus_sales_eth or 0)

    # --- Print table ---
    print()
    print(f"{'#':>3}  {'HOLDER':<28} {'HELD':>5}  "
          f"{'IN':>4} {'OUT':>4} {'MINT':>5}  "
          f"{'BUYS':>5} {'BUY ETH':>9}  {'SELLS':>6} {'SELL ETH':>10}  NET")
    print("-" * 112)

    active_count = 0
    net_buyer_count = 0
    net_seller_count = 0
    rows = []
    for i, addr in enumerate(addrs, 1):
        n_in  = inflows.get(addr, 0)
        n_out = outflows.get(addr, 0)
        mints = mints_in.get(addr, 0)
        b_n, b_eth, b_usd = buys_priced.get(addr, (0, 0.0, 0.0))
        s_n, s_eth, s_usd = sells_priced.get(addr, (0, 0.0, 0.0))
        net_eth = s_eth - b_eth
        active  = (n_in + n_out) > 0
        if active:
            active_count += 1
        if b_n > s_n and b_n > 0:
            net_buyer_count += 1
        elif s_n > b_n and s_n > 0:
            net_seller_count += 1

        net_label = f"+{net_eth:.3f}" if net_eth > 0 else (f"{net_eth:.3f}" if net_eth < 0 else "---")
        print(f"{i:>3}  {label(addr)[:28]:<28} {held_map[addr]:>5}  "
              f"{n_in:>4} {n_out:>4} {mints:>5}  "
              f"{b_n:>5} {b_eth:>9.3f}  {s_n:>6} {s_eth:>10.3f}  {net_label}")
        rows.append({
            "rank": i, "addr": addr, "label": label(addr), "held": held_map[addr],
            "in": n_in, "out": n_out, "mints": mints,
            "buys_n": b_n, "buys_eth": b_eth, "sells_n": s_n, "sells_eth": s_eth,
            "net_eth": net_eth,
        })

    print()
    print(f"--- Aggregate Signal ---")
    print(f"  Top {TOP_N} holders account for {sum(held_map.values()):,} tokens")
    print(f"  Active in window         : {active_count:>2} / {TOP_N}")
    print(f"  Net buyers (by count)    : {net_buyer_count:>2}")
    print(f"  Net sellers (by count)   : {net_seller_count:>2}")
    total_b_n = sum(r['buys_n']  for r in rows)
    total_s_n = sum(r['sells_n'] for r in rows)
    total_b_e = sum(r['buys_eth']  for r in rows)
    total_s_e = sum(r['sells_eth'] for r in rows)
    print(f"  Top {TOP_N} total buys        : {total_b_n:>2} sales, {total_b_e:.3f} ETH")
    print(f"  Top {TOP_N} total sells       : {total_s_n:>2} sales, {total_s_e:.3f} ETH")
    print(f"  Top {TOP_N} net position      : {total_s_e - total_b_e:+.3f} ETH")
    print()
    if corpus_sales_n:
        print(f"  Corpus (all wallets): {corpus_sales_n} sales, {corpus_sales_eth:.3f} ETH")
        print(f"  Top {TOP_N} share of buys : {total_b_n / corpus_sales_n * 100:.1f}%")
        print(f"  Top {TOP_N} share of sells: {total_s_n / corpus_sales_n * 100:.1f}%")

    conn.close()


if __name__ == "__main__":
    main()
