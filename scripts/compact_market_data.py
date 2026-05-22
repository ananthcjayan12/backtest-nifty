#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
from hashlib import sha256
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_OPTIONS_DIR = ROOT / "data" / "processed" / "nifty_options_parquet"
DEFAULT_SOURCE_SPOT_FILE = ROOT / "data" / "processed" / "nifty_spot_1min.parquet"
DEFAULT_CACHE_ROOT = ROOT / "data" / "market_cache"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compact historical market data into trade_date-partitioned Parquet.")
    parser.add_argument("--source-options-dir", default=str(DEFAULT_SOURCE_OPTIONS_DIR))
    parser.add_argument("--source-spot-file", default=str(DEFAULT_SOURCE_SPOT_FILE))
    parser.add_argument("--cache-root", default=str(DEFAULT_CACHE_ROOT))
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--batch-size", type=int, default=200_000)
    return parser.parse_args()


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def normalize_ts(series: pd.Series) -> pd.Series:
    ts = pd.to_datetime(series, errors="coerce")
    if getattr(ts.dt, "tz", None) is None:
        return ts.dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
    return ts.dt.tz_convert("Asia/Kolkata")


def normalize_option_batch(df: pd.DataFrame) -> pd.DataFrame:
    lower_cols = {c.lower().strip(): c for c in df.columns}
    option_type_col = lower_cols.get("option_type") or lower_cols.get("opt_type")
    if option_type_col is None:
        raise ValueError("Options parquet needs an option_type column.")
    out = pd.DataFrame(
        {
            "timestamp_ist": normalize_ts(df[lower_cols["timestamp_ist"]]),
            "expiry_date": pd.to_datetime(df[lower_cols["expiry_date"]], errors="coerce").dt.date,
            "option_type": df[option_type_col].astype(str).str.upper(),
            "strike": pd.to_numeric(df[lower_cols["strike"]], errors="coerce").astype("Int64"),
            "open": pd.to_numeric(df[lower_cols["open"]], errors="coerce"),
            "high": pd.to_numeric(df[lower_cols["high"]], errors="coerce"),
            "low": pd.to_numeric(df[lower_cols["low"]], errors="coerce"),
            "close": pd.to_numeric(df[lower_cols["close"]], errors="coerce"),
            "volume": pd.to_numeric(df[lower_cols["volume"]], errors="coerce").fillna(0).astype("int64") if "volume" in lower_cols else 0,
            "oi": pd.to_numeric(df[lower_cols["oi"]], errors="coerce").fillna(0).astype("int64") if "oi" in lower_cols else 0,
            "contract_symbol": df[lower_cols["contract_symbol"]].astype(str) if "contract_symbol" in lower_cols else "",
        }
    )
    out["trade_date"] = out["timestamp_ist"].dt.date.astype(str)
    out["source"] = "parquet_compaction"
    out["ingested_at"] = pd.Timestamp.now(tz="Asia/Kolkata")
    out["quality_flags"] = ""
    out = out.dropna(subset=["timestamp_ist", "expiry_date", "option_type", "strike", "open", "high", "low", "close"])
    out["strike"] = out["strike"].astype("int64")
    out = out[out["option_type"].isin(["CE", "PE"])]
    out = out[(out["open"] > 0) & (out["high"] > 0) & (out["low"] > 0) & (out["close"] > 0)]
    out = out[(out["high"] >= out["low"]) & (out["high"] >= out["open"]) & (out["high"] >= out["close"]) & (out["low"] <= out["open"]) & (out["low"] <= out["close"])]
    return out


