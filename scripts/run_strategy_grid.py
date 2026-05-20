#!/usr/bin/env python3
from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path

import pandas as pd

import backtest_intraday_credit_spread as bt


def parse_csv_list(value: str, cast):
    return [cast(x.strip()) for x in value.split(",") if x.strip()]


def parse_roll_flags(value: str) -> list[bool]:
    out = []
    for item in value.split(","):
        item = item.strip().lower()
        if not item:
            continue
        if item in {"on", "true", "1", "yes"}:
            out.append(True)
        elif item in {"off", "false", "0", "no"}:
            out.append(False)
        else:
            raise SystemExit(f"Unsupported roll option: {item}")
    return out


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run parameter permutations for the intraday credit spread strategy."
    )
    parser.add_argument("--data-dir", default="data/processed/nifty_options_parquet")
    parser.add_argument("--spot-file", default="data/processed/nifty_spot_1min.parquet")
    parser.add_argument("--start-date", default="2024-10-01")
    parser.add_argument("--end-date", default="2026-03-24")
    parser.add_argument("--entry-starts", default="09:45")
    parser.add_argument("--entry-ends", default="10:15,10:30")
    parser.add_argument("--exit-times", default="15:00,15:15")
    parser.add_argument("--short-otms", default="3,4,5")
    parser.add_argument("--long-otms", default="6,8,10")
    parser.add_argument("--profit-targets", default="0.3,0.4,0.5,0.6")
    parser.add_argument("--stop-losses", default="0.4,0.5,0.6,0.75")
    parser.add_argument("--breakeven-triggers", default="0,0.25")
    parser.add_argument("--roll-options", default="off,on")
    parser.add_argument("--roll-triggers", default="0.75")
    parser.add_argument("--roll-distances", default="1")
    parser.add_argument("--signal-scopes", default="spot")
    parser.add_argument("--min-trades", type=int, default=40)
    parser.add_argument("--top-n", type=int, default=20)
    parser.add_argument("--date-cache-dir", default="data/cache/nifty_options_by_trade_date")
    parser.add_argument("--rebuild-date-cache", action="store_true")
    parser.add_argument("--brokerage-per-order", type=float, default=20.0)
    parser.add_argument("--slippage-per-unit", type=float, default=0.0)
    parser.add_argument("--output-dir", default="data/analysis/strategy_grid")
    return parser.parse_args()


def trades_to_metrics(trades: list[bt.Trade]) -> dict:
    if not trades:
        return {
            "trades": 0,
            "win_rate": 0.0,
            "total_pnl_lot": 0.0,
            "avg_monthly_pnl_lot": 0.0,
            "max_drawdown_lot": 0.0,
            "profit_factor": 0.0,
            "profit_month_ratio": 0.0,
            "avg_winner_lot": 0.0,
            "avg_loser_lot": 0.0,
            "best_month_lot": 0.0,
            "worst_month_lot": 0.0,
            "monthly_vol_lot": 0.0,
            "rolled_trade_ratio": 0.0,
            "breakeven_trade_ratio": 0.0,
            "avg_charge_per_trade": 0.0,
            "score": -1e18,
        }

    df = pd.DataFrame([t.__dict__ for t in trades])
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df["month"] = df["trade_date"].dt.to_period("M")

    wins = df[df["pnl_lot"] > 0]["pnl_lot"]
    losses = df[df["pnl_lot"] < 0]["pnl_lot"]
    gross_profit = float(wins.sum())
    gross_loss = float(-losses.sum())
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else 999.0

    equity = df["pnl_lot"].cumsum()
    peak = equity.cummax()
    drawdown = equity - peak
    max_drawdown = float(drawdown.min())

    month_pnl = df.groupby("month")["pnl_lot"].sum()
    profitable_months = int((month_pnl > 0).sum())
    months = int(len(month_pnl))

    score = (
        float(df["pnl_lot"].sum())
        + 0.5 * float(month_pnl.mean())
        + 3000.0 * (profitable_months / months if months else 0.0)
        + 500.0 * float(df["pnl_lot"].mean())
        - 0.75 * abs(max_drawdown)
    )

    return {
        "trades": int(len(df)),
        "win_rate": float((df["pnl_lot"] > 0).mean()),
        "total_pnl_lot": float(df["pnl_lot"].sum()),
        "avg_monthly_pnl_lot": float(month_pnl.mean()) if months else 0.0,
        "max_drawdown_lot": max_drawdown,
        "profit_factor": float(profit_factor),
        "profit_month_ratio": float(profitable_months / months) if months else 0.0,
        "avg_winner_lot": float(wins.mean()) if not wins.empty else 0.0,
        "avg_loser_lot": float(losses.mean()) if not losses.empty else 0.0,
        "best_month_lot": float(month_pnl.max()) if months else 0.0,
        "worst_month_lot": float(month_pnl.min()) if months else 0.0,
        "monthly_vol_lot": float(month_pnl.std(ddof=0)) if months else 0.0,
        "rolled_trade_ratio": float(df["rolled"].mean()) if "rolled" in df.columns else 0.0,
        "breakeven_trade_ratio": float((df["exit_reason"] == "breakeven_stop").mean()),
        "avg_charge_per_trade": float(df["total_charges"].mean()) if "total_charges" in df.columns else 0.0,
        "score": float(score),
    }


