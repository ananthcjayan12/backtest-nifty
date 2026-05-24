#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

import backtest_intraday_credit_spread as bt
import backtest_unbiased_iron_condor as ic
from analyze_intraday_nifty_vix_patterns import MORNING_END, SESSION_EXIT


DEFAULT_RESULTS_OUT = "data/research/real_options_strategy_lab_results.csv"
DEFAULT_TRADES_OUT = "data/research/real_options_strategy_lab_trades.csv"
DEFAULT_BEST_TRADES_OUT = "data/research/real_options_strategy_lab_best_trades.csv"
DEFAULT_GATED_RESULTS_OUT = "data/research/real_options_strategy_lab_gated_results.csv"


@dataclass(frozen=True)
class StrategyConfig:
    name: str
    kind: str
    call_dist_pct: float = 0.0
    put_dist_pct: float = 0.0
    wing_extra_pct: float = 0.0
    target_mult: float = 0.0
    stop_mult: float = 0.0
    min_credit_pct: float = 0.0
    max_debit_pct: float = 999.0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Research lab for real NIFTY option strategies using 11:00 point-in-time signals."
    )
    p.add_argument("--data-dir", default=ic.DEFAULT_OPTIONS_FULL)
    p.add_argument("--nifty-file", default=ic.DEFAULT_NIFTY)
    p.add_argument("--vix-file", default=ic.DEFAULT_VIX)
    p.add_argument("--range-details-file", default=ic.DEFAULT_DETAILS)
    p.add_argument("--start-date", default="2022-01-01")
    p.add_argument("--end-date", default="2026-03-31")
    p.add_argument("--timezone", default="Asia/Kolkata")
    p.add_argument("--vix-publication-lag-minutes", type=int, default=1)
    p.add_argument("--vix-circuit-spike-pct", type=float, default=3.0)
    p.add_argument("--expiry-day-mode", choices=["all", "exclude", "only"], default="all")
    p.add_argument("--min-dte", type=int, default=0)
    p.add_argument("--max-dte", type=int, default=14)
    p.add_argument("--lot-size", type=int, default=25)
    p.add_argument("--num-lots", type=int, default=1)
    p.add_argument("--starting-capital", type=float, default=1_000_000.0)
    p.add_argument("--slippage-per-unit", type=float, default=0.5)
    p.add_argument("--brokerage-per-order", type=float, default=20.0)
    p.add_argument("--exchange-txn-rate", type=float, default=0.0003553)
    p.add_argument("--sebi-rate", type=float, default=0.000001)
    p.add_argument("--stamp-duty-rate", type=float, default=0.00003)
    p.add_argument("--gst-rate", type=float, default=0.18)
    p.add_argument("--split-date", default="2025-01-01", help="Train/test split date for robustness columns.")
    p.add_argument(
        "--gate-lookbacks",
        default="20,40,60",
        help="Comma-separated prior-trade lookbacks for regime-gated variants.",
    )
    p.add_argument("--gate-min-trades", type=int, default=12)
    p.add_argument("--gate-min-profit-factor", type=float, default=1.0)
    p.add_argument("--gate-credit-quantile", type=float, default=0.50)
    p.add_argument("--gate-low-realized-quantile", type=float, default=0.65)
    p.add_argument("--results-out", default=DEFAULT_RESULTS_OUT)
    p.add_argument("--trades-out", default=DEFAULT_TRADES_OUT)
    p.add_argument("--best-trades-out", default=DEFAULT_BEST_TRADES_OUT)
    p.add_argument("--gated-results-out", default=DEFAULT_GATED_RESULTS_OUT)
    return p.parse_args()


def normalize_args(args: argparse.Namespace) -> argparse.Namespace:
    args.spot_file = args.nifty_file
    args.unbiased_ic_range_details_file = args.range_details_file
    args.unbiased_ic_morning_vix_state = "Flat"
    args.unbiased_ic_morning_nifty_state = "Sideways"
    return args


