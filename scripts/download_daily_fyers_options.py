#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import time
from pathlib import Path

import pandas as pd

from fyers_symbol_discovery import FYERS_SESSION_FILE, fyers_client


ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "market_landing" / "raw" / "fyers_options"
SUMMARY_DIR = ROOT / "data" / "market_landing" / "summaries"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download one-day FYERS 1-minute NIFTY option candles.")
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--symbols-file", required=True, help="JSON file produced by fyers_symbol_discovery.py")
    parser.add_argument("--request-delay-seconds", type=float, default=0.2)
    parser.add_argument("--max-symbols", type=int, default=0)
    parser.add_argument("--resume", action="store_true")
    return parser.parse_args()


def load_symbols(symbols_file: Path) -> list[str]:
    payload = json.loads(symbols_file.read_text())
    symbols = payload.get("symbols") or []
    return [row["symbol"] for row in symbols if isinstance(row, dict) and row.get("symbol")]


def output_paths(trade_date: str, symbol: str) -> tuple[Path, Path]:
    safe_symbol = symbol.replace(":", "_").replace("/", "_")
    day_dir = RAW_DIR / trade_date
    return day_dir / f"{safe_symbol}.jsonl", day_dir / f"{safe_symbol}.csv"


def download_one_symbol(fyers, trade_date: str, symbol: str, delay_seconds: float, resume: bool) -> dict:
    raw_path, csv_path = output_paths(trade_date, symbol)
    if resume and raw_path.exists() and csv_path.exists():
        return {"symbol": symbol, "status": "skipped", "raw_file": str(raw_path), "csv_file": str(csv_path)}

    raw_path.parent.mkdir(parents=True, exist_ok=True)
    response = fyers.history(
        data={
            "symbol": symbol,
            "resolution": "1",
            "date_format": "1",
            "range_from": trade_date,
            "range_to": trade_date,
            "cont_flag": "1",
        }
    )
    raw_path.write_text(json.dumps(response) + "\n")
    candles = response.get("candles") if isinstance(response, dict) else None
    if not candles:
        return {"symbol": symbol, "status": "failed", "error": response}

    frame = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume"])
    frame["timestamp_ist"] = pd.to_datetime(frame["timestamp"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    frame.insert(0, "symbol", symbol)
    frame.to_csv(csv_path, index=False)
    time.sleep(max(0.0, delay_seconds))
    return {
        "symbol": symbol,
        "status": "ok",
        "rows": int(len(frame)),
        "raw_file": str(raw_path),
        "csv_file": str(csv_path),
    }


def main() -> None:
    args = parse_args()
    if not FYERS_SESSION_FILE.exists():
        raise SystemExit(f"Missing FYERS session file: {FYERS_SESSION_FILE}")
    symbols_file = Path(args.symbols_file)
    symbols = load_symbols(symbols_file)
    if not symbols:
        raise SystemExit("No symbols found in symbols file.")
    if args.max_symbols > 0:
        symbols = symbols[: args.max_symbols]

    fyers = fyers_client()
    started_at = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec="seconds")
    results = []
    completed = failed = skipped = 0

    for symbol in symbols:
        result = download_one_symbol(fyers, args.trade_date, symbol, args.request_delay_seconds, args.resume)
        results.append(result)
        if result["status"] == "ok":
            completed += 1
        elif result["status"] == "skipped":
            skipped += 1
        else:
            failed += 1

    summary = {
        "trade_date": args.trade_date,
        "started_at": started_at,
        "finished_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec="seconds"),
        "symbols_file": str(symbols_file),
        "requested_symbols": len(symbols),
        "completed": completed,
        "failed": failed,
        "skipped": skipped,
        "results": results,
    }
    summary_path = SUMMARY_DIR / f"fyers_daily_download_{args.trade_date}.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2))
    print(json.dumps({"summary_file": str(summary_path), "completed": completed, "failed": failed, "skipped": skipped}, indent=2))


if __name__ == "__main__":
    main()
