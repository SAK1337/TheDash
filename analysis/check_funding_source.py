#!/usr/bin/env python3
"""
check_funding_source.py
=======================
For a list of wallet addresses, find the FIRST incoming ETH transfer
(external and internal) via Etherscan.

Used to answer: "are these wallets funded by the same source?"

Usage:
    python -m analysis.check_funding_source <label1>:<address1> <label2>:<address2>

Example:
    python -m analysis.check_funding_source \\
        whale1:0xabc...123 whale2:0xdef...456
"""

import sys
import os
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import config

BASE = f"https://api.etherscan.io/v2/api?chainid={config.CHAIN_ID}"

# Known CEX / mixer hot wallets -- general Ethereum infrastructure
KNOWN_FUNDING_SOURCES = {
    "0x28c6c06298d514db089934071355e5743bf21d60": "Binance 14",
    "0x21a31ee1afc51d94c2efccaa2092ad1028285549": "Binance 15",
    "0xdfd5293d8e347dfe59e90efd55b2956a1343963d": "Binance 16",
    "0x56eddb7aa87536c09ccc2793473599fd21a8b17f": "Binance 17",
    "0x9696f59e4d72e237be84ffd425dcad154bf96976": "Binance 18",
    "0x4976a4a02f38326660d17bf34b431dc6e2eb2327": "Binance 19",
    "0x564286362092d8e7936f0549571a803b203aaced": "Binance 20",
    "0x0681d8db095565fe8a346fa0277bffde9c0edbbf": "Binance 21",
    "0x71660c4005ba85c37ccec55d0c4493e66fe775d3": "Coinbase 1",
    "0x503828976d22510aad0201ac7ec88293211d23da": "Coinbase 2",
    "0xddfabcdc4d8ffc6d5beaf154f18b778f892a0740": "Coinbase 3",
    "0x3cd751e6b0078be393132286c442345e5dc49699": "Coinbase 4",
    "0xb5d85cbf7cb3ee0d56b3bb207d5fc4b82f43f511": "Coinbase 5",
    "0xeb2629a2734e272bcc07bda959863f316f4bd4cf": "Coinbase 6",
    "0xd688aea8f7d450909ade10c47faa95707b0682d9": "Coinbase 7",
    "0x02466e547bfdab679fc49e96bbfc62b9747d997c": "Coinbase 8",
    "0x6b71dc5fdd7ee313c4ff7f5b0b3be8bb6c6c2d3d": "Coinbase 9",
    "0xa9d1e08c7793af67e9d92fe308d5697fb81d3e43": "Coinbase 10",
    "0x722122df12d4e14e13ac3b6895a86e84145b6967": "Tornado Cash Router",
    "0x8589427373d6d84e98730d7795d8f6f8731fda16": "Tornado Cash 0.1 ETH",
    "0x47ce0c6ed5b0ce3d3a51fdb1c52dc66a7c3c2936": "Tornado Cash 1 ETH",
    "0x910cbd523d972eb0a6f4cae4618ad62622b39dbf": "Tornado Cash 10 ETH",
    "0xa160cdab225685da1d56aa342ad8841c3b53f291": "Tornado Cash 100 ETH",
    "0xd817a100ab8a29fe3dbd925c2eb489d67f758da9": "HitBTC",
    "0xf89d7b9c864f589bbf53a82105107622b35eaa40": "Bybit",
}


def first_external_incoming(addr):
    """Find the first external ETH transfer where addr is the recipient."""
    url = (f"{BASE}&module=account&action=txlist&address={addr}"
           f"&startblock=0&endblock=99999999&page=1&offset=50&sort=asc"
           f"&apikey={config.ETHERSCAN_API_KEY}")
    r = requests.get(url, timeout=30).json()
    if r.get("status") != "1":
        return None
    for tx in r.get("result", []):
        if tx.get("to", "").lower() == addr.lower() and int(tx.get("value", "0")) > 0:
            return {
                "from":      tx["from"].lower(),
                "hash":      tx["hash"],
                "value_wei": int(tx["value"]),
                "timestamp": int(tx["timeStamp"]),
                "block":     int(tx["blockNumber"]),
                "kind":      "external",
            }
    return None


