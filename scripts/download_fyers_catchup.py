#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import time
from pathlib import Path

import pandas as pd

from fyers_symbol_discovery import extract_option_symbols, fyers_client, parse_symbol
from process_daily_market_data import refresh_manifest


ROOT = Path(__file__).resolve().parents[1]
PROCESSED_OPTIONS_DIR = ROOT / "data" / "processed" / "nifty_options_parquet"
PROCESSED_SPOT_FILE = ROOT / "data" / "processed" / "nifty_spot_1min.parquet"
MARKET_CACHE_ROOT = ROOT / "data" / "market_cache"
MARKET_CACHE_OPTIONS_DIR = MARKET_CACHE_ROOT / "options_full"
MARKET_CACHE_SPOT_FILE = MARKET_CACHE_ROOT / "spot" / "nifty_spot_1min.parquet"
SUMMARY_DIR = ROOT / "data" / "market_landing" / "summaries"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Catch up FYERS NIFTY spot/options data after the local historical dataset.")
    parser.add_argument("--start-date", required=True)
    parser.add_argument("--end-date", required=True)
    parser.add_argument("--strike-range", type=int, default=30)
    parser.add_argument("--expiry-index", type=int, default=0, help="0 = nearest active expiry from FYERS optionchain.")
    parser.add_argument("--request-delay-seconds", type=float, default=0.25)
    parser.add_argument("--max-symbols", type=int, default=0)
    parser.add_argument("--skip-options", action="store_true")
    parser.add_argument("--skip-spot", action="store_true")
    return parser.parse_args()


def ist_now() -> str:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec="seconds")


