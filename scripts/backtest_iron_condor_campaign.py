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

from backend.app import build_backtest_args, apply_strategy_payload, resolve_backtest_data_paths
from scripts import backtest_intraday_credit_spread as bt


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backtest Nifty-adjusted 45->21 DTE campaign iron condor with roll defense.")
    p.add_argument("--start-date", default="2024-10-01")
    p.add_argument("--end-date", default="2026-03-24")
    p.add_argument("--data-dir", default="data/processed/nifty_options_parquet")
    p.add_argument("--spot-file", default="data/processed/nifty_spot_1min.parquet")
    p.add_argument("--entry-min-dte", type=int, default=40)
    p.add_argument("--entry-max-dte", type=int, default=50)
    p.add_argument("--exit-dte", type=int, default=21)
    p.add_argument("--entry-time", default="15:15")
    p.add_argument("--short-put-target", type=float, default=95.0)
    p.add_argument("--short-call-target", type=float, default=55.0)
    p.add_argument("--long-target", type=float, default=17.5)
    p.add_argument("--roll-credit-target", type=float, default=45.0)
    p.add_argument("--wing-width", type=int, default=400)
    p.add_argument("--target-pct", type=float, default=0.50)
    p.add_argument("--stop-mult", type=float, default=2.0)
    p.add_argument("--trend-mode", choices=["none", "sma", "ema"], default="ema")
    p.add_argument("--trend-length", type=int, default=50)
    p.add_argument("--use-vix-filter", action="store_true")
    p.add_argument("--min-vix", type=float, default=11.5)
    p.add_argument("--vix-file", default="data/Indiavix/INDIA VIX_5minute.csv")
    p.add_argument("--slippage-per-unit", type=float, default=0.5)
    p.add_argument("--max-rolls", type=int, default=4)
    p.add_argument("--out", default="data/research/iron_condor_campaign_latest.json")
    return p.parse_args()


def nearest_50(x: float) -> int:
    return int(round(x / bt.STRIKE_STEP) * bt.STRIKE_STEP)


def leg_price(chain: pd.DataFrame, ts: pd.Timestamp, opt_type: str, strike: int, col: str = "close") -> tuple[float | None, pd.Timestamp | None]:
    x = chain[(chain["option_type"] == opt_type) & (chain["strike"] == strike) & (chain["timestamp_ist"] >= ts)]
    if x.empty:
        return None, None
    row = x.iloc[0]
    if (row["timestamp_ist"] - ts) > pd.Timedelta(minutes=20):
        return None, None
    return float(row[col]), row["timestamp_ist"]


def load_clean_vix_map(vix_file: str, entry_time: dt.time) -> dict[dt.date, float]:
    path = Path(vix_file)
    if not path.exists():
        return {}
    df = pd.read_csv(path)
    if df.empty:
        return {}
    cols = {str(c).strip().lower(): c for c in df.columns}
    date_col = cols.get("date") or cols.get("datetime") or cols.get("timestamp")
    close_col = cols.get("close")
    if date_col is None or close_col is None:
        return {}

    out = pd.DataFrame(
        {
            "timestamp_ist": pd.to_datetime(df[date_col], errors="coerce"),
            "close": pd.to_numeric(df[close_col], errors="coerce"),
        }
    ).dropna(subset=["timestamp_ist", "close"])
    if out.empty:
        return {}

    # Source timestamps are IST naive 5-minute bars.
    if out["timestamp_ist"].dt.tz is None:
        out["timestamp_ist"] = out["timestamp_ist"].dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
    else:
        out["timestamp_ist"] = out["timestamp_ist"].dt.tz_convert("Asia/Kolkata")
    out = out.dropna(subset=["timestamp_ist"]).sort_values("timestamp_ist")
    out["trade_date"] = out["timestamp_ist"].dt.date
    out["trade_time"] = out["timestamp_ist"].dt.time
    # Keep the latest 5-minute close up to entry time for each day.
    out = out[out["trade_time"] <= entry_time]
    if out.empty:
        return {}
    last = out.groupby("trade_date", as_index=False).tail(1)
    return {row["trade_date"]: float(row["close"]) for _, row in last.iterrows()}


def choose_by_target(frame: pd.DataFrame, opt_type: str, target: float, strike_filter=None) -> int | None:
    s = frame[frame["option_type"] == opt_type].copy()
    if strike_filter is not None:
        s = s[strike_filter(s["strike"])]
    if s.empty:
        return None
    s["score"] = (s["close"] - target).abs()
    s = s.sort_values(["score", "strike"])
    return int(s.iloc[0]["strike"])


