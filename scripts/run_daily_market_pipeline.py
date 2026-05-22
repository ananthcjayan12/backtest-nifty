#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run full daily market-data pipeline.")
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--strike-range", type=int, default=12)
    parser.add_argument("--request-delay-seconds", type=float, default=0.2)
    parser.add_argument("--max-symbols", type=int, default=0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--skip-r2", action="store_true")
    parser.add_argument("--r2-dry-run", action="store_true")
    return parser.parse_args()


def run_step(title: str, command: list[str]) -> dict:
    proc = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True)
    result = {
        "title": title,
        "command": command,
        "returncode": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }
    if proc.returncode != 0:
        raise RuntimeError(json.dumps(result, indent=2))
    return result


def main() -> None:
    args = parse_args()
    steps = []
    symbol_file = ROOT / "data" / "market_landing" / "symbol_discovery" / f"nifty_symbols_{args.trade_date}.json"

    steps.append(
        run_step(
            "discover_symbols",
            [
                sys.executable,
                str(SCRIPTS / "fyers_symbol_discovery.py"),
                "--trade-date",
                args.trade_date,
                "--strike-range",
                str(args.strike_range),
                "--output",
                str(symbol_file),
            ],
        )
    )

    download_cmd = [
        sys.executable,
        str(SCRIPTS / "download_daily_fyers_options.py"),
        "--trade-date",
        args.trade_date,
        "--symbols-file",
        str(symbol_file),
        "--request-delay-seconds",
        str(args.request_delay_seconds),
    ]
    if args.max_symbols > 0:
        download_cmd.extend(["--max-symbols", str(args.max_symbols)])
    if args.resume:
        download_cmd.append("--resume")
    steps.append(run_step("download_daily_options", download_cmd))

    steps.append(
        run_step(
            "process_daily_market_data",
            [
                sys.executable,
                str(SCRIPTS / "process_daily_market_data.py"),
                "--trade-date",
                args.trade_date,
                "--reset-date",
            ],
        )
    )

    steps.append(
        run_step(
            "refresh_duckdb",
            [
                sys.executable,
                str(SCRIPTS / "duckdb_market_data.py"),
                "init",
                "--database",
                os.environ.get("DUCKDB_DATABASE", str(ROOT / "data" / "market_cache" / "catalog" / "market_data.duckdb")),
                "--spot-file",
                os.environ.get("DUCKDB_SPOT_FILE", str(ROOT / "data" / "market_cache" / "spot" / "nifty_spot_1min.parquet")),
                "--options-dir",
                os.environ.get("DUCKDB_OPTIONS_DIR", str(ROOT / "data" / "market_cache" / "options_full")),
                "--mode",
                os.environ.get("DUCKDB_IMPORT_MODE", "views"),
            ],
        )
    )

    if not args.skip_r2 and os.environ.get("R2_BUCKET"):
        r2_cmd = [sys.executable, str(SCRIPTS / "r2_market_sync.py"), "sync", "--date-from", args.trade_date, "--date-to", args.trade_date]
        if args.r2_dry_run:
            r2_cmd.append("--dry-run")
        steps.append(run_step("r2_sync", r2_cmd))

    print(json.dumps({"trade_date": args.trade_date, "steps": steps}, indent=2))


if __name__ == "__main__":
    main()
