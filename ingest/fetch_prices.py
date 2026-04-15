#!/usr/bin/env python3
"""
fetch_prices.py
===============
Fetches NFT sale prices via Alchemy (eth_getTransactionByHash + WETH
receipt parsing) and stores them in PostgreSQL.  Also fetches daily
ETH/USD from CoinGecko for USD conversion.

Run:
    python -m ingest.fetch_prices

Requirements:
    pip install -r requirements.txt
"""

import sys
import os
import time
import logging
from datetime import datetime, date, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import psycopg2
import psycopg2.extras

import config
from core.db import get_connection, build_method_filter
from core.rpc import rpc_batch

BATCH_SIZE      = 20
RATE_LIMIT_WAIT = 0.15

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

CREATE_SALES_TABLE = """
CREATE TABLE IF NOT EXISTS sales_prices (
    id             SERIAL PRIMARY KEY,
    sale_id        TEXT UNIQUE,
    tx_hash        TEXT,
    log_index      INTEGER,
    block_number   INTEGER,
    sale_timestamp INTEGER,
    token_id       TEXT,
    from_address   TEXT,
    to_address     TEXT,
    order_source   TEXT,
    price_eth      NUMERIC(30,18),
    price_weth     NUMERIC(30,18),
    price_usd      NUMERIC(20,4),
    eth_usd_rate   NUMERIC(20,4),
    price_usd_calc NUMERIC(20,4),
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""

CREATE_ETH_TABLE = """
CREATE TABLE IF NOT EXISTS eth_usd_daily (
    price_date DATE PRIMARY KEY,
    eth_usd    NUMERIC(20,4) NOT NULL,
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""

INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_sp_ts   ON sales_prices(sale_timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_sp_tok  ON sales_prices(token_id)",
    "CREATE INDEX IF NOT EXISTS idx_sp_from ON sales_prices(from_address)",
    "CREATE INDEX IF NOT EXISTS idx_sp_to   ON sales_prices(to_address)",
    "CREATE INDEX IF NOT EXISTS idx_sp_tx   ON sales_prices(tx_hash)",
]


def setup_schema(conn):
    with conn.cursor() as cur:
        cur.execute(CREATE_SALES_TABLE)
        cur.execute(CREATE_ETH_TABLE)
        for idx in INDEXES:
            cur.execute(idx)
    conn.commit()
    log.info("Schema ready.")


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


def fetch_sale_prices(conn):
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
            ORDER BY timestamp ASC
        """)
        rows = cur.fetchall()

    pending = [r for r in rows if r[0].lower() not in done]
    log.info(f"Sales in DB: {len(rows):,} | Pending pricing: {len(pending):,}")

    if not pending:
        log.info("All transactions already priced.")
        return 0

    inserted = 0
    batches = (len(pending) + BATCH_SIZE - 1) // BATCH_SIZE

    for b, start in enumerate(range(0, len(pending), BATCH_SIZE)):
        batch = pending[start:start + BATCH_SIZE]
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
            eth_price  = extract_eth_price(tx)
            weth_price = extract_weth_price(receipt_map.get(i)) if i in receipt_map else 0.0
            block_num  = int(tx.get("blockNumber", "0x0"), 16)
            records.append({
                "sale_id":        f"{tx_hash.lower()}:0",
                "tx_hash":        tx_hash.lower(),
                "log_index":      0,
                "block_number":   block_num,
                "sale_timestamp": ts,
                "token_id":       token_id,
                "from_address":   frm,
                "to_address":     to,
                "order_source":   "seaport",
                "price_eth":      eth_price  if eth_price  > 0 else None,
                "price_weth":     weth_price if weth_price > 0 else None,
            })

        if records:
            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO sales_prices
                    (sale_id,tx_hash,log_index,block_number,sale_timestamp,
                     token_id,from_address,to_address,order_source,price_eth,price_weth)
                    VALUES
                    (%(sale_id)s,%(tx_hash)s,%(log_index)s,%(block_number)s,%(sale_timestamp)s,
                     %(token_id)s,%(from_address)s,%(to_address)s,%(order_source)s,
                     %(price_eth)s,%(price_weth)s)
                    ON CONFLICT (sale_id) DO NOTHING
                """, records)
            conn.commit()
            inserted += len(records)

        priced = [r for r in records if r["price_eth"] or r["price_weth"]]
        avg_p = sum(float(r["price_eth"] or r["price_weth"] or 0) for r in priced) / max(len(priced), 1)
        log.info(f"  Batch {b+1:3d}/{batches} | +{len(records):2d} records | "
                 f"{len(priced):2d} priced | avg {avg_p:.5f} ETH")
        time.sleep(RATE_LIMIT_WAIT)

    log.info(f"Fetch complete -- {inserted:,} new rows.")
    return inserted


