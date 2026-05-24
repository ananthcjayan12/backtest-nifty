#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pandas as pd

SESSION_OPEN = dt.time(9, 15)
MORNING_END = dt.time(11, 0)
MIDDAY_END = dt.time(13, 30)
SESSION_EXIT = dt.time(15, 15)

REQUIRED_OHLC = ("timestamp", "open", "high", "low", "close")


@dataclass(slots=True)
class DayState:
    trade_day: pd.Timestamp
    morning_open: float | None = None
    morning_close: float | None = None
    morning_vix: float | None = None
    yesterday_nifty_close: float | None = None
    yesterday_vix_close: float | None = None
    vix_state: str | None = None
    nifty_state: str | None = None
    afternoon_entry_close: float | None = None


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Point-in-time Nifty/India VIX intraday pattern study. "
            "Aligns 5-minute VIX to a 1-minute Nifty grid without backward leakage."
        )
    )
    p.add_argument("--nifty-file", default="data/processed/nifty_spot_1min.parquet")
    p.add_argument("--vix-file", default="data/Indiavix/INDIA VIX_5minute.csv")
    p.add_argument("--start-date", default=None, help="Optional inclusive YYYY-MM-DD filter.")
    p.add_argument("--end-date", default=None, help="Optional inclusive YYYY-MM-DD filter.")
    p.add_argument("--timezone", default="Asia/Kolkata")
    p.add_argument(
        "--vix-publication-lag-minutes",
        type=int,
        default=1,
        help=(
            "Minutes after the VIX bar timestamp before that print is usable. "
            "Default 1 means the 11:00 VIX print is first visible at 11:01."
        ),
    )
    p.add_argument(
        "--afternoon-trend-threshold",
        type=float,
        default=0.0,
        help="Absolute afternoon return threshold below which the move is labeled No Trend.",
    )
    p.add_argument("--out", default=None, help="Optional CSV path for the summary matrix.")
    p.add_argument("--events-out", default=None, help="Optional CSV path for per-day event labels.")
    return p.parse_args()


def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    renamed = {col: str(col).strip().lower().replace(" ", "_") for col in df.columns}
    df = df.rename(columns=renamed)

    # Accept common timestamp aliases without forcing users to rename raw vendor files.
    if "timestamp" not in df.columns:
        for candidate in ("timestamp_ist", "datetime", "date_time", "date"):
            if candidate in df.columns:
                df = df.rename(columns={candidate: "timestamp"})
                break

    missing = [col for col in REQUIRED_OHLC if col not in df.columns]
    if missing:
        raise ValueError(f"Input is missing required columns: {missing}. Found: {list(df.columns)}")

    return df.loc[:, list(REQUIRED_OHLC)].copy()


def localize_timestamp(series: pd.Series, timezone: str) -> pd.Series:
    ts = pd.to_datetime(series, errors="coerce")
    if ts.dt.tz is None:
        return ts.dt.tz_localize(timezone, nonexistent="shift_forward", ambiguous="NaT")
    return ts.dt.tz_convert(timezone)


def read_ohlc(path: str | Path, timezone: str) -> pd.DataFrame:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)

    suffix = path.suffix.lower()
    if suffix in {".parquet", ".pq"}:
        raw = pd.read_parquet(path)
    elif suffix in {".feather", ".ft"}:
        raw = pd.read_feather(path)
    else:
        raw = pd.read_csv(path)

    df = normalize_columns(raw)
    df["timestamp"] = localize_timestamp(df["timestamp"], timezone)
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=list(REQUIRED_OHLC)).sort_values("timestamp")
    df = df.drop_duplicates(subset=["timestamp"], keep="last")
    df["trade_day"] = df["timestamp"].dt.normalize()
    return df.reset_index(drop=True)


def parse_day(value: str | None, timezone: str) -> pd.Timestamp | None:
    return pd.Timestamp(value, tz=timezone).normalize() if value else None


