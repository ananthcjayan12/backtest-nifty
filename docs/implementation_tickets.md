# Implementation Tickets

This backlog converts the market-data, backtest, and trading architecture into executable tickets.

Recommended execution order:

```text
Phase 0: Foundations
Phase 1: Data compaction and DuckDB cache
Phase 2: Backtest loader refactor
Phase 3: R2 sync
Phase 4: Daily FYERS ingestion
Phase 5: Paper trading engine
Phase 6: Live trading readiness
Phase 7: UI operations and observability
```

## Phase 0: Foundations

### TICKET-0001: Finalize Runtime Environment Variables

Priority: Critical

Goal:

Define the environment variables used by local Docker, Coolify, DuckDB, R2, FYERS, and trading runtime.

Files:

- `.env.example`
- `docker-compose.yml`
- `docker-compose.override.yml`
- `docs/coolify_deployment_instructions.md`

Implementation Steps:

1. Add market cache paths:
   ```text
   MARKET_CACHE_DIR=/app/data/market_cache
   DUCKDB_DATABASE=/app/data/market_cache/catalog/market_data.duckdb
   DUCKDB_SPOT_FILE=/app/data/market_cache/spot/nifty_spot_1min.parquet
   DUCKDB_OPTIONS_DIR=/app/data/market_cache/options_full
   BACKTEST_DATA_SOURCE=duckdb
   ```
2. Add R2 variables:
   ```text
   R2_ACCOUNT_ID=
   R2_ACCESS_KEY_ID=
   R2_SECRET_ACCESS_KEY=
   R2_BUCKET=nifty-market-data
   R2_ENDPOINT=
   ```
3. Add FYERS variables:
   ```text
   FYERS_CLIENT_ID=
   FYERS_REDIRECT_URI=
   ```
4. Add trading mode variables:
   ```text
   TRADING_MODE=paper
   LIVE_TRADING_ENABLED=false
   MAX_ORDERS_PER_SECOND=8
   MAX_ORDERS_PER_DAY=9500
   ```
5. Ensure Docker uses persistent `/app/data`.
6. Document Coolify variable setup.

Acceptance Criteria:

- `.env.example` contains all required variables.
- Local Docker starts without missing variable errors.
- Coolify documentation explains every production variable.
- No secret values are committed.

Dependencies:

- None.

---

### TICKET-0002: Create Standard App Directory Structure

Priority: Critical

Goal:

Create consistent directories for market cache, raw landing data, quality reports, and manifests.

Files:

- `backend/app.py`
- New helper module if needed: `backend/paths.py`

Implementation Steps:

1. Define canonical directories:
   ```text
   /app/data/market_cache
   /app/data/market_cache/catalog
   /app/data/market_cache/spot
   /app/data/market_cache/options_full
   /app/data/market_cache/quality_reports
   /app/data/market_landing/raw
   /app/data/backtest_results
   ```
2. Add a startup helper to create required directories.
3. Add `/api/health` fields showing whether these directories exist and are writable.

Acceptance Criteria:

- Backend creates required directories on startup.
- `/api/health` reports market cache path readiness.
- App does not fail if directories are initially missing.

Dependencies:

- TICKET-0001.

---

## Phase 1: Data Compaction And DuckDB Cache

### TICKET-0101: Build Market Data Compaction Script

Priority: Critical

Goal:

Convert the existing many-small-file Parquet dataset into one complete curated dataset partitioned by `trade_date` and `option_type`.

New File:

- `scripts/compact_market_data.py`

Inputs:

```text
data/processed/nifty_options_parquet
data/processed/nifty_spot_1min.parquet
```

Outputs:

```text
data/market_cache/options_full/trade_date=YYYY-MM-DD/option_type=CE/data.parquet
data/market_cache/options_full/trade_date=YYYY-MM-DD/option_type=PE/data.parquet
data/market_cache/spot/nifty_spot_1min.parquet
data/market_cache/catalog/cache_manifest.json
data/market_cache/quality_reports/compaction_report.json
```

Implementation Steps:

1. Read source options dataset using PyArrow dataset.
2. Normalize columns:
   ```text
   timestamp_ist, trade_date, expiry_date, option_type, strike,
   open, high, low, close, volume, oi, contract_symbol
   ```
3. Convert timestamp to IST.
4. Add `trade_date` column from `timestamp_ist`.
5. Drop exact duplicate candle keys:
   ```text
   timestamp_ist + expiry_date + option_type + strike
   ```
