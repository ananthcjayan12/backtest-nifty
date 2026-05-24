#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pyarrow.dataset as ds

from backtest_data_loader import BacktestDataLoader, LoaderConfig


LOT_SIZE_NIFTY = 65
STRIKE_STEP = 50


@dataclass
class Trade:
    trade_date: str
    side: str
    entry_time: str
    exit_time: str
    expiry: str
    spot_entry: float
    short_strike: int
    long_strike: int
    short_entry: float
    long_entry: float
    short_exit: float
    long_exit: float
    credit: float
    gross_pnl_per_unit: float
    charges_per_unit: float
    brokerage_total: float
    stt_total: float
    exchange_txn_total: float
    sebi_total: float
    stamp_total: float
    gst_total: float
    total_charges: float
    pnl_per_unit: float
    pnl_lot: float
    exit_reason: str
    rolled: bool
    roll_count: int
    breakeven_armed: bool


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backtest intraday NIFTY credit spread strategy.")
    p.add_argument("--data-dir", default="data/processed/nifty_options_parquet")
    p.add_argument("--start-date", default="2024-10-01")
    p.add_argument("--end-date", default="2026-03-24")
    p.add_argument("--entry-start", default="09:45")
    p.add_argument("--entry-end", default="10:30")
    p.add_argument("--exit-time", default="15:15")
    p.add_argument("--short-otm", type=int, default=4)
    p.add_argument("--long-otm", type=int, default=8)
    p.add_argument("--profit-target-pct-credit", type=float, default=0.5)
    p.add_argument("--stop-loss-pct-credit", type=float, default=0.5)
    p.add_argument("--brokerage-per-order", type=float, default=20.0)
    p.add_argument("--exchange-txn-rate", type=float, default=0.0003553)
    p.add_argument("--sebi-rate", type=float, default=0.000001)
    p.add_argument("--stamp-duty-rate", type=float, default=0.00003)
    p.add_argument("--gst-rate", type=float, default=0.18)
    p.add_argument("--slippage-per-unit", type=float, default=0.0)
    p.add_argument("--breakeven-trigger-pct-credit", type=float, default=0.0)
    p.add_argument("--min-entry-credit", type=float, default=0.0)
    p.add_argument("--max-entry-credit", type=float, default=0.0)
    p.add_argument("--min-dte", type=int, default=0)
    p.add_argument("--max-dte", type=int, default=999)
    p.add_argument("--credit-side-mode", choices=["both", "bull_put", "bear_call"], default="both")
    p.add_argument("--enable-roll", action="store_true")
    p.add_argument("--max-rolls", type=int, default=1)
    p.add_argument("--roll-trigger-pct-credit", type=float, default=0.75)
    p.add_argument("--roll-distance-strikes", type=int, default=1)
    p.add_argument("--num-lots", type=int, default=1)
    p.add_argument("--lot-size", type=int, default=None)
    p.add_argument(
        "--spot-file",
        default="data/processed/nifty_spot_1min.parquet",
        help="Optional 1-minute NIFTY spot/futures CSV or parquet for entry signals.",
    )
    p.add_argument(
        "--date-cache-dir",
        default="data/cache/nifty_options_by_trade_date",
        help="Date-partitioned cache used for fast day-level backtests.",
    )
    p.add_argument(
        "--rebuild-date-cache",
        action="store_true",
        help="Rebuild the date-partitioned cache before running.",
    )
    p.add_argument(
        "--signal-scope",
        choices=["spot", "all-expiries", "nearest-expiry"],
        default="all-expiries",
        help="Use real spot/futures signal, original all-expiry synthetic signal, or nearest-expiry synthetic signal.",
    )
    p.add_argument(
        "--expiry-day-mode",
        choices=["all", "exclude", "only"],
        default="all",
        help="Trade all days, exclude expiry days, or trade only expiry days.",
    )
    p.add_argument("--out-trades", default="data/sample/backtest_trades.csv")
    p.add_argument("--out-summary", default="data/sample/backtest_summary.json")
    return p.parse_args()


def build_loader(args: argparse.Namespace) -> BacktestDataLoader:
    return BacktestDataLoader(
        LoaderConfig(
            start_date=args.start_date,
            end_date=args.end_date,
        )
    )


def should_trade_for_expiry_mode(day: dt.date, expiry: dt.date, args: argparse.Namespace) -> bool:
    mode = getattr(args, "expiry_day_mode", "all")
    is_expiry_day = day == expiry
    if mode == "exclude":
        return not is_expiry_day
    if mode == "only":
        return is_expiry_day
    return True


def load_expiry_segment_frame(dataset: ds.Dataset, expiry: dt.date, start: dt.date, end: dt.date) -> pd.DataFrame:
    start_ts = pd.Timestamp(start, tz="Asia/Kolkata")
    end_ts = pd.Timestamp(end + dt.timedelta(days=1), tz="Asia/Kolkata")
    table = dataset.to_table(
        filter=(
            (ds.field("expiry_date") == expiry.isoformat())
            & (ds.field("timestamp_ist") >= start_ts)
            & (ds.field("timestamp_ist") < end_ts)
        ),
        columns=["timestamp_ist", "expiry_date", "option_type", "strike", "open", "high", "low", "close"],
    )
    df = table.to_pandas()
    if df.empty:
        return df
    df["timestamp_ist"] = pd.to_datetime(df["timestamp_ist"])
    df["trade_date"] = df["timestamp_ist"].dt.date
    df["expiry_date"] = pd.to_datetime(df["expiry_date"]).dt.date
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["open"] = pd.to_numeric(df["open"], errors="coerce")
    df["high"] = pd.to_numeric(df["high"], errors="coerce")
    df["low"] = pd.to_numeric(df["low"], errors="coerce")
    df = df.dropna(subset=["close"])
    return df


