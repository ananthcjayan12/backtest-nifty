#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
import psycopg
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://trading_bot:local-dev-password@postgres:5432/trading")
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS market_spot_1m (
  ts TIMESTAMPTZ PRIMARY KEY,
  open DOUBLE PRECISION NOT NULL,
  high DOUBLE PRECISION NOT NULL,
  low DOUBLE PRECISION NOT NULL,
  close DOUBLE PRECISION NOT NULL,
  volume BIGINT DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'parquet_import',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS market_option_1m (
  ts TIMESTAMPTZ NOT NULL,
  expiry_date DATE NOT NULL,
  option_type TEXT NOT NULL CHECK (option_type IN ('CE', 'PE')),
  strike INTEGER NOT NULL,
  open DOUBLE PRECISION NOT NULL,
  high DOUBLE PRECISION NOT NULL,
  low DOUBLE PRECISION NOT NULL,
  close DOUBLE PRECISION NOT NULL,
  volume BIGINT DEFAULT 0,
  oi BIGINT DEFAULT 0,
  contract_symbol TEXT,
  source TEXT NOT NULL DEFAULT 'parquet_import',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (expiry_date, option_type, strike, ts)
);

CREATE INDEX IF NOT EXISTS market_option_1m_ts_idx ON market_option_1m (ts);
CREATE INDEX IF NOT EXISTS market_option_1m_symbol_idx ON market_option_1m (contract_symbol);
CREATE INDEX IF NOT EXISTS market_option_1m_lookup_idx ON market_option_1m (expiry_date, strike, option_type, ts);
"""


def connect(database_url: str = DEFAULT_DATABASE_URL):
    return psycopg.connect(database_url)


def init_schema(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(SCHEMA_SQL)
    conn.commit()


def normalize_ts(series: pd.Series) -> pd.Series:
    ts = pd.to_datetime(series, errors="coerce")
    if getattr(ts.dt, "tz", None) is None:
        return ts.dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
    return ts.dt.tz_convert("Asia/Kolkata")


def copy_dataframe(conn, table: str, df: pd.DataFrame, columns: list[str]) -> int:
    if df.empty:
        return 0
    buf = io.StringIO()
    df.to_csv(buf, index=False, header=False, columns=columns, na_rep="\\N")
    buf.seek(0)
    cols = ", ".join(columns)
    with conn.cursor() as cur:
        with cur.copy(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT CSV, NULL '\\N')") as copy:
            copy.write(buf.getvalue())
    return len(df)


def import_spot(conn, spot_file: Path, reset: bool) -> int:
    if not spot_file.exists():
        raise FileNotFoundError(f"Spot parquet not found: {spot_file}")
    if reset:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE market_spot_1m")
        conn.commit()

    df = pd.read_parquet(spot_file)
    cols = {c.lower().strip(): c for c in df.columns}
    out = pd.DataFrame(
        {
            "ts": normalize_ts(df[cols.get("timestamp_ist", cols.get("timestamp", cols.get("date")))]),
            "open": pd.to_numeric(df[cols["open"]], errors="coerce"),
            "high": pd.to_numeric(df[cols["high"]], errors="coerce"),
            "low": pd.to_numeric(df[cols["low"]], errors="coerce"),
            "close": pd.to_numeric(df[cols["close"]], errors="coerce"),
            "volume": pd.to_numeric(df[cols["volume"]], errors="coerce").fillna(0).astype("int64") if "volume" in cols else 0,
        }
    ).dropna(subset=["ts", "open", "high", "low", "close"])
    out = out.drop_duplicates(subset=["ts"], keep="last").sort_values("ts")
    rows = copy_dataframe(conn, "market_spot_1m", out, ["ts", "open", "high", "low", "close", "volume"])
    conn.commit()
    return rows


def import_options(conn, options_dir: Path, reset: bool, batch_size: int = 200_000) -> int:
    if not options_dir.exists():
        raise FileNotFoundError(f"Options parquet dir not found: {options_dir}")
    if reset:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE market_option_1m")
        conn.commit()

    dataset = ds.dataset(str(options_dir), format="parquet", partitioning="hive")
    columns = ["timestamp_ist", "expiry_date", "option_type", "strike", "open", "high", "low", "close"]
    available = set(dataset.schema.names)
    columns += [col for col in ["volume", "oi", "contract_symbol"] if col in available]
    total = 0
    scanner = dataset.scanner(columns=columns, batch_size=batch_size)
    for idx, batch in enumerate(scanner.to_batches(), start=1):
        df = pa.Table.from_batches([batch]).to_pandas()
        out = pd.DataFrame(
            {
                "ts": normalize_ts(df["timestamp_ist"]),
                "expiry_date": pd.to_datetime(df["expiry_date"], errors="coerce").dt.date,
                "option_type": df["option_type"].astype(str),
                "strike": pd.to_numeric(df["strike"], errors="coerce").astype("Int64"),
                "open": pd.to_numeric(df["open"], errors="coerce"),
                "high": pd.to_numeric(df["high"], errors="coerce"),
                "low": pd.to_numeric(df["low"], errors="coerce"),
                "close": pd.to_numeric(df["close"], errors="coerce"),
                "volume": pd.to_numeric(df["volume"], errors="coerce").fillna(0).astype("int64") if "volume" in df else 0,
                "oi": pd.to_numeric(df["oi"], errors="coerce").fillna(0).astype("int64") if "oi" in df else 0,
                "contract_symbol": df["contract_symbol"].astype(str) if "contract_symbol" in df else "",
            }
        ).dropna(subset=["ts", "expiry_date", "option_type", "strike", "open", "high", "low", "close"])
        out["strike"] = out["strike"].astype("int64")
        out = out.drop_duplicates(subset=["expiry_date", "option_type", "strike", "ts"], keep="last")
        rows = copy_dataframe(conn, "market_option_1m", out, ["ts", "expiry_date", "option_type", "strike", "open", "high", "low", "close", "volume", "oi", "contract_symbol"])
        conn.commit()
        total += rows
        print(json.dumps({"batch": idx, "rows": rows, "total": total}), flush=True)
    return total


def db_stats(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*), min(ts), max(ts) FROM market_spot_1m")
        spot_count, spot_min, spot_max = cur.fetchone()
        cur.execute("SELECT count(*), min(ts), max(ts), count(DISTINCT expiry_date) FROM market_option_1m")
        opt_count, opt_min, opt_max, expiries = cur.fetchone()
    return {
        "spot_rows": spot_count,
        "spot_min": spot_min.isoformat() if spot_min else None,
        "spot_max": spot_max.isoformat() if spot_max else None,
        "option_rows": opt_count,
        "option_min": opt_min.isoformat() if opt_min else None,
        "option_max": opt_max.isoformat() if opt_max else None,
        "option_expiries": expiries,
    }


def as_ist_timestamp(series: pd.Series) -> pd.Series:
    ts = pd.to_datetime(series, errors="coerce", utc=True)
    return ts.dt.tz_convert("Asia/Kolkata")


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
    start_dt = dt.datetime.combine(start, dt.time.min)
    end_dt = dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min)

    spot = pd.read_sql(
        """
        SELECT ts AS timestamp_ist, open, high, low, close, volume
        FROM market_spot_1m
        WHERE ts >= %s AND ts < %s
        ORDER BY ts
        """,
        conn,
        params=(dt.datetime.combine(warmup, dt.time.min), end_dt),
    )
    if not spot.empty:
        spot["timestamp_ist"] = as_ist_timestamp(spot["timestamp_ist"])
    spot.to_parquet(spot_file, index=False, compression="zstd")

    option_rows = 0
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT expiry_date
            FROM market_option_1m
            WHERE ts >= %s AND ts < %s
            ORDER BY expiry_date
            """,
            (start_dt, end_dt),
        )
        expiries = [row[0] for row in cur.fetchall()]

    for expiry in expiries:
        df = pd.read_sql(
            """
            SELECT ts AS timestamp_ist, expiry_date, option_type, strike, open, high, low, close, volume, oi, contract_symbol
            FROM market_option_1m
            WHERE expiry_date = %s AND ts >= %s AND ts < %s
            ORDER BY ts, option_type, strike
            """,
            conn,
            params=(expiry, start_dt, end_dt),
        )
        if df.empty:
            continue
        df["timestamp_ist"] = as_ist_timestamp(df["timestamp_ist"])
        pq.write_to_dataset(pa.Table.from_pandas(df, preserve_index=False), root_path=str(options_dir), partition_cols=["expiry_date", "option_type"])
        option_rows += len(df)

    return {"spot_file": str(spot_file), "data_dir": str(options_dir), "spot_rows": len(spot), "option_rows": option_rows, "expiries": len(expiries)}