6. Validate OHLC sanity.
7. Write compact Parquet:
   ```text
   partition_cols=["trade_date", "option_type"]
   compression="zstd"
   ```
8. Sort each written partition by:
   ```text
   timestamp_ist, expiry_date, option_type, strike
   ```
9. Copy/normalize spot file into `market_cache/spot`.
10. Generate manifest with row counts, min/max dates, file hashes.
11. Generate quality report.

Acceptance Criteria:

- Compacted dataset has far fewer files than source.
- Row counts match source after duplicate handling.
- Manifest includes every available trade date.
- Spot file exists in market cache.
- Quality report is generated.
- Script can be re-run safely with `--reset`.

Dependencies:

- TICKET-0002.

---

### TICKET-0102: Update DuckDB Market Data Script For Final Layout

Priority: Critical

Goal:

Make DuckDB use only the complete curated `options_full` layout.

Files:

- `scripts/duckdb_market_data.py`
- `backend/app.py`

Implementation Steps:

1. Remove any assumption of `options_strategy`.
2. Ensure DuckDB view points to:
   ```text
   /app/data/market_cache/options_full/**/*.parquet
   ```
3. Create views:
   ```sql
   market.spot_1m
   market.options_full
   ```
4. Add `stats` command that returns:
   ```text
   spot rows
   option rows
   min/max trade_date
   min/max timestamp
   distinct expiry count
   distinct strike count
   ```
5. Add `validate` command to compare manifest with actual files.
6. Update Flask backtest prep to use final market cache paths.

Acceptance Criteria:

- `python scripts/duckdb_market_data.py init` creates/refreshes views.
- `stats` works on compacted data.
- Flask backtest uses `market.options_full`.
- No reference to `options_strategy` remains in runtime code.

Dependencies:

- TICKET-0101.

---

### TICKET-0103: Add Market Cache Status API

Priority: High

Goal:

Expose local cache readiness to the UI.

Files:

- `backend/app.py`

Endpoint:

```text
GET /api/market-data/status
```

Response Fields:

```json
{
  "ok": true,
  "cache_dir": "...",
  "manifest_exists": true,
  "duckdb_exists": true,
  "spot_exists": true,
  "options_exists": true,
  "date_min": "2024-10-03",
  "date_max": "2026-03-24",
  "trade_dates": 500,
  "option_rows": 123456,
  "warnings": []
}
```

Implementation Steps:

1. Read local manifest.
2. Check required directories/files.
3. Query DuckDB stats if available.
4. Return warnings for missing/corrupt pieces.

Acceptance Criteria:

- API works even when cache is empty.
- API clearly reports missing files.
- UI can use it without running a backtest.

Dependencies:

- TICKET-0102.

---

## Phase 2: Backtest Loader Refactor

### TICKET-0201: Build Shared Backtest Data Loader

Priority: Critical

Goal:

Create a shared data-access layer so strategies query DuckDB instead of scanning Parquet directories directly.

New File:

- `scripts/backtest_data_loader.py`

Responsibilities:

- Connect to DuckDB.
- Load spot candles/signals.
- Resolve expiries.
- Build contract manifests.
- Query option candles from `market.options_full`.
- Return compact Pandas frames.

Implementation Steps:

1. Create `BacktestDataLoader` class.
2. Add config:
   ```text
   duckdb_path
   spot_file
   options_dir
   start_date
   end_date
   ```
3. Implement `load_spot(start, end, warmup_days=10)`.
4. Implement `get_expiries(start, end)`.
5. Implement `query_options_by_manifest(manifest_df)`.
6. Implement per-run in-memory cache keyed by:
   ```text
   trade_date + expiry_date + option_type + strike + from_time + to_time
   ```
7. Add unit/smoke command for one date.

Acceptance Criteria:

- Loader can query one date and selected strikes.
- Loader returns same canonical columns expected by strategies.
- Loader does not load full option chain unless requested.
- Loader works with compacted dataset.

Dependencies:

- TICKET-0102.

---

### TICKET-0202: Refactor Credit Spread Backtest To Use Loader

Priority: Critical

Goal:

Change `backtest_intraday_credit_spread.py` to build a contract manifest and query only needed option candles.

Files:

- `scripts/backtest_intraday_credit_spread.py`
- `scripts/backtest_data_loader.py`

Implementation Steps:

1. Preserve existing CLI/API arguments.
2. Use loader for spot signals.
3. For each trade date, compute signal first.
4. Determine required short and long strikes.
5. Include possible roll strikes:
   ```text
   max_rolls * roll_distance_strikes
   ```
