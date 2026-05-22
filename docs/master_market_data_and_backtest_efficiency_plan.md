# Master Market Data, Backtest, And Trading Efficiency Plan

## Objective

Build a low-cost, high-speed system for:

- Historical NIFTY option backtesting.
- Daily capture of NIFTY option data from FYERS.
- Fast parameter changes without invalidating the dataset.
- Reliable paper trading and controlled live trading.
- R2 backup plus Coolify local execution.
- DuckDB SQL querying over compact Parquet.
- PostgreSQL transactional state for the app and bot.

## Updated Decision: No Strategy-Ready Parquet

We will not maintain a separate `options_strategy` or strategy-ready Parquet dataset.

Reason:

- Strategy parameters can change.
- Strike distance, expiry choice, roll settings, stop-loss rules, entry window, and future strategies may need data that a reduced dataset removed.
- A reduced dataset can silently create wrong backtest results if the user changes parameters beyond the preselected strike/expiry window.

Instead, we will keep one complete curated dataset and make it fast through:

- Compact Parquet files.
- `trade_date` partitioning.
- DuckDB predicate pushdown.
- Contract-manifest based querying.
- Local Coolify disk cache.
- Shared data loader for both strategies.

Simple rule:

```text
Store complete clean data.
Query only the needed rows.
Do not throw away usable historical data.
```

## Final Architecture

```text
FYERS API
  -> daily downloader
  -> raw landing zone
  -> validation and cleaning
  -> complete curated Parquet
  -> Coolify local disk cache
  -> R2 archive backup

React UI
  -> Flask API
  -> DuckDB query layer
  -> backtest engine
  -> paper/live trading engine
  -> PostgreSQL state storage
```

## Storage Roles

### Coolify Local Disk

This is the active execution copy.

```text
/app/data/market_cache/
  catalog/
    market_data.duckdb
    cache_manifest.json

  spot/
    nifty_spot_1min.parquet

  options_full/
    trade_date=YYYY-MM-DD/
      option_type=CE/
        data.parquet
      option_type=PE/
        data.parquet

  quality_reports/
    YYYY-MM-DD.json
```

Purpose:

- Fast backtests.
- Fast DuckDB local reads.
- No remote network dependency during backtest execution.
- Persistent across container restarts.

### Cloudflare R2

This is the master archive and restore source.

```text
r2://nifty-market-data/
  raw/
    source=fyers/
      date=YYYY-MM-DD/

  curated/
    spot/
    options_full/

  manifests/
    cache_manifest.json

  reports/
    quality/
    backtests/
```

Purpose:

- Backup if the Coolify server is rebuilt.
- Long-term raw and curated archive.
- Restore local cache on a new server.
- Archive backtest reports.

### PostgreSQL

PostgreSQL stores app and trading records only.

Use PostgreSQL for:

- Users and settings.
- FYERS auth/session metadata.
- Strategy parameters.
- Backtest run records.
- Backtest summaries.
- Paper trades.
- Live order intents.
- Actual order IDs.
- Fills.
- Positions.
- Risk events.
- Bot audit logs.

Do not store full historical option candles in PostgreSQL.

Why:

- Full option-chain minute data expands heavily in PostgreSQL row storage.
- Indexes and WAL make it much larger than Parquet.
- Our local PostgreSQL import already failed around 53.5 million rows because disk filled up.
- DuckDB plus Parquet is better for this analytics workload.

## Data Format

## Raw Dataset

Raw FYERS responses are stored before cleaning.

```text
raw/
  source=fyers/
    date=YYYY-MM-DD/
      symbol=NSE_NIFTY.../
        response.jsonl
```

Purpose:

- Reprocessing if cleaner logic changes.
- Debugging missing/bad candles.
- Auditability.

Retention:

- Keep in R2.
- Keep only recent raw files locally if disk is limited.

## Curated Full Dataset

This is the only historical option dataset used for backtesting.

Recommended partitioning:

```text
options_full/
  trade_date=YYYY-MM-DD/
    option_type=CE/
      data.parquet
    option_type=PE/
      data.parquet
```

Columns:

