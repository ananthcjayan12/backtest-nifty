#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import secrets
import time
import sys
import threading
import tempfile
import copy
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
from flask import Flask, jsonify, make_response, request, send_from_directory
from flask_cors import CORS

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
FRONTEND_DIST = ROOT / "frontend" / "dist"
STRATEGY_SETTINGS_DIR = ROOT / "data" / "strategy_settings"
LIVE_BOT_DIR = ROOT / "data" / "live_bot"
FYERS_SESSION_FILE = LIVE_BOT_DIR / "fyers_session.json"
BUY_BOT_CONFIG_FILE = LIVE_BOT_DIR / "buy_bot_config.json"
FYERS_DOWNLOAD_DIR = ROOT / "data" / "fyers_downloads"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from backend.paths import (
    BACKTEST_RESULTS_DIR,
    MARKET_CACHE_CATALOG_DIR,
    MARKET_CACHE_DIR,
    MARKET_CACHE_OPTIONS_DIR,
    MARKET_CACHE_QUALITY_DIR,
    MARKET_CACHE_SPOT_DIR,
    MARKET_LANDING_RAW_DIR,
    ensure_runtime_directories,
)

import backtest_intraday_credit_spread as bt
import backtest_zlema_option_buy as zbuy
import backtest_unbiased_iron_condor as unbiased_ic
import research_option_selling_playbook as playbook
import run_strategy_grid as grid
import db_market_data as market_db
from new_logic import rsi as indicator_rsi
from new_logic import zlema as indicator_zlema
from backtest_data_loader import BacktestDataLoader, LoaderConfig
import r2_market_sync
from backend.trading import TradingRuntime, init_trading_db
from backend.trading.db import get_runtime_snapshot
from backend.trading.auth import live_trading_enabled, trading_mode
from backend.trading.live import live_adapter_status


app = Flask(__name__, static_folder=str(FRONTEND_DIST), static_url_path="")
CORS(app)
ensure_runtime_directories()
init_trading_db()


def now_ist() -> str:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec="seconds")


def load_json(path: Path, default):
    try:
        if path.exists():
            return json.loads(path.read_text())
    except json.JSONDecodeError:
        return default
    return default


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True))


def mask_secret(value: str | None, keep: int = 4) -> str:
    if not value:
        return ""
    text = str(value)
    if len(text) <= keep * 2:
        return "*" * len(text)
    return f"{text[:keep]}...{text[-keep:]}"


def public_fyers_session() -> dict:
    session = load_json(FYERS_SESSION_FILE, {})
    return {
        "client_id": session.get("client_id", ""),
        "redirect_uri": session.get("redirect_uri") or os.environ.get("FYERS_REDIRECT_URI", ""),
        "has_secret": bool(session.get("secret_key")),
        "has_access_token": bool(session.get("access_token")),
        "access_token_masked": mask_secret(session.get("access_token")),
        "saved_at": session.get("saved_at"),
    }


def safe_fyers_import():
    try:
        from fyers_apiv3 import fyersModel
    except Exception as exc:  # pragma: no cover - depends on local install
        return None, str(exc)
    return fyersModel, ""


def exchange_fyers_auth_code(auth_code: str, saved: dict, overrides: dict | None = None) -> tuple[dict, int]:
    overrides = overrides or {}
    client_id = str(overrides.get("client_id") or saved.get("client_id") or "").strip()
    secret_key = str(overrides.get("secret_key") or saved.get("secret_key") or "").strip()
    redirect_uri = str(overrides.get("redirect_uri") or saved.get("redirect_uri") or os.environ.get("FYERS_REDIRECT_URI", "")).strip()
    if not auth_code:
        return {"error": "auth_code is required."}, 400
    if not client_id or not secret_key:
        return {"error": "Generate the auth URL first or provide client_id and secret_key."}, 400

    fyersModel, import_error = safe_fyers_import()
    if fyersModel is None:
        return {"error": f"Install fyers-apiv3 in the backend environment first: {import_error}"}, 500

    session_model = fyersModel.SessionModel(client_id=client_id, secret_key=secret_key, grant_type="authorization_code")
    session_model.set_token(auth_code)
    response = session_model.generate_token()
    if "access_token" not in response:
        hint = (
            "FYERS auth codes are one-time and short-lived. Generate a fresh login URL if this code was already used, "
            "if the callback already saved a token, if the redirect_uri differs from the FYERS app, or if the copied code is incomplete."
        )
        if saved.get("access_token"):
            hint = f"An access token is already saved for this session. {hint}"
        response = {**response, "hint": hint}
        return {"error": "FYERS did not return an access token.", "response": response}, 400

    saved.update(
        {
            "client_id": client_id,
            "secret_key": secret_key,
            "redirect_uri": redirect_uri,
            "access_token": response["access_token"],
            "token_response": {k: v for k, v in response.items() if k != "access_token"},
            "saved_at": now_ist(),
        }
    )
    write_json(FYERS_SESSION_FILE, saved)
    return {"ok": True, "access_token_masked": mask_secret(response["access_token"])}, 200


class BuyingBotManager:
    """Small paper/live-control shell for the ZLEMA buying bot.

    The first implementation deliberately does not place live orders. It gives
    the UI a real lifecycle, persisted config, readiness checks, and event log
    so we can safely add execution once FYERS paper runs are verified.
    """

    def __init__(self):
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.state = {
            "running": False,
            "mode": "paper",
            "status": "stopped",
            "started_at": None,
            "stopped_at": None,
            "last_heartbeat": None,
            "config": load_json(BUY_BOT_CONFIG_FILE, {}),
            "events": [],
            "readiness": {},
        }

    def add_event(self, level: str, message: str, extra: dict | None = None) -> None:
        with self.lock:
            item = {"ts": now_ist(), "level": level, "message": message, "extra": extra or {}}
            self.state["events"] = [item, *self.state.get("events", [])][:250]

    def status(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self.state))

    def save_config(self, config: dict) -> dict:
        write_json(BUY_BOT_CONFIG_FILE, config)
        with self.lock:
            self.state["config"] = config
        self.add_event("info", "Buying bot parameters saved.")
        return config

    def start(self, mode: str, config: dict) -> tuple[dict, int]:
        mode = mode if mode in {"paper", "live"} else "paper"
        if mode == "live":
            return (
                {
                    "error": "Live order placement is intentionally locked in this build. Start in paper mode first; the execution layer must be reviewed before enabling real orders."
                },
                400,
            )
        self.save_config(config)
        with self.lock:
            if self.state["running"]:
                return self.status(), 200
            self.stop_event.clear()
            self.state.update(
                {
                    "running": True,
                    "mode": mode,
                    "status": "starting",
                    "started_at": now_ist(),
                    "stopped_at": None,
                    "last_heartbeat": None,
                }
            )
        self.thread = threading.Thread(target=self._run_loop, name="zlema-buying-bot", daemon=True)
        self.thread.start()
        self.add_event("info", f"Buying bot started in {mode} mode.")
        return self.status(), 200

    def stop(self) -> dict:
        self.stop_event.set()
        with self.lock:
            self.state["status"] = "stopping"
        self.add_event("info", "Stop requested.")
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=3)
        with self.lock:
            self.state.update({"running": False, "status": "stopped", "stopped_at": now_ist()})
        return self.status()

    def _run_loop(self) -> None:
        while not self.stop_event.is_set():
            readiness = build_data_readiness(self.state.get("config", {}))
            with self.lock:
                self.state["status"] = "monitoring" if readiness.get("ready") else "waiting_for_data"
                self.state["last_heartbeat"] = now_ist()
                self.state["readiness"] = readiness
            if readiness.get("ready"):
                self.add_event("debug", "Paper bot heartbeat: data gates pass; live signal evaluation can be attached next.")
            else:
                failed = [check["label"] for check in readiness.get("checks", []) if not check.get("ok")]
                self.add_event("warn", "Paper bot waiting for readiness gates.", {"failed": failed[:5]})
            self.stop_event.wait(15)
        with self.lock:
            self.state.update({"running": False, "status": "stopped", "stopped_at": now_ist()})


