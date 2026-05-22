#!/usr/bin/env python3
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
from pathlib import Path

import pandas as pd

import backtest_intraday_credit_spread as bt
import backtest_zlema_option_buy as zbuy
from backtest_data_loader import BacktestDataLoader, LoaderConfig


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run both backtest strategies with one shared DuckDB loader.")
    parser.add_argument("--start-date", default="2024-10-01")
    parser.add_argument("--end-date", default="2026-03-24")
    parser.add_argument("--signal-scope", default="spot", choices=["spot", "nearest-expiry", "all-expiries"])
    parser.add_argument("--expiry-day-mode", default="all", choices=["all", "exclude", "only"])
    parser.add_argument("--num-lots", type=int, default=1)
    parser.add_argument("--lot-size", type=int, default=bt.LOT_SIZE_NIFTY)
    parser.add_argument("--data-dir", default="data/processed/nifty_options_parquet")
    parser.add_argument("--spot-file", default="data/processed/nifty_spot_1min.parquet")
    parser.add_argument("--date-cache-dir", default="data/cache/nifty_options_by_trade_date")
    parser.add_argument("--rebuild-date-cache", action="store_true")
    parser.add_argument("--brokerage-per-order", type=float, default=20.0)
    parser.add_argument("--exchange-txn-rate", type=float, default=0.0003553)
    parser.add_argument("--sebi-rate", type=float, default=0.000001)
    parser.add_argument("--stamp-duty-rate", type=float, default=0.00003)
    parser.add_argument("--gst-rate", type=float, default=0.18)
    parser.add_argument("--slippage-per-unit", type=float, default=0.5)
    parser.add_argument("--output-dir", default="data/backtest_results")
    return parser.parse_args()


def build_credit_args(base: argparse.Namespace) -> argparse.Namespace:
    args = copy.deepcopy(base)
    args.strategy = "credit_spread"
    args.entry_start = getattr(base, "entry_start", "09:45")
    args.entry_end = getattr(base, "entry_end", "10:30")
    args.exit_time = getattr(base, "exit_time", "15:15")
    args.short_otm = getattr(base, "short_otm", 3)
    args.long_otm = getattr(base, "long_otm", 8)
    args.profit_target_pct_credit = getattr(base, "profit_target_pct_credit", 0.5)
    args.stop_loss_pct_credit = getattr(base, "stop_loss_pct_credit", 0.75)
    args.brokerage_per_order = getattr(base, "brokerage_per_order", 20.0)
    args.exchange_txn_rate = getattr(base, "exchange_txn_rate", 0.0003553)
    args.sebi_rate = getattr(base, "sebi_rate", 0.000001)
    args.stamp_duty_rate = getattr(base, "stamp_duty_rate", 0.00003)
    args.gst_rate = getattr(base, "gst_rate", 0.18)
    args.slippage_per_unit = getattr(base, "slippage_per_unit", 0.5)
    args.breakeven_trigger_pct_credit = getattr(base, "breakeven_trigger_pct_credit", 0.25)
    args.enable_roll = getattr(base, "enable_roll", False)
    args.max_rolls = getattr(base, "max_rolls", 1)
    args.roll_trigger_pct_credit = getattr(base, "roll_trigger_pct_credit", 0.75)
    args.roll_distance_strikes = getattr(base, "roll_distance_strikes", 1)
    return args


