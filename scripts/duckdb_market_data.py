#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_ROOT = Path(os.environ.get("MARKET_CACHE_DIR", str(ROOT / "data" / "market_cache")))
DEFAULT_DUCKDB_PATH = os.environ.get("DUCKDB_DATABASE", str(DEFAULT_CACHE_ROOT / "catalog" / "market_data.duckdb"))
DEFAULT_SPOT_FILE = os.environ.get("DUCKDB_SPOT_FILE", str(DEFAULT_CACHE_ROOT / "spot" / "nifty_spot_1min.parquet"))
DEFAULT_OPTIONS_DIR = os.environ.get("DUCKDB_OPTIONS_DIR", str(DEFAULT_CACHE_ROOT / "options_full"))


def connect(database_path: str = DEFAULT_DUCKDB_PATH):
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(path))


def option_glob(options_dir: Path) -> str:
    return str(options_dir.resolve() / "**" / "*.parquet")


def as_sql_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "''")


def init_sql_catalog(conn, spot_file: Path, options_dir: Path, mode: str = "views") -> dict:
    if not spot_file.exists():
        raise FileNotFoundError(f"Spot parquet not found: {spot_file}")
    if not options_dir.exists():
        raise FileNotFoundError(f"Options parquet dir not found: {options_dir}")

    conn.execute("CREATE SCHEMA IF NOT EXISTS market")
    conn.execute("DROP VIEW IF EXISTS market.spot_1m")
    conn.execute("DROP VIEW IF EXISTS market.option_1m")
    conn.execute("DROP TABLE IF EXISTS market.spot_1m")
    conn.execute("DROP TABLE IF EXISTS market.option_1m")

    spot_sql = f"""
        SELECT
          CAST(timestamp_ist AS TIMESTAMP) AS timestamp_ist,
          CAST(open AS DOUBLE) AS open,
          CAST(high AS DOUBLE) AS high,
          CAST(low AS DOUBLE) AS low,
          CAST(close AS DOUBLE) AS close,
          COALESCE(CAST(volume AS BIGINT), 0) AS volume
        FROM read_parquet('{as_sql_path(spot_file)}')
    """
    option_sql = f"""
        SELECT
          CAST(timestamp_ist AS TIMESTAMP) AS timestamp_ist,
          CAST(trade_date AS DATE) AS trade_date,
          CAST(expiry_date AS DATE) AS expiry_date,
          CAST(option_type AS VARCHAR) AS option_type,
          CAST(strike AS INTEGER) AS strike,
          CAST(open AS DOUBLE) AS open,
          CAST(high AS DOUBLE) AS high,
          CAST(low AS DOUBLE) AS low,
          CAST(close AS DOUBLE) AS close,
          COALESCE(CAST(volume AS BIGINT), 0) AS volume,
          COALESCE(CAST(oi AS BIGINT), 0) AS oi,
          COALESCE(CAST(contract_symbol AS VARCHAR), '') AS contract_symbol,
          COALESCE(CAST(source AS VARCHAR), 'parquet_compaction') AS source,
          CAST(ingested_at AS TIMESTAMP) AS ingested_at,
          COALESCE(CAST(quality_flags AS VARCHAR), '') AS quality_flags
        FROM read_parquet('{option_glob(options_dir).replace("'", "''")}', hive_partitioning = true)
    """

    if mode == "tables":
        conn.execute(f"CREATE TABLE market.spot_1m AS {spot_sql}")
        conn.execute(f"CREATE TABLE market.option_1m AS {option_sql}")
        conn.execute("CREATE INDEX option_lookup_idx ON market.option_1m(expiry_date, option_type, strike, timestamp_ist)")
        conn.execute("CREATE INDEX option_ts_idx ON market.option_1m(timestamp_ist)")
    else:
        conn.execute(f"CREATE VIEW market.spot_1m AS {spot_sql}")
        conn.execute(f"CREATE VIEW market.option_1m AS {option_sql}")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS market.catalog_config (
          key VARCHAR PRIMARY KEY,
          value VARCHAR NOT NULL
        )
        """
    )
    conn.executemany(
        "INSERT OR REPLACE INTO market.catalog_config VALUES (?, ?)",
        [("spot_file", str(spot_file.resolve())), ("options_dir", str(options_dir.resolve())), ("mode", mode)],
    )
    return {"database": conn.execute("PRAGMA database_list").fetchall()[0][2], "mode": mode}


def db_stats(conn) -> dict:
    spot_count, spot_min, spot_max = conn.execute(
        "SELECT count(*), min(timestamp_ist), max(timestamp_ist) FROM market.spot_1m"
    ).fetchone()
    option_count, option_min, option_max, expiries, strikes, trade_date_min, trade_date_max = conn.execute(
        """
        SELECT
          count(*),
          min(timestamp_ist),
          max(timestamp_ist),
          count(DISTINCT expiry_date),
          count(DISTINCT strike),
          min(CAST(trade_date AS DATE)),
          max(CAST(trade_date AS DATE))
        FROM market.option_1m
        """
    ).fetchone()
    return {
        "spot_rows": spot_count,
        "spot_min": spot_min.isoformat() if spot_min else None,
        "spot_max": spot_max.isoformat() if spot_max else None,
        "option_rows": option_count,
        "option_min": option_min.isoformat() if option_min else None,
        "option_max": option_max.isoformat() if option_max else None,
        "option_expiries": expiries,
        "distinct_strikes": strikes,
        "trade_date_min": trade_date_min.isoformat() if trade_date_min else None,
        "trade_date_max": trade_date_max.isoformat() if trade_date_max else None,
    }


def validate_cache(database_path: str, spot_file: Path, options_dir: Path) -> dict:
    manifest_path = Path(database_path).resolve().parent / "cache_manifest.json"
    warnings = []
    if not manifest_path.exists():
        warnings.append("Cache manifest missing.")
    if not spot_file.exists():
        warnings.append(f"Spot file missing: {spot_file}")
    if not options_dir.exists():
        warnings.append(f"Options dir missing: {options_dir}")
    partition_count = len(list(options_dir.glob("trade_date=*/option_type=*"))) if options_dir.exists() else 0
    parquet_files = len(list(options_dir.glob("trade_date=*/option_type=*/*.parquet"))) if options_dir.exists() else 0
    return {
        "ok": not warnings,
        "manifest_exists": manifest_path.exists(),
        "partition_count": partition_count,
        "parquet_files": parquet_files,
        "warnings": warnings,
    }


def export_backtest_slice(conn, output_root: Path, start_date: str, end_date: str) -> dict:
    output_root = output_root.resolve()
    if output_root.exists():
        shutil.rmtree(output_root)
    options_dir = output_root / "nifty_options_parquet"
    spot_file = output_root / "nifty_spot_1min.parquet"
    options_dir.mkdir(parents=True, exist_ok=True)

    start = dt.date.fromisoformat(start_date)
    end = dt.date.fromisoformat(end_date)
    warmup = start - dt.timedelta(days=10)
    start_ts = dt.datetime.combine(start, dt.time.min)
    warmup_ts = dt.datetime.combine(warmup, dt.time.min)
    end_ts = dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min)

    spot = conn.execute(
        """
        SELECT timestamp_ist, open, high, low, close, volume
        FROM market.spot_1m
        WHERE timestamp_ist >= ? AND timestamp_ist < ?
        ORDER BY timestamp_ist
        """,
        [warmup_ts, end_ts],
    ).fetchdf()
    spot.to_parquet(spot_file, index=False, compression="zstd")

    expiries = [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT expiry_date
            FROM market.option_1m
            WHERE timestamp_ist >= ? AND timestamp_ist < ?
            ORDER BY expiry_date
            """,
            [start_ts, end_ts],
        ).fetchall()
    ]

    option_rows = 0
    for expiry in expiries:
        df = conn.execute(
            """
            SELECT timestamp_ist, expiry_date, option_type, strike, open, high, low, close, volume, oi, contract_symbol
            FROM market.option_1m
            WHERE expiry_date = ? AND timestamp_ist >= ? AND timestamp_ist < ?
            ORDER BY timestamp_ist, option_type, strike
            """,
            [expiry, start_ts, end_ts],
        ).fetchdf()
        if df.empty:
            continue
        pq.write_to_dataset(pa.Table.from_pandas(df, preserve_index=False), root_path=str(options_dir), partition_cols=["expiry_date", "option_type"])
        option_rows += len(df)

    return {"spot_file": str(spot_file), "data_dir": str(options_dir), "spot_rows": len(spot), "option_rows": option_rows, "expiries": len(expiries)}