def parse_int_grid(value: str) -> list[int]:
    out: list[int] = []
    for item in str(value or "").split(","):
        item = item.strip()
        if item:
            out.append(int(item))
    return out


def strategy_universe() -> list[StrategyConfig]:
    configs: list[StrategyConfig] = []
    short_pairs = [(0.416, 0.453), (0.550, 0.580), (0.660, 0.713), (0.773, 0.909)]
    for call_dist, put_dist in short_pairs:
        for wing in [0.25, 0.50]:
            for min_credit in [0.04, 0.08]:
                configs.append(
                    StrategyConfig(
                        name=(
                            f"premium_ic_sc{call_dist:.3f}_sp{put_dist:.3f}_"
                            f"wing{wing:.2f}_mincr{min_credit:.2f}"
                        ),
                        kind="short_ic",
                        call_dist_pct=call_dist,
                        put_dist_pct=put_dist,
                        wing_extra_pct=wing,
                        target_mult=0.50,
                        stop_mult=1.80,
                        min_credit_pct=min_credit,
                    )
                )

    for call_dist, put_dist in [(0.550, 0.580), (0.660, 0.713), (0.773, 0.909)]:
        for min_credit in [0.18, 0.25]:
            configs.append(
                StrategyConfig(
                    name=f"short_strangle_sc{call_dist:.3f}_sp{put_dist:.3f}_mincr{min_credit:.2f}",
                    kind="short_strangle",
                    call_dist_pct=call_dist,
                    put_dist_pct=put_dist,
                    target_mult=0.50,
                    stop_mult=1.80,
                    min_credit_pct=min_credit,
                )
            )

    for target in [1.25, 1.50]:
        for max_debit in [0.80, 1.10]:
            configs.append(
                StrategyConfig(
                    name=f"long_atm_straddle_t{target:.2f}_maxdb{max_debit:.2f}",
                    kind="long_straddle",
                    target_mult=target,
                    stop_mult=0.70,
                    max_debit_pct=max_debit,
                )
            )

    for dist in [0.211, 0.416]:
        for max_debit in [0.45, 0.70]:
            configs.append(
                StrategyConfig(
                    name=f"long_otm_strangle_d{dist:.3f}_maxdb{max_debit:.2f}",
                    kind="long_strangle",
                    call_dist_pct=dist,
                    put_dist_pct=dist,
                    target_mult=1.50,
                    stop_mult=0.65,
                    max_debit_pct=max_debit,
                )
            )
    return configs


def build_day_context(aligned: pd.DataFrame, cohort: pd.DataFrame, args: argparse.Namespace) -> pd.DataFrame:
    days = pd.Index(cohort["trade_day"].unique())
    anchors = aligned[
        aligned["trade_day"].isin(days) & (aligned["trade_time"] == MORNING_END)
    ].loc[:, ["trade_day", "nifty_close", "vix_close"]]
    anchors = anchors.rename(columns={"nifty_close": "p_anchor", "vix_close": "vix_anchor_1100"})

    exits = aligned[
        aligned["trade_day"].isin(days) & (aligned["trade_time"] == SESSION_EXIT)
    ].loc[:, ["trade_day", "nifty_close"]]
    exits = exits.rename(columns={"nifty_close": "nifty_close_1515"})

    base = cohort.loc[:, ["trade_day"]].merge(anchors, on="trade_day", how="inner").merge(exits, on="trade_day", how="inner")
    base = base.dropna(subset=["p_anchor", "vix_anchor_1100", "nifty_close_1515"]).copy()
    base["vix_circuit_level"] = base["vix_anchor_1100"] * (1.0 + ic.pct_to_decimal(args.vix_circuit_spike_pct))

    window = aligned[
        aligned["trade_day"].isin(pd.Index(base["trade_day"].unique()))
        & (aligned["trade_time"] > MORNING_END)
        & (aligned["trade_time"] <= SESSION_EXIT)
    ].loc[:, ["trade_day", "timestamp", "vix_close"]]
    window = window.merge(base[["trade_day", "vix_circuit_level"]], on="trade_day", how="inner")
    vix_first = (
        window.loc[window["vix_close"] >= window["vix_circuit_level"]]
        .groupby("trade_day", observed=True)["timestamp"]
        .min()
        .rename("vix_circuit_ts")
        .reset_index()
    )
    base = base.merge(vix_first, on="trade_day", how="left")
    base["afternoon_abs_move_pct"] = (
        (base["nifty_close_1515"].astype(float) - base["p_anchor"].astype(float)).abs()
        / base["p_anchor"].astype(float)
        * 100.0
    )
    return base.sort_values("trade_day").reset_index(drop=True)


