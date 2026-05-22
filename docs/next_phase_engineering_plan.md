# Next Phase Engineering Plan

This plan covers three improvements:

1. Local Docker development with mounted code.
2. Migrating large parquet datasets into PostgreSQL.
3. Live/paper trading data flow, websocket stop monitoring, and indicator charts.

## 1. Docker: Mount Code Locally, Copy Code In Production

### Current Situation

The production `Dockerfile` copies backend, scripts, docs, and the built React bundle into the image. That is correct for Coolify production deployments because the container should be immutable and reproducible.

For local development, rebuilding after every code change is slow and annoying.

### Implemented Local Dev Override

A new file was added:

```text
docker-compose.override.yml
```

Docker Compose automatically uses this file for local runs. It bind-mounts code into the `web` container:

```text
./backend -> /app/backend
./scripts -> /app/scripts
./docs -> /app/docs
./new_logic.py -> /app/new_logic.py
./frontend/dist -> /app/frontend/dist
```

It also runs Gunicorn with `--reload`, so backend Python changes reload automatically.

### Local Dev Workflow

Run once after frontend changes:

```bash
npm --prefix frontend run build
```

Then run Docker locally:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose up -d
```

Backend edits should reload without rebuilding the Docker image.

Frontend source edits still need a frontend build because Flask serves `frontend/dist`:

```bash
npm --prefix frontend run build
```

### Better Future Dev Flow

For a smoother frontend development experience, add a separate Vite dev service later:

```text
frontend-dev: Vite on port 5173
backend: Flask/Gunicorn on port 5000
```

That gives hot module reload for React. For now, the override gives us the highest value with minimal complexity.

### Production / Coolify Rule

Do not rely on bind mounts in Coolify production.

Production should continue using:

```text
Dockerfile + docker-compose.yml
```

Coolify should build from Git and run the immutable image. This avoids server drift.

## 2. Move Parquet Data Into PostgreSQL

### Current Problem

The existing historical data is stored as large parquet files, including around 1 GB of option data. This causes problems:

- Large files are awkward to deploy and back up.
- Backtests repeatedly scan file-based data.
- Docker images must not contain market-data blobs.
- It is hard to query only the exact symbols/date windows needed.
- Live trading needs incremental writes, not daily file replacement.

### Recommended Direction

Move market data into PostgreSQL with TimescaleDB if available.

Best option:

```text
PostgreSQL 16 + TimescaleDB extension
```

Acceptable cheaper/simple option:

```text
Plain PostgreSQL 16 with partitioned tables and indexes
```

Coolify can run either. TimescaleDB is better for candles, retention, compression, and time-window queries.

### Schema Proposal

#### instruments

Stores symbol metadata.

```sql
CREATE TABLE instruments (
  id BIGSERIAL PRIMARY KEY,
  broker TEXT NOT NULL DEFAULT 'fyers',
  symbol TEXT NOT NULL UNIQUE,
  underlying TEXT,
  instrument_type TEXT,
  expiry_date DATE,
  strike NUMERIC(12,2),
  option_type TEXT,
  lot_size INTEGER,
  active BOOLEAN DEFAULT TRUE,
  created_at TIMESTAMPTZ DEFAULT now()
);
```

#### candles_1m

Stores OHLCV candles for spot, futures, and options.

```sql
CREATE TABLE candles_1m (
  instrument_id BIGINT NOT NULL REFERENCES instruments(id),
  ts TIMESTAMPTZ NOT NULL,
  open NUMERIC(14,4) NOT NULL,
  high NUMERIC(14,4) NOT NULL,
  low NUMERIC(14,4) NOT NULL,
  close NUMERIC(14,4) NOT NULL,
  volume BIGINT,
  source TEXT NOT NULL DEFAULT 'fyers',
  created_at TIMESTAMPTZ DEFAULT now(),
  PRIMARY KEY (instrument_id, ts)
);
```

Indexes:

```sql
CREATE INDEX candles_1m_ts_idx ON candles_1m (ts DESC);
CREATE INDEX instruments_underlying_expiry_idx ON instruments (underlying, expiry_date, option_type, strike);
```

If TimescaleDB is installed:

```sql
SELECT create_hypertable('candles_1m', 'ts', if_not_exists => TRUE);
```

### Why This Is Faster

The app can query only what it needs:

```sql
SELECT *
FROM candles_1m c
JOIN instruments i ON i.id = c.instrument_id
WHERE i.symbol = 'NSE:NIFTY26MAY24000CE'
  AND c.ts >= '2026-05-01'
  AND c.ts < '2026-05-02'
ORDER BY c.ts;
```

Instead of scanning a large parquet dataset, PostgreSQL uses indexes and returns only the requested symbol/date range.

### Migration Plan

Phase 1: Add schema and migration tooling

- Add SQLAlchemy models or raw SQL migrations.
- Add `/api/data/import/parquet` job endpoint.
- Keep existing parquet backtests working during transition.

Phase 2: Import existing parquet data

- Read parquet in chunks.
- Upsert instruments.
- Bulk insert candles with `COPY` or `execute_values`.
- Deduplicate using `(instrument_id, ts)` primary key.

Phase 3: Update data access layer

Create a repository layer:

```text
MarketDataRepository
  get_spot_1m(start, end)
  get_option_1m(symbol, start, end)
  get_option_chain_snapshot(date/time)
  get_available_expiries(underlying, date)