def filter_dates(df: pd.DataFrame, start: pd.Timestamp | None, end: pd.Timestamp | None) -> pd.DataFrame:
    out = df
    if start is not None:
        out = out[out["trade_day"] >= start]
    if end is not None:
        out = out[out["trade_day"] <= end]
    return out.copy()


def strict_minute_grid(trade_days: Iterable[pd.Timestamp], timezone: str) -> pd.DatetimeIndex:
    pieces: list[pd.DatetimeIndex] = []
    for day in sorted(set(trade_days)):
        date_value = pd.Timestamp(day).date()
        start = pd.Timestamp.combine(date_value, SESSION_OPEN).tz_localize(timezone)
        end = pd.Timestamp.combine(date_value, SESSION_EXIT).tz_localize(timezone)
        pieces.append(pd.date_range(start, end, freq="1min"))
    if not pieces:
        return pd.DatetimeIndex([], tz=timezone)
    return pieces[0].append(pieces[1:])


def previous_trading_day_close(df: pd.DataFrame, value_name: str) -> pd.DataFrame:
    daily_last = df.sort_values("timestamp").groupby("trade_day", as_index=False).tail(1)
    daily_last = daily_last.sort_values("trade_day").loc[:, ["trade_day", "close"]]
    daily_last[value_name] = daily_last["close"].shift(1)
    return daily_last.loc[:, ["trade_day", value_name]]


def align_to_point_in_time_grid(
    nifty: pd.DataFrame,
    vix: pd.DataFrame,
    timezone: str,
    vix_publication_lag_minutes: int,
    nifty_history: pd.DataFrame | None = None,
    vix_history: pd.DataFrame | None = None,
) -> pd.DataFrame:
    grid = strict_minute_grid(nifty["trade_day"].unique(), timezone)
    if grid.empty:
        return pd.DataFrame()

    nifty_1m = nifty.set_index("timestamp").loc[:, ["open", "high", "low", "close"]]
    nifty_1m = nifty_1m.rename(columns={col: f"nifty_{col}" for col in nifty_1m.columns})

    # Nifty is already the target 1-minute instrument. We reindex to the strict session grid
    # but do NOT forward-fill prices; missing spot minutes remain missing and cannot create
    # synthetic 09:15/11:00/13:30/15:15 boundary prices.
    aligned = nifty_1m.reindex(grid)

    vix_publish = vix.copy()
    vix_publish["vix_print_timestamp"] = vix_publish["timestamp"]
    vix_publish["timestamp"] = vix_publish["timestamp"] + pd.Timedelta(minutes=vix_publication_lag_minutes)
    vix_publish = vix_publish.sort_values("timestamp").drop_duplicates(subset=["timestamp"], keep="last")
    vix_publish = vix_publish.set_index("timestamp").loc[:, ["open", "high", "low", "close", "vix_print_timestamp"]]
    vix_publish = vix_publish.rename(columns={col: f"vix_{col}" for col in ("open", "high", "low", "close")})

    # This is the core multi-frequency anti-leakage rule: VIX bars are shifted to the first
    # minute where the print is knowable, then forward-filled. Therefore a 5-minute print can
    # only travel forward in time. It is mathematically impossible for the 11:00 VIX print to
    # appear at 10:56-11:00 because its index has already been moved to 11:01 by default.
    aligned = aligned.join(vix_publish.reindex(grid, method="ffill"), how="left")

    aligned["timestamp"] = aligned.index
    aligned["trade_day"] = aligned["timestamp"].dt.normalize()
    aligned["trade_time"] = aligned["timestamp"].dt.time

    if aligned["vix_print_timestamp"].notna().any():
        max_allowed_print_ts = aligned["timestamp"] - pd.Timedelta(minutes=vix_publication_lag_minutes)
        leaked = aligned["vix_print_timestamp"].notna() & (aligned["vix_print_timestamp"] > max_allowed_print_ts)
        if leaked.any():
            sample = aligned.loc[leaked, ["timestamp", "vix_print_timestamp"]].head(3)
            raise AssertionError(f"VIX alignment leaked future prints backward:\n{sample}")

    nifty_yclose = previous_trading_day_close(nifty_history if nifty_history is not None else nifty, "nifty_yesterday_close")
    vix_yclose = previous_trading_day_close(vix_history if vix_history is not None else vix, "vix_yesterday_close")
    aligned = aligned.merge(nifty_yclose, on="trade_day", how="left")
    aligned = aligned.merge(vix_yclose, on="trade_day", how="left")
    return aligned.sort_values("timestamp").reset_index(drop=True)