class OptionCache:
    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.entry: dict[str, pd.DataFrame] = {}
        self.legs: dict[tuple, pd.DataFrame] = {}

    def entry_snapshot(self, day: dt.date, entry_ts: pd.Timestamp) -> pd.DataFrame:
        key = day.isoformat()
        if key not in self.entry:
            self.entry[key] = ic.options_full_entry_snapshot(self.data_dir, day, entry_ts)
        return self.entry[key]

    def selected_legs(
        self,
        day: dt.date,
        start_ts: pd.Timestamp,
        end_ts: pd.Timestamp,
        expiry: dt.date,
        ce_strikes: list[int],
        pe_strikes: list[int],
    ) -> pd.DataFrame:
        key = (
            day.isoformat(),
            start_ts.isoformat(),
            end_ts.isoformat(),
            expiry.isoformat(),
            tuple(sorted(int(x) for x in ce_strikes)),
            tuple(sorted(int(x) for x in pe_strikes)),
        )
        if key not in self.legs:
            self.legs[key] = ic.options_full_selected_legs(
                self.data_dir, day, start_ts, end_ts, expiry, ce_strikes, pe_strikes
            )
        return self.legs[key]


def nearest_atm_strike(chain: pd.DataFrame, spot: float) -> int | None:
    strikes = np.array(sorted({int(x) for x in chain["strike"].dropna().unique()}), dtype=int)
    if strikes.size == 0:
        return None
    return int(strikes[np.abs(strikes - spot).argmin()])


def build_legs(config: StrategyConfig, chain: pd.DataFrame, entry_ts: pd.Timestamp, spot: float) -> list[dict] | None:
    if config.kind == "short_ic":
        short_call = ic.listed_strike_at_or_after_entry(
            chain, entry_ts, "CE", spot * (1.0 + ic.pct_to_decimal(config.call_dist_pct)), "above"
        )
        short_put = ic.listed_strike_at_or_after_entry(
            chain, entry_ts, "PE", spot * (1.0 - ic.pct_to_decimal(config.put_dist_pct)), "below"
        )
        long_call = ic.listed_strike_at_or_after_entry(
            chain,
            entry_ts,
            "CE",
            spot * (1.0 + ic.pct_to_decimal(config.call_dist_pct + config.wing_extra_pct)),
            "above",
        )
        long_put = ic.listed_strike_at_or_after_entry(
            chain,
            entry_ts,
            "PE",
            spot * (1.0 - ic.pct_to_decimal(config.put_dist_pct + config.wing_extra_pct)),
            "below",
        )
        if None in {short_call, short_put, long_call, long_put}:
            return None
        return [
            {"name": "short_call", "option_type": "CE", "strike": int(short_call), "sign": -1},
            {"name": "short_put", "option_type": "PE", "strike": int(short_put), "sign": -1},
            {"name": "long_call", "option_type": "CE", "strike": int(long_call), "sign": 1},
            {"name": "long_put", "option_type": "PE", "strike": int(long_put), "sign": 1},
        ]

    if config.kind == "short_strangle":
        short_call = ic.listed_strike_at_or_after_entry(
            chain, entry_ts, "CE", spot * (1.0 + ic.pct_to_decimal(config.call_dist_pct)), "above"
        )
        short_put = ic.listed_strike_at_or_after_entry(
            chain, entry_ts, "PE", spot * (1.0 - ic.pct_to_decimal(config.put_dist_pct)), "below"
        )
        if None in {short_call, short_put}:
            return None
        return [
            {"name": "short_call", "option_type": "CE", "strike": int(short_call), "sign": -1},
            {"name": "short_put", "option_type": "PE", "strike": int(short_put), "sign": -1},
        ]

    if config.kind == "long_straddle":
        atm = nearest_atm_strike(chain, spot)
        if atm is None:
            return None
        return [
            {"name": "long_call", "option_type": "CE", "strike": atm, "sign": 1},
            {"name": "long_put", "option_type": "PE", "strike": atm, "sign": 1},
        ]

    if config.kind == "long_strangle":
        call = ic.listed_strike_at_or_after_entry(
            chain, entry_ts, "CE", spot * (1.0 + ic.pct_to_decimal(config.call_dist_pct)), "above"
        )
        put = ic.listed_strike_at_or_after_entry(
            chain, entry_ts, "PE", spot * (1.0 - ic.pct_to_decimal(config.put_dist_pct)), "below"
        )
        if None in {call, put}:
            return None
        return [
            {"name": "long_call", "option_type": "CE", "strike": int(call), "sign": 1},
            {"name": "long_put", "option_type": "PE", "strike": int(put), "sign": 1},
        ]

    return None