6. Build manifest rows for each required contract.
7. Query option candles using loader.
8. Run existing trade simulation logic against queried data.
9. Compare sample output against old implementation for a small date range.

Acceptance Criteria:

- Existing API response schema unchanged.
- Results match old engine for a smoke range, or differences are documented.
- Backtest no longer calls `ds.dataset(... data_dir ...)` directly for full scans.
- Full date range performance improves or memory usage decreases.

Dependencies:

- TICKET-0201.

---

### TICKET-0203: Refactor ZLEMA Option Buying Backtest To Use Loader

Priority: Critical

Goal:

Change `backtest_zlema_option_buy.py` to use the shared loader and contract manifest.

Files:

- `scripts/backtest_zlema_option_buy.py`
- `scripts/backtest_data_loader.py`

Implementation Steps:

1. Preserve existing CLI/API arguments.
2. Load spot signals through shared loader.
3. Generate CE/PE signal candidates.
4. Calculate required ITM strike from signal price and `itm_offset`.
5. Build manifest rows for each candidate trade.
6. Query only those option candles.
7. Run existing entry/exit/SL/target simulation.
8. Compare output against old implementation for a smoke date range.

Acceptance Criteria:

- Existing result schema unchanged.
- Supports changing `itm_offset`, time windows, SL, target parameters.
- Does not require a reduced dataset.
- Query size is visibly smaller than full-chain load.

Dependencies:

- TICKET-0201.

---

### TICKET-0204: Shared Two-Strategy Full Backtest Runner

Priority: High

Goal:

Run both strategies in one request/job while sharing the same DuckDB cache and spot data.

Files:

- `backend/app.py`
- New script: `scripts/run_all_backtests.py`

Implementation Steps:

1. Add backend endpoint:
   ```text
   POST /api/backtest/run-all
   ```
2. Build one `BacktestDataLoader`.
3. Run credit spread strategy.
4. Run ZLEMA buy strategy.
5. Store both summaries under one parent run ID.
6. Return combined response.

Acceptance Criteria:

- UI/API can run both strategies for same date range.
- Shared loader prevents duplicate spot/DuckDB setup.
- Results are stored with parent-child run relationship.

Dependencies:

- TICKET-0202.
- TICKET-0203.

---

## Phase 3: R2 Sync

### TICKET-0301: Build R2 Sync CLI

Priority: High

Goal:

Upload/download/verify local market cache against Cloudflare R2.

New File:

- `scripts/r2_market_sync.py`

Commands:

```text
upload
download
sync
verify
list-missing
```

Implementation Steps:

1. Add dependency if needed:
   ```text
   boto3 or s3fs
   ```
2. Read R2 credentials from environment.
3. Implement upload for:
   ```text
   raw/
   curated/options_full/
   curated/spot/
   manifests/
   reports/
   ```
4. Implement download by date range.
5. Implement hash verification using manifest.
6. Implement dry-run mode.
7. Log summary counts and bytes transferred.

Acceptance Criteria:

- Can upload local compacted dataset to R2.
- Can restore empty local cache from R2.
- Can download only missing/changed dates.
- Verification catches hash mismatch.
- Dry-run shows planned actions without writing.

Dependencies:

- TICKET-0101.

---

### TICKET-0302: Add R2 Sync Backend APIs

Priority: Medium

Goal:

Allow UI to check R2 status and trigger sync jobs.

Files:

- `backend/app.py`

Endpoints:

```text
GET /api/r2/status
POST /api/r2/sync
GET /api/r2/jobs/<job_id>
```

Implementation Steps:

1. Add job registry similar to existing download jobs.
2. Implement status check for credentials and bucket access.
3. Trigger background sync job.
4. Return progress and recent logs.

Acceptance Criteria:

- UI can show R2 configured/not configured.
- Sync runs in background.
- Job status reports progress and errors.

Dependencies:

- TICKET-0301.

---

## Phase 4: Daily FYERS Ingestion

### TICKET-0401: Build Daily NIFTY Symbol Discovery

Priority: High

Goal:

Determine which NIFTY option symbols to download daily.

New File:

- `scripts/fyers_symbol_discovery.py`

Implementation Steps:

1. Fetch or maintain NIFTY option symbol master.
2. Determine current/next expiries.
3. Determine ATM from NIFTY spot/reference.
4. Generate strikes:
   ```text
   ATM +/- configured range
   ```
5. Generate CE and PE symbols.
6. Output symbol list JSON.

