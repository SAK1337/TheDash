"""
TheDash - Centralized Configuration
====================================
All project settings are loaded from environment variables.
Copy .env.example to .env and fill in your values before running.
"""

import os
from pathlib import Path

# Load .env file if python-dotenv is available
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # .env loading is optional; user can set env vars directly

# -- Project Root ---------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent

# -- Blockchain / Contract ------------------------------------------------------
CONTRACT_ADDRESS = os.environ.get("CONTRACT_ADDRESS", "").lower()
COLLECTION_NAME  = os.environ.get("COLLECTION_NAME", "MyNFT")
TOKEN_SYMBOL     = os.environ.get("TOKEN_SYMBOL", "NFT")
CHAIN_ID         = int(os.environ.get("CHAIN_ID", "1"))  # 1 = Ethereum mainnet
TOTAL_SUPPLY     = int(os.environ.get("TOTAL_SUPPLY", "10000"))

# -- API Keys (no defaults - must be configured) --------------------------------
ETHERSCAN_API_KEY = os.environ.get("ETHERSCAN_API_KEY", "")
ALCHEMY_API_KEY   = os.environ.get("ALCHEMY_API_KEY", "")
OPENSEA_API_KEY   = os.environ.get("OPENSEA_API_KEY", "")

# -- Derived API URLs -----------------------------------------------------------
ALCHEMY_URL  = f"https://eth-mainnet.g.alchemy.com/v2/{ALCHEMY_API_KEY}"
OPENSEA_BASE = "https://api.opensea.io/api/v2"
COINGECKO_BASE = "https://api.coingecko.com/api/v3"

# -- Well-known Ethereum constants (same for all projects) ----------------------
WETH_CONTRACT      = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
ENS_REGISTRY       = "0x00000000000C2E074eC69A0dFb2997BA6C7d2e1e"
ERC20_TRANSFER_SIG = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

# -- PostgreSQL -----------------------------------------------------------------
POSTGRES_CONFIG = {
    "host":     os.environ.get("POSTGRES_HOST", "localhost"),
    "port":     os.environ.get("POSTGRES_PORT", "5432"),
    "database": os.environ.get("POSTGRES_DATABASE", "nft_analysis"),
    "user":     os.environ.get("POSTGRES_USER", "postgres"),
    "password": os.environ.get("POSTGRES_PASSWORD", ""),
}

# -- Output Paths ---------------------------------------------------------------
REPORT_BASE_DIR = Path(os.environ.get("REPORT_DIR", str(PROJECT_ROOT / "reports")))

# -- Collection-Specific Method Filters -----------------------------------------
# Comma-separated substrings to match against transaction method names.
# Customize these per project to identify sales, transfers, and mints.
SALE_METHOD_PATTERNS = [
    p for p in os.environ.get(
        "SALE_METHOD_PATTERNS", "fulfillAvailable,matchAdvanced"
    ).split(",") if p
]
TRANSFER_METHOD_PATTERNS = [
    p for p in os.environ.get(
        "TRANSFER_METHOD_PATTERNS", "transferFrom,safeTransfer"
    ).split(",") if p
]
MINT_METHOD = os.environ.get("MINT_METHOD", "")

# -- Analysis Tuning ------------------------------------------------------------
WASH_ROUNDTRIP_HOURS = int(os.environ.get("WASH_ROUNDTRIP_HOURS", "72"))
WASH_RAPID_MINUTES   = int(os.environ.get("WASH_RAPID_MINUTES", "60"))
WASH_RECIPROCAL_MIN  = int(os.environ.get("WASH_RECIPROCAL_MIN", "3"))
TOP_HOLDERS_COUNT    = int(os.environ.get("TOP_HOLDERS_COUNT", "20"))