def first_price(
    chain: pd.DataFrame,
    ts: pd.Timestamp,
    opt_type: str,
    strike: int,
    action: str,
    args: argparse.Namespace,
) -> tuple[float | None, pd.Timestamp | None]:
    px, px_ts = ic.option_leg_price(chain, ts, opt_type, strike, action, args, col="close")
    return px, px_ts


def leg_price_matrix(chain: pd.DataFrame, legs: list[dict], args: argparse.Namespace) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for leg in legs:
        action = "sell" if leg["sign"] == 1 else "buy"
        leg_rows = chain[
            (chain["option_type"] == leg["option_type"]) & (chain["strike"] == int(leg["strike"]))
        ][["timestamp_ist", "close"]].copy()
        if leg_rows.empty:
            return pd.DataFrame()
        leg_rows = leg_rows.sort_values("timestamp_ist").drop_duplicates("timestamp_ist", keep="last")
        leg_rows[leg["name"]] = leg_rows["close"].map(
            lambda value: bt.apply_slippage(float(value), action, float(args.slippage_per_unit))
        )
        frames.append(leg_rows[["timestamp_ist", leg["name"]]])
    out = frames[0]
    for frame in frames[1:]:
        out = out.merge(frame, on="timestamp_ist", how="inner")
    return out.sort_values("timestamp_ist").reset_index(drop=True)


