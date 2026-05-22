#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
from hashlib import sha256
from pathlib import Path

import duckdb
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAW_ROOT = ROOT / "data" / "market_landing" / "raw" / "fyers_options"
DEFAULT_CACHE_ROOT = ROOT / "data" / "market_cache"
DEFAULT_SUMMARY_ROOT = ROOT / "data" / "market_landing" / "summaries"
SYMBOL_PATTERN = re.compile(r".*?(?P<strike>\d+)(?P<option_type>CE|PE)$")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Process one-day FYERS raw option downloads into curated market_cache Parquet.")
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--raw-root", default=str(DEFAULT_RAW_ROOT))
    parser.add_argument("--cache-root", default=str(DEFAULT_CACHE_ROOT))
    parser.add_argument("--summary-root", default=str(DEFAULT_SUMMARY_ROOT))
    parser.add_argument("--reset-date", action="store_true")
    return parser.parse_args()


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_symbol(symbol: str) -> tuple[int, str]:
    match = SYMBOL_PATTERN.search(symbol)
    if not match:
        raise ValueError(f"Could not parse strike/type from symbol: {symbol}")
    return int(match.group("strike")), match.group("option_type").upper()


def normalize_ts(series: pd.Series) -> pd.Series:
    ts = pd.to_datetime(series, errors="coerce")
    if getattr(ts.dt, "tz", None) is None:
        return ts.dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
    return ts.dt.tz_convert("Asia/Kolkata")


def load_raw_day(raw_day_dir: Path) -> tuple[pd.DataFrame, list[dict]]:
    frames: list[pd.DataFrame] = []
    failures: list[dict] = []
    for csv_path in sorted(raw_day_dir.glob("*.csv")):
        try:
            df = pd.read_csv(csv_path)
            if df.empty:
                failures.append({"file": str(csv_path), "error": "empty csv"})
                continue
            symbol = str(df.get("symbol", pd.Series([csv_path.stem])).iloc[0])
            strike, option_type = parse_symbol(symbol)
            ts_col = "timestamp_ist" if "timestamp_ist" in df.columns else "timestamp"
            frame = pd.DataFrame(
                {
                    "timestamp_ist": normalize_ts(df[ts_col]),
                    "open": pd.to_numeric(df["open"], errors="coerce"),
                    "high": pd.to_numeric(df["high"], errors="coerce"),
                    "low": pd.to_numeric(df["low"], errors="coerce"),
                    "close": pd.to_numeric(df["close"], errors="coerce"),
                    "volume": pd.to_numeric(df.get("volume", 0), errors="coerce").fillna(0).astype("int64"),
                    "contract_symbol": symbol,
                    "strike": strike,
                    "option_type": option_type,
                    "source_file": csv_path.name,
                }
            )
            frame["trade_date"] = frame["timestamp_ist"].dt.date.astype(str)
            frame["oi"] = 0
            frame["source"] = "fyers_daily_download"
            frame["ingested_at"] = pd.Timestamp.now(tz="Asia/Kolkata")
            frame["quality_flags"] = ""
            frame["expiry_date"] = pd.NaT
            frames.append(frame)
        except Exception as exc:
            failures.append({"file": str(csv_path), "error": str(exc)})
    if not frames:
        return pd.DataFrame(), failures
    combined = pd.concat(frames, ignore_index=True)
    return combined, failures


def infer_expiry_dates(df: pd.DataFrame, existing_options_dir: Path) -> pd.DataFrame:
    out = df.copy()
    lookup = None
    existing_files = list(existing_options_dir.glob("trade_date=*/option_type=*/*.parquet"))
    if existing_files:
        query = f"""
            SELECT DISTINCT contract_symbol, CAST(expiry_date AS DATE) AS expiry_date
            FROM read_parquet('{str((existing_options_dir / '**' / '*.parquet').resolve()).replace("'", "''")}', hive_partitioning = true)
            WHERE contract_symbol IS NOT NULL AND contract_symbol <> ''
        """
        lookup = duckdb.connect(":memory:").execute(query).fetchdf()
        if not lookup.empty:
            lookup["contract_symbol"] = lookup["contract_symbol"].astype(str)
            lookup["expiry_date"] = pd.to_datetime(lookup["expiry_date"], errors="coerce").dt.date

    if lookup is not None and not lookup.empty:
        merged = out.merge(lookup, on="contract_symbol", how="left", suffixes=("", "_known"))
        out["expiry_date"] = merged["expiry_date_known"]
    if out["expiry_date"].isna().any():
        missing = out[out["expiry_date"].isna()]["contract_symbol"].drop_duplicates().tolist()
        raise ValueError(f"Could not infer expiry_date for symbols: {missing[:10]}")
    return out