Acceptance Criteria:

- Generates valid FYERS symbols for a given trade date.
- Configurable strike range.
- Includes expiry metadata.
- Can run without placing orders.

Dependencies:

- FYERS session/token availability.

---

### TICKET-0402: Build Daily FYERS Option Downloader

Priority: High

Goal:

Download daily 1-minute option candles for discovered symbols.

New File:

- `scripts/download_daily_fyers_options.py`

Implementation Steps:

1. Accept `--trade-date`.
2. Accept symbol list from TICKET-0401.
3. Use FYERS historical API.
4. Respect FYERS rate limits.
5. Retry transient failures.
6. Save raw responses as JSONL.
7. Produce download summary.

Acceptance Criteria:

- Downloads configured symbols for one date.
- Saves raw data before cleaning.
- Failed symbols are recorded.
- Script can resume without redownloading successful symbols.

Dependencies:

- TICKET-0401.

---

### TICKET-0403: Build Daily Processor Into Curated Parquet

Priority: High

Goal:

Convert raw FYERS daily responses into compact curated Parquet.

New File:

- `scripts/process_daily_market_data.py`

Implementation Steps:

1. Read raw JSONL for a trade date.
2. Normalize schema.
3. Run validation checks.
4. Write:
   ```text
   options_full/trade_date=YYYY-MM-DD/option_type=CE/data.parquet
   options_full/trade_date=YYYY-MM-DD/option_type=PE/data.parquet
   ```
5. Update manifest.
6. Write quality report.

Acceptance Criteria:

- Curated files are produced for both CE and PE.
- Manifest updates the trade date.
- Quality report is generated.
- Existing date can be rebuilt safely.

Dependencies:

- TICKET-0402.
- TICKET-0101.

---

### TICKET-0404: Daily Ingestion Orchestrator

Priority: Medium

Goal:

Create one command that discovers, downloads, processes, syncs to R2, and refreshes DuckDB.

New File:

- `scripts/run_daily_market_pipeline.py`

Implementation Steps:

1. Run symbol discovery.
2. Run downloader.
3. Run processor.
4. Refresh DuckDB views.
5. Upload to R2 if configured.
6. Print final status.

Acceptance Criteria:

- One command updates the full daily dataset.
- Partial failures are visible.
- R2 upload can be disabled for local testing.

Dependencies:

- TICKET-0401.
- TICKET-0402.
- TICKET-0403.
- TICKET-0301.

---

## Phase 5: Paper Trading Engine

### TICKET-0501: Create Trading Domain Models And Tables

Priority: Critical

Goal:

Create database tables/models for bot sessions, intents, orders, fills, positions, and risk events.

Files:

- New migration or setup script.
- Backend DB module.

Tables:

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

Implementation Steps:

1. Define schema.
2. Add indexes on:
   ```text
   created_at
   session_id
   strategy
   symbol
   order_id
   ```
3. Add insert helpers.
4. Add query helpers for UI.

Acceptance Criteria:

- Tables created locally in PostgreSQL.
- Backend can insert/read records.
- Schema supports paper and live records.

Dependencies:

- TICKET-0001.

---

### TICKET-0502: Create Trading Runtime Skeleton

Priority: Critical

Goal:

Create modular trading engine structure.

New Directory:

```text
backend/trading/
```

Files:

```text
auth.py
data_ws.py
order_ws.py
risk.py
execution.py
paper.py
live.py
reconciliation.py
models.py
```

Implementation Steps:

1. Create module interfaces.
2. Add `TradingRuntime` class.
3. Add lifecycle:
   ```text
   start
   stop
   status
   heartbeat
   ```
4. Add event logging to PostgreSQL.

Acceptance Criteria:

- Runtime can start/stop in paper mode.
- Status endpoint returns runtime state.
- No live orders possible yet.

Dependencies:

- TICKET-0501.

---

### TICKET-0503: FYERS Data WebSocket Client

Priority: High

Goal:

Use FYERS Data WebSocket for live LTP/OHLCV updates.

File:

- `backend/trading/data_ws.py`

Implementation Steps:

1. Connect with FYERS access token.
2. Support lite mode for LTP.
3. Support symbol update mode for OHLCV if needed.
4. Add dynamic subscribe/unsubscribe.
5. Store latest tick per symbol.
6. Add reconnect and heartbeat handling.

Acceptance Criteria:

- Can subscribe to NIFTY and option symbols.
- Latest tick is available to runtime.
- Connection status appears in API.
- Reconnects are logged.