def normalize_spot_frame(df: pd.DataFrame) -> pd.DataFrame:
    lower_cols = {c.lower().strip(): c for c in df.columns}
    ts_col = lower_cols.get("timestamp_ist") or lower_cols.get("timestamp") or lower_cols.get("date")
    if not ts_col:
        raise ValueError("Spot parquet needs a timestamp column.")
    out = pd.DataFrame(
        {
            "timestamp_ist": normalize_ts(df[ts_col]),
            "open": pd.to_numeric(df[lower_cols["open"]], errors="coerce"),
            "high": pd.to_numeric(df[lower_cols["high"]], errors="coerce"),
            "low": pd.to_numeric(df[lower_cols["low"]], errors="coerce"),
            "close": pd.to_numeric(df[lower_cols["close"]], errors="coerce"),
            "volume": pd.to_numeric(df[lower_cols["volume"]], errors="coerce").fillna(0).astype("int64") if "volume" in lower_cols else 0,
        }
    )
    out = out.dropna(subset=["timestamp_ist", "open", "high", "low", "close"])
    out = out[(out["open"] > 0) & (out["high"] > 0) & (out["low"] > 0) & (out["close"] > 0)]
    out = out[(out["high"] >= out["low"]) & (out["high"] >= out["open"]) & (out["high"] >= out["close"]) & (out["low"] <= out["open"]) & (out["low"] <= out["close"])]
    return out.drop_duplicates(subset=["timestamp_ist"], keep="last").sort_values("timestamp_ist")


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stage_partitioned_options(source_dir: Path, tmp_root: Path, batch_size: int) -> dict:
    dataset = ds.dataset(str(source_dir), format="parquet", partitioning="hive")
    available = set(dataset.schema.names)
    columns = ["timestamp_ist", "expiry_date", "option_type", "strike", "open", "high", "low", "close"]
    columns.extend([col for col in ["volume", "oi", "contract_symbol"] if col in available])
    scanner = dataset.scanner(columns=columns, batch_size=batch_size)

    rows_in = 0
    rows_out = 0
    batches = 0
    for batch in scanner.to_batches():
        batches += 1
        frame = pa.Table.from_batches([batch]).to_pandas()
        rows_in += len(frame)
        normalized = normalize_option_batch(frame)
        rows_out += len(normalized)
        if normalized.empty:
            continue
        table = pa.Table.from_pandas(normalized, preserve_index=False)
        pq.write_to_dataset(table, root_path=str(tmp_root), partition_cols=["trade_date", "option_type"], compression="zstd")
    return {"source_rows": rows_in, "normalized_rows": rows_out, "batches": batches}


def compact_partitioned_options(tmp_root: Path, final_root: Path, quality_report: dict) -> dict:
    trade_dates: dict[str, dict] = {}
    total_rows = 0
    total_files = 0
    min_ts = None
    max_ts = None
    expiries = set()
    strikes = set()

    for trade_dir in sorted(tmp_root.glob("trade_date=*")):
        trade_date = trade_dir.name.split("=", 1)[1]
        date_info = {"status": "complete", "full_files": 0, "rows_full": 0, "warnings": 0, "sha256": {}}
        for option_dir in sorted(trade_dir.glob("option_type=*")):
            option_type = option_dir.name.split("=", 1)[1]
            files = sorted(option_dir.glob("*.parquet"))
            if not files:
                continue
            frame = pd.read_parquet(option_dir)
            if "trade_date" not in frame.columns:
                frame["trade_date"] = trade_date
            if "option_type" not in frame.columns:
                frame["option_type"] = option_type
            before = len(frame)
            frame["timestamp_ist"] = pd.to_datetime(frame["timestamp_ist"], errors="coerce")
            frame["expiry_date"] = pd.to_datetime(frame["expiry_date"], errors="coerce").dt.date
            frame = frame.dropna(subset=["timestamp_ist", "expiry_date", "strike"])
            frame = frame.drop_duplicates(subset=["timestamp_ist", "expiry_date", "option_type", "strike"], keep="last")
            frame = frame.sort_values(["timestamp_ist", "expiry_date", "option_type", "strike"])
            after = len(frame)
            duplicates_removed = before - after
            if duplicates_removed:
                quality_report["duplicate_rows_removed"] += duplicates_removed
            if frame.empty:
                continue

            out_dir = ensure_dir(final_root / trade_dir.name / option_dir.name)
            out_path = out_dir / "data.parquet"
            frame.to_parquet(out_path, index=False, compression="zstd")

            total_files += 1
            total_rows += len(frame)
            date_info["full_files"] += 1
            date_info["rows_full"] += len(frame)
            date_info["sha256"][f"options_full_{option_type.lower()}"] = file_sha256(out_path)

            min_candidate = frame["timestamp_ist"].min()
            max_candidate = frame["timestamp_ist"].max()
            min_ts = min_candidate if min_ts is None else min(min_ts, min_candidate)
            max_ts = max_candidate if max_ts is None else max(max_ts, max_candidate)
            expiries.update(frame["expiry_date"].astype(str).unique().tolist())
            strikes.update(frame["strike"].astype(int).unique().tolist())
        if date_info["full_files"]:
            trade_dates[trade_date] = date_info

    return {
        "trade_dates": trade_dates,
        "option_rows": total_rows,
        "option_files": total_files,
        "option_min": min_ts.isoformat() if min_ts is not None else None,
        "option_max": max_ts.isoformat() if max_ts is not None else None,
        "option_expiries": len(expiries),
        "distinct_strikes": len(strikes),
    }


