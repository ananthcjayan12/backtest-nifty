from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from typing import Literal

import pandas as pd


OptionSide = Literal["CE", "PE"]


@dataclass(frozen=True)
class Nifty50StrategyConfig:
    trade_side: str = "Both"
    max_trades_per_day: int = 2
    cooldown_bars: int = 6

    morning_start: time = time(9, 25)
    morning_end: time = time(11, 45)
    afternoon_start: time = time(13, 0)
    afternoon_end: time = time(14, 45)
    squareoff_start: time = time(15, 0)
    squareoff_end: time = time(15, 15)

    zlema_length: int = 23
    zlema_slope_bars: int = 5
    min_body_pct: float = 0.45
    use_pullback: bool = True
    pullback_bars: int = 6
    use_htf_trend: bool = True

    rsi_length: int = 12
    rsi_bull_min: float = 55.0
    rsi_bull_max: float = 73.0
    rsi_bear_max: float = 43.0
    rsi_bear_min: float = 26.0

    strike_step: int = 50
    strike_selection: str = "ITM"
    strike_offset_points: int = 150

    stop_loss_pct: float = 15.0
    partial_exit_pct: float = 25.0
    full_target_pct: float = 55.0
    sl_change_pct: float = 27.0


@dataclass
class StrategyState:
    date: str | None = None
    trades_today: int = 0
    last_signal_bar: int = -10_000
    last_signal_time: pd.Timestamp | None = None