Dependencies:

- FYERS token flow.
- TICKET-0502.

---

### TICKET-0504: Paper Execution Adapter

Priority: Critical

Goal:

Simulate fills using live data without placing broker orders.

File:

- `backend/trading/paper.py`

Implementation Steps:

1. Accept trade intent.
2. Use latest LTP for fill.
3. Apply configurable slippage.
4. Create paper fill.
5. Create/update paper position.
6. Store records in PostgreSQL.

Acceptance Criteria:

- Paper trades can be opened/closed.
- Fills and positions are stored.
- UI can display paper state.
- Same intent/risk path can later route to live adapter.

Dependencies:

- TICKET-0501.
- TICKET-0503.

---

### TICKET-0505: Risk Engine

Priority: Critical

Goal:

Block unsafe trade intents before execution.

File:

- `backend/trading/risk.py`

Checks:

```text
mode allowed
token valid
symbol valid
quantity valid
lot size valid
max trades per day
max open positions
max daily loss
fresh market data
order rate limiter
cooldown rules
```

Implementation Steps:

1. Define `RiskDecision`.
2. Implement pre-trade checks.
3. Implement post-fill risk updates.
4. Log all rejects and approvals.

Acceptance Criteria:

- Unsafe intents are rejected with clear reasons.
- All risk decisions are stored.
- Paper execution calls risk engine first.

Dependencies:

- TICKET-0501.
- TICKET-0504.

---

### TICKET-0506: Paper Bot Strategy Loop

Priority: High

Goal:

Connect current strategy signal logic to paper execution.

Files:

- `backend/trading/paper.py`
- Existing strategy logic or adapter.

Implementation Steps:

1. Load strategy config.
2. Subscribe to required symbols.
3. Build live candles/signals.
4. Emit trade intents.
5. Pass intents to risk engine.
6. Execute via paper adapter.
7. Monitor SL/target using live ticks.

Acceptance Criteria:

- Paper bot can run during market hours.
- It creates simulated trades.
- SL/target exits work in paper mode.
- All events are visible through API.

Dependencies:

- TICKET-0503.
- TICKET-0504.
- TICKET-0505.

---

## Phase 6: Live Trading Readiness

### TICKET-0601: FYERS Order WebSocket Client

Priority: High

Goal:

Track real broker order, trade, and position updates.

File:

- `backend/trading/order_ws.py`

Implementation Steps:

1. Connect to FYERS order websocket.
2. Parse order events.
3. Parse trade/fill events.
4. Parse position updates if available.
5. Store events in PostgreSQL.
6. Reconnect and heartbeat handling.

Acceptance Criteria:

- Order socket connects with token.
- Events are persisted.
- Runtime status shows order socket health.

Dependencies:

- TICKET-0501.
- TICKET-0502.

---

### TICKET-0602: Live Execution Adapter Locked Behind Feature Flag

Priority: Critical

Goal:

Implement live order placement but keep it locked unless explicitly enabled.

File:

- `backend/trading/live.py`

Implementation Steps:

1. Require:
   ```text
   LIVE_TRADING_ENABLED=true
   TRADING_MODE=live
   ```
2. Enforce daily auth/token check.
3. Enforce static IP readiness checklist field.
4. Build controlled order payload.
5. Prefer limit orders.
6. Set `offlineOrder=false`.
7. Add rate limiter.
8. Store request before sending.
9. Store broker response after sending.

Acceptance Criteria:

- Live adapter refuses orders by default.
- Paper mode unaffected.
- When enabled, live order request/response is logged.
- Rate limiter works before broker call.

Dependencies:

- TICKET-0601.
- TICKET-0505.

---

### TICKET-0603: Order Lifecycle Manager

Priority: High

Goal:

Handle pending, partial, filled, rejected, modify, cancel, and timeout states.

File:

- `backend/trading/execution.py`

Implementation Steps:

1. Define internal order states.
2. Consume REST response and order websocket events.
3. Reconcile partial fills.
4. Modify or cancel stale pending orders.
5. Update positions on fills.
6. Log every transition.

Acceptance Criteria:

- Order state is reconstructable from DB.
- Partial fills do not create incorrect positions.
- Rejected orders block unsafe retries.

Dependencies:

- TICKET-0601.
- TICKET-0602.

---

### TICKET-0604: Stop-Loss And Target Manager

Priority: Critical

Goal:

Monitor exits accurately using broker-side protection where possible and app-side websocket monitoring as backup.

File:

- `backend/trading/execution.py`
- `backend/trading/risk.py`

