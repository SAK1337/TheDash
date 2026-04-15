# TheDash - Pipeline Agents

This document describes the data pipeline agents (modules) in TheDash, their responsibilities, dependencies, and execution order.

## Pipeline Overview

TheDash operates as a multi-stage data pipeline where each agent handles a specific phase of data collection, enrichment, analysis, or reporting.

```
[Etherscan API] --> [Transaction Fetcher] --> [PostgreSQL]
                                                  |
                    +-----------------------------+-----------------------------+
                    |                             |                             |
              [Price Fetcher]            [ENS Resolver]             [OpenSea Resolver]
                    |                             |                             |
                    +-----------------------------+-----------------------------+
                                                  |
                    +-----------------------------+-----------------------------+
                    |                             |                             |
           [Wash Trading Detector]     [Top Holders Analyzer]     [Funding Source Checker]
                    |                             |                             |
                    +-----------------------------+-----------------------------+
                                                  |
                                        [Report Generator]
                                                  |
                                        [HTML Dashboard]
```

## Ingest Agents

### 1. Transaction Fetcher (`ingest/refresh_transactions.py`)

**Role:** Primary data collection agent. Fetches NFT transaction events from Etherscan and orchestrates the enrichment pipeline.

**Data Sources:**
- Etherscan V2 API (`tokennfttx` endpoint)

**Output:**
- `transactions` table in PostgreSQL

**Behavior:**
- Incremental: only fetches blocks newer than the latest in the database
- Paginates through Etherscan results (100 per page, up to 200 pages)
- After fetching new transactions, automatically triggers:
  1. Price extraction for new sales
  2. ENS resolution for new addresses
  3. OpenSea profile resolution for new addresses

**Rate Limits:**
- 0.25s between Etherscan pages
- 0.15s between Alchemy RPC batches
- 0.2s between ENS resolution batches
- 0.6s between OpenSea API calls

**Run:** `python -m ingest.refresh_transactions`

---

### 2. ENS Name Resolver (`ingest/fetch_ens_names.py`)

**Role:** Resolves Ethereum Name Service (ENS) reverse records for all addresses in the database.

**Data Sources:**
- Alchemy JSON-RPC (eth_call to ENS Registry)

**Algorithm:**
1. Find all unique addresses in `transactions` and `sales_prices` not yet in `ens_cache`
2. For each batch of 50 addresses:
   - Compute ENS reverse node: `namehash(address_without_0x.addr.reverse)`
   - Call `resolver(bytes32)` on ENS Registry to find resolver contract
   - Call `name(bytes32)` on resolver to get the ENS name
3. Cache results in `ens_cache` table

**Crypto Dependencies:** Uses `pycryptodome` for Keccak-256 hashing (required for ENS namehash).

**Run:** `python -m ingest.fetch_ens_names`

---

### 3. OpenSea Profile Resolver (`ingest/fetch_opensea_profiles.py`)

**Role:** Fetches OpenSea usernames for all addresses in the database.

**Data Sources:**
- OpenSea API v2 (`/accounts/{address}` endpoint)

**Behavior:**
- Resolves one address at a time (no batch API available)
- 0.6s delay between requests (~1.6 req/s, well under free tier limits)
- Handles rate limiting (429) with 5s backoff + retry
- Caches all results (including "no username found") to avoid re-fetching

**Run:** `python -m ingest.fetch_opensea_profiles`

---

### 4. Price Fetcher (`ingest/fetch_prices.py`)

**Role:** Extracts sale prices from marketplace transactions by parsing on-chain transaction data and WETH transfer logs.

**Data Sources:**
- Alchemy JSON-RPC (`eth_getTransactionByHash`, `eth_getTransactionReceipt`)
- CoinGecko API (ETH/USD daily rates for USD conversion)

**Algorithm:**
1. Find all marketplace sale transactions (matching `SALE_METHOD_PATTERNS`) not yet in `sales_prices`
2. For each batch of 20:
   - Fetch full transaction data to get ETH value
   - For zero-value transactions, fetch receipt to parse WETH transfer logs
   - Determine price: native ETH value or WETH transfer amount
3. Fetch ETH/USD daily rates from CoinGecko
4. Backfill USD prices by joining with `eth_usd_daily`

**Output Tables:**
- `sales_prices` - Individual sale records with ETH and USD prices
- `eth_usd_daily` - Historical ETH/USD exchange rates

**Run:** `python -m ingest.fetch_prices`

---

## Analysis Agents

### 5. Historical Analyzer (`analysis/historical_analysis.py`)

**Role:** Standalone full-history analysis that fetches all transactions from Etherscan and produces JSON + Markdown reports.

**Note:** This is a self-contained alternative to the ingest pipeline. Use it for one-time analysis without setting up PostgreSQL.

