#!/usr/bin/env python3
"""
historical_analysis.py
======================
Fetches all historical NFT transactions from Etherscan and produces
a JSON analysis summary plus a Markdown report.

This is a standalone data-collection + analysis script. For ongoing
incremental updates, use ingest/refresh_transactions.py instead.

Run:
    python -m analysis.historical_analysis

Requirements:
    pip install -r requirements.txt
"""

import sys
import os
import json
import time
from datetime import datetime
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import config

MAX_PAGES = 100  # Etherscan API limit: 10,000 transactions (100 pages x 100)
DATA_DIR = config.PROJECT_ROOT / "output"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def fetch_all_transactions():
    """Fetch all historical transactions with pagination."""
    print(f"=== {config.COLLECTION_NAME} Historical Analysis ===")
    print(f"Contract: {config.CONTRACT_ADDRESS}")
    print(f"Max Pages: {MAX_PAGES}")
    print(f"Output: {DATA_DIR}")
    print()

    all_transactions = []
    failed_pages = []
    transaction_file = DATA_DIR / "all_transactions.json"

    if transaction_file.exists():
        print("Loading cached transactions...")
        with open(transaction_file, 'r') as f:
            cached_data = json.load(f)
        all_transactions = cached_data.get('transactions', [])
        print(f"  Loaded {len(all_transactions)} cached transactions")
        return all_transactions, failed_pages

    print("Fetching from Etherscan API...")

    for page in range(1, MAX_PAGES + 1):
        print(f"  Page {page}/{MAX_PAGES}...", end=" ")
        url = (
            f"https://api.etherscan.io/v2/api?chainid={config.CHAIN_ID}"
            f"&module=account&action=tokennfttx"
            f"&contractaddress={config.CONTRACT_ADDRESS}"
            f"&page={page}&offset=100&sort=desc"
            f"&apikey={config.ETHERSCAN_API_KEY}"
        )

        try:
            response = requests.get(url, timeout=30)
            data = response.json()

            if data.get('status') == '1':
                transactions = data.get('result', [])
                all_transactions.extend(transactions)
                print(f"  {len(transactions)} transactions")

                if page % 5 == 0:
                    progress_file = DATA_DIR / f"transactions_page_{page}.json"
                    with open(progress_file, 'w') as f:
                        json.dump({
                            'transactions': all_transactions,
                            'fetched_at': datetime.now().isoformat(),
                            'total_pages': page,
                        }, f, indent=2)

                if len(transactions) < 100:
                    print(f"  Reached end of transaction history at page {page}")
                    break
                time.sleep(0.5)
            else:
                print(f"  Failed: {data.get('message', 'Unknown error')}")
                failed_pages.append(page)
                if 'rate limit' in data.get('message', '').lower():
                    print("    Rate limited, waiting 10 seconds...")
                    time.sleep(10)
        except Exception as e:
            print(f"  Error: {str(e)}")
            failed_pages.append(page)
            time.sleep(3)

    with open(transaction_file, 'w') as f:
        json.dump({
            'transactions': all_transactions,
            'fetched_at': datetime.now().isoformat(),
            'total_pages': page,
            'failed_pages': failed_pages,
        }, f, indent=2)

    print(f"  Saved {len(all_transactions)} transactions to {transaction_file}")
    return all_transactions, failed_pages


