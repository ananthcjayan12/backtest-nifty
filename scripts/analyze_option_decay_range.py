#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from analyze_intraday_nifty_vix_patterns import (
    MORNING_END,
    SESSION_EXIT,
    align_to_point_in_time_grid,
    filter_dates,
    read_ohlc,
)

DEFAULT_EVENTS = "data/research/intraday_nifty_vix_events.csv"
DEFAULT_NIFTY = "data/processed/nifty_spot_1min.parquet"
DEFAULT_VIX = "data/Indiavix/INDIA VIX_5minute.csv"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Option Decay Range Analysis for Flat VIX + Sideways Nifty mornings. "
            "Computes post-11:00 realized spot excursions and VIX spikes."
        )
    )
    p.add_argument("--events-file", default=DEFAULT_EVENTS)
    p.add_argument("--nifty-file", default=DEFAULT_NIFTY)
    p.add_argument("--vix-file", default=DEFAULT_VIX)
    p.add_argument("--timezone", default="Asia/Kolkata")
    p.add_argument(
        "--vix-publication-lag-minutes",
        type=int,
        default=1,
        help="Must match the regime-generation script. Default: 11:00 VIX print first usable at 11:01.",
    )
    p.add_argument("--morning-vix-state", default="Flat")
    p.add_argument("--morning-nifty-state", default="Sideways")
    p.add_argument(
        "--include-anchor-bar-range",
        action="store_true",
        help=(
            "Include the 11:00 bar's High/Low in the excursion window. "
            "Default excludes it, because a strangle sold at the 11:00 close cannot know "
            "the already-formed 11:00 bar range."
        ),
    )
    p.add_argument("--out", default=None, help="Optional CSV path for percentile tables.")
    p.add_argument("--detail-out", default=None, help="Optional CSV path for per-day range metrics.")
    return p.parse_args()


def load_cohort_events(path: str | Path, timezone: str, vix_state: str, nifty_state: str) -> pd.DataFrame:
    events = pd.read_csv(path)
    required = {"trade_date", "morning_vix_state", "morning_nifty_state"}
    missing = required - set(events.columns)
    if missing:
        raise ValueError(f"Events file is missing required columns: {sorted(missing)}")

    cohort = events[
        (events["morning_vix_state"] == vix_state)
        & (events["morning_nifty_state"] == nifty_state)
    ].copy()
    if cohort.empty:
        raise ValueError(f"No rows found for morning_vix_state={vix_state!r}, morning_nifty_state={nifty_state!r}")

    cohort["trade_day"] = pd.to_datetime(cohort["trade_date"], errors="coerce").dt.tz_localize(timezone).dt.normalize()
    cohort = cohort.dropna(subset=["trade_day"]).drop_duplicates(subset=["trade_day"])
    return cohort.sort_values("trade_day").reset_index(drop=True)


def build_afternoon_ranges(
    aligned: pd.DataFrame,
    cohort_days: pd.Series,
    include_anchor_bar_range: bool,
) -> pd.DataFrame:
    cohort_day_index = pd.Index(cohort_days.unique())
    start_time = MORNING_END if include_anchor_bar_range else dt.time(11, 1)

    window = aligned[
        aligned["trade_day"].isin(cohort_day_index)
        & (aligned["trade_time"] >= start_time)
        & (aligned["trade_time"] <= SESSION_EXIT)
    ].copy()

    anchors = aligned[
        aligned["trade_day"].isin(cohort_day_index)
        & (aligned["trade_time"] == MORNING_END)
    ].loc[:, ["trade_day", "nifty_close", "vix_close"]]
    anchors = anchors.rename(columns={"nifty_close": "p_anchor", "vix_close": "vix_anchor_1100"})

    exits = aligned[
        aligned["trade_day"].isin(cohort_day_index)
        & (aligned["trade_time"] == SESSION_EXIT)
    ].loc[:, ["trade_day", "nifty_close"]]
    exits = exits.rename(columns={"nifty_close": "nifty_close_1515"})

    # Vectorized realized-path statistics. This is retrospective measurement after the
    # 11:00 decision point; the cohort labels are already fixed from morning-only data.
    ranges = (
        window.groupby("trade_day", observed=True)
        .agg(
            max_high=("nifty_high", "max"),
            min_low=("nifty_low", "min"),
            max_vix=("vix_close", "max"),
        )
        .reset_index()
    )

    metrics = ranges.merge(anchors, on="trade_day", how="inner").merge(exits, on="trade_day", how="inner")
    metrics = metrics.dropna(
        subset=["p_anchor", "max_high", "min_low", "nifty_close_1515", "vix_anchor_1100", "max_vix"]
    ).copy()

    metrics["max_upside_pct"] = ((metrics["max_high"] / metrics["p_anchor"]) - 1.0) * 100.0
    metrics["max_downside_pct"] = (1.0 - (metrics["min_low"] / metrics["p_anchor"])) * 100.0
    metrics["eod_drift_pct"] = (np.abs(metrics["nifty_close_1515"] - metrics["p_anchor"]) / metrics["p_anchor"]) * 100.0
    metrics["max_vix_spike_pct"] = ((metrics["max_vix"] / metrics["vix_anchor_1100"]) - 1.0) * 100.0

    return metrics.sort_values("trade_day").reset_index(drop=True)