**Output:**
- `output/all_transactions.json` - Raw transaction data
- `output/analysis_summary.json` - Analysis results

**Analyses Performed:**
- Time-based patterns (daily activity, duration)
- Participant analysis (top senders, receivers, unique counts)
- Method distribution
- Gas price statistics
- Supply coverage

**Run:** `python -m analysis.historical_analysis`

---

### 6. Wash Trading Detector (`analysis/detect_wash_trading.py`)

**Role:** Forensic analysis tool that scans for wash trading signatures in the transaction dataset.

**Detection Methods:**
1. **Counterparty Drilldown** - Deep analysis of a specific address's trading partners (optional, requires CLI argument)
2. **Round-Trip Detection** - A sends token to B, B returns it to A within N hours
3. **Reciprocal Pair Detection** - Two addresses trading back and forth at high volume
4. **Rapid Reversals** - Same token returned between same pair within K minutes
5. **Priced Wash Check** - Round-trips that went through the marketplace with actual ETH prices

**Tunable Parameters (via config):**
- `WASH_ROUNDTRIP_HOURS` (default: 72) - Window for round-trip detection
- `WASH_RAPID_MINUTES` (default: 60) - Window for rapid reversal detection
- `WASH_RECIPROCAL_MIN` (default: 3) - Minimum txns per direction for reciprocal pairs

**Run:** `python -m analysis.detect_wash_trading [optional_wallet_address]`

---

### 7. Top Holders Analyzer (`analysis/analyze_top_holders.py`)

**Role:** Cross-references the top N current holders against their recent (7-day) trading activity.

**Analysis Output:**
- Per-holder: current holdings, inflows, outflows, mints, buy/sell counts and ETH volumes
- Aggregate: active ratio, net buyer/seller counts, market share of top holders

**Requires:** Populated `transactions`, `sales_prices`, `ens_cache`, and `opensea_profiles` tables.

**Run:** `python -m analysis.analyze_top_holders`

---

### 8. Funding Source Checker (`analysis/check_funding_source.py`)

**Role:** Forensic tool that traces the first ETH funding source for given wallet addresses to determine if they share a common operator.

**Algorithm:**
1. For each wallet, fetch earliest external and internal ETH transfers from Etherscan
2. Pick whichever came first
3. Cross-reference funding source against known CEX/mixer hot wallets
4. Compare across wallets to determine if same operator

**Built-in Labels:** Includes addresses for Binance (14-21), Coinbase (1-10), Tornado Cash routers, HitBTC, and Bybit.

**Run:** `python -m analysis.check_funding_source label1:0xAddress1 label2:0xAddress2`

---

## Report Agent

### 9. Dashboard Generator (`report/generate_report.py`)

**Role:** Generates a fully self-contained HTML dashboard with interactive Chart.js visualizations.

**Report Sections:**
1. Price and volume charts (daily avg, floor, volume in ETH and USD)
2. Collection trading overview with key statistics
3. Transaction volume and gas price trends
4. Method breakdown (pie chart)
5. Top 20 holders table
6. Unique holders over time chart
7. Top 10 sellers and buyers (all-time, by count and by ETH volume)
8. Last 7 days trend analysis with daily breakdown
9. Hourly activity heatmap
10. Wash trading integrity checks with detailed tables
11. Marketplace breakdown (if multiple sources)

**Self-Contained:** The HTML file inlines Chart.js (~200KB) so it works offline with no external dependencies.

**Output:** `reports/YYYY-MM-DD/YYYY-MM-DD.html`

**Run:** `python -m report.generate_report`

---

## Utility Agents

### 10. Connection Tester (`tools/test_connection.py`)

**Role:** Verifies PostgreSQL connectivity, lists databases and tables, shows row counts.

**Run:** `python -m tools.test_connection`

### 11. SQLite Migrator (`tools/migrate_to_postgres.py`)

**Role:** One-time migration tool to move transaction data from a SQLite database to PostgreSQL.

**Run:** `python -m tools.migrate_to_postgres path/to/database.db`

### 12. PostgreSQL Starter (`tools/start_postgres.py`)

**Role:** Attempts to start the PostgreSQL service on Windows by checking common service names.

**Run:** `python -m tools.start_postgres`

---

## Execution Patterns

### First-Time Setup
```bash
python -m tools.start_postgres      # Start DB
python -m tools.test_connection     # Verify
python -m ingest.refresh_transactions  # Fetch everything
python -m report.generate_report    # Generate dashboard
```

### Daily Update
```bash
python -m ingest.refresh_transactions  # Incremental fetch
python -m report.generate_report       # Regenerate dashboard
```

### Investigation
```bash
python -m analysis.detect_wash_trading 0xSuspiciousAddress
python -m analysis.check_funding_source wallet1:0xAddr1 wallet2:0xAddr2
python -m analysis.analyze_top_holders
```
