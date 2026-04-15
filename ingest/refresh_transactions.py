#!/usr/bin/env python3
"""
refresh_transactions.py
=======================
Incrementally refreshes NFT transaction data in PostgreSQL by fetching
only NEW transactions from Etherscan since the last known block.

After inserting new transactions it automatically:
  1. Prices any new Seaport sales  (ingest.fetch_prices)
  2. Resolves ENS names for new addresses  (ingest.fetch_ens_names)
  3. Resolves OpenSea profiles for new addresses  (ingest.fetch_opensea_profiles)

Run:
    python -m ingest.refresh_transactions

Requirements:
    pip install -r requirements.txt
"""

import sys
import os
import time
import logging
from datetime import datetime, timezone

# Allow running as a script from the project root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import psycopg2
import psycopg2.extras

import config
from core.db import get_connection, ensure_schema, build_method_filter
from core.rpc import (
    rpc_batch, keccak256, namehash, reverse_node_hex,
    pad32, decode_address, decode_string,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# -- Step 1: Fetch new transactions from Etherscan -----------------------------

def get_last_block(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT MAX(block_number) FROM transactions")
        r = cur.fetchone()
    return (r[0] or 0) + 1


def fetch_new_transactions(conn):
    start_block = get_last_block(conn)
    log.info(f"Fetching from block {start_block:,}...")

    all_tx = []
    for page in range(1, 201):
        url = (
            f"https://api.etherscan.io/v2/api?chainid={config.CHAIN_ID}"
            f"&module=account&action=tokennfttx"
            f"&contractaddress={config.CONTRACT_ADDRESS}"
            f"&startblock={start_block}"
            f"&page={page}&offset=100&sort=asc"
            f"&apikey={config.ETHERSCAN_API_KEY}"
        )
        try:
            r = requests.get(url, timeout=30)
            data = r.json()
        except Exception as e:
            log.error(f"  Page {page} request error: {e}")
            time.sleep(5)
            continue

        if data.get("status") == "1":
            batch = data.get("result", [])
            all_tx.extend(batch)
            log.info(f"  Page {page}: +{len(batch)} tx  (running total: {len(all_tx)})")
            if len(batch) < 100:
                break
            time.sleep(0.25)
        elif data.get("message") == "No transactions found":
            log.info("  No new transactions found.")
            break
        else:
            log.warning(f"  Page {page} error: {data.get('message')}")
            if "rate" in (data.get("message") or "").lower():
                time.sleep(10)
            break

    if not all_tx:
        log.info("Database is already up to date.")
        return 0

    records = []
    for tx in all_tx:
        method = tx.get("functionName") or tx.get("input") or ""
        if method.startswith("0x"):
            method = method[:10]
        records.append({
            "block_number":     int(tx.get("blockNumber", 0)),
            "timestamp":        int(tx.get("timeStamp", 0)),
            "transaction_hash": tx.get("hash", "").lower(),
            "from_address":     tx.get("from", "").lower(),
            "to_address":       tx.get("to", "").lower(),
            "token_id":         tx.get("tokenID", ""),
            "method":           method[:255],
            "gas_price":        tx.get("gasPrice", ""),
        })

    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(cur, """
            INSERT INTO transactions
                (block_number, timestamp, transaction_hash,
                 from_address, to_address, token_id, method, gas_price)
            VALUES
                (%(block_number)s, %(timestamp)s, %(transaction_hash)s,
                 %(from_address)s, %(to_address)s, %(token_id)s,
                 %(method)s, %(gas_price)s)
            ON CONFLICT (transaction_hash) DO NOTHING
        """, records)
        inserted = cur.rowcount
    conn.commit()
    log.info(f"Inserted {inserted:,} new transactions ({len(records)-inserted} duplicates skipped).")
    return inserted

# -- Step 2: Price new Seaport sales -------------------------------------------

def extract_eth_price(tx):
    return int(tx.get("value", "0x0"), 16) / 1e18


def extract_weth_price(receipt):
    if not receipt:
        return 0.0
    total = 0
    for entry in receipt.get("logs", []):
        if (entry.get("address", "").lower() == config.WETH_CONTRACT
                and entry.get("topics", [None])[0] == config.ERC20_TRANSFER_SIG
                and len(entry.get("data", "0x")) >= 66):
            total += int(entry["data"], 16) / 1e18
    return total


def price_new_sales(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT tx_hash FROM sales_prices WHERE tx_hash IS NOT NULL")
        done = {r[0].lower() for r in cur.fetchall()}

    sale_filter = build_method_filter(config.SALE_METHOD_PATTERNS)
    with conn.cursor() as cur:
        cur.execute(f"""
            SELECT transaction_hash, timestamp, from_address, to_address, token_id
            FROM transactions
            WHERE {sale_filter}
              AND transaction_hash IS NOT NULL
        """)
        rows = cur.fetchall()

    pending = [r for r in rows if r[0].lower() not in done]
    if not pending:
        log.info("No new sales to price.")
        return 0

    log.info(f"Pricing {len(pending):,} new sales...")
    inserted = 0
    BATCH = 20
    for start in range(0, len(pending), BATCH):
        batch = pending[start:start + BATCH]
        tx_results = rpc_batch([("eth_getTransactionByHash", [r[0]]) for r in batch])
        zero_idx = [i for i, tx in enumerate(tx_results)
                    if tx and int(tx.get("value", "0x0"), 16) == 0]
        receipts = rpc_batch([("eth_getTransactionReceipt", [batch[i][0]]) for i in zero_idx])
        receipt_map = {zero_idx[j]: receipts[j] for j in range(len(zero_idx))}

        records = []
        for i, (tx, row) in enumerate(zip(tx_results, batch)):
            if not tx:
                continue
            tx_hash, ts, frm, to, token_id = row
            eth_p  = extract_eth_price(tx)
            weth_p = extract_weth_price(receipt_map.get(i)) if i in receipt_map else 0.0
            records.append({
                "sale_id":        f"{tx_hash.lower()}:0",
                "tx_hash":        tx_hash.lower(),
                "log_index":      0,
                "block_number":   int(tx.get("blockNumber", "0x0"), 16),
                "sale_timestamp": ts,
                "token_id":       token_id,
                "from_address":   frm,
                "to_address":     to,
                "order_source":   "seaport",
                "price_eth":      eth_p  if eth_p  > 0 else None,
                "price_weth":     weth_p if weth_p > 0 else None,
            })
        if records:
            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO sales_prices
                        (sale_id, tx_hash, log_index, block_number, sale_timestamp,
                         token_id, from_address, to_address, order_source,
                         price_eth, price_weth)
                    VALUES
                        (%(sale_id)s, %(tx_hash)s, %(log_index)s, %(block_number)s,
                         %(sale_timestamp)s, %(token_id)s, %(from_address)s,
                         %(to_address)s, %(order_source)s, %(price_eth)s, %(price_weth)s)
                    ON CONFLICT (sale_id) DO NOTHING
                """, records)
            conn.commit()
            inserted += len(records)
        time.sleep(0.15)

    _refresh_eth_usd(conn)
    _backfill_usd(conn)
    log.info(f"Priced {inserted:,} new sales.")
    return inserted


def _refresh_eth_usd(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT MAX(price_date) FROM eth_usd_daily")
        last = cur.fetchone()[0]
    today = datetime.now(tz=timezone.utc).date()
    if last and last >= today:
        return
    from_ts = int(datetime(last.year, last.month, last.day,
                           tzinfo=timezone.utc).timestamp()) if last else 1741132800
    to_ts = int(datetime(today.year, today.month, today.day,
                         23, 59, 59, tzinfo=timezone.utc).timestamp())
    try:
        resp = requests.get(
            f"{config.COINGECKO_BASE}/coins/ethereum/market_chart/range",
            params={"vs_currency": "usd", "from": from_ts, "to": to_ts},
            timeout=30,
        )
        resp.raise_for_status()
        daily = {}
        for ts_ms, price in resp.json().get("prices", []):
            d = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).date()
            daily[d] = price
        with conn.cursor() as cur:
            for dt, usd in sorted(daily.items()):
                cur.execute("""
                    INSERT INTO eth_usd_daily (price_date, eth_usd)
                    VALUES (%s, %s)
                    ON CONFLICT (price_date) DO UPDATE SET eth_usd = EXCLUDED.eth_usd
                """, (dt, round(usd, 4)))
        conn.commit()
        log.info(f"ETH/USD rates updated ({len(daily)} days).")
    except Exception as e:
        log.warning(f"CoinGecko update skipped: {e}")


def _backfill_usd(conn):
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE sales_prices sp
            SET eth_usd_rate   = e.eth_usd,
                price_usd_calc = ROUND(COALESCE(sp.price_eth, sp.price_weth, 0) * e.eth_usd, 4)
            FROM eth_usd_daily e
            WHERE DATE(to_timestamp(sp.sale_timestamp)) = e.price_date
              AND COALESCE(sp.price_eth, sp.price_weth) IS NOT NULL
              AND sp.price_usd_calc IS NULL
        """)
        n = cur.rowcount
    conn.commit()
    if n:
        log.info(f"USD backfill: {n} rows updated.")

# -- Step 3: ENS names for new addresses ---------------------------------------

RESOLVER_SEL = "0x0178b8bf"   # resolver(bytes32)
NAME_SEL     = "0x691f3431"   # name(bytes32)


def resolve_ens_batch(addresses):
    nodes = [reverse_node_hex(a) for a in addresses]
    resolvers = [decode_address(r) for r in rpc_batch([
        ("eth_call", [{"to": config.ENS_REGISTRY, "data": f"{RESOLVER_SEL}{pad32(n)}"}, "latest"])
        for n in nodes
    ])]
    valid = [(i, resolvers[i], nodes[i]) for i in range(len(addresses)) if resolvers[i]]
    name_map = {}
    if valid:
        results = rpc_batch([
            ("eth_call", [{"to": res, "data": f"{NAME_SEL}{pad32(node)}"}, "latest"])
            for _, res, node in valid
        ])
        for j, (i, _, _) in enumerate(valid):
            name_map[i] = decode_string(results[j])
    return {addr: name_map.get(i) for i, addr in enumerate(addresses)}


def resolve_new_ens(conn):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT LOWER(addr) FROM (
                SELECT from_address AS addr FROM transactions WHERE from_address IS NOT NULL
                UNION SELECT to_address FROM transactions WHERE to_address IS NOT NULL
                UNION SELECT from_address FROM sales_prices  WHERE from_address IS NOT NULL
                UNION SELECT to_address   FROM sales_prices  WHERE to_address   IS NOT NULL
            ) a
            WHERE LENGTH(LOWER(addr)) = 42
              AND LOWER(addr) NOT IN (SELECT address FROM ens_cache)
        """)
        pending = [r[0] for r in cur.fetchall()]

    if not pending:
        log.info("ENS: no new addresses to resolve.")
        return 0

    log.info(f"Resolving ENS for {len(pending):,} new addresses...")
    found = 0
    BATCH = 50
    for start in range(0, len(pending), BATCH):
        batch = pending[start:start + BATCH]
        results = resolve_ens_batch(batch)
        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(cur, """
                INSERT INTO ens_cache (address, ens_name) VALUES (%s, %s)
                ON CONFLICT (address) DO UPDATE
                    SET ens_name=EXCLUDED.ens_name, resolved_at=CURRENT_TIMESTAMP
            """, list(results.items()))
        conn.commit()
        found += sum(1 for n in results.values() if n)
        time.sleep(0.2)
    log.info(f"ENS: {found} new names found.")
    return found

# -- Step 4: OpenSea profiles for new addresses --------------------------------

def resolve_new_opensea(conn):
    os_session = requests.Session()
    os_session.headers.update({
        "accept": "application/json",
        "x-api-key": config.OPENSEA_API_KEY,
    })

    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT LOWER(addr) FROM (
                SELECT from_address AS addr FROM transactions WHERE from_address IS NOT NULL
                UNION SELECT to_address FROM transactions WHERE to_address IS NOT NULL
                UNION SELECT from_address FROM sales_prices  WHERE from_address IS NOT NULL
                UNION SELECT to_address   FROM sales_prices  WHERE to_address   IS NOT NULL
            ) a
            WHERE LENGTH(LOWER(addr)) = 42
              AND LOWER(addr) NOT IN (SELECT address FROM opensea_profiles)
            ORDER BY 1
        """)
        pending = [r[0] for r in cur.fetchall()]

    if not pending:
        log.info("OpenSea: no new addresses to resolve.")
        return 0

    log.info(f"Resolving OpenSea profiles for {len(pending):,} new addresses...")
    found = 0
    for idx, addr in enumerate(pending, 1):
        try:
            r = os_session.get(f"{config.OPENSEA_BASE}/accounts/{addr}", timeout=15)
            if r.status_code == 200:
                username = (r.json().get("username") or "").strip() or None
            elif r.status_code == 429:
                log.warning("OpenSea rate limited -- sleeping 10s")
                time.sleep(10)
                continue
            else:
                username = None
        except Exception:
            username = None

        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO opensea_profiles (address, os_username) VALUES (%s, %s)
                ON CONFLICT (address) DO UPDATE
                    SET os_username=EXCLUDED.os_username, resolved_at=CURRENT_TIMESTAMP
            """, (addr, username))
        conn.commit()

        if username:
            found += 1
            log.info(f"  [{idx:3d}/{len(pending)}] {addr[:10]}... -> {username}  (total: {found})")
        time.sleep(0.6)

    log.info(f"OpenSea: {found} new usernames found.")
    return found

# -- Main ----------------------------------------------------------------------

def print_db_summary(conn):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT COUNT(*),
                   MIN(to_timestamp(timestamp))::DATE,
                   MAX(to_timestamp(timestamp))::DATE,
                   MAX(block_number)
            FROM transactions
        """)
        total, first, last, max_block = cur.fetchone()
        cur.execute("SELECT COUNT(*) FROM sales_prices")
        sales = cur.fetchone()[0]
        cur.execute("SELECT COUNT(ens_name) FROM ens_cache WHERE ens_name IS NOT NULL")
        ens = cur.fetchone()[0]
        cur.execute("SELECT COUNT(os_username) FROM opensea_profiles WHERE os_username IS NOT NULL")
        os_names = cur.fetchone()[0]
    print(f"\n{'='*55}")
    print(f"  Transactions : {total:,}  ({first} -> {last})")
    print(f"  Latest block : {max_block:,}")
    print(f"  Priced sales : {sales:,}")
    print(f"  ENS names    : {ens:,}")
    print(f"  OpenSea names: {os_names:,}")
    print(f"{'='*55}\n")


def main():
    log.info(f"{config.COLLECTION_NAME} Transaction Refresh")
    conn = get_connection()
    log.info("PostgreSQL connected.")
    ensure_schema(conn)

    print_db_summary(conn)

    log.info("--- Step 1: Fetch new transactions ---")
    new_tx = fetch_new_transactions(conn)

    log.info("--- Step 2: Price new Seaport sales ---")
    price_new_sales(conn)

    log.info("--- Step 3: Resolve new ENS names ---")
    resolve_new_ens(conn)

    log.info("--- Step 4: Resolve new OpenSea profiles ---")
    resolve_new_opensea(conn)

    log.info("--- Final state ---")
    print_db_summary(conn)
    conn.close()

    if new_tx > 0:
        log.info("Run  python -m report.generate_report  to regenerate the report.")
    else:
        log.info("No new transactions -- re-run report.generate_report if you want a fresh report.")


if __name__ == "__main__":
    main()
