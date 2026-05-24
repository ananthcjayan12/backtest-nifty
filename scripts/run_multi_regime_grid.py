#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import itertools
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import apply_strategy_payload, build_backtest_args, resolve_backtest_data_paths
from scripts import backtest_intraday_credit_spread as bt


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
    if (row["timestamp_ist"] - ts) > pd.Timedelta(minutes=20):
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


def run_single_backtest(
    loader,
    days: list[dt.date],
    expiries: list[dt.date],
    spot_map: dict[dt.date, float],
    ema200_map: dict[dt.date, float],
    ema50_map: dict[dt.date, float],
    vix_map: dict[dt.date, float],
    open_time: dt.time,
    entry_time: dt.time,
    lot: int,
    args,
    # Strategy Params
    bull_strategy: str,
    bear_strategy: str,
    bull_vix_min: float,
    profit_target_pct: float,
    stop_loss_pct_credit: float,
    breakeven_trigger_pct_credit: float,
    entry_min_dte: int = 40,
    entry_max_dte: int = 50,
    exit_dte: int = 21,
    short_target: float = 95.0,
    long_target: float = 17.5,
) -> tuple[int, float, float, float]:
    
    trades = []
    open_pos = None

    for day in days:
        ts_open = pd.Timestamp.combine(day, open_time).tz_localize("Asia/Kolkata")
        ts_entry = pd.Timestamp.combine(day, entry_time).tz_localize("Asia/Kolkata")

        if open_pos is None:
            vix = vix_map.get(day)
            if vix is None:
                continue
            ema200 = ema200_map.get(day)
            ema50 = ema50_map.get(day)
            if ema200 is None or ema50 is None:
                continue

            spot_px = spot_map[day]
            
            # Determine strategy based on regime
            if spot_px > ema200:
                regime = "bull"
                strategy = bull_strategy
            else:
                regime = "bear"
                strategy = bear_strategy
            
            if strategy == "none":
                continue
            
            # Apply VIX filters based on strategy
            if strategy in ["put_spread", "iron_condor"]:
                if vix < bull_vix_min:
                    continue
                is_pullback = spot_px <= ema50
                if is_pullback and vix >= 14.0:
                    continue
            elif strategy == "call_spread":
                if vix < 15.0:
                    continue

            cands = [e for e in expiries if entry_min_dte <= (e - day).days <= entry_max_dte]
            if not cands:
                continue

            selected = None
            for exp in sorted(cands, key=lambda e: abs((e - day).days - 45)):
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
                    long_candidates = bar[(bar["option_type"] == "PE") & (bar["strike"] < short_strike)].copy()
                    if long_candidates.empty:
                        continue
                    long_candidates["score"] = (long_candidates["close"] - long_target).abs()
                    long_candidates = long_candidates.sort_values(["score", "strike"])
                    long_strike = int(long_candidates.iloc[0]["strike"])
                    legs = [
                        {"type": "PE", "strike": short_strike, "pos": "short"},
                        {"type": "PE", "strike": long_strike, "pos": "long"},
                    ]
                    side = "put_credit_spread"
                elif strategy == "call_spread":
                    short_strike = choose_by_target(bar, "CE", short_target, strike_filter=lambda k: k >= atm)
                    if short_strike is None:
                        continue
                    long_candidates = bar[(bar["option_type"] == "CE") & (bar["strike"] > short_strike)].copy()
                    if long_candidates.empty:
                        continue
                    long_candidates["score"] = (long_candidates["close"] - long_target).abs()
                    long_candidates = long_candidates.sort_values(["score", "strike"])
                    long_strike = int(long_candidates.iloc[0]["strike"])
                    legs = [
                        {"type": "CE", "strike": short_strike, "pos": "short"},
                        {"type": "CE", "strike": long_strike, "pos": "long"},
                    ]
                    side = "call_credit_spread"
                elif strategy == "iron_condor":
                    put_short = choose_by_target(bar, "PE", short_target, strike_filter=lambda k: k <= atm)
                    call_short = choose_by_target(bar, "CE", short_target, strike_filter=lambda k: k >= atm)
                    if put_short is None or call_short is None:
                        continue
                    
                    pe_long_cand = bar[(bar["option_type"] == "PE") & (bar["strike"] < put_short)].copy()
                    ce_long_cand = bar[(bar["option_type"] == "CE") & (bar["strike"] > call_short)].copy()
                    if pe_long_cand.empty or ce_long_cand.empty:
                        continue
                        
                    pe_long_cand["score"] = (pe_long_cand["close"] - long_target).abs()
                    pe_long_cand = pe_long_cand.sort_values(["score", "strike"])
                    put_long = int(pe_long_cand.iloc[0]["strike"])
                    
                    ce_long_cand["score"] = (ce_long_cand["close"] - long_target).abs()
                    ce_long_cand = ce_long_cand.sort_values(["score", "strike"])
                    call_long = int(ce_long_cand.iloc[0]["strike"])
                    
                    legs = [
                        {"type": "PE", "strike": put_short, "pos": "short"},
                        {"type": "PE", "strike": put_long, "pos": "long"},
                        {"type": "CE", "strike": call_short, "pos": "short"},
                        {"type": "CE", "strike": call_long, "pos": "long"},
                    ]
                    side = "iron_condor"

                manifest = pd.DataFrame(
                    [
                        {
                            "trade_date": day,
                            "expiry_date": exp,
                            "option_type": leg["type"],
                            "strike": leg["strike"],
                            "from_ts": ts_open,
                            "to_ts": pd.Timestamp.combine(exp, pd.to_datetime("15:30").time()).tz_localize("Asia/Kolkata"),
                        }
                        for leg in legs
                    ]
                )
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

                selected = {
                    "entry_day": day,
                    "entry_ts": entry_ts,
                    "expiry": exp,
                    "side": side,
                    "regime": regime,
                    "vix_entry": vix,
                    "ema_entry": ema200,
                    "legs": legs,
                    "chain": chain,
                    "execs": execs,
                    "base_credit": credit,
                    "cash_credit": credit,
                    "be_armed": False,
                }
                break

            if selected is None:
                continue
            open_pos = selected
            continue

        pos = open_pos
        dte = (pos["expiry"] - day).days

        # First checkpoint: market open
        open_debit = mark_debit(pos["legs"], pos["chain"], ts_open, args.slippage_per_unit, "open")
        if open_debit is None:
            continue
        open_gross = pos["cash_credit"] - open_debit

        be_trigger = breakeven_trigger_pct_credit * pos["base_credit"]
        if (not pos["be_armed"]) and open_gross >= be_trigger:
            pos["be_armed"] = True

        stop_loss_amt = 0.0 if pos["be_armed"] else stop_loss_pct_credit * pos["base_credit"]

        exit_reason = None
        exit_ts = ts_open
        if open_gross <= -stop_loss_amt:
            exit_reason = "breakeven_stop" if pos["be_armed"] else "hard_stop_100pct"

        # Second checkpoint: entry-time mark
        if exit_reason is None:
            close_debit = mark_debit(pos["legs"], pos["chain"], ts_entry, args.slippage_per_unit, "close")
            if close_debit is None:
                continue
            close_gross = pos["cash_credit"] - close_debit
            if (not pos["be_armed"]) and close_gross >= be_trigger:
                pos["be_armed"] = True
            stop_loss_amt = 0.0 if pos["be_armed"] else stop_loss_pct_credit * pos["base_credit"]
            if close_gross >= profit_target_pct * pos["base_credit"]:
                exit_reason = "profit_target_50pct"
                exit_ts = ts_entry
            elif close_gross <= -stop_loss_amt:
                exit_reason = "breakeven_stop" if pos["be_armed"] else "hard_stop_100pct"
                exit_ts = ts_entry
            elif dte <= exit_dte:
                exit_reason = "time_exit_21dte"
                exit_ts = ts_entry

        if exit_reason:
            can_close = True
            for leg in pos["legs"]:
                raw, tpx = leg_price(pos["chain"], exit_ts, leg["type"], int(leg["strike"]), "open")
                if raw is None:
                    raw, tpx = leg_price(pos["chain"], exit_ts, leg["type"], int(leg["strike"]), "close")
                if raw is None:
                    can_close = False
                    break
                action = "buy" if leg["pos"] == "short" else "sell"
                px = bt.apply_slippage(raw, action, args.slippage_per_unit)
                pos["execs"].append({"ts": tpx, "action": action, "price": px, "qty": lot})
                pos["cash_credit"] += px if action == "sell" else -px
            if not can_close:
                continue

            charges = bt.charge_breakdown(pos["execs"], args)["total_charges"]
            pnl_lot = pos["cash_credit"] * lot - charges
            trades.append(pnl_lot)
            open_pos = None

    if not trades:
        return 0, 0.0, 0.0, 0.0
        
    trades_se = pd.Series(trades)
    win_rate = (trades_se > 0).mean()
    total_pnl = trades_se.sum()
    avg_pnl = trades_se.mean()
    return len(trades), win_rate, total_pnl, avg_pnl