```text
timestamp_ist
trade_date
expiry_date
option_type
strike
open
high
low
close
volume
oi
contract_symbol
source
ingested_at
quality_flags
```

Why partition by `trade_date`:

- Our strategies run day by day.
- UI backtests select date ranges.
- DuckDB can prune unrelated dates.
- Daily FYERS ingestion naturally produces one trade date at a time.

Why also partition by `option_type`:

- Strategies often need only CE or PE for a side.
- It reduces unnecessary scanning.
- It keeps daily file sizes manageable.

## File Compaction Rules

Current issue:

```text
~1.77 GB options data
~14,686 Parquet files
```

Target:

```text
~1 file per trade_date + option_type
```

For two years, this is roughly:

```text
~500 trading days x 2 option types = ~1000 files
```

Recommended Parquet settings:

```text
compression = zstd
row_group_size = 100_000 to 250_000 rows
sort = timestamp_ist, expiry_date, option_type, strike
```

Why:

- Fewer files reduce R2 requests and local file listing overhead.
- Zstd keeps files small without hurting read speed too much.
- Row groups help DuckDB skip irrelevant data.
- Sorting improves locality for time/strike filters.

## Daily Data Ingestion Flow

### Step 1: Discover Required Symbols

Before or after market:

1. Get NIFTY spot reference.
2. Determine active weekly/monthly expiries.
3. Build a capture strike range.

Initial capture range:

```text
NIFTY ATM +/- 1500 points
strike step = 50
CE + PE
```

This range is for data capture only, not strategy filtering. We can widen it later if needed.

### Step 2: Download From FYERS

For each symbol:

- Pull historical/intraday 1-minute candles.
- Capture OHLCV and OI where available.
- Save raw responses locally first.

Local raw path:

```text
/app/data/market_landing/raw/date=YYYY-MM-DD/
```

### Step 3: Validate

Checks:

- Required columns exist.
- Timestamp is valid.
- Timestamp is converted to IST.
- Candle is inside market hours.
- No duplicate `(timestamp_ist, expiry_date, option_type, strike)`.
- OHLC values are positive.
- `high >= low`.
- `high >= open/close`.
- `low <= open/close`.
- Missing minutes are reported.
- Extreme spikes are flagged.

Validation output:

```text
/app/data/market_cache/quality_reports/YYYY-MM-DD.json
```

### Step 4: Normalize

Canonical schema:

```text
timestamp_ist: timezone-aware IST
trade_date: date
expiry_date: date
option_type: CE/PE
strike: integer
open/high/low/close: float
volume/oi: integer
contract_symbol: string
source: fyers
ingested_at: timestamp
quality_flags: string/list
```

### Step 5: Write Curated Full Parquet

Write atomically:

```text
write temporary file
validate temporary file
rename into final location
```

Final paths:

```text
/app/data/market_cache/options_full/trade_date=YYYY-MM-DD/option_type=CE/data.parquet
/app/data/market_cache/options_full/trade_date=YYYY-MM-DD/option_type=PE/data.parquet
```

### Step 6: Update Manifest

Manifest stores:

```json
{
  "dataset_version": "v1",
  "updated_at": "2026-05-21T18:30:00+05:30",
  "trade_dates": {
    "2026-05-21": {
      "status": "complete",
      "full_files": 2,
      "rows_full": 1234567,
      "warnings": 0,
      "sha256": {
        "options_full_ce": "...",
        "options_full_pe": "..."
      }
    }
  }
}
```

### Step 7: Upload To R2

Upload:

- Raw FYERS responses.
- Curated full Parquet files.
- Quality reports.
- Manifest.

Do not upload a separate strategy-ready dataset.

## R2 Sync Strategy

### Upload

After daily processing:

```text
local raw -> R2 raw
local curated -> R2 curated
local reports -> R2 reports
local manifest -> R2 manifests
```

### Download/Rehydrate

On new server or missing local dates:

1. Read R2 manifest.
2. Compare with local manifest.
3. Download only missing/changed trade dates.
4. Verify hashes.
5. Rebuild DuckDB catalog/views.

Avoid direct large backtests against R2. Use R2 as backup, not the normal execution layer.

## DuckDB Query Layer