Implementation Steps:

1. For open positions, calculate SL/target.
2. Place broker-side protective order where supported.
3. Monitor LTP via Data WebSocket.
4. Trigger app-side exit when SL/target hit.
5. Reconcile with Order WebSocket.
6. Prevent duplicate exits.

Acceptance Criteria:

- Paper SL/target works.
- Live implementation has duplicate-exit protection.
- Every exit reason is stored.

Dependencies:

- TICKET-0603.

---

### TICKET-0605: Live Trading Readiness API

Priority: High

Goal:

Expose all live trading readiness checks to the UI.

Endpoint:

```text
GET /api/trading/readiness
```

Checks:

```text
FYERS token present
daily login completed
static IP configured/confirmed
order app enabled
data websocket connected
order websocket connected
risk config present
live feature flag status
current mode
```

Acceptance Criteria:

- UI can show pass/fail checklist.
- Live start is blocked if required checks fail.
- Paper mode can run with relaxed order-app checks.

Dependencies:

- TICKET-0502.
- TICKET-0601.
- TICKET-0602.

---

## Phase 7: UI Operations And Observability

### TICKET-0701: Market Data Status UI

Priority: Medium

Goal:

Show local cache, R2, DuckDB, and data quality status.

Files:

- `frontend/src/App.jsx`
- `frontend/src/styles.css`

Implementation Steps:

1. Add status cards in Utils or Settings.
2. Call:
   ```text
   /api/market-data/status
   /api/r2/status
   ```
3. Show available date range.
4. Show missing dates/warnings.
5. Show last sync time.

Acceptance Criteria:

- User can see whether data is ready.
- Missing data errors are understandable.

Dependencies:

- TICKET-0103.
- TICKET-0302.

---

### TICKET-0702: Backtest Run-All UI

Priority: Medium

Goal:

Allow running both strategies together and comparing results.

Files:

- `frontend/src/App.jsx`
- `backend/app.py`

Implementation Steps:

1. Add “Run All Strategies” button.
2. Call `/api/backtest/run-all`.
3. Show separate summaries.
4. Show combined capital/PnL metrics.
5. Link to trade lists.

Acceptance Criteria:

- User can run both strategies from one screen.
- Results are visually comparable.

Dependencies:

- TICKET-0204.

---

### TICKET-0703: Paper Trading Dashboard

Priority: High

Goal:

Show paper bot lifecycle, positions, fills, risk state, and event log.

Files:

- `frontend/src/App.jsx`
- `frontend/src/styles.css`
- `backend/app.py`

Implementation Steps:

1. Add start/stop controls.
2. Show bot status.
3. Show websocket health.
4. Show open paper positions.
5. Show recent paper fills.
6. Show risk rejects/events.

Acceptance Criteria:

- User can operate paper bot safely.
- UI updates current state.
- Errors are visible.

Dependencies:

- TICKET-0506.

---

### TICKET-0704: Live Trading Readiness UI

Priority: High

Goal:

Make live trading impossible to start blindly.

Files:

- `frontend/src/App.jsx`
- `frontend/src/styles.css`

Implementation Steps:

1. Show readiness checklist from `/api/trading/readiness`.
2. Disable live start unless all required checks pass.
3. Show explicit warning for live mode.
4. Require confirmation toggle if live mode is enabled.

Acceptance Criteria:

- Live trading cannot be started accidentally.
- Missing readiness items are clear.

Dependencies:

- TICKET-0605.

---

## Suggested First Sprint

Pick these first:

1. TICKET-0001: Finalize Runtime Environment Variables.
2. TICKET-0002: Create Standard App Directory Structure.
3. TICKET-0101: Build Market Data Compaction Script.
4. TICKET-0102: Update DuckDB Market Data Script For Final Layout.
5. TICKET-0103: Add Market Cache Status API.

Why:

- They unlock the data foundation.
- They remove the current messy Parquet layout.
- They prepare the app for efficient backtests and R2 sync.

## Definition Of Done For The Whole Plan

The project is complete when:

- Full curated Parquet is compacted and queryable locally.
- DuckDB powers backtests from local Coolify cache.
- R2 can backup and restore the market cache.
- Daily FYERS ingestion updates local and R2 data.
- Both backtest strategies use shared targeted data loading.
- Paper trading runs with live FYERS data websocket.
- Live trading is implemented but locked behind readiness checks.
- Orders, fills, positions, and risk events are persisted.
- UI exposes market data, backtest, paper trading, and readiness status.