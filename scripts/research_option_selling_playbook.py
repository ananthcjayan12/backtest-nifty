#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pandas as pd

sys.path.append(str(Path(__file__).resolve().parent))
import backtest_intraday_credit_spread as bt  # noqa: E402


@dataclass(frozen=True)
class Leg:
    option_type: str
    strike: int
    pos: str  # short or long


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Research common intraday option-selling playbook strategies.")
    p.add_argument("--data-dir", default="data/processed/nifty_options_parquet")
    p.add_argument("--spot-file", default="data/processed/nifty_spot_1min.parquet")
    p.add_argument("--validation-start", default="2025-01-01")
    p.add_argument("--validation-end", default="2025-03-31")
    p.add_argument("--full-start", default="2024-10-01")
    p.add_argument("--full-end", default="2026-03-24")
    p.add_argument("--top-n", type=int, default=12)
    p.add_argument("--min-full-trades", type=int, default=50)
    p.add_argument("--out", default="data/research/option_selling_playbook_results.json")
    p.add_argument("--brokerage-per-order", type=float, default=20.0)
    p.add_argument("--exchange-txn-rate", type=float, default=0.0003553)
    p.add_argument("--sebi-rate", type=float, default=0.000001)
    p.add_argument("--stamp-duty-rate", type=float, default=0.00003)
    p.add_argument("--gst-rate", type=float, default=0.18)
    p.add_argument("--slippage-per-unit", type=float, default=0.5)
    return p.parse_args()


def to_date(value: str) -> dt.date:
    return dt.date.fromisoformat(value)


def ist_ts(day: dt.date, time_value: str) -> pd.Timestamp:
    return pd.Timestamp.combine(day, pd.to_datetime(time_value).time()).tz_localize("Asia/Kolkata")


def metric(rows: list[dict]) -> dict:
    if not rows:
        return {"trades": 0, "pnl": 0.0, "win_rate": 0.0, "max_dd": 0.0, "avg": 0.0, "monthly": {}}
    df = pd.DataFrame(rows)
    pnl = df["pnl"].astype(float)
    eq = pnl.cumsum()
    dd = eq - eq.cummax()
    df["month"] = pd.to_datetime(df["date"]).dt.to_period("M").astype(str)
    monthly = df.groupby("month")["pnl"].sum().round(2).to_dict()
    return {
        "trades": int(len(df)),
        "pnl": round(float(pnl.sum()), 2),
        "win_rate": round(float((pnl > 0).mean() * 100), 1),
        "max_dd": round(float(dd.min()), 2),
        "avg": round(float(pnl.mean()), 2),
        "profit_factor": round(float(pnl[pnl > 0].sum() / abs(pnl[pnl < 0].sum())), 2) if (pnl < 0).any() else None,
        "profitable_months": int(sum(1 for value in monthly.values() if value > 0)),
        "months": int(len(monthly)),
        "monthly": monthly,
        "reasons": df["reason"].value_counts().to_dict(),
    }


def build_candidates() -> list[dict]:
    candidates: list[dict] = []

    def add(name: str, **params) -> None:
        item = dict(params)
        item["name"] = name
        candidates.append(item)

    # Defined-risk neutral premium selling: short strangle protected by long wings.
    for entry in ["10:00", "10:30"]:
        for short_otm, long_otm in [(2, 7), (3, 8), (4, 9), (5, 10)]:
            for target in [0.25, 0.35, 0.50]:
                for stop in [0.75, 1.00, 1.50]:
                    for min_credit in [0.0, 40.0, 60.0]:
                        add(
                            f"Iron Condor {entry} {short_otm}/{long_otm} T{target} SL{stop} C{min_credit}",
                            kind="iron_condor",
                            entry_time=entry,
                            exit_time="15:15",
                            short_otm=short_otm,
                            long_otm=long_otm,
                            target_pct=target,
                            stop_pct=stop,
                            min_dte=2,
                            max_dte=6,
                            min_credit=min_credit,
                            max_credit=0.0,
                        )

    # Defined-risk short straddle: high credit, wings cap disaster risk.
    for entry in ["09:45", "10:00", "10:30"]:
        for wing in [4, 6, 8, 10]:
            for target in [0.20, 0.25, 0.35]:
                for stop in [0.50, 0.75, 1.00]:
                    add(
                        f"Iron Fly {entry} wing{wing} T{target} SL{stop}",
                        kind="iron_fly",
                        entry_time=entry,
                        exit_time="15:15",
                        wing=wing,
                        target_pct=target,
                        stop_pct=stop,
                        min_dte=1,
                        max_dte=6,
                        min_credit=0.0,
                        max_credit=0.0,
                    )

    # Undefined-risk benchmarks. Useful for research, not auto-saved as deployable presets.
    for entry in ["10:00", "10:30"]:
        for short_otm in [3, 4, 5, 6]:
            for target in [0.25, 0.35, 0.50]:
                for stop in [0.75, 1.00, 1.50]:
                    add(
                        f"Short Strangle Benchmark {entry} {short_otm} T{target} SL{stop}",
                        kind="short_strangle",
                        entry_time=entry,
                        exit_time="15:15",
                        short_otm=short_otm,
                        target_pct=target,
                        stop_pct=stop,
                        min_dte=2,
                        max_dte=6,
                        min_credit=0.0,
                        max_credit=0.0,
                        benchmark_only=True,
                    )

    for entry in ["09:45", "10:00", "10:30"]:
        for target in [0.20, 0.25, 0.35]:
            for stop in [0.50, 0.75, 1.00]:
                add(
                    f"Short Straddle Benchmark {entry} T{target} SL{stop}",
                    kind="short_straddle",
                    entry_time=entry,
                    exit_time="15:15",
                    target_pct=target,
                    stop_pct=stop,
                    min_dte=1,
                    max_dte=6,
                    min_credit=0.0,
                    max_credit=0.0,
                    benchmark_only=True,
                )
    return candidates


def build_legs(strategy: dict, atm: int) -> list[Leg]:
    kind = strategy["kind"]
    if kind == "iron_condor":
        short = int(strategy["short_otm"]) * bt.STRIKE_STEP
        long = int(strategy["long_otm"]) * bt.STRIKE_STEP
        return [
            Leg("PE", atm - short, "short"),
            Leg("PE", atm - long, "long"),
            Leg("CE", atm + short, "short"),
            Leg("CE", atm + long, "long"),
        ]
    if kind == "iron_fly":
        wing = int(strategy["wing"]) * bt.STRIKE_STEP
        return [
            Leg("PE", atm, "short"),
            Leg("CE", atm, "short"),
            Leg("PE", atm - wing, "long"),
            Leg("CE", atm + wing, "long"),
        ]
    if kind == "short_strangle":
        short = int(strategy["short_otm"]) * bt.STRIKE_STEP
        return [Leg("PE", atm - short, "short"), Leg("CE", atm + short, "short")]
    if kind == "short_straddle":
        return [Leg("PE", atm, "short"), Leg("CE", atm, "short")]
    raise ValueError(f"Unknown strategy kind: {kind}")


def build_manifest(day: dt.date, expiry: dt.date, legs: Iterable[Leg], entry_ts: pd.Timestamp, exit_ts: pd.Timestamp) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "trade_date": day,
                "expiry_date": expiry,
                "option_type": leg.option_type,
                "strike": leg.strike,
                "from_ts": entry_ts,
                "to_ts": exit_ts,
            }
            for leg in legs
        ]
    )


def build_price_frame(chain: pd.DataFrame, legs: list[Leg]) -> pd.DataFrame:
    frames = []
    for idx, leg in enumerate(legs):
        frame = chain[(chain["option_type"] == leg.option_type) & (chain["strike"] == leg.strike)][
            ["timestamp_ist", "open", "high", "low", "close"]
        ].copy()
        frame = frame.rename(columns={col: f"l{idx}_{col}" for col in ["open", "high", "low", "close"]})
        frames.append(frame)
    if not frames:
        return pd.DataFrame()
    merged = frames[0]
    for frame in frames[1:]:
        merged = merged.merge(frame, on="timestamp_ist", how="inner")
    return merged.sort_values("timestamp_ist").reset_index(drop=True)


def leg_entry_prices(row: pd.Series, legs: list[Leg], slippage: float) -> list[float]:
    prices = []
    for idx, leg in enumerate(legs):
        action = "sell" if leg.pos == "short" else "buy"
        prices.append(bt.apply_slippage(float(row[f"l{idx}_open"]), action, slippage))
    return prices


def close_prices(row: pd.Series, legs: list[Leg], mode: str, slippage: float) -> list[float]:
    prices = []
    for idx, leg in enumerate(legs):
        if mode == "open":
            raw = row[f"l{idx}_open"]
        elif mode == "close":
            raw = row[f"l{idx}_close"]
        elif mode == "adverse":
            raw = row[f"l{idx}_high"] if leg.pos == "short" else row[f"l{idx}_low"]
        elif mode == "favorable":
            raw = row[f"l{idx}_low"] if leg.pos == "short" else row[f"l{idx}_high"]
        else:
            raise ValueError(mode)
        action = "buy" if leg.pos == "short" else "sell"
        prices.append(bt.apply_slippage(float(raw), action, slippage))
    return prices