def normalize_ts_from_epoch(frame: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(frame["timestamp"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")


def load_existing_spot(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=["timestamp_ist", "open", "high", "low", "close", "volume"])
    out = pd.read_parquet(path)
    out["timestamp_ist"] = pd.to_datetime(out["timestamp_ist"], errors="coerce")
    if out["timestamp_ist"].dt.tz is None:
        out["timestamp_ist"] = out["timestamp_ist"].dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
    else:
        out["timestamp_ist"] = out["timestamp_ist"].dt.tz_convert("Asia/Kolkata")
    return out


def write_spot_files(frame: pd.DataFrame) -> dict:
    frame = frame.dropna(subset=["timestamp_ist", "open", "high", "low", "close"])
    frame = frame.drop_duplicates(subset=["timestamp_ist"], keep="last").sort_values("timestamp_ist").reset_index(drop=True)
    for path in [PROCESSED_SPOT_FILE, MARKET_CACHE_SPOT_FILE]:
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(path, index=False, compression="zstd")
    return {
        "rows": int(len(frame)),
        "min": frame["timestamp_ist"].min().isoformat() if len(frame) else None,
        "max": frame["timestamp_ist"].max().isoformat() if len(frame) else None,
    }


def download_spot(fyers, start_date: str, end_date: str) -> dict:
    response = fyers.history(
        data={
            "symbol": "NSE:NIFTY50-INDEX",
            "resolution": "1",
            "date_format": "1",
            "range_from": start_date,
            "range_to": end_date,
            "cont_flag": "1",
        }
    )
    candles = response.get("candles") if isinstance(response, dict) else None
    if not candles:
        return {"status": "failed", "response": response}
    downloaded = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume"])
    downloaded["timestamp_ist"] = normalize_ts_from_epoch(downloaded)
    downloaded = downloaded[["timestamp_ist", "open", "high", "low", "close", "volume"]]
    existing = load_existing_spot(PROCESSED_SPOT_FILE)
    combined = pd.concat([existing, downloaded], ignore_index=True)
    stats = write_spot_files(combined)
    return {"status": "ok", "downloaded_rows": int(len(downloaded)), **stats}


def optionchain_for_expiry(fyers, strike_range: int, expiry_index: int) -> tuple[dict, dt.date, str]:
    root_response = fyers.optionchain(data={"symbol": "NSE:NIFTY50-INDEX", "strikecount": max(1, strike_range), "timestamp": ""})
    expiry_data = (root_response.get("data") or {}).get("expiryData") or []
    if not expiry_data:
        raise RuntimeError(f"FYERS optionchain did not return expiryData: {root_response}")
    selected = expiry_data[min(max(0, expiry_index), len(expiry_data) - 1)]
    expiry_date = dt.datetime.strptime(selected["date"], "%d-%m-%Y").date()
    expiry_ts = str(selected["expiry"])
    response = fyers.optionchain(data={"symbol": "NSE:NIFTY50-INDEX", "strikecount": max(1, strike_range), "timestamp": expiry_ts})
    return response, expiry_date, expiry_ts


def normalize_option_candles(symbol: str, expiry_date: dt.date, candles: list[list]) -> pd.DataFrame:
    parsed = parse_symbol(symbol)
    if not parsed:
        raise ValueError(f"Could not parse option symbol: {symbol}")
    frame = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume"])
    frame["timestamp_ist"] = normalize_ts_from_epoch(frame)
    frame["trade_date"] = frame["timestamp_ist"].dt.date.astype(str)
    frame["expiry_date"] = expiry_date.isoformat()
    frame["option_type"] = parsed["option_type"]
    frame["strike"] = int(parsed["strike"])
    frame["oi"] = 0
    frame["underlying"] = "NIFTY"
    frame["contract_symbol"] = symbol
    frame["source_file"] = "fyers_catchup"
    frame["source"] = "fyers_catchup"
    frame["ingested_at"] = pd.Timestamp.now(tz="Asia/Kolkata")
    frame["quality_flags"] = ""
    return frame[
        [
            "timestamp_ist",
            "trade_date",
            "expiry_date",
            "option_type",
            "strike",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "oi",
            "underlying",
            "contract_symbol",
            "source_file",
            "source",
            "ingested_at",
            "quality_flags",
        ]
    ]


def append_partitioned(frame: pd.DataFrame) -> dict:
    if frame.empty:
        return {"rows": 0, "trade_dates": 0, "processed_files": 0, "cache_files": 0}
    frame = frame.drop_duplicates(subset=["timestamp_ist", "expiry_date", "option_type", "strike"], keep="last")
    processed_files = 0
    cache_files = 0
    for (expiry_date, option_type), part in frame.groupby(["expiry_date", "option_type"]):
        out_dir = PROCESSED_OPTIONS_DIR / f"expiry_date={expiry_date}" / f"option_type={option_type}"
        out_dir.mkdir(parents=True, exist_ok=True)
        part.drop(columns=["trade_date"], errors="ignore").to_parquet(out_dir / "fyers_catchup.parquet", index=False, compression="zstd")
        processed_files += 1
    for (trade_date, option_type), part in frame.groupby(["trade_date", "option_type"]):
        out_dir = MARKET_CACHE_OPTIONS_DIR / f"trade_date={trade_date}" / f"option_type={option_type}"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "fyers_catchup.parquet"
        existing = pd.read_parquet(out_path) if out_path.exists() else pd.DataFrame()
        combined = pd.concat([existing, part], ignore_index=True) if not existing.empty else part
        combined = combined.drop_duplicates(subset=["timestamp_ist", "expiry_date", "option_type", "strike"], keep="last")
        combined.to_parquet(out_path, index=False, compression="zstd")
        cache_files += 1
    refresh_manifest(MARKET_CACHE_ROOT)
    return {
        "rows": int(len(frame)),
        "trade_dates": int(frame["trade_date"].nunique()),
        "processed_files": processed_files,
        "cache_files": cache_files,
    }


def download_options(fyers, start_date: str, end_date: str, strike_range: int, expiry_index: int, delay: float, max_symbols: int) -> dict:
    chain_response, expiry_date, expiry_ts = optionchain_for_expiry(fyers, strike_range, expiry_index)
    symbols = extract_option_symbols(chain_response)
    if max_symbols > 0:
        symbols = symbols[:max_symbols]
    frames: list[pd.DataFrame] = []
    results = []
    for symbol in symbols:
        response = fyers.history(
            data={
                "symbol": symbol,
                "resolution": "1",
                "date_format": "1",
                "range_from": start_date,
                "range_to": end_date,
                "cont_flag": "1",
            }
        )
        candles = response.get("candles") if isinstance(response, dict) else None
        if candles:
            frames.append(normalize_option_candles(symbol, expiry_date, candles))
            results.append({"symbol": symbol, "status": "ok", "rows": len(candles)})
        else:
            results.append({"symbol": symbol, "status": "failed", "response": response})
        time.sleep(max(0.0, delay))
    combined = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    write_stats = append_partitioned(combined)
    failed = [item for item in results if item["status"] != "ok"]
    return {
        "status": "ok" if frames else "failed",
        "expiry_date": expiry_date.isoformat(),
        "expiry_timestamp": expiry_ts,
        "requested_symbols": len(symbols),
        "successful_symbols": len(results) - len(failed),
        "failed_symbols": len(failed),
        "write": write_stats,
        "failed_preview": failed[:10],
    }


def main() -> None:
    args = parse_args()
    fyers = fyers_client()
    summary = {
        "created_at": ist_now(),
        "start_date": args.start_date,
        "end_date": args.end_date,
        "strike_range": args.strike_range,
        "limitations": [
            "FYERS rejected tested expired April/May symbols after expiry, so this catch-up can only download currently active option contracts.",
            "For fully accurate April/early-May nearest-expiry backtests, import an official expired-symbol historical dump if FYERS support provides one.",
        ],
    }
    if not args.skip_spot:
        summary["spot"] = download_spot(fyers, args.start_date, args.end_date)
    if not args.skip_options:
        summary["options"] = download_options(
            fyers,
            args.start_date,
            args.end_date,
            args.strike_range,
            args.expiry_index,
            args.request_delay_seconds,
            args.max_symbols,
        )
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    out_path = SUMMARY_DIR / f"fyers_catchup_{args.start_date}_to_{args.end_date}.json"
    out_path.write_text(json.dumps(summary, indent=2))
    print(json.dumps({"summary_file": str(out_path), **summary}, indent=2))


if __name__ == "__main__":
    main()
