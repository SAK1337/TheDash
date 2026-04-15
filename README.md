# TheDash

**A generic, configurable blockchain analytics dashboard for NFT collections.**

TheDash fetches on-chain transaction data, enriches it with ENS names and OpenSea profiles, runs market analyses, and generates interactive HTML dashboard reports -- all customizable for any Ethereum NFT project.

## Architecture

```
TheDash/
|
|-- config.py                 # All settings loaded from .env
|-- .env.example              # Template -- copy to .env
|
|-- core/                     # Shared utilities
|   |-- db.py                 # PostgreSQL connection, schema, helpers
|   |-- rpc.py                # Alchemy JSON-RPC batch + ENS crypto
|
|-- ingest/                   # Data collection pipeline
|   |-- refresh_transactions.py   # Fetch new txns from Etherscan
|   |-- fetch_ens_names.py        # Resolve ENS reverse names
|   |-- fetch_opensea_profiles.py # Fetch OpenSea usernames
|   |-- fetch_prices.py           # Extract sale prices via Alchemy
|
|-- analysis/                 # Analysis modules
|   |-- historical_analysis.py    # Full historical analysis + report
|   |-- detect_wash_trading.py    # Wash trading detection (5 checks)
|   |-- analyze_top_holders.py    # Top N holder behavior analysis
|   |-- check_funding_source.py   # Wallet funding source forensics
|
|-- report/                   # Dashboard generation
|   |-- generate_report.py        # Self-contained HTML dashboard
|
|-- tools/                    # Utilities
|   |-- test_connection.py        # Test PostgreSQL connectivity
|   |-- migrate_to_postgres.py    # Migrate data from SQLite
|   |-- start_postgres.py         # Start PostgreSQL service (Windows)
|
|-- assets/
|   |-- chartjs_inline.js         # Chart.js (inlined in reports)
```

## Data Flow

```
Etherscan API  --->  PostgreSQL  --->  Analysis Modules  --->  HTML Dashboard
                         |
                    Enrichment:
                    - ENS names (Alchemy RPC)
                    - OpenSea profiles (OpenSea API)
                    - Sale prices (Alchemy receipts)
                    - ETH/USD rates (CoinGecko)
```

## Quick Start

### 1. Prerequisites

- **Python 3.10+**
- **PostgreSQL** (running on localhost:5432)
- **API Keys:** Etherscan, Alchemy, OpenSea (free tiers work fine)

### 2. Clone and Configure

```bash
git clone <your-repo-url> TheDash
cd TheDash

# Install Python dependencies
pip install -r requirements.txt

# Install Node.js dependencies (optional, for ethers.js)
npm install

# Create your configuration
cp .env.example .env
```

### 3. Edit `.env` with Your Collection's Details

```env
# The contract address of YOUR NFT collection
CONTRACT_ADDRESS=0x_your_contract_address_here
COLLECTION_NAME=MyCollection
TOKEN_SYMBOL=MYNFT
TOTAL_SUPPLY=10000

# Your API keys
ETHERSCAN_API_KEY=your_key_here
ALCHEMY_API_KEY=your_key_here
OPENSEA_API_KEY=your_key_here

# Your PostgreSQL password
POSTGRES_PASSWORD=your_password_here
```

### 4. Set Up Database

```bash
# Start PostgreSQL (Windows)
python -m tools.start_postgres

# Test connection
python -m tools.test_connection
```

### 5. Fetch Data and Generate Report

```bash
# Fetch all transactions + enrich + price
python -m ingest.refresh_transactions

# Generate interactive HTML dashboard
python -m report.generate_report
```

The report will be saved to `./reports/YYYY-MM-DD/YYYY-MM-DD.html`.

## Customization Guide

### Setting Up for Your NFT Collection

The key settings in `.env` that make TheDash work for any collection:

