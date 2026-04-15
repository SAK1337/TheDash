#!/usr/bin/env python3
"""
start_postgres.py
=================
Attempts to start the PostgreSQL service on Windows and tests the connection.

Run:
    python -m tools.start_postgres
"""

import sys
import os
import subprocess
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config


def start_postgres_service():
    """Try to start PostgreSQL service on Windows."""
    print("Attempting to start PostgreSQL service...")

    service_names = [
        "postgresql-x64-16",
        "postgresql-x64-15",
        "postgresql-x64-14",
        "postgresql-x64-13",
        "postgresql",
        "PostgreSQL",
    ]

    for service_name in service_names:
        try:
            print(f"  Checking service: {service_name}...")
            result = subprocess.run(
                ["sc", "query", service_name],
                capture_output=True, text=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )

            if "SERVICE_NAME" in result.stdout:
                print(f"  Found service: {service_name}")
                if "RUNNING" in result.stdout:
                    print(f"  Service is already running")
                    return True
                else:
                    print(f"  Starting service...")
                    subprocess.run(
                        ["net", "start", service_name],
                        capture_output=True, text=True,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                    )
                    time.sleep(3)
                    result = subprocess.run(
                        ["sc", "query", service_name],
                        capture_output=True, text=True,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                    )
                    if "RUNNING" in result.stdout:
                        print(f"  Service started successfully")
                        return True
                    else:
                        print(f"  Failed to start service")
        except Exception as e:
            print(f"  Error checking service {service_name}: {e}")
            continue

    print("\nCould not find or start PostgreSQL service.")
    return False


def test_postgres_connection():
    """Test PostgreSQL connection after starting service."""
    print("\nTesting PostgreSQL connection...")

    try:
        import psycopg2
        conn = psycopg2.connect(
            host=config.POSTGRES_CONFIG["host"],
            port=config.POSTGRES_CONFIG["port"],
            database="postgres",
            user=config.POSTGRES_CONFIG["user"],
            password=config.POSTGRES_CONFIG["password"],
            connect_timeout=5,
        )
        print("SUCCESS: Connected to PostgreSQL!")

        cursor = conn.cursor()
        cursor.execute("SELECT version()")
        version = cursor.fetchone()[0]
        print(f"PostgreSQL Version: {version.split(',')[0]}")

        cursor.close()
        conn.close()
        return True
    except Exception as e:
        print(f"FAILED: {e}")
        return False


def main():
    print("=" * 60)
    print("PostgreSQL Service Starter")
    print("=" * 60)

    if start_postgres_service():
        time.sleep(2)
        if test_postgres_connection():
            print("\n" + "=" * 60)
            print("PostgreSQL is ready!")
            print("=" * 60)
            print("\nYou can now run:")
            print("  python -m tools.test_connection")
            print("  python -m ingest.refresh_transactions")
            return True
        else:
            print("\nService started but connection failed.")
            print("Check your .env file for correct POSTGRES_PASSWORD.")
            return False
    else:
        print("\nCould not start PostgreSQL service automatically.")
        print("\nManual steps:")
        print("  Windows: Press Win+R, type 'services.msc', find PostgreSQL")
        print("  Linux:   sudo systemctl start postgresql")
        print("  macOS:   brew services start postgresql")
        return False


if __name__ == "__main__":
    try:
        import psycopg2
    except ImportError:
        print("Installing psycopg2...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "psycopg2-binary"])
    main()
