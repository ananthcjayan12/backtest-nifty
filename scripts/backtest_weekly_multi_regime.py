#!/usr/bin/env python3
from __future__ import annotations

import argparse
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


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Weekly Multi-Regime Quant Options selling backtest.")
    p.add_argument("--start-date", default="2022-04-04")
    p.add_argument("--end-date", default="2026-03-24")
    p.add_argument("--data-dir", default="data/processed/nifty_options_parquet")
    p.add_argument("--spot-file", default="data/processed/nifty_spot_1min.parquet")
    p.add_argument("--vix-file", default="data/Indiavix/INDIA VIX_5minute.csv")

    p.add_argument("--short-target", type=float, default=25.0, help="Target premium for short leg")
    p.add_argument("--wing-distance-strikes", type=int, default=2, help="Number of strikes from short to long leg (each strike is 50 points)")

    p.add_argument("--bull-strategy", choices=["put_spread", "iron_condor", "none"], default="put_spread")
    p.add_argument("--bear-strategy", choices=["call_spread", "put_spread", "iron_condor", "none"], default="none")
    p.add_argument("--consolidation-strategy", choices=["put_spread", "call_spread", "iron_condor", "none"], default="iron_condor")

    p.add_argument("--profit-target-pct", type=float, default=0.70)
    p.add_argument("--stop-loss-pct-credit", type=float, default=2.00)
    p.add_argument("--breakeven-trigger-pct-credit", type=float, default=0.30)

    p.add_argument("--vix-floor", type=float, default=11.5)
    p.add_argument("--slippage-per-unit", type=float, default=0.3)
    p.add_argument("--out", default="data/research/weekly_multi_regime_results.json")
    return p.parse_args()


def load_vix_map(vix_file: str, entry_time: dt.time) -> dict[dt.date, float]:
    path = Path(vix_file)
    if not path.exists():
        return {}
    df = pd.read_csv(path)
    cols = {str(c).strip().lower(): c for c in df.columns}
    dcol = cols.get("date") or cols.get("datetime") or cols.get("timestamp")
    ccol = cols.get("close")
    if dcol is None or ccol is None:
        return {}
    out = pd.DataFrame({"timestamp_ist": pd.to_datetime(df[dcol], errors="coerce"), "close": pd.to_numeric(df[ccol], errors="coerce")})
    out = out.dropna(subset=["timestamp_ist", "close"])
    if out.empty:
        return {}
    if out["timestamp_ist"].dt.tz is None:
        out["timestamp_ist"] = out["timestamp_ist"].dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
    else:
        out["timestamp_ist"] = out["timestamp_ist"].dt.tz_convert("Asia/Kolkata")
    out = out.dropna(subset=["timestamp_ist"]).sort_values("timestamp_ist")
    out["trade_date"] = out["timestamp_ist"].dt.date
    out["trade_time"] = out["timestamp_ist"].dt.time
    out = out[out["trade_time"] <= entry_time]
    if out.empty:
        return {}
    last = out.groupby("trade_date", as_index=False).tail(1)
    return {row["trade_date"]: float(row["close"]) for _, row in last.iterrows()}


def leg_price(chain: pd.DataFrame, ts: pd.Timestamp, opt_type: str, strike: int, col: str) -> tuple[float | None, pd.Timestamp | None]:
    x = chain[(chain["option_type"] == opt_type) & (chain["strike"] == strike) & (chain["timestamp_ist"] >= ts)]
    if x.empty:
        return None, None
    row = x.iloc[0]
    if (row["timestamp_ist"] - ts) > pd.Timedelta(minutes=30):
        return None, None
    return float(row[col]), row["timestamp_ist"]


def choose_by_target(frame: pd.DataFrame, opt_type: str, target: float, strike_filter=None) -> int | None:
    s = frame[frame["option_type"] == opt_type].copy()
    if strike_filter is not None:
        s = s[strike_filter(s["strike"])]
    if s.empty:
        return None
    s["score"] = (s["close"] - target).abs()
    s = s.sort_values(["score", "strike"])
    return int(s.iloc[0]["strike"])