BUYING_BOT = BuyingBotManager()
UTILS_EXECUTOR = ThreadPoolExecutor(max_workers=1)
DOWNLOAD_JOBS: dict[str, dict] = {}
DOWNLOAD_JOBS_LOCK = threading.RLock()
R2_EXECUTOR = ThreadPoolExecutor(max_workers=1)
R2_JOBS: dict[str, dict] = {}
R2_JOBS_LOCK = threading.RLock()
TRADING_RUNTIME = TradingRuntime()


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
    strategy = str(payload.get("strategy", "credit_spread"))
    default_data_dir = os.environ.get("DUCKDB_OPTIONS_DIR", "data/market_cache/options_full") if strategy == "real_options_iron_condor" else "data/processed/nifty_options_parquet"
    return argparse.Namespace(
        data_dir=payload.get("data_dir", default_data_dir),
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
        min_entry_credit=float(payload.get("min_entry_credit", 0.0)),
        max_entry_credit=float(payload.get("max_entry_credit", 0.0)),
        min_dte=int(payload.get("min_dte", 0)),
        max_dte=int(payload.get("max_dte", 999)),
        credit_side_mode=str(payload.get("credit_side_mode", "both")),
        enable_roll=to_bool(payload.get("enable_roll", False)),
        max_rolls=int(payload.get("max_rolls", 1)),
        roll_trigger_pct_credit=float(payload.get("roll_trigger_pct_credit", 0.75)),
        roll_distance_strikes=int(payload.get("roll_distance_strikes", 1)),
        spot_file=payload.get("spot_file", "data/processed/nifty_spot_1min.parquet"),
        date_cache_dir=payload.get("date_cache_dir", "data/cache/nifty_options_by_trade_date"),
        rebuild_date_cache=to_bool(payload.get("rebuild_date_cache", False)),
        signal_scope=payload.get("signal_scope", "spot"),
        expiry_day_mode=payload.get("expiry_day_mode", "all"),
        strike_selection=str(payload.get("strike_selection", "ITM")).upper(),
        strike_offset_points=int(payload.get("strike_offset_points", payload.get("itm_offset", 150))),
        option_selling_name=payload.get("option_selling_name", "Iron Fly Defined Risk 09:45 Wing4"),
        option_selling_kind=payload.get("option_selling_kind", "iron_fly"),
        option_selling_entry_time=payload.get("option_selling_entry_time", "09:45"),
        option_selling_exit_time=payload.get("option_selling_exit_time", "15:15"),
        option_selling_wing=int(payload.get("option_selling_wing", 4)),
        option_selling_short_otm=int(payload.get("option_selling_short_otm", 3)),
        option_selling_long_otm=int(payload.get("option_selling_long_otm", 8)),
        option_selling_target_pct=float(payload.get("option_selling_target_pct", 0.20)),
        option_selling_stop_pct=float(payload.get("option_selling_stop_pct", 0.50)),
        option_selling_min_dte=int(payload.get("option_selling_min_dte", 1)),
        option_selling_max_dte=int(payload.get("option_selling_max_dte", 6)),
        option_selling_min_credit=float(payload.get("option_selling_min_credit", 0.0)),
        option_selling_max_credit=float(payload.get("option_selling_max_credit", 0.0)),
        option_selling_benchmark_only=to_bool(payload.get("option_selling_benchmark_only", False)),
        unbiased_ic_range_details_file=payload.get("unbiased_ic_range_details_file", "data/research/option_decay_range_details.csv"),
        unbiased_ic_margin_per_lot=float(payload.get("unbiased_ic_margin_per_lot", 50_000.0)),
        unbiased_ic_lot_size=int(payload.get("unbiased_ic_lot_size", 25)),
        unbiased_ic_pricing_mode=str(payload.get("unbiased_ic_pricing_mode", "synthetic")),
        unbiased_ic_short_call_distance_pct=float(payload.get("unbiased_ic_short_call_distance_pct", 0.6605694246883554)),
        unbiased_ic_short_put_distance_pct=float(payload.get("unbiased_ic_short_put_distance_pct", 0.7134241900854658)),
        unbiased_ic_long_call_distance_pct=float(payload.get("unbiased_ic_long_call_distance_pct", 1.3950761651423615)),
        unbiased_ic_long_put_distance_pct=float(payload.get("unbiased_ic_long_put_distance_pct", 1.5133209178126474)),
        unbiased_ic_spot_stop_upside_pct=float(payload.get("unbiased_ic_spot_stop_upside_pct", 0.773)),
        unbiased_ic_spot_stop_downside_pct=float(payload.get("unbiased_ic_spot_stop_downside_pct", 0.909)),
        unbiased_ic_gross_credit_pct=float(payload.get("unbiased_ic_gross_credit_pct", 0.50)),
        unbiased_ic_wing_debit_pct=float(payload.get("unbiased_ic_wing_debit_pct", 0.08)),
        unbiased_ic_spot_stop_loss_multiple=float(payload.get("unbiased_ic_spot_stop_loss_multiple", 2.0)),
        unbiased_ic_vix_loss_multiple=float(payload.get("unbiased_ic_vix_loss_multiple", 0.75)),
        unbiased_ic_vix_spike_pct=float(payload.get("unbiased_ic_vix_spike_pct", 3.0)),
        unbiased_ic_friction_pct_per_side=float(payload.get("unbiased_ic_friction_pct_per_side", 0.02)),
        compound_capital=to_bool(payload.get("compound_capital", False)),
        vix_publication_lag_minutes=int(payload.get("vix_publication_lag_minutes", 1)),
        num_lots=num_lots,
        lot_size=lot_size,
        out_trades="",
        out_summary="",
    )