def evaluate_trade(
    config: StrategyConfig,
    day_row,
    cache: OptionCache,
    args: argparse.Namespace,
) -> dict | None:
    day = pd.Timestamp(day_row.trade_day).date()
    entry_ts = pd.Timestamp.combine(day, MORNING_END).tz_localize(args.timezone)
    session_exit_ts = pd.Timestamp.combine(day, SESSION_EXIT).tz_localize(args.timezone)
    spot = float(day_row.p_anchor)

    entry_chain = cache.entry_snapshot(day, entry_ts)
    if entry_chain.empty:
        return None
    expiry = ic.nearest_expiry_from_chain(entry_chain, day)
    if expiry is None or not bt.should_trade_for_expiry_mode(day, expiry, args):
        return None
    dte = int((expiry - day).days)
    if dte < int(args.min_dte) or dte > int(args.max_dte):
        return None

    entry_chain = entry_chain[entry_chain["expiry_date"] == expiry].copy()
    if entry_chain.empty:
        return None

    legs = build_legs(config, entry_chain, entry_ts, spot)
    if not legs:
        return None

    ce_strikes = [leg["strike"] for leg in legs if leg["option_type"] == "CE"]
    pe_strikes = [leg["strike"] for leg in legs if leg["option_type"] == "PE"]
    selected = cache.selected_legs(day, entry_ts, session_exit_ts + pd.Timedelta(minutes=2), expiry, ce_strikes, pe_strikes)
    if selected.empty:
        return None

    entry_prices: dict[str, float] = {}
    entry_times: list[pd.Timestamp] = []
    for leg in legs:
        entry_action = "buy" if leg["sign"] == 1 else "sell"
        px, px_ts = first_price(selected, entry_ts, leg["option_type"], leg["strike"], entry_action, args)
        if px is None or px_ts is None:
            return None
        entry_prices[leg["name"]] = px
        entry_times.append(px_ts)

    actual_entry_ts = max(entry_times)
    matrix = leg_price_matrix(selected, legs, args)
    if matrix.empty:
        return None
    matrix = matrix[
        (matrix["timestamp_ist"] > actual_entry_ts)
        & (matrix["timestamp_ist"] <= session_exit_ts)
    ].copy()
    if matrix.empty:
        return None

    signed_entry_value = sum(float(leg["sign"]) * entry_prices[leg["name"]] for leg in legs)
    entry_credit = -signed_entry_value
    entry_debit = signed_entry_value
    if config.kind.startswith("short"):
        if entry_credit <= 0 or (entry_credit / spot * 100.0) < config.min_credit_pct:
            return None
    else:
        if entry_debit <= 0 or (entry_debit / spot * 100.0) > config.max_debit_pct:
            return None

    signed_exit_value = np.zeros(len(matrix), dtype=float)
    for leg in legs:
        signed_exit_value += float(leg["sign"]) * matrix[leg["name"]].astype(float).to_numpy()
    matrix["gross_pnl_per_unit"] = signed_exit_value - signed_entry_value

    if config.kind.startswith("short"):
        matrix["close_debit"] = np.maximum(0.0, -signed_exit_value)
        target_hit = matrix["close_debit"] <= entry_credit * config.target_mult
        stop_hit = matrix["close_debit"] >= entry_credit * config.stop_mult
    else:
        matrix["close_value"] = np.maximum(0.0, signed_exit_value)
        target_hit = matrix["close_value"] >= entry_debit * config.target_mult
        stop_hit = matrix["close_value"] <= entry_debit * config.stop_mult

    event = pd.Series(False, index=matrix.index)
    exit_reason = pd.Series("TIME_EXIT", index=matrix.index, dtype=object)
    event |= target_hit
    exit_reason.loc[target_hit] = "TARGET"
    stop_only = stop_hit & ~target_hit
    event |= stop_only
    exit_reason.loc[stop_only] = "STOP"

    vix_ts = pd.Timestamp(day_row.vix_circuit_ts) if pd.notna(day_row.vix_circuit_ts) else pd.NaT
    if config.kind.startswith("short") and pd.notna(vix_ts):
        vix_hit = matrix["timestamp_ist"] >= vix_ts
        first_non_vix = matrix.loc[event, "timestamp_ist"].min() if event.any() else pd.NaT
        if vix_hit.any() and (pd.isna(first_non_vix) or vix_ts <= first_non_vix):
            event = vix_hit
            exit_reason = pd.Series("VIX_CIRCUIT", index=matrix.index, dtype=object)

    exit_row = matrix.loc[event].iloc[0] if event.any() else matrix.iloc[-1]
    reason = str(exit_reason.loc[exit_row.name]) if event.any() else "TIME_EXIT"
    exit_ts = pd.Timestamp(exit_row["timestamp_ist"])
    gross_pnl_per_unit = float(exit_row["gross_pnl_per_unit"])

    qty = int(args.num_lots) * int(args.lot_size)
    executions: list[dict] = []
    for leg in legs:
        entry_action = "buy" if leg["sign"] == 1 else "sell"
        exit_action = "sell" if leg["sign"] == 1 else "buy"
        executions.append(
            {"ts": actual_entry_ts, "action": entry_action, "price": entry_prices[leg["name"]], "qty": qty, "leg": leg["name"]}
        )
        executions.append(
            {"ts": exit_ts, "action": exit_action, "price": float(exit_row[leg["name"]]), "qty": qty, "leg": leg["name"]}
        )

    charges = bt.charge_breakdown(executions, args)
    pnl_rupees = gross_pnl_per_unit * qty - float(charges["total_charges"])
    entry_net = entry_credit if config.kind.startswith("short") else -entry_debit

    return {
        "config_name": config.name,
        "strategy_kind": config.kind,
        "trade_date": day.isoformat(),
        "entry_time": actual_entry_ts.isoformat(),
        "exit_time": exit_ts.isoformat(),
        "expiry": expiry.isoformat(),
        "dte": dte,
        "spot_entry": spot,
        "spot_exit_1515": float(day_row.nifty_close_1515),
        "entry_net_credit": float(entry_net),
        "entry_credit_pct": float(entry_credit / spot * 100.0) if config.kind.startswith("short") else 0.0,
        "entry_debit_pct": float(entry_debit / spot * 100.0) if not config.kind.startswith("short") else 0.0,
        "gross_pnl_per_unit": gross_pnl_per_unit,
        "pnl_per_unit": gross_pnl_per_unit - float(charges["total_charges"]) / qty,
        "pnl_rupees": pnl_rupees,
        "total_charges": float(charges["total_charges"]),
        "exit_reason": reason,
        "lot_size": int(args.lot_size),
        "num_lots": int(args.num_lots),
        "quantity": qty,
        "legs": "|".join(f"{leg['name']}:{leg['option_type']}:{leg['strike']}:{leg['sign']}" for leg in legs),
    }


