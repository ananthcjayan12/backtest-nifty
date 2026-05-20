#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Clean NIFTY spot 1-minute CSV into parquet.")
    parser.add_argument("--input-file", default="data/nifty/NIFTY 50_minute.csv")
    parser.add_argument("--output-file", default="data/processed/nifty_spot_1min.parquet")
    parser.add_argument("--report-file", default="data/processed/nifty_spot_report.json")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    input_file = Path(args.input_file)
    output_file = Path(args.output_file)
    report_file = Path(args.report_file)

    if not input_file.exists():
        raise SystemExit(f"Input file not found: {input_file}")

    df = pd.read_csv(input_file)
    cols = {c.lower().strip(): c for c in df.columns}
    required = ["date", "open", "high", "low", "close", "volume"]
    missing = [c for c in required if c not in cols]
    if missing:
        raise SystemExit(f"Spot CSV missing columns: {', '.join(missing)}")

    out = pd.DataFrame(
        {
            "timestamp_ist": pd.to_datetime(df[cols["date"]], errors="coerce"),
            "open": pd.to_numeric(df[cols["open"]], errors="coerce"),
            "high": pd.to_numeric(df[cols["high"]], errors="coerce"),
            "low": pd.to_numeric(df[cols["low"]], errors="coerce"),
            "close": pd.to_numeric(df[cols["close"]], errors="coerce"),
            "volume": pd.to_numeric(df[cols["volume"]], errors="coerce").fillna(0).astype("int64"),
        }
    )

    raw_rows = len(out)
    out = out.dropna(subset=["timestamp_ist", "open", "high", "low", "close"])
    out = out.drop_duplicates(subset=["timestamp_ist"], keep="last")
    valid_ohlc = (out["high"] >= out[["open", "low", "close"]].max(axis=1)) & (
        out["low"] <= out[["open", "high", "close"]].min(axis=1)
    )
    out = out[valid_ohlc & (out["volume"] >= 0)].sort_values("timestamp_ist")

    output_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(output_file, index=False, compression="zstd")

    report = {
        "input_file": str(input_file),
        "output_file": str(output_file),
        "raw_rows": int(raw_rows),
        "written_rows": int(len(out)),
        "dropped_rows": int(raw_rows - len(out)),
        "timestamp_min": out["timestamp_ist"].min().isoformat() if not out.empty else None,
        "timestamp_max": out["timestamp_ist"].max().isoformat() if not out.empty else None,
        "has_positive_volume": bool(out["volume"].gt(0).any()),
    }
    report_file.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
