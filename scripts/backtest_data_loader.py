#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import duckdb_market_data as duck_market_db


DEFAULT_CACHE_ROOT = Path(os.environ.get("MARKET_CACHE_DIR", str(ROOT / "data" / "market_cache")))
DEFAULT_DUCKDB_PATH = os.environ.get("DUCKDB_DATABASE", str(DEFAULT_CACHE_ROOT / "catalog" / "market_data.duckdb"))
DEFAULT_SPOT_FILE = os.environ.get("DUCKDB_SPOT_FILE", str(DEFAULT_CACHE_ROOT / "spot" / "nifty_spot_1min.parquet"))
DEFAULT_OPTIONS_DIR = os.environ.get("DUCKDB_OPTIONS_DIR", str(DEFAULT_CACHE_ROOT / "options_full"))
DEFAULT_IMPORT_MODE = os.environ.get("DUCKDB_IMPORT_MODE", "views")


def parse_iso_date(value: str | dt.date) -> dt.date:
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value))


def localize_ist(series: pd.Series) -> pd.Series:
    ts = pd.to_datetime(series, errors="coerce")
    if getattr(ts.dt, "tz", None) is None:
        return ts.dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
    return ts.dt.tz_convert("Asia/Kolkata")


def normalize_option_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    out["timestamp_ist"] = localize_ist(out["timestamp_ist"])
    out["trade_date"] = pd.to_datetime(out["trade_date"], errors="coerce").dt.date
    out["expiry_date"] = pd.to_datetime(out["expiry_date"], errors="coerce").dt.date
    out["option_type"] = out["option_type"].astype(str).str.upper()
    out["strike"] = pd.to_numeric(out["strike"], errors="coerce").astype("Int64")
    for col in ["open", "high", "low", "close", "volume", "oi"]:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["timestamp_ist", "trade_date", "expiry_date", "option_type", "strike", "close"])
    out["strike"] = out["strike"].astype(int)
    sort_cols = [col for col in ["timestamp_ist", "expiry_date", "option_type", "strike"] if col in out.columns]
    return out.sort_values(sort_cols).reset_index(drop=True)


def normalize_spot_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    out["timestamp_ist"] = localize_ist(out["timestamp_ist"])
    for col in ["open", "high", "low", "close", "volume"]:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["timestamp_ist", "open", "high", "low", "close"])
    return out.sort_values("timestamp_ist").reset_index(drop=True)


@dataclass(frozen=True)
class LoaderConfig:
    duckdb_path: str = DEFAULT_DUCKDB_PATH
    spot_file: str = DEFAULT_SPOT_FILE
    options_dir: str = DEFAULT_OPTIONS_DIR
    import_mode: str = DEFAULT_IMPORT_MODE
    start_date: str | None = None
    end_date: str | None = None


