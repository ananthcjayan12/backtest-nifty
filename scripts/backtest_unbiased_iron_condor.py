#!/usr/bin/env python3
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import datetime as dt
import math
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from analyze_intraday_nifty_vix_patterns import (
    MORNING_END,
    SESSION_EXIT,
    align_to_point_in_time_grid,
    build_events,
    filter_dates,
    read_ohlc,
)
import backtest_intraday_credit_spread as bt

DEFAULT_DETAILS = "data/research/option_decay_range_details.csv"
DEFAULT_NIFTY = "data/processed/nifty_spot_1min.parquet"
DEFAULT_VIX = "data/Indiavix/INDIA VIX_5minute.csv"
DEFAULT_OPTIONS_FULL = "data/market_cache/options_full"
DEFAULT_SUMMARY_OUT = "data/research/backtest_performance_summary.csv"
DEFAULT_TRADES_OUT = "data/research/unbiased_iron_condor_trades.csv"
DEFAULT_EQUITY_OUT = "data/research/iron_condor_equity_curve.png"
DEFAULT_OPTIMIZATION_OUT = "data/research/unbiased_iron_condor_optimization.csv"
DEFAULT_SHORT_CALL_GRID = [0.211, 0.416, 0.550, 0.660, 0.773]
DEFAULT_SHORT_PUT_GRID = [0.230, 0.453, 0.580, 0.713, 0.909]


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backtest the Unbiased Iron Condor strategy on Flat+Sideways days.")
    p.add_argument("--range-details-file", default=DEFAULT_DETAILS)
    p.add_argument("--nifty-file", default=DEFAULT_NIFTY)
    p.add_argument("--vix-file", default=DEFAULT_VIX)
    p.add_argument("--start-date", default=None)
    p.add_argument("--end-date", default=None)
    p.add_argument("--timezone", default="Asia/Kolkata")
    p.add_argument("--vix-publication-lag-minutes", type=int, default=1)

    p.add_argument("--starting-capital", type=float, default=1_000_000.0)
    p.add_argument("--margin-per-lot", type=float, default=50_000.0)
    p.add_argument("--capital-allocation", type=float, default=0.90)
    p.add_argument("--lot-size", type=int, default=25)
    p.add_argument("--data-dir", default="data/processed/nifty_options_parquet")
    p.add_argument("--pricing-mode", choices=["synthetic", "options"], default="synthetic")
    p.add_argument(
        "--compound-capital",
        action="store_true",
        help="Opt in to sequential capital compounding. Default is fixed lots, matching the UI.",
    )
    p.add_argument(
        "--no-compound-capital",
        action="store_false",
        dest="compound_capital",
        help="Keep fixed-lot sizing. This is the default and matches the UI.",
    )
    p.set_defaults(compound_capital=False)

    p.add_argument("--short-call-distance-pct", type=float, default=0.6605694246883554)
    p.add_argument("--short-put-distance-pct", type=float, default=0.7134241900854658)
    p.add_argument("--long-call-distance-pct", type=float, default=1.3950761651423615)
    p.add_argument("--long-put-distance-pct", type=float, default=1.5133209178126474)
    p.add_argument("--spot-stop-upside-pct", type=float, default=0.773)
    p.add_argument("--spot-stop-downside-pct", type=float, default=0.909)

    p.add_argument("--gross-strangle-credit-pct", type=float, default=0.50)
    p.add_argument("--insurance-wing-debit-pct", type=float, default=0.08)
    p.add_argument("--spot-stop-loss-multiple", type=float, default=2.0)
    p.add_argument("--vix-circuit-loss-multiple", type=float, default=0.75)
    p.add_argument("--vix-circuit-spike-pct", type=float, default=3.0)
    p.add_argument("--friction-pct-per-side", type=float, default=0.02)
    p.add_argument("--brokerage-per-order", type=float, default=20.0)
    p.add_argument("--exchange-txn-rate", type=float, default=0.0003553)
    p.add_argument("--sebi-rate", type=float, default=0.000001)
    p.add_argument("--stamp-duty-rate", type=float, default=0.00003)
    p.add_argument("--gst-rate", type=float, default=0.18)
    p.add_argument("--slippage-per-unit", type=float, default=0.5)
    p.add_argument("--expiry-day-mode", choices=["all", "exclude", "only"], default="all")

    p.add_argument("--summary-out", default=DEFAULT_SUMMARY_OUT)
    p.add_argument("--trades-out", default=DEFAULT_TRADES_OUT)
    p.add_argument("--equity-curve-out", default=DEFAULT_EQUITY_OUT)
    p.add_argument("--optimize", action="store_true", help="Run a real-options grid search instead of a single backtest.")
    p.add_argument("--optimize-out", default=DEFAULT_OPTIMIZATION_OUT)
    p.add_argument(
        "--opt-short-call-grid",
        default=",".join(str(v) for v in DEFAULT_SHORT_CALL_GRID),
        help="Comma-separated short call distance grid in percent.",
    )
    p.add_argument(
        "--opt-short-put-grid",
        default=",".join(str(v) for v in DEFAULT_SHORT_PUT_GRID),
        help="Comma-separated short put distance grid in percent.",
    )
    p.add_argument(
        "--opt-wing-extra-pct",
        type=float,
        default=0.25,
        help="Long hedge distance is short distance plus this percent.",
    )
    p.add_argument(
        "--opt-workers",
        type=int,
        default=min(4, os.cpu_count() or 1),
        help="Parallel parameter combinations to evaluate during --optimize. Use 1 for fully serial execution.",
    )
    return p.parse_args()


def pct_to_decimal(value: float) -> float:
    return value / 100.0


def truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def parse_float_grid(value: str, default: list[float]) -> list[float]:
    if not value:
        return list(default)
    out: list[float] = []
    for item in str(value).split(","):
        item = item.strip()
        if item:
            out.append(float(item))
    return out or list(default)


def load_decay_cohort(path: str | Path, timezone: str) -> pd.DataFrame:
    details = pd.read_csv(path)
    required = {"trade_date", "p_anchor", "vix_anchor_1100", "nifty_close_1515"}
    missing = required - set(details.columns)
    if missing:
        raise ValueError(f"Decay details file is missing required columns: {sorted(missing)}")

    details["trade_day"] = pd.to_datetime(details["trade_date"], errors="coerce").dt.tz_localize(timezone).dt.normalize()
    details = details.dropna(subset=["trade_day"]).drop_duplicates(subset=["trade_day"])
    return details.sort_values("trade_day").reset_index(drop=True)


def build_decay_cohort_from_raw(
    aligned: pd.DataFrame,
    timezone: str,
    vix_state: str = "Flat",
    nifty_state: str = "Sideways",
) -> pd.DataFrame:
    events, _ = build_events(aligned, afternoon_trend_threshold=0.0)
    if events.empty:
        return pd.DataFrame(columns=["trade_date", "trade_day"])
    cohort = events[
        (events["morning_vix_state"] == vix_state)
        & (events["morning_nifty_state"] == nifty_state)
    ].copy()
    cohort["trade_day"] = pd.to_datetime(cohort["trade_date"], errors="coerce").dt.tz_localize(timezone).dt.normalize()
    return cohort.dropna(subset=["trade_day"]).drop_duplicates(subset=["trade_day"]).sort_values("trade_day")