def apply_strategy_payload(args: argparse.Namespace, payload: dict) -> argparse.Namespace:
    args.strategy = payload.get("strategy", getattr(args, "strategy", "credit_spread"))
    args.trade_side = payload.get("trade_side", getattr(args, "trade_side", "Both"))
    args.max_trades_per_day = int(payload.get("max_trades_per_day", getattr(args, "max_trades_per_day", 2)))
    args.cooldown_bars = int(payload.get("cooldown_bars", getattr(args, "cooldown_bars", 6)))
    args.morning_start = payload.get("morning_start", getattr(args, "morning_start", "09:25"))
    args.morning_end = payload.get("morning_end", getattr(args, "morning_end", "11:45"))
    args.afternoon_start = payload.get("afternoon_start", getattr(args, "afternoon_start", "13:00"))
    args.afternoon_end = payload.get("afternoon_end", getattr(args, "afternoon_end", "14:45"))
    args.squareoff_start = payload.get("squareoff_start", getattr(args, "squareoff_start", "15:00"))
    args.squareoff_end = payload.get("squareoff_end", getattr(args, "squareoff_end", "15:15"))
    args.zlema_length = int(payload.get("zlema_length", getattr(args, "zlema_length", 23)))
    args.zlema_slope_bars = int(payload.get("zlema_slope_bars", getattr(args, "zlema_slope_bars", 5)))
    args.min_body_pct = float(payload.get("min_body_pct", getattr(args, "min_body_pct", 0.45)))
    args.use_pullback = to_bool(payload.get("use_pullback", getattr(args, "use_pullback", True)))
    args.pullback_bars = int(payload.get("pullback_bars", getattr(args, "pullback_bars", 6)))
    args.use_htf_trend = to_bool(payload.get("use_htf_trend", getattr(args, "use_htf_trend", True)))
    args.rsi_length = int(payload.get("rsi_length", getattr(args, "rsi_length", 12)))
    args.rsi_bull_min = float(payload.get("rsi_bull_min", getattr(args, "rsi_bull_min", 55)))
    args.rsi_bull_max = float(payload.get("rsi_bull_max", getattr(args, "rsi_bull_max", 73)))
    args.rsi_bear_min = float(payload.get("rsi_bear_min", getattr(args, "rsi_bear_min", 26)))
    args.rsi_bear_max = float(payload.get("rsi_bear_max", getattr(args, "rsi_bear_max", 43)))
    args.strike_selection = str(payload.get("strike_selection", getattr(args, "strike_selection", "ITM"))).upper()
    args.strike_offset_points = int(
        payload.get("strike_offset_points", payload.get("itm_offset", getattr(args, "strike_offset_points", 150)))
    )
    args.itm_offset = int(payload.get("itm_offset", getattr(args, "itm_offset", 150)))
    args.option_selling_name = payload.get("option_selling_name", getattr(args, "option_selling_name", "Iron Fly Defined Risk 09:45 Wing4"))
    args.option_selling_kind = payload.get("option_selling_kind", getattr(args, "option_selling_kind", "iron_fly"))
    args.option_selling_entry_time = payload.get("option_selling_entry_time", getattr(args, "option_selling_entry_time", "09:45"))
    args.option_selling_exit_time = payload.get("option_selling_exit_time", getattr(args, "option_selling_exit_time", "15:15"))
    args.option_selling_wing = int(payload.get("option_selling_wing", getattr(args, "option_selling_wing", 4)))
    args.option_selling_short_otm = int(payload.get("option_selling_short_otm", getattr(args, "option_selling_short_otm", 3)))
    args.option_selling_long_otm = int(payload.get("option_selling_long_otm", getattr(args, "option_selling_long_otm", 8)))
    args.option_selling_target_pct = float(payload.get("option_selling_target_pct", getattr(args, "option_selling_target_pct", 0.20)))
    args.option_selling_stop_pct = float(payload.get("option_selling_stop_pct", getattr(args, "option_selling_stop_pct", 0.50)))
    args.option_selling_min_dte = int(payload.get("option_selling_min_dte", getattr(args, "option_selling_min_dte", 1)))
    args.option_selling_max_dte = int(payload.get("option_selling_max_dte", getattr(args, "option_selling_max_dte", 6)))
    args.option_selling_min_credit = float(payload.get("option_selling_min_credit", getattr(args, "option_selling_min_credit", 0.0)))
    args.option_selling_max_credit = float(payload.get("option_selling_max_credit", getattr(args, "option_selling_max_credit", 0.0)))
    args.option_selling_benchmark_only = to_bool(
        payload.get("option_selling_benchmark_only", getattr(args, "option_selling_benchmark_only", False))
    )
    args.stop_loss_pct = float(payload.get("stop_loss_pct", getattr(args, "stop_loss_pct", 15)))
    args.partial_exit_pct = float(payload.get("partial_exit_pct", getattr(args, "partial_exit_pct", 25)))
    args.full_target_pct = float(payload.get("full_target_pct", getattr(args, "full_target_pct", 55)))
    args.sl_change_pct = float(payload.get("sl_change_pct", getattr(args, "sl_change_pct", 27)))
    args.adverse_exit_minutes = int(payload.get("adverse_exit_minutes", getattr(args, "adverse_exit_minutes", 150)))
    args.min_entry_credit = float(payload.get("min_entry_credit", getattr(args, "min_entry_credit", 0.0)))
    args.max_entry_credit = float(payload.get("max_entry_credit", getattr(args, "max_entry_credit", 0.0)))
    args.min_dte = int(payload.get("min_dte", getattr(args, "min_dte", 0)))
    args.max_dte = int(payload.get("max_dte", getattr(args, "max_dte", 999)))
    args.credit_side_mode = str(payload.get("credit_side_mode", getattr(args, "credit_side_mode", "both")))

    # Weekly Multi-Regime Strategy Fields
    args.short_target = float(payload.get("short_target", getattr(args, "short_target", 25.0)))
    args.wing_distance_strikes = int(payload.get("wing_distance_strikes", getattr(args, "wing_distance_strikes", 10)))
    args.vix_floor = float(payload.get("vix_floor", getattr(args, "vix_floor", 11.5)))
    args.bull_strategy = str(payload.get("bull_strategy", getattr(args, "bull_strategy", "put_spread")))
    args.bear_strategy = str(payload.get("bear_strategy", getattr(args, "bear_strategy", "none")))
    args.consolidation_strategy = str(payload.get("consolidation_strategy", getattr(args, "consolidation_strategy", "iron_condor")))
    args.profit_target_pct = float(payload.get("profit_target_pct", getattr(args, "profit_target_pct", 0.70)))
    args.vix_file = str(payload.get("vix_file", getattr(args, "vix_file", "data/Indiavix/INDIA VIX_5minute.csv")))
    args.unbiased_ic_range_details_file = str(
        payload.get("unbiased_ic_range_details_file", getattr(args, "unbiased_ic_range_details_file", "data/research/option_decay_range_details.csv"))
    )
    args.unbiased_ic_margin_per_lot = float(payload.get("unbiased_ic_margin_per_lot", getattr(args, "unbiased_ic_margin_per_lot", 50_000.0)))
    args.unbiased_ic_lot_size = int(payload.get("unbiased_ic_lot_size", getattr(args, "unbiased_ic_lot_size", 25)))
    args.unbiased_ic_pricing_mode = str(payload.get("unbiased_ic_pricing_mode", getattr(args, "unbiased_ic_pricing_mode", "synthetic")))
    if args.strategy == "real_options_iron_condor":
        args.unbiased_ic_pricing_mode = "options"
        if not payload.get("data_dir") or payload.get("data_dir") == "data/processed/nifty_options_parquet":
            args.data_dir = os.environ.get("DUCKDB_OPTIONS_DIR", "data/market_cache/options_full")
    args.pricing_mode = args.unbiased_ic_pricing_mode
    args.short_call_distance_pct = float(
        payload.get("unbiased_ic_short_call_distance_pct", getattr(args, "unbiased_ic_short_call_distance_pct", 0.6605694246883554))
    )
    args.short_put_distance_pct = float(
        payload.get("unbiased_ic_short_put_distance_pct", getattr(args, "unbiased_ic_short_put_distance_pct", 0.7134241900854658))
    )
    args.long_call_distance_pct = float(
        payload.get("unbiased_ic_long_call_distance_pct", getattr(args, "unbiased_ic_long_call_distance_pct", 1.3950761651423615))
    )
    args.long_put_distance_pct = float(
        payload.get("unbiased_ic_long_put_distance_pct", getattr(args, "unbiased_ic_long_put_distance_pct", 1.5133209178126474))
    )
    args.spot_stop_upside_pct = float(payload.get("unbiased_ic_spot_stop_upside_pct", getattr(args, "unbiased_ic_spot_stop_upside_pct", 0.773)))
    args.spot_stop_downside_pct = float(payload.get("unbiased_ic_spot_stop_downside_pct", getattr(args, "unbiased_ic_spot_stop_downside_pct", 0.909)))
    args.gross_strangle_credit_pct = float(payload.get("unbiased_ic_gross_credit_pct", getattr(args, "unbiased_ic_gross_credit_pct", 0.50)))
    args.insurance_wing_debit_pct = float(payload.get("unbiased_ic_wing_debit_pct", getattr(args, "unbiased_ic_wing_debit_pct", 0.08)))
    args.spot_stop_loss_multiple = float(payload.get("unbiased_ic_spot_stop_loss_multiple", getattr(args, "unbiased_ic_spot_stop_loss_multiple", 2.0)))
    args.vix_circuit_loss_multiple = float(payload.get("unbiased_ic_vix_loss_multiple", getattr(args, "unbiased_ic_vix_loss_multiple", 0.75)))
    args.vix_circuit_spike_pct = float(payload.get("unbiased_ic_vix_spike_pct", getattr(args, "unbiased_ic_vix_spike_pct", 3.0)))
    args.friction_pct_per_side = float(payload.get("unbiased_ic_friction_pct_per_side", getattr(args, "unbiased_ic_friction_pct_per_side", 0.02)))
    args.vix_publication_lag_minutes = int(payload.get("vix_publication_lag_minutes", getattr(args, "vix_publication_lag_minutes", 1)))
    return args


def build_data_readiness(config: dict | None = None) -> dict:
    config = config or {}
    spot_file = ROOT / str(config.get("spot_file", "data/processed/nifty_spot_1min.parquet"))
    checks = []
    details = {"spot_file": str(spot_file)}

    def add(label: str, ok: bool, detail: str):
        checks.append({"label": label, "ok": bool(ok), "detail": detail})

    add("Spot file exists", spot_file.exists(), str(spot_file))

    if spot_file.exists():
        try:
            if spot_file.suffix.lower() in {".parquet", ".pq"}:
                spot = pd.read_parquet(spot_file)
            else:
                spot = pd.read_csv(spot_file)

            lower_cols = {str(col).lower(): col for col in spot.columns}
            ts_col = lower_cols.get("timestamp_ist") or lower_cols.get("timestamp") or lower_cols.get("datetime")
            close_col = lower_cols.get("close")
            open_col = lower_cols.get("open")
            high_col = lower_cols.get("high")
            low_col = lower_cols.get("low")
            required_cols_ok = all([ts_col, open_col, high_col, low_col, close_col])
            add("Spot OHLC columns", required_cols_ok, f"timestamp={ts_col}, open={open_col}, high={high_col}, low={low_col}, close={close_col}")

            if required_cols_ok:
                frame = pd.DataFrame(
                    {
                        "timestamp": pd.to_datetime(spot[ts_col], errors="coerce"),
                        "open": pd.to_numeric(spot[open_col], errors="coerce"),
                        "high": pd.to_numeric(spot[high_col], errors="coerce"),
                        "low": pd.to_numeric(spot[low_col], errors="coerce"),
                        "close": pd.to_numeric(spot[close_col], errors="coerce"),
                    }
                ).dropna()
                if frame["timestamp"].dt.tz is None:
                    frame["timestamp"] = frame["timestamp"].dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
                frame = frame.sort_values("timestamp").set_index("timestamp")
                candles_5m = frame.resample("5min").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
                candles_15m = frame.resample("15min").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
                days = sorted({idx.date().isoformat() for idx in candles_5m.index})
                details.update(
                    {
                        "spot_rows": int(len(frame)),
                        "candles_5m": int(len(candles_5m)),
                        "candles_15m": int(len(candles_15m)),
                        "trading_days": len(days),
                        "first_ts": frame.index.min().isoformat() if len(frame) else None,
                        "last_ts": frame.index.max().isoformat() if len(frame) else None,
                    }
                )
                add("At least 50 valid 5-minute candles", len(candles_5m) >= 50, f"{len(candles_5m)} available")
                if to_bool(config.get("use_htf_trend", True)):
                    add("At least 40 valid 15-minute candles", len(candles_15m) >= 40, f"{len(candles_15m)} available")
                add("At least 2 trading days for pivot/recovery", len(days) >= 2, f"{len(days)} days available")
        except Exception as exc:
            add("Spot readiness parse", False, str(exc))

    session = load_json(FYERS_SESSION_FILE, {})
    add("FYERS app credentials saved", bool(session.get("client_id") and session.get("secret_key")), "Needed for login/token refresh")
    add("FYERS access token saved", bool(session.get("access_token")), "Needed before live market data/orders")
    ready = all(item["ok"] for item in checks if item["label"] not in {"FYERS app credentials saved", "FYERS access token saved"})
    return {"ready": ready, "checks": checks, "details": details, "checked_at": now_ist()}