def fetch_eth_usd_history(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT MIN(sale_timestamp), MAX(sale_timestamp) FROM sales_prices")
        row = cur.fetchone()
    if not row or not row[0]:
        return

    start_dt = datetime.fromtimestamp(row[0], tz=timezone.utc).date()
    end_dt   = datetime.fromtimestamp(row[1], tz=timezone.utc).date()
    log.info(f"Fetching CoinGecko ETH/USD {start_dt} -> {end_dt}...")

    try:
        resp = requests.get(
            f"{config.COINGECKO_BASE}/coins/ethereum/market_chart/range",
            params={
                "vs_currency": "usd",
                "from": int(datetime(start_dt.year, start_dt.month, start_dt.day,
                                     tzinfo=timezone.utc).timestamp()),
                "to": int(datetime(end_dt.year, end_dt.month, end_dt.day,
                                   23, 59, 59, tzinfo=timezone.utc).timestamp()),
            },
            timeout=30,
        )
        resp.raise_for_status()
        prices = resp.json().get("prices", [])
    except Exception as e:
        log.error(f"CoinGecko error: {e}")
        return

    daily = {}
    for ts_ms, price in prices:
        d = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).date()
        daily[d] = price

    with conn.cursor() as cur:
        for dt, usd in sorted(daily.items()):
            cur.execute("""INSERT INTO eth_usd_daily (price_date,eth_usd)
                           VALUES (%s,%s) ON CONFLICT (price_date)
                           DO UPDATE SET eth_usd=EXCLUDED.eth_usd""",
                        (dt, round(usd, 4)))
    conn.commit()
    log.info(f"  {len(daily)} daily rates stored.")


def backfill_usd(conn):
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE sales_prices sp
            SET eth_usd_rate   = e.eth_usd,
                price_usd_calc = ROUND(COALESCE(sp.price_eth, sp.price_weth, 0) * e.eth_usd, 4)
            FROM eth_usd_daily e
            WHERE DATE(to_timestamp(sp.sale_timestamp)) = e.price_date
              AND COALESCE(sp.price_eth, sp.price_weth) IS NOT NULL
        """)
        n = cur.rowcount
    conn.commit()
    log.info(f"USD backfill -- {n} rows updated.")


def print_summary(conn):
    def q(sql):
        with conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    print("\n" + "="*60)
    print(f"{config.COLLECTION_NAME} Sales -- Price Summary")
    print("="*60)
    cnt, mn, mx = q("SELECT COUNT(*),MIN(sale_timestamp),MAX(sale_timestamp) FROM sales_prices")[0]
    print(f"Total records        : {cnt:,}")
    if mn:
        print(f"Date range           : {datetime.fromtimestamp(mn).date()} -> {datetime.fromtimestamp(mx).date()}")

    row = q("""SELECT COUNT(*),
                      AVG(COALESCE(price_eth,price_weth)),
                      MIN(CASE WHEN COALESCE(price_eth,price_weth)>0 THEN COALESCE(price_eth,price_weth) END),
                      MAX(COALESCE(price_eth,price_weth)),
                      SUM(COALESCE(price_eth,price_weth))
               FROM sales_prices WHERE COALESCE(price_eth,price_weth) IS NOT NULL""")[0]
    priced, avg_e, min_e, max_e, vol_e = row
    if priced:
        print(f"Priced records       : {priced:,}")
        print(f"  Total volume       : {float(vol_e or 0):.4f} ETH")
        print(f"  Avg / Min / Max    : {float(avg_e or 0):.5f} / {float(min_e or 0):.5f} / {float(max_e or 0):.4f} ETH")

    row2 = q("""SELECT SUM(price_usd_calc), AVG(price_usd_calc)
                FROM sales_prices WHERE price_usd_calc > 0""")[0]
    if row2[0]:
        print(f"  Total volume (USD) : ${float(row2[0]):,.2f}")
        print(f"  Avg price  (USD)   : ${float(row2[1]):,.2f}")

    zero = q("SELECT COUNT(*) FROM sales_prices WHERE price_eth IS NULL AND price_weth IS NULL")[0][0]
    print(f"No-price records     : {zero:,}  (likely WETH or bundle sales)")
    print("="*60)


def main():
    log.info(f"{config.COLLECTION_NAME} Price Fetcher")
    conn = get_connection()
    log.info("PostgreSQL connected.")
    setup_schema(conn)
    fetch_sale_prices(conn)
    fetch_eth_usd_history(conn)
    backfill_usd(conn)
    print_summary(conn)
    conn.close()
    log.info("Done.")


if __name__ == "__main__":
    main()
