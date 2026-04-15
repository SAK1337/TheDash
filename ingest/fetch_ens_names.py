#!/usr/bin/env python3
"""
fetch_ens_names.py
==================
Resolves ENS reverse names for all unique addresses in the database
and caches them in the `ens_cache` PostgreSQL table.

Uses Alchemy JSON-RPC (eth_call) with ENS reverse resolution:
  1. Compute namehash(<address_lower_no_0x>.addr.reverse)
  2. Batch eth_call to ENS Registry resolver(bytes32)
  3. Batch eth_call to resolver.name(bytes32)

Run:
    python -m ingest.fetch_ens_names

Requirements:
    pip install -r requirements.txt
"""

import sys
import os
import time
import logging

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg2
import psycopg2.extras

import config
from core.db import get_connection
from core.rpc import (
    rpc_batch, reverse_node_hex, pad32,
    decode_address, decode_string,
)

RESOLVER_SEL = "0x0178b8bf"   # resolver(bytes32)
NAME_SEL     = "0x691f3431"   # name(bytes32)

BATCH_SIZE = 50
RATE_WAIT  = 0.2

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

CREATE_ENS_TABLE = """
CREATE TABLE IF NOT EXISTS ens_cache (
    address     TEXT PRIMARY KEY,
    ens_name    TEXT,
    resolved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""

# -- ENS resolution ------------------------------------------------------------

def resolve_addresses(addresses: list) -> dict:
    """Two-pass ENS reverse resolution. Returns {address: name_or_None}."""
    nodes = [reverse_node_hex(a) for a in addresses]

    resolver_calls = [
        ("eth_call", [{"to": config.ENS_REGISTRY, "data": f"{RESOLVER_SEL}{pad32(n)}"}, "latest"])
        for n in nodes
    ]
    resolvers = [decode_address(r) for r in rpc_batch(resolver_calls)]

    valid = [(i, resolvers[i], nodes[i]) for i in range(len(addresses)) if resolvers[i]]
    name_map = {}
    if valid:
        name_calls = [
            ("eth_call", [{"to": res, "data": f"{NAME_SEL}{pad32(node)}"}, "latest"])
            for _, res, node in valid
        ]
        name_results = rpc_batch(name_calls)
        for j, (i, _, _) in enumerate(valid):
            name_map[i] = decode_string(name_results[j])

    return {addr: name_map.get(i) for i, addr in enumerate(addresses)}

# -- Database operations -------------------------------------------------------

def setup_schema(conn):
    with conn.cursor() as cur:
        cur.execute(CREATE_ENS_TABLE)
    conn.commit()


def get_pending_addresses(conn):
    """Return all unique addresses not yet in ens_cache."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT LOWER(addr) AS addr FROM (
                SELECT from_address AS addr FROM transactions WHERE from_address IS NOT NULL
                UNION
                SELECT to_address   FROM transactions WHERE to_address   IS NOT NULL
                UNION
                SELECT from_address FROM sales_prices  WHERE from_address IS NOT NULL
                UNION
                SELECT to_address   FROM sales_prices  WHERE to_address   IS NOT NULL
            ) a
            WHERE LENGTH(LOWER(addr)) = 42
              AND LOWER(addr) NOT IN (SELECT address FROM ens_cache)
        """)
        return [r[0] for r in cur.fetchall()]


def fetch_all_ens(conn):
    pending = get_pending_addresses(conn)
    log.info(f"Addresses to resolve: {len(pending):,}")
    if not pending:
        log.info("All addresses already cached.")
        return 0

    total_found = 0
    batches = (len(pending) + BATCH_SIZE - 1) // BATCH_SIZE

    for b, start in enumerate(range(0, len(pending), BATCH_SIZE)):
        batch = pending[start:start + BATCH_SIZE]
        try:
            results = resolve_addresses(batch)
            records = list(results.items())
            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO ens_cache (address, ens_name)
                    VALUES (%s, %s)
                    ON CONFLICT (address) DO UPDATE
                        SET ens_name=EXCLUDED.ens_name,
                            resolved_at=CURRENT_TIMESTAMP
                """, records)
            conn.commit()
            found = sum(1 for _, n in records if n)
            total_found += found
            done = min(start + BATCH_SIZE, len(pending))
            log.info(f"  Batch {b+1:3d}/{batches} | {done:4d}/{len(pending)} | "
                     f"{found} ENS names in batch | {total_found} total found")
        except Exception as e:
            log.error(f"  Batch {b+1} failed: {e}")
        time.sleep(RATE_WAIT)

    log.info(f"Complete -- {total_found} ENS names resolved.")
    return total_found


def print_summary(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*), COUNT(ens_name) FROM ens_cache")
        total, named = cur.fetchone()
    print(f"\n{'='*55}")
    print(f"ENS Cache: {total:,} addresses | {named} with ENS names")
    if named:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT address, ens_name FROM ens_cache
                WHERE ens_name IS NOT NULL
                ORDER BY ens_name LIMIT 30
            """)
            rows = cur.fetchall()
        print("\nENS names found:")
        for addr, name in rows:
            print(f"  {addr[:10]}...{addr[-6:]}  ->  {name}")
    print('='*55)


def main():
    log.info(f"{config.COLLECTION_NAME} ENS Name Resolver")
    conn = get_connection()
    log.info("PostgreSQL connected.")
    setup_schema(conn)
    fetch_all_ens(conn)
    print_summary(conn)
    conn.close()
    log.info("Done.")


if __name__ == "__main__":
    main()