DuckDB queries local Parquet.

Views:

```sql
CREATE VIEW market.spot_1m AS
SELECT *
FROM read_parquet('/app/data/market_cache/spot/*.parquet');

CREATE VIEW market.options_full AS
SELECT *
FROM read_parquet('/app/data/market_cache/options_full/**/*.parquet', hive_partitioning=true);
```

Default backtests query:

```text
market.options_full
```

Efficiency comes from filters:

```sql
WHERE trade_date BETWEEN DATE '2025-01-01' AND DATE '2025-01-31'
  AND option_type = 'CE'
  AND expiry_date = DATE '2025-01-02'
  AND strike IN (23000, 23050, 23100)
```

## Backtest Engine Optimization

## Current Inefficiency

Current strategy scripts load large option-chain frames first and then pick a few strikes.

Current pattern:

```text
load large chain segment
calculate signal
pick strike
simulate trade
```

Problem:

```text
We read many contracts that are never traded.
```

## Target Pattern

New pattern:

```text
load spot data
calculate signals
build required contract manifest
query only those contracts from DuckDB
simulate trades
save results
```

This keeps complete historical data while still making reads small.

## Contract Manifest Design

A contract manifest is a temporary table/list of the contracts the strategy may need.

Columns:

```text
strategy
trade_date
expiry_date
option_type
strike
from_time
to_time
reason
```

Example:

```text
credit_spread | 2025-01-02 | 2025-01-02 | PE | 23000 | 09:45 | 15:15 | short_leg
credit_spread | 2025-01-02 | 2025-01-02 | PE | 22800 | 09:45 | 15:15 | long_leg
zlema_buy     | 2025-01-02 | 2025-01-02 | CE | 23150 | 10:05 | 15:15 | long_entry
```

For rolling credit spreads:

```text
include base short/long strikes
include possible roll strikes based on max_rolls and roll_distance_strikes
```

For parameter sweeps:

```text
build one superset manifest for all candidate parameters
query once
run multiple simulations from cached result
```

## Shared Backtest Data Loader

Create:

```text
scripts/backtest_data_loader.py
```

Responsibilities:

- Load spot data.
- Build DuckDB connection.
- Resolve expiry calendar.
- Build contract manifests.
- Query option candles from `market.options_full`.
- Return compact Pandas frames.
- Cache repeated query results within one backtest run.

Update strategies:

```text
scripts/backtest_intraday_credit_spread.py
scripts/backtest_zlema_option_buy.py
```

They should stop scanning Parquet directories directly.

## Trading System Architecture

Trading must be separated from backtesting. Backtesting reads historical Parquet. Trading uses live FYERS services and must obey regulatory/order constraints.

## FYERS Services We Use

### Authentication

Use FYERS API login flow with daily 2FA.

Operational requirements from the 2026 retail algo framework:

- Daily 2FA login is required.
- Continuous refresh-token based unattended sessions are not enough.
- Order placement requires an order-enabled app.
- Order placement app must be mapped to whitelisted static IP.

### Data WebSocket

Use FYERS Data WebSocket for live prices.

Modes:

- Lite mode for LTP-only updates.
- Symbol update mode for OHLCV-style updates.

Use cases:

- LTP for fast stop-loss and target monitoring.
- OHLCV/symbol updates for live dashboard and candle building.
- Dynamic subscribe/unsubscribe for active symbols only.

### Order WebSocket

Use FYERS Order WebSocket for real-time trading state.

Use cases:

- Order confirmation.
- Order modification status.
- Cancellation status.
- Trade/fill updates.
- Position updates.
- Alerts.

Important:

```text
Market data websocket and order websocket are separate connections.
```

### REST Order APIs

Use REST APIs for actual order actions:

- Place single order.
- Place multi-order if needed.
- Modify order.
- Cancel order.
- Exit order/position where applicable.
- Fetch orderbook as fallback.
- Fetch positions as reconciliation fallback.

## Order Type Policy

Because of 2026 changes:

- Avoid plain market-order assumptions.
- Market orders may be converted to MPP orders by FYERS.
- `offlineOrder` must be false for algo execution.
- Enforce order rate limits in our app.
- Respect static IP requirement.