def max_drawdown(equity: pd.Series) -> tuple[float, int]:
    peak = equity.cummax()
    dd = equity / peak - 1.0
    max_duration = 0
    current = 0
    for underwater in dd.lt(0):
        if underwater:
            current += 1
            max_duration = max(max_duration, current)
        else:
            current = 0
    return float(dd.min() * 100.0), int(max_duration)


def summarize_config(trades: pd.DataFrame, config_name: str, args: argparse.Namespace) -> dict:
    x = trades[trades["config_name"] == config_name].copy()
    if x.empty:
        return {"config_name": config_name, "total_trades": 0}
    x["trade_date"] = pd.to_datetime(x["trade_date"], errors="coerce")
    x = x.sort_values("trade_date")
    pnl = x["pnl_rupees"].astype(float)
    equity = float(args.starting_capital) + pnl.cumsum()
    dd_pct, dd_days = max_drawdown(pd.concat([pd.Series([args.starting_capital]), equity], ignore_index=True))
    gross_profit = float(pnl[pnl > 0].sum())
    gross_loss = float(pnl[pnl < 0].sum())
    returns = pnl / float(args.starting_capital)
    split = pd.Timestamp(args.split_date)
    train = x[x["trade_date"] < split]["pnl_rupees"].astype(float)
    test = x[x["trade_date"] >= split]["pnl_rupees"].astype(float)
    exit_counts = x["exit_reason"].value_counts()
    return {
        "config_name": config_name,
        "strategy_kind": str(x["strategy_kind"].iloc[0]),
        "total_trades": int(len(x)),
        "net_pnl_inr": float(pnl.sum()),
        "train_pnl_inr": float(train.sum()) if not train.empty else 0.0,
        "test_pnl_inr": float(test.sum()) if not test.empty else 0.0,
        "win_rate_pct": float((pnl > 0).mean() * 100.0),
        "avg_pnl_inr": float(pnl.mean()),
        "profit_factor": gross_profit / abs(gross_loss) if gross_loss < 0 else np.nan,
        "max_drawdown_pct": dd_pct,
        "max_drawdown_days": dd_days,
        "annualized_sharpe": float((returns.mean() / returns.std(ddof=1)) * math.sqrt(252.0))
        if len(returns) > 1 and returns.std(ddof=1) != 0
        else np.nan,
        "target_exits": int(exit_counts.get("TARGET", 0)),
        "stop_exits": int(exit_counts.get("STOP", 0)),
        "vix_exits": int(exit_counts.get("VIX_CIRCUIT", 0)),
        "time_exits": int(exit_counts.get("TIME_EXIT", 0)),
    }


