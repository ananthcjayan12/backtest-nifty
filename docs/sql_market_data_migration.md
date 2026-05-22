# SQL Market Data Migration

## Decision

Use DuckDB as the default SQL engine for historical backtest market data, and keep PostgreSQL for transactional app data such as FYERS sessions, bot settings, orders, fills, audit logs, and paper-trade results.

Why:

- The local PostgreSQL import reached about 53.5 million option rows, then failed because the host disk was full.
- The source Parquet is compact, but plain PostgreSQL row storage plus indexes and WAL can become much larger for option-chain minute data.
- DuckDB lets the backtest query the historical Parquet dataset through SQL without copying the full option chain into a large row-store database.
- If needed, DuckDB can also materialize tables later with `DUCKDB_IMPORT_MODE=tables`, but `views` is the safest and cheapest default.

## Current Data Flow

1. Historical spot and option Parquet files stay under `data/processed`.
2. DuckDB creates a SQL catalog over those files.
3. The Flask backtest API asks DuckDB for only the requested date window.
4. DuckDB exports a small temporary strategy slice under `data/db_backtest_cache`.
5. The existing strategy engine runs against that small slice.

This means the backtest no longer scans the full option dataset directly for every request.

## Local Setup

Rebuild the app image after the dependency change:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose build web
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose up -d
```

Initialize the DuckDB SQL catalog:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose exec web \
  python scripts/duckdb_market_data.py init \
  --database /app/data/market_data.duckdb \
  --spot-file /app/import_data/processed/nifty_spot_1min.parquet \
  --options-dir /app/import_data/processed/nifty_options_parquet \
  --mode views
```

Check row counts:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose exec web \
  python scripts/duckdb_market_data.py stats --database /app/data/market_data.duckdb
```

Smoke-test a one-day export:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose exec web \
  python scripts/duckdb_market_data.py export-slice \
  --database /app/data/market_data.duckdb \
  --start-date 2024-11-21 \
  --end-date 2024-11-21 \
  --output-root /app/data/db_backtest_cache/duckdb_smoke
```

## Backtest Runtime Variables

Use these environment variables:

```bash
BACKTEST_DATA_SOURCE=duckdb
DUCKDB_DATABASE=/app/data/market_data.duckdb
DUCKDB_SPOT_FILE=/app/import_data/processed/nifty_spot_1min.parquet
DUCKDB_OPTIONS_DIR=/app/import_data/processed/nifty_options_parquet
DUCKDB_IMPORT_MODE=views
```

`DUCKDB_IMPORT_MODE=views` keeps storage minimal.

`DUCKDB_IMPORT_MODE=tables` copies the Parquet into DuckDB tables and can be faster for repeated queries, but needs more disk.

## PostgreSQL Note

PostgreSQL support remains in `scripts/db_market_data.py`, but do not use it for the full minute-level option archive unless the server has enough disk.

For full PostgreSQL import, plan for significantly more than the Parquet size because of:

- Heap row storage.
- Primary and secondary indexes.
- WAL during ingestion.
- Docker volume overhead.

On the local machine, the host disk had only about 306 MB free after the partial import, so the database could not safely complete.
