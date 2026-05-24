#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import apply_strategy_payload, build_backtest_args, resolve_backtest_data_paths
from scripts import backtest_intraday_credit_spread as bt
from scripts.backtest_weekly_multi_regime import load_vix_map, leg_price, choose_by_target, mark_debit


def run_single_backtest(
    loader: bt.FastParquetBacktestDataLoader,
    vix_map: dict[dt.date, float],
    spot_map: dict[dt.date, float],
    ema200_map: dict[dt.date, float],
    ema50_map: dict[dt.date, float],
    days: list[dt.date],
    expiries: list[dt.date],
    args,
    # Parameters
    short_target: float,
    wing_distance_strikes: int,
    stop_loss_pct_credit: float,
    breakeven_trigger_pct_credit: float,
    profit_target_pct: float,
    vix_floor: float,
) -> dict:
    entry_time = pd.to_datetime("10:00").time()
    open_time = pd.to_datetime("09:15").time()
    lot = bt.LOT_SIZE_NIFTY

    trades = []
    open_pos = None

    for day in days:
        ts_open = pd.Timestamp.combine(day, open_time).tz_localize("Asia/Kolkata")
        ts_entry = pd.Timestamp.combine(day, entry_time).tz_localize("Asia/Kolkata")

        # Risk Management for active trade
        if open_pos is not None:
            pos = open_pos
            dte = (pos["expiry"] - day).days

            # 1. Market open check (overnight gap stop)
            open_debit = mark_debit(pos["legs"], pos["chain"], ts_open, args.slippage_per_unit, "open")
            if open_debit is not None:
                open_gross = pos["cash_credit"] - open_debit
                be_trigger = breakeven_trigger_pct_credit * pos["base_credit"]
                if (not pos["be_armed"]) and open_gross >= be_trigger:
                    pos["be_armed"] = True
                
                stop_loss_amt = 0.0 if pos["be_armed"] else stop_loss_pct_credit * pos["base_credit"]
                if open_gross <= -stop_loss_amt:
                    can_close = True
                    for leg in pos["legs"]:
                        raw, tpx = leg_price(pos["chain"], ts_open, leg["type"], int(leg["strike"]), "open")
                        if raw is None:
                            can_close = False
                            break
                        action = "buy" if leg["pos"] == "short" else "sell"
                        px = bt.apply_slippage(raw, action, args.slippage_per_unit)
                        pos["execs"].append({"ts": tpx, "action": action, "price": px, "qty": lot})
                        pos["cash_credit"] += px if action == "sell" else -px
                    if can_close:
                        charges = bt.charge_breakdown(pos["execs"], args)["total_charges"]
                        pnl_lot = pos["cash_credit"] * lot - charges
                        trades.append({
                            "entry_date": str(pos["entry_day"]),
                            "exit_date": str(day),
                            "reason": "breakeven_stop" if pos["be_armed"] else "hard_stop_overnight",
                            "pnl_lot": pnl_lot,
                        })
                        open_pos = None
                        continue

            # 2. Intraday check at 10:00 (target / intraday stop)
            if open_pos is not None:
                close_debit = mark_debit(pos["legs"], pos["chain"], ts_entry, args.slippage_per_unit, "close")
                if close_debit is not None:
                    close_gross = pos["cash_credit"] - close_debit
                    be_trigger = breakeven_trigger_pct_credit * pos["base_credit"]
                    if (not pos["be_armed"]) and close_gross >= be_trigger:
                        pos["be_armed"] = True
                    
                    stop_loss_amt = 0.0 if pos["be_armed"] else stop_loss_pct_credit * pos["base_credit"]
                    
                    exit_reason = None
                    if close_gross >= profit_target_pct * pos["base_credit"]:
                        exit_reason = "profit_target"
                    elif close_gross <= -stop_loss_amt:
                        exit_reason = "breakeven_stop" if pos["be_armed"] else "hard_stop_intraday"
                    elif dte <= 0:
                        exit_reason = "expiry_exit"

                    if exit_reason:
                        can_close = True
                        for leg in pos["legs"]:
                            raw, tpx = leg_price(pos["chain"], ts_entry, leg["type"], int(leg["strike"]), "close")
                            if raw is None:
                                can_close = False
                                break
                            action = "buy" if leg["pos"] == "short" else "sell"
                            px = bt.apply_slippage(raw, action, args.slippage_per_unit)
                            pos["execs"].append({"ts": tpx, "action": action, "price": px, "qty": lot})
                            pos["cash_credit"] += px if action == "sell" else -px
                        if can_close:
                            charges = bt.charge_breakdown(pos["execs"], args)["total_charges"]
                            pnl_lot = pos["cash_credit"] * lot - charges
                            trades.append({
                                "entry_date": str(pos["entry_day"]),
                                "exit_date": str(day),
                                "reason": exit_reason,
                                "pnl_lot": pnl_lot,
                            })
                            open_pos = None
                            continue

        # Entry Logic (Friday/Monday)
        if open_pos is None:
            weekday = day.weekday()
            if weekday not in [4, 0]:
                continue

            vix = vix_map.get(day)
            if vix is None or vix < vix_floor:
                continue

            ema200 = ema200_map.get(day)
            ema50 = ema50_map.get(day)
            if ema200 is None or ema50 is None:
                continue

            spot_px = spot_map[day]

            # Identify Regime
            is_consolidation = abs(spot_px - ema50) / ema50 <= 0.015 and abs(ema50 - ema200) / ema200 <= 0.025
            
            if is_consolidation:
                regime = "consolidation"
                strategy = "iron_condor"
            elif spot_px > ema200:
                regime = "bull"
                strategy = "put_spread"
            else:
                regime = "bear"
                strategy = "none"

            if strategy == "none":
                continue

            cands = [e for e in expiries if 3 <= (e - day).days <= 8]
            if not cands:
                continue
            exp = min(cands)

            df = loader.load_expiry_range(exp, day, day)
            if df.empty:
                continue
            q = df[df["timestamp_ist"] >= ts_entry]
            if q.empty:
                continue
            bar_ts = q["timestamp_ist"].min()
            bar = q[q["timestamp_ist"] == bar_ts]
            atm = int(round(spot_px / 50) * 50)

            legs = []
            side = ""

            if strategy == "put_spread":
                short_strike = choose_by_target(bar, "PE", short_target, strike_filter=lambda k: k <= atm)
                if short_strike is None:
                    continue
                long_strike = short_strike - wing_distance_strikes * 50
                legs = [
                    {"type": "PE", "strike": short_strike, "pos": "short"},
                    {"type": "PE", "strike": long_strike, "pos": "long"},
                ]
                side = "put_credit_spread"
            elif strategy == "iron_condor":
                put_short = choose_by_target(bar, "PE", short_target, strike_filter=lambda k: k <= atm)
                call_short = choose_by_target(bar, "CE", short_target, strike_filter=lambda k: k >= atm)
                if put_short is None or call_short is None:
                    continue
                put_long = put_short - wing_distance_strikes * 50
                call_long = call_short + wing_distance_strikes * 50
                legs = [
                    {"type": "PE", "strike": put_short, "pos": "short"},
                    {"type": "PE", "strike": put_long, "pos": "long"},
                    {"type": "CE", "strike": call_short, "pos": "short"},
                    {"type": "CE", "strike": call_long, "pos": "long"},
                ]
                side = "iron_condor"

            manifest = pd.DataFrame([
                {
                    "trade_date": day,
                    "expiry_date": exp,
                    "option_type": leg["type"],
                    "strike": leg["strike"],
                    "from_ts": ts_open,
                    "to_ts": pd.Timestamp.combine(exp, pd.to_datetime("15:30").time()).tz_localize("Asia/Kolkata"),
                }
                for leg in legs
            ])
            chain = loader.query_options_by_manifest(manifest)
            if chain.empty:
                continue

            execs = []
            credit = 0.0
            ok = True
            entry_ts = ts_entry
            for leg in legs:
                raw, tpx = leg_price(chain, ts_entry, leg["type"], int(leg["strike"]), "open")
                if raw is None:
                    ok = False
                    break
                action = "sell" if leg["pos"] == "short" else "buy"
                px = bt.apply_slippage(raw, action, args.slippage_per_unit)
                execs.append({"ts": tpx, "action": action, "price": px, "qty": lot})
                credit += px if action == "sell" else -px
                entry_ts = max(entry_ts, tpx)
            
            if not ok or credit <= 0:
                continue

            open_pos = {
                "entry_day": day,
                "entry_ts": entry_ts,
                "expiry": exp,
                "side": side,
                "regime": regime,
                "legs": legs,
                "chain": chain,
                "execs": execs,
                "base_credit": credit,
                "cash_credit": credit,
                "be_armed": False,
            }

    if not trades:
        return {"trades": 0, "total_pnl": 0.0, "win_rate_pct": 0.0, "avg_pnl": 0.0}

    df = pd.DataFrame(trades)
    win_rate = (df["pnl_lot"] > 0).mean() * 100
    return {
        "trades": len(df),
        "total_pnl": round(df["pnl_lot"].sum(), 2),
        "win_rate_pct": round(win_rate, 1),
        "avg_pnl": round(df["pnl_lot"].mean(), 2),
        "worst_trade": round(df["pnl_lot"].min(), 2),
    }