```

Strategies should call the repository, not directly read parquet.

Phase 4: Update FYERS downloader

Instead of writing CSV only, write directly into PostgreSQL:

```text
FYERS history -> normalize -> upsert instruments -> insert candles_1m
```

CSV/parquet export can remain optional.

### Data Retention

For trading, keep:

- NIFTY spot/index 1-minute candles permanently.
- Option 1-minute candles for all downloaded contracts.
- Daily option-chain snapshots permanently.
- Tick data only if storage budget allows.

Option-chain snapshots are still needed because historical option-chain surfaces cannot always be reconstructed from FYERS later after expiry.

## 3. Trading Runtime: Websockets, Stop Loss, and Charts

### Current Reality

The current buying bot is not yet a real websocket-driven execution engine.

It currently does:

- Start/stop lifecycle.
- Config persistence.
- Readiness checks.
- Event logging.
- Paper-mode shell.

It does not yet:

- Subscribe to FYERS live websocket ticks.
- Evaluate live ZLEMA entries continuously.
- Monitor stop loss from live option ticks.
- Place real or simulated orders from tick-by-tick market data.

### What We Need For Safe Paper Trading

The live/paper engine should be event-driven:

```text
FYERS websocket ticks
  -> market data normalizer
  -> 1-minute candle builder
  -> indicator engine
  -> signal engine
  -> paper execution engine
  -> position/risk manager
  -> DB journal
  -> UI websocket/SSE updates
```

### Stop Loss Monitoring

For option buying, stop loss should be monitored from the traded option's live LTP/ticks, not only from 1-minute candle close.

Recommended flow:

1. Signal is generated from NIFTY spot/index 5-minute indicators.
2. Bot selects option symbol.
3. Bot subscribes to that option symbol on FYERS data websocket.
4. Paper entry is recorded using quote/LTP plus slippage model.
5. Stop, partial target, full target, and breakeven levels are calculated.
6. Every option tick checks:

```text
if ltp <= active_stop: exit remaining qty
if ltp >= partial_target and partial not done: exit partial qty
if ltp >= full_target: exit remaining qty
if ltp >= breakeven_trigger: move stop to entry
if time >= squareoff_time: exit remaining qty
```

### Why Websocket Matters

Polling REST history/quotes can miss fast stop-loss touches.

For live/paper management:

- Use websocket ticks for active positions.
- Use 1-minute candles for charting and indicator context.
- Use order websocket later for live order reconciliation.

### Required FYERS Streams

Data websocket:

```text
NSE:NIFTY50-INDEX or accepted NIFTY index symbol
selected option symbols after signal
```

Order websocket, before live trading:

```text
orders
trades
positions
general events
```

### Graphs With Indicators

Yes, we can and should draw charts with indicators. This will make the bot much easier to trust.

Recommended chart page inside Backtest and Trading:

#### Backtest chart

Show historical candles plus:

- NIFTY 5-minute candles.
- ZLEMA line.
- RSI panel.
- Entry markers.
- Exit markers.
- Stop loss line.
- Partial target line.
- Full target line.
- Breakeven trigger line.
- Higher timeframe trend state.

#### Trading chart

Show live/updating chart:

- Current NIFTY candle.
- ZLEMA.
- RSI.
- Active signal state.
- Active option LTP.
- Entry price.
- Stop loss.
- Targets.
- Real-time PnL.

### Frontend Chart Library

Use one of these:

Recommended:

```text
lightweight-charts
```

Why:

- Fast.
- Good for trading candles.
- Lightweight.
- Works well with React.

Alternative:

```text
uPlot
```

Best if we need extremely high performance, but more work for trading annotations.

### Backend APIs For Charts

Add endpoints:

```text
GET /api/charts/backtest/<run_id>
GET /api/charts/market-data?symbol=NSE:NIFTY50-INDEX&resolution=5&start=...&end=...
GET /api/charts/indicators?strategy=zlema_buy&start=...&end=...
GET /api/trading/live-state
```

For live updates, use:

```text
Server-Sent Events first
WebSocket later if bidirectional control is needed
```

SSE is simpler for streaming bot status, candles, signals, and PnL to React.

## Recommended Implementation Order

### Step 1: Local Docker Developer Experience

Status: started.

- `docker-compose.override.yml` added.
- Backend source mounts into container.
- Gunicorn reload enabled.

Next:

- Add optional Vite dev container for React hot reload.

### Step 2: PostgreSQL Market Data Foundation

Build:

- Tables for instruments and candles.
- Import job for existing parquet data.
- Query repository.
- Backtest reads from DB when enabled.

### Step 3: Charting

Build:

- Add `lightweight-charts` to React.
- Add chart data API.
- Draw NIFTY candles, ZLEMA, RSI, entries/exits.

### Step 4: Websocket Paper Trading Engine

Build:

- FYERS data websocket service.
- Candle builder.
- Indicator engine.
- Tick-based stop manager.
- Paper order journal in PostgreSQL.

### Step 5: Live Trading Readiness

Only after paper sessions pass:

- Order websocket reconciliation.
- Transaction rate limiter.
- Live order adapter.
- Kill switch.
- Static IP verification.
- Small quantity live smoke test.

## Direct Answers

### Are we mounting code to Docker now?

For local development, yes. `docker-compose.override.yml` bind-mounts the source code.

For production/Coolify, no. Production should copy code into the image for reproducibility.

### Should parquet be loaded to PostgreSQL?

Yes. The long-term app should use PostgreSQL/TimescaleDB for candles and only keep parquet as import/export format.

### Are stop losses checked using websocket now?

No. Not yet. The current bot is a lifecycle/readiness shell. We need to implement FYERS websocket ingestion and tick-based position management before real paper/live trading is trustworthy.

### Can we draw charts with indicators?

Yes. Recommended next UI feature is a chart module using `lightweight-charts`, backed by DB/API data for candles, ZLEMA, RSI, entries, exits, stops, and targets.
