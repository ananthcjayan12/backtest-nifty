#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pyarrow.dataset as ds

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from new_logic import Nifty50StrategyConfig, prepare_nifty_signals, resolve_option_strike
from backtest_intraday_credit_spread import (
    LOT_SIZE_NIFTY,
    apply_slippage,
    charge_breakdown,
    load_spot_signals,
    summarize,
)


@dataclass
class BuyTrade:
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
    parser = argparse.ArgumentParser(description="Backtest ZLEMA/RSI NIFTY option buying strategy.")
    parser.add_argument("--data-dir", default="data/processed/nifty_options_parquet")
    parser.add_argument("--spot-file", default="data/processed/nifty_spot_1min.parquet")
    parser.add_argument("--start-date", default="2024-10-01")
    parser.add_argument("--end-date", default="2026-03-24")
    parser.add_argument("--trade-side", default="Both", choices=["Both", "CE only", "PE only"])
    parser.add_argument("--max-trades-per-day", type=int, default=2)
    parser.add_argument("--cooldown-bars", type=int, default=6)
    parser.add_argument("--morning-start", default="09:25")
    parser.add_argument("--morning-end", default="11:45")
    parser.add_argument("--afternoon-start", default="13:00")
    parser.add_argument("--afternoon-end", default="14:45")
    parser.add_argument("--squareoff-start", default="15:00")
    parser.add_argument("--squareoff-end", default="15:15")
    parser.add_argument("--zlema-length", type=int, default=23)
    parser.add_argument("--zlema-slope-bars", type=int, default=5)
    parser.add_argument("--min-body-pct", type=float, default=0.45)
    parser.add_argument("--use-pullback", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--pullback-bars", type=int, default=6)
    parser.add_argument("--use-htf-trend", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--rsi-length", type=int, default=12)
    parser.add_argument("--rsi-bull-min", type=float, default=55)
    parser.add_argument("--rsi-bull-max", type=float, default=73)
    parser.add_argument("--rsi-bear-min", type=float, default=26)
    parser.add_argument("--rsi-bear-max", type=float, default=43)
    parser.add_argument("--strike-selection", default="ITM", choices=["ITM", "ATM", "OTM"])
    parser.add_argument("--strike-offset-points", type=int, default=150)
    parser.add_argument("--itm-offset", type=int, default=150)
    parser.add_argument("--stop-loss-pct", type=float, default=15)
    parser.add_argument("--partial-exit-pct", type=float, default=25)
    parser.add_argument("--full-target-pct", type=float, default=55)
    parser.add_argument("--sl-change-pct", type=float, default=27)
    parser.add_argument("--adverse-exit-minutes", type=int, default=150)
    parser.add_argument("--num-lots", type=int, default=1)
    parser.add_argument("--lot-size", type=int, default=None)
    parser.add_argument(
        "--expiry-day-mode",
        choices=["all", "exclude", "only"],
        default="all",
        help="Trade all days, exclude expiry days, or trade only expiry days.",
    )
    parser.add_argument("--brokerage-per-order", type=float, default=20)
    parser.add_argument("--exchange-txn-rate", type=float, default=0.0003553)
    parser.add_argument("--sebi-rate", type=float, default=0.000001)
    parser.add_argument("--stamp-duty-rate", type=float, default=0.00003)
    parser.add_argument("--gst-rate", type=float, default=0.18)
    parser.add_argument("--slippage-per-unit", type=float, default=0.5)
    parser.add_argument("--out-trades", default="data/sample/zlema_buy_trades.csv")
    parser.add_argument("--out-summary", default="data/sample/zlema_buy_summary.json")
    return parser.parse_args()


def parse_hhmm(value: str) -> dt.time:
    return dt.datetime.strptime(value, "%H:%M").time()


def config_from_args(args: argparse.Namespace) -> Nifty50StrategyConfig:
    return Nifty50StrategyConfig(
        trade_side=args.trade_side,
        max_trades_per_day=args.max_trades_per_day,
        cooldown_bars=args.cooldown_bars,
        morning_start=parse_hhmm(args.morning_start),
        morning_end=parse_hhmm(args.morning_end),
        afternoon_start=parse_hhmm(args.afternoon_start),
        afternoon_end=parse_hhmm(args.afternoon_end),
        squareoff_start=parse_hhmm(args.squareoff_start),
        squareoff_end=parse_hhmm(args.squareoff_end),
        zlema_length=args.zlema_length,
        zlema_slope_bars=args.zlema_slope_bars,
        min_body_pct=args.min_body_pct,
        use_pullback=args.use_pullback,
        pullback_bars=args.pullback_bars,
        use_htf_trend=args.use_htf_trend,
        rsi_length=args.rsi_length,
        rsi_bull_min=args.rsi_bull_min,
        rsi_bull_max=args.rsi_bull_max,
        rsi_bear_min=args.rsi_bear_min,
        rsi_bear_max=args.rsi_bear_max,
        strike_selection=str(getattr(args, "strike_selection", "ITM")).upper(),
        strike_offset_points=int(getattr(args, "strike_offset_points", getattr(args, "itm_offset", 150))),
        stop_loss_pct=args.stop_loss_pct,
        partial_exit_pct=args.partial_exit_pct,
        full_target_pct=args.full_target_pct,
        sl_change_pct=args.sl_change_pct,
    )


def atm_strike(nifty_price: float, step: int = 50) -> int:
    return int(round(nifty_price / step) * step)


def buy_strike(nifty_price: float, side: str, cfg: Nifty50StrategyConfig) -> int:
    return resolve_option_strike(nifty_price, side, cfg)


def get_option_series(chain: pd.DataFrame, side: str, strike: int, start_ts: pd.Timestamp, end_time: dt.time) -> pd.DataFrame:
    rows = chain[
        (chain["option_type"] == side)
        & (chain["strike"] == strike)
        & (chain["timestamp_ist"] >= start_ts)
        & (chain["timestamp_ist"].dt.time <= end_time)
    ][["timestamp_ist", "open", "high", "low", "close"]].sort_values("timestamp_ist")
    return rows


def should_trade_for_expiry_mode(day: dt.date, expiry: dt.date, args: argparse.Namespace) -> bool:
    mode = getattr(args, "expiry_day_mode", "all")
    is_expiry_day = day == expiry
    if mode == "exclude":
        return not is_expiry_day
    if mode == "only":
        return is_expiry_day
    return True


def parse_expiry_dirs(data_dir: Path) -> list[dt.date]:
    expiries = []
    for path in data_dir.glob("expiry_date=*"):
        try:
            expiries.append(dt.date.fromisoformat(path.name.split("=", 1)[1]))
        except ValueError:
            continue
    return sorted(expiries)


def signal_candidate_contracts(signal_frame: pd.DataFrame, start: dt.date, end: dt.date, cfg: Nifty50StrategyConfig) -> tuple[set[int], set[str]]:
    strikes: set[int] = set()
    sides: set[str] = set()
    segment_signals = signal_frame[(signal_frame.index.date >= start) & (signal_frame.index.date <= end)]
    for stamp, row in segment_signals.iterrows():
        current_time = stamp.time()
        if not (
            cfg.morning_start <= current_time <= cfg.morning_end
            or cfg.afternoon_start <= current_time <= cfg.afternoon_end
        ):
            continue
        if cfg.squareoff_start <= current_time <= cfg.squareoff_end:
            continue
        if bool(row["CE_Signal"]) and cfg.trade_side in {"Both", "CE only"}:
            sides.add("CE")
            strikes.add(buy_strike(float(row["Close"]), "CE", cfg))
        if bool(row["PE_Signal"]) and cfg.trade_side in {"Both", "PE only"}:
            sides.add("PE")
            strikes.add(buy_strike(float(row["Close"]), "PE", cfg))
    return strikes, sides


def load_buy_segment_frame(
    dataset: ds.Dataset,
    expiry: dt.date,
    start: dt.date,
    end: dt.date,
    strikes: set[int],
    sides: set[str],
) -> pd.DataFrame:
    if not strikes or not sides:
        return pd.DataFrame()
    start_ts = pd.Timestamp(start, tz="Asia/Kolkata")
    end_ts = pd.Timestamp(end + dt.timedelta(days=1), tz="Asia/Kolkata")
    table = dataset.to_table(
        filter=(
            (ds.field("expiry_date") == expiry.isoformat())
            & (ds.field("timestamp_ist") >= start_ts)
            & (ds.field("timestamp_ist") < end_ts)
            & ds.field("strike").isin(sorted(strikes))
            & ds.field("option_type").isin(sorted(sides))
        ),
        columns=["timestamp_ist", "expiry_date", "option_type", "strike", "open", "high", "low", "close"],
    )
    df = table.to_pandas()
    if df.empty:
        return df
    df["timestamp_ist"] = pd.to_datetime(df["timestamp_ist"])
    df["trade_date"] = df["timestamp_ist"].dt.date
    df["expiry_date"] = pd.to_datetime(df["expiry_date"]).dt.date
    for col in ["open", "high", "low", "close"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df.dropna(subset=["close"])


def backtest(args: argparse.Namespace) -> list[BuyTrade]:
    cfg = config_from_args(args)
    num_lots = max(1, int(getattr(args, "num_lots", 1)))
    explicit_lot_size = getattr(args, "lot_size", None)
    lot_size = int(explicit_lot_size) if explicit_lot_size else num_lots * LOT_SIZE_NIFTY
    start = dt.date.fromisoformat(args.start_date)
    end = dt.date.fromisoformat(args.end_date)
    signals = load_spot_signals(Path(args.spot_file), start, end)
    nifty = signals.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close"})
    signal_frame = prepare_nifty_signals(nifty[["Open", "High", "Low", "Close"]], cfg)

    data_dir = Path(args.data_dir)
    dataset = ds.dataset(str(data_dir), format="parquet", partitioning="hive")
    expiries = parse_expiry_dirs(data_dir)
    trades: list[BuyTrade] = []

    for expiry in expiries:
        if expiry < start:
            continue
        segment_start = start
        previous = [x for x in expiries if x < expiry]
        if previous:
            segment_start = max(start, previous[-1] + dt.timedelta(days=1))
        segment_end = min(end, expiry)
        if segment_start > segment_end:
            continue

        candidate_strikes, candidate_sides = signal_candidate_contracts(signal_frame, segment_start, segment_end, cfg)
        segment_df = load_buy_segment_frame(dataset, expiry, segment_start, segment_end, candidate_strikes, candidate_sides)
        if segment_df.empty:
            continue

        for day, day_df in segment_df.groupby("trade_date"):
            if not should_trade_for_expiry_mode(day, expiry, args):
                continue
            day_signals = signal_frame[signal_frame.index.date == day]
            if day_signals.empty:
                continue
            day_chain = day_df.sort_values("timestamp_ist")
            trades_today = 0
            last_signal_bar = -10_000
            day_signal_rows = list(day_signals.iterrows())

            for bar_index, (stamp, row) in enumerate(day_signal_rows):
                current_time = stamp.time()
                if trades_today >= cfg.max_trades_per_day:
                    break
                if (bar_index - last_signal_bar) <= cfg.cooldown_bars:
                    continue
                if not (
                    cfg.morning_start <= current_time <= cfg.morning_end
                    or cfg.afternoon_start <= current_time <= cfg.afternoon_end
                ):
                    continue
                if cfg.squareoff_start <= current_time <= cfg.squareoff_end:
                    continue

                side = None
                if bool(row["CE_Signal"]) and cfg.trade_side in {"Both", "CE only"}:
                    side = "CE"
                elif bool(row["PE_Signal"]) and cfg.trade_side in {"Both", "PE only"}:
                    side = "PE"
                if side is None:
                    continue

                spot_entry = float(row["Close"])
                strike = buy_strike(spot_entry, side, cfg)
                series = get_option_series(day_chain, side, strike, stamp, cfg.squareoff_end)
                if series.empty:
                    continue

                entry_row = series.iloc[0]
                if (entry_row["timestamp_ist"] - stamp) > pd.Timedelta(minutes=2):
                    continue

                # Neutral entry rule: enter on the next available 1-minute
                # option candle open after the completed signal bar.
                entry_price = apply_slippage(float(entry_row["open"]), "buy", args.slippage_per_unit)
                stop_price = entry_price * (1 - cfg.stop_loss_pct / 100)
                partial_price = entry_price * (1 + cfg.partial_exit_pct / 100)
                target_price = entry_price * (1 + cfg.full_target_pct / 100)
                change_sl_price = entry_price * (1 + cfg.sl_change_pct / 100)
                trailing_stop = stop_price
                partial_taken = False
                adverse_exit_minutes = int(getattr(args, "adverse_exit_minutes", 150))
                adverse_exit_ts = entry_row["timestamp_ist"] + pd.Timedelta(minutes=adverse_exit_minutes)

                exit_row = series.iloc[-1]
                exit_reason = "time_exit"
                exit_qty_1 = 0
                partial_exit_price = 0.0
                partial_exit_ts = None

                series_rows = list(series.iterrows())
                for row_index, (_, opt_row) in enumerate(series_rows):
                    open_px = float(opt_row["open"])
                    bar_high = float(opt_row["high"])
                    bar_low = float(opt_row["low"])

                    active_events: list[tuple[str, float]] = []
                    if bar_low <= trailing_stop:
                        active_events.append(("stop", trailing_stop))
                    if not partial_taken and bar_high >= partial_price:
                        active_events.append(("partial", partial_price))
                    if bar_high >= target_price:
                        active_events.append(("target", target_price))

                    # If multiple resting orders are reachable in the same
                    # candle, use the one closest to the candle open as a
                    # neutral approximation of which likely triggered first.
                    if active_events:
                        active_events.sort(key=lambda item: (abs(item[1] - open_px), 0 if item[0] == "stop" else 1))
                        for event_name, event_price in active_events:
                            if event_name == "partial" and not partial_taken:
                                partial_taken = True
                                exit_qty_1 = lot_size // 2
                                partial_exit_price = apply_slippage(event_price, "sell", args.slippage_per_unit)
                                partial_exit_ts = opt_row["timestamp_ist"]
                                continue
                            if event_name == "stop":
                                exit_row = opt_row
                                exit_reason = "stop_loss" if trailing_stop < entry_price else "breakeven_stop"
                                break
                            if event_name == "target":
                                exit_row = opt_row
                                exit_reason = "full_target"
                                break
                        if exit_reason in {"stop_loss", "breakeven_stop", "full_target"}:
                            break

                    # A stop update from favorable movement only becomes active
                    # on the next candle; otherwise same-candle sequencing is unknowable.
                    if bar_high >= change_sl_price:
                        trailing_stop = entry_price

                    adverse_time_hit = (
                        adverse_exit_minutes > 0
                        and opt_row["timestamp_ist"] >= adverse_exit_ts
                        and float(opt_row["close"]) <= entry_price
                    )
                    if adverse_time_hit:
                        next_index = row_index + 1
                        if next_index < len(series_rows):
                            exit_row = series_rows[next_index][1]
                        else:
                            exit_row = opt_row
                        exit_reason = "adverse_time_exit"
                        break

                if exit_reason in {"stop_loss", "breakeven_stop"}:
                    exit_price = apply_slippage(trailing_stop, "sell", args.slippage_per_unit)
                elif exit_reason == "full_target":
                    exit_price = apply_slippage(target_price, "sell", args.slippage_per_unit)
                elif exit_reason == "adverse_time_exit":
                    exit_price = apply_slippage(float(exit_row["open"]), "sell", args.slippage_per_unit)
                else:
                    exit_price = apply_slippage(float(exit_row["open"]), "sell", args.slippage_per_unit)
                remaining_qty = lot_size - exit_qty_1
                gross_pnl_total = 0.0
                executions = [
                    {"ts": entry_row["timestamp_ist"], "action": "buy", "price": entry_price, "qty": lot_size, "leg": "long"},
                ]
                if partial_taken and exit_qty_1 > 0:
                    gross_pnl_total += (partial_exit_price - entry_price) * exit_qty_1
                    executions.append(
                        {
                            "ts": partial_exit_ts or exit_row["timestamp_ist"],
                            "action": "sell",
                            "price": partial_exit_price,
                            "qty": exit_qty_1,
                            "leg": "partial_exit",
                        }
                    )
                gross_pnl_total += (exit_price - entry_price) * remaining_qty
                executions.append(
                    {"ts": exit_row["timestamp_ist"], "action": "sell", "price": exit_price, "qty": remaining_qty, "leg": "final_exit"}
                )
                charges = charge_breakdown(executions, args)
                net_pnl_lot = gross_pnl_total - charges["total_charges"]

                trades.append(
                    BuyTrade(
                        trade_date=str(day),
                        side=f"long_{side}",
                        entry_time=entry_row["timestamp_ist"].isoformat(),
                        exit_time=pd.Timestamp(exit_row["timestamp_ist"]).isoformat(),
                        expiry=str(expiry),
                        spot_entry=spot_entry,
                        short_strike=0,
                        long_strike=strike,
                        short_entry=0.0,
                        long_entry=entry_price,
                        short_exit=0.0,
                        long_exit=exit_price,
                        credit=-entry_price,
                        gross_pnl_per_unit=gross_pnl_total / lot_size,
                        charges_per_unit=charges["total_charges"] / lot_size,
                        brokerage_total=charges["brokerage_total"],
                        stt_total=charges["stt_total"],
                        exchange_txn_total=charges["exchange_txn_total"],
                        sebi_total=charges["sebi_total"],
                        stamp_total=charges["stamp_total"],
                        gst_total=charges["gst_total"],
                        total_charges=charges["total_charges"],
                        pnl_per_unit=net_pnl_lot / lot_size,
                        pnl_lot=net_pnl_lot,
                        exit_reason=exit_reason,
                        rolled=False,
                        roll_count=0,
                        breakeven_armed=trailing_stop >= entry_price,
                    )
                )
                trades_today += 1
                last_signal_bar = bar_index

    return trades


def main() -> None:
    args = parse_args()
    trades = backtest(args)
    out_trades = Path(args.out_trades)
    out_summary = Path(args.out_summary)
    out_trades.parent.mkdir(parents=True, exist_ok=True)
    out_summary.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([t.__dict__ for t in trades]).to_csv(out_trades, index=False)
    summary = summarize(trades)
    summary["params"] = vars(args)
    summary["strategy"] = "zlema_option_buy"
    out_summary.write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    print(f"trades_csv={out_trades}")
    print(f"summary_json={out_summary}")


if __name__ == "__main__":
    main()