def add_context_features(trades: pd.DataFrame, context: pd.DataFrame) -> pd.DataFrame:
    ctx = context.loc[:, ["trade_day", "afternoon_abs_move_pct"]].copy()
    ctx["trade_date"] = pd.to_datetime(ctx["trade_day"]).dt.date
    out = trades.copy()
    out["trade_date"] = pd.to_datetime(out["trade_date"], errors="coerce").dt.date
    return out.merge(ctx[["trade_date", "afternoon_abs_move_pct"]], on="trade_date", how="left")


def regime_gated_variants(trades: pd.DataFrame, context: pd.DataFrame, args: argparse.Namespace) -> pd.DataFrame:
    """Create walk-forward trade/no-trade variants for short-premium configs.

    The gate uses only prior realized movement and prior strategy performance.
    The only same-day feature is entry_credit_pct, which is known at 11:00
    before the trade is accepted.
    """
    lookbacks = parse_int_grid(args.gate_lookbacks)
    if not lookbacks:
        return pd.DataFrame()

    base = add_context_features(trades, context)
    base["trade_date_ts"] = pd.to_datetime(base["trade_date"])
    base = base[base["strategy_kind"].astype(str).str.startswith("short")].copy()
    if base.empty:
        return pd.DataFrame()

    ctx = context.loc[:, ["trade_day", "afternoon_abs_move_pct"]].copy()
    ctx["trade_date_ts"] = pd.to_datetime(ctx["trade_day"]).dt.tz_localize(None).dt.normalize()
    ctx = ctx.drop_duplicates("trade_date_ts").sort_values("trade_date_ts").reset_index(drop=True)
    min_trades = int(args.gate_min_trades)
    gated_frames: list[pd.DataFrame] = []

    for lookback in lookbacks:
        prior_move = ctx["afternoon_abs_move_pct"].shift(1)
        ctx_feature = pd.DataFrame({"trade_date_ts": ctx["trade_date_ts"]})
        ctx_feature["gate_trailing_move_mean"] = prior_move.rolling(lookback, min_periods=min_trades).mean()
        ctx_feature["gate_low_move_threshold"] = prior_move.expanding(min_periods=min_trades).quantile(
            float(args.gate_low_realized_quantile)
        )
        ctx_feature["gate_low_realized"] = (
            ctx_feature["gate_trailing_move_mean"] <= ctx_feature["gate_low_move_threshold"]
        )

        pieces: list[pd.DataFrame] = []
        for config_name, group in base.groupby("config_name", sort=False):
            g = group.sort_values("trade_date_ts").copy()
            shifted_pnl = g["pnl_rupees"].astype(float).shift(1)
            shifted_credit = g["entry_credit_pct"].astype(float).shift(1)
            prior_gp = shifted_pnl.clip(lower=0).rolling(lookback, min_periods=min_trades).sum()
            prior_gl = shifted_pnl.clip(upper=0).rolling(lookback, min_periods=min_trades).sum()
            g["gate_prior_trades"] = shifted_pnl.rolling(lookback, min_periods=min_trades).count()
            g["gate_prior_pnl"] = shifted_pnl.rolling(lookback, min_periods=min_trades).sum()
            g["gate_prior_pf"] = np.where(prior_gl < 0, prior_gp / prior_gl.abs(), np.nan)
            g["gate_credit_threshold"] = shifted_credit.rolling(lookback, min_periods=min_trades).quantile(
                float(args.gate_credit_quantile)
            )
            g["gate_credit_rich"] = g["entry_credit_pct"].astype(float) >= g["gate_credit_threshold"]
            g = g.merge(ctx_feature, on="trade_date_ts", how="left")
            gate = (
                g["gate_low_realized"].fillna(False)
                & g["gate_credit_rich"].fillna(False)
                & (g["gate_prior_trades"] >= min_trades)
                & (g["gate_prior_pnl"] > 0)
                & (g["gate_prior_pf"] >= float(args.gate_min_profit_factor))
            )
            selected = g.loc[gate].copy()
            if selected.empty:
                continue
            selected["base_config_name"] = config_name
            selected["config_name"] = f"gated_lb{lookback}_{config_name}"
            selected["gate_lookback"] = lookback
            pieces.append(selected)
        if pieces:
            gated_frames.append(pd.concat(pieces, ignore_index=True))

    if not gated_frames:
        return pd.DataFrame()
    return pd.concat(gated_frames, ignore_index=True)