class BacktestDataLoader:
    def __init__(self, config: LoaderConfig | None = None):
        self.config = config or LoaderConfig()
        # Use an isolated in-memory DuckDB session for each loader so concurrent
        # health checks and backtest requests do not contend on the shared catalog file.
        # The loader still reads the same Parquet-backed market cache through SQL views.
        connection_path = ":memory:" if self.config.import_mode == "views" else self.config.duckdb_path
        self.conn = duck_market_db.connect(connection_path)
        duck_market_db.init_sql_catalog(
            self.conn,
            Path(self.config.spot_file),
            Path(self.config.options_dir),
            self.config.import_mode,
        )
        self._spot_cache: dict[tuple[str, str, int], pd.DataFrame] = {}
        self._trade_date_cache: dict[str, pd.DataFrame] = {}
        self._expiry_cache: dict[tuple[str, str, str], pd.DataFrame] = {}
        self._contract_cache: dict[tuple[str, str, str, int, str, str], pd.DataFrame] = {}
        self._nearest_expiry_cache: dict[str, dt.date | None] = {}

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "BacktestDataLoader":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def load_spot(self, start: dt.date | str, end: dt.date | str, warmup_days: int = 10) -> pd.DataFrame:
        start_date = parse_iso_date(start)
        end_date = parse_iso_date(end)
        key = (start_date.isoformat(), end_date.isoformat(), int(warmup_days))
        cached = self._spot_cache.get(key)
        if cached is not None:
            return cached.copy()

        start_ts = dt.datetime.combine(start_date - dt.timedelta(days=warmup_days), dt.time.min)
        end_ts = dt.datetime.combine(end_date + dt.timedelta(days=1), dt.time.min)
        df = self.conn.execute(
            """
            SELECT timestamp_ist, open, high, low, close, volume
            FROM market.spot_1m
            WHERE timestamp_ist >= ? AND timestamp_ist < ?
            ORDER BY timestamp_ist
            """,
            [start_ts, end_ts],
        ).fetchdf()
        normalized = normalize_spot_frame(df)
        self._spot_cache[key] = normalized
        return normalized.copy()

    def get_expiries(self, start: dt.date | str, end: dt.date | str) -> list[dt.date]:
        start_date = parse_iso_date(start)
        end_date = parse_iso_date(end)
        rows = self.conn.execute(
            """
            SELECT DISTINCT expiry_date
            FROM market.option_1m
            WHERE trade_date >= ? AND trade_date <= ?
            ORDER BY expiry_date
            """,
            [start_date, end_date],
        ).fetchall()
        return [parse_iso_date(row[0]) for row in rows]

    def get_nearest_expiry(self, trade_date: dt.date | str) -> dt.date | None:
        day = parse_iso_date(trade_date)
        key = day.isoformat()
        if key in self._nearest_expiry_cache:
            return self._nearest_expiry_cache[key]
        row = self.conn.execute(
            """
            SELECT MIN(expiry_date)
            FROM market.option_1m
            WHERE trade_date = ? AND expiry_date >= ?
            """,
            [day, day],
        ).fetchone()
        expiry = parse_iso_date(row[0]) if row and row[0] is not None else None
        self._nearest_expiry_cache[key] = expiry
        return expiry

    def load_trade_date_options(self, trade_date: dt.date | str) -> pd.DataFrame:
        day = parse_iso_date(trade_date)
        key = day.isoformat()
        cached = self._trade_date_cache.get(key)
        if cached is not None:
            return cached.copy()
        df = self.conn.execute(
            """
            SELECT
              timestamp_ist, trade_date, expiry_date, option_type, strike,
              open, high, low, close, volume, oi, contract_symbol
            FROM market.option_1m
            WHERE trade_date = ?
            ORDER BY timestamp_ist, expiry_date, option_type, strike
            """,
            [day],
        ).fetchdf()
        normalized = normalize_option_frame(df)
        self._trade_date_cache[key] = normalized
        return normalized.copy()

    def load_expiry_range(self, expiry: dt.date | str, start: dt.date | str, end: dt.date | str) -> pd.DataFrame:
        expiry_date = parse_iso_date(expiry)
        start_date = parse_iso_date(start)
        end_date = parse_iso_date(end)
        key = (expiry_date.isoformat(), start_date.isoformat(), end_date.isoformat())
        cached = self._expiry_cache.get(key)
        if cached is not None:
            return cached.copy()
        df = self.conn.execute(
            """
            SELECT
              timestamp_ist, trade_date, expiry_date, option_type, strike,
              open, high, low, close, volume, oi, contract_symbol
            FROM market.option_1m
            WHERE expiry_date = ? AND trade_date >= ? AND trade_date <= ?
            ORDER BY timestamp_ist, option_type, strike
            """,
            [expiry_date, start_date, end_date],
        ).fetchdf()
        normalized = normalize_option_frame(df)
        self._expiry_cache[key] = normalized
        return normalized.copy()

    def query_options_by_manifest(self, manifest_df: pd.DataFrame) -> pd.DataFrame:
        if manifest_df.empty:
            return pd.DataFrame(
                columns=[
                    "timestamp_ist",
                    "trade_date",
                    "expiry_date",
                    "option_type",
                    "strike",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "oi",
                    "contract_symbol",
                ]
            )

        manifest = manifest_df.copy()
        required = ["trade_date", "expiry_date", "option_type", "strike", "from_ts", "to_ts"]
        missing = [col for col in required if col not in manifest.columns]
        if missing:
            raise ValueError(f"Manifest missing columns: {', '.join(missing)}")

        manifest["trade_date"] = pd.to_datetime(manifest["trade_date"], errors="coerce").dt.date
        manifest["expiry_date"] = pd.to_datetime(manifest["expiry_date"], errors="coerce").dt.date
        manifest["option_type"] = manifest["option_type"].astype(str).str.upper()
        manifest["strike"] = pd.to_numeric(manifest["strike"], errors="coerce").astype("Int64")
        manifest["from_ts"] = localize_ist(manifest["from_ts"])
        manifest["to_ts"] = localize_ist(manifest["to_ts"])
        manifest = manifest.dropna(subset=required)
        if manifest.empty:
            return pd.DataFrame()
        manifest["strike"] = manifest["strike"].astype(int)
        manifest = (
            manifest.groupby(["trade_date", "expiry_date", "option_type", "strike"], as_index=False)
            .agg({"from_ts": "min", "to_ts": "max"})
        )
        manifest["from_ts_sql"] = manifest["from_ts"].dt.tz_localize(None)
        manifest["to_ts_sql"] = manifest["to_ts"].dt.tz_localize(None)

        frames: list[pd.DataFrame] = []
        missing_rows: list[dict] = []

        for row in manifest[required + ["from_ts_sql", "to_ts_sql"]].drop_duplicates().itertuples(index=False):
            key = (
                row.trade_date.isoformat(),
                row.expiry_date.isoformat(),
                row.option_type,
                int(row.strike),
                pd.Timestamp(row.from_ts).isoformat(),
                pd.Timestamp(row.to_ts).isoformat(),
            )
            cached = self._contract_cache.get(key)
            if cached is not None:
                frames.append(cached.copy())
                continue
            missing_rows.append(
                {
                    "trade_date": row.trade_date,
                    "expiry_date": row.expiry_date,
                    "option_type": row.option_type,
                    "strike": int(row.strike),
                    "from_ts_sql": row.from_ts_sql,
                    "to_ts_sql": row.to_ts_sql,
                }
            )

        if missing_rows:
            missing_df = pd.DataFrame(missing_rows).drop_duplicates()
            missing_df["trade_date"] = pd.to_datetime(missing_df["trade_date"], errors="coerce").dt.date
            missing_df["expiry_date"] = pd.to_datetime(missing_df["expiry_date"], errors="coerce").dt.date
            missing_df["option_type"] = missing_df["option_type"].astype(str)
            missing_df["strike"] = pd.to_numeric(missing_df["strike"], errors="coerce").astype("Int64")
            missing_df["from_ts_sql"] = pd.to_datetime(missing_df["from_ts_sql"], errors="coerce")
            missing_df["to_ts_sql"] = pd.to_datetime(missing_df["to_ts_sql"], errors="coerce")
            missing_df = missing_df.dropna(subset=["trade_date", "expiry_date", "option_type", "strike", "from_ts_sql", "to_ts_sql"])
            missing_df["strike"] = missing_df["strike"].astype(int)
            if missing_df.empty:
                return normalize_option_frame(pd.concat(frames, ignore_index=True)) if frames else pd.DataFrame()
            self.conn.execute("DROP TABLE IF EXISTS manifest_requests")
            self.conn.execute(
                """
                CREATE TEMP TABLE manifest_requests (
                  trade_date DATE,
                  expiry_date DATE,
                  option_type VARCHAR,
                  strike INTEGER,
                  from_ts_sql TIMESTAMP,
                  to_ts_sql TIMESTAMP
                )
                """
            )
            self.conn.executemany(
                "INSERT INTO manifest_requests VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        row.trade_date,
                        row.expiry_date,
                        row.option_type,
                        int(row.strike),
                        row.from_ts_sql.to_pydatetime(),
                        row.to_ts_sql.to_pydatetime(),
                    )
                    for row in missing_df.itertuples(index=False)
                ],
            )
            try:
                queried = self.conn.execute(
                    """
                    SELECT DISTINCT
                      o.timestamp_ist,
                      o.trade_date,
                      o.expiry_date,
                      o.option_type,
                      o.strike,
                      o.open,
                      o.high,
                      o.low,
                      o.close,
                      o.volume,
                      o.oi,
                      o.contract_symbol,
                      m.from_ts_sql,
                      m.to_ts_sql
                    FROM market.option_1m o
                    INNER JOIN manifest_requests m
                      ON o.trade_date = m.trade_date
                     AND o.expiry_date = m.expiry_date
                     AND o.option_type = m.option_type
                     AND o.strike = m.strike
                     AND o.timestamp_ist >= m.from_ts_sql
                     AND o.timestamp_ist <= m.to_ts_sql
                    ORDER BY o.trade_date, o.expiry_date, o.option_type, o.strike, o.timestamp_ist
                    """
                ).fetchdf()
            finally:
                self.conn.execute("DROP TABLE IF EXISTS manifest_requests")

            if not queried.empty:
                grouped = queried.groupby(
                    ["trade_date", "expiry_date", "option_type", "strike", "from_ts_sql", "to_ts_sql"],
                    dropna=False,
                    sort=False,
                )
                for (trade_date, expiry_date, option_type, strike, from_ts_sql, to_ts_sql), group in grouped:
                    contract_df = normalize_option_frame(
                        group.drop(columns=["from_ts_sql", "to_ts_sql"], errors="ignore").reset_index(drop=True)
                    )
                    cache_key = (
                        pd.Timestamp(trade_date).date().isoformat(),
                        pd.Timestamp(expiry_date).date().isoformat(),
                        str(option_type),
                        int(strike),
                        pd.Timestamp(from_ts_sql).tz_localize("Asia/Kolkata").isoformat(),
                        pd.Timestamp(to_ts_sql).tz_localize("Asia/Kolkata").isoformat(),
                    )
                    self._contract_cache[cache_key] = contract_df
                    frames.append(contract_df.copy())

        if not frames:
            return pd.DataFrame()
        combined = pd.concat(frames, ignore_index=True)
        combined = combined.drop_duplicates(
            subset=["timestamp_ist", "trade_date", "expiry_date", "option_type", "strike"],
            keep="last",
        )
        return normalize_option_frame(combined)

    def load_contract_series(
        self,
        trade_date: dt.date | str,
        expiry_date: dt.date | str,
        option_type: str,
        strike: int,
        from_ts: pd.Timestamp | str,
        to_ts: pd.Timestamp | str,
    ) -> pd.DataFrame:
        manifest = pd.DataFrame(
            [
                {
                    "trade_date": parse_iso_date(trade_date),
                    "expiry_date": parse_iso_date(expiry_date),
                    "option_type": str(option_type).upper(),
                    "strike": int(strike),
                    "from_ts": pd.Timestamp(from_ts),
                    "to_ts": pd.Timestamp(to_ts),
                }
            ]
        )
        return self.query_options_by_manifest(manifest)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Shared DuckDB loader for backtests.")
    parser.add_argument("command", choices=["smoke"])
    parser.add_argument("--database", default=DEFAULT_DUCKDB_PATH)
    parser.add_argument("--spot-file", default=DEFAULT_SPOT_FILE)
    parser.add_argument("--options-dir", default=DEFAULT_OPTIONS_DIR)
    parser.add_argument("--mode", default=DEFAULT_IMPORT_MODE)
    parser.add_argument("--date", required=True)
    return parser.parse_args()


def smoke(config: LoaderConfig, trade_date: str) -> dict:
    with BacktestDataLoader(config) as loader:
        day = parse_iso_date(trade_date)
        expiry = loader.get_nearest_expiry(day)
        day_df = loader.load_trade_date_options(day)
        expiries = loader.get_expiries(day, day)
        return {
            "trade_date": day.isoformat(),
            "nearest_expiry": expiry.isoformat() if expiry else None,
            "day_rows": len(day_df),
            "available_expiries": [value.isoformat() for value in expiries[:10]],
        }


def main() -> None:
    args = parse_args()
    config = LoaderConfig(
        duckdb_path=args.database,
        spot_file=args.spot_file,
        options_dir=args.options_dir,
        import_mode=args.mode,
    )
    if args.command == "smoke":
        print(smoke(config, args.date))


if __name__ == "__main__":
    main()