def entry_credit(prices: list[float], legs: list[Leg]) -> float:
    return sum(price for price, leg in zip(prices, legs) if leg.pos == "short") - sum(
        price for price, leg in zip(prices, legs) if leg.pos == "long"
    )


def close_debit(prices: list[float], legs: list[Leg]) -> float:
    return sum(price for price, leg in zip(prices, legs) if leg.pos == "short") - sum(
        price for price, leg in zip(prices, legs) if leg.pos == "long"
    )


def fill_at_debit(row: pd.Series, legs: list[Leg], fill_debit: float, slippage: float) -> list[float]:
    prices = close_prices(row, legs, "open", slippage)
    diff = fill_debit - close_debit(prices, legs)
    for idx, leg in enumerate(legs):
        if leg.pos == "short":
            prices[idx] = max(0.0, prices[idx] + diff)
            break
    return prices


def simulate_day(loader: bt.FastParquetBacktestDataLoader, spot_day: pd.DataFrame, day: dt.date, strategy: dict, args: argparse.Namespace) -> dict | None:
    expiry = loader.get_nearest_expiry(day)
    if expiry is None:
        return None
    dte = (expiry - day).days
    if dte < int(strategy.get("min_dte", 0)) or dte > int(strategy.get("max_dte", 999)):
        return None

    entry_ts = ist_ts(day, strategy["entry_time"])
    exit_ts = ist_ts(day, strategy["exit_time"])
    spot_rows = spot_day[spot_day["timestamp_ist"] >= entry_ts]
    if spot_rows.empty:
        return None
    spot_entry = float(spot_rows.iloc[0]["open"])
    atm = int(round(spot_entry / bt.STRIKE_STEP) * bt.STRIKE_STEP)
    legs = build_legs(strategy, atm)
    chain = loader.query_options_by_manifest(build_manifest(day, expiry, legs, entry_ts, exit_ts))
    px = build_price_frame(chain, legs)
    if px.empty:
        return None
    px = px[px["timestamp_ist"] >= entry_ts].reset_index(drop=True)
    if px.empty:
        return None

    entry_row = px.iloc[0]
    actual_entry_ts = entry_row["timestamp_ist"]
    entries = leg_entry_prices(entry_row, legs, args.slippage_per_unit)
    credit = entry_credit(entries, legs)
    if credit <= 0:
        return None
    if credit < float(strategy.get("min_credit", 0.0)):
        return None
    max_credit = float(strategy.get("max_credit", 0.0))
    if max_credit > 0 and credit > max_credit:
        return None

    target_debit = credit * (1.0 - float(strategy["target_pct"]))
    stop_debit = credit * (1.0 + float(strategy["stop_pct"]))
    exit_reason = "time_exit"
    exit_row = px.iloc[-1]
    exits = close_prices(exit_row, legs, "close", args.slippage_per_unit)
    actual_exit_ts = exit_row["timestamp_ist"]

    for _, row in px.iloc[1:].iterrows():
        open_debit = close_debit(close_prices(row, legs, "open", args.slippage_per_unit), legs)
        favorable_debit = close_debit(close_prices(row, legs, "favorable", args.slippage_per_unit), legs)
        adverse_debit = close_debit(close_prices(row, legs, "adverse", args.slippage_per_unit), legs)
        events = []
        if favorable_debit <= target_debit:
            events.append(("profit_target", target_debit))
        if adverse_debit >= stop_debit:
            events.append(("stop_loss", stop_debit))
        if not events:
            continue
        # Neutral same-candle ordering: fill the trigger closest to the candle open; stop wins exact ties.
        events.sort(key=lambda item: (abs(item[1] - open_debit), 0 if item[0] == "stop_loss" else 1))
        exit_reason, fill_debit = events[0]
        exits = fill_at_debit(row, legs, fill_debit, args.slippage_per_unit)
        actual_exit_ts = row["timestamp_ist"]
        break

    gross_per_unit = credit - close_debit(exits, legs)
    qty = bt.LOT_SIZE_NIFTY
    executions = []
    for price, leg in zip(entries, legs):
        executions.append({"action": "sell" if leg.pos == "short" else "buy", "price": price, "qty": qty, "ts": actual_entry_ts})
    for price, leg in zip(exits, legs):
        executions.append({"action": "buy" if leg.pos == "short" else "sell", "price": price, "qty": qty, "ts": actual_exit_ts})
    charges = bt.charge_breakdown(executions, args)["total_charges"]
    return {
        "date": day.isoformat(),
        "kind": strategy["kind"],
        "strategy": strategy["name"],
        "benchmark_only": bool(strategy.get("benchmark_only", False)),
        "entry": actual_entry_ts.isoformat(),
        "exit": actual_exit_ts.isoformat(),
        "expiry": expiry.isoformat(),
        "dte": dte,
        "spot": round(spot_entry, 2),
        "atm": atm,
        "credit": round(credit, 2),
        "gross_per_unit": round(gross_per_unit, 2),
        "charges": round(charges, 2),
        "pnl": round(gross_per_unit * qty - charges, 2),
        "reason": exit_reason,
        "legs": [leg.__dict__ for leg in legs],
    }


