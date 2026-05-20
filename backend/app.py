#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

import pandas as pd
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
FRONTEND_DIST = ROOT / "frontend" / "dist"
STRATEGY_SETTINGS_DIR = ROOT / "data" / "strategy_settings"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import backtest_intraday_credit_spread as bt
import backtest_zlema_option_buy as zbuy
import run_strategy_grid as grid


app = Flask(__name__, static_folder=str(FRONTEND_DIST), static_url_path="")
CORS(app)


def to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def setting_slug(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "-", name.strip()).strip("-._")
    if not slug:
        raise ValueError("Strategy setting name cannot be empty.")
    return slug[:80]


def build_backtest_args(payload: dict) -> argparse.Namespace:
    num_lots = max(1, int(payload.get("num_lots", 1)))
    lot_size = num_lots * bt.LOT_SIZE_NIFTY
    return argparse.Namespace(
        data_dir=payload.get("data_dir", "data/processed/nifty_options_parquet"),
        start_date=payload.get("start_date", "2024-10-01"),
        end_date=payload.get("end_date", "2026-03-24"),
        entry_start=payload.get("entry_start", "09:45"),
        entry_end=payload.get("entry_end", "10:30"),
        exit_time=payload.get("exit_time", "15:15"),
        short_otm=int(payload.get("short_otm", 3)),
        long_otm=int(payload.get("long_otm", 8)),
        profit_target_pct_credit=float(payload.get("profit_target_pct_credit", 0.5)),
        stop_loss_pct_credit=float(payload.get("stop_loss_pct_credit", 0.75)),
        brokerage_per_order=float(payload.get("brokerage_per_order", 20.0)),
        exchange_txn_rate=float(payload.get("exchange_txn_rate", 0.0003553)),
        sebi_rate=float(payload.get("sebi_rate", 0.000001)),
        stamp_duty_rate=float(payload.get("stamp_duty_rate", 0.00003)),
        gst_rate=float(payload.get("gst_rate", 0.18)),
        slippage_per_unit=float(payload.get("slippage_per_unit", 0.5)),
        breakeven_trigger_pct_credit=float(payload.get("breakeven_trigger_pct_credit", 0.25)),
        enable_roll=to_bool(payload.get("enable_roll", False)),
        max_rolls=int(payload.get("max_rolls", 1)),
        roll_trigger_pct_credit=float(payload.get("roll_trigger_pct_credit", 0.75)),
        roll_distance_strikes=int(payload.get("roll_distance_strikes", 1)),
        spot_file=payload.get("spot_file", "data/processed/nifty_spot_1min.parquet"),
        date_cache_dir=payload.get("date_cache_dir", "data/cache/nifty_options_by_trade_date"),
        rebuild_date_cache=to_bool(payload.get("rebuild_date_cache", False)),
        signal_scope=payload.get("signal_scope", "spot"),
        expiry_day_mode=payload.get("expiry_day_mode", "all"),
        num_lots=num_lots,
        lot_size=lot_size,
        out_trades="",
        out_summary="",
    )


def run_backtest(args: argparse.Namespace):
    if getattr(args, "strategy", "credit_spread") == "zlema_buy":
        return zbuy.backtest(args)
    if args.signal_scope == "spot":
        return bt.backtest_spot_signal(args)
    if args.signal_scope == "all-expiries":
        return bt.backtest_all_expiries_signal(args)
    return bt.backtest_nearest_expiry_signal(args)


def estimate_trade_capital(trade: dict, lot_size: int) -> float:
    side = str(trade.get("side", ""))
    charges = float(trade.get("total_charges", 0.0) or 0.0)
    if side.startswith("long_"):
        debit_per_unit = abs(float(trade.get("credit", 0.0) or 0.0))
        return max(0.0, debit_per_unit * lot_size + charges)
    width = abs(int(trade.get("short_strike", 0) or 0) - int(trade.get("long_strike", 0) or 0))
    credit = float(trade.get("credit", 0.0) or 0.0)
    max_loss_per_unit = max(0.0, width - credit)
    return max_loss_per_unit * lot_size + charges