Recommended live execution policy:

```text
Entry:
  Use limit order with controlled price band.
  Price from best available LTP/bid/ask/depth where available.

Stop-loss:
  Prefer broker-side SL/SL-L order if supported for the instrument/order flow.
  Also monitor with app-side websocket as safety.

Target:
  Use limit exit order or app-side target trigger.

Emergency exit:
  Use aggressive limit/MPP-compatible order.
  Never assume true unlimited market execution.
```

Order type mapping to validate during implementation:

```text
Limit order: normal controlled entry/exit.
Market/MPP: emergency only, with awareness of protection behavior.
SL/SL-L: stop-loss protection where supported.
Modify/cancel: used for chasing or repricing unfilled orders.
```

## Live Trading Flow

1. User completes daily FYERS login.
2. Backend verifies access token and app readiness.
3. Bot loads strategy parameters from PostgreSQL.
4. Bot subscribes to spot/index and candidate option symbols via Data WebSocket.
5. Bot builds live candles/signals.
6. Signal engine emits an intent, not an order.
7. Risk engine validates the intent.
8. Execution engine places controlled order through FYERS REST API.
9. Order WebSocket confirms order state and fills.
10. Position manager updates actual position.
11. Stop-loss/target monitor watches live LTP and order state.
12. Exits are placed/modified/cancelled according to strategy and risk rules.
13. PostgreSQL stores every intent, order request, broker response, fill, position update, and risk event.

## Live Trading Safety Layers

### Pre-Trade Risk Checks

Before placing an order:

- Trading mode must be `paper` or explicitly unlocked `live`.
- FYERS token must be valid.
- Static IP/app readiness must be confirmed.
- Symbol must be tradable.
- Quantity must match lot size.
- Max daily loss not breached.
- Max trades per day not breached.
- Max open positions not breached.
- Required websocket data must be fresh.
- Spread/slippage must be within allowed range.
- Order rate limiter must allow the request.

### Post-Order Checks

After placing an order:

- Confirm order received.
- Confirm order status via Order WebSocket.
- Confirm fill price and quantity.
- Reconcile positions.
- If partial fill, decide continue/cancel/modify.
- If rejected, record reason and block unsafe retries.

### Stop-Loss Monitoring

Use both:

```text
Broker-side protective order where possible.
App-side websocket monitor as backup.
```

Why both:

- Broker-side protection survives app delay better.
- App-side monitor gives strategy flexibility and UI visibility.
- Reconciliation catches mismatches.

## Paper Trading Flow

Paper trading should use the same signal, risk, and execution interfaces, but route orders to a simulator.

```text
Signal engine
  -> risk engine
  -> paper execution adapter
  -> simulated fills
  -> paper positions
  -> PostgreSQL records
```

Paper fill model should support:

- LTP fill.
- Bid/ask adjusted fill if depth is available.
- Slippage model.
- Partial fill simulation later.
- Rejection simulation later.

This lets us test the real bot flow without placing live orders.

## Trading Database Tables

Recommended tables:

```text
strategy_configs
bot_sessions
trade_intents
order_requests
order_events
fills
positions
risk_events
paper_positions
paper_fills
audit_logs
```

Key principle:

```text
Every decision and broker response must be reconstructable later.
```

## Backtest Vs Trading Data

Backtest uses:

```text
Curated Parquet + DuckDB
```

Live trading uses:

```text
FYERS Data WebSocket + FYERS Order WebSocket + FYERS REST Order APIs
```

Post-market storage uses:

```text
FYERS historical/downloaded candles -> raw -> curated Parquet -> R2 backup
```

## Implementation Phases

### Phase 1: Local Dataset Compaction

Build:

```text
scripts/compact_market_data.py
```

Inputs:

```text
data/processed/nifty_options_parquet
data/processed/nifty_spot_1min.parquet
```

Outputs:

```text
data/market_cache/options_full
data/market_cache/spot
data/market_cache/catalog/cache_manifest.json
data/market_cache/quality_reports
```

Acceptance:

- File count reduced significantly.
- Row counts match source.
- Duplicates removed.
- Quality report generated.
- DuckDB stats work.