class FastParquetBacktestDataLoader:
    """Small direct-Parquet loader used by the API hot path.

    It exposes the same methods as BacktestDataLoader, but avoids creating a
    DuckDB catalog/export slice for every credit-spread run.
    """

    def __init__(self, args: argparse.Namespace):
        self.data_dir = Path(args.data_dir)
        self.spot_file = Path(args.spot_file)
        self.dataset = ds.dataset(self.data_dir, format="parquet", partitioning="hive")
        self._expiries = self._discover_expiries()
        self._spot_cache: dict[tuple[str, str, int], pd.DataFrame] = {}
        self._trade_date_cache: dict[str, pd.DataFrame] = {}
        self._expiry_cache: dict[tuple[str, str, str], pd.DataFrame] = {}
        self._manifest_cache: dict[tuple[str, str, str, tuple[int, ...], str, str], pd.DataFrame] = {}

    def __enter__(self) -> "FastParquetBacktestDataLoader":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def close(self) -> None:
        return None

    def _discover_expiries(self) -> list[dt.date]:
        expiries = []
        for path in self.data_dir.glob("expiry_date=*"):
            value = path.name.split("=", 1)[-1]
            try:
                expiries.append(dt.date.fromisoformat(value))
            except ValueError:
                continue
        return sorted(set(expiries))

    @staticmethod
    def _normalize_options(df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return df
        out = df.copy()
        out["timestamp_ist"] = pd.to_datetime(out["timestamp_ist"])
        if out["timestamp_ist"].dt.tz is None:
            out["timestamp_ist"] = out["timestamp_ist"].dt.tz_localize("Asia/Kolkata")
        else:
            out["timestamp_ist"] = out["timestamp_ist"].dt.tz_convert("Asia/Kolkata")
        if "trade_date" not in out.columns:
            out["trade_date"] = out["timestamp_ist"].dt.date
        else:
            out["trade_date"] = pd.to_datetime(out["trade_date"], errors="coerce").dt.date
        out["expiry_date"] = pd.to_datetime(out["expiry_date"], errors="coerce").dt.date
        out["option_type"] = out["option_type"].astype(str).str.upper()
        out["strike"] = pd.to_numeric(out["strike"], errors="coerce").astype("Int64")
        for col in ["open", "high", "low", "close", "volume", "oi"]:
            if col in out.columns:
                out[col] = pd.to_numeric(out[col], errors="coerce")
        out = out.dropna(subset=["timestamp_ist", "trade_date", "expiry_date", "option_type", "strike", "close"])
        out["strike"] = out["strike"].astype(int)
        return out.sort_values(["timestamp_ist", "expiry_date", "option_type", "strike"]).reset_index(drop=True)

    @staticmethod
    def _empty_options() -> pd.DataFrame:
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

    def load_spot(self, start: dt.date | str, end: dt.date | str, warmup_days: int = 10) -> pd.DataFrame:
        start_date = dt.date.fromisoformat(str(start)) if not isinstance(start, dt.date) else start
        end_date = dt.date.fromisoformat(str(end)) if not isinstance(end, dt.date) else end
        key = (start_date.isoformat(), end_date.isoformat(), int(warmup_days))
        cached = self._spot_cache.get(key)
        if cached is not None:
            return cached.copy()
        spot = pd.read_parquet(self.spot_file) if self.spot_file.suffix.lower() in {".parquet", ".pq"} else pd.read_csv(self.spot_file)
        lower_cols = {str(col).lower().strip(): col for col in spot.columns}
        ts_col = lower_cols.get("timestamp_ist") or lower_cols.get("timestamp") or lower_cols.get("datetime")
        if ts_col is None:
            raise SystemExit("Spot file needs timestamp_ist, timestamp, or datetime column.")
        ts = pd.to_datetime(spot[ts_col], errors="coerce")
        if ts.dt.tz is None:
            ts = ts.dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
        else:
            ts = ts.dt.tz_convert("Asia/Kolkata")
        out = pd.DataFrame(
            {
                "timestamp_ist": ts,
                "open": pd.to_numeric(spot[lower_cols["open"]], errors="coerce"),
                "high": pd.to_numeric(spot[lower_cols["high"]], errors="coerce"),
                "low": pd.to_numeric(spot[lower_cols["low"]], errors="coerce"),
                "close": pd.to_numeric(spot[lower_cols["close"]], errors="coerce"),
            }
        )
        if "volume" in lower_cols:
            out["volume"] = pd.to_numeric(spot[lower_cols["volume"]], errors="coerce").fillna(0)
        start_ts = pd.Timestamp(start_date - dt.timedelta(days=warmup_days), tz="Asia/Kolkata")
        end_ts = pd.Timestamp(end_date + dt.timedelta(days=1), tz="Asia/Kolkata")
        out = out[(out["timestamp_ist"] >= start_ts) & (out["timestamp_ist"] < end_ts)].dropna()
        out = out.sort_values("timestamp_ist").reset_index(drop=True)
        self._spot_cache[key] = out
        return out.copy()

    def get_expiries(self, start: dt.date | str, end: dt.date | str) -> list[dt.date]:
        start_date = dt.date.fromisoformat(str(start)) if not isinstance(start, dt.date) else start
        end_date = dt.date.fromisoformat(str(end)) if not isinstance(end, dt.date) else end
        return [expiry for expiry in self._expiries if start_date <= expiry <= end_date]

    def get_nearest_expiry(self, trade_date: dt.date | str) -> dt.date | None:
        day = dt.date.fromisoformat(str(trade_date)) if not isinstance(trade_date, dt.date) else trade_date
        for expiry in self._expiries:
            if expiry >= day:
                return expiry
        return None

    def load_trade_date_options(self, trade_date: dt.date | str) -> pd.DataFrame:
        day = dt.date.fromisoformat(str(trade_date)) if not isinstance(trade_date, dt.date) else trade_date
        key = day.isoformat()
        cached = self._trade_date_cache.get(key)
        if cached is not None:
            return cached.copy()
        start_ts = pd.Timestamp(day, tz="Asia/Kolkata")
        end_ts = pd.Timestamp(day + dt.timedelta(days=1), tz="Asia/Kolkata")
        table = self.dataset.to_table(
            filter=(ds.field("timestamp_ist") >= start_ts) & (ds.field("timestamp_ist") < end_ts),
            columns=[
                "timestamp_ist",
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
            ],
        )
        out = self._normalize_options(table.to_pandas())
        self._trade_date_cache[key] = out
        return out.copy()

    def load_expiry_range(self, expiry: dt.date | str, start: dt.date | str, end: dt.date | str) -> pd.DataFrame:
        expiry_date = dt.date.fromisoformat(str(expiry)) if not isinstance(expiry, dt.date) else expiry
        start_date = dt.date.fromisoformat(str(start)) if not isinstance(start, dt.date) else start
        end_date = dt.date.fromisoformat(str(end)) if not isinstance(end, dt.date) else end
        key = (expiry_date.isoformat(), start_date.isoformat(), end_date.isoformat())
        cached = self._expiry_cache.get(key)
        if cached is not None:
            return cached.copy()
        out = load_expiry_segment_frame(self.dataset, expiry_date, start_date, end_date)
        out = self._normalize_options(out) if not out.empty else self._empty_options()
        self._expiry_cache[key] = out
        return out.copy()

    def query_options_by_manifest(self, manifest_df: pd.DataFrame) -> pd.DataFrame:
        if manifest_df.empty:
            return self._empty_options()
        manifest = manifest_df.copy()
        manifest["trade_date"] = pd.to_datetime(manifest["trade_date"], errors="coerce").dt.date
        manifest["expiry_date"] = pd.to_datetime(manifest["expiry_date"], errors="coerce").dt.date
        manifest["option_type"] = manifest["option_type"].astype(str).str.upper()
        manifest["strike"] = pd.to_numeric(manifest["strike"], errors="coerce").astype("Int64")
        manifest["from_ts"] = pd.to_datetime(manifest["from_ts"], errors="coerce")
        manifest["to_ts"] = pd.to_datetime(manifest["to_ts"], errors="coerce")
        manifest = manifest.dropna(subset=["trade_date", "expiry_date", "option_type", "strike", "from_ts", "to_ts"])
        if manifest.empty:
            return self._empty_options()
        manifest["strike"] = manifest["strike"].astype(int)

        frames: list[pd.DataFrame] = []
        group_cols = ["trade_date", "expiry_date", "option_type", "from_ts", "to_ts"]
        for group_key, group in manifest.groupby(group_cols, sort=False, dropna=False):
            trade_date, expiry_date, option_type, from_ts, to_ts = group_key
            strikes = tuple(sorted({int(value) for value in group["strike"].dropna()}))
            if not strikes:
                continue
            if from_ts.tzinfo is None:
                from_ts = from_ts.tz_localize("Asia/Kolkata")
            if to_ts.tzinfo is None:
                to_ts = to_ts.tz_localize("Asia/Kolkata")
            cache_key = (trade_date.isoformat(), expiry_date.isoformat(), option_type, strikes, from_ts.isoformat(), to_ts.isoformat())
            cached = self._manifest_cache.get(cache_key)
            if cached is not None:
                frames.append(cached.copy())
                continue
            table = self.dataset.to_table(
                filter=(
                    (ds.field("expiry_date") == expiry_date.isoformat())
                    & (ds.field("option_type") == option_type)
                    & (ds.field("strike").isin(list(strikes)))
                    & (ds.field("timestamp_ist") >= from_ts)
                    & (ds.field("timestamp_ist") <= to_ts)
                ),
                columns=[
                    "timestamp_ist",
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
                ],
            )
            out = self._normalize_options(table.to_pandas())
            self._manifest_cache[cache_key] = out
            frames.append(out.copy())
        if not frames:
            return self._empty_options()
        return self._normalize_options(pd.concat(frames, ignore_index=True)).drop_duplicates(
            subset=["timestamp_ist", "trade_date", "expiry_date", "option_type", "strike"],
            keep="last",
        )


def estimate_spot_series(df: pd.DataFrame) -> pd.DataFrame:
    c = df[df["option_type"] == "CE"][["timestamp_ist", "strike", "close"]].rename(columns={"close": "ce"})
    p = df[df["option_type"] == "PE"][["timestamp_ist", "strike", "close"]].rename(columns={"close": "pe"})
    m = c.merge(p, on=["timestamp_ist", "strike"], how="inner")
    m["spot_est"] = m["strike"] + (m["ce"] - m["pe"])
    s = m.groupby("timestamp_ist", as_index=False)["spot_est"].median()
    s = s.sort_values("timestamp_ist")
    s["trade_date"] = s["timestamp_ist"].dt.date
    return s


def add_signal_indicators(ohlc: pd.DataFrame) -> pd.DataFrame:
    ohlc = ohlc.copy()
    ohlc["trade_date"] = ohlc.index.date
    ohlc["ema20"] = ohlc.groupby("trade_date")["close"].transform(lambda x: x.ewm(span=20, adjust=False).mean())

    typical = (ohlc["high"] + ohlc["low"] + ohlc["close"]) / 3.0
    if "volume" in ohlc.columns and ohlc["volume"].fillna(0).gt(0).any():
        volume = ohlc["volume"].fillna(0)
        cum_pv = (typical * volume).groupby(ohlc["trade_date"]).cumsum()
        cum_v = volume.groupby(ohlc["trade_date"]).cumsum()
        ohlc["vwap"] = cum_pv / cum_v.replace(0, pd.NA)
        ohlc["vwap"] = ohlc["vwap"].ffill()
    else:
        ohlc["cum_pv"] = typical.groupby(ohlc["trade_date"]).cumsum()
        ohlc["cum_v"] = ohlc.groupby("trade_date").cumcount() + 1
        ohlc["vwap"] = ohlc["cum_pv"] / ohlc["cum_v"]

    day_ohlc = ohlc.groupby("trade_date").agg({"high": "max", "low": "min", "close": "last"})
    pivots = ((day_ohlc["high"] + day_ohlc["low"] + day_ohlc["close"]) / 3.0).shift(1)
    ohlc["pivot"] = ohlc["trade_date"].map(pivots)
    return ohlc.dropna(subset=["pivot"])


def build_5m_signals(spot: pd.DataFrame) -> pd.DataFrame:
    tmp = spot.set_index("timestamp_ist")[["spot_est"]].sort_index()
    # Timestamps in FYERS 1-minute history represent candle starts. Label the
    # 5-minute signal at the first moment after the bar is complete.
    ohlc = tmp["spot_est"].resample("5min", label="right", closed="left").ohlc().dropna()
    return add_signal_indicators(ohlc)


def build_spot_signals_from_frame(spot: pd.DataFrame, start: dt.date, end: dt.date) -> pd.DataFrame:
    out = spot.copy()
    out["timestamp_ist"] = pd.to_datetime(out["timestamp_ist"])
    start_ts = pd.Timestamp(start - dt.timedelta(days=10), tz="Asia/Kolkata")
    end_ts = pd.Timestamp(end + dt.timedelta(days=1), tz="Asia/Kolkata")
    out = out[(out["timestamp_ist"] >= start_ts) & (out["timestamp_ist"] < end_ts)]
    out = out.dropna(subset=["open", "high", "low", "close"]).sort_values("timestamp_ist")

    aggregations = {"open": "first", "high": "max", "low": "min", "close": "last"}
    if "volume" in out.columns:
        aggregations["volume"] = "sum"
    # Avoid lookahead: a signal from 09:15-09:19 can only be traded from 09:20.
    ohlc = out.set_index("timestamp_ist").resample("5min", label="right", closed="left").agg(aggregations).dropna()
    signals = add_signal_indicators(ohlc)
    return signals[(signals.index.date >= start) & (signals.index.date <= end)]


def load_spot_signals(spot_file: Path, start: dt.date, end: dt.date) -> pd.DataFrame:
    if spot_file.suffix.lower() in {".parquet", ".pq"}:
        spot = pd.read_parquet(spot_file)
    else:
        spot = pd.read_csv(spot_file)

    lower_cols = {c.lower().strip(): c for c in spot.columns}
    if "timestamp_ist" in lower_cols:
        ts = pd.to_datetime(spot[lower_cols["timestamp_ist"]])
    elif "timestamp" in lower_cols:
        ts = pd.to_datetime(spot[lower_cols["timestamp"]])
    elif "datetime" in lower_cols:
        ts = pd.to_datetime(spot[lower_cols["datetime"]])
    elif "date" in lower_cols and "time" in lower_cols:
        ts = pd.to_datetime(spot[lower_cols["date"]].astype(str) + " " + spot[lower_cols["time"]].astype(str))
    elif "date" in lower_cols:
        ts = pd.to_datetime(spot[lower_cols["date"]])
    else:
        raise SystemExit("Spot file needs timestamp_ist, timestamp, datetime, date, or date+time columns.")

    if ts.dt.tz is None:
        ts = ts.dt.tz_localize("Asia/Kolkata")
    else:
        ts = ts.dt.tz_convert("Asia/Kolkata")

    required = ["open", "high", "low", "close"]
    missing = [c for c in required if c not in lower_cols]
    if missing:
        raise SystemExit(f"Spot file missing columns: {', '.join(missing)}")

    out = pd.DataFrame(
        {
            "timestamp_ist": ts,
            "open": pd.to_numeric(spot[lower_cols["open"]], errors="coerce"),
            "high": pd.to_numeric(spot[lower_cols["high"]], errors="coerce"),
            "low": pd.to_numeric(spot[lower_cols["low"]], errors="coerce"),
            "close": pd.to_numeric(spot[lower_cols["close"]], errors="coerce"),
        }
    )
    if "volume" in lower_cols:
        out["volume"] = pd.to_numeric(spot[lower_cols["volume"]], errors="coerce").fillna(0)
    return build_spot_signals_from_frame(out, start, end)


def get_price(chain: pd.DataFrame, ts: pd.Timestamp, strike: int, opt_type: str, price_col: str = "close") -> float | None:
    x = chain[(chain["option_type"] == opt_type) & (chain["strike"] == strike) & (chain["timestamp_ist"] >= ts)]
    if x.empty:
        return None
    row = x.iloc[0]
    if (row["timestamp_ist"] - ts) > pd.Timedelta(minutes=2):
        return None
    return float(row[price_col])


def apply_slippage(price: float, action: str, slippage_per_unit: float) -> float:
    if action == "buy":
        return price + slippage_per_unit
    return max(0.0, price - slippage_per_unit)


def stt_sell_rate(trade_ts: pd.Timestamp) -> float:
    cutoff = pd.Timestamp("2026-04-01", tz="Asia/Kolkata")
    return 0.0015 if trade_ts >= cutoff else 0.001


def round_rupee(value: float) -> float:
    return float(math.floor(value + 0.5))


def charge_breakdown(executions: list[dict], args: argparse.Namespace) -> dict:
    brokerage = 0.0
    stt = 0.0
    exchange_txn = 0.0
    sebi = 0.0
    stamp = 0.0

    for ex in executions:
        turnover = ex["price"] * ex["qty"]
        brokerage += args.brokerage_per_order
        exchange_txn += turnover * args.exchange_txn_rate
        sebi += turnover * args.sebi_rate
        if ex["action"] == "buy":
            stamp += turnover * args.stamp_duty_rate
        else:
            stt += round_rupee(turnover * stt_sell_rate(ex["ts"]))

    gst = args.gst_rate * (brokerage + exchange_txn + sebi)
    total = brokerage + stt + exchange_txn + sebi + stamp + gst
    return {
        "brokerage_total": brokerage,
        "stt_total": stt,
        "exchange_txn_total": exchange_txn,
        "sebi_total": sebi,
        "stamp_total": stamp,
        "gst_total": gst,
        "total_charges": total,
    }


def build_leg_price_frame(chain: pd.DataFrame, short_strike: int, long_strike: int) -> pd.DataFrame:
    short_px = chain[chain["strike"] == short_strike][["timestamp_ist", "open", "high", "low", "close"]].rename(
        columns={"open": "short_open", "high": "short_high", "low": "short_low", "close": "short_px"}
    )
    long_px = chain[chain["strike"] == long_strike][["timestamp_ist", "open", "high", "low", "close"]].rename(
        columns={"open": "long_open", "high": "long_high", "low": "long_low", "close": "long_px"}
    )
    return short_px.merge(long_px, on="timestamp_ist", how="inner").sort_values("timestamp_ist")


def spread_mark(row: pd.Series, mode: str, slippage_per_unit: float) -> tuple[float, float]:
    if mode == "open":
        short_price = apply_slippage(float(row["short_open"]), "buy", slippage_per_unit)
        long_price = apply_slippage(float(row["long_open"]), "sell", slippage_per_unit)
    elif mode == "close":
        short_price = apply_slippage(float(row["short_px"]), "buy", slippage_per_unit)
        long_price = apply_slippage(float(row["long_px"]), "sell", slippage_per_unit)
    elif mode == "adverse":
        short_price = apply_slippage(float(row["short_high"]), "buy", slippage_per_unit)
        long_price = apply_slippage(float(row["long_low"]), "sell", slippage_per_unit)
    elif mode == "favorable":
        short_price = apply_slippage(float(row["short_low"]), "buy", slippage_per_unit)
        long_price = apply_slippage(float(row["long_high"]), "sell", slippage_per_unit)
    else:
        short_price = apply_slippage(float(row["short_px"]), "buy", slippage_per_unit)
        long_price = apply_slippage(float(row["long_px"]), "sell", slippage_per_unit)
    return short_price, long_price


def debit_from_mark(row: pd.Series, mode: str) -> float:
    if mode == "open":
        return max(0.0, float(row["short_open"]) - float(row["long_open"]))
    if mode == "close":
        return max(0.0, float(row["short_px"]) - float(row["long_px"]))
    if mode == "adverse":
        return max(0.0, float(row["short_high"]) - float(row["long_low"]))
    if mode == "favorable":
        return max(0.0, float(row["short_low"]) - float(row["long_high"]))
    raise ValueError(f"Unsupported debit mode: {mode}")


def spread_mark_at_debit(row: pd.Series, debit: float, slippage_per_unit: float) -> tuple[float, float]:
    open_short, open_long = spread_mark(row, "open", slippage_per_unit)
    open_debit = max(0.0, open_short - open_long)
    adjusted_short = max(0.0, open_short + (float(debit) - open_debit))
    return adjusted_short, open_long


def get_next_leg_credit(
    chain: pd.DataFrame,
    ts: pd.Timestamp,
    short_strike: int,
    long_strike: int,
    opt_type: str,
    args: argparse.Namespace,
) -> tuple[float | None, float | None, pd.Timestamp | None]:
    # Neutral entry rule: use the next available 1-minute candle open for both legs.
    short_entry_raw = get_price(chain, ts, short_strike, opt_type, "open")
    long_entry_raw = get_price(chain, ts, long_strike, opt_type, "open")
    if short_entry_raw is None or long_entry_raw is None:
        return None, None, None

    short_ts_df = chain[
        (chain["option_type"] == opt_type) & (chain["strike"] == short_strike) & (chain["timestamp_ist"] >= ts)
    ]
    long_ts_df = chain[
        (chain["option_type"] == opt_type) & (chain["strike"] == long_strike) & (chain["timestamp_ist"] >= ts)
    ]
    if short_ts_df.empty or long_ts_df.empty:
        return None, None, None
    actual_ts = max(short_ts_df.iloc[0]["timestamp_ist"], long_ts_df.iloc[0]["timestamp_ist"])

    short_entry = apply_slippage(short_entry_raw, "sell", args.slippage_per_unit)
    long_entry = apply_slippage(long_entry_raw, "buy", args.slippage_per_unit)
    return short_entry, long_entry, actual_ts


@dataclass
class CreditSpreadSetup:
    trade_date: dt.date
    expiry: dt.date
    side: str
    option_type: str
    entry_ts: pd.Timestamp
    spot_entry: float
    short_strike: int
    long_strike: int


def resolve_credit_spread_setup(
    day_sig: pd.DataFrame,
    trade_date: dt.date,
    expiry: dt.date,
    args: argparse.Namespace,
) -> CreditSpreadSetup | None:
    dte = (expiry - trade_date).days
    if dte < int(getattr(args, "min_dte", 0)) or dte > int(getattr(args, "max_dte", 999)):
        return None

    entry_start = pd.to_datetime(args.entry_start).time()
    entry_end = pd.to_datetime(args.entry_end).time()
    window = day_sig[(day_sig.index.time >= entry_start) & (day_sig.index.time <= entry_end)]
    if window.empty:
        return None

    signal_row = None
    side = None
    for ts, r in window.iterrows():
        bull = (r["close"] > r["pivot"]) and (r["close"] > r["ema20"]) and (r["close"] > r["vwap"]) and (r["close"] > r["open"])
        bear = (r["close"] < r["pivot"]) and (r["close"] < r["ema20"]) and (r["close"] < r["vwap"]) and (r["close"] < r["open"])
        if bull:
            signal_row, side = r, "bull_put"
            entry_ts = ts
            break
        if bear:
            signal_row, side = r, "bear_call"
            entry_ts = ts
            break
    if signal_row is None:
        return None
    side_mode = str(getattr(args, "credit_side_mode", "both") or "both").lower()
    if side_mode != "both" and side != side_mode:
        return None

    spot_entry = float(signal_row["close"])
    atm = int(round(spot_entry / STRIKE_STEP) * STRIKE_STEP)
    if side == "bull_put":
        short_strike = atm - args.short_otm * STRIKE_STEP
        long_strike = atm - args.long_otm * STRIKE_STEP
        option_type = "PE"
    else:
        short_strike = atm + args.short_otm * STRIKE_STEP
        long_strike = atm + args.long_otm * STRIKE_STEP
        option_type = "CE"

    return CreditSpreadSetup(
        trade_date=trade_date,
        expiry=expiry,
        side=side,
        option_type=option_type,
        entry_ts=entry_ts,
        spot_entry=spot_entry,
        short_strike=short_strike,
        long_strike=long_strike,
    )


def build_credit_spread_manifest(setup: CreditSpreadSetup, args: argparse.Namespace) -> pd.DataFrame:
    exit_time = pd.to_datetime(args.exit_time).time()
    to_ts = pd.Timestamp.combine(setup.trade_date, exit_time).tz_localize("Asia/Kolkata")
    rows = []
    shift = args.roll_distance_strikes * STRIKE_STEP
    for roll_idx in range(max(0, int(args.max_rolls)) + 1):
        offset = roll_idx * shift
        if setup.side == "bull_put":
            short_strike = setup.short_strike - offset
            long_strike = setup.long_strike - offset
        else:
            short_strike = setup.short_strike + offset
            long_strike = setup.long_strike + offset
        for strike in [short_strike, long_strike]:
            rows.append(
                {
                    "trade_date": setup.trade_date,
                    "expiry_date": setup.expiry,
                    "option_type": setup.option_type,
                    "strike": strike,
                    "from_ts": setup.entry_ts,
                    "to_ts": to_ts,
                }
            )
    return pd.DataFrame(rows).drop_duplicates()


def simulate_credit_spread(chain: pd.DataFrame, setup: CreditSpreadSetup, args: argparse.Namespace) -> list[Trade]:
    trades: list[Trade] = []
    num_lots = max(1, int(getattr(args, "num_lots", 1)))
    explicit_lot_size = getattr(args, "lot_size", None)
    lot_size = int(explicit_lot_size) if explicit_lot_size else num_lots * LOT_SIZE_NIFTY
    exit_time = pd.to_datetime(args.exit_time).time()
    chain = chain.sort_values("timestamp_ist")
    if chain.empty:
        return trades

    short_entry, long_entry, actual_entry_ts = get_next_leg_credit(
        chain, setup.entry_ts, setup.short_strike, setup.long_strike, setup.option_type, args
    )
    if short_entry is None or long_entry is None or actual_entry_ts is None:
        return trades
    credit = short_entry - long_entry
    if credit <= 0:
        return trades
    min_entry_credit = float(getattr(args, "min_entry_credit", 0.0) or 0.0)
    max_entry_credit = float(getattr(args, "max_entry_credit", 0.0) or 0.0)
    if credit < min_entry_credit:
        return trades
    if max_entry_credit > 0 and credit > max_entry_credit:
        return trades

    executions = [
        {"ts": actual_entry_ts, "action": "sell", "price": short_entry, "qty": lot_size, "leg": "short"},
        {"ts": actual_entry_ts, "action": "buy", "price": long_entry, "qty": lot_size, "leg": "long"},
    ]

    spread = chain[
        (chain["option_type"] == setup.option_type)
        & (chain["timestamp_ist"] >= actual_entry_ts)
        & (chain["timestamp_ist"].dt.time <= exit_time)
    ]
    if spread.empty:
        return trades

    current_short_strike = setup.short_strike
    current_long_strike = setup.long_strike
    current_credit = credit
    total_credit_collected = credit
    realized_gross_per_unit = 0.0
    rolled = False
    roll_count = 0
    breakeven_armed = False

    px = build_leg_price_frame(spread, current_short_strike, current_long_strike)
    if px.empty:
        return trades

    exit_reason = "time_exit"
    exit_row = px.iloc[-1]
    exit_mark_mode = "open"
    exit_debit_override: float | None = None
    manual_exit_prices: tuple[float, float] | None = None
    rows = list(px.iterrows())
    idx = 0
    while idx < len(rows):
        row = rows[idx][1]
        open_debit = debit_from_mark(row, "open")
        favorable_debit = debit_from_mark(row, "favorable")
        adverse_debit = debit_from_mark(row, "adverse")
        close_debit = debit_from_mark(row, "close")

        target = args.profit_target_pct_credit * total_credit_collected
        stop = args.stop_loss_pct_credit * total_credit_collected
        roll_stop = args.roll_trigger_pct_credit * total_credit_collected
        breakeven_trigger = args.breakeven_trigger_pct_credit * total_credit_collected

        target_debit = max(0.0, current_credit + realized_gross_per_unit - target)
        stop_debit = max(0.0, current_credit + realized_gross_per_unit + stop)
        breakeven_debit = max(0.0, current_credit + realized_gross_per_unit)

        active_events: list[tuple[str, float]] = []
        if breakeven_armed and adverse_debit >= breakeven_debit:
            active_events.append(("breakeven_stop", breakeven_debit))
        if adverse_debit >= stop_debit:
            active_events.append(("stop_loss", stop_debit))
        if favorable_debit <= target_debit:
            active_events.append(("profit_target", target_debit))

        if active_events:
            active_events.sort(key=lambda item: (abs(item[1] - open_debit), 0 if item[0] != "profit_target" else 1))
            exit_reason, exit_debit_override = active_events[0]
            exit_row = row
            exit_mark_mode = "trigger"
            break

        close_gross_per_unit = realized_gross_per_unit + (current_credit - close_debit)
        if args.breakeven_trigger_pct_credit > 0 and close_gross_per_unit >= breakeven_trigger:
            breakeven_armed = True

        if (
            args.enable_roll
            and roll_count < args.max_rolls
            and close_gross_per_unit <= -roll_stop
        ):
            next_index = idx + 1
            if next_index >= len(rows):
                exit_row = row
                exit_reason = "roll_unavailable"
                exit_mark_mode = "close"
                break

            next_row = rows[next_index][1]
            close_short, close_long = spread_mark(next_row, "open", args.slippage_per_unit)
            shift = args.roll_distance_strikes * STRIKE_STEP
            if setup.side == "bull_put":
                next_short = current_short_strike - shift
                next_long = current_long_strike - shift
            else:
                next_short = current_short_strike + shift
                next_long = current_long_strike + shift

            next_short_entry, next_long_entry, next_ts = get_next_leg_credit(
                chain, next_row["timestamp_ist"], next_short, next_long, setup.option_type, args
            )
            if next_short_entry is None or next_long_entry is None or next_ts is None:
                manual_exit_prices = (close_short, close_long)
                exit_row = next_row
                exit_reason = "roll_unavailable"
                exit_mark_mode = "manual"
                break

            next_credit = next_short_entry - next_long_entry
            if next_credit <= 0:
                manual_exit_prices = (close_short, close_long)
                exit_row = next_row
                exit_reason = "roll_no_credit"
                exit_mark_mode = "manual"
                break

            realized_gross_per_unit += current_credit - (close_short - close_long)
            executions.extend(
                [
                    {
                        "ts": next_row["timestamp_ist"],
                        "action": "buy",
                        "price": close_short,
                        "qty": lot_size,
                        "leg": "short_close_roll",
                    },
                    {
                        "ts": next_row["timestamp_ist"],
                        "action": "sell",
                        "price": close_long,
                        "qty": lot_size,
                        "leg": "long_close_roll",
                    },
                    {
                        "ts": next_ts,
                        "action": "sell",
                        "price": next_short_entry,
                        "qty": lot_size,
                        "leg": "short_open_roll",
                    },
                    {
                        "ts": next_ts,
                        "action": "buy",
                        "price": next_long_entry,
                        "qty": lot_size,
                        "leg": "long_open_roll",
                    },
                ]
            )
            current_short_strike = next_short
            current_long_strike = next_long
            current_credit = next_credit
            total_credit_collected += next_credit
            roll_count += 1
            rolled = True
            breakeven_armed = False
            px = build_leg_price_frame(
                spread[spread["timestamp_ist"] >= next_ts], current_short_strike, current_long_strike
            )
            rows = list(px.iterrows())
            if not rows:
                exit_row = next_row
                exit_reason = "roll_empty_series"
                exit_mark_mode = "close"
                break
            idx = 0
            continue

        idx += 1

    if manual_exit_prices is not None:
        short_exit, long_exit = manual_exit_prices
    elif exit_mark_mode == "trigger" and exit_debit_override is not None:
        short_exit, long_exit = spread_mark_at_debit(exit_row, exit_debit_override, args.slippage_per_unit)
    else:
        short_exit, long_exit = spread_mark(exit_row, exit_mark_mode, args.slippage_per_unit)
    executions.extend(
        [
            {"ts": exit_row["timestamp_ist"], "action": "buy", "price": short_exit, "qty": lot_size, "leg": "short"},
            {"ts": exit_row["timestamp_ist"], "action": "sell", "price": long_exit, "qty": lot_size, "leg": "long"},
        ]
    )

    gross_pnl_per_unit = realized_gross_per_unit + (current_credit - (short_exit - long_exit))
    charges = charge_breakdown(executions, args)
    total_charges = charges["total_charges"]
    charges_per_unit = total_charges / lot_size
    pnl_per_unit = gross_pnl_per_unit - charges_per_unit
    pnl_lot = pnl_per_unit * lot_size

    trades.append(
        Trade(
            trade_date=str(setup.trade_date),
            side=setup.side,
            entry_time=actual_entry_ts.isoformat(),
            exit_time=pd.Timestamp(exit_row["timestamp_ist"]).isoformat(),
            expiry=str(setup.expiry),
            spot_entry=setup.spot_entry,
            short_strike=setup.short_strike,
            long_strike=setup.long_strike,
            short_entry=short_entry,
            long_entry=long_entry,
            short_exit=short_exit,
            long_exit=long_exit,
            credit=total_credit_collected,
            gross_pnl_per_unit=gross_pnl_per_unit,
            charges_per_unit=charges_per_unit,
            brokerage_total=charges["brokerage_total"],
            stt_total=charges["stt_total"],
            exchange_txn_total=charges["exchange_txn_total"],
            sebi_total=charges["sebi_total"],
            stamp_total=charges["stamp_total"],
            gst_total=charges["gst_total"],
            total_charges=total_charges,
            pnl_per_unit=pnl_per_unit,
            pnl_lot=pnl_lot,
            exit_reason=exit_reason,
            rolled=rolled,
            roll_count=roll_count,
            breakeven_armed=breakeven_armed,
        )
    )
    return trades


def backtest_all_expiries_signal(args: argparse.Namespace, loader: BacktestDataLoader | None = None) -> list[Trade]:
    start = dt.date.fromisoformat(args.start_date)
    end = dt.date.fromisoformat(args.end_date)
    day = start
    prev_day_df = pd.DataFrame()
    trades: list[Trade] = []
    loader_ctx = nullcontext(loader) if loader is not None else build_loader(args)
    with loader_ctx as loader_obj:
        while day <= end:
            nearest_expiry = loader_obj.get_nearest_expiry(day)
            if nearest_expiry is None:
                day += dt.timedelta(days=1)
                continue
            if not should_trade_for_expiry_mode(day, nearest_expiry, args):
                day += dt.timedelta(days=1)
                continue

            day_df = loader_obj.load_trade_date_options(day)
            if not day_df.empty and not prev_day_df.empty:
                combo = pd.concat([prev_day_df, day_df], ignore_index=True)
                spot = estimate_spot_series(combo)
                sig = build_5m_signals(spot)
                day_sig = sig[sig["trade_date"] == day]
                setup = resolve_credit_spread_setup(day_sig, day, nearest_expiry, args)
                if setup is not None:
                    manifest = build_credit_spread_manifest(setup, args)
                    chain = loader_obj.query_options_by_manifest(manifest)
                    trades.extend(simulate_credit_spread(chain, setup, args))
            if not day_df.empty:
                prev_day_df = day_df
            day += dt.timedelta(days=1)

    return trades


def backtest_nearest_expiry_signal(args: argparse.Namespace, loader: BacktestDataLoader | None = None) -> list[Trade]:
    start = dt.date.fromisoformat(args.start_date)
    end = dt.date.fromisoformat(args.end_date)
    trades: list[Trade] = []
    loader_ctx = nullcontext(loader) if loader is not None else build_loader(args)
    with loader_ctx as loader_obj:
        day = start
        while day <= end:
            expiry = loader_obj.get_nearest_expiry(day)
            if expiry is None or not should_trade_for_expiry_mode(day, expiry, args):
                day += dt.timedelta(days=1)
                continue
            signal_chain = loader_obj.load_expiry_range(expiry, day, day)
            if signal_chain.empty:
                day += dt.timedelta(days=1)
                continue
            spot = estimate_spot_series(signal_chain)
            sig = build_5m_signals(spot)
            day_sig = sig[sig["trade_date"] == day]
            setup = resolve_credit_spread_setup(day_sig, day, expiry, args)
            if setup is not None:
                manifest = build_credit_spread_manifest(setup, args)
                chain = loader_obj.query_options_by_manifest(manifest)
                trades.extend(simulate_credit_spread(chain, setup, args))
            day += dt.timedelta(days=1)

    return trades


def backtest_spot_signal(args: argparse.Namespace, loader: BacktestDataLoader | None = None) -> list[Trade]:
    if not args.spot_file:
        raise SystemExit("--signal-scope spot requires --spot-file")

    start = dt.date.fromisoformat(args.start_date)
    end = dt.date.fromisoformat(args.end_date)
    trades: list[Trade] = []
    loader_ctx = nullcontext(loader) if loader is not None else build_loader(args)
    with loader_ctx as loader_obj:
        spot = loader_obj.load_spot(start, end)
        signals = build_spot_signals_from_frame(spot, start, end)
        day = start
        while day <= end:
            expiry = loader_obj.get_nearest_expiry(day)
            if expiry is None or not should_trade_for_expiry_mode(day, expiry, args):
                day += dt.timedelta(days=1)
                continue
            day_sig = signals[signals["trade_date"] == day]
            setup = resolve_credit_spread_setup(day_sig, day, expiry, args)
            if setup is not None:
                manifest = build_credit_spread_manifest(setup, args)
                chain = loader_obj.query_options_by_manifest(manifest)
                trades.extend(simulate_credit_spread(chain, setup, args))
            day += dt.timedelta(days=1)

    return trades


def summarize(trades: list[Trade]) -> dict:
    if not trades:
        return {"trades": 0}
    df = pd.DataFrame([t.__dict__ for t in trades])
    wins = (df["pnl_lot"] > 0).sum()
    monthly = df.copy()
    monthly["month"] = pd.to_datetime(monthly["trade_date"]).dt.to_period("M")
    month_pnl = monthly.groupby("month")["pnl_lot"].sum()
    return {
        "trades": int(len(df)),
        "win_rate": float(wins / len(df)),
        "total_pnl_lot": float(df["pnl_lot"].sum()),
        "avg_pnl_lot_per_trade": float(df["pnl_lot"].mean()),
        "best_trade_lot": float(df["pnl_lot"].max()),
        "worst_trade_lot": float(df["pnl_lot"].min()),
        "months": int(len(month_pnl)),
        "avg_monthly_pnl_lot": float(month_pnl.mean()) if len(month_pnl) else 0.0,
        "profitable_months": int((month_pnl > 0).sum()),
        "monthly_pnl": {str(k): float(v) for k, v in month_pnl.items()},
    }


def main() -> None:
    args = parse_args()
    out_trades = Path(args.out_trades)
    out_summary = Path(args.out_summary)
    out_trades.parent.mkdir(parents=True, exist_ok=True)
    out_summary.parent.mkdir(parents=True, exist_ok=True)

    if args.signal_scope == "spot":
        trades = backtest_spot_signal(args)
    elif args.signal_scope == "all-expiries":
        trades = backtest_all_expiries_signal(args)
    else:
        trades = backtest_nearest_expiry_signal(args)

    pd.DataFrame([t.__dict__ for t in trades]).to_csv(out_trades, index=False)
    summary = summarize(trades)
    summary["params"] = vars(args)
    out_summary.write_text(json.dumps(summary, indent=2))

    print(json.dumps(summary, indent=2))
    print(f"trades_csv={out_trades}")
    print(f"summary_json={out_summary}")


if __name__ == "__main__":
    main()