def serialize_trades(trades: list[bt.Trade], lot_size: int, limit: int = 500) -> dict:
    trade_dicts = [t.__dict__ for t in trades]
    df = pd.DataFrame(trade_dicts) if trade_dicts else pd.DataFrame()
    exit_reason_counts = Counter()
    monthly = []
    equity_curve = []
    drawdown_curve = []
    gross_total = 0.0
    charges_total = 0.0
    best_trade = None
    worst_trade = None
    capital_required = {}

    if not df.empty:
        exit_reason_counts = Counter(df["exit_reason"])
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df["month"] = df["trade_date"].dt.to_period("M")
        df = df.sort_values(["trade_date", "entry_time"]).reset_index(drop=True)
        df["equity"] = df["pnl_lot"].cumsum()
        df["peak"] = df["equity"].cummax()
        df["drawdown"] = df["equity"] - df["peak"]
        month_df = df.groupby("month")["pnl_lot"].sum().reset_index()
        monthly = [
            {"month": str(row["month"]), "pnl_lot": float(row["pnl_lot"])}
            for _, row in month_df.iterrows()
        ]
        equity_curve = [
            {
                "index": int(idx + 1),
                "date": row["trade_date"].date().isoformat(),
                "equity": float(row["equity"]),
                "pnl_lot": float(row["pnl_lot"]),
            }
            for idx, row in df.iterrows()
        ]
        drawdown_curve = [
            {
                "index": int(idx + 1),
                "date": row["trade_date"].date().isoformat(),
                "drawdown": float(row["drawdown"]),
            }
            for idx, row in df.iterrows()
        ]
        gross_total = float((df["gross_pnl_per_unit"] * lot_size).sum()) if "gross_pnl_per_unit" in df else 0.0
        charges_total = float(df["total_charges"].sum()) if "total_charges" in df else 0.0
        best_trade = float(df["pnl_lot"].max())
        worst_trade = float(df["pnl_lot"].min())
        required_values = [estimate_trade_capital(row, lot_size) for row in trade_dicts]
        if required_values:
            max_required = float(max(required_values))
            capital_required = {
                "avg_per_trade": float(sum(required_values) / len(required_values)),
                "min_per_trade": float(min(required_values)),
                "max_per_trade": max_required,
                "recommended_with_buffer": max_required * 1.15,
                "buffer_pct": 15.0,
            }

    preview = trade_dicts[:limit]
    return {
        "trades_preview": preview,
        "trades_preview_count": len(preview),
        "trades_total": len(trade_dicts),
        "monthly_pnl": monthly,
        "equity_curve": equity_curve,
        "drawdown_curve": drawdown_curve,
        "exit_reason_counts": dict(exit_reason_counts),
        "gross_total": gross_total,
        "charges_total": charges_total,
        "best_trade": best_trade,
        "worst_trade": worst_trade,
        "capital_required": capital_required,
    }


@app.get("/api/health")
def health():
    return jsonify({"ok": True})


@app.get("/api/strategy-settings")
def list_strategy_settings():
    STRATEGY_SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    for path in sorted(STRATEGY_SETTINGS_DIR.glob("*.json")):
        try:
            payload = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        items.append(
            {
                "name": payload.get("name", path.stem),
                "slug": path.stem,
                "strategy": payload.get("settings", {}).get("strategy", ""),
            }
        )
    return jsonify({"items": items})


@app.get("/api/strategy-settings/<slug>")
def get_strategy_setting(slug: str):
    safe_slug = setting_slug(slug)
    path = STRATEGY_SETTINGS_DIR / f"{safe_slug}.json"
    if not path.exists():
        return jsonify({"error": "Strategy setting not found."}), 404
    return jsonify(json.loads(path.read_text()))


@app.post("/api/strategy-settings")
def save_strategy_setting():
    payload = request.get_json(force=True, silent=True) or {}
    name = str(payload.get("name", "")).strip()
    settings = payload.get("settings")
    if not name or not isinstance(settings, dict):
        return jsonify({"error": "Provide both name and settings."}), 400
    slug = setting_slug(name)
    STRATEGY_SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    record = {"name": name, "slug": slug, "settings": settings}
    (STRATEGY_SETTINGS_DIR / f"{slug}.json").write_text(json.dumps(record, indent=2, sort_keys=True))
    return jsonify(record)


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/<path:path>")
def frontend_assets(path: str):
    target = Path(app.static_folder) / path
    if target.exists():
        return send_from_directory(app.static_folder, path)
    return send_from_directory(app.static_folder, "index.html")


@app.post("/api/backtest")
def backtest():
    payload = request.get_json(force=True, silent=True) or {}
    args = build_backtest_args(payload)
    args.strategy = payload.get("strategy", "credit_spread")
    args.trade_side = payload.get("trade_side", "Both")
    args.max_trades_per_day = int(payload.get("max_trades_per_day", 2))
    args.cooldown_bars = int(payload.get("cooldown_bars", 6))
    args.morning_start = payload.get("morning_start", "09:25")
    args.morning_end = payload.get("morning_end", "11:45")
    args.afternoon_start = payload.get("afternoon_start", "13:00")
    args.afternoon_end = payload.get("afternoon_end", "14:45")
    args.squareoff_start = payload.get("squareoff_start", "15:00")
    args.squareoff_end = payload.get("squareoff_end", "15:15")
    args.zlema_length = int(payload.get("zlema_length", 23))
    args.zlema_slope_bars = int(payload.get("zlema_slope_bars", 5))
    args.min_body_pct = float(payload.get("min_body_pct", 0.45))
    args.use_pullback = to_bool(payload.get("use_pullback", True))
    args.pullback_bars = int(payload.get("pullback_bars", 6))
    args.use_htf_trend = to_bool(payload.get("use_htf_trend", True))
    args.rsi_length = int(payload.get("rsi_length", 12))
    args.rsi_bull_min = float(payload.get("rsi_bull_min", 55))
    args.rsi_bull_max = float(payload.get("rsi_bull_max", 73))
    args.rsi_bear_min = float(payload.get("rsi_bear_min", 26))
    args.rsi_bear_max = float(payload.get("rsi_bear_max", 43))
    args.itm_offset = int(payload.get("itm_offset", 150))
    args.stop_loss_pct = float(payload.get("stop_loss_pct", 15))
    args.partial_exit_pct = float(payload.get("partial_exit_pct", 25))
    args.full_target_pct = float(payload.get("full_target_pct", 55))
    args.sl_change_pct = float(payload.get("sl_change_pct", 27))
    args.adverse_exit_minutes = int(payload.get("adverse_exit_minutes", 150))
    trades = run_backtest(args)
    summary = bt.summarize(trades)
    details = serialize_trades(trades, lot_size=int(args.lot_size), limit=int(payload.get("preview_limit", 300)))
    return jsonify(
        {
            "params": vars(args),
            "summary": summary,
            **details,
        }
    )