def load_or_build_decay_cohort(
    path: str | Path,
    timezone: str,
    aligned: pd.DataFrame,
    vix_state: str = "Flat",
    nifty_state: str = "Sideways",
) -> pd.DataFrame:
    detail_path = Path(path)
    if detail_path.exists():
        return load_decay_cohort(detail_path, timezone)
    return build_decay_cohort_from_raw(aligned, timezone=timezone, vix_state=vix_state, nifty_state=nifty_state)


def filter_cohort_dates(cohort: pd.DataFrame, start_date: str | None, end_date: str | None, timezone: str) -> pd.DataFrame:
    out = cohort
    if start_date:
        out = out[out["trade_day"] >= pd.Timestamp(start_date, tz=timezone).normalize()]
    if end_date:
        out = out[out["trade_day"] <= pd.Timestamp(end_date, tz=timezone).normalize()]
    return out.copy()


def prepare_signal_context(args: argparse.Namespace) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load spot/VIX once and produce the unbiased Flat+Sideways cohort.

    Optimization changes strike/stop distances, not the historical 1-minute
    spot/VIX tape or the morning regime classification. Keeping this context
    reusable prevents a grid sweep from repeatedly doing the expensive
    multi-frequency alignment work while preserving point-in-time semantics.
    """
    timezone = str(getattr(args, "timezone", "Asia/Kolkata"))
    details_file = getattr(args, "unbiased_ic_range_details_file", DEFAULT_DETAILS)
    nifty_history = read_ohlc(getattr(args, "spot_file", DEFAULT_NIFTY), timezone)
    vix_history = read_ohlc(getattr(args, "vix_file", DEFAULT_VIX), timezone)

    start_day = pd.Timestamp(getattr(args, "start_date", nifty_history["trade_day"].min()), tz=timezone).normalize()
    end_day = pd.Timestamp(getattr(args, "end_date", nifty_history["trade_day"].max()), tz=timezone).normalize()
    nifty_span = filter_dates(nifty_history, start_day, end_day)
    aligned_span = align_to_point_in_time_grid(
        nifty=nifty_span,
        vix=vix_history,
        timezone=timezone,
        vix_publication_lag_minutes=int(getattr(args, "vix_publication_lag_minutes", 1)),
        nifty_history=nifty_history,
        vix_history=vix_history,
    )

    cohort = load_or_build_decay_cohort(
        details_file,
        timezone,
        aligned_span,
        vix_state=str(getattr(args, "unbiased_ic_morning_vix_state", "Flat")),
        nifty_state=str(getattr(args, "unbiased_ic_morning_nifty_state", "Sideways")),
    )
    cohort = filter_cohort_dates(cohort, getattr(args, "start_date", None), getattr(args, "end_date", None), timezone)
    if cohort.empty:
        return pd.DataFrame(), cohort

    nifty = filter_dates(nifty_history, cohort["trade_day"].min(), cohort["trade_day"].max())
    aligned = align_to_point_in_time_grid(
        nifty=nifty,
        vix=vix_history,
        timezone=timezone,
        vix_publication_lag_minutes=int(getattr(args, "vix_publication_lag_minutes", 1)),
        nifty_history=nifty_history,
        vix_history=vix_history,
    )
    return aligned, cohort


def build_intraday_trigger_frame(
    aligned: pd.DataFrame,
    cohort: pd.DataFrame,
    args: argparse.Namespace,
) -> pd.DataFrame:
    days = pd.Index(cohort["trade_day"].unique())

    anchors = aligned[
        aligned["trade_day"].isin(days)
        & (aligned["trade_time"] == MORNING_END)
    ].loc[:, ["trade_day", "nifty_close", "vix_close"]]
    anchors = anchors.rename(columns={"nifty_close": "p_anchor", "vix_close": "vix_anchor_1100"})

    exits = aligned[
        aligned["trade_day"].isin(days)
        & (aligned["trade_time"] == SESSION_EXIT)
    ].loc[:, ["trade_day", "nifty_close"]]
    exits = exits.rename(columns={"nifty_close": "nifty_close_1515"})

    base = cohort.loc[:, ["trade_day"]].merge(anchors, on="trade_day", how="inner").merge(exits, on="trade_day", how="inner")
    base = base.dropna(subset=["p_anchor", "vix_anchor_1100", "nifty_close_1515"]).copy()

    base["short_call_strike"] = base["p_anchor"] * (1.0 + pct_to_decimal(args.short_call_distance_pct))
    base["short_put_strike"] = base["p_anchor"] * (1.0 - pct_to_decimal(args.short_put_distance_pct))
    base["spot_stop_upper"] = base["p_anchor"] * (1.0 + pct_to_decimal(args.spot_stop_upside_pct))
    base["spot_stop_lower"] = base["p_anchor"] * (1.0 - pct_to_decimal(args.spot_stop_downside_pct))
    base["vix_circuit_level"] = base["vix_anchor_1100"] * (1.0 + pct_to_decimal(args.vix_circuit_spike_pct))

    window = aligned[
        aligned["trade_day"].isin(pd.Index(base["trade_day"].unique()))
        & (aligned["trade_time"] > MORNING_END)
        & (aligned["trade_time"] <= SESSION_EXIT)
    ].loc[:, ["trade_day", "timestamp", "nifty_high", "nifty_low", "vix_close"]]
    window = window.merge(
        base.loc[:, ["trade_day", "spot_stop_upper", "spot_stop_lower", "vix_circuit_level"]],
        on="trade_day",
        how="inner",
    )

    # Vectorized path checks. The backtest only needs the first minute where a rule becomes
    # true; it does not use future rows to improve the exit. Same-minute spot/VIX ties are
    # assigned to the spot stop because that is the more conservative risk outcome.
    window["spot_stop_hit"] = (window["nifty_high"] >= window["spot_stop_upper"]) | (
        window["nifty_low"] <= window["spot_stop_lower"]
    )
    window["vix_circuit_hit"] = window["vix_close"] >= window["vix_circuit_level"]

    spot_first = (
        window.loc[window["spot_stop_hit"]]
        .groupby("trade_day", observed=True)["timestamp"]
        .min()
        .rename("spot_stop_ts")
        .reset_index()
    )
    vix_first = (
        window.loc[window["vix_circuit_hit"]]
        .groupby("trade_day", observed=True)["timestamp"]
        .min()
        .rename("vix_circuit_ts")
        .reset_index()
    )

    base = base.merge(spot_first, on="trade_day", how="left").merge(vix_first, on="trade_day", how="left")
    spot_ts = base["spot_stop_ts"]
    vix_ts = base["vix_circuit_ts"]
    spot_first_or_tie = spot_ts.notna() & (vix_ts.isna() | (spot_ts <= vix_ts))
    vix_first_only = vix_ts.notna() & (spot_ts.isna() | (vix_ts < spot_ts))

    base["exit_case"] = np.select(
        [spot_first_or_tie, vix_first_only],
        ["CASE_B_SPOT_STOP", "CASE_C_VIX_CIRCUIT"],
        default="CASE_A_DECAY",
    )
    base["exit_timestamp"] = np.select(
        [spot_first_or_tie, vix_first_only],
        [spot_ts, vix_ts],
        default=pd.NaT,
    )
    base["exit_timestamp"] = pd.to_datetime(base["exit_timestamp"])
    return base.sort_values("trade_day").reset_index(drop=True)


def apply_trade_economics(triggers: pd.DataFrame, args: argparse.Namespace) -> pd.DataFrame:
    trades = triggers.copy()
    net_credit_pct = args.gross_strangle_credit_pct - args.insurance_wing_debit_pct

    trades["net_premium_points"] = trades["p_anchor"] * pct_to_decimal(net_credit_pct)
    trades["entry_friction_points"] = trades["p_anchor"] * pct_to_decimal(args.friction_pct_per_side)
    trades["exit_friction_points"] = trades["p_anchor"] * pct_to_decimal(args.friction_pct_per_side)
    trades["total_friction_points"] = trades["entry_friction_points"] + trades["exit_friction_points"]

    call_payoff = np.maximum(0.0, trades["nifty_close_1515"] - trades["short_call_strike"])
    put_payoff = np.maximum(0.0, trades["short_put_strike"] - trades["nifty_close_1515"])
    decay_points = trades["net_premium_points"] - call_payoff - put_payoff
    spot_stop_points = -args.spot_stop_loss_multiple * trades["net_premium_points"]
    vix_circuit_points = -args.vix_circuit_loss_multiple * trades["net_premium_points"]

    trades["gross_points_per_lot"] = np.select(
        [
            trades["exit_case"].eq("CASE_B_SPOT_STOP"),
            trades["exit_case"].eq("CASE_C_VIX_CIRCUIT"),
        ],
        [spot_stop_points, vix_circuit_points],
        default=decay_points,
    )
    trades["net_points_per_lot"] = trades["gross_points_per_lot"] - trades["total_friction_points"]
    return trades


def ceil_to_step(value: float, step: int = bt.STRIKE_STEP) -> int:
    return int(math.ceil(value / step) * step)


def floor_to_step(value: float, step: int = bt.STRIKE_STEP) -> int:
    return int(math.floor(value / step) * step)


def first_option_price(
    chain: pd.DataFrame,
    ts: pd.Timestamp,
    opt_type: str,
    strike: int,
    col: str = "close",
    max_delay_minutes: int = 2,
) -> tuple[float | None, pd.Timestamp | None]:
    rows = chain[
        (chain["option_type"] == opt_type)
        & (chain["strike"] == int(strike))
        & (chain["timestamp_ist"] >= ts)
    ].sort_values("timestamp_ist")
    if rows.empty:
        return None, None
    row = rows.iloc[0]
    row_ts = row["timestamp_ist"]
    if (row_ts - ts) > pd.Timedelta(minutes=max_delay_minutes):
        return None, None
    value = row.get(col)
    if pd.isna(value):
        return None, None
    return float(value), row_ts


def option_leg_price(
    chain: pd.DataFrame,
    ts: pd.Timestamp,
    opt_type: str,
    strike: int,
    action: str,
    args: argparse.Namespace,
    col: str = "close",
) -> tuple[float | None, pd.Timestamp | None]:
    raw, px_ts = first_option_price(chain, ts, opt_type, strike, col=col)
    if raw is None or px_ts is None:
        return None, None
    return bt.apply_slippage(raw, action, float(getattr(args, "slippage_per_unit", 0.0))), px_ts


def load_day_options_from_options_full(data_dir: Path, day: dt.date) -> pd.DataFrame:
    day_dir = data_dir / f"trade_date={day.isoformat()}"
    frames: list[pd.DataFrame] = []
    if day_dir.exists():
        for opt_type in ["CE", "PE"]:
            opt_dir = day_dir / f"option_type={opt_type}"
            for path in sorted(opt_dir.glob("*.parquet")):
                frame = pd.read_parquet(path)
                frame["trade_date"] = day.isoformat()
                frame["option_type"] = opt_type
                frames.append(frame)
    if not frames:
        return bt.FastParquetBacktestDataLoader._empty_options()
    return bt.FastParquetBacktestDataLoader._normalize_options(pd.concat(frames, ignore_index=True))


def read_options_full_filtered(
    data_dir: Path,
    day: dt.date,
    opt_type: str,
    columns: list[str],
    filters=None,
) -> pd.DataFrame:
    opt_dir = data_dir / f"trade_date={day.isoformat()}" / f"option_type={opt_type}"
    frames: list[pd.DataFrame] = []
    for path in sorted(opt_dir.glob("*.parquet")):
        # Use Arrow predicate pushdown and disable Hive partition inference.
        # The files already contain trade_date/option_type columns; allowing
        # pyarrow to infer the same fields from the directory path can create
        # string-vs-dictionary type collisions. partitioning=None keeps the
        # read strictly file-local while still filtering timestamp/strike rows
        # before materializing a pandas DataFrame.
        try:
            table = pq.read_table(path, columns=columns, filters=filters, partitioning=None)
        except Exception:
            # Conservative fallback for older pyarrow builds. This is slower,
            # but preserves correctness if predicate pushdown is unavailable.
            table = pq.ParquetFile(path).read(columns=columns)
        if table.num_rows == 0:
            continue
        frame = table.to_pandas()
        if filters:
            for col, op, value in filters:
                if col not in frame.columns:
                    continue
                if op == ">=":
                    frame = frame[frame[col] >= value]
                elif op == "<=":
                    frame = frame[frame[col] <= value]
                elif op == "=":
                    frame = frame[frame[col] == value]
                elif op == "in":
                    frame = frame[frame[col].isin(value)]
                else:
                    raise ValueError(f"Unsupported filter operator: {op}")
        if frame.empty:
            continue
        frame["trade_date"] = day.isoformat()
        frame["option_type"] = opt_type
        frames.append(frame)
    if not frames:
        return pd.DataFrame(columns=[*columns, "trade_date", "option_type"])
    return pd.concat(frames, ignore_index=True)


def normalize_small_options_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    out["timestamp_ist"] = pd.to_datetime(out["timestamp_ist"])
    if out["timestamp_ist"].dt.tz is None:
        out["timestamp_ist"] = out["timestamp_ist"].dt.tz_localize("Asia/Kolkata")
    else:
        out["timestamp_ist"] = out["timestamp_ist"].dt.tz_convert("Asia/Kolkata")
    out["expiry_date"] = pd.to_datetime(out["expiry_date"], errors="coerce").dt.date
    out["strike"] = pd.to_numeric(out["strike"], errors="coerce").astype("Int64")
    out["close"] = pd.to_numeric(out["close"], errors="coerce")
    out["option_type"] = out["option_type"].astype(str).str.upper()
    out = out.dropna(subset=["timestamp_ist", "expiry_date", "strike", "close"])
    out["strike"] = out["strike"].astype(int)
    return out.sort_values(["timestamp_ist", "option_type", "strike"]).reset_index(drop=True)


def options_full_entry_snapshot(data_dir: Path, day: dt.date, entry_ts: pd.Timestamp) -> pd.DataFrame:
    start = entry_ts
    end = entry_ts + pd.Timedelta(minutes=2)
    filters = [
        ("timestamp_ist", ">=", start.to_pydatetime()),
        ("timestamp_ist", "<=", end.to_pydatetime()),
    ]
    frames = [
        read_options_full_filtered(data_dir, day, opt_type, ["timestamp_ist", "expiry_date", "strike", "close"], filters=filters)
        for opt_type in ["CE", "PE"]
    ]
    return normalize_small_options_frame(pd.concat(frames, ignore_index=True)) if frames else pd.DataFrame()


def options_full_selected_legs(
    data_dir: Path,
    day: dt.date,
    start_ts: pd.Timestamp,
    end_ts: pd.Timestamp,
    expiry: dt.date,
    ce_strikes: list[int],
    pe_strikes: list[int],
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    base_filters = [
        ("timestamp_ist", ">=", start_ts.to_pydatetime()),
        ("timestamp_ist", "<=", end_ts.to_pydatetime()),
        ("expiry_date", "=", expiry),
    ]
    if ce_strikes:
        frames.append(
            read_options_full_filtered(
                data_dir,
                day,
                "CE",
                ["timestamp_ist", "expiry_date", "strike", "close"],
                filters=[*base_filters, ("strike", "in", [int(s) for s in ce_strikes])],
            )
        )
    if pe_strikes:
        frames.append(
            read_options_full_filtered(
                data_dir,
                day,
                "PE",
                ["timestamp_ist", "expiry_date", "strike", "close"],
                filters=[*base_filters, ("strike", "in", [int(s) for s in pe_strikes])],
            )
        )
    return normalize_small_options_frame(pd.concat(frames, ignore_index=True)) if frames else pd.DataFrame()


def nearest_expiry_from_chain(chain: pd.DataFrame, day: dt.date) -> dt.date | None:
    expiries = sorted({expiry for expiry in chain["expiry_date"].dropna().unique() if expiry >= day})
    return expiries[0] if expiries else None


def listed_strike_at_or_after_entry(
    chain: pd.DataFrame,
    entry_ts: pd.Timestamp,
    opt_type: str,
    target: float,
    direction: str,
    max_delay_minutes: int = 2,
) -> int | None:
    rows = chain[
        (chain["option_type"] == opt_type)
        & (chain["timestamp_ist"] >= entry_ts)
        & (chain["timestamp_ist"] <= entry_ts + pd.Timedelta(minutes=max_delay_minutes))
    ]
    if rows.empty:
        return None
    strikes = np.array(sorted({int(value) for value in rows["strike"].dropna().unique()}), dtype=int)
    if strikes.size == 0:
        return None
    if direction == "above":
        candidates = strikes[strikes >= target]
        return int(candidates[0] if candidates.size else strikes[-1])
    if direction == "below":
        candidates = strikes[strikes <= target]
        return int(candidates[-1] if candidates.size else strikes[0])
    idx = int(np.abs(strikes - target).argmin())
    return int(strikes[idx])


def option_priced_trade_ledger(triggers: pd.DataFrame, args: argparse.Namespace) -> list[dict]:
    lots = max(1, int(getattr(args, "num_lots", 1)))
    lot_size = max(1, int(getattr(args, "unbiased_ic_lot_size", 25)))
    quantity = lots * lot_size
    timezone = str(getattr(args, "timezone", "Asia/Kolkata"))
    data_dir = Path(getattr(args, "data_dir", DEFAULT_OPTIONS_FULL))
    if not data_dir.exists():
        return []

    output: list[dict] = []
    use_options_full_layout = any(data_dir.glob("trade_date=*"))
    loader_ctx = None if use_options_full_layout else bt.FastParquetBacktestDataLoader(args)
    options_cache = getattr(args, "_options_cache", None)
    try:
        if loader_ctx is not None:
            loader_ctx.__enter__()
        for row in triggers.itertuples(index=False):
            day = row.trade_day.date()
            entry_ts = pd.Timestamp.combine(day, MORNING_END).tz_localize(timezone)
            exit_ts = row.exit_timestamp if pd.notna(row.exit_timestamp) else pd.Timestamp.combine(day, SESSION_EXIT).tz_localize(timezone)
            exit_ts = pd.Timestamp(exit_ts)
            if use_options_full_layout:
                entry_cache_key = ("entry_snapshot", day.isoformat())
                if options_cache is not None and entry_cache_key in options_cache:
                    chain = options_cache[entry_cache_key]
                else:
                    chain = options_full_entry_snapshot(data_dir, day, entry_ts)
                    if options_cache is not None:
                        options_cache[entry_cache_key] = chain
            else:
                chain = loader_ctx.load_trade_date_options(day)
            if chain.empty:
                continue
            expiry = nearest_expiry_from_chain(chain, day)
            if expiry is None or not bt.should_trade_for_expiry_mode(day, expiry, args):
                continue

            chain = chain[chain["expiry_date"] == expiry].copy()
            if chain.empty:
                continue

            short_call_target = row.p_anchor * (1.0 + pct_to_decimal(args.short_call_distance_pct))
            short_put_target = row.p_anchor * (1.0 - pct_to_decimal(args.short_put_distance_pct))
            long_call_target = row.p_anchor * (1.0 + pct_to_decimal(getattr(args, "long_call_distance_pct", 1.3950761651423615)))
            long_put_target = row.p_anchor * (1.0 - pct_to_decimal(getattr(args, "long_put_distance_pct", 1.5133209178126474)))

            # Choose actual listed strikes from the entry chain. The percentile distances
            # define target zones, but the trade only uses strikes that exist in options_full.
            short_call = listed_strike_at_or_after_entry(chain, entry_ts, "CE", short_call_target, "above")
            short_put = listed_strike_at_or_after_entry(chain, entry_ts, "PE", short_put_target, "below")
            long_call = listed_strike_at_or_after_entry(chain, entry_ts, "CE", long_call_target, "above")
            long_put = listed_strike_at_or_after_entry(chain, entry_ts, "PE", long_put_target, "below")
            if None in {short_call, short_put, long_call, long_put}:
                continue
            if long_call <= short_call:
                higher = sorted({int(s) for s in chain[(chain["option_type"] == "CE") & (chain["strike"] > short_call)]["strike"].unique()})
                if not higher:
                    continue
                long_call = higher[0]
            if long_put >= short_put:
                lower = sorted({int(s) for s in chain[(chain["option_type"] == "PE") & (chain["strike"] < short_put)]["strike"].unique()})
                if not lower:
                    continue
                long_put = lower[-1]

            if use_options_full_layout:
                leg_cache_key = (
                    "selected_legs",
                    day.isoformat(),
                    expiry.isoformat(),
                    entry_ts.isoformat(),
                    exit_ts.isoformat(),
                    int(short_call),
                    int(long_call),
                    int(short_put),
                    int(long_put),
                )
                if options_cache is not None and leg_cache_key in options_cache:
                    chain = options_cache[leg_cache_key]
                else:
                    chain = options_full_selected_legs(
                        data_dir=data_dir,
                        day=day,
                        start_ts=entry_ts,
                        end_ts=exit_ts + pd.Timedelta(minutes=2),
                        expiry=expiry,
                        ce_strikes=[short_call, long_call],
                        pe_strikes=[short_put, long_put],
                    )
                    if options_cache is not None:
                        options_cache[leg_cache_key] = chain
                if chain.empty:
                    continue

            legs = [
                ("CE", short_call, "sell", "short_call"),
                ("PE", short_put, "sell", "short_put"),
                ("CE", long_call, "buy", "long_call"),
                ("PE", long_put, "buy", "long_put"),
            ]
            entry_prices: dict[str, float] = {}
            entry_times: list[pd.Timestamp] = []
            ok = True
            for opt_type, strike, action, name in legs:
                px, px_ts = option_leg_price(chain, entry_ts, opt_type, strike, action, args, col="close")
                if px is None or px_ts is None:
                    ok = False
                    break
                entry_prices[name] = px
                entry_times.append(px_ts)
            if not ok:
                continue

            exit_prices: dict[str, float] = {}
            exit_times: list[pd.Timestamp] = []
            exit_actions = {"short_call": "buy", "short_put": "buy", "long_call": "sell", "long_put": "sell"}
            for opt_type, strike, _, name in legs:
                px, px_ts = option_leg_price(chain, exit_ts, opt_type, strike, exit_actions[name], args, col="close")
                if px is None or px_ts is None:
                    ok = False
                    break
                exit_prices[name] = px
                exit_times.append(px_ts)
            if not ok:
                continue

            entry_credit = entry_prices["short_call"] + entry_prices["short_put"] - entry_prices["long_call"] - entry_prices["long_put"]
            exit_debit = exit_prices["short_call"] + exit_prices["short_put"] - exit_prices["long_call"] - exit_prices["long_put"]
            gross_pnl_per_unit = entry_credit - exit_debit
            actual_entry_ts = max(entry_times)
            actual_exit_ts = max(exit_times)
            executions = [
                {"ts": actual_entry_ts, "action": "sell", "price": entry_prices["short_call"], "qty": quantity, "leg": "short_call"},
                {"ts": actual_entry_ts, "action": "sell", "price": entry_prices["short_put"], "qty": quantity, "leg": "short_put"},
                {"ts": actual_entry_ts, "action": "buy", "price": entry_prices["long_call"], "qty": quantity, "leg": "long_call"},
                {"ts": actual_entry_ts, "action": "buy", "price": entry_prices["long_put"], "qty": quantity, "leg": "long_put"},
                {"ts": actual_exit_ts, "action": "buy", "price": exit_prices["short_call"], "qty": quantity, "leg": "short_call"},
                {"ts": actual_exit_ts, "action": "buy", "price": exit_prices["short_put"], "qty": quantity, "leg": "short_put"},
                {"ts": actual_exit_ts, "action": "sell", "price": exit_prices["long_call"], "qty": quantity, "leg": "long_call"},
                {"ts": actual_exit_ts, "action": "sell", "price": exit_prices["long_put"], "qty": quantity, "leg": "long_put"},
            ]
            charges = bt.charge_breakdown(executions, args)
            charges_per_unit = charges["total_charges"] / quantity if quantity else 0.0
            pnl_per_unit = gross_pnl_per_unit - charges_per_unit
            pnl_lot = pnl_per_unit * quantity

            output.append(
                {
                    "trade_date": day.isoformat(),
                    "side": "UNBIASED_IRON_CONDOR_OPTIONS",
                    "entry_time": actual_entry_ts.isoformat(),
                    "exit_time": actual_exit_ts.isoformat(),
                    "expiry": expiry.isoformat(),
                    "spot_entry": float(row.p_anchor),
                    "spot_exit": float(row.nifty_close_1515),
                    "short_strike": int(short_call),
                    "long_strike": int(long_call),
                    "short_call_strike": int(short_call),
                    "short_put_strike": int(short_put),
                    "long_call_strike": int(long_call),
                    "long_put_strike": int(long_put),
                    "stop_upper": float(row.spot_stop_upper),
                    "stop_lower": float(row.spot_stop_lower),
                    "short_entry": float(entry_prices["short_call"] + entry_prices["short_put"]),
                    "long_entry": float(entry_prices["long_call"] + entry_prices["long_put"]),
                    "short_exit": float(exit_prices["short_call"] + exit_prices["short_put"]),
                    "long_exit": float(exit_prices["long_call"] + exit_prices["long_put"]),
                    "credit": float(entry_credit),
                    "gross_pnl_per_unit": float(gross_pnl_per_unit),
                    "charges_per_unit": float(charges_per_unit),
                    "brokerage_total": float(charges["brokerage_total"]),
                    "stt_total": float(charges["stt_total"]),
                    "exchange_txn_total": float(charges["exchange_txn_total"]),
                    "sebi_total": float(charges["sebi_total"]),
                    "stamp_total": float(charges["stamp_total"]),
                    "gst_total": float(charges["gst_total"]),
                    "total_charges": float(charges["total_charges"]),
                    "pnl_per_unit": float(pnl_per_unit),
                    "pnl_lot": float(pnl_lot),
                    "gross_pnl_lot": float(gross_pnl_per_unit * quantity),
                    "exit_reason": str(row.exit_case),
                    "rolled": False,
                    "roll_count": 0,
                    "breakeven_armed": False,
                    "num_lots": lots,
                    "lot_size": lot_size,
                    "quantity": quantity,
                    "margin_required": float(getattr(args, "unbiased_ic_margin_per_lot", 50_000.0)) * lots,
                    "vix_anchor_1100": float(row.vix_anchor_1100),
                    "pricing_mode": "options",
                }
            )
    finally:
        if loader_ctx is not None:
            loader_ctx.__exit__(None, None, None)
    return output


def compound_capital(trades: pd.DataFrame, args: argparse.Namespace) -> pd.DataFrame:
    records: list[dict] = []
    capital = float(args.starting_capital)

    for row in trades.itertuples(index=False):
        capital_start = capital
        lots = int(np.floor(capital_start * args.capital_allocation / args.margin_per_lot))
        margin_used = lots * args.margin_per_lot
        pnl = float(row.net_points_per_lot) * args.lot_size * lots
        capital = capital_start + pnl

        records.append(
            {
                "trade_date": row.trade_day.date(),
                "capital_start": capital_start,
                "lots": lots,
                "margin_used": margin_used,
                "p_anchor": row.p_anchor,
                "vix_anchor_1100": row.vix_anchor_1100,
                "short_call_strike": row.short_call_strike,
                "short_put_strike": row.short_put_strike,
                "spot_stop_upper": row.spot_stop_upper,
                "spot_stop_lower": row.spot_stop_lower,
                "nifty_close_1515": row.nifty_close_1515,
                "exit_case": row.exit_case,
                "exit_timestamp": row.exit_timestamp,
                "net_premium_points": row.net_premium_points,
                "gross_points_per_lot": row.gross_points_per_lot,
                "friction_points_per_lot": row.total_friction_points,
                "net_points_per_lot": row.net_points_per_lot,
                "pnl_rupees": pnl,
                "daily_return": pnl / capital_start if capital_start else 0.0,
                "capital_end": capital,
            }
        )

        if capital <= 0:
            break

    return pd.DataFrame(records)


def compound_trade_records(trade_records: list[dict], args: argparse.Namespace) -> pd.DataFrame:
    """Scale one-lot trade records sequentially from prior-day ending equity.

    The options engine prices the real four-leg structure once per day with one
    lot. This function is the only place where reinvestment sizing is applied,
    so the number of lots for day N can only depend on capital after day N-1.
    """
    if not trade_records:
        return pd.DataFrame()

    base = pd.DataFrame(trade_records).copy()
    base["trade_date"] = pd.to_datetime(base["trade_date"], errors="coerce").dt.date
    base = base.dropna(subset=["trade_date"]).sort_values(["trade_date", "entry_time"]).reset_index(drop=True)

    capital = float(getattr(args, "starting_capital", 1_000_000.0))
    allocation = float(getattr(args, "capital_allocation", 0.90))
    margin_per_lot = float(
        getattr(args, "margin_per_lot", getattr(args, "unbiased_ic_margin_per_lot", 50_000.0))
    )
    records: list[dict] = []

    for row in base.to_dict("records"):
        capital_start = capital
        lots = int(np.floor(capital_start * allocation / margin_per_lot))
        if lots <= 0:
            break

        source_lots = max(1, int(row.get("num_lots", 1) or 1))
        per_lot_pnl = float(row.get("pnl_lot", 0.0) or 0.0) / source_lots
        per_lot_gross = float(row.get("gross_pnl_lot", per_lot_pnl) or 0.0) / source_lots
        per_lot_charges = float(row.get("total_charges", 0.0) or 0.0) / source_lots
        lot_size = max(1, int(row.get("lot_size", getattr(args, "lot_size", 25)) or 25))

        pnl = per_lot_pnl * lots
        capital = capital_start + pnl

        out = dict(row)
        out.update(
            {
                "capital_start": capital_start,
                "lots": lots,
                "num_lots": lots,
                "quantity": lots * lot_size,
                "margin_used": lots * margin_per_lot,
                "margin_required": lots * margin_per_lot,
                "gross_pnl_lot": per_lot_gross * lots,
                "total_charges": per_lot_charges * lots,
                "pnl_lot": pnl,
                "pnl_rupees": pnl,
                "daily_return": pnl / capital_start if capital_start else 0.0,
                "capital_end": capital,
                "exit_case": row.get("exit_case") or row.get("exit_reason"),
            }
        )
        records.append(out)
        if capital <= 0:
            break

    return pd.DataFrame(records)


def fixed_lot_trade_ledger(trades: pd.DataFrame, args: argparse.Namespace) -> list[dict]:
    lots = max(1, int(getattr(args, "num_lots", 1)))
    lot_size = max(1, int(getattr(args, "unbiased_ic_lot_size", getattr(args, "lot_size", 25))))
    if lot_size > 200:
        # backend.build_backtest_args stores total quantity in args.lot_size. For this
        # strategy, use per-lot size separately and scale by num_lots once.
        lot_size = 25
    quantity = lots * lot_size

    output: list[dict] = []
    for row in trades.itertuples(index=False):
        entry_ts = pd.Timestamp.combine(row.trade_day.date(), MORNING_END).tz_localize(getattr(args, "timezone", "Asia/Kolkata"))
        exit_ts = row.exit_timestamp if pd.notna(row.exit_timestamp) else pd.Timestamp.combine(row.trade_day.date(), SESSION_EXIT).tz_localize(getattr(args, "timezone", "Asia/Kolkata"))
        pnl_lot = float(row.net_points_per_lot) * quantity
        gross_pnl = float(row.gross_points_per_lot) * quantity
        charges = float(row.total_friction_points) * quantity

        output.append(
            {
                "trade_date": row.trade_day.date().isoformat(),
                "side": "UNBIASED_IRON_CONDOR",
                "entry_time": entry_ts.isoformat(),
                "exit_time": pd.Timestamp(exit_ts).isoformat(),
                "expiry": "",
                "spot_entry": float(row.p_anchor),
                "spot_exit": float(row.nifty_close_1515),
                "short_strike": float(row.short_call_strike),
                "long_strike": float(row.short_put_strike),
                "short_call_strike": float(row.short_call_strike),
                "short_put_strike": float(row.short_put_strike),
                "stop_upper": float(row.spot_stop_upper),
                "stop_lower": float(row.spot_stop_lower),
                "short_entry": 0.0,
                "long_entry": 0.0,
                "short_exit": 0.0,
                "long_exit": 0.0,
                "credit": float(row.net_premium_points),
                "gross_pnl_per_unit": float(row.gross_points_per_lot),
                "charges_per_unit": float(row.total_friction_points),
                "brokerage_total": 0.0,
                "stt_total": 0.0,
                "exchange_txn_total": 0.0,
                "sebi_total": 0.0,
                "stamp_total": 0.0,
                "gst_total": 0.0,
                "total_charges": charges,
                "pnl_per_unit": float(row.net_points_per_lot),
                "pnl_lot": pnl_lot,
                "gross_pnl_lot": gross_pnl,
                "exit_reason": str(row.exit_case),
                "rolled": False,
                "roll_count": 0,
                "breakeven_armed": False,
                "num_lots": lots,
                "lot_size": lot_size,
                "quantity": quantity,
                "margin_required": float(getattr(args, "unbiased_ic_margin_per_lot", 50_000.0)) * lots,
                "vix_anchor_1100": float(row.vix_anchor_1100),
                "net_premium_points": float(row.net_premium_points),
            }
        )
    return output


def backtest(args: argparse.Namespace) -> list[dict]:
    # Grid-search callers can inject the already-aligned point-in-time tape and
    # regime cohort. Single-run CLI/UI callers fall back to preparing it here.
    aligned = getattr(args, "_precomputed_aligned", None)
    cohort = getattr(args, "_precomputed_cohort", None)
    if aligned is None or cohort is None:
        aligned, cohort = prepare_signal_context(args)
    if cohort.empty:
        return []

    triggers = build_intraday_trigger_frame(aligned, cohort, args)
    pricing_mode = str(getattr(args, "unbiased_ic_pricing_mode", getattr(args, "pricing_mode", "synthetic"))).lower()
    compound_enabled = truthy(getattr(args, "compound_capital", False))

    if pricing_mode == "options":
        # Real-option mode must route through the listed-options parser. For
        # compounding, price a one-lot structure first, then scale lots using
        # only prior-day ending equity in compound_trade_records().
        pricing_args = copy.copy(args)
        if compound_enabled:
            pricing_args.num_lots = 1
        option_records = option_priced_trade_ledger(triggers, pricing_args)
        if not compound_enabled:
            return option_records
        return compound_trade_records(option_records, args).to_dict("records")

    synthetic_trades = apply_trade_economics(triggers, args)
    if compound_enabled:
        return compound_capital(synthetic_trades, args).to_dict("records")
    return fixed_lot_trade_ledger(synthetic_trades, args)


def max_drawdown_stats(equity: pd.Series) -> tuple[float, int]:
    running_peak = equity.cummax()
    drawdown = (equity / running_peak) - 1.0
    max_drawdown_pct = float(drawdown.min() * 100.0)

    max_duration = 0
    current_duration = 0
    for is_underwater in drawdown.lt(0):
        if is_underwater:
            current_duration += 1
            max_duration = max(max_duration, current_duration)
        else:
            current_duration = 0
    return max_drawdown_pct, max_duration


def performance_summary(trades: pd.DataFrame, args: argparse.Namespace) -> pd.DataFrame:
    pnl_col = "pnl_rupees" if "pnl_rupees" in trades.columns else "pnl_lot"
    pnl = trades[pnl_col].astype(float)
    gross_profit = float(pnl[pnl > 0].sum())
    gross_loss = float(pnl[pnl < 0].sum())
    returns = trades["daily_return"].astype(float) if "daily_return" in trades.columns else pnl / float(getattr(args, "starting_capital", 1_000_000.0))
    daily_sharpe = float(returns.mean() / returns.std(ddof=1)) if len(returns) > 1 and returns.std(ddof=1) != 0 else np.nan
    annualized_sharpe = daily_sharpe * np.sqrt(252.0) if np.isfinite(daily_sharpe) else np.nan

    equity = pd.concat(
        [
            pd.Series([args.starting_capital], dtype=float),
            trades["capital_end"].reset_index(drop=True)
            if "capital_end" in trades.columns
            else (float(args.starting_capital) + pnl.cumsum()).reset_index(drop=True),
        ],
        ignore_index=True,
    )
    max_dd_pct, max_dd_duration = max_drawdown_stats(equity)
    exit_col = "exit_case" if "exit_case" in trades.columns else "exit_reason"
    exit_counts = trades[exit_col].value_counts() if exit_col in trades.columns else pd.Series(dtype=int)
    final_capital = float(trades["capital_end"].iloc[-1]) if "capital_end" in trades.columns else float(args.starting_capital + pnl.sum())

    row = {
        "Total Trades Executed": int((trades["lots"] > 0).sum()) if "lots" in trades.columns else int(len(trades)),
        "Overall Win Rate (%)": float((pnl > 0).mean() * 100.0),
        "Starting Capital (INR)": float(args.starting_capital),
        "Final Capital (INR)": final_capital,
        "Total Compounded Net Profit / Loss (INR)": float(final_capital - args.starting_capital),
        "Profit Factor": gross_profit / abs(gross_loss) if gross_loss < 0 else np.nan,
        "Maximum Drawdown (%)": max_dd_pct,
        "Maximum Drawdown Duration (Days)": int(max_dd_duration),
        "Daily Sharpe Ratio": daily_sharpe,
        "Annualized Sharpe Ratio": annualized_sharpe,
        "Case A Target / Decay Exits": int(exit_counts.get("CASE_A_DECAY", 0)),
        "Case B Spot Stop-Loss Exits": int(exit_counts.get("CASE_B_SPOT_STOP", 0)),
        "Case C VIX Circuit Breaker Exits": int(exit_counts.get("CASE_C_VIX_CIRCUIT", 0)),
    }
    return pd.DataFrame([row])


def save_equity_curve(trades: pd.DataFrame, out_path: str | Path, starting_capital: float) -> None:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise RuntimeError("Matplotlib is required for equity curve output. Install it with: pip install matplotlib") from exc

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    equity_dates = pd.to_datetime(trades["trade_date"].astype(str), format="%Y-%m-%d")
    equity_values = (
        trades["capital_end"].tolist()
        if "capital_end" in trades.columns
        else (float(starting_capital) + trades["pnl_lot"].astype(float).cumsum()).tolist()
    )

    fig, ax = plt.subplots(figsize=(12, 6))
    ax.plot(equity_dates, equity_values, color="#12355b", linewidth=2.0, label="Portfolio Equity")
    ax.axhline(starting_capital, color="#b23a48", linestyle="--", linewidth=1.2, label="Starting Capital")
    ax.set_title("Unbiased Iron Condor Compounded Equity Curve", fontsize=14, weight="bold")
    ax.set_xlabel("Trade Date")
    ax.set_ylabel("Portfolio Value (INR)")
    ax.grid(True, alpha=0.25)
    ax.legend(loc="best")
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(out_path, dpi=160)
    plt.close(fig)


def normalize_cli_args(args: argparse.Namespace) -> argparse.Namespace:
    """Map CLI names onto the backend attribute names used by backtest()."""
    args.spot_file = args.nifty_file
    args.vix_file = args.vix_file
    args.unbiased_ic_range_details_file = args.range_details_file
    args.unbiased_ic_pricing_mode = args.pricing_mode
    args.unbiased_ic_lot_size = args.lot_size
    args.unbiased_ic_margin_per_lot = args.margin_per_lot
    return args


def metric_value(summary: pd.DataFrame, column: str, default: float = np.nan) -> float:
    if summary.empty or column not in summary.columns:
        return default
    value = summary[column].iloc[0]
    return float(value) if pd.notna(value) else default


def run_optimization(args: argparse.Namespace) -> None:
    call_grid = parse_float_grid(args.opt_short_call_grid, DEFAULT_SHORT_CALL_GRID)
    put_grid = parse_float_grid(args.opt_short_put_grid, DEFAULT_SHORT_PUT_GRID)
    total_runs = len(call_grid) * len(put_grid)
    if total_runs == 0:
        print("\nWARNING: Optimization grid is empty.")
        return

    if args.data_dir == "data/processed/nifty_options_parquet" and Path(DEFAULT_OPTIONS_FULL).exists():
        args.data_dir = DEFAULT_OPTIONS_FULL

    # The historical signal tape is independent of strike distances. Build it
    # once, then let each parameter combination rebuild only its own trigger
    # boundaries and real-option execution ledger.
    aligned, cohort = prepare_signal_context(args)
    if cohort.empty:
        print("\nWARNING: Optimization produced no Flat+Sideways cohort for the selected dates.")
        return

    print(
        "\nRunning real-options optimization "
        f"({len(call_grid)} x {len(put_grid)} = {total_runs} combinations, {len(cohort)} cohort days)"
    )

    rows: list[dict] = []
    shared_options_cache: dict[tuple, pd.DataFrame] = {}
    combos = [
        (run_no, float(call_dist), float(put_dist))
        for run_no, (call_dist, put_dist) in enumerate(
            ((call_dist, put_dist) for call_dist in call_grid for put_dist in put_grid),
            start=1,
        )
    ]

    def evaluate_combo(run_no: int, call_dist: float, put_dist: float) -> dict:
        combo_args = copy.copy(args)
        combo_args.pricing_mode = "options"
        combo_args.unbiased_ic_pricing_mode = "options"
        combo_args.compound_capital = True
        combo_args.short_call_distance_pct = call_dist
        combo_args.short_put_distance_pct = put_dist
        combo_args.long_call_distance_pct = call_dist + float(args.opt_wing_extra_pct)
        combo_args.long_put_distance_pct = put_dist + float(args.opt_wing_extra_pct)

        # Spot evacuation levels must move with the tested short strikes.
        # Otherwise the optimization would compare different strike grids under
        # stale stop-loss boundaries, which is a hidden bias.
        combo_args.spot_stop_upside_pct = call_dist
        combo_args.spot_stop_downside_pct = put_dist
        combo_args._precomputed_aligned = aligned
        combo_args._precomputed_cohort = cohort
        combo_args._options_cache = shared_options_cache

        print(
            f"[{run_no:02d}/{total_runs:02d}] "
            f"SC={call_dist:.3f}% SP={put_dist:.3f}% "
            f"LC={combo_args.long_call_distance_pct:.3f}% LP={combo_args.long_put_distance_pct:.3f}%",
            flush=True,
        )

        trade_records = backtest(combo_args)
        if not trade_records:
            return {
                "Short Call Dist %": call_dist,
                "Short Put Dist %": put_dist,
                "Long Call Dist %": float(combo_args.long_call_distance_pct),
                "Long Put Dist %": float(combo_args.long_put_distance_pct),
                "Total Trades": 0,
                "Total Net Profit (₹)": np.nan,
                "Win Rate (%)": np.nan,
                "Profit Factor": np.nan,
                "Maximum Drawdown (%)": np.nan,
                "Sharpe Ratio": np.nan,
            }

        trades = pd.DataFrame(trade_records)
        trades["trade_date"] = pd.to_datetime(trades["trade_date"], errors="coerce").dt.date
        trades = trades.dropna(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
        if trades.empty:
            return {
                "Short Call Dist %": call_dist,
                "Short Put Dist %": put_dist,
                "Long Call Dist %": float(combo_args.long_call_distance_pct),
                "Long Put Dist %": float(combo_args.long_put_distance_pct),
                "Total Trades": 0,
                "Total Net Profit (₹)": np.nan,
                "Win Rate (%)": np.nan,
                "Profit Factor": np.nan,
                "Maximum Drawdown (%)": np.nan,
                "Sharpe Ratio": np.nan,
            }

        summary = performance_summary(trades, combo_args)
        return (
                {
                    "Short Call Dist %": call_dist,
                    "Short Put Dist %": put_dist,
                    "Long Call Dist %": float(combo_args.long_call_distance_pct),
                    "Long Put Dist %": float(combo_args.long_put_distance_pct),
                    "Total Trades": int(metric_value(summary, "Total Trades Executed", 0.0)),
                    "Total Net Profit (₹)": metric_value(summary, "Total Compounded Net Profit / Loss (INR)"),
                    "Win Rate (%)": metric_value(summary, "Overall Win Rate (%)"),
                    "Profit Factor": metric_value(summary, "Profit Factor"),
                    "Maximum Drawdown (%)": metric_value(summary, "Maximum Drawdown (%)"),
                    "Sharpe Ratio": metric_value(summary, "Annualized Sharpe Ratio"),
                }
        )

    worker_count = max(1, min(int(getattr(args, "opt_workers", 1)), total_runs))
    if worker_count == 1:
        rows = [evaluate_combo(run_no, call_dist, put_dist) for run_no, call_dist, put_dist in combos]
    else:
        print(f"Using {worker_count} optimization workers.")
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = {
                executor.submit(evaluate_combo, run_no, call_dist, put_dist): run_no
                for run_no, call_dist, put_dist in combos
            }
            for future in as_completed(futures):
                rows.append(future.result())

    leaderboard = pd.DataFrame(rows)
    if leaderboard.empty:
        print("\nWARNING: Optimization finished but no parameter rows were produced.")
        return

    leaderboard = leaderboard.sort_values("Total Net Profit (₹)", ascending=False, na_position="last").reset_index(drop=True)
    out_path = Path(args.optimize_out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    leaderboard.to_csv(out_path, index=False)

    print("\nTop 10 Real-Options Iron Condor Parameter Sets")
    display_cols = [
        "Short Call Dist %",
        "Short Put Dist %",
        "Total Net Profit (₹)",
        "Win Rate (%)",
        "Profit Factor",
        "Maximum Drawdown (%)",
        "Sharpe Ratio",
    ]
    display = leaderboard.loc[:, display_cols].head(10).copy()
    for col in display.columns:
        if pd.api.types.is_float_dtype(display[col]):
            display[col] = display[col].map(lambda value: f"{value:,.3f}" if pd.notna(value) else "")
    print(display.to_string(index=False))
    print(f"\nWrote optimization leaderboard CSV: {out_path}")


def main() -> None:
    args = normalize_cli_args(parse_args())

    if args.optimize:
        run_optimization(args)
        return

    trade_records = backtest(args)
    if not trade_records:
        print(
            "\nWARNING: No trades were produced. Check date range, pricing mode, "
            "spot/VIX files, and option data coverage.",
        )
        return

    trades = pd.DataFrame(trade_records)
    if "trade_date" in trades.columns:
        trades["trade_date"] = pd.to_datetime(trades["trade_date"], errors="coerce").dt.date
        trades = trades.dropna(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
    if trades.empty:
        print("\nWARNING: Trade records were produced but all had invalid dates.")
        return
    summary = performance_summary(trades, args)

    summary_path = Path(args.summary_out)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary.to_csv(summary_path, index=False)

    trades_path = Path(args.trades_out)
    trades_path.parent.mkdir(parents=True, exist_ok=True)
    trades.to_csv(trades_path, index=False)

    save_equity_curve(trades, args.equity_curve_out, args.starting_capital)

    print("\nUnbiased Iron Condor Backtest Summary")
    display = summary.copy()
    for col in display.columns:
        if pd.api.types.is_float_dtype(display[col]):
            display[col] = display[col].map(lambda value: f"{value:,.3f}" if pd.notna(value) else "")
    print(display.to_string(index=False))
    print(f"\nWrote summary CSV: {summary_path}")
    print(f"Wrote trade ledger CSV: {trades_path}")
    print(f"Wrote equity curve PNG: {args.equity_curve_out}")


if __name__ == "__main__":
    main()
