# TheDash - Development Guide

## Project Overview

TheDash is a generic, configurable NFT transaction analysis and dashboard system. It fetches on-chain data from Etherscan, enriches it with identity resolution (ENS, OpenSea), extracts sale prices, and generates self-contained HTML dashboard reports.

## Architecture

The project follows a pipeline architecture with four distinct stages:

1. **Ingest** (`ingest/`) - Data collection from external APIs into PostgreSQL
2. **Analysis** (`analysis/`) - Forensic and statistical analysis of stored data
3. **Report** (`report/`) - HTML dashboard generation from analyzed data
4. **Tools** (`tools/`) - Database utilities (migration, testing, service management)

Shared code lives in `core/`:
- `core/db.py` - All PostgreSQL connection logic, schema definitions, SQL helpers
- `core/rpc.py` - Alchemy JSON-RPC batch caller, ENS crypto utilities (keccak, namehash)

## Configuration Pattern

**All configuration flows through `config.py`**, which reads from environment variables (via `.env`). No file should define its own API keys, database credentials, or collection-specific values.

When adding new configurable values:
1. Add the `os.environ.get()` call in `config.py`
2. Add the placeholder in `.env.example` with a comment
3. Import from `config` in your module

## Key Conventions

- Every module in `ingest/`, `analysis/`, `report/`, and `tools/` includes `sys.path.insert(0, ...)` so it can be run both as `python -m module.name` and directly
- Database connections use `core.db.get_connection()`, never `psycopg2.connect()` directly
- SQL method filters are built with `core.db.build_method_filter()` from config patterns
- Address labels follow priority: ENS name -> OpenSea username -> shortened address
- All modules are runnable standalone via `python -m <package>.<module>`

## Common Commands

```bash
# Full data refresh
python -m ingest.refresh_transactions

# Generate report
python -m report.generate_report

# Run analysis
python -m analysis.detect_wash_trading [optional_address]
python -m analysis.analyze_top_holders
python -m analysis.check_funding_source label1:0xAddr1 label2:0xAddr2

# Test/maintain
python -m tools.test_connection
python -m tools.start_postgres
```

## Dependencies

- Python: psycopg2-binary, requests, pycryptodome, python-dotenv
- Node.js: ethers (optional, for direct blockchain interaction)
- External: PostgreSQL 14+

## Security Rules

- NEVER hardcode API keys, passwords, or secrets in source files
- All secrets must go through config.py -> .env -> environment variables
- Standard Ethereum constants (WETH address, ENS Registry) are OK to hardcode
- Known CEX wallet addresses in check_funding_source.py are public infrastructure data
