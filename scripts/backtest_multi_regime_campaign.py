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
    p = argparse.ArgumentParser(description="Multi-Regime Quant Options selling campaign backtest.")
    p.add_argument("--start-date", default="2022-04-04")
    p.add_argument("--end-date", default="2026-03-24")
    p.add_argument("--data-dir", default="data/processed/nifty_options_parquet")
    p.add_argument("--spot-file", default="data/processed/nifty_spot_1min.parquet")
    p.add_argument("--vix-file", default="data/Indiavix/INDIA VIX_5minute.csv")

    p.add_argument("--entry-min-dte", type=int, default=40)
    p.add_argument("--entry-max-dte", type=int, default=50)
    p.add_argument("--exit-dte", type=int, default=21)
    p.add_argument("--entry-time", default="15:15")
    p.add_argument("--open-time", default="09:15")

    p.add_argument("--bull-vix-min", type=float, default=12.0)
    p.add_argument("--bull-strategy", choices=["put_spread", "iron_condor", "none"], default="put_spread")
    p.add_argument("--bear-strategy", choices=["call_spread", "put_spread", "iron_condor", "none"], default="none")

    p.add_argument("--short-target", type=float, default=95.0)
    p.add_argument("--long-target", type=float, default=17.5)

    p.add_argument("--profit-target-pct", type=float, default=0.50)
    p.add_argument("--stop-loss-pct-credit", type=float, default=1.00)
    p.add_argument("--breakeven-trigger-pct-credit", type=float, default=0.25)

    p.add_argument("--slippage-per-unit", type=float, default=0.5)
    p.add_argument("--out", default="data/research/multi_regime_campaign_results.json")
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

    entry_time = pd.to_datetime(cli.entry_time).time()
    open_time = pd.to_datetime(cli.open_time).time()
    lot = bt.LOT_SIZE_NIFTY

    start = dt.date.fromisoformat(cli.start_date)
    end = dt.date.fromisoformat(cli.end_date)

    vix_map = load_vix_map(cli.vix_file, entry_time)

    trades: list[dict] = []
    skips = {"no_vix": 0, "no_ema": 0, "fakeout_skip": 0, "no_dte": 0, "no_chain": 0}
    open_pos = None

    with bt.FastParquetBacktestDataLoader(args) as loader:
        spot = loader.load_spot(start, end)
        daily = spot.copy()
        daily["trade_date"] = daily["timestamp_ist"].dt.date
        day_close = daily.groupby("trade_date")["close"].last().reset_index()
        
        # Calculate EMAs for regime identification
        day_close["ema200"] = day_close["close"].ewm(span=200, adjust=False, min_periods=100).mean()
        day_close["ema50"] = day_close["close"].ewm(span=50, adjust=False, min_periods=25).mean()

        spot_map = {r["trade_date"]: float(r["close"]) for _, r in day_close.iterrows()}
        ema200_map = {r["trade_date"]: float(r["ema200"]) for _, r in day_close.iterrows() if pd.notna(r["ema200"])}
        ema50_map = {r["trade_date"]: float(r["ema50"]) for _, r in day_close.iterrows() if pd.notna(r["ema50"])}

        days = sorted([d for d in spot_map.keys() if start <= d <= end])
        expiries = loader.get_expiries(start, end + dt.timedelta(days=90))

        for day in days:
            ts_open = pd.Timestamp.combine(day, open_time).tz_localize("Asia/Kolkata")
            ts_entry = pd.Timestamp.combine(day, entry_time).tz_localize("Asia/Kolkata")

            if open_pos is None:
                vix = vix_map.get(day)
                if vix is None:
                    skips["no_vix"] += 1
                    continue
                ema200 = ema200_map.get(day)
                ema50 = ema50_map.get(day)
                if ema200 is None or ema50 is None:
                    skips["no_ema"] += 1
                    continue

                spot_px = spot_map[day]
                
                # Determine strategy based on regime
                if spot_px > ema200:
                    regime = "bull"
                    strategy = cli.bull_strategy
                else:
                    regime = "bear"
                    strategy = cli.bear_strategy
                
                if strategy == "none":
                    skips["fakeout_skip"] += 1
                    continue
                
                # Apply VIX filters based on strategy
                if strategy in ["put_spread", "iron_condor"]:
                    # Global VIX floor to avoid underpriced premium
                    if vix < cli.bull_vix_min:
                        skips["fakeout_skip"] += 1
                        continue
                        
                    is_pullback = spot_px <= ema50
                    if is_pullback and vix >= 14.0:
                        # Pullback: must have low fear (VIX < 14.0) to prevent catching falling knives
                        skips["fakeout_skip"] += 1
                        continue
                elif strategy == "call_spread":
                    # For Bear Call Spreads, we want VIX to be elevated (e.g. >= 15) to sell rich premiums
                    if vix < 15.0:
                        skips["fakeout_skip"] += 1
                        continue

                cands = [e for e in expiries if cli.entry_min_dte <= (e - day).days <= cli.entry_max_dte]
                if not cands:
                    skips["no_dte"] += 1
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
                        short_strike = choose_by_target(bar, "PE", cli.short_target, strike_filter=lambda k: k <= atm)
                        if short_strike is None:
                            continue
                        long_candidates = bar[(bar["option_type"] == "PE") & (bar["strike"] < short_strike)].copy()
                        if long_candidates.empty:
                            continue
                        long_candidates["score"] = (long_candidates["close"] - cli.long_target).abs()
                        long_candidates = long_candidates.sort_values(["score", "strike"])
                        long_strike = int(long_candidates.iloc[0]["strike"])
                        legs = [
                            {"type": "PE", "strike": short_strike, "pos": "short"},
                            {"type": "PE", "strike": long_strike, "pos": "long"},
                        ]
                        side = "put_credit_spread"
                    elif strategy == "call_spread":
                        short_strike = choose_by_target(bar, "CE", cli.short_target, strike_filter=lambda k: k >= atm)
                        if short_strike is None:
                            continue
                        long_candidates = bar[(bar["option_type"] == "CE") & (bar["strike"] > short_strike)].copy()
                        if long_candidates.empty:
                            continue
                        long_candidates["score"] = (long_candidates["close"] - cli.long_target).abs()
                        long_candidates = long_candidates.sort_values(["score", "strike"])
                        long_strike = int(long_candidates.iloc[0]["strike"])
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
                        
                        pe_long_cand = bar[(bar["option_type"] == "PE") & (bar["strike"] < put_short)].copy()
                        ce_long_cand = bar[(bar["option_type"] == "CE") & (bar["strike"] > call_short)].copy()
                        if pe_long_cand.empty or ce_long_cand.empty:
                            continue
                            
                        pe_long_cand["score"] = (pe_long_cand["close"] - cli.long_target).abs()
                        pe_long_cand = pe_long_cand.sort_values(["score", "strike"])
                        put_long = int(pe_long_cand.iloc[0]["strike"])
                        
                        ce_long_cand["score"] = (ce_long_cand["close"] - cli.long_target).abs()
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
                    skips["no_chain"] += 1
                open_pos = selected
                continue

            pos = open_pos
            dte = (pos["expiry"] - day).days

            # First checkpoint: market open (captures overnight gap stop slippage)
            open_debit = mark_debit(pos["legs"], pos["chain"], ts_open, args.slippage_per_unit, "open")
            if open_debit is None:
                continue
            open_gross = pos["cash_credit"] - open_debit

            be_trigger = cli.breakeven_trigger_pct_credit * pos["base_credit"]
            if (not pos["be_armed"]) and open_gross >= be_trigger:
                pos["be_armed"] = True

            stop_loss_amt = 0.0 if pos["be_armed"] else cli.stop_loss_pct_credit * pos["base_credit"]

            exit_reason = None
            exit_ts = ts_open
            # Breakeven stop means gross <= 0 triggers exit.
            if open_gross <= -stop_loss_amt:
                exit_reason = "breakeven_stop" if pos["be_armed"] else "hard_stop_100pct"

            # Second checkpoint: entry-time mark for target/time exits.
            if exit_reason is None:
                close_debit = mark_debit(pos["legs"], pos["chain"], ts_entry, args.slippage_per_unit, "close")
                if close_debit is None:
                    continue
                close_gross = pos["cash_credit"] - close_debit
                if (not pos["be_armed"]) and close_gross >= be_trigger:
                    pos["be_armed"] = True
                stop_loss_amt = 0.0 if pos["be_armed"] else cli.stop_loss_pct_credit * pos["base_credit"]
                if close_gross >= cli.profit_target_pct * pos["base_credit"]:
                    exit_reason = "profit_target_50pct"
                    exit_ts = ts_entry
                elif close_gross <= -stop_loss_amt:
                    exit_reason = "breakeven_stop" if pos["be_armed"] else "hard_stop_100pct"
                    exit_ts = ts_entry
                elif dte <= cli.exit_dte:
                    exit_reason = "time_exit_21dte"
                    exit_ts = ts_entry

            if exit_reason:
                can_close = True
                for leg in pos["legs"]:
                    raw, tpx = leg_price(pos["chain"], exit_ts, leg["type"], int(leg["strike"]), "open")
                    if raw is None:
                        # fallback to close at/after the same ts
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
                trades.append(
                    {
                        "entry_date": str(pos["entry_day"]),
                        "exit_date": str(day),
                        "expiry": str(pos["expiry"]),
                        "side": pos["side"],
                        "regime": pos["regime"],
                        "base_credit": round(pos["base_credit"], 2),
                        "net_credit": round(pos["cash_credit"], 2),
                        "be_armed": bool(pos["be_armed"]),
                        "reason": exit_reason,
                        "dte_exit": int(dte),
                        "vix_entry": round(float(pos["vix_entry"]), 2),
                        "pnl_lot": round(float(pnl_lot), 2),
                    }
                )
                open_pos = None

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
                "reasons": df["reason"].value_counts().to_dict(),
                "sides": df["side"].value_counts().to_dict(),
                "be_armed_exits": int(df["be_armed"].sum()) if "be_armed" in df else 0,
            },
            "skips": skips,
            "sample": df.to_dict(orient="records"),
            "ema_basis": "Daily 1D close EMA",
        }
    else:
        result = {
            "config": vars(cli),
            "summary": {"trades": 0, "total_pnl": 0.0},
            "skips": skips,
            "sample": [],
            "ema_basis": "Daily 1D close EMA",
        }

    out_path = Path(cli.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Backtest complete. Trades: {result['summary']['trades']}, PnL: {result['summary']['total_pnl']}")


if __name__ == "__main__":
    main()