def write_spot(source_spot_file: Path, spot_dir: Path) -> dict:
    frame = pd.read_parquet(source_spot_file)
    normalized = normalize_spot_frame(frame)
    out_path = ensure_dir(spot_dir) / "nifty_spot_1min.parquet"
    normalized.to_parquet(out_path, index=False, compression="zstd")
    return {
        "spot_rows": len(normalized),
        "spot_min": normalized["timestamp_ist"].min().isoformat() if not normalized.empty else None,
        "spot_max": normalized["timestamp_ist"].max().isoformat() if not normalized.empty else None,
        "spot_sha256": file_sha256(out_path),
    }


def write_manifest(catalog_dir: Path, payload: dict) -> Path:
    path = ensure_dir(catalog_dir) / "cache_manifest.json"
    path.write_text(json.dumps(payload, indent=2, sort_keys=True))
    return path


def write_quality_report(quality_dir: Path, payload: dict) -> Path:
    path = ensure_dir(quality_dir) / "compaction_report.json"
    path.write_text(json.dumps(payload, indent=2, sort_keys=True))
    return path


def main() -> None:
    args = parse_args()
    source_options_dir = Path(args.source_options_dir)
    source_spot_file = Path(args.source_spot_file)
    cache_root = Path(args.cache_root)
    options_root = cache_root / "options_full"
    spot_root = cache_root / "spot"
    catalog_root = cache_root / "catalog"
    quality_root = cache_root / "quality_reports"
    tmp_root = cache_root / ".tmp_compaction"

    if not source_options_dir.exists():
        raise SystemExit(f"Missing source options dir: {source_options_dir}")
    if not source_spot_file.exists():
        raise SystemExit(f"Missing source spot file: {source_spot_file}")

    if args.reset and cache_root.exists():
        shutil.rmtree(cache_root)
    if tmp_root.exists():
        shutil.rmtree(tmp_root)
    if options_root.exists():
        shutil.rmtree(options_root)
    if spot_root.exists():
        shutil.rmtree(spot_root)

    ensure_dir(tmp_root)
    ensure_dir(options_root)
    ensure_dir(spot_root)
    ensure_dir(catalog_root)
    ensure_dir(quality_root)

    quality_report = {
        "created_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec="seconds"),
        "source_options_dir": str(source_options_dir.resolve()),
        "source_spot_file": str(source_spot_file.resolve()),
        "cache_root": str(cache_root.resolve()),
        "duplicate_rows_removed": 0,
    }

    stage_stats = stage_partitioned_options(source_options_dir, tmp_root, args.batch_size)
    options_stats = compact_partitioned_options(tmp_root, options_root, quality_report)
    spot_stats = write_spot(source_spot_file, spot_root)

    manifest = {
        "dataset_version": "v1",
        "updated_at": quality_report["created_at"],
        "source": {
            "options_dir": str(source_options_dir.resolve()),
            "spot_file": str(source_spot_file.resolve()),
        },
        "trade_dates": options_stats["trade_dates"],
        "stats": {
            **stage_stats,
            **options_stats,
            **spot_stats,
        },
    }
    manifest_path = write_manifest(catalog_root, manifest)
    quality_report["manifest_path"] = str(manifest_path.resolve())
    quality_report["stats"] = manifest["stats"]
    quality_path = write_quality_report(quality_root, quality_report)
    shutil.rmtree(tmp_root, ignore_errors=True)

    print(
        json.dumps(
            {
                "ok": True,
                "manifest": str(manifest_path),
                "quality_report": str(quality_path),
                "stats": manifest["stats"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
