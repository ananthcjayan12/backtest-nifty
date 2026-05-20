#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pandas as pd
import pyarrow.dataset as ds

from backtest_intraday_credit_spread import (
    backtest_day,
    load_expiry_segment_frame,
    load_spot_signals,
    parse_args,
    parse_expiry_dirs,
    summarize,
)


def backtest_expiry_days(args) -> list:
    data_dir = Path(args.data_dir)
    dataset = ds.dataset(str(data_dir), format="parquet", partitioning="hive")
    start = dt.date.fromisoformat(args.start_date)
    end = dt.date.fromisoformat(args.end_date)
    signals = load_spot_signals(Path(args.spot_file), start, end)
    trades = []

    for expiry in parse_expiry_dirs(data_dir):
        if expiry < start or expiry > end:
            continue
        day_df = load_expiry_segment_frame(dataset, expiry, expiry, expiry)
        if day_df.empty:
            continue
        day_sig = signals[signals["trade_date"] == expiry]
        if day_sig.empty:
            continue
        trades.extend(backtest_day(day_df, day_sig, args))

    return trades


def main() -> None:
    args = parse_args()
    args.signal_scope = "spot"

    trades = backtest_expiry_days(args)
    out_trades = Path(args.out_trades)
    out_summary = Path(args.out_summary)
    out_trades.parent.mkdir(parents=True, exist_ok=True)
    out_summary.parent.mkdir(parents=True, exist_ok=True)

    pd.DataFrame([t.__dict__ for t in trades]).to_csv(out_trades, index=False)
    summary = summarize(trades)
    summary["params"] = vars(args)
    summary["expiry_days_only"] = True
    out_summary.write_text(json.dumps(summary, indent=2))

    print(json.dumps(summary, indent=2))
    print(f"trades_csv={out_trades}")
    print(f"summary_json={out_summary}")


if __name__ == "__main__":
    main()