def build_zlema_args(base: argparse.Namespace) -> argparse.Namespace:
    args = copy.deepcopy(base)
    args.strategy = "zlema_buy"
    args.trade_side = getattr(base, "trade_side", "Both")
    args.max_trades_per_day = getattr(base, "max_trades_per_day", 2)
    args.cooldown_bars = getattr(base, "cooldown_bars", 6)
    args.morning_start = getattr(base, "morning_start", "09:25")
    args.morning_end = getattr(base, "morning_end", "11:45")
    args.afternoon_start = getattr(base, "afternoon_start", "13:00")
    args.afternoon_end = getattr(base, "afternoon_end", "14:45")
    args.squareoff_start = getattr(base, "squareoff_start", "15:00")
    args.squareoff_end = getattr(base, "squareoff_end", "15:15")
    args.zlema_length = getattr(base, "zlema_length", 23)
    args.zlema_slope_bars = getattr(base, "zlema_slope_bars", 5)
    args.min_body_pct = getattr(base, "min_body_pct", 0.45)
    args.use_pullback = getattr(base, "use_pullback", True)
    args.pullback_bars = getattr(base, "pullback_bars", 6)
    args.use_htf_trend = getattr(base, "use_htf_trend", True)
    args.rsi_length = getattr(base, "rsi_length", 12)
    args.rsi_bull_min = getattr(base, "rsi_bull_min", 55)
    args.rsi_bull_max = getattr(base, "rsi_bull_max", 73)
    args.rsi_bear_min = getattr(base, "rsi_bear_min", 26)
    args.rsi_bear_max = getattr(base, "rsi_bear_max", 43)
    args.itm_offset = getattr(base, "itm_offset", 150)
    args.stop_loss_pct = getattr(base, "stop_loss_pct", 15)
    args.partial_exit_pct = getattr(base, "partial_exit_pct", 25)
    args.full_target_pct = getattr(base, "full_target_pct", 55)
    args.sl_change_pct = getattr(base, "sl_change_pct", 27)
    args.adverse_exit_minutes = getattr(base, "adverse_exit_minutes", 150)
    args.brokerage_per_order = getattr(base, "brokerage_per_order", 20.0)
    args.exchange_txn_rate = getattr(base, "exchange_txn_rate", 0.0003553)
    args.sebi_rate = getattr(base, "sebi_rate", 0.000001)
    args.stamp_duty_rate = getattr(base, "stamp_duty_rate", 0.00003)
    args.gst_rate = getattr(base, "gst_rate", 0.18)
    args.slippage_per_unit = getattr(base, "slippage_per_unit", 0.5)
    return args


def write_strategy_output(output_dir: Path, name: str, trades: list, params: argparse.Namespace) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    trade_path = output_dir / f"{name}_trades.csv"
    summary_path = output_dir / f"{name}_summary.json"
    df = pd.DataFrame([t.__dict__ for t in trades])
    df.to_csv(trade_path, index=False)
    summary = bt.summarize(trades)
    payload = {"strategy": name, "summary": summary, "params": vars(params), "trades_csv": str(trade_path)}
    summary_path.write_text(json.dumps(payload, indent=2))
    return payload


def main() -> None:
    args = parse_args()
    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = Path(args.output_dir) / run_id

    credit_args = build_credit_args(args)
    zlema_args = build_zlema_args(args)

    config = LoaderConfig(start_date=args.start_date, end_date=args.end_date)
    with BacktestDataLoader(config) as loader:
        credit_trades = (
            bt.backtest_spot_signal(credit_args, loader=loader)
            if credit_args.signal_scope == "spot"
            else bt.backtest_all_expiries_signal(credit_args, loader=loader)
            if credit_args.signal_scope == "all-expiries"
            else bt.backtest_nearest_expiry_signal(credit_args, loader=loader)
        )
        zlema_trades = zbuy.backtest(zlema_args, loader=loader)

    credit_payload = write_strategy_output(output_dir, "credit_spread", credit_trades, credit_args)
    zlema_payload = write_strategy_output(output_dir, "zlema_buy", zlema_trades, zlema_args)
    combined = {
        "run_id": run_id,
        "output_dir": str(output_dir),
        "strategies": {
            "credit_spread": credit_payload["summary"],
            "zlema_buy": zlema_payload["summary"],
        },
    }
    (output_dir / "run_all_summary.json").write_text(json.dumps(combined, indent=2))
    print(json.dumps(combined, indent=2))


if __name__ == "__main__":
    main()