def calc_mtm_debit(active_legs: list[dict], chain: pd.DataFrame, ts: pd.Timestamp, slippage: float) -> float | None:
    debit = 0.0
    for leg in active_legs:
        p, _ = leg_price(chain, ts, leg["type"], int(leg["strike"]), "close")
        if p is None:
            return None
        action = "buy" if leg["pos"] == "short" else "sell"
        px = bt.apply_slippage(float(p), action, slippage)
        if leg["pos"] == "short":
            debit += px
        else:
            debit -= px
    return max(0.0, debit)


def select_new_spread(frame: pd.DataFrame, side: str, atm: int, roll_credit_target: float, wing_width: int) -> tuple[int, int] | None:
    # side == 'put' means we open a new put spread; 'call' means call spread.
    if side == "put":
        short_strike = choose_by_target(frame, "PE", roll_credit_target, strike_filter=lambda k: k <= atm)
        if short_strike is None:
            return None
        long_strike = short_strike - wing_width
        if long_strike not in set(frame[frame["option_type"] == "PE"]["strike"]):
            return None
        return short_strike, long_strike
    short_strike = choose_by_target(frame, "CE", roll_credit_target, strike_filter=lambda k: k >= atm)
    if short_strike is None:
        return None
    long_strike = short_strike + wing_width
    if long_strike not in set(frame[frame["option_type"] == "CE"]["strike"]):
        return None
    return short_strike, long_strike