def main() -> None:
    # Setup args
    payload = {
        "data_dir": "data/processed/nifty_options_parquet",
        "spot_file": "data/processed/nifty_spot_1min.parquet",
        "start_date": "2024-10-01",
        "end_date": "2026-03-24",
        "slippage_per_unit": 0.3,
        "brokerage_per_order": 20.0,
        "exchange_txn_rate": 0.0003553,
        "sebi_rate": 0.000001,
        "stamp_duty_rate": 0.00003,
        "gst_rate": 0.18,
        "num_lots": 1,
    }
    args = apply_strategy_payload(build_backtest_args(payload), payload)
    resolve_backtest_data_paths(args)

    vix_map = load_vix_map("data/Indiavix/INDIA VIX_5minute.csv", pd.to_datetime("10:00").time())

    # In-memory Grid Search Parameters
    short_targets = [20.0, 25.0, 30.0, 35.0]
    wing_distances = [4, 6, 8, 10]  # 200, 300, 400, 500 points
    stop_losses = [1.5, 2.0, 2.5, 3.0]
    vix_floors = [0.0, 11.5]

    results = []

    with bt.FastParquetBacktestDataLoader(args) as loader:
        # Load and prepare spot/EMA maps once
        start = dt.date.fromisoformat(payload["start_date"])
        end = dt.date.fromisoformat(payload["end_date"])
        spot = loader.load_spot(start, end)
        daily = spot.copy()
        daily["trade_date"] = daily["timestamp_ist"].dt.date
        day_close = daily.groupby("trade_date")["close"].last().reset_index()
        
        day_close["ema200"] = day_close["close"].ewm(span=200, adjust=False).mean()
        day_close["ema50"] = day_close["close"].ewm(span=50, adjust=False).mean()

        spot_map = {r["trade_date"]: float(r["close"]) for _, r in day_close.iterrows()}
        ema200_map = {r["trade_date"]: float(r["ema200"]) for _, r in day_close.iterrows() if pd.notna(r["ema200"])}
        ema50_map = {r["trade_date"]: float(r["ema50"]) for _, r in day_close.iterrows() if pd.notna(r["ema50"])}

        days = sorted([d for d in spot_map.keys() if start <= d <= end])
        expiries = loader.get_expiries(start, end + dt.timedelta(days=15))

        total_runs = len(short_targets) * len(wing_distances) * len(stop_losses) * len(vix_floors)
        print(f"Starting in-memory Grid Search with {total_runs} combinations...")

        run_idx = 0
        for short in short_targets:
            for wing in wing_distances:
                for sl in stop_losses:
                    for vix in vix_floors:
                        run_idx += 1
                        res = run_single_backtest(
                            loader=loader,
                            vix_map=vix_map,
                            spot_map=spot_map,
                            ema200_map=ema200_map,
                            ema50_map=ema50_map,
                            days=days,
                            expiries=expiries,
                            args=args,
                            short_target=short,
                            wing_distance_strikes=wing,
                            stop_loss_pct_credit=sl,
                            breakeven_trigger_pct_credit=0.3,
                            profit_target_pct=0.7,
                            vix_floor=vix,
                        )
                        res["short_target"] = short
                        res["wing_distance_strikes"] = wing
                        res["stop_loss_pct"] = sl
                        res["vix_floor"] = vix
                        results.append(res)
                        
                        if run_idx % 10 == 0 or run_idx == total_runs:
                            print(f"[{run_idx}/{total_runs}] Done...")

    # Save summary
    results_sorted = sorted(results, key=lambda x: x.get("total_pnl", -999999), reverse=True)
    
    summary_path = Path("data/research/weekly_grid_summary.json")
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(results_sorted, indent=2), encoding="utf-8")

    print("\nGrid Search Complete! Top 10 runs:")
    for idx, r in enumerate(results_sorted[:10]):
        print(
            f"{idx+1:2d}. PnL: {r.get('total_pnl'):8.2f} | Win Rate: {r.get('win_rate_pct'):5.1f}% | "
            f"Trades: {r.get('trades'):2d} | Avg PnL: {r.get('avg_pnl'):6.2f} | "
            f"Worst Trade: {r.get('worst_trade'):8.2f} | "
            f"Short: {r.get('short_target'):4.1f} | Wing: {r.get('wing_distance_strikes'):2d} | "
            f"SL: {r.get('stop_loss_pct'):3.1f} | VIX Floor: {r.get('vix_floor'):4.1f}"
        )


if __name__ == "__main__":
    main()
