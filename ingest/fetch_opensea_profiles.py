#!/usr/bin/env python3
"""
fetch_opensea_profiles.py
=========================
Fetches OpenSea profile usernames for all unique addresses in the
database and caches them in the `opensea_profiles` PostgreSQL table.

Priority chain used in reports:
  ENS name  ->  OpenSea username  ->  0x1234...abcd

Run:
    python -m ingest.fetch_opensea_profiles

Requirements:
    pip install -r requirements.txt
"""

import sys
import os
import time
import logging

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import psycopg2
import psycopg2.extras

import config
from core.db import get_connection

RATE_WAIT = 0.6   # ~1.6 req/s -- comfortably under free tier limit

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS opensea_profiles (
    address      TEXT PRIMARY KEY,
    os_username  TEXT,
    resolved_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""

# -- OpenSea API ---------------------------------------------------------------

SESSION = requests.Session()
SESSION.headers.update({
    "accept":    "application/json",
    "x-api-key": config.OPENSEA_API_KEY,
})


def fetch_profile(address: str):
    """Return OpenSea username for address, or None."""
    try:
        r = SESSION.get(f"{config.OPENSEA_BASE}/accounts/{address}", timeout=15)
        if r.status_code == 200:
            username = (r.json().get("username") or "").strip()
            return username if username else None
        if r.status_code == 404:
            return None
        if r.status_code == 429:
            log.warning("Rate limited -- sleeping 5s")
            time.sleep(5)
            return fetch_profile(address)
        log.warning(f"  HTTP {r.status_code} for {address[:10]}...")
        return None
    except Exception as e:
        log.error(f"  Request error for {address[:10]}...: {e}")
        return None

# -- Database operations -------------------------------------------------------

def setup_schema(conn):
    with conn.cursor() as cur:
        cur.execute(CREATE_TABLE)
    conn.commit()


def get_pending_addresses(conn):
    """All unique addresses not yet attempted in opensea_profiles."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT LOWER(addr) FROM (
                SELECT from_address AS addr FROM transactions WHERE from_address IS NOT NULL
                UNION
                SELECT to_address           FROM transactions WHERE to_address   IS NOT NULL
                UNION
                SELECT from_address         FROM sales_prices  WHERE from_address IS NOT NULL
                UNION
                SELECT to_address           FROM sales_prices  WHERE to_address   IS NOT NULL
            ) a
            WHERE LENGTH(LOWER(addr)) = 42
              AND LOWER(addr) NOT IN (SELECT address FROM opensea_profiles)
            ORDER BY 1
        """)
        return [r[0] for r in cur.fetchall()]


def fetch_all_profiles(conn):
    pending = get_pending_addresses(conn)
    log.info(f"Addresses to resolve: {len(pending):,}")
    if not pending:
        log.info("All addresses already cached.")
        return 0

    found = 0
    for idx, addr in enumerate(pending, 1):
        username = fetch_profile(addr)
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO opensea_profiles (address, os_username)
                VALUES (%s, %s)
                ON CONFLICT (address) DO UPDATE
                    SET os_username=EXCLUDED.os_username,
                        resolved_at=CURRENT_TIMESTAMP
            """, (addr, username))
        conn.commit()

        if username:
            found += 1
            log.info(f"  [{idx:4d}/{len(pending)}] {addr[:10]}... -> {username}  "
                     f"(total: {found})")
        elif idx % 100 == 0:
            log.info(f"  [{idx:4d}/{len(pending)}] {found} usernames so far...")

        time.sleep(RATE_WAIT)

    log.info(f"Complete -- {found} OpenSea usernames found.")
    return found


def print_summary(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*), COUNT(os_username) FROM opensea_profiles")
        total, named = cur.fetchone()
    print(f"\n{'='*55}")
    print(f"OpenSea Cache: {total:,} addresses | {named} with usernames")
    if named:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT address, os_username FROM opensea_profiles
                WHERE os_username IS NOT NULL
                ORDER BY os_username LIMIT 30
            """)
            rows = cur.fetchall()
        print("\nUsernames found:")
        for addr, name in rows:
            print(f"  {addr[:10]}...{addr[-6:]}  ->  {name}")
    print('='*55)


def main():
    log.info(f"{config.COLLECTION_NAME} OpenSea Profile Resolver")
    conn = get_connection()
    log.info("PostgreSQL connected.")
    setup_schema(conn)
    fetch_all_profiles(conn)
    print_summary(conn)
    conn.close()
    log.info("Done.")


if __name__ == "__main__":
    main()