def mark_debit(legs: list[dict], chain: pd.DataFrame, ts: pd.Timestamp, slippage: float, col: str) -> float | None:
    debit = 0.0
    for leg in legs:
        raw, _ = leg_price(chain, ts, leg["type"], int(leg["strike"]), col)
        if raw is None:
            return None
        side = "buy" if leg["pos"] == "short" else "sell"
        px = bt.apply_slippage(raw, side, slippage)
        debit += px if leg["pos"] == "short" else -px
    return max(0.0, debit)


def main() -> None:
    cli = parse_args()
    payload = {
        "data_dir": cli.data_dir,
        "spot_file": cli.spot_file,
        "start_date": cli.start_date,
        "end_date": cli.end_date,
        "slippage_per_unit": cli.slippage_per_unit,
        "brokerage_per_order": 20.0,
        "exchange_txn_rate": 0.0003553,
        "sebi_rate": 0.000001,
        "stamp_duty_rate": 0.00003,
        "gst_rate": 0.18,
        "num_lots": 1,
    }
    args = apply_strategy_payload(build_backtest_args(payload), payload)
    resolve_backtest_data_paths(args)

    entry_time = pd.to_datetime("10:00").time()  # Weekly: enter Friday morning at 10:00
    open_time = pd.to_datetime("09:15").time()
    lot = bt.LOT_SIZE_NIFTY

    start = dt.date.fromisoformat(cli.start_date)
    end = dt.date.fromisoformat(cli.end_date)

    vix_map = load_vix_map(cli.vix_file, entry_time)

    trades: list[dict] = []
    open_pos = None

    with bt.FastParquetBacktestDataLoader(args) as loader:
        spot = loader.load_spot(start, end)
        daily = spot.copy()
        daily["trade_date"] = daily["timestamp_ist"].dt.date
        day_close = daily.groupby("trade_date")["close"].last().reset_index()
        
        # Calculate daily EMAs
        day_close["ema200"] = day_close["close"].ewm(span=200, adjust=False).mean()
        day_close["ema50"] = day_close["close"].ewm(span=50, adjust=False).mean()

        spot_map = {r["trade_date"]: float(r["close"]) for _, r in day_close.iterrows()}
        ema200_map = {r["trade_date"]: float(r["ema200"]) for _, r in day_close.iterrows() if pd.notna(r["ema200"])}
        ema50_map = {r["trade_date"]: float(r["ema50"]) for _, r in day_close.iterrows() if pd.notna(r["ema50"])}

        days = sorted([d for d in spot_map.keys() if start <= d <= end])
        expiries = loader.get_expiries(start, end + dt.timedelta(days=15))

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
                    be_trigger = cli.breakeven_trigger_pct_credit * pos["base_credit"]
                    if (not pos["be_armed"]) and open_gross >= be_trigger:
                        pos["be_armed"] = True
                    
                    stop_loss_amt = 0.0 if pos["be_armed"] else cli.stop_loss_pct_credit * pos["base_credit"]
                    if open_gross <= -stop_loss_amt:
                        # Close position at open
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
                                "expiry": str(pos["expiry"]),
                                "side": pos["side"],
                                "regime": pos["regime"],
                                "base_credit": round(pos["base_credit"], 2),
                                "net_credit": round(pos["cash_credit"], 2),
                                "reason": "breakeven_stop" if pos["be_armed"] else "hard_stop_overnight",
                                "pnl_lot": round(float(pnl_lot), 2),
                            })
                            open_pos = None
                            continue

                # 2. Intraday check at 10:00 (target / intraday stop)
                if open_pos is not None:
                    close_debit = mark_debit(pos["legs"], pos["chain"], ts_entry, args.slippage_per_unit, "close")
                    if close_debit is not None:
                        close_gross = pos["cash_credit"] - close_debit
                        be_trigger = cli.breakeven_trigger_pct_credit * pos["base_credit"]
                        if (not pos["be_armed"]) and close_gross >= be_trigger:
                            pos["be_armed"] = True
                        
                        stop_loss_amt = 0.0 if pos["be_armed"] else cli.stop_loss_pct_credit * pos["base_credit"]
                        
                        exit_reason = None
                        if close_gross >= cli.profit_target_pct * pos["base_credit"]:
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
                                    "expiry": str(pos["expiry"]),
                                    "side": pos["side"],
                                    "regime": pos["regime"],
                                    "base_credit": round(pos["base_credit"], 2),
                                    "net_credit": round(pos["cash_credit"], 2),
                                    "reason": exit_reason,
                                    "pnl_lot": round(float(pnl_lot), 2),
                                })
                                open_pos = None
                                continue

            # Entry Logic (only on Friday or Monday to target next Thursday expiry)
            if open_pos is None:
                weekday = day.weekday()
                if weekday not in [4, 0]:  # Friday (4) or Monday (0)
                    continue

                vix = vix_map.get(day)
                if vix is None or vix < cli.vix_floor:
                    continue

                ema200 = ema200_map.get(day)
                ema50 = ema50_map.get(day)
                if ema200 is None or ema50 is None:
                    continue

                spot_px = spot_map[day]

                # Identify Regime:
                # 1. Consolidation: Spot within 1% of ema50 and ema50 is close to ema200 (within 2%)
                is_consolidation = abs(spot_px - ema50) / ema50 <= 0.015 and abs(ema50 - ema200) / ema200 <= 0.025
                
                if is_consolidation:
                    regime = "consolidation"
                    strategy = cli.consolidation_strategy
                elif spot_px > ema200:
                    regime = "bull"
                    strategy = cli.bull_strategy
                else:
                    regime = "bear"
                    strategy = cli.bear_strategy

                if strategy == "none":
                    continue

                # Find nearest expiry that is at least 3 days away and at most 8 days away
                cands = [e for e in expiries if 3 <= (e - day).days <= 8]
                if not cands:
                    continue
                exp = min(cands)  # Target nearest weekly expiry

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
                    short_strike = choose_by_target(bar, "PE", cli.short_target, strike_filter=lambda k: k <= atm)
                    if short_strike is None:
                        continue
                    long_strike = short_strike - cli.wing_distance_strikes * 50
                    legs = [
                        {"type": "PE", "strike": short_strike, "pos": "short"},
                        {"type": "PE", "strike": long_strike, "pos": "long"},
                    ]
                    side = "put_credit_spread"
                elif strategy == "call_spread":
                    short_strike = choose_by_target(bar, "CE", cli.short_target, strike_filter=lambda k: k >= atm)
                    if short_strike is None:
                        continue
                    long_strike = short_strike + cli.wing_distance_strikes * 50
                    legs = [
                        {"type": "CE", "strike": short_strike, "pos": "short"},
                        {"type": "CE", "strike": long_strike, "pos": "long"},
                    ]
                    side = "call_credit_spread"
                elif strategy == "iron_condor":
                    put_short = choose_by_target(bar, "PE", cli.short_target, strike_filter=lambda k: k <= atm)
                    call_short = choose_by_target(bar, "CE", cli.short_target, strike_filter=lambda k: k >= atm)
                    if put_short is None or call_short is None:
                        continue
                    put_long = put_short - cli.wing_distance_strikes * 50
                    call_long = call_short + cli.wing_distance_strikes * 50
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

    normalized_trades = []
    for t in trades:
        # Map fields to match app.py expected schema
        lot_size = lot
        pnl_lot = t["pnl_lot"]
        charges = t.get("charges", 0.0)
        
        # Extract strike information
        # Let's find short and long strikes
        short_strike = 0
        long_strike = 0
        # If there are legs, grab the first short and first long
        shorts = [l["strike"] for l in t.get("legs", []) if l["pos"] == "short"]
        longs = [l["strike"] for l in t.get("legs", []) if l["pos"] == "long"]
        if shorts:
            short_strike = int(shorts[0])
        if longs:
            long_strike = int(longs[0])

        normalized_trades.append({
            "trade_date": t["entry_date"],
            "side": t["side"].upper(),
            "entry_time": "10:00:00",
            "exit_time": "09:15:00" if t["reason"] == "hard_stop_overnight" else "10:00:00",
            "expiry": t["expiry"],
            "spot_entry": 0.0,  # approximate spot
            "short_strike": short_strike,
            "long_strike": long_strike,
            "short_entry": 0.0,
            "long_entry": 0.0,
            "short_exit": 0.0,
            "long_exit": 0.0,
            "credit": float(t["base_credit"]),
            "gross_pnl_per_unit": float(t["net_credit"]),
            "charges_per_unit": charges / lot_size if lot_size else 0.0,
            "brokerage_total": 0.0,
            "stt_total": 0.0,
            "exchange_txn_total": 0.0,
            "sebi_total": 0.0,
            "stamp_total": 0.0,
            "gst_total": 0.0,
            "total_charges": charges,
            "pnl_per_unit": pnl_lot / lot_size if lot_size else 0.0,
            "pnl_lot": float(pnl_lot),
            "exit_reason": t["reason"],
            "rolled": False,
            "roll_count": 0,
            "breakeven_armed": False,
        })
    return normalized_trades