def vix_state(current_vix: float, yesterday_close: float) -> str:
    if current_vix > 1.05 * yesterday_close:
        return "Spiking"
    if current_vix < 0.95 * yesterday_close:
        return "Crushing"
    return "Flat"


def nifty_state(morning_open: float, morning_close: float) -> str:
    drift = morning_close / morning_open - 1.0
    if drift > 0.005:
        return "Up"
    if drift < -0.005:
        return "Down"
    return "Sideways"


def classify_outcome(morning_direction: str, afternoon_return: float, threshold: float) -> str:
    if morning_direction == "Sideways" or abs(afternoon_return) <= threshold:
        return "No Trend"
    if morning_direction == "Up":
        return "Continuation" if afternoon_return > 0 else "Reversal"
    if morning_direction == "Down":
        return "Continuation" if afternoon_return < 0 else "Reversal"
    return "No Trend"


def build_events(aligned: pd.DataFrame, afternoon_trend_threshold: float) -> tuple[pd.DataFrame, dict[str, int]]:
    events: list[dict] = []
    skipped: dict[str, int] = {}
    state: DayState | None = None

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    # The loop is deliberately chronological. We only set the morning regime when the 11:00
    # row is reached, and only label the afternoon outcome when the 15:15 row is reached.
    # No calculation below needs or touches a row beyond the current timestamp.
    for row in aligned.itertuples(index=False):
        trade_day = row.trade_day
        trade_time = row.trade_time

        if state is None or state.trade_day != trade_day:
            state = DayState(trade_day=trade_day)

        if trade_time == SESSION_OPEN:
            if pd.notna(row.nifty_open):
                state.morning_open = float(row.nifty_open)

        elif trade_time == MORNING_END:
            if pd.isna(row.nifty_close):
                skip("missing_1100_nifty_close")
                continue
            if state.morning_open is None:
                skip("missing_0915_nifty_open")
                continue
            if pd.isna(row.vix_close) or pd.isna(row.vix_yesterday_close):
                skip("missing_vix_state_input")
                continue

            state.morning_close = float(row.nifty_close)
            state.morning_vix = float(row.vix_close)
            state.yesterday_nifty_close = (
                float(row.nifty_yesterday_close) if pd.notna(row.nifty_yesterday_close) else None
            )
            state.yesterday_vix_close = float(row.vix_yesterday_close)
            state.vix_state = vix_state(state.morning_vix, state.yesterday_vix_close)
            state.nifty_state = nifty_state(state.morning_open, state.morning_close)

        elif trade_time == MIDDAY_END:
            if pd.notna(row.nifty_close):
                state.afternoon_entry_close = float(row.nifty_close)

        elif trade_time == SESSION_EXIT:
            if state.vix_state is None or state.nifty_state is None:
                skip("missing_morning_regime")
                continue
            if state.afternoon_entry_close is None:
                skip("missing_1330_nifty_close")
                continue
            if pd.isna(row.nifty_close):
                skip("missing_1515_nifty_close")
                continue

            afternoon_exit_close = float(row.nifty_close)
            afternoon_points = afternoon_exit_close - state.afternoon_entry_close
            afternoon_abs_points = abs(afternoon_points)
            afternoon_return = afternoon_exit_close / state.afternoon_entry_close - 1.0
            outcome = classify_outcome(state.nifty_state, afternoon_return, afternoon_trend_threshold)

            events.append(
                {
                    "trade_date": state.trade_day.date(),
                    "morning_vix_state": state.vix_state,
                    "morning_nifty_state": state.nifty_state,
                    "morning_nifty_open_0915": state.morning_open,
                    "morning_nifty_close_1100": state.morning_close,
                    "morning_vix_asof_1100": state.morning_vix,
                    "nifty_yesterday_close": state.yesterday_nifty_close,
                    "vix_yesterday_close": state.yesterday_vix_close,
                    "afternoon_nifty_close_1330": state.afternoon_entry_close,
                    "afternoon_nifty_close_1515": afternoon_exit_close,
                    "afternoon_points": afternoon_points,
                    "afternoon_abs_points": afternoon_abs_points,
                    "afternoon_return": afternoon_return,
                    "afternoon_outcome": outcome,
                    "is_continuation": outcome == "Continuation",
                    "is_reversal": outcome == "Reversal",
                }
            )

    return pd.DataFrame(events), skipped