def percentile_table(metrics: pd.DataFrame) -> pd.DataFrame:
    percentiles = [50, 75, 90, 95, 99]
    rows = []
    for percentile in percentiles:
        row = {"Percentile": percentile}
        for source, label in (
            ("max_upside_pct", "Max Upside %"),
            ("max_downside_pct", "Max Downside %"),
            ("eod_drift_pct", "EOD Drift %"),
        ):
            row[label] = float(np.nanpercentile(metrics[source].to_numpy(dtype=float), percentile))
        rows.append(row)
    return pd.DataFrame(rows)


def strike_safety_table(metrics: pd.DataFrame, pct_table: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for _, row in pct_table.iterrows():
        percentile = int(row["Percentile"])
        call_distance = float(row["Max Upside %"])
        put_distance = float(row["Max Downside %"])

        call_safe = metrics["max_upside_pct"] <= call_distance
        put_safe = metrics["max_downside_pct"] <= put_distance
        both_safe = call_safe & put_safe

        rows.append(
            {
                "Percentile": percentile,
                "Short Call Distance %": call_distance,
                "Short Put Distance %": put_distance,
                "Call Never Breached %": float(call_safe.mean() * 100.0),
                "Put Never Breached %": float(put_safe.mean() * 100.0),
                "Both Strikes Never Breached %": float(both_safe.mean() * 100.0),
            }
        )
    return pd.DataFrame(rows)


def vix_spike_correlation(metrics: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, float]]:
    eod_90 = float(np.nanpercentile(metrics["eod_drift_pct"].to_numpy(dtype=float), 90))
    vix_spike = metrics["max_vix_spike_pct"] > 3.0
    large_eod = metrics["eod_drift_pct"] > eod_90

    contingency = pd.crosstab(
        vix_spike.rename("Afternoon VIX Spike > 3%"),
        large_eod.rename("EOD Drift > 90th Percentile"),
        dropna=False,
    )
    contingency = contingency.reindex(index=[False, True], columns=[False, True], fill_value=0)

    # Phi is the Pearson correlation of two boolean event indicators.
    phi = float(np.corrcoef(vix_spike.astype(int), large_eod.astype(int))[0, 1])
    spike_count = int(vix_spike.sum())
    no_spike_count = int((~vix_spike).sum())
    large_given_spike = float(large_eod[vix_spike].mean() * 100.0) if spike_count else np.nan
    large_given_no_spike = float(large_eod[~vix_spike].mean() * 100.0) if no_spike_count else np.nan

    stats = {
        "eod_drift_90th_percentile": eod_90,
        "phi_correlation": phi,
        "vix_spike_days": spike_count,
        "non_vix_spike_days": no_spike_count,
        "p_large_eod_given_vix_spike": large_given_spike,
        "p_large_eod_given_no_vix_spike": large_given_no_spike,
    }
    return contingency, stats


def format_table(df: pd.DataFrame, percent_cols: list[str]) -> pd.DataFrame:
    out = df.copy()
    for col in percent_cols:
        if col in out.columns:
            out[col] = out[col].map(lambda value: f"{value:.3f}")
    return out