def build_backtest_args(master_args: argparse.Namespace, combo: dict) -> argparse.Namespace:
    return argparse.Namespace(
        data_dir=master_args.data_dir,
        start_date=master_args.start_date,
        end_date=master_args.end_date,
        entry_start=combo["entry_start"],
        entry_end=combo["entry_end"],
        exit_time=combo["exit_time"],
        short_otm=combo["short_otm"],
        long_otm=combo["long_otm"],
        profit_target_pct_credit=combo["profit_target_pct_credit"],
        stop_loss_pct_credit=combo["stop_loss_pct_credit"],
        brokerage_per_order=master_args.brokerage_per_order,
        exchange_txn_rate=0.0003553,
        sebi_rate=0.000001,
        stamp_duty_rate=0.00003,
        gst_rate=0.18,
        slippage_per_unit=master_args.slippage_per_unit,
        breakeven_trigger_pct_credit=combo["breakeven_trigger_pct_credit"],
        enable_roll=combo["enable_roll"],
        max_rolls=1,
        roll_trigger_pct_credit=combo["roll_trigger_pct_credit"],
        roll_distance_strikes=combo["roll_distance_strikes"],
        spot_file=master_args.spot_file,
        date_cache_dir=master_args.date_cache_dir,
        rebuild_date_cache=False,
        signal_scope=combo["signal_scope"],
        out_trades="",
        out_summary="",
    )


def run_strategy(backtest_args: argparse.Namespace) -> list[bt.Trade]:
    if backtest_args.signal_scope == "spot":
        return bt.backtest_spot_signal(backtest_args)
    if backtest_args.signal_scope == "all-expiries":
        return bt.backtest_all_expiries_signal(backtest_args)
    return bt.backtest_nearest_expiry_signal(backtest_args)


