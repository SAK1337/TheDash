"""
core/rpc.py - Alchemy JSON-RPC batch helper and ENS crypto utilities.

All functions that talk to an Ethereum node live here so that the
Alchemy API key is imported once from config.py.
"""

import requests

import config

# -- Lazy import for pycryptodome (Keccak) -------------------------------------

def _ensure_keccak():
    """Import pycryptodome's Keccak, installing if needed."""
    try:
        from Crypto.Hash import keccak as _k
        return _k
    except ImportError:
        import subprocess, sys
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "pycryptodome"],
            stdout=subprocess.DEVNULL,
        )
        from Crypto.Hash import keccak as _k
        return _k

_keccak_mod = None

def keccak256(data: bytes) -> bytes:
    """Compute Keccak-256 hash (used by ENS namehash)."""
    global _keccak_mod
    if _keccak_mod is None:
        _keccak_mod = _ensure_keccak()
    k = _keccak_mod.new(digest_bits=256)
    k.update(data)
    return k.digest()


# -- ENS namehash utilities ----------------------------------------------------

def namehash(name: str) -> bytes:
    """Compute the ENS namehash for *name*."""
    node = b'\x00' * 32
    if name:
        for label in reversed(name.split('.')):
            node = keccak256(node + keccak256(label.encode('utf-8')))
    return node


def reverse_node_hex(address: str) -> str:
    """Return the hex-encoded namehash for the ENS reverse record of *address*."""
    addr = address[2:].lower() if address.lower().startswith('0x') else address.lower()
    return '0x' + namehash(f"{addr}.addr.reverse").hex()


def pad32(hex_val: str) -> str:
    """Left-pad a hex value to 32 bytes (64 hex chars)."""
    v = hex_val[2:] if hex_val.startswith('0x') else hex_val
    return v.zfill(64)


# -- ABI decoding helpers ------------------------------------------------------

def decode_address(result: str):
    """Decode an ABI-encoded address from an eth_call result."""
    if not result or len(result) < 42:
        return None
    addr = '0x' + result[-40:]
    return None if int(addr, 16) == 0 else addr


def decode_string(result: str):
    """Decode an ABI-encoded string (e.g. ENS name) from an eth_call result."""
    if not result or len(result) <= 130:
        return None
    try:
        length = int(result[66:130], 16)
        if length == 0:
            return None
        data = result[130:130 + length * 2]
        name = bytes.fromhex(data).decode('utf-8').strip('\x00').strip()
        return name if name else None
    except Exception:
        return None


# -- JSON-RPC batch caller -----------------------------------------------------

def rpc_batch(calls):
    """Send a batch of JSON-RPC calls to Alchemy and return ordered results.

    *calls* is a list of (method, params) tuples.
    Returns a list of result values in the same order.
    """
    payload = [
        {"jsonrpc": "2.0", "id": i, "method": m, "params": p}
        for i, (m, p) in enumerate(calls)
    ]
    r = requests.post(config.ALCHEMY_URL, json=payload, timeout=30)
    r.raise_for_status()
    by_id = {item["id"]: item.get("result") for item in r.json()}
    return [by_id.get(i) for i in range(len(calls))]