def print_results(
    metrics: pd.DataFrame,
    pct_table: pd.DataFrame,
    safety: pd.DataFrame,
    contingency: pd.DataFrame,
    corr_stats: dict[str, float],
    include_anchor_bar_range: bool,
) -> None:
    range_start = "11:00" if include_anchor_bar_range else "11:01"
    print("\nOption Decay Range Analysis: Flat VIX + Sideways Nifty Mornings")
    print(f"Valid cohort days analyzed: {len(metrics):,}")
    print(f"Range window for High/Low/VIX max: {range_start} to 15:15")
    print("Anchor price: Nifty 11:00 close")

    print("\nRealized Nifty Excursion Percentiles")
    print(
        format_table(
            pct_table,
            ["Max Upside %", "Max Downside %", "EOD Drift %"],
        ).to_string(index=False)
    )

    print("\nStrangle Strike Safety by Percentile Distance")
    print(
        format_table(
            safety,
            [
                "Short Call Distance %",
                "Short Put Distance %",
                "Call Never Breached %",
                "Put Never Breached %",
                "Both Strikes Never Breached %",
            ],
        ).to_string(index=False)
    )

    p95 = safety[safety["Percentile"] == 95].iloc[0]
    print(
        "\nSummary: If a trader sells a 95th-percentile short strangle from the 11:00 anchor "
        f"using a call {p95['Short Call Distance %']:.3f}% above spot and a put "
        f"{p95['Short Put Distance %']:.3f}% below spot, both strikes were never touched on "
        f"{p95['Both Strikes Never Breached %']:.2f}% of the historical Flat+Sideways cohort days."
    )

    print("\nVIX Spike vs Large EOD Drift")
    print(f"EOD drift 90th percentile threshold: {corr_stats['eod_drift_90th_percentile']:.3f}%")
    print(f"Phi correlation of boolean events: {corr_stats['phi_correlation']:.3f}")
    print(
        "P(EOD drift > 90th percentile | VIX spike > 3%): "
        f"{corr_stats['p_large_eod_given_vix_spike']:.2f}%"
    )
    print(
        "P(EOD drift > 90th percentile | no VIX spike > 3%): "
        f"{corr_stats['p_large_eod_given_no_vix_spike']:.2f}%"
    )
    print(contingency.to_string())


def main() -> None:
    args = parse_args()
    cohort = load_cohort_events(
        args.events_file,
        args.timezone,
        args.morning_vix_state,
        args.morning_nifty_state,
    )

    nifty_history = read_ohlc(args.nifty_file, args.timezone)
    vix_history = read_ohlc(args.vix_file, args.timezone)

    # Load only the date span needed for the selected cohort, while passing full VIX history
    # into the aligner so forward-fill remains strictly historical at the first selected day.
    nifty = filter_dates(nifty_history, cohort["trade_day"].min(), cohort["trade_day"].max())
    aligned = align_to_point_in_time_grid(
        nifty=nifty,
        vix=vix_history,
        timezone=args.timezone,
        vix_publication_lag_minutes=args.vix_publication_lag_minutes,
        nifty_history=nifty_history,
        vix_history=vix_history,
    )

    metrics = build_afternoon_ranges(aligned, cohort["trade_day"], args.include_anchor_bar_range)
    if metrics.empty:
        raise ValueError("No valid range metrics were produced. Check exact 11:00/15:15 rows and input files.")

    pct_table = percentile_table(metrics)
    safety = strike_safety_table(metrics, pct_table)
    contingency, corr_stats = vix_spike_correlation(metrics)

    print_results(metrics, pct_table, safety, contingency, corr_stats, args.include_anchor_bar_range)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        combined = pct_table.merge(safety, on="Percentile", how="inner")
        combined.to_csv(out_path, index=False)
        print(f"\nWrote percentile summary CSV: {out_path}")

    if args.detail_out:
        detail_path = Path(args.detail_out)
        detail_path.parent.mkdir(parents=True, exist_ok=True)
        detail = metrics.copy()
        detail["trade_date"] = detail["trade_day"].dt.date
        ordered = ["trade_date"] + [col for col in detail.columns if col not in {"trade_day", "trade_date"}]
        detail.loc[:, ordered].to_csv(detail_path, index=False)
        print(f"Wrote per-day decay range CSV: {detail_path}")


if __name__ == "__main__":
    main()