def analyze_transactions(transactions):
    """Analyze transaction patterns and return a summary dict."""
    print("\nAnalyzing transaction patterns...")

    if not transactions:
        print("  No transactions to analyze")
        return None

    total_transactions = len(transactions)

    from_addresses = [tx.get('from', '') for tx in transactions]
    to_addresses = [tx.get('to', '') for tx in transactions]
    all_addresses = from_addresses + to_addresses

    unique_from = len(set(from_addresses))
    unique_to = len(set(to_addresses))
    unique_total = len(set(all_addresses))

    token_ids = [tx.get('tokenID', '') for tx in transactions]
    unique_tokens = len(set(token_ids))

    timestamps = [int(tx.get('timeStamp', 0)) for tx in transactions]
    first_tx_time = datetime.fromtimestamp(min(timestamps)) if timestamps else None
    last_tx_time = datetime.fromtimestamp(max(timestamps)) if timestamps else None

    if first_tx_time and last_tx_time:
        time_span = last_tx_time - first_tx_time
        days = time_span.days
        hours = time_span.total_seconds() / 3600
    else:
        days = hours = 0

    methods = [tx.get('functionName', 'unknown') for tx in transactions]
    method_counts = Counter(methods)
    method_analysis = [
        {'method': m, 'count': c, 'percentage': round(c / total_transactions * 100, 2)}
        for m, c in method_counts.most_common()
    ]

    sender_counts = Counter(from_addresses)
    top_senders = [
        {'address': a, 'transactions': c, 'percentage': round(c / total_transactions * 100, 2)}
        for a, c in sender_counts.most_common(10)
    ]

    receiver_counts = Counter(to_addresses)
    top_receivers = [
        {'address': a, 'transactions': c, 'percentage': round(c / total_transactions * 100, 2)}
        for a, c in receiver_counts.most_common(10)
    ]

    daily_activity = defaultdict(lambda: {'transactions': 0, 'addresses': set()})
    for tx in transactions:
        timestamp = int(tx.get('timeStamp', 0))
        if timestamp:
            d = datetime.fromtimestamp(timestamp).strftime('%Y-%m-%d')
            daily_activity[d]['transactions'] += 1
            daily_activity[d]['addresses'].add(tx.get('from', ''))
            daily_activity[d]['addresses'].add(tx.get('to', ''))

    daily_list = [
        {'date': d, 'transactions': data['transactions'], 'unique_addresses': len(data['addresses'])}
        for d, data in sorted(daily_activity.items())
    ]

    gas_prices = []
    for tx in transactions:
        gas_price = tx.get('gasPrice')
        if gas_price and gas_price != '0':
            try:
                gas_prices.append(int(gas_price) / 1e9)
            except (ValueError, TypeError):
                pass

    gas_analysis = {
        'average_gwei': round(sum(gas_prices) / len(gas_prices), 2) if gas_prices else 0,
        'min_gwei': round(min(gas_prices), 2) if gas_prices else 0,
        'max_gwei': round(max(gas_prices), 2) if gas_prices else 0,
        'samples': len(gas_prices),
    }

    analysis = {
        'metadata': {
            'generated_at': datetime.now().isoformat(),
            'collection': config.COLLECTION_NAME,
            'contract': config.CONTRACT_ADDRESS,
            'total_transactions': total_transactions,
            'time_range': {
                'first': first_tx_time.isoformat() if first_tx_time else None,
                'last': last_tx_time.isoformat() if last_tx_time else None,
                'days': days,
                'hours': round(hours, 1),
            },
        },
        'statistics': {
            'unique_from_addresses': unique_from,
            'unique_to_addresses': unique_to,
            'unique_addresses_total': unique_total,
            'unique_tokens_traded': unique_tokens,
            'supply_coverage': round((unique_tokens / config.TOTAL_SUPPLY) * 100, 2),
        },
        'method_analysis': method_analysis,
        'top_senders': top_senders,
        'top_receivers': top_receivers,
        'gas_analysis': gas_analysis,
        'daily_activity': daily_list,
    }

    analysis_file = DATA_DIR / "analysis_summary.json"
    with open(analysis_file, 'w') as f:
        json.dump(analysis, f, indent=2)
    print(f"  Analysis saved to {analysis_file}")
    return analysis


def main():
    transactions, failed = fetch_all_transactions()
    analysis = analyze_transactions(transactions)
    if analysis:
        meta = analysis['metadata']
        stats = analysis['statistics']
        print(f"\n{'='*55}")
        print(f"  {config.COLLECTION_NAME} Historical Analysis Complete")
        print(f"  Transactions: {meta['total_transactions']:,}")
        print(f"  Participants: {stats['unique_addresses_total']:,}")
        print(f"  Supply coverage: {stats['supply_coverage']}%")
        print(f"{'='*55}")


if __name__ == "__main__":
    main()