def first_internal_incoming(addr):
    """Find the first internal ETH transfer where addr is the recipient."""
    url = (f"{BASE}&module=account&action=txlistinternal&address={addr}"
           f"&startblock=0&endblock=99999999&page=1&offset=50&sort=asc"
           f"&apikey={config.ETHERSCAN_API_KEY}")
    r = requests.get(url, timeout=30).json()
    if r.get("status") != "1":
        return None
    for tx in r.get("result", []):
        if tx.get("to", "").lower() == addr.lower() and int(tx.get("value", "0")) > 0:
            return {
                "from":      tx["from"].lower(),
                "hash":      tx["hash"],
                "value_wei": int(tx["value"]),
                "timestamp": int(tx["timeStamp"]),
                "block":     int(tx["blockNumber"]),
                "kind":      "internal",
            }
    return None


def classify(source_addr):
    label = KNOWN_FUNDING_SOURCES.get(source_addr.lower())
    if label:
        return f"**{label}** ({source_addr})"
    return source_addr


def main():
    if len(sys.argv) < 2:
        print("Usage: python -m analysis.check_funding_source <label>:<address> ...")
        print("Example: python -m analysis.check_funding_source whale1:0xabc...123 whale2:0xdef...456")
        sys.exit(1)

    wallets = []
    for arg in sys.argv[1:]:
        if ':' in arg:
            name, addr = arg.split(':', 1)
        else:
            name, addr = arg[:10], arg
        wallets.append((name, addr))

    results = {}
    for name, addr in wallets:
        print(f"Checking {name} ({addr}) ...")
        ext = first_external_incoming(addr)
        time.sleep(0.25)
        intn = first_internal_incoming(addr)
        time.sleep(0.25)

        candidates = [x for x in [ext, intn] if x]
        if not candidates:
            print(f"  WARNING: No incoming ETH found.")
            results[name] = None
            continue
        first = min(candidates, key=lambda x: x["block"])
        results[name] = first
        dt = datetime.fromtimestamp(first["timestamp"], tz=timezone.utc)
        eth = first["value_wei"] / 1e18
        print(f"  First funding ({first['kind']}): {eth:.4f} ETH")
        print(f"    From  : {classify(first['from'])}")
        print(f"    Block : {first['block']:,}")
        print(f"    Date  : {dt:%Y-%m-%d %H:%M UTC}")
        print(f"    TxHash: {first['hash']}")
        print()

    print("=" * 72)
    print("VERDICT")
    print("=" * 72)
    funders = {name: (r["from"] if r else None) for name, r in results.items()}
    unique_funders = set(v for v in funders.values() if v)
    if len(unique_funders) == 1:
        shared = unique_funders.pop()
        label  = KNOWN_FUNDING_SOURCES.get(shared, shared)
        print(f"  SHARED FUNDING SOURCE: {label}")
        print(f"     Both wallets were first funded by {shared}")
        print(f"     This is strong evidence the wallets are operated by the same person.")
    else:
        print(f"  DIFFERENT FUNDING SOURCES:")
        for name, f in funders.items():
            print(f"     {name}: {classify(f) if f else 'unknown'}")
        print(f"     The wallets may still be the same operator, but there's no direct link.")

    if all(results.values()) and len(wallets) >= 2:
        t1 = results[wallets[0][0]]["timestamp"]
        t2 = results[wallets[1][0]]["timestamp"]
        gap_days = abs(t1 - t2) / 86400
        print(f"\n  Time gap between first fundings: {gap_days:.1f} days")
        if gap_days < 1:
            print("    -> Same-day funding is a strong co-operator signal.")
        elif gap_days < 30:
            print("    -> Funding within a month is weakly suggestive.")
        else:
            print("    -> Funding months/years apart weakens the co-operator hypothesis.")


if __name__ == "__main__":
    main()