def parse_args():
    p = argparse.ArgumentParser(description="Import/export market data between parquet and PostgreSQL.")
    p.add_argument("command", choices=["init", "import", "stats", "export-slice"])
    p.add_argument("--database-url", default=DEFAULT_DATABASE_URL)
    p.add_argument("--spot-file", default="data/processed/nifty_spot_1min.parquet")
    p.add_argument("--options-dir", default="data/processed/nifty_options_parquet")
    p.add_argument("--reset", action="store_true")
    p.add_argument("--skip-spot", action="store_true")
    p.add_argument("--skip-options", action="store_true")
    p.add_argument("--start-date")
    p.add_argument("--end-date")
    p.add_argument("--output-root", default="data/db_backtest_cache/latest")
    return p.parse_args()


def main():
    args = parse_args()
    with connect(args.database_url) as conn:
        init_schema(conn)
        if args.command == "init":
            print(json.dumps({"ok": True, "schema": "initialized"}, indent=2))
        elif args.command == "import":
            result = {}
            if not args.skip_spot:
                result["spot_rows"] = import_spot(conn, Path(args.spot_file), reset=args.reset)
            if not args.skip_options:
                result["option_rows"] = import_options(conn, Path(args.options_dir), reset=args.reset)
            result["stats"] = db_stats(conn)
            print(json.dumps(result, indent=2))
        elif args.command == "stats":
            print(json.dumps(db_stats(conn), indent=2))
        elif args.command == "export-slice":
            if not args.start_date or not args.end_date:
                raise SystemExit("export-slice requires --start-date and --end-date")
            print(json.dumps(export_backtest_slice(conn, Path(args.output_root), args.start_date, args.end_date), indent=2))


if __name__ == "__main__":
    main()