def main() -> None:
    args = parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    signal_scopes = parse_csv_list(args.signal_scopes, str)
    short_otms = parse_csv_list(args.short_otms, int)
    long_otms = parse_csv_list(args.long_otms, int)
    profit_targets = parse_csv_list(args.profit_targets, float)
    stop_losses = parse_csv_list(args.stop_losses, float)
    breakeven_triggers = parse_csv_list(args.breakeven_triggers, float)
    roll_options = parse_roll_flags(args.roll_options)
    roll_triggers = parse_csv_list(args.roll_triggers, float)
    roll_distances = parse_csv_list(args.roll_distances, int)
    entry_starts = parse_csv_list(args.entry_starts, str)
    entry_ends = parse_csv_list(args.entry_ends, str)
    exit_times = parse_csv_list(args.exit_times, str)

    if "all-expiries" in signal_scopes:
        bt.ensure_date_cache(Path(args.data_dir), Path(args.date_cache_dir), rebuild=args.rebuild_date_cache)

    results = []
    combos = itertools.product(
        signal_scopes,
        entry_starts,
        entry_ends,
        exit_times,
        short_otms,
        long_otms,
        profit_targets,
        stop_losses,
        breakeven_triggers,
        roll_options,
        roll_triggers,
        roll_distances,
    )

    run_id = 0
    for (
        signal_scope,
        entry_start,
        entry_end,
        exit_time,
        short_otm,
        long_otm,
        profit_target,
        stop_loss,
        breakeven_trigger,
        enable_roll,
        roll_trigger,
        roll_distance,
    ) in combos:
        if long_otm <= short_otm:
            continue
        if not enable_roll and (roll_trigger != roll_triggers[0] or roll_distance != roll_distances[0]):
            continue

        combo = {
            "signal_scope": signal_scope,
            "entry_start": entry_start,
            "entry_end": entry_end,
            "exit_time": exit_time,
            "short_otm": short_otm,
            "long_otm": long_otm,
            "profit_target_pct_credit": profit_target,
            "stop_loss_pct_credit": stop_loss,
            "breakeven_trigger_pct_credit": breakeven_trigger,
            "enable_roll": enable_roll,
            "roll_trigger_pct_credit": roll_trigger,
            "roll_distance_strikes": roll_distance,
        }
        backtest_args = build_backtest_args(args, combo)
        trades = run_strategy(backtest_args)
        metrics = trades_to_metrics(trades)
        if metrics["trades"] < args.min_trades:
            continue

        run_id += 1
        results.append({"run_id": run_id, **combo, **metrics})

    if not results:
        raise SystemExit("No strategy combinations passed the filters.")

    df = pd.DataFrame(results).sort_values(
        ["score", "total_pnl_lot", "profit_factor", "win_rate"],
        ascending=[False, False, False, False],
    )
    df["rank"] = range(1, len(df) + 1)

    full_csv = output_dir / "strategy_grid_results.csv"
    top_csv = output_dir / "strategy_grid_top.csv"
    best_json = output_dir / "best_strategy.json"
    best_md = output_dir / "best_strategy.md"

    df.to_csv(full_csv, index=False)
    df.head(args.top_n).to_csv(top_csv, index=False)

    best = df.iloc[0].to_dict()
    best_json.write_text(json.dumps(best, indent=2))
    best_md.write_text(
        "\n".join(
            [
                "# Best Strategy",
                "",
                f"- `signal_scope`: {best['signal_scope']}",
                f"- `entry_start`: {best['entry_start']}",
                f"- `entry_end`: {best['entry_end']}",
                f"- `exit_time`: {best['exit_time']}",
                f"- `short_otm`: {int(best['short_otm'])}",
                f"- `long_otm`: {int(best['long_otm'])}",
                f"- `profit_target_pct_credit`: {best['profit_target_pct_credit']}",
                f"- `stop_loss_pct_credit`: {best['stop_loss_pct_credit']}",
                f"- `breakeven_trigger_pct_credit`: {best['breakeven_trigger_pct_credit']}",
                f"- `enable_roll`: {bool(best['enable_roll'])}",
                f"- `roll_trigger_pct_credit`: {best['roll_trigger_pct_credit']}",
                f"- `roll_distance_strikes`: {int(best['roll_distance_strikes'])}",
                "",
                "## Metrics",
                "",
                f"- `trades`: {int(best['trades'])}",
                f"- `win_rate`: {best['win_rate']:.4f}",
                f"- `total_pnl_lot`: {best['total_pnl_lot']:.2f}",
                f"- `avg_monthly_pnl_lot`: {best['avg_monthly_pnl_lot']:.2f}",
                f"- `max_drawdown_lot`: {best['max_drawdown_lot']:.2f}",
                f"- `profit_factor`: {best['profit_factor']:.4f}",
                f"- `profit_month_ratio`: {best['profit_month_ratio']:.4f}",
                f"- `rolled_trade_ratio`: {best['rolled_trade_ratio']:.4f}",
                f"- `breakeven_trade_ratio`: {best['breakeven_trade_ratio']:.4f}",
                f"- `avg_charge_per_trade`: {best['avg_charge_per_trade']:.2f}",
                f"- `score`: {best['score']:.2f}",
            ]
        )
    )

    print(f"combinations_tested={len(df)}")
    print(f"full_results={full_csv}")
    print(f"top_results={top_csv}")
    print(f"best_strategy_json={best_json}")
    print(f"best_strategy_md={best_md}")
    print(json.dumps(best, indent=2))


if __name__ == "__main__":
    main()