def build_summary(events: pd.DataFrame) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame(
            columns=[
                "Morning VIX State",
                "Morning Nifty State",
                "Total Count",
                "Average Afternoon Return (%)",
                "Afternoon Continuation Rate (%)",
                "Afternoon Reversal Rate (%)",
            ]
        )

    summary = (
        events.groupby(["morning_vix_state", "morning_nifty_state"], observed=True)
        .agg(
            total_count=("trade_date", "size"),
            avg_afternoon_return=("afternoon_return", "mean"),
            continuation_rate=("is_continuation", "mean"),
            reversal_rate=("is_reversal", "mean"),
        )
        .reset_index()
    )
    summary["avg_afternoon_return"] *= 100.0
    summary["continuation_rate"] *= 100.0
    summary["reversal_rate"] *= 100.0

    summary = summary.rename(
        columns={
            "morning_vix_state": "Morning VIX State",
            "morning_nifty_state": "Morning Nifty State",
            "total_count": "Total Count",
            "avg_afternoon_return": "Average Afternoon Return (%)",
            "continuation_rate": "Afternoon Continuation Rate (%)",
            "reversal_rate": "Afternoon Reversal Rate (%)",
        }
    )
    return summary.sort_values(["Morning VIX State", "Morning Nifty State"]).reset_index(drop=True)


def print_summary(summary: pd.DataFrame, skipped: dict[str, int]) -> None:
    display = summary.copy()
    for col in (
        "Average Afternoon Return (%)",
        "Afternoon Continuation Rate (%)",
        "Afternoon Reversal Rate (%)",
    ):
        if col in display.columns:
            display[col] = display[col].map(lambda x: f"{x:.3f}" if pd.notna(x) else "")

    print("\nNifty / India VIX Intraday Pattern Summary")
    print(display.to_string(index=False))
    if skipped:
        print("\nSkipped day-boundary checks:", file=sys.stderr)
        for reason, count in sorted(skipped.items()):
            print(f"  {reason}: {count}", file=sys.stderr)


def main() -> None:
    args = parse_args()
    start = parse_day(args.start_date, args.timezone)
    end = parse_day(args.end_date, args.timezone)

    nifty_history = read_ohlc(args.nifty_file, args.timezone)
    vix_history = read_ohlc(args.vix_file, args.timezone)
    nifty = filter_dates(nifty_history, start, end)
    vix = vix_history

    aligned = align_to_point_in_time_grid(
        nifty=nifty,
        vix=vix,
        timezone=args.timezone,
        vix_publication_lag_minutes=args.vix_publication_lag_minutes,
        nifty_history=nifty_history,
        vix_history=vix_history,
    )
    events, skipped = build_events(aligned, args.afternoon_trend_threshold)
    summary = build_summary(events)

    print_summary(summary, skipped)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        summary.to_csv(out_path, index=False)
        print(f"\nWrote summary CSV: {out_path}")

    if args.events_out:
        events_path = Path(args.events_out)
        events_path.parent.mkdir(parents=True, exist_ok=True)
        events.to_csv(events_path, index=False)
        print(f"Wrote per-day events CSV: {events_path}")


if __name__ == "__main__":
    main()
