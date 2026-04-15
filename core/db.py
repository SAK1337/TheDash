"""
core/db.py - Database connection helpers and schema management.

Provides a single entry point for all PostgreSQL operations so that
connection details live only in config.py.
"""

import psycopg2
import psycopg2.extras

import config

# -- Connection helpers ---------------------------------------------------------

def get_connection(**overrides):
    """Return a new psycopg2 connection using config.POSTGRES_CONFIG.

    Any keyword arguments override config values (e.g. database='postgres'
    to connect to the default DB before creating the analysis DB).
    """
    params = {**config.POSTGRES_CONFIG, **overrides}
    return psycopg2.connect(**params)


def query(conn, sql, params=None):
    """Execute *sql* and return all rows."""
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchall()


def scalar(conn, sql, params=None):
    """Execute *sql* and return the first column of the first row."""
    rows = query(conn, sql, params)
    return rows[0][0] if rows else None


# -- Schema creation ------------------------------------------------------------

TRANSACTIONS_TABLE = """
CREATE TABLE IF NOT EXISTS transactions (
    id               SERIAL PRIMARY KEY,
    block_number     INTEGER,
    timestamp        INTEGER,
    transaction_hash TEXT UNIQUE,
    from_address     TEXT,
    to_address       TEXT,
    token_id         TEXT,
    method           TEXT,
    gas_price        TEXT,
    created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""

TRANSACTIONS_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_timestamp ON transactions(timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_from ON transactions(from_address)",
    "CREATE INDEX IF NOT EXISTS idx_to ON transactions(to_address)",
    "CREATE INDEX IF NOT EXISTS idx_method ON transactions(method)",
]

ENS_CACHE_TABLE = """
CREATE TABLE IF NOT EXISTS ens_cache (
    address     TEXT PRIMARY KEY,
    ens_name    TEXT,
    resolved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""

OPENSEA_PROFILES_TABLE = """
CREATE TABLE IF NOT EXISTS opensea_profiles (
    address      TEXT PRIMARY KEY,
    os_username  TEXT,
    resolved_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""

SALES_PRICES_TABLE = """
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

SALES_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_sp_ts   ON sales_prices(sale_timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_sp_tok  ON sales_prices(token_id)",
    "CREATE INDEX IF NOT EXISTS idx_sp_from ON sales_prices(from_address)",
    "CREATE INDEX IF NOT EXISTS idx_sp_to   ON sales_prices(to_address)",
    "CREATE INDEX IF NOT EXISTS idx_sp_tx   ON sales_prices(tx_hash)",
]

ETH_USD_TABLE = """
CREATE TABLE IF NOT EXISTS eth_usd_daily (
    price_date DATE PRIMARY KEY,
    eth_usd    NUMERIC(20,4) NOT NULL,
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""


def ensure_schema(conn):
    """Create all tables and indexes if they do not already exist."""
    with conn.cursor() as cur:
        cur.execute(TRANSACTIONS_TABLE)
        for idx in TRANSACTIONS_INDEXES:
            cur.execute(idx)
        cur.execute(ENS_CACHE_TABLE)
        cur.execute(OPENSEA_PROFILES_TABLE)
        cur.execute(SALES_PRICES_TABLE)
        for idx in SALES_INDEXES:
            cur.execute(idx)
        cur.execute(ETH_USD_TABLE)
    conn.commit()


# -- SQL filter helpers ---------------------------------------------------------

def build_method_filter(patterns, column="method"):
    """Build a SQL LIKE filter from a list of method-name substrings.

    >>> build_method_filter(["fulfillAvailable", "matchAdvanced"])
    "(method LIKE '%%fulfillAvailable%%' OR method LIKE '%%matchAdvanced%%')"
    """
    if not patterns or patterns == [""]:
        return "FALSE"
    clauses = [f"{column} LIKE '%%{p}%%'" for p in patterns]
    return "(" + " OR ".join(clauses) + ")"