def main() -> None:
    cli = parse_args()
    payload = {
        "data_dir": cli.data_dir,
        "spot_file": cli.spot_file,
        "start_date": cli.start_date,
        "end_date": cli.end_date,
        "slippage_per_unit": cli.slippage_per_unit,
        "brokerage_per_order": 20.0,
        "exchange_txn_rate": 0.0003553,
        "sebi_rate": 0.000001,
        "stamp_duty_rate": 0.00003,
        "gst_rate": 0.18,
        "num_lots": 1,
        "strategy": "weekly_multi_regime",
        "short_target": cli.short_target,
        "wing_distance_strikes": cli.wing_distance_strikes,
        "stop_loss_pct_credit": cli.stop_loss_pct_credit,
        "breakeven_trigger_pct_credit": cli.breakeven_trigger_pct_credit,
        "profit_target_pct": cli.profit_target_pct,
        "vix_floor": cli.vix_floor,
        "bull_strategy": cli.bull_strategy,
        "bear_strategy": cli.bear_strategy,
        "consolidation_strategy": cli.consolidation_strategy,
        "vix_file": cli.vix_file,
    }
    args = apply_strategy_payload(build_backtest_args(payload), payload)
    resolve_backtest_data_paths(args)
    
    trades = run_weekly_backtest(args)
    if trades:
        df = pd.DataFrame(trades)
        result = {
            "config": vars(cli),
            "summary": {
                "trades": int(len(df)),
                "total_pnl": round(float(df["pnl_lot"].sum()), 2),
                "win_rate_pct": round(float((df["pnl_lot"] > 0).mean() * 100), 1),
                "avg_pnl": round(float(df["pnl_lot"].mean()), 2),
                "best": round(float(df["pnl_lot"].max()), 2),
                "worst": round(float(df["pnl_lot"].min()), 2),
                "reasons": df["exit_reason"].value_counts().to_dict(),
            },
            "trades": df.to_dict(orient="records"),
        }
    else:
        result = {
            "config": vars(cli),
            "summary": {"trades": 0, "total_pnl": 0.0},
            "trades": [],
        }

    out_path = Path(cli.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Weekly Multi-Regime Backtest Complete: Trades={result['summary']['trades']}, Total PnL={result['summary']['total_pnl']}")


if __name__ == "__main__":
    main()