def run_strategy(loader: bt.FastParquetBacktestDataLoader, spot: pd.DataFrame, start: dt.date, end: dt.date, strategy: dict, args: argparse.Namespace) -> list[dict]:
    rows = []
    mask = (spot["timestamp_ist"].dt.date >= start) & (spot["timestamp_ist"].dt.date <= end)
    for day, spot_day in spot[mask].groupby(spot[mask]["timestamp_ist"].dt.date):
        result = simulate_day(loader, spot_day, day, strategy, args)
        if result is not None:
            rows.append(result)
    return rows


def main() -> None:
    args = parse_args()
    validation_start = to_date(args.validation_start)
    validation_end = to_date(args.validation_end)
    full_start = to_date(args.full_start)
    full_end = to_date(args.full_end)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    candidates = build_candidates()
    loader_args = argparse.Namespace(data_dir=args.data_dir, spot_file=args.spot_file)
    results = []
    with bt.FastParquetBacktestDataLoader(loader_args) as loader:
        spot = loader.load_spot(full_start, full_end)
        for idx, candidate in enumerate(candidates, 1):
            rows = run_strategy(loader, spot, validation_start, validation_end, candidate, args)
            summary = metric(rows)
            results.append({"candidate": candidate, "validation": summary})
            if idx % 25 == 0:
                top = sorted(results, key=lambda item: item["validation"]["pnl"], reverse=True)[:5]
                print(
                    "VALIDATION_PROGRESS",
                    idx,
                    "/",
                    len(candidates),
                    json.dumps([(item["candidate"]["name"], item["validation"]) for item in top]),
                    flush=True,
                )

        survivors = [
            item
            for item in results
            if item["validation"]["pnl"] > 0 and item["validation"]["trades"] >= 10
        ]
        survivors = sorted(
            survivors,
            key=lambda item: (item["validation"]["pnl"], item["validation"]["win_rate"], -abs(item["validation"]["max_dd"])),
            reverse=True,
        )[: args.top_n]
        print("VALIDATION_DONE", json.dumps({"tested": len(candidates), "survivors": len(survivors)}), flush=True)

        full_results = []
        for idx, item in enumerate(survivors, 1):
            rows = run_strategy(loader, spot, full_start, full_end, item["candidate"], args)
            summary = metric(rows)
            full_item = {"candidate": item["candidate"], "validation": item["validation"], "full": summary, "sample_trades": rows[:5]}
            full_results.append(full_item)
            print("FULL_RESULT", idx, json.dumps({"name": item["candidate"]["name"], "validation": item["validation"], "full": summary}), flush=True)

    passed = [
        item
        for item in full_results
        if item["full"]["pnl"] > 0 and item["full"]["trades"] >= args.min_full_trades
    ]
    passed = sorted(passed, key=lambda item: (item["full"]["pnl"], item["full"]["win_rate"], -abs(item["full"]["max_dd"])), reverse=True)
    payload = {
        "run_at": pd.Timestamp.now(tz="Asia/Kolkata").isoformat(),
        "execution_model": "neutral_entry_open_trigger_exit_no_future_5m_signal_free_time_entry",
        "validation_window": [args.validation_start, args.validation_end],
        "full_window": [args.full_start, args.full_end],
        "tested": len(candidates),
        "survivors": survivors,
        "full_results": full_results,
        "passed": passed,
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print("PASSED_FULL", json.dumps(passed[:5]), flush=True)
    print(f"results_json={out_path}", flush=True)


if __name__ == "__main__":
    main()
