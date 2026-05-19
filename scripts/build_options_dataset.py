#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
from collections import Counter
from pathlib import Path
from typing import Dict, List

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq


FILENAME_PATTERN = re.compile(
    r"^NIFTY_(?P<strike>\d+)_(?P<option_type>CE|PE)_(?P<day>\d{2})_(?P<mon>[A-Z]{3})_(?P<yy>\d{2})\.csv$"
)

INPUT_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume", "oi"]
MONTH_MAP = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Clean NIFTY option CSV files and build partitioned parquet dataset."
    )
    parser.add_argument("--input-dir", default="data/nifty", help="Input root containing raw CSV folders")
    parser.add_argument(
        "--output-dir",
        default="data/processed/nifty_options_parquet",
        help="Output directory for parquet dataset",
    )
    parser.add_argument(
        "--report-file",
        default="data/processed/nifty_options_report.json",
        help="JSON report path for reconciliation",
    )
    parser.add_argument(
        "--reset-output",
        action="store_true",
        help="Delete existing output directory before writing",
    )
    return parser.parse_args()


def parse_expiry_from_filename(name: str) -> dt.date | None:
    match = FILENAME_PATTERN.match(name)
    if not match:
        return None
    day = int(match.group("day"))
    month = MONTH_MAP[match.group("mon")]
    year = 2000 + int(match.group("yy"))
    return dt.date(year, month, day)


def build_dataset(input_dir: Path, output_dir: Path) -> Dict[str, object]:
    stats = Counter()
    min_ts = None
    max_ts = None

    csv_files = sorted(input_dir.glob("*/*.csv"))
    stats["files_total"] = len(csv_files)

    if output_dir.exists():
        stats["output_preexisting"] = 1
    output_dir.mkdir(parents=True, exist_ok=True)

    for csv_path in csv_files:
        folder_expiry_str = csv_path.parent.name
        filename = csv_path.name
        match = FILENAME_PATTERN.match(filename)
        if not match:
            stats["files_bad_filename"] += 1
            continue

        strike = int(match.group("strike"))
        option_type = match.group("option_type")
        expiry_date = parse_expiry_from_filename(filename)
        if expiry_date is None:
            stats["files_bad_filename"] += 1
            continue
        expiry_from_filename = expiry_date.isoformat()
        if expiry_from_filename != folder_expiry_str:
            stats["files_expiry_folder_mismatch"] += 1
            continue

        symbol = f"NIFTY_{strike}_{option_type}_{expiry_from_filename}"
        rows: List[dict] = []
        seen_ts = set()
        rows_in_file = 0

        with csv_path.open("r", newline="") as fp:
            reader = csv.DictReader(fp)
            if reader.fieldnames != INPUT_COLUMNS:
                stats["files_bad_header"] += 1
                continue

            for row in reader:
                rows_in_file += 1
                stats["rows_raw"] += 1
                try:
                    ts = dt.datetime.fromisoformat(row["timestamp"])
                    o = float(row["open"])
                    h = float(row["high"])
                    l = float(row["low"])
                    c = float(row["close"])
                    v = int(float(row["volume"]))
                    oi = int(float(row["oi"]))
                except Exception:
                    stats["rows_dropped_parse_error"] += 1
                    continue

                if h < max(o, l, c) or l > min(o, h, c):
                    stats["rows_dropped_ohlc_invalid"] += 1
                    continue
                if v < 0 or oi < 0:
                    stats["rows_dropped_negative_vol_oi"] += 1
                    continue
                if ts in seen_ts:
                    stats["rows_dropped_duplicate_ts"] += 1
                    continue

                seen_ts.add(ts)
                min_ts = ts if min_ts is None else min(min_ts, ts)
                max_ts = ts if max_ts is None else max(max_ts, ts)
                rows.append(
                    {
                        "timestamp_ist": ts,
                        "open": o,
                        "high": h,
                        "low": l,
                        "close": c,
                        "volume": v,
                        "oi": oi,
                        "underlying": "NIFTY",
                        "strike": strike,
                        "option_type": option_type,
                        "expiry_date": expiry_date,
                        "contract_symbol": symbol,
                        "source_file": str(csv_path),
                    }
                )

        if rows_in_file == 0:
            stats["files_empty"] += 1
            continue
        if not rows:
            stats["files_no_valid_rows"] += 1
            continue

        rows.sort(key=lambda x: x["timestamp_ist"])
        table = pa.Table.from_pylist(rows)
        pq.write_to_dataset(
            table,
            root_path=str(output_dir),
            partition_cols=["expiry_date", "option_type"],
            existing_data_behavior="overwrite_or_ignore",
        )
        stats["files_written"] += 1
        stats["rows_written"] += len(rows)

    dataset = ds.dataset(str(output_dir), format="parquet", partitioning="hive")
    stats["rows_parquet_scan"] = dataset.count_rows()
    stats["partitions_detected"] = len(dataset.files)

    report = dict(stats)
    report["timestamp_min"] = min_ts.isoformat() if min_ts else None
    report["timestamp_max"] = max_ts.isoformat() if max_ts else None
    report["input_dir"] = str(input_dir)
    report["output_dir"] = str(output_dir)
    return report


def main() -> None:
    args = parse_args()
    input_dir = Path(args.input_dir)
    output_dir = Path(args.output_dir)
    report_path = Path(args.report_file)

    if not input_dir.exists():
        raise SystemExit(f"Input path not found: {input_dir}")

    if args.reset_output and output_dir.exists():
        for p in sorted(output_dir.rglob("*"), reverse=True):
            if p.is_file():
                p.unlink()
            else:
                p.rmdir()
        output_dir.rmdir()

    report = build_dataset(input_dir=input_dir, output_dir=output_dir)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2))

    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