def fyers_client_from_saved_session():
    saved = load_json(FYERS_SESSION_FILE, {})
    client_id = saved.get("client_id")
    access_token = saved.get("access_token")
    if not client_id or not access_token:
        return None, "FYERS access token is not saved. Complete FYERS login first."

    fyersModel, import_error = safe_fyers_import()
    if fyersModel is None:
        return None, f"Install fyers-apiv3 in the backend environment first: {import_error}"

    return fyersModel.FyersModel(client_id=client_id, token=access_token, is_async=False, log_path=""), ""


def extract_option_symbols(optionchain_response: dict) -> list[str]:
    symbols = set()

    def visit(value):
        if isinstance(value, dict):
            symbol = value.get("symbol") or value.get("fyTokenSymbol")
            if isinstance(symbol, str) and "NIFTY" in symbol and (symbol.endswith("CE") or symbol.endswith("PE")):
                symbols.add(symbol)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(optionchain_response)
    return sorted(symbols)


def update_download_job(job_id: str, **updates) -> None:
    with DOWNLOAD_JOBS_LOCK:
        job = DOWNLOAD_JOBS.setdefault(job_id, {})
        job.update(updates)
        job["updated_at"] = now_ist()


def download_nifty_option_history_job(job_id: str, payload: dict) -> None:
    update_download_job(job_id, status="running", started_at=now_ist(), message="Connecting to FYERS.")
    fyers, error = fyers_client_from_saved_session()
    if error:
        update_download_job(job_id, status="failed", error=error)
        return

    try:
        start_date = str(payload.get("start_date") or "").strip()
        end_date = str(payload.get("end_date") or "").strip()
        if not start_date or not end_date:
            lookback_days = max(1, min(365, int(payload.get("lookback_days") or 30)))
            end = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
            start = end - dt.timedelta(days=lookback_days)
            start_date, end_date = start.isoformat(), end.isoformat()

        strike_count = max(1, min(100, int(payload.get("strike_count") or 20)))
        output_dir = FYERS_DOWNLOAD_DIR / "nifty_options_1min"
        output_dir.mkdir(parents=True, exist_ok=True)

        explicit_symbols = payload.get("symbols") or payload.get("symbol_list") or ""
        if isinstance(explicit_symbols, str):
            symbols = [item.strip() for item in explicit_symbols.replace("\n", ",").split(",") if item.strip()]
        elif isinstance(explicit_symbols, list):
            symbols = [str(item).strip() for item in explicit_symbols if str(item).strip()]
        else:
            symbols = []

        if not symbols:
            update_download_job(job_id, message="Fetching NIFTY option chain.")
            chain_response = fyers.optionchain(data={"symbol": "NSE:NIFTY50-INDEX", "strikecount": strike_count, "timestamp": ""})
            symbols = extract_option_symbols(chain_response)
        else:
            chain_response = {"s": "ok", "message": "Using explicit symbols from request."}

        if not symbols:
            update_download_job(
                job_id,
                status="failed",
                error="No NIFTY option symbols were found in FYERS optionchain response.",
                response_preview=chain_response,
            )
            return

        requested_limit = int(payload.get("max_symbols") or 0)
        if requested_limit > 0:
            symbols = symbols[:requested_limit]

        total = len(symbols)
        completed = 0
        failed = 0
        files = []
        failures = []

        for symbol in symbols:
            if DOWNLOAD_JOBS.get(job_id, {}).get("cancel_requested"):
                update_download_job(job_id, status="cancelled", message="Download cancelled by user.")
                return

            safe_symbol = symbol.replace(":", "_").replace("/", "_")
            out_path = output_dir / f"{safe_symbol}_{start_date}_to_{end_date}.csv"
            update_download_job(job_id, message=f"Downloading {symbol}", current_symbol=symbol)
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
                frame = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume"])
                frame["timestamp_ist"] = pd.to_datetime(frame["timestamp"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
                frame.insert(0, "symbol", symbol)
                frame.to_csv(out_path, index=False)
                files.append(str(out_path.relative_to(ROOT)))
                completed += 1
            else:
                failed += 1
                failures.append({"symbol": symbol, "response": response})

            update_download_job(
                job_id,
                total_symbols=total,
                completed_symbols=completed,
                failed_symbols=failed,
                files=files[-20:],
                failures=failures[-10:],
            )
            time.sleep(float(payload.get("request_delay_seconds") or 0.35))

        update_download_job(
            job_id,
            status="completed",
            message="Download completed.",
            total_symbols=total,
            completed_symbols=completed,
            failed_symbols=failed,
            output_dir=str(output_dir.relative_to(ROOT)),
            files=files[-50:],
            failures=failures[-10:],
            finished_at=now_ist(),
        )
    except Exception as exc:
        update_download_job(job_id, status="failed", error=str(exc), finished_at=now_ist())



def apply_exported_backtest_slice(args: argparse.Namespace, cache_root: Path, exported: dict) -> None:
    args.spot_file = exported["spot_file"]
    args.data_dir = exported["data_dir"]
    args.date_cache_dir = str(cache_root / "date_cache")
    args.rebuild_date_cache = True


def prepare_backtest_data_from_sql(args: argparse.Namespace) -> dict:
    data_source = os.environ.get("BACKTEST_DATA_SOURCE", "duckdb").lower()
    if data_source not in {"duckdb", "postgres", "db", "sql"}:
        return {"source": "parquet", "enabled": False}

    cache_root = ROOT / "data" / "db_backtest_cache" / f"{args.start_date}_to_{args.end_date}_{os.getpid()}"
    if data_source == "duckdb":
        import duckdb_market_data as duck_market_db

        duckdb_path = os.environ.get("DUCKDB_DATABASE", str(MARKET_CACHE_CATALOG_DIR / "market_data.duckdb"))
        spot_file = Path(os.environ.get("DUCKDB_SPOT_FILE", str(MARKET_CACHE_SPOT_DIR / "nifty_spot_1min.parquet")))
        options_dir = Path(os.environ.get("DUCKDB_OPTIONS_DIR", str(MARKET_CACHE_OPTIONS_DIR)))
        mode = os.environ.get("DUCKDB_IMPORT_MODE", "views").lower()
        with duck_market_db.connect(duckdb_path) as conn:
            duck_market_db.init_sql_catalog(conn, spot_file, options_dir, mode)
            stats = duck_market_db.db_stats(conn)
            if not stats.get("spot_rows") or not stats.get("option_rows"):
                raise RuntimeError("DuckDB market data is empty. Check DUCKDB_SPOT_FILE and DUCKDB_OPTIONS_DIR.")
            exported = duck_market_db.export_backtest_slice(conn, cache_root, args.start_date, args.end_date)
        apply_exported_backtest_slice(args, cache_root, exported)
        return {"source": "duckdb", "database": duckdb_path, "mode": mode, **exported}

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required when BACKTEST_DATA_SOURCE=postgres.")
    with market_db.connect(database_url) as conn:
        market_db.init_schema(conn)
        stats = market_db.db_stats(conn)
        if not stats.get("spot_rows") or not stats.get("option_rows"):
            raise RuntimeError("PostgreSQL market data is empty. Run: docker compose exec web python scripts/db_market_data.py import --spot-file /app/import_data/processed/nifty_spot_1min.parquet --options-dir /app/import_data/processed/nifty_options_parquet --reset")
        exported = market_db.export_backtest_slice(conn, cache_root, args.start_date, args.end_date)
    apply_exported_backtest_slice(args, cache_root, exported)
    return {"source": "postgres", **exported}


def create_backtest_run_id(prefix: str = "run") -> str:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{prefix}_{stamp}_{secrets.token_hex(4)}"


def build_backtest_response(args: argparse.Namespace, trades: list, payload: dict) -> dict:
    if trades and isinstance(trades[0], dict):
        df = pd.DataFrame(trades)
        wins = int((df["pnl_lot"] > 0).sum()) if "pnl_lot" in df else 0
        month_pnl = pd.Series(dtype=float)
        if "trade_date" in df and "pnl_lot" in df:
            monthly = df.copy()
            monthly["month"] = pd.to_datetime(monthly["trade_date"]).dt.to_period("M")
            month_pnl = monthly.groupby("month")["pnl_lot"].sum()
        summary = {
            "trades": int(len(df)),
            "win_rate": float(wins / len(df)) if len(df) else 0.0,
            "total_pnl_lot": float(df["pnl_lot"].sum()) if "pnl_lot" in df else 0.0,
            "avg_pnl_lot_per_trade": float(df["pnl_lot"].mean()) if "pnl_lot" in df and len(df) else 0.0,
            "best_trade_lot": float(df["pnl_lot"].max()) if "pnl_lot" in df and len(df) else 0.0,
            "worst_trade_lot": float(df["pnl_lot"].min()) if "pnl_lot" in df and len(df) else 0.0,
            "months": int(len(month_pnl)),
            "avg_monthly_pnl_lot": float(month_pnl.mean()) if len(month_pnl) else 0.0,
            "profitable_months": int((month_pnl > 0).sum()) if len(month_pnl) else 0,
            "monthly_pnl": {str(k): float(v) for k, v in month_pnl.items()},
        }
    else:
        summary = bt.summarize(trades)
    details = serialize_trades(trades, lot_size=int(args.lot_size), limit=int(payload.get("preview_limit", 300)))
    return {
        "params": vars(args),
        "data_source": getattr(args, "db_backtest_export", {"source": "unknown"}),
        "summary": summary,
        **details,
    }


def resolve_backtest_data_paths(args: argparse.Namespace) -> None:
    if not Path(args.data_dir).exists():
        candidate_values = [
            os.environ.get("DUCKDB_OPTIONS_DIR", ""),
            "/app/data/market_cache/options_full",
            "/app/import_data/processed/nifty_options_parquet",
        ]
        for candidate_value in candidate_values:
            if not candidate_value:
                continue
            candidate = Path(candidate_value)
            if candidate.exists():
                args.data_dir = str(candidate)
                break
    if not Path(args.spot_file).exists():
        for candidate_value in [
            os.environ.get("DUCKDB_SPOT_FILE", ""),
            "/app/data/market_cache/spot/nifty_spot_1min.parquet",
            "/app/import_data/processed/nifty_spot_1min.parquet",
        ]:
            if not candidate_value:
                continue
            candidate = Path(candidate_value)
            if candidate.exists():
                args.spot_file = str(candidate)
                break
    if hasattr(args, "vix_file") and not Path(args.vix_file).exists():
        import_vix_file = Path("/app/import_data/Indiavix/INDIA VIX_5minute.csv")
        if import_vix_file.exists():
            args.vix_file = str(import_vix_file)


def read_spot_ohlc(spot_file: Path, start: dt.date, end: dt.date) -> pd.DataFrame:
    if spot_file.suffix.lower() in {".parquet", ".pq"}:
        spot = pd.read_parquet(spot_file)
    else:
        spot = pd.read_csv(spot_file)

    lower_cols = {str(col).lower().strip(): col for col in spot.columns}
    ts_col = lower_cols.get("timestamp_ist") or lower_cols.get("timestamp") or lower_cols.get("datetime")
    required = {
        "open": lower_cols.get("open"),
        "high": lower_cols.get("high"),
        "low": lower_cols.get("low"),
        "close": lower_cols.get("close"),
    }
    if not ts_col or not all(required.values()):
        raise ValueError("Spot file must include timestamp_ist/timestamp plus open, high, low, close columns.")

    out = pd.DataFrame(
        {
            "timestamp_ist": pd.to_datetime(spot[ts_col], errors="coerce"),
            "open": pd.to_numeric(spot[required["open"]], errors="coerce"),
            "high": pd.to_numeric(spot[required["high"]], errors="coerce"),
            "low": pd.to_numeric(spot[required["low"]], errors="coerce"),
            "close": pd.to_numeric(spot[required["close"]], errors="coerce"),
        }
    ).dropna()
    if out["timestamp_ist"].dt.tz is None:
        out["timestamp_ist"] = out["timestamp_ist"].dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
    start_ts = pd.Timestamp(start, tz="Asia/Kolkata")
    end_ts = pd.Timestamp(end + dt.timedelta(days=1), tz="Asia/Kolkata")
    return out[(out["timestamp_ist"] >= start_ts) & (out["timestamp_ist"] < end_ts)].sort_values("timestamp_ist")


def build_trade_chart_payload(args: argparse.Namespace, trade: dict) -> dict:
    resolve_backtest_data_paths(args)
    trade_date = dt.date.fromisoformat(str(trade.get("trade_date")))
    warmup_start = trade_date - dt.timedelta(days=10)
    spot = read_spot_ohlc(Path(args.spot_file), warmup_start, trade_date)
    if spot.empty:
        raise ValueError(f"No spot candles available for {trade_date}.")

    ohlc = (
        spot.set_index("timestamp_ist")[["open", "high", "low", "close"]]
        .resample("15min")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
        .dropna()
    )
    day_ohlc = ohlc[ohlc.index.date == trade_date].copy()
    if day_ohlc.empty:
        raise ValueError(f"No 15-minute candles available for {trade_date}.")

    all_ohlc = ohlc.copy()
    all_ohlc["zlema"] = indicator_zlema(all_ohlc["close"], int(args.zlema_length))
    all_ohlc["rsi"] = indicator_rsi(all_ohlc["close"], int(args.rsi_length))
    candle_range = all_ohlc["high"] - all_ohlc["low"]
    body = (all_ohlc["close"] - all_ohlc["open"]).abs()
    all_ohlc["body_ok"] = (candle_range > 0) & ((body / candle_range) >= float(args.min_body_pct))
    day_indicators = all_ohlc[all_ohlc.index.date == trade_date]

    candles = []
    for timestamp, row in day_indicators.iterrows():
        candles.append(
            {
                "time": timestamp.isoformat(),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "zlema": None if pd.isna(row.get("zlema")) else float(row["zlema"]),
                "rsi": None if pd.isna(row.get("rsi")) else float(row["rsi"]),
                "body_ok": bool(row.get("body_ok", False)),
            }
        )

    return {
        "trade": trade,
        "trade_date": trade_date.isoformat(),
        "timeframe": "15min",
        "params": {
            "zlema_length": int(args.zlema_length),
            "rsi_length": int(args.rsi_length),
            "min_body_pct": float(args.min_body_pct),
            "use_htf_trend": bool(args.use_htf_trend),
            "use_pullback": bool(args.use_pullback),
        },
        "markers": {
            "entry_time": trade.get("entry_time"),
            "exit_time": trade.get("exit_time"),
            "entry_price": trade.get("spot_entry"),
            "exit_reason": trade.get("exit_reason"),
        },
        "candles": candles,
    }


def persist_backtest_result(run_id: str, strategy: str, response_payload: dict, parent_run_id: str | None = None) -> dict:
    run_dir = BACKTEST_RESULTS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "run_id": run_id,
        "parent_run_id": parent_run_id,
        "strategy": strategy,
        "saved_at": now_ist(),
        **response_payload,
    }
    (run_dir / "result.json").write_text(json.dumps(record, indent=2))
    trades_preview = response_payload.get("trades_preview") or []
    pd.DataFrame(trades_preview).to_csv(run_dir / "trades_preview.csv", index=False)
    return {
        "run_id": run_id,
        "parent_run_id": parent_run_id,
        "strategy": strategy,
        "result_file": str((run_dir / "result.json").relative_to(ROOT)),
        "trades_preview_file": str((run_dir / "trades_preview.csv").relative_to(ROOT)),
    }


def path_status(path: Path) -> dict:
    exists = path.exists()
    writable = os.access(path, os.W_OK) if exists else os.access(path.parent, os.W_OK)
    return {"path": str(path), "exists": exists, "writable": bool(writable)}


def load_market_cache_manifest() -> dict:
    manifest_path = MARKET_CACHE_CATALOG_DIR / "cache_manifest.json"
    return load_json(manifest_path, {})


def market_cache_status() -> dict:
    manifest_path = MARKET_CACHE_CATALOG_DIR / "cache_manifest.json"
    duckdb_path = Path(os.environ.get("DUCKDB_DATABASE", str(MARKET_CACHE_CATALOG_DIR / "market_data.duckdb")))
    spot_file = Path(os.environ.get("DUCKDB_SPOT_FILE", str(MARKET_CACHE_SPOT_DIR / "nifty_spot_1min.parquet")))
    options_dir = Path(os.environ.get("DUCKDB_OPTIONS_DIR", str(MARKET_CACHE_OPTIONS_DIR)))
    manifest = load_json(manifest_path, {})
    warnings: list[str] = []

    if not manifest_path.exists():
        warnings.append("Market cache manifest is missing.")
    if not spot_file.exists():
        warnings.append("Spot parquet is missing.")
    if not options_dir.exists():
        warnings.append("Options parquet directory is missing.")

    stats: dict = {}
    if spot_file.exists() and options_dir.exists():
        try:
            import duckdb_market_data as duck_market_db

            with duck_market_db.connect(str(duckdb_path)) as conn:
                duck_market_db.init_sql_catalog(conn, spot_file, options_dir, os.environ.get("DUCKDB_IMPORT_MODE", "views").lower())
                stats = duck_market_db.db_stats(conn)
        except Exception as exc:  # pragma: no cover - defensive status endpoint
            warnings.append(f"DuckDB status error: {exc}")

    trade_dates = manifest.get("trade_dates", {}) if isinstance(manifest, dict) else {}
    available_dates = sorted(trade_dates.keys())
    return {
        "ok": not warnings,
        "cache_dir": str(MARKET_CACHE_DIR),
        "manifest": path_status(manifest_path),
        "duckdb": path_status(duckdb_path),
        "spot": path_status(spot_file),
        "options": path_status(options_dir),
        "raw_landing": path_status(MARKET_LANDING_RAW_DIR),
        "quality_reports": path_status(MARKET_CACHE_QUALITY_DIR),
        "backtest_results": path_status(BACKTEST_RESULTS_DIR),
        "date_min": available_dates[0] if available_dates else None,
        "date_max": available_dates[-1] if available_dates else None,
        "trade_dates": len(available_dates),
        "stats": stats,
        "warnings": warnings,
    }


def r2_status() -> dict:
    bucket = os.environ.get("R2_BUCKET", "").strip()
    endpoint = os.environ.get("R2_ENDPOINT", "").strip()
    prefix = os.environ.get("R2_PREFIX", "nifty-market-data").strip()
    access_key = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
    configured = bool(bucket and access_key and secret_key and (endpoint or os.environ.get("R2_ACCOUNT_ID", "").strip()))
    status = {
        "configured": configured,
        "bucket": bucket,
        "endpoint": endpoint or (f"https://{os.environ.get('R2_ACCOUNT_ID', '').strip()}.r2.cloudflarestorage.com" if os.environ.get("R2_ACCOUNT_ID", "").strip() else ""),
        "prefix": prefix,
        "has_access_key": bool(access_key),
        "has_secret_key": bool(secret_key),
        "jobs": list(R2_JOBS.values())[-10:],
    }
    if not configured:
        status["ok"] = False
        status["error"] = "R2 credentials are not fully configured."
        return status
    try:
        client = r2_market_sync.get_client(endpoint)
        client.head_bucket(Bucket=bucket)
        status["ok"] = True
    except Exception as exc:
        status["ok"] = False
        status["error"] = str(exc)
    return status


def trading_readiness() -> dict:
    session = load_json(FYERS_SESSION_FILE, {})
    cache = market_cache_status()
    checks = []

    def add(label: str, ok: bool, detail: str):
        checks.append({"label": label, "ok": bool(ok), "detail": detail})

    add("Trading mode set", trading_mode() in {"paper", "live"}, f"mode={trading_mode()}")
    add("Live feature flag", live_trading_enabled() or trading_mode() != "live", f"LIVE_TRADING_ENABLED={os.environ.get('LIVE_TRADING_ENABLED', 'false')}")
    add("FYERS access token saved", bool(session.get("access_token")), "Required for data/order websockets.")
    add("FYERS client id saved", bool(session.get("client_id")), "Required for broker API usage.")
    add("Market cache ready", cache.get("ok", False), ", ".join(cache.get("warnings", [])) or "DuckDB market cache ready.")
    add("Static IP readiness declared", to_bool(os.environ.get("FYERS_STATIC_IP_READY", False)) or trading_mode() != "live", "Set FYERS_STATIC_IP_READY=true after whitelist verification.")
    add("Redirect URI configured", bool(session.get("redirect_uri") or os.environ.get("FYERS_REDIRECT_URI", "")), "Needed for daily auth flow.")
    return {
        "ready": all(item["ok"] for item in checks),
        "mode": trading_mode(),
        "live_adapter": live_adapter_status(),
        "checks": checks,
        "checked_at": now_ist(),
    }


def update_r2_job(job_id: str, **fields) -> dict | None:
    with R2_JOBS_LOCK:
        job = R2_JOBS.get(job_id)
        if not job:
            return None
        job.update(fields)
        job["updated_at"] = now_ist()
        return job


def run_r2_job(job_id: str, command: str, date_from: str | None, date_to: str | None, dry_run: bool) -> None:
    try:
        cache_root = Path(os.environ.get("MARKET_CACHE_DIR", str(MARKET_CACHE_DIR)))
        bucket = os.environ.get("R2_BUCKET", "").strip()
        endpoint = os.environ.get("R2_ENDPOINT", "").strip()
        prefix = os.environ.get("R2_PREFIX", "nifty-market-data").strip()
        client = r2_market_sync.get_client(endpoint)
        date_from_parsed, date_to_parsed = r2_market_sync.parse_date_filter(date_from, date_to)
        manifest = (
            r2_market_sync.load_or_restore_manifest(client, bucket, prefix, cache_root, dry_run)
            if command == "download"
            else r2_market_sync.load_manifest(cache_root)
        )
        objects = list(r2_market_sync.iter_local_objects(cache_root, manifest, date_from_parsed, date_to_parsed))
        update_r2_job(job_id, status="running", total_objects=len(objects), message=f"Running {command}.")

        if command == "upload":
            result = r2_market_sync.upload_objects(client, bucket, prefix, objects, dry_run)
        elif command == "download":
            result = r2_market_sync.download_selected_objects(client, bucket, prefix, cache_root, manifest, date_from_parsed, date_to_parsed, dry_run)
        elif command == "sync":
            result = {
                "upload": r2_market_sync.upload_objects(client, bucket, prefix, objects, dry_run),
                "verify": r2_market_sync.verify_objects(client, bucket, prefix, objects),
            }
        elif command == "verify":
            result = r2_market_sync.verify_objects(client, bucket, prefix, objects)
        else:
            remote_keys = {item["Key"] for item in r2_market_sync.list_remote_objects(client, bucket, prefix)}
            local_keys = {f"{prefix.rstrip('/')}/{rel_key}" for _, rel_key, _ in objects}
            result = {
                "missing_remote": sorted(local_keys - remote_keys),
                "extra_remote": sorted(remote_keys - local_keys),
            }

        update_r2_job(job_id, status="completed", result=result, finished_at=now_ist(), message=f"{command} completed.")
    except Exception as exc:
        update_r2_job(job_id, status="failed", error=str(exc), finished_at=now_ist(), message=f"{command} failed.")

def run_backtest(args: argparse.Namespace, loader: BacktestDataLoader | None = None):
    if getattr(args, "strategy", "credit_spread") in {"unbiased_iron_condor", "real_options_iron_condor"}:
        resolve_backtest_data_paths(args)
        args.db_backtest_export = {
            "source": "parquet",
            "enabled": True,
            "mode": "real_options_iron_condor" if args.strategy == "real_options_iron_condor" else "unbiased_iron_condor",
            "data_dir": args.data_dir,
        }
        return unbiased_ic.backtest(args)
    if getattr(args, "strategy", "credit_spread") == "weekly_multi_regime":
        import backtest_weekly_multi_regime as weekly
        resolve_backtest_data_paths(args)
        args.db_backtest_export = {"source": "parquet", "enabled": True, "mode": "weekly_multi_regime"}
        return weekly.run_weekly_backtest(args)
    if getattr(args, "strategy", "credit_spread") == "zlema_buy":
        resolve_backtest_data_paths(args)
        args.db_backtest_export = {"source": "parquet", "enabled": True, "mode": "fast_pyarrow"}
        return zbuy.backtest(args)
    if getattr(args, "strategy", "credit_spread") == "option_selling_playbook":
        resolve_backtest_data_paths(args)
        args.db_backtest_export = {"source": "parquet", "enabled": True, "mode": "option_selling_playbook"}
        start_date = dt.date.fromisoformat(args.start_date)
        end_date = dt.date.fromisoformat(args.end_date)
        strategy_spec = {
            "name": str(getattr(args, "option_selling_name", "Iron Fly Defined Risk 09:45 Wing4")),
            "kind": str(getattr(args, "option_selling_kind", "iron_fly")),
            "entry_time": str(getattr(args, "option_selling_entry_time", "09:45")),
            "exit_time": str(getattr(args, "option_selling_exit_time", "15:15")),
            "wing": int(getattr(args, "option_selling_wing", 4)),
            "short_otm": int(getattr(args, "option_selling_short_otm", 3)),
            "long_otm": int(getattr(args, "option_selling_long_otm", 8)),
            "target_pct": float(getattr(args, "option_selling_target_pct", 0.20)),
            "stop_pct": float(getattr(args, "option_selling_stop_pct", 0.50)),
            "min_dte": int(getattr(args, "option_selling_min_dte", 1)),
            "max_dte": int(getattr(args, "option_selling_max_dte", 6)),
            "min_credit": float(getattr(args, "option_selling_min_credit", 0.0)),
            "max_credit": float(getattr(args, "option_selling_max_credit", 0.0)),
            "benchmark_only": bool(getattr(args, "option_selling_benchmark_only", False)),
        }
        with bt.FastParquetBacktestDataLoader(args) as fast_loader:
            spot = fast_loader.load_spot(start_date, end_date)
            raw_rows = playbook.run_strategy(fast_loader, spot, start_date, end_date, strategy_spec, args)
        lot_size = max(1, int(getattr(args, "lot_size", bt.LOT_SIZE_NIFTY)))
        normalized: list[dict] = []
        for row in raw_rows:
            legs = row.get("legs") or []
            short_strikes = [int(leg["strike"]) for leg in legs if str(leg.get("pos")) == "short" and str(leg.get("strike", "")).isdigit()]
            long_strikes = [int(leg["strike"]) for leg in legs if str(leg.get("pos")) == "long" and str(leg.get("strike", "")).isdigit()]
            short_strike = short_strikes[0] if short_strikes else 0
            long_strike = long_strikes[0] if long_strikes else 0
            total_charges = float(row.get("charges", 0.0) or 0.0)
            pnl_lot = float(row.get("pnl", 0.0) or 0.0)
            gross_per_unit = float(row.get("gross_per_unit", 0.0) or 0.0)
            normalized.append(
                {
                    "trade_date": row.get("date"),
                    "side": str(row.get("kind", "option_selling")).upper(),
                    "entry_time": row.get("entry"),
                    "exit_time": row.get("exit"),
                    "expiry": row.get("expiry"),
                    "spot_entry": float(row.get("spot", 0.0) or 0.0),
                    "short_strike": short_strike,
                    "long_strike": long_strike,
                    "short_entry": 0.0,
                    "long_entry": 0.0,
                    "short_exit": 0.0,
                    "long_exit": 0.0,
                    "credit": float(row.get("credit", 0.0) or 0.0),
                    "gross_pnl_per_unit": gross_per_unit,
                    "charges_per_unit": total_charges / lot_size if lot_size else 0.0,
                    "brokerage_total": 0.0,
                    "stt_total": 0.0,
                    "exchange_txn_total": 0.0,
                    "sebi_total": 0.0,
                    "stamp_total": 0.0,
                    "gst_total": 0.0,
                    "total_charges": total_charges,
                    "pnl_per_unit": gross_per_unit - (total_charges / lot_size if lot_size else 0.0),
                    "pnl_lot": pnl_lot,
                    "exit_reason": row.get("reason", "time_exit"),
                    "rolled": False,
                    "roll_count": 0,
                    "breakeven_armed": False,
                }
            )
        return normalized

    fast_credit_enabled = os.environ.get("BACKTEST_CREDIT_FAST_PARQUET", "true").lower() not in {"0", "false", "no"}
    if fast_credit_enabled:
        resolve_backtest_data_paths(args)
        args.db_backtest_export = {"source": "parquet", "enabled": True, "mode": "fast_pyarrow_credit"}
        with bt.FastParquetBacktestDataLoader(args) as fast_loader:
            if args.signal_scope == "spot":
                return bt.backtest_spot_signal(args, loader=fast_loader)
            if args.signal_scope == "all-expiries":
                return bt.backtest_all_expiries_signal(args, loader=fast_loader)
            return bt.backtest_nearest_expiry_signal(args, loader=fast_loader)

    direct_loader_enabled = os.environ.get("BACKTEST_USE_DIRECT_LOADER", "true").lower() not in {"0", "false", "no"}
    data_source = os.environ.get("BACKTEST_DATA_SOURCE", "duckdb").lower()
    if direct_loader_enabled and data_source in {"duckdb", "sql", "db"}:
        args.db_backtest_export = {"source": data_source, "enabled": True, "mode": "direct_loader"}
    else:
        args.db_backtest_export = prepare_backtest_data_from_sql(args)
    if args.signal_scope == "spot":
        return bt.backtest_spot_signal(args, loader=loader)
    if args.signal_scope == "all-expiries":
        return bt.backtest_all_expiries_signal(args, loader=loader)
    return bt.backtest_nearest_expiry_signal(args, loader=loader)


def estimate_trade_capital(trade: dict, lot_size: int) -> float:
    if trade.get("margin_required") is not None:
        return float(trade.get("margin_required", 0.0) or 0.0)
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
    trade_dicts = [t if isinstance(t, dict) else t.__dict__ for t in trades]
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
    return jsonify(
        {
            "ok": True,
            "runtime_dirs": {
                "market_cache": path_status(MARKET_CACHE_DIR),
                "market_cache_catalog": path_status(MARKET_CACHE_CATALOG_DIR),
                "market_cache_spot": path_status(MARKET_CACHE_SPOT_DIR),
                "market_cache_options": path_status(MARKET_CACHE_OPTIONS_DIR),
                "market_cache_quality": path_status(MARKET_CACHE_QUALITY_DIR),
                "market_landing_raw": path_status(MARKET_LANDING_RAW_DIR),
                "backtest_results": path_status(BACKTEST_RESULTS_DIR),
            },
            "market_data": {
                "manifest_exists": (MARKET_CACHE_CATALOG_DIR / "cache_manifest.json").exists(),
                "spot_exists": Path(os.environ.get("DUCKDB_SPOT_FILE", str(MARKET_CACHE_SPOT_DIR / "nifty_spot_1min.parquet"))).exists(),
                "options_exists": Path(os.environ.get("DUCKDB_OPTIONS_DIR", str(MARKET_CACHE_OPTIONS_DIR))).exists(),
                "duckdb_exists": Path(os.environ.get("DUCKDB_DATABASE", str(MARKET_CACHE_CATALOG_DIR / "market_data.duckdb"))).exists(),
            },
        }
    )


@app.get("/api/market-data/status")
def market_data_status():
    return jsonify(market_cache_status())


@app.get("/api/r2/status")
def api_r2_status():
    return jsonify(r2_status())


@app.post("/api/r2/sync")
def api_r2_sync():
    payload = request.get_json(force=True, silent=True) or {}
    command = str(payload.get("command", "sync")).strip().lower()
    if command not in {"upload", "download", "sync", "verify", "list-missing"}:
        return jsonify({"error": "Invalid R2 command."}), 400
    job_id = create_backtest_run_id(f"r2_{command}")
    job = {
        "job_id": job_id,
        "command": command,
        "status": "queued",
        "date_from": payload.get("date_from"),
        "date_to": payload.get("date_to"),
        "dry_run": to_bool(payload.get("dry_run", False)),
        "created_at": now_ist(),
        "updated_at": now_ist(),
        "message": f"Queued {command} job.",
    }
    with R2_JOBS_LOCK:
        R2_JOBS[job_id] = job
    R2_EXECUTOR.submit(run_r2_job, job_id, command, payload.get("date_from"), payload.get("date_to"), job["dry_run"])
    return jsonify(job)


@app.get("/api/r2/jobs/<job_id>")
def api_r2_job(job_id: str):
    with R2_JOBS_LOCK:
        job = R2_JOBS.get(job_id)
        if not job:
            return jsonify({"error": "R2 job not found."}), 404
        return jsonify(job)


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


@app.get("/api/fyers/session")
def fyers_session():
    return jsonify(public_fyers_session())


@app.post("/api/fyers/auth-url")
def fyers_auth_url():
    payload = request.get_json(force=True, silent=True) or {}
    saved = load_json(FYERS_SESSION_FILE, {})
    client_id = str(payload.get("client_id") or saved.get("client_id") or "").strip()
    secret_key = str(payload.get("secret_key") or saved.get("secret_key") or "").strip()
    redirect_uri = str(payload.get("redirect_uri") or saved.get("redirect_uri") or os.environ.get("FYERS_REDIRECT_URI", "")).strip()
    state = str(payload.get("state") or secrets.token_urlsafe(24)).strip()
    if not client_id or not secret_key or not redirect_uri:
        return jsonify({"error": "client_id, secret_key, and redirect_uri are required."}), 400

    fyersModel, import_error = safe_fyers_import()
    if fyersModel is None:
        return jsonify({"error": f"Install fyers-apiv3 in the backend environment first: {import_error}"}), 500

    session_model = fyersModel.SessionModel(
        client_id=client_id,
        redirect_uri=redirect_uri,
        response_type="code",
        state=state,
        secret_key=secret_key,
        grant_type="authorization_code",
    )
    login_url = session_model.generate_authcode()
    current = load_json(FYERS_SESSION_FILE, {})
    current.update(
        {
            "client_id": client_id,
            "secret_key": secret_key,
            "redirect_uri": redirect_uri,
            "state": state,
            "saved_at": now_ist(),
        }
    )
    write_json(FYERS_SESSION_FILE, current)
    return jsonify({"login_url": login_url, "client_id": client_id, "redirect_uri": redirect_uri})


@app.get("/fyers/callback")
def fyers_callback():
    auth_code = str(request.args.get("auth_code") or request.args.get("code") or "").strip()
    callback_state = str(request.args.get("state") or "").strip()
    broker_error = request.args.get("error") or request.args.get("error_description")
    saved = load_json(FYERS_SESSION_FILE, {})
    saved_state = str(saved.get("state") or "").strip()

    if broker_error:
        html = f"""
        <!doctype html>
        <title>FYERS Login Failed</title>
        <h1>FYERS login failed</h1>
        <p>{broker_error}</p>
        <p>You can close this tab and retry from the bot dashboard.</p>
        """
        return make_response(html, 400)

    if not auth_code:
        html = """
        <!doctype html>
        <title>FYERS Callback</title>
        <h1>Missing FYERS auth code</h1>
        <p>The callback URL is configured, but FYERS did not send an auth_code/code parameter.</p>
        """
        return make_response(html, 400)

    if saved_state and callback_state != saved_state:
        html = """
        <!doctype html>
        <title>FYERS Login Blocked</title>
        <h1>FYERS state mismatch</h1>
        <p>This login response did not match the session that generated the login URL. Please generate a fresh FYERS login URL from the dashboard.</p>
        """
        return make_response(html, 400)

    result, status_code = exchange_fyers_auth_code(auth_code, saved)
    if status_code != 200:
        html = f"""
        <!doctype html>
        <title>FYERS Token Exchange Failed</title>
        <h1>FYERS token exchange failed</h1>
        <pre>{json.dumps(result, indent=2)}</pre>
        <p>You can close this tab, generate a fresh login URL, and retry.</p>
        """
        return make_response(html, status_code)

    html = f"""
    <!doctype html>
    <title>FYERS Login Complete</title>
    <h1>FYERS login complete</h1>
    <p>Access token saved: {result["access_token_masked"]}</p>
    <p>You can close this tab and return to the trading bot dashboard.</p>
    """
    return make_response(html, 200)


@app.post("/api/fyers/token")
def fyers_token():
    payload = request.get_json(force=True, silent=True) or {}
    auth_code = str(payload.get("auth_code") or payload.get("code") or "").strip()
    saved = load_json(FYERS_SESSION_FILE, {})
    result, status_code = exchange_fyers_auth_code(auth_code, saved, payload)
    return jsonify(result), status_code


@app.get("/api/buy-bot/status")
def buy_bot_status():
    payload = BUYING_BOT.status()
    payload["fyers_session"] = public_fyers_session()
    return jsonify(payload)


@app.post("/api/buy-bot/config")
def buy_bot_config():
    payload = request.get_json(force=True, silent=True) or {}
    config = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    return jsonify({"config": BUYING_BOT.save_config(config)})


@app.post("/api/buy-bot/start")
def buy_bot_start():
    payload = request.get_json(force=True, silent=True) or {}
    config = payload.get("config") if isinstance(payload.get("config"), dict) else {}
    mode = str(payload.get("mode") or "paper")
    result, status_code = BUYING_BOT.start(mode=mode, config=config)
    return jsonify(result), status_code


@app.post("/api/buy-bot/stop")
def buy_bot_stop():
    return jsonify(BUYING_BOT.stop())


@app.post("/api/buy-bot/readiness")
def buy_bot_readiness():
    payload = request.get_json(force=True, silent=True) or {}
    config = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    return jsonify(build_data_readiness(config))


@app.post("/api/trading/runtime/init-db")
def trading_runtime_init_db():
    init_trading_db()
    return jsonify({"ok": True, "message": "Trading database initialized."})


@app.get("/api/trading/runtime/status")
def trading_runtime_status():
    return jsonify({"runtime": TRADING_RUNTIME.status(), "snapshot": get_runtime_snapshot(limit=25)})


@app.post("/api/trading/runtime/start")
def trading_runtime_start():
    payload = request.get_json(force=True, silent=True) or {}
    mode = str(payload.get("mode") or "paper").strip().lower()
    strategy = str(payload.get("strategy") or "zlema_buy").strip().lower()
    config = payload.get("config") if isinstance(payload.get("config"), dict) else {}
    if "access_token" not in config:
        session = load_json(FYERS_SESSION_FILE, {})
        if session.get("access_token"):
            config = {**config, "access_token": session.get("access_token")}
    return jsonify(TRADING_RUNTIME.start(mode=mode, strategy=strategy, config=config))


@app.post("/api/trading/runtime/stop")
def trading_runtime_stop():
    return jsonify(TRADING_RUNTIME.stop())


@app.post("/api/trading/runtime/paper-intent")
def trading_runtime_paper_intent():
    payload = request.get_json(force=True, silent=True) or {}
    symbol = str(payload.get("symbol") or "").strip()
    side = str(payload.get("side") or "buy").strip().lower()
    quantity = int(payload.get("quantity") or 0)
    price = float(payload.get("price") or 0.0)
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    try:
        result = TRADING_RUNTIME.submit_paper_intent(symbol=symbol, side=side, quantity=quantity, price=price, metadata=metadata)
        return jsonify(result), 200 if result.get("ok") else 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.get("/api/trading/readiness")
def api_trading_readiness():
    return jsonify(trading_readiness())


@app.post("/api/utils/fyers/nifty-options-download")
def start_nifty_options_download():
    payload = request.get_json(force=True, silent=True) or {}
    job_id = secrets.token_urlsafe(12)
    with DOWNLOAD_JOBS_LOCK:
        DOWNLOAD_JOBS[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "message": "Queued NIFTY option download.",
            "created_at": now_ist(),
            "updated_at": now_ist(),
            "total_symbols": 0,
            "completed_symbols": 0,
            "failed_symbols": 0,
            "files": [],
            "failures": [],
        }
    UTILS_EXECUTOR.submit(download_nifty_option_history_job, job_id, payload)
    return jsonify(DOWNLOAD_JOBS[job_id]), 202


@app.get("/api/utils/fyers/nifty-options-download/<job_id>")
def nifty_options_download_status(job_id: str):
    with DOWNLOAD_JOBS_LOCK:
        job = DOWNLOAD_JOBS.get(job_id)
        if not job:
            return jsonify({"error": "Download job not found."}), 404
        return jsonify(job)


@app.post("/api/utils/fyers/nifty-options-download/<job_id>/cancel")
def cancel_nifty_options_download(job_id: str):
    with DOWNLOAD_JOBS_LOCK:
        job = DOWNLOAD_JOBS.get(job_id)
        if not job:
            return jsonify({"error": "Download job not found."}), 404
        job["cancel_requested"] = True
        job["updated_at"] = now_ist()
        return jsonify(job)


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
    args = apply_strategy_payload(build_backtest_args(payload), payload)
    trades = run_backtest(args)
    response_payload = build_backtest_response(args, trades, payload)
    run_meta = persist_backtest_result(create_backtest_run_id("backtest"), getattr(args, "strategy", "credit_spread"), response_payload)
    return jsonify({**response_payload, "run": run_meta})


@app.post("/api/backtest/trade-chart")
def backtest_trade_chart():
    payload = request.get_json(force=True, silent=True) or {}
    params = payload.get("params") if isinstance(payload.get("params"), dict) else payload
    trade = payload.get("trade") if isinstance(payload.get("trade"), dict) else {}
    if not trade:
        return jsonify({"error": "trade is required."}), 400
    try:
        args = apply_strategy_payload(build_backtest_args(params), params)
        return jsonify(build_trade_chart_payload(args, trade))
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/backtest/run-all")
def backtest_run_all():
    payload = request.get_json(force=True, silent=True) or {}
    parent_run_id = create_backtest_run_id("run_all")
    credit_payload = {**payload, "strategy": "credit_spread"}
    zlema_payload = {**payload, "strategy": "zlema_buy"}
    credit_args = apply_strategy_payload(build_backtest_args(credit_payload), credit_payload)
    zlema_args = apply_strategy_payload(build_backtest_args(zlema_payload), zlema_payload)

    config = LoaderConfig(start_date=credit_args.start_date, end_date=credit_args.end_date)
    with BacktestDataLoader(config) as loader:
        credit_trades = run_backtest(credit_args, loader=loader)
        zlema_trades = run_backtest(zlema_args, loader=loader)

    credit_response = build_backtest_response(credit_args, credit_trades, credit_payload)
    zlema_response = build_backtest_response(zlema_args, zlema_trades, zlema_payload)
    credit_run = persist_backtest_result(f"{parent_run_id}_credit_spread", "credit_spread", credit_response, parent_run_id=parent_run_id)
    zlema_run = persist_backtest_result(f"{parent_run_id}_zlema_buy", "zlema_buy", zlema_response, parent_run_id=parent_run_id)

    combined_payload = {
        "parent_run_id": parent_run_id,
        "saved_at": now_ist(),
        "strategies": {
            "credit_spread": {
                "run": credit_run,
                "summary": credit_response["summary"],
                "capital_required": credit_response.get("capital_required", {}),
                "trades_total": credit_response.get("trades_total", 0),
                "charges_total": credit_response.get("charges_total", 0.0),
            },
            "zlema_buy": {
                "run": zlema_run,
                "summary": zlema_response["summary"],
                "capital_required": zlema_response.get("capital_required", {}),
                "trades_total": zlema_response.get("trades_total", 0),
                "charges_total": zlema_response.get("charges_total", 0.0),
            },
        },
        "combined": {
            "total_pnl_lot": float(credit_response["summary"].get("total_pnl_lot", 0.0) + zlema_response["summary"].get("total_pnl_lot", 0.0)),
            "total_trades": int(credit_response.get("trades_total", 0) + zlema_response.get("trades_total", 0)),
            "total_charges": float(credit_response.get("charges_total", 0.0) + zlema_response.get("charges_total", 0.0)),
            "recommended_capital": float(
                max(
                    credit_response.get("capital_required", {}).get("recommended_with_buffer", 0.0),
                    zlema_response.get("capital_required", {}).get("recommended_with_buffer", 0.0),
                )
            ),
        },
    }
    parent_dir = BACKTEST_RESULTS_DIR / parent_run_id
    parent_dir.mkdir(parents=True, exist_ok=True)
    (parent_dir / "run_all_result.json").write_text(json.dumps(combined_payload, indent=2))
    return jsonify(combined_payload)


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
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