def ema(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(span=length, adjust=False, min_periods=length).mean()


def zlema(close: pd.Series, length: int) -> pd.Series:
    lag = int((length - 1) / 2)
    return ema(close + (close - close.shift(lag)), length)


def rsi(close: pd.Series, length: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    avg_loss = loss.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    rs = avg_gain / avg_loss.replace(0, pd.NA)
    return 100 - (100 / (1 + rs))


def in_window(current: time, start: time, end: time) -> bool:
    return start <= current <= end


def in_entry_window(current: time, cfg: Nifty50StrategyConfig) -> bool:
    return in_window(current, cfg.morning_start, cfg.morning_end) or in_window(
        current, cfg.afternoon_start, cfg.afternoon_end
    )


def in_squareoff_window(current: time, cfg: Nifty50StrategyConfig) -> bool:
    return in_window(current, cfg.squareoff_start, cfg.squareoff_end)


def atm_strike(nifty_price: float, step: int = 50) -> int:
    return int(round(nifty_price / step) * step)


def resolve_option_strike(nifty_price: float, side: OptionSide, cfg: Nifty50StrategyConfig) -> int:
    atm = atm_strike(nifty_price, cfg.strike_step)
    mode = str(getattr(cfg, "strike_selection", "ITM")).strip().upper()
    offset = int(getattr(cfg, "strike_offset_points", 150))
    if mode == "ATM":
        return atm
    if mode == "OTM":
        return atm + offset if side == "CE" else atm - offset
    return atm - offset if side == "CE" else atm + offset


def option_risk_levels(option_entry_price: float, cfg: Nifty50StrategyConfig) -> dict[str, float]:
    return {
        "entry": round(option_entry_price, 2),
        "stop_loss": round(option_entry_price * (1 - cfg.stop_loss_pct / 100), 2),
        "partial_exit": round(option_entry_price * (1 + cfg.partial_exit_pct / 100), 2),
        "full_target": round(option_entry_price * (1 + cfg.full_target_pct / 100), 2),
        "change_sl_after": round(option_entry_price * (1 + cfg.sl_change_pct / 100), 2),
    }


def prepare_nifty_signals(df: pd.DataFrame, cfg: Nifty50StrategyConfig) -> pd.DataFrame:
    required = {"Open", "High", "Low", "Close"}
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")

    out = df.copy()
    if not isinstance(out.index, pd.DatetimeIndex):
        raise ValueError("DataFrame index must be a DatetimeIndex.")

    out["ZLEMA"] = zlema(out["Close"], cfg.zlema_length)
    out["Z_Slope_Up"] = out["ZLEMA"] > out["ZLEMA"].shift(cfg.zlema_slope_bars)
    out["Z_Slope_Dn"] = out["ZLEMA"] < out["ZLEMA"].shift(cfg.zlema_slope_bars)
    out["RSI"] = rsi(out["Close"], cfg.rsi_length)

    candle_range = out["High"] - out["Low"]
    candle_body = (out["Close"] - out["Open"]).abs()
    out["Body_Ok"] = (candle_range > 0) & ((candle_body / candle_range) >= cfg.min_body_pct)

    touched_up = out["Low"] <= out["ZLEMA"]
    touched_dn = out["High"] >= out["ZLEMA"]
    out["Touched_Up"] = touched_up.rolling(cfg.pullback_bars + 1, min_periods=1).max().astype(bool)
    out["Touched_Dn"] = touched_dn.rolling(cfg.pullback_bars + 1, min_periods=1).max().astype(bool)

    htf = out.resample("15min", label="right", closed="right").agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    )
    htf["HTF_ZLEMA"] = zlema(htf["Close"], cfg.zlema_length)
    htf_values = htf[["Close", "HTF_ZLEMA"]].rename(columns={"Close": "HTF_Close"})
    out = out.join(htf_values.reindex(out.index, method="ffill"))
    out["HTF_Bullish"] = out["HTF_Close"] > out["HTF_ZLEMA"]
    out["HTF_Bearish"] = out["HTF_Close"] < out["HTF_ZLEMA"]

    ce_base = (
        out["Z_Slope_Up"]
        & (out["Close"] > out["ZLEMA"])
        & (out["Close"] > out["Open"])
        & out["Body_Ok"]
        & (out["RSI"] >= cfg.rsi_bull_min)
        & (out["RSI"] <= cfg.rsi_bull_max)
    )
    pe_base = (
        out["Z_Slope_Dn"]
        & (out["Close"] < out["ZLEMA"])
        & (out["Close"] < out["Open"])
        & out["Body_Ok"]
        & (out["RSI"] <= cfg.rsi_bear_max)
        & (out["RSI"] >= cfg.rsi_bear_min)
    )

    ce_ready = ce_base & out["Touched_Up"] if cfg.use_pullback else ce_base
    pe_ready = pe_base & out["Touched_Dn"] if cfg.use_pullback else pe_base

    out["CE_Signal"] = ce_ready & out["HTF_Bullish"] if cfg.use_htf_trend else ce_ready
    out["PE_Signal"] = pe_ready & out["HTF_Bearish"] if cfg.use_htf_trend else pe_ready
    return out.dropna().copy()


def latest_trade_plan(
    nifty_df: pd.DataFrame,
    option_market_price: float,
    state: StrategyState | None = None,
    cfg: Nifty50StrategyConfig | None = None,
) -> dict | None:
    cfg = cfg or Nifty50StrategyConfig()
    state = state or StrategyState()
    signals = prepare_nifty_signals(nifty_df, cfg)
    if signals.empty:
        return None

    row = signals.iloc[-1]
    stamp = signals.index[-1]
    today_key = stamp.strftime("%Y-%m-%d")

    if state.date != today_key:
        state.date = today_key
        state.trades_today = 0
        state.last_signal_bar = -10_000
        state.last_signal_time = None

    bar_index = len(signals) - 1
    current_time = stamp.time()

    if state.last_signal_time == stamp:
        return None
    if state.trades_today >= cfg.max_trades_per_day:
        return None
    if (bar_index - state.last_signal_bar) <= cfg.cooldown_bars:
        return None
    if not in_entry_window(current_time, cfg):
        return None
    if in_squareoff_window(current_time, cfg):
        return None

    side: OptionSide | None = None
    ce_allowed = cfg.trade_side in {"Both", "CE only"}
    pe_allowed = cfg.trade_side in {"Both", "PE only"}

    if bool(row["CE_Signal"]) and ce_allowed:
        side = "CE"
    elif bool(row["PE_Signal"]) and pe_allowed:
        side = "PE"

    if side is None:
        return None

    nifty_price = float(row["Close"])
    strike = resolve_option_strike(nifty_price, side, cfg)

    state.trades_today += 1
    state.last_signal_bar = bar_index
    state.last_signal_time = stamp

    return {
        "signal": f"NIFTY {side} BUY",
        "time": stamp,
        "nifty_price": round(nifty_price, 2),
        "option": f"NIFTY {strike} {side}",
        "side": side,
        "strike": strike,
        "entry_type": "MARKET",
        "risk": option_risk_levels(option_market_price, cfg),
    }


if __name__ == "__main__":
    # Replace this sample with your real 5-minute NIFTY OHLC data.
    data = pd.DataFrame(
        {
            "Open": [23600, 23610, 23620, 23635, 23655, 23670],
            "High": [23620, 23630, 23645, 23665, 23685, 23700],
            "Low": [23590, 23600, 23610, 23625, 23645, 23660],
            "Close": [23610, 23620, 23635, 23655, 23670, 23690],
        },
        index=pd.date_range("2026-05-20 09:25", periods=6, freq="5min"),
    )

    plan = latest_trade_plan(data, option_market_price=100)
    print(plan)