def main() -> None:
    cli = parse_args()
    base = {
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
    args = apply_strategy_payload(build_backtest_args(base), base)
    resolve_backtest_data_paths(args)

    lot_size = bt.LOT_SIZE_NIFTY
    start = dt.date.fromisoformat(cli.start_date)
    end = dt.date.fromisoformat(cli.end_date)
    entry_time = pd.to_datetime(cli.entry_time).time()

    vix_map: dict[dt.date, float] = load_clean_vix_map(cli.vix_file, entry_time)

    open_pos = None
    trades: list[dict] = []

    with bt.FastParquetBacktestDataLoader(args) as loader:
        expiries = loader.get_expiries(start, end + dt.timedelta(days=90))
        spot = loader.load_spot(start, end)
        daily = spot.copy()
        daily["trade_date"] = daily["timestamp_ist"].dt.date
        day_close = daily.groupby("trade_date")["close"].last().reset_index()
        if cli.trend_mode == "sma":
            day_close["trend"] = day_close["close"].rolling(cli.trend_length, min_periods=max(20, cli.trend_length // 2)).mean()
        elif cli.trend_mode == "ema":
            day_close["trend"] = day_close["close"].ewm(span=cli.trend_length, adjust=False, min_periods=max(20, cli.trend_length // 2)).mean()
        else:
            day_close["trend"] = day_close["close"]
        spot_map = {row["trade_date"]: float(row["close"]) for _, row in day_close.iterrows()}
        trend_map = {row["trade_date"]: float(row["trend"]) for _, row in day_close.iterrows() if pd.notna(row["trend"])}
        days = sorted([d for d in spot_map.keys() if start <= d <= end])

        for day in days:
            ts = pd.Timestamp.combine(day, entry_time).tz_localize("Asia/Kolkata")

            if open_pos is None:
                if cli.use_vix_filter:
                    v = vix_map.get(day)
                    if v is None or v < cli.min_vix:
                        continue
                entry_expiries = [e for e in expiries if cli.entry_min_dte <= (e - day).days <= cli.entry_max_dte]
                if not entry_expiries:
                    continue
                spot_entry = spot_map[day]
                trend_val = trend_map.get(day)
                bullish = trend_val is not None and spot_entry > trend_val
                atm = nearest_50(spot_entry)

                selected = None
                for exp in sorted(entry_expiries, key=lambda e: abs((e - day).days - 45)):
                    df = loader.load_expiry_range(exp, day, day)
                    if df.empty:
                        continue
                    q = df[df["timestamp_ist"] >= ts]
                    if q.empty:
                        continue
                    bar_ts = q["timestamp_ist"].min()
                    bar = q[q["timestamp_ist"] == bar_ts]

                    put_short = choose_by_target(bar, "PE", cli.short_put_target, strike_filter=lambda k: k <= atm)
                    call_short = choose_by_target(bar, "CE", cli.short_call_target, strike_filter=lambda k: k >= atm)
                    if put_short is None or call_short is None:
                        continue

                    put_long = put_short - cli.wing_width
                    call_long = call_short + cli.wing_width
                    pe_strikes = set(bar[bar["option_type"] == "PE"]["strike"])
                    ce_strikes = set(bar[bar["option_type"] == "CE"]["strike"])
                    if put_long not in pe_strikes or call_long not in ce_strikes:
                        continue

                    active_legs = [
                        {"type": "PE", "strike": put_short, "pos": "short"},
                        {"type": "CE", "strike": call_short, "pos": "short"},
                        {"type": "PE", "strike": put_long, "pos": "long"},
                        {"type": "CE", "strike": call_long, "pos": "long"},
                    ]
                    manifest = pd.DataFrame(
                        [
                            {
                                "trade_date": day,
                                "expiry_date": exp,
                                "option_type": leg["type"],
                                "strike": leg["strike"],
                                "from_ts": ts,
                                "to_ts": pd.Timestamp.combine(exp, pd.to_datetime("15:30").time()).tz_localize("Asia/Kolkata"),
                            }
                            for leg in active_legs
                        ]
                    )
                    chain = loader.query_options_by_manifest(manifest)
                    if chain.empty:
                        continue

                    executions = []
                    credit = 0.0
                    ok = True
                    entry_ts = ts
                    for leg in active_legs:
                        raw, tpx = leg_price(chain, ts, leg["type"], int(leg["strike"]), "open")
                        if raw is None:
                            ok = False
                            break
                        side = "sell" if leg["pos"] == "short" else "buy"
                        px = bt.apply_slippage(raw, side, args.slippage_per_unit)
                        executions.append({"ts": tpx, "action": side, "price": px, "qty": lot_size})
                        credit += px if side == "sell" else -px
                        entry_ts = max(entry_ts, tpx)
                    if not ok or credit <= 0:
                        continue

                    selected = {
                        "entry_day": day,
                        "entry_ts": entry_ts,
                        "expiry": exp,
                        "spot_entry": spot_entry,
                        "atm": atm,
                        "bullish": bullish,
                        "base_credit": credit,
                        "cashflow_credit": credit,
                        "active_legs": active_legs,
                        "executions": executions,
                        "roll_count": 0,
                        "chain": chain,
                    }
                    break

                open_pos = selected
                continue

            pos = open_pos
            dte = (pos["expiry"] - day).days
            spot_now = spot_map.get(day)
            mtm_debit = calc_mtm_debit(pos["active_legs"], pos["chain"], ts, args.slippage_per_unit)
            if mtm_debit is None:
                continue
            gross_now = pos["cashflow_credit"] - mtm_debit

            # TastyTrade defense: on breach, roll untested side for additional credit.
            if spot_now is not None and pos["roll_count"] < cli.max_rolls:
                short_calls = sorted([leg["strike"] for leg in pos["active_legs"] if leg["type"] == "CE" and leg["pos"] == "short"])
                short_puts = sorted([leg["strike"] for leg in pos["active_legs"] if leg["type"] == "PE" and leg["pos"] == "short"])
                breached_call = bool(short_calls and spot_now > short_calls[0])
                breached_put = bool(short_puts and spot_now < short_puts[-1])

                if breached_call or breached_put:
                    roll_side = "put" if breached_call else "call"
                    # close untested side legs
                    keep_legs = []
                    close_legs = []
                    for leg in pos["active_legs"]:
                        if roll_side == "put" and leg["type"] == "PE":
                            close_legs.append(leg)
                        elif roll_side == "call" and leg["type"] == "CE":
                            close_legs.append(leg)
                        else:
                            keep_legs.append(leg)
                    can_roll = len(close_legs) == 2
                    if can_roll:
                        for leg in close_legs:
                            raw, tpx = leg_price(pos["chain"], ts, leg["type"], int(leg["strike"]), "close")
                            if raw is None:
                                can_roll = False
                                break
                            # opposite of entry to close
                            side = "buy" if leg["pos"] == "short" else "sell"
                            px = bt.apply_slippage(raw, side, args.slippage_per_unit)
                            pos["executions"].append({"ts": tpx, "action": side, "price": px, "qty": lot_size})
                            pos["cashflow_credit"] += px if side == "sell" else -px
                    if can_roll:
                        day_df = pos["chain"]
                        q = day_df[day_df["timestamp_ist"] >= ts]
                        if not q.empty:
                            bar_ts = q["timestamp_ist"].min()
                            bar = q[q["timestamp_ist"] == bar_ts]
                            atm = nearest_50(spot_now)
                            new_pair = select_new_spread(bar, roll_side, atm, cli.roll_credit_target, cli.wing_width)
                            if new_pair is not None:
                                s_strike, l_strike = new_pair
                                nlegs = [
                                    {"type": "PE" if roll_side == "put" else "CE", "strike": s_strike, "pos": "short"},
                                    {"type": "PE" if roll_side == "put" else "CE", "strike": l_strike, "pos": "long"},
                                ]
                                opened = True
                                for leg in nlegs:
                                    raw, tpx = leg_price(pos["chain"], ts, leg["type"], int(leg["strike"]), "open")
                                    if raw is None:
                                        opened = False
                                        break
                                    side = "sell" if leg["pos"] == "short" else "buy"
                                    px = bt.apply_slippage(raw, side, args.slippage_per_unit)
                                    pos["executions"].append({"ts": tpx, "action": side, "price": px, "qty": lot_size})
                                    pos["cashflow_credit"] += px if side == "sell" else -px
                                if opened:
                                    pos["active_legs"] = keep_legs + nlegs
                                    pos["roll_count"] += 1

                    mtm_debit = calc_mtm_debit(pos["active_legs"], pos["chain"], ts, args.slippage_per_unit)
                    if mtm_debit is None:
                        continue
                    gross_now = pos["cashflow_credit"] - mtm_debit

            target_amt = cli.target_pct * pos["base_credit"]
            stop_amt = cli.stop_mult * pos["base_credit"]
            exit_reason = None
            if gross_now >= target_amt:
                exit_reason = "profit_target_50pct"
            elif gross_now <= -stop_amt:
                exit_reason = "hard_stop_200pct"
            elif dte <= cli.exit_dte:
                exit_reason = "time_exit_21dte"

            if exit_reason:
                close_ok = True
                for leg in pos["active_legs"]:
                    raw, tpx = leg_price(pos["chain"], ts, leg["type"], int(leg["strike"]), "close")
                    if raw is None:
                        close_ok = False
                        break
                    side = "buy" if leg["pos"] == "short" else "sell"
                    px = bt.apply_slippage(raw, side, args.slippage_per_unit)
                    pos["executions"].append({"ts": tpx, "action": side, "price": px, "qty": lot_size})
                    pos["cashflow_credit"] += px if side == "sell" else -px
                if not close_ok:
                    continue

                charges = bt.charge_breakdown(pos["executions"], args)["total_charges"]
                pnl_lot = pos["cashflow_credit"] * lot_size - charges
                trades.append(
                    {
                        "entry_date": str(pos["entry_day"]),
                        "exit_date": str(day),
                        "expiry": str(pos["expiry"]),
                        "base_credit": round(pos["base_credit"], 2),
                        "net_credit_after_rolls": round(pos["cashflow_credit"], 2),
                        "roll_count": int(pos["roll_count"]),
                        "bullish": bool(pos["bullish"]),
                        "dte_exit": int(dte),
                        "reason": exit_reason,
                        "pnl_lot": round(float(pnl_lot), 2),
                    }
                )
                open_pos = None

    if trades:
        df = pd.DataFrame(trades)
        summary = {
            "trades": int(len(df)),
            "total_pnl": round(float(df["pnl_lot"].sum()), 2),
            "win_rate_pct": round(float((df["pnl_lot"] > 0).mean() * 100), 1),
            "avg_pnl": round(float(df["pnl_lot"].mean()), 2),
            "best": round(float(df["pnl_lot"].max()), 2),
            "worst": round(float(df["pnl_lot"].min()), 2),
            "reasons": df["reason"].value_counts().to_dict(),
            "avg_rolls": round(float(df["roll_count"].mean()), 2),
            "max_rolls": int(df["roll_count"].max()),
            "sample": df.head(10).to_dict(orient="records"),
        }
    else:
        summary = {"trades": 0, "total_pnl": 0.0, "message": "No trades generated."}

    output = {
        "config": vars(cli),
        "notes": {
            "vix_filter": (
                f"enabled; source={cli.vix_file}; days={len(vix_map)}; threshold>={cli.min_vix}"
                if cli.use_vix_filter
                else "disabled"
            ),
            "trend_filter": f"{cli.trend_mode.upper()}{cli.trend_length}" if cli.trend_mode != "none" else "disabled",
            "roll_defense": "enabled",
        },
        "summary": summary,
    }

    out_path = Path(cli.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