@app.post("/api/grid")
def grid_search():
    payload = request.get_json(force=True, silent=True) or {}
    data_dir = payload.get("data_dir", "data/processed/nifty_options_parquet")
    date_cache_dir = payload.get("date_cache_dir", "data/cache/nifty_options_by_trade_date")
    signal_scopes = payload.get("signal_scopes", ["spot"])
    short_otms = payload.get("short_otms", [3, 4])
    long_otms = payload.get("long_otms", [8])
    profit_targets = payload.get("profit_targets", [0.4, 0.5])
    stop_losses = payload.get("stop_losses", [0.5, 0.75])
    breakeven_triggers = payload.get("breakeven_triggers", [0, 0.25])
    roll_options = payload.get("roll_options", [False, True])
    roll_triggers = payload.get("roll_triggers", [0.75])
    roll_distances = payload.get("roll_distances", [1])
    entry_starts = payload.get("entry_starts", ["09:45"])
    entry_ends = payload.get("entry_ends", ["10:30"])
    exit_times = payload.get("exit_times", ["15:15"])
    min_trades = int(payload.get("min_trades", 40))
    top_n = int(payload.get("top_n", 20))

    if "all-expiries" in signal_scopes:
        bt.ensure_date_cache(
            Path(data_dir),
            Path(date_cache_dir),
            rebuild=to_bool(payload.get("rebuild_date_cache", False)),
        )

    results = []
    run_id = 0
    for combo in __import__("itertools").product(
        signal_scopes,
        entry_starts,
        entry_ends,
        exit_times,
        short_otms,
        long_otms,
        profit_targets,
        stop_losses,
        breakeven_triggers,
        roll_options,
        roll_triggers,
        roll_distances,
    ):
        (
            signal_scope,
            entry_start,
            entry_end,
            exit_time,
            short_otm,
            long_otm,
            profit_target,
            stop_loss,
            breakeven_trigger,
            enable_roll,
            roll_trigger,
            roll_distance,
        ) = combo
        if int(long_otm) <= int(short_otm):
            continue
        if not enable_roll and (
            float(roll_trigger) != float(roll_triggers[0]) or int(roll_distance) != int(roll_distances[0])
        ):
            continue

        combo_payload = {
            **payload,
            "signal_scope": signal_scope,
            "entry_start": entry_start,
            "entry_end": entry_end,
            "exit_time": exit_time,
            "short_otm": short_otm,
            "long_otm": long_otm,
            "profit_target_pct_credit": profit_target,
            "stop_loss_pct_credit": stop_loss,
            "breakeven_trigger_pct_credit": breakeven_trigger,
            "enable_roll": enable_roll,
            "roll_trigger_pct_credit": roll_trigger,
            "roll_distance_strikes": roll_distance,
        }
        args = build_backtest_args(combo_payload)
        trades = run_backtest(args)
        metrics = grid.trades_to_metrics(trades)
        if metrics["trades"] < min_trades:
            continue
        run_id += 1
        results.append(
            {
                "run_id": run_id,
                "signal_scope": signal_scope,
                "entry_start": entry_start,
                "entry_end": entry_end,
                "exit_time": exit_time,
                "short_otm": int(short_otm),
                "long_otm": int(long_otm),
                "profit_target_pct_credit": float(profit_target),
                "stop_loss_pct_credit": float(stop_loss),
                "breakeven_trigger_pct_credit": float(breakeven_trigger),
                "enable_roll": bool(enable_roll),
                "roll_trigger_pct_credit": float(roll_trigger),
                "roll_distance_strikes": int(roll_distance),
                **metrics,
            }
        )

    df = pd.DataFrame(results)
    if df.empty:
        return jsonify({"results": [], "top": [], "best": None})

    df = df.sort_values(["score", "total_pnl_lot", "profit_factor", "win_rate"], ascending=[False, False, False, False])
    df["rank"] = range(1, len(df) + 1)
    top_df = df.head(top_n)
    return jsonify(
        {
            "results": df.to_dict(orient="records"),
            "top": top_df.to_dict(orient="records"),
            "best": top_df.iloc[0].to_dict(),
        }
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