| Setting | Purpose | How to Find It |
|---------|---------|----------------|
| `CONTRACT_ADDRESS` | The NFT contract to analyze | Etherscan / OpenSea collection page |
| `COLLECTION_NAME` | Display name in reports | Your collection's name |
| `TOKEN_SYMBOL` | Token symbol in reports | Your collection's symbol |
| `TOTAL_SUPPLY` | Total tokens minted | Contract or marketplace page |
| `MINT_METHOD` | Mint function signature | Check early txns on Etherscan |
| `SALE_METHOD_PATTERNS` | Marketplace sale methods | Usually `fulfillAvailable,matchAdvanced` for Seaport |

### Finding Your Mint Method

1. Go to your contract on Etherscan
2. Look at the earliest transactions
3. Find the method name used for minting (e.g., `mint()`, `publicMint()`, etc.)
4. Set `MINT_METHOD=mint()` in your `.env`

### Analysis Tuning

| Setting | Default | Purpose |
|---------|---------|---------|
| `WASH_ROUNDTRIP_HOURS` | 72 | Round-trip detection window |
| `WASH_RAPID_MINUTES` | 60 | Rapid reversal detection window |
| `TOP_HOLDERS_COUNT` | 20 | Number of top holders to analyze |

## Module Reference

### Ingest Pipeline

```bash
# Full refresh: fetch txns + price sales + resolve ENS + resolve OpenSea
python -m ingest.refresh_transactions

# Individual modules (run separately if needed)
python -m ingest.fetch_ens_names
python -m ingest.fetch_opensea_profiles
python -m ingest.fetch_prices
```

### Analysis

```bash
# Historical analysis (standalone, fetches from Etherscan)
python -m analysis.historical_analysis

# Top holders behavior (last 7 days)
python -m analysis.analyze_top_holders

# Wash trading detection (optional: specify wallet to drill down)
python -m analysis.detect_wash_trading
python -m analysis.detect_wash_trading 0xSuspiciousWalletAddress

# Funding source forensics
python -m analysis.check_funding_source wallet1:0xAddress1 wallet2:0xAddress2
```

### Reports

```bash
# Generate interactive HTML dashboard
python -m report.generate_report
```

### Tools

```bash
# Test database connection
python -m tools.test_connection

# Migrate from SQLite to PostgreSQL
python -m tools.migrate_to_postgres path/to/database.db

# Start PostgreSQL service (Windows)
python -m tools.start_postgres
```

## Database Schema

TheDash uses PostgreSQL with the following tables:

| Table | Purpose |
|-------|---------|
| `transactions` | All NFT transfer events from Etherscan |
| `sales_prices` | Extracted sale prices from Seaport transactions |
| `ens_cache` | Cached ENS reverse name lookups |
| `opensea_profiles` | Cached OpenSea username lookups |
| `eth_usd_daily` | Daily ETH/USD exchange rates from CoinGecko |

All tables are created automatically when you first run `refresh_transactions.py`.

## HTML Dashboard Features

The generated HTML report is **fully self-contained** (no external dependencies) and includes:

- Price and volume charts (daily averages, floor prices, volume)
- Transaction volume trends with gas price overlay
- Method breakdown (sales vs. transfers vs. mints)
- Top 20 holders with token counts
- Unique holders over time
- Top buyers and sellers (all-time and last 7 days)
- Hourly activity heatmap
- Wash trading integrity checks
- Marketplace breakdown

## API Dependencies

| API | Purpose | Free Tier |
|-----|---------|-----------|
| [Etherscan](https://etherscan.io/apis) | Transaction history | 5 calls/sec |
| [Alchemy](https://www.alchemy.com/) | RPC calls, ENS resolution | 300M compute units/mo |
| [OpenSea](https://docs.opensea.io/) | Profile usernames | Rate limited |
| [CoinGecko](https://www.coingecko.com/en/api) | ETH/USD rates | No key needed |

## Security

- **No secrets in the repository.** All API keys and passwords are loaded from `.env`.
- `.env` is in `.gitignore` and will never be committed.
- Database files (`*.db`) and generated reports are also gitignored.

## License

MIT License. See [LICENSE](LICENSE) for details.
