#!/usr/bin/env python3
"""
detect_wash_trading.py
======================
Scans the NFT transaction dataset for wash-trading signatures:

  1. Counterparty concentration drilldown on a specific address
  2. Round-trip token movement (A->B->A within N hours)
  3. Reciprocal pair detection (both (A,B) and (B,A) at high volume)
  4. Rapid back-and-forth (same pair within K minutes)

The output is intentionally conservative -- we surface candidates, not
convictions. A pattern here is a *lead* for further investigation.

Usage:
    python -m analysis.detect_wash_trading <wallet_address>
    python -m analysis.detect_wash_trading               # (runs without drilldown)
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg2
from datetime import datetime, timezone

import config
from core.db import get_connection

# Tunable thresholds (from config or defaults)
ROUNDTRIP_WINDOW_HOURS    = config.WASH_ROUNDTRIP_HOURS
RAPID_PAIR_WINDOW_MINUTES = config.WASH_RAPID_MINUTES
RECIPROCAL_MIN_COUNT      = config.WASH_RECIPROCAL_MIN
WASH_PAIR_MIN_TOKENS      = 2


def main():
    # Accept optional target address as CLI argument
    target_address = sys.argv[1].lower() if len(sys.argv) > 1 else None

    conn = get_connection()
    cur  = conn.cursor()

    # Anchor window
    cur.execute("SELECT MAX(timestamp) FROM transactions")
    max_ts = cur.fetchone()[0]
    week_start = max_ts - 7 * 24 * 3600

    print(f"{'='*72}")
    print(f"{config.COLLECTION_NAME} Wash-Trading Detection")
    print(f"{'='*72}")
    print(f"Analysis window: last 7 days anchored on newest tx")
    print(f"  {datetime.fromtimestamp(week_start, tz=timezone.utc):%Y-%m-%d %H:%M UTC}"
          f"  ->  {datetime.fromtimestamp(max_ts, tz=timezone.utc):%Y-%m-%d %H:%M UTC}")
    print()

    # Label helper
    cur.execute("SELECT address, ens_name FROM ens_cache WHERE ens_name IS NOT NULL")
    ens = dict(cur.fetchall())
    cur.execute("SELECT address, os_username FROM opensea_profiles WHERE os_username IS NOT NULL")
    osn = dict(cur.fetchall())

    def lbl(addr):
        if not addr:
            return "???"
        return ens.get(addr) or osn.get(addr) or (addr[:6] + "..." + addr[-4:])

    # --- 1. Drilldown on a specific address (if provided) ---
    if target_address:
        print(f"{'_'*72}")
        print(f"1. COUNTERPARTY DRILLDOWN -- {target_address}")
        print(f"   Label: {lbl(target_address)}")
        print(f"{'_'*72}")

        cur.execute("""
            SELECT from_address, COUNT(*) AS n, COUNT(DISTINCT token_id) AS tokens,
                   MIN(timestamp), MAX(timestamp)
            FROM transactions
            WHERE to_address = %s AND timestamp >= %s
            GROUP BY from_address ORDER BY n DESC
        """, (target_address, week_start))
        inbound = cur.fetchall()

        total_in = sum(r[1] for r in inbound)
        print(f"  Inbound transfers (7d): {total_in} from {len(inbound)} distinct senders")
        if inbound:
            print()
            print(f"  {'SENDER':<34} {'COUNT':>6} {'TOKENS':>7}  TIME SPAN")
            for from_addr, n, tokens, t_min, t_max in inbound[:15]:
                span_h = (t_max - t_min) / 3600
                print(f"  {lbl(from_addr)[:32]:<34} {n:>6} {tokens:>7}  "
                      f"{datetime.fromtimestamp(t_min, tz=timezone.utc):%m-%d %H:%M}"
                      f" -> {datetime.fromtimestamp(t_max, tz=timezone.utc):%m-%d %H:%M}"
                      f"  ({span_h:.1f}h)")

        cur.execute("""
            SELECT to_address, COUNT(*) AS n, COUNT(DISTINCT token_id) AS tokens
            FROM transactions
            WHERE from_address = %s AND timestamp >= %s
            GROUP BY to_address ORDER BY n DESC
        """, (target_address, week_start))
        outbound = cur.fetchall()
        total_out = sum(r[1] for r in outbound)

        print()
        print(f"  Outbound transfers (7d): {total_out} to {len(outbound)} distinct recipients")
        if outbound:
            print()
            print(f"  {'RECIPIENT':<34} {'COUNT':>6} {'TOKENS':>7}")
            for to_addr, n, tokens in outbound[:10]:
                print(f"  {lbl(to_addr)[:32]:<34} {n:>6} {tokens:>7}")

        inbound_set  = {r[0] for r in inbound}
        outbound_set = {r[0] for r in outbound}
        reciprocal   = inbound_set & outbound_set
        if reciprocal:
            print()
            print(f"  WARNING: {len(reciprocal)} address(es) appear in BOTH inbound and outbound:")
            for addr in reciprocal:
                print(f"      - {lbl(addr)}  ({addr})")
        else:
            print()
            print(f"  OK: No reciprocal flow -- inflows and outflows go to different wallets.")

    # --- 2. Round-trip detection across the whole dataset ---
    print()
    print(f"{'_'*72}")
    print(f"2. ROUND-TRIP TOKENS (A->B->A within {ROUNDTRIP_WINDOW_HOURS}h)")
    print(f"{'_'*72}")

    cur.execute("""
        WITH pairs AS (
            SELECT t1.token_id,
                   t1.from_address AS a, t1.to_address AS b,
                   t1.timestamp AS t_out, t2.timestamp AS t_back
            FROM transactions t1
            JOIN transactions t2
              ON t2.token_id = t1.token_id
             AND t2.from_address = t1.to_address
             AND t2.to_address   = t1.from_address
             AND t2.timestamp > t1.timestamp
             AND t2.timestamp <= t1.timestamp + %s
            WHERE t1.timestamp >= %s
              AND t1.from_address <> t1.to_address
        )
        SELECT a, b, COUNT(*) AS rt_count, COUNT(DISTINCT token_id) AS rt_tokens,
               AVG(t_back - t_out) AS avg_gap
        FROM pairs
        GROUP BY a, b ORDER BY rt_count DESC LIMIT 20
    """, (ROUNDTRIP_WINDOW_HOURS * 3600, week_start))
    roundtrips = cur.fetchall()

    if not roundtrips:
        print("  No A->B->A round-trips detected in the last 7 days.")
    else:
        print(f"  Found {len(roundtrips)} address pair(s) with round-trip flow:")
        print()
        print(f"  {'A':<24} {'B':<24} {'TRIPS':>6} {'TOKENS':>7}  AVG GAP")
        for a, b, n, tk, gap in roundtrips:
            gap_str = f"{gap/3600:.1f}h" if gap >= 3600 else f"{gap/60:.0f}m"
            print(f"  {lbl(a)[:22]:<24} {lbl(b)[:22]:<24} {n:>6} {tk:>7}  {gap_str}")

    # --- 3. Reciprocal pairs (both directions, high count) ---
    print()
    print(f"{'_'*72}")
    print(f"3. RECIPROCAL PAIRS (both directions, >={RECIPROCAL_MIN_COUNT} txs each)")
    print(f"{'_'*72}")

    cur.execute("""
        WITH forward AS (
            SELECT from_address AS a, to_address AS b, COUNT(*) AS f_n,
                   COUNT(DISTINCT token_id) AS f_tok
            FROM transactions WHERE timestamp >= %s AND from_address <> to_address
            GROUP BY from_address, to_address HAVING COUNT(*) >= %s
        ),
        backward AS (
            SELECT from_address AS b, to_address AS a, COUNT(*) AS r_n,
                   COUNT(DISTINCT token_id) AS r_tok
            FROM transactions WHERE timestamp >= %s AND from_address <> to_address
            GROUP BY from_address, to_address HAVING COUNT(*) >= %s
        )
        SELECT f.a, f.b, f.f_n, f.f_tok, bw.r_n, bw.r_tok
        FROM forward f
        JOIN backward bw ON bw.a = f.a AND bw.b = f.b
        WHERE f.f_tok + bw.r_tok >= %s
        ORDER BY (f.f_n + bw.r_n) DESC LIMIT 20
    """, (week_start, RECIPROCAL_MIN_COUNT, week_start, RECIPROCAL_MIN_COUNT, WASH_PAIR_MIN_TOKENS))
    reciprocal_pairs = cur.fetchall()

    if not reciprocal_pairs:
        print(f"  No reciprocal pairs meet threshold.")
    else:
        print(f"  Found {len(reciprocal_pairs)} pair(s) with heavy two-way flow:")
        print()
        print(f"  {'A':<28} {'B':<28} {'A->B':>6} {'B->A':>6}")
        seen = set()
        for a, b, fn, ftk, rn, rtk in reciprocal_pairs:
            key = tuple(sorted([a, b]))
            if key in seen:
                continue
            seen.add(key)
            print(f"  {lbl(a)[:26]:<28} {lbl(b)[:26]:<28} {fn:>6} {rn:>6}")

    # --- 4. Rapid back-and-forth ---
    print()
    print(f"{'_'*72}")
    print(f"4. RAPID REVERSALS (same pair, reversed direction within {RAPID_PAIR_WINDOW_MINUTES}m)")
    print(f"{'_'*72}")

    cur.execute("""
        SELECT t1.from_address, t1.to_address,
               t1.token_id, t1.timestamp, t2.timestamp,
               (t2.timestamp - t1.timestamp) / 60 AS gap_min
        FROM transactions t1
        JOIN transactions t2
          ON t2.token_id = t1.token_id
         AND t2.from_address = t1.to_address
         AND t2.to_address   = t1.from_address
         AND t2.timestamp > t1.timestamp
         AND t2.timestamp <= t1.timestamp + %s
        WHERE t1.timestamp >= %s AND t1.from_address <> t1.to_address
        ORDER BY gap_min ASC LIMIT 15
    """, (RAPID_PAIR_WINDOW_MINUTES * 60, week_start))
    rapid = cur.fetchall()

    if not rapid:
        print(f"  No rapid reversals within {RAPID_PAIR_WINDOW_MINUTES}m detected.")
    else:
        print(f"  Found {len(rapid)} rapid reversal event(s):")
        print()
        for a, b, token_id, t1, t2, gap in rapid:
            print(f"  token #{token_id}  {lbl(a)[:20]:<22} <-> {lbl(b)[:20]:<22}  "
                  f"gap: {gap:.0f}m  "
                  f"({datetime.fromtimestamp(t1, tz=timezone.utc):%m-%d %H:%M})")

    # --- 5. Priced wash check ---
    print()
    print(f"{'_'*72}")
    print(f"5. PRICED-WASH CHECK -- round-trips involving actual sales")
    print(f"{'_'*72}")
    cur.execute("""
        WITH paired AS (
            SELECT s1.token_id, s1.from_address AS a, s1.to_address AS b,
                   s1.sale_timestamp AS t1, s2.sale_timestamp AS t2,
                   s1.price_eth AS p1, s2.price_eth AS p2
            FROM sales_prices s1
            JOIN sales_prices s2
              ON s2.token_id = s1.token_id
             AND s2.from_address = s1.to_address
             AND s2.to_address   = s1.from_address
             AND s2.sale_timestamp > s1.sale_timestamp
             AND s2.sale_timestamp <= s1.sale_timestamp + %s
            WHERE s1.sale_timestamp >= %s
        )
        SELECT token_id, a, b, t1, t2, p1, p2 FROM paired ORDER BY t1 ASC
    """, (ROUNDTRIP_WINDOW_HOURS * 3600, week_start))
    priced = cur.fetchall()

    if not priced:
        print("  OK: No priced round-trip sales detected in the window.")
    else:
        print(f"  WARNING: Found {len(priced)} priced round-trip sale(s):")
        for token, a, b, t1, t2, p1, p2 in priced:
            print(f"    token #{token}: {lbl(a)} -> {lbl(b)} ({p1} ETH), then back ({p2} ETH)")

    conn.close()
    print()
    print(f"{'='*72}")
    print("Investigation complete.")
    print(f"{'='*72}")


if __name__ == "__main__":
    main()