def validate_frame(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    out = df.copy()
    before = len(out)
    out = out.dropna(subset=["timestamp_ist", "expiry_date", "option_type", "strike", "open", "high", "low", "close"])
    out = out[out["option_type"].isin(["CE", "PE"])]
    out = out[(out["open"] > 0) & (out["high"] > 0) & (out["low"] > 0) & (out["close"] > 0)]
    out = out[(out["high"] >= out["low"]) & (out["high"] >= out["open"]) & (out["high"] >= out["close"]) & (out["low"] <= out["open"]) & (out["low"] <= out["close"])]
    out["strike"] = out["strike"].astype("int64")
    out["expiry_date"] = pd.to_datetime(out["expiry_date"], errors="coerce").dt.date
    out = out.drop_duplicates(subset=["timestamp_ist", "expiry_date", "option_type", "strike"], keep="last")
    out = out.sort_values(["timestamp_ist", "expiry_date", "option_type", "strike"]).reset_index(drop=True)
    report = {
        "source_rows": before,
        "curated_rows": len(out),
        "dropped_rows": before - len(out),
    }
    return out, report


def write_curated_day(df: pd.DataFrame, cache_root: Path, trade_date: str, reset_date: bool) -> dict:
    options_root = cache_root / "options_full" / f"trade_date={trade_date}"
    if reset_date and options_root.exists():
        shutil.rmtree(options_root)
    files = {}
    row_counts = {}
    for option_type in ["CE", "PE"]:
        part = df[df["option_type"] == option_type].copy()
        if part.empty:
            continue
        out_dir = options_root / f"option_type={option_type}"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "data.parquet"
        part.to_parquet(out_path, index=False, compression="zstd")
        files[option_type] = out_path
        row_counts[option_type] = len(part)
    return {"files": files, "row_counts": row_counts}


def refresh_manifest(cache_root: Path) -> dict:
    options_glob = str((cache_root / "options_full" / "**" / "*.parquet").resolve()).replace("'", "''")
    spot_file = cache_root / "spot" / "nifty_spot_1min.parquet"
    conn = duckdb.connect(":memory:")
    stats = conn.execute(
        f"""
        SELECT
          count(*) AS option_rows,
          count(DISTINCT trade_date) AS trade_dates,
          count(DISTINCT expiry_date) AS option_expiries,
          count(DISTINCT strike) AS distinct_strikes,
          min(timestamp_ist) AS option_min,
          max(timestamp_ist) AS option_max
        FROM read_parquet('{options_glob}', hive_partitioning = true)
        """
    ).fetchdf().iloc[0].to_dict()
    trade_info: dict[str, dict] = {}
    for trade_dir in sorted((cache_root / "options_full").glob("trade_date=*")):
        trade_date = trade_dir.name.split("=", 1)[1]
        date_info = {"status": "complete", "full_files": 0, "rows_full": 0, "warnings": 0, "sha256": {}}
        for option_dir in sorted(trade_dir.glob("option_type=*")):
            option_type = option_dir.name.split("=", 1)[1]
            out_path = option_dir / "data.parquet"
            if not out_path.exists():
                continue
            date_info["full_files"] += 1
            row_count = len(pd.read_parquet(out_path, columns=["timestamp_ist"]))
            date_info["rows_full"] += row_count
            date_info["sha256"][f"options_full_{option_type.lower()}"] = file_sha256(out_path)
        if date_info["full_files"]:
            trade_info[trade_date] = date_info

    manifest = {
        "dataset_version": "v1",
        "updated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec="seconds"),
        "source": {
            "options_dir": str((cache_root / "options_full").resolve()),
            "spot_file": str(spot_file.resolve()) if spot_file.exists() else "",
        },
        "stats": {
            "option_rows": int(stats["option_rows"]),
            "option_files": sum(item["full_files"] for item in trade_info.values()),
            "option_min": pd.Timestamp(stats["option_min"]).isoformat() if pd.notna(stats["option_min"]) else None,
            "option_max": pd.Timestamp(stats["option_max"]).isoformat() if pd.notna(stats["option_max"]) else None,
            "option_expiries": int(stats["option_expiries"]),
            "distinct_strikes": int(stats["distinct_strikes"]),
        },
        "trade_dates": trade_info,
    }
    if spot_file.exists():
        spot = pd.read_parquet(spot_file)
        manifest["stats"].update(
            {
                "spot_rows": int(len(spot)),
                "spot_min": pd.to_datetime(spot["timestamp_ist"]).min().isoformat() if len(spot) else None,
                "spot_max": pd.to_datetime(spot["timestamp_ist"]).max().isoformat() if len(spot) else None,
            }
        )
    catalog_dir = cache_root / "catalog"
    catalog_dir.mkdir(parents=True, exist_ok=True)
    path = catalog_dir / "cache_manifest.json"
    path.write_text(json.dumps(manifest, indent=2))
    return manifest


def write_quality_report(cache_root: Path, trade_date: str, payload: dict) -> Path:
    quality_dir = cache_root / "quality_reports"
    quality_dir.mkdir(parents=True, exist_ok=True)
    path = quality_dir / f"daily_process_{trade_date}.json"
    path.write_text(json.dumps(payload, indent=2))
    return path


def main() -> None:
    args = parse_args()
    raw_day_dir = Path(args.raw_root) / args.trade_date
    if not raw_day_dir.exists():
        raise SystemExit(f"Missing raw trade-date dir: {raw_day_dir}")
    cache_root = Path(args.cache_root)
    cache_root.mkdir(parents=True, exist_ok=True)

    frame, failures = load_raw_day(raw_day_dir)
    if frame.empty:
        raise SystemExit(f"No usable raw CSV files found in {raw_day_dir}")
    frame = infer_expiry_dates(frame, cache_root / "options_full")
    curated, validation = validate_frame(frame)
    if curated.empty:
        raise SystemExit("All rows were rejected during daily processing.")

    write_result = write_curated_day(curated, cache_root, args.trade_date, args.reset_date)
    manifest = refresh_manifest(cache_root)
    quality = {
        "trade_date": args.trade_date,
        "created_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec="seconds"),
        "raw_dir": str(raw_day_dir.resolve()),
        "validation": validation,
        "failures": failures,
        "option_types_written": sorted(write_result["row_counts"].keys()),
        "row_counts": write_result["row_counts"],
    }
    report_path = write_quality_report(cache_root, args.trade_date, quality)
    print(
        json.dumps(
            {
                "trade_date": args.trade_date,
                "curated_rows": validation["curated_rows"],
                "dropped_rows": validation["dropped_rows"],
                "manifest_trade_dates": len(manifest.get("trade_dates", {})),
                "quality_report": str(report_path),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