def parse_args():
    parser = argparse.ArgumentParser(description="Use DuckDB SQL catalog for NIFTY historical market data.")
    parser.add_argument("command", choices=["init", "stats", "validate", "export-slice"])
    parser.add_argument("--database", default=DEFAULT_DUCKDB_PATH)
    parser.add_argument("--spot-file", default=DEFAULT_SPOT_FILE)
    parser.add_argument("--options-dir", default=DEFAULT_OPTIONS_DIR)
    parser.add_argument("--mode", choices=["views", "tables"], default=os.environ.get("DUCKDB_IMPORT_MODE", "views"))
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--output-root", default=str(ROOT / "data" / "db_backtest_cache" / "duckdb_latest"))
    return parser.parse_args()


def main():
    args = parse_args()
    with connect(args.database) as conn:
        if args.command == "init":
            print(json.dumps(init_sql_catalog(conn, Path(args.spot_file), Path(args.options_dir), args.mode), indent=2))
        elif args.command == "stats":
            print(json.dumps(db_stats(conn), indent=2))
        elif args.command == "validate":
            print(json.dumps(validate_cache(args.database, Path(args.spot_file), Path(args.options_dir)), indent=2))
        elif args.command == "export-slice":
            if not args.start_date or not args.end_date:
                raise SystemExit("export-slice requires --start-date and --end-date")
            print(json.dumps(export_backtest_slice(conn, Path(args.output_root), args.start_date, args.end_date), indent=2))


if __name__ == "__main__":
    main()
