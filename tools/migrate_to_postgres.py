#!/usr/bin/env python3
"""
migrate_to_postgres.py
======================
Migrates NFT transaction data from a SQLite database to PostgreSQL.

Usage:
    python -m tools.migrate_to_postgres <path/to/database.db>

The script will:
  1. Create the PostgreSQL analysis database if needed
  2. Create the transactions table and indexes
  3. Migrate all rows from SQLite
  4. Print a summary
"""

import sys
import os
import sqlite3
import json
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg2
import config
from core.db import get_connection


def create_postgres_database():
    """Create PostgreSQL database if it doesn't exist."""
    print("1. Creating PostgreSQL database...")
    db_name = config.POSTGRES_CONFIG["database"]

    try:
        conn = get_connection(database="postgres")
        conn.autocommit = True
        cursor = conn.cursor()

        cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
        if cursor.fetchone():
            print(f"   Database '{db_name}' already exists")
        else:
            cursor.execute(f'CREATE DATABASE "{db_name}"')
            print(f"   Database '{db_name}' created successfully")

        cursor.close()
        conn.close()

        conn = get_connection()
        cursor = conn.cursor()
        return conn, cursor

    except Exception as e:
        print(f"   [ERROR] Failed to create PostgreSQL database: {e}")
        return None, None


def create_postgres_schema(cursor):
    """Create PostgreSQL schema."""
    print("2. Creating PostgreSQL schema...")

    try:
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id SERIAL PRIMARY KEY,
            block_number INTEGER,
            timestamp INTEGER,
            transaction_hash TEXT UNIQUE,
            from_address TEXT,
            to_address TEXT,
            token_id TEXT,
            method TEXT,
            gas_price TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON transactions(timestamp)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_from ON transactions(from_address)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_to ON transactions(to_address)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_method ON transactions(method)")

        print("   Schema created successfully")
        return True
    except Exception as e:
        print(f"   [ERROR] Failed to create schema: {e}")
        return False


def migrate_data(sqlite_conn, pg_cursor, pg_conn):
    """Migrate data from SQLite to PostgreSQL."""
    print("3. Migrating data from SQLite to PostgreSQL...")

    try:
        sqlite_cursor = sqlite_conn.cursor()
        sqlite_cursor.execute("SELECT COUNT(*) FROM transactions")
        count = sqlite_cursor.fetchone()[0]
        print(f"   Found {count} transactions in SQLite database")

        if count == 0:
            print("   No data to migrate")
            return 0

        sqlite_cursor.execute("""
            SELECT block_number, timestamp, transaction_hash,
                   from_address, to_address, token_id, method, gas_price
            FROM transactions ORDER BY timestamp
        """)

        migrated = 0
        batch_size = 100
        batch = []

        for row in sqlite_cursor:
            batch.append(row)
            if len(batch) >= batch_size:
                pg_cursor.executemany("""
                    INSERT INTO transactions
                    (block_number, timestamp, transaction_hash, from_address,
                     to_address, token_id, method, gas_price)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (transaction_hash) DO NOTHING
                """, batch)
                pg_conn.commit()
                migrated += len(batch)
                print(f"   Migrated {migrated}/{count} transactions...")
                batch = []

        if batch:
            pg_cursor.executemany("""
                INSERT INTO transactions
                (block_number, timestamp, transaction_hash, from_address,
                 to_address, token_id, method, gas_price)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (transaction_hash) DO NOTHING
            """, batch)
            pg_conn.commit()
            migrated += len(batch)

        print(f"   Successfully migrated {migrated} transactions")
        return migrated

    except Exception as e:
        print(f"   [ERROR] Failed to migrate data: {e}")
        return 0


def main():
    if len(sys.argv) < 2:
        print("Usage: python -m tools.migrate_to_postgres <path/to/database.db>")
        sys.exit(1)

    sqlite_path = sys.argv[1]
    db_name = config.POSTGRES_CONFIG["database"]

    print("=" * 60)
    print(f"{config.COLLECTION_NAME} SQLite to PostgreSQL Migration")
    print("=" * 60)

    if not os.path.exists(sqlite_path):
        print(f"[ERROR] SQLite database not found: {sqlite_path}")
        sys.exit(1)

    print(f"\nConnecting to SQLite database: {sqlite_path}")
    try:
        sqlite_conn = sqlite3.connect(sqlite_path)
        print("   SQLite connection successful")
    except Exception as e:
        print(f"   [ERROR] Failed to connect to SQLite: {e}")
        sys.exit(1)

    pg_conn, pg_cursor = create_postgres_database()
    if not pg_conn or not pg_cursor:
        sqlite_conn.close()
        sys.exit(1)

    if not create_postgres_schema(pg_cursor):
        pg_conn.close()
        sqlite_conn.close()
        sys.exit(1)

    migrated = migrate_data(sqlite_conn, pg_cursor, pg_conn)

    pg_conn.commit()
    pg_cursor.close()
    pg_conn.close()
    sqlite_conn.close()

    print("\n" + "=" * 60)
    print("Migration Complete!")
    print("=" * 60)
    print(f"\nSuccessfully migrated {migrated} transactions to PostgreSQL.")
    print(f"\nNext steps:")
    print(f"  1. Test connection: python -m tools.test_connection")
    print(f"  2. Fetch prices:    python -m ingest.fetch_prices")
    print(f"  3. Resolve ENS:     python -m ingest.fetch_ens_names")
    print(f"  4. Generate report: python -m report.generate_report")


if __name__ == "__main__":
    main()
