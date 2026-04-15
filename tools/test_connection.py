#!/usr/bin/env python3
"""
test_connection.py
==================
Tests PostgreSQL connectivity and lists available databases.
Consolidated from multiple test scripts in the original project.

Run:
    python -m tools.test_connection
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from core.db import get_connection


def test_postgres_connection():
    """Test PostgreSQL connection using config."""
    print("Testing PostgreSQL connection...")
    print(f"  Host: {config.POSTGRES_CONFIG['host']}:{config.POSTGRES_CONFIG['port']}")
    print(f"  Database: {config.POSTGRES_CONFIG['database']}")
    print(f"  User: {config.POSTGRES_CONFIG['user']}")

    try:
        # Test connection to default database first
        conn = get_connection(database="postgres")
        print("\n[SUCCESS] Connected to PostgreSQL!")

        cursor = conn.cursor()
        cursor.execute("SELECT version()")
        version = cursor.fetchone()[0]
        print(f"PostgreSQL Version: {version.split(',')[0]}")

        # List databases
        cursor.execute("SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY datname")
        databases = cursor.fetchall()
        print(f"\nAvailable databases:")
        for db in databases:
            print(f"  - {db[0]}")

        # Check if our analysis database exists
        db_name = config.POSTGRES_CONFIG['database']
        cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
        if cursor.fetchone():
            print(f"\n[SUCCESS] '{db_name}' database exists")

            cursor.close()
            conn.close()

            # Connect to the analysis database and check tables
            conn2 = get_connection()
            cur2 = conn2.cursor()
            cur2.execute("""
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = 'public' ORDER BY table_name
            """)
            tables = cur2.fetchall()
            if tables:
                print(f"\nTables in '{db_name}':")
                for t in tables:
                    cur2.execute(f"SELECT COUNT(*) FROM {t[0]}")
                    count = cur2.fetchone()[0]
                    print(f"  - {t[0]}: {count:,} rows")
            else:
                print(f"\n[INFO] '{db_name}' exists but has no tables yet.")
                print("  Run: python -m ingest.refresh_transactions")

            cur2.close()
            conn2.close()
        else:
            print(f"\n[INFO] '{db_name}' database doesn't exist yet.")
            print(f"  It will be created when you run: python -m tools.migrate_to_postgres")
            cursor.close()
            conn.close()

        print("\n[SUCCESS] PostgreSQL test passed!")
        return True

    except Exception as e:
        print(f"\n[ERROR] PostgreSQL connection failed: {e}")
        print("\nTroubleshooting:")
        print("1. Make sure PostgreSQL service is running:")
        print("   - Windows: Press Win+R, type 'services.msc', find PostgreSQL service")
        print("   - Linux/Mac: sudo systemctl status postgresql")
        print(f"\n2. Check your .env file has the correct POSTGRES_PASSWORD")
        print(f"\n3. Check port {config.POSTGRES_CONFIG['port']} is accessible:")
        print(f"   netstat -an | grep {config.POSTGRES_CONFIG['port']}")
        return False


if __name__ == "__main__":
    test_postgres_connection()