def main() -> None:
    payload = {
        "data_dir": "data/processed/nifty_options_parquet",
        "spot_file": "data/processed/nifty_spot_1min.parquet",
        "start_date": "2022-04-04",
        "end_date": "2026-03-24",
        "slippage_per_unit": 0.5,
        "brokerage_per_order": 20.0,
        "exchange_txn_rate": 0.0003553,
        "sebi_rate": 0.000001,
        "stamp_duty_rate": 0.00003,
        "gst_rate": 0.18,
        "num_lots": 1,
    }
    args = apply_strategy_payload(build_backtest_args(payload), payload)
    resolve_backtest_data_paths(args)

    entry_time = pd.to_datetime("15:15").time()
    open_time = pd.to_datetime("09:15").time()
    lot = bt.LOT_SIZE_NIFTY

    start = dt.date.fromisoformat("2022-04-04")
    end = dt.date.fromisoformat("2026-03-24")

    vix_map = load_vix_map("data/Indiavix/INDIA VIX_5minute.csv", entry_time)

    print("Pre-loading Spot & Trend indicators...")
    with bt.FastParquetBacktestDataLoader(args) as loader:
        spot = loader.load_spot(start, end)
        daily = spot.copy()
        daily["trade_date"] = daily["timestamp_ist"].dt.date
        day_close = daily.groupby("trade_date")["close"].last().reset_index()
        
        day_close["ema200"] = day_close["close"].ewm(span=200, adjust=False, min_periods=100).mean()
        day_close["ema50"] = day_close["close"].ewm(span=50, adjust=False, min_periods=25).mean()

        spot_map = {r["trade_date"]: float(r["close"]) for _, r in day_close.iterrows()}
        ema200_map = {r["trade_date"]: float(r["ema200"]) for _, r in day_close.iterrows() if pd.notna(r["ema200"])}
        ema50_map = {r["trade_date"]: float(r["ema50"]) for _, r in day_close.iterrows() if pd.notna(r["ema50"])}

        days = sorted([d for d in spot_map.keys() if start <= d <= end])
        expiries = loader.get_expiries(start, end + dt.timedelta(days=90))

        # Parameter Grid
        bull_strategies = ["put_spread", "iron_condor"]
        bear_strategies = ["none", "call_spread"]
        bull_vix_mins = [11.5, 12.0]
        profit_targets = [0.40, 0.50]
        stop_losses = [1.00, 1.50]
        be_triggers = [0.25, 0.40]

        combos = list(itertools.product(
            bull_strategies,
            bear_strategies,
            bull_vix_mins,
            profit_targets,
            stop_losses,
            be_triggers
        ))

        print(f"Starting parameter search across {len(combos)} permutations...")
        results = []

        for idx, (bull_strat, bear_strat, b_vix, target, stop, be) in enumerate(combos):
            print(f"[{idx+1}/{len(combos)}] Testing: Bull={bull_strat}, Bear={bear_strat}, VIX_floor={b_vix}, TP={target}, SL={stop}, BE={be}...")
            try:
                n_trades, win_rate, total_pnl, avg_pnl = run_single_backtest(
                    loader, days, expiries, spot_map, ema200_map, ema50_map, vix_map,
                    open_time, entry_time, lot, args,
                    bull_strat, bear_strat, b_vix, target, stop, be
                )
                results.append({
                    "bull_strategy": bull_strat,
                    "bear_strategy": bear_strat,
                    "bull_vix_min": b_vix,
                    "profit_target_pct": target,
                    "stop_loss_pct_credit": stop,
                    "breakeven_trigger_pct_credit": be,
                    "trades": n_trades,
                    "win_rate_pct": round(win_rate * 100, 1),
                    "total_pnl": round(total_pnl, 2),
                    "avg_pnl": round(avg_pnl, 2)
                })
            except Exception as e:
                print(f"Error testing combination: {e}")
                continue

        df_results = pd.DataFrame(results)
        df_results = df_results.sort_values("total_pnl", ascending=False).reset_index(drop=True)
        
        out_path = Path("data/analysis/multi_regime_grid_results.json")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(df_results.to_json(orient="records", indent=2))
        
        print("\n=== TOP 10 STRATEGY COMBINATIONS ===")
        print(df_results.head(10).to_string())
        print(f"\nFull results written to {out_path}")


if __name__ == "__main__":
    main()
