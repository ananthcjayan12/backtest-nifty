from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from new_logic import Nifty50StrategyConfig, StrategyState, latest_trade_plan


def parse_time(value: str, default: dt.time) -> dt.time:
    try:
        return dt.datetime.strptime(str(value), "%H:%M").time()
    except Exception:
        return default


def build_strategy_config(config: dict) -> Nifty50StrategyConfig:
    return Nifty50StrategyConfig(
        trade_side=str(config.get("trade_side", "Both")),
        max_trades_per_day=int(config.get("max_trades_per_day", 2)),
        cooldown_bars=int(config.get("cooldown_bars", 6)),
        morning_start=parse_time(config.get("morning_start", "09:25"), dt.time(9, 25)),
        morning_end=parse_time(config.get("morning_end", "11:45"), dt.time(11, 45)),
        afternoon_start=parse_time(config.get("afternoon_start", "13:00"), dt.time(13, 0)),
        afternoon_end=parse_time(config.get("afternoon_end", "14:45"), dt.time(14, 45)),
        squareoff_start=parse_time(config.get("squareoff_start", "15:00"), dt.time(15, 0)),
        squareoff_end=parse_time(config.get("squareoff_end", "15:15"), dt.time(15, 15)),
        zlema_length=int(config.get("zlema_length", 23)),
        zlema_slope_bars=int(config.get("zlema_slope_bars", 5)),
        min_body_pct=float(config.get("min_body_pct", 0.45)),
        use_pullback=bool(config.get("use_pullback", True)),
        pullback_bars=int(config.get("pullback_bars", 6)),
        use_htf_trend=bool(config.get("use_htf_trend", True)),
        rsi_length=int(config.get("rsi_length", 12)),
        rsi_bull_min=float(config.get("rsi_bull_min", 55)),
        rsi_bull_max=float(config.get("rsi_bull_max", 73)),
        rsi_bear_min=float(config.get("rsi_bear_min", 26)),
        rsi_bear_max=float(config.get("rsi_bear_max", 43)),
        itm_offset=int(config.get("itm_offset", 150)),
        stop_loss_pct=float(config.get("stop_loss_pct", 15)),
        partial_exit_pct=float(config.get("partial_exit_pct", 25)),
        full_target_pct=float(config.get("full_target_pct", 55)),
        sl_change_pct=float(config.get("sl_change_pct", 27)),
    )


@dataclass
class PaperStrategyLoop:
    state: StrategyState = field(default_factory=StrategyState)

    def load_spot_window(self, config: dict) -> pd.DataFrame:
        spot_file = Path(str(config.get("spot_file") or "data/market_cache/spot/nifty_spot_1min.parquet"))
        if not spot_file.exists():
            return pd.DataFrame()
        df = pd.read_parquet(spot_file)
        if "timestamp_ist" not in df.columns:
            return pd.DataFrame()
        ts = pd.to_datetime(df["timestamp_ist"], errors="coerce")
        if getattr(ts.dt, "tz", None) is None:
            ts = ts.dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")
        else:
            ts = ts.dt.tz_convert("Asia/Kolkata")
        out = pd.DataFrame(
            {
                "Open": pd.to_numeric(df["open"], errors="coerce").to_numpy(),
                "High": pd.to_numeric(df["high"], errors="coerce").to_numpy(),
                "Low": pd.to_numeric(df["low"], errors="coerce").to_numpy(),
                "Close": pd.to_numeric(df["close"], errors="coerce").to_numpy(),
            },
            index=ts,
        ).dropna()
        if out.empty:
            return out
        latest_day = out.index.max().date()
        start_day = latest_day - dt.timedelta(days=2)
        out = out[(out.index.date >= start_day) & (out.index.date <= latest_day)]
        return out.resample("5min").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()

    def option_symbol_for_plan(self, plan: dict, config: dict) -> str:
        side = str(plan.get("side", "")).upper()
        explicit = str(config.get(f"paper_option_symbol_{side.lower()}") or "").strip()
        if explicit:
            return explicit
        strike = int(plan.get("strike", 0))
        return f"PAPER:NIFTY:{strike}:{side}"

    def option_price_for_plan(self, plan: dict, config: dict, latest_tick: dict | None) -> float:
        if latest_tick and isinstance(latest_tick, dict):
            for key in ["ltp", "lp", "last_price", "price"]:
                if key in latest_tick and latest_tick[key]:
                    return float(latest_tick[key])
        configured = config.get("paper_option_price")
        if configured:
            return float(configured)
        nifty_price = float(plan.get("nifty_price", 0.0))
        return max(50.0, round(nifty_price * 0.004, 2))

    def evaluate(self, runtime) -> dict | None:
        if not bool(runtime.config.get("enable_strategy_loop", True)):
            return None
        if runtime.strategy != "zlema_buy":
            return None
        spot_window = self.load_spot_window(runtime.config)
        if spot_window.empty or len(spot_window) < 50:
            return None
        cfg = build_strategy_config(runtime.config)
        preview_price = float(runtime.config.get("paper_option_price", 100.0))
        plan = latest_trade_plan(spot_window, option_market_price=preview_price, state=self.state, cfg=cfg)
        if not plan:
            return None
        symbol = self.option_symbol_for_plan(plan, runtime.config)
        latest_tick = runtime.data_ws.latest_tick(symbol)
        option_price = self.option_price_for_plan(plan, runtime.config, latest_tick)
        return {
            "symbol": symbol,
            "side": "buy",
            "quantity": int(runtime.config.get("paper_order_qty") or runtime.config.get("lot_size") or 50),
            "price": option_price,
            "metadata": {"source": "strategy_loop", "plan": plan},
        }