def main() -> None:
    args = normalize_args(parse_args())
    aligned, cohort = ic.prepare_signal_context(args)
    if cohort.empty:
        print("No Flat+Sideways cohort found.")
        return
    context = build_day_context(aligned, cohort, args)
    configs = strategy_universe()
    cache = OptionCache(args.data_dir)

    print(f"Running real-options strategy lab on {len(context)} cohort days and {len(configs)} configs.")
    records: list[dict] = []
    for idx, config in enumerate(configs, start=1):
        print(f"[{idx:02d}/{len(configs):02d}] {config.name}", flush=True)
        for row in context.itertuples(index=False):
            rec = evaluate_trade(config, row, cache, args)
            if rec is not None:
                records.append(rec)

    if not records:
        print("No trades generated by the strategy lab.")
        return

    trades = pd.DataFrame(records)
    gated_trades = regime_gated_variants(trades, context, args)
    analysis_trades = trades if gated_trades.empty else pd.concat([trades, gated_trades], ignore_index=True)
    summaries = pd.DataFrame(
        [summarize_config(analysis_trades, name, args) for name in sorted(analysis_trades["config_name"].unique())]
    )
    summaries = summaries.sort_values(
        ["test_pnl_inr", "net_pnl_inr", "profit_factor"],
        ascending=[False, False, False],
        na_position="last",
    ).reset_index(drop=True)

    results_path = Path(args.results_out)
    trades_path = Path(args.trades_out)
    best_trades_path = Path(args.best_trades_out)
    gated_results_path = Path(args.gated_results_out)
    results_path.parent.mkdir(parents=True, exist_ok=True)
    trades_path.parent.mkdir(parents=True, exist_ok=True)
    best_trades_path.parent.mkdir(parents=True, exist_ok=True)
    gated_results_path.parent.mkdir(parents=True, exist_ok=True)
    summaries.to_csv(results_path, index=False)
    trades.to_csv(trades_path, index=False)
    if gated_trades.empty:
        pd.DataFrame().to_csv(gated_results_path, index=False)
    else:
        gated_names = sorted(gated_trades["config_name"].unique())
        gated_summaries = summaries[summaries["config_name"].isin(gated_names)].copy()
        gated_summaries.to_csv(gated_results_path, index=False)

    best_name = str(summaries.iloc[0]["config_name"])
    best_trades = analysis_trades[analysis_trades["config_name"] == best_name].sort_values("trade_date")
    best_trades.to_csv(best_trades_path, index=False)

    display_cols = [
        "config_name",
        "strategy_kind",
        "total_trades",
        "net_pnl_inr",
        "test_pnl_inr",
        "win_rate_pct",
        "profit_factor",
        "max_drawdown_pct",
        "annualized_sharpe",
    ]
    display = summaries.loc[:, display_cols].head(12).copy()
    for col in display.select_dtypes(include=["float"]).columns:
        display[col] = display[col].map(lambda value: f"{value:,.2f}" if pd.notna(value) else "")
    print("\nTop Strategy Lab Results")
    print(display.to_string(index=False))
    print(f"\nBest config: {best_name}")
    print(f"Wrote results: {results_path}")
    print(f"Wrote gated results: {gated_results_path}")
    print(f"Wrote all trades: {trades_path}")
    print(f"Wrote best trades: {best_trades_path}")


if __name__ == "__main__":
    main()