### Phase 2: DuckDB Loader Refactor

Build:

```text
scripts/backtest_data_loader.py
```

Acceptance:

- Strategies query DuckDB through shared loader.
- Strategies no longer scan full expiry directories directly.
- Contract manifest is used for targeted option loading.
- Backtest API response schema remains stable.

### Phase 3: R2 Sync

Build:

```text
scripts/r2_market_sync.py
```

Commands:

```text
upload
download
sync
verify
```

Acceptance:

- Upload raw and curated data to R2.
- Rehydrate empty local cache from R2.
- Manifest prevents duplicate downloads.
- Hash verification catches corruption.

### Phase 4: Daily FYERS Data Capture

Build:

```text
scripts/download_daily_fyers_options.py
scripts/process_daily_market_data.py
```

Acceptance:

- Downloads selected NIFTY strikes.
- Writes raw landing data.
- Validates and cleans candles.
- Updates curated full dataset.
- Uploads to R2.
- Updates manifest.

### Phase 5: Trading Engine

Build:

```text
backend/trading/
  auth.py
  data_ws.py
  order_ws.py
  risk.py
  execution.py
  paper.py
  live.py
  reconciliation.py
```

Acceptance:

- Paper trading uses same signal/risk/execution interfaces.
- Live mode is locked behind explicit configuration.
- Data WebSocket drives live prices.
- Order WebSocket drives order/fill state.
- REST APIs place/modify/cancel orders.
- PostgreSQL records all trading events.

### Phase 6: UI And Operations

Add UI pages/actions:

- Data cache status.
- Available date range.
- Missing dates.
- Last FYERS data download.
- Last R2 sync.
- Data quality warnings.
- Run full backtest.
- Paper trading start/stop.
- Live trading readiness checklist.
- Open positions.
- Order/fill timeline.
- WebSocket health.
- Risk status.

## Operational Rules

### Daily After Market Close

1. Download FYERS option data.
2. Save raw data.
3. Validate and clean data.
4. Write compact curated Parquet.
5. Upload to R2.
6. Update manifest.
7. Run data quality check.

### Every Trading Morning

1. Complete FYERS daily 2FA login.
2. Verify token.
3. Verify static IP/order app readiness.
4. Verify websocket connectivity.
5. Verify strategy config.
6. Start paper/live bot only after readiness checks pass.

### During Market

1. Data WebSocket updates prices.
2. Signal engine evaluates strategy.
3. Risk engine validates intent.
4. Execution adapter places orders.
5. Order WebSocket tracks status/fills.
6. Position manager reconciles state.
7. Risk monitor enforces max loss/stop conditions.

### Monthly

1. Run full baseline backtest.
2. Store summary in PostgreSQL.
3. Archive detailed results to R2.
4. Review strategy drift and data quality.

## Key Engineering Decisions

1. Use local disk for active backtesting.
2. Use R2 for backup and rehydration.
3. Use one complete curated Parquet dataset.
4. Do not create a reduced strategy-ready dataset.
5. Use DuckDB for SQL over Parquet.
6. Use PostgreSQL only for transactional state.
7. Compact small Parquet files.
8. Partition by `trade_date` and `option_type`.
9. Build contract manifests before loading option data.
10. Share loaded data between strategies.
11. Use Data WebSocket for live prices.
12. Use Order WebSocket for order/fill state.
13. Use REST APIs for order placement/modification/cancellation.
14. Prefer controlled limit orders for entries/exits.
15. Treat market/MPP behavior carefully under 2026 rules.
16. Record every trading decision and broker response.

## Success Criteria

The implementation is successful when:

- Full two-year backtests run from local Coolify cache.
- Backtests do not scan R2 directly.
- Strategy parameter changes do not require rebuilding a reduced dataset.
- Daily FYERS data is captured, cleaned, compacted, and archived.
- R2 can restore local cache on a fresh server.
- DuckDB queries only the needed dates/contracts.
- Paper trading uses the same flow as live trading except execution adapter.
- Live trading has explicit readiness, risk checks, order tracking, and reconciliation.
- Historical market data does not bloat PostgreSQL.
