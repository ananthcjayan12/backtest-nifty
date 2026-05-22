from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class RiskDecision:
    allowed: bool
    reason: str
    code: str


@dataclass
class RiskContext:
    mode: str
    quantity: int
    symbol: str
    live_enabled: bool = False
    lot_size: int = 1
    trades_today: int = 0
    max_trades_per_day: int = 2
    open_positions: int = 0
    max_open_positions: int = 2
    realized_pnl_today: float = 0.0
    max_daily_loss: float = 0.0
    market_price: float = 0.0
    tick_age_seconds: float | None = None
    max_tick_age_seconds: float = 120.0
    seconds_since_last_trade: float | None = None
    cooldown_seconds: float = 300.0
    metadata: dict[str, Any] | None = None


def evaluate_intent(*, mode: str, quantity: int, symbol: str, live_enabled: bool = False) -> RiskDecision:
    if mode == "live" and not live_enabled:
        return RiskDecision(False, "Live trading is disabled by feature flag.", "live_disabled")
    if not symbol:
        return RiskDecision(False, "Symbol is required.", "missing_symbol")
    if quantity <= 0:
        return RiskDecision(False, "Quantity must be positive.", "bad_quantity")
    return RiskDecision(True, "Intent approved.", "ok")


def evaluate_context(context: RiskContext) -> RiskDecision:
    base = evaluate_intent(mode=context.mode, quantity=context.quantity, symbol=context.symbol, live_enabled=context.live_enabled)
    if not base.allowed:
        return base
    if context.lot_size > 0 and context.quantity % context.lot_size != 0:
        return RiskDecision(False, f"Quantity must be a multiple of lot size {context.lot_size}.", "bad_lot_size")
    if context.trades_today >= context.max_trades_per_day:
        return RiskDecision(False, "Max trades per day reached.", "max_trades_day")
    if context.open_positions >= context.max_open_positions:
        return RiskDecision(False, "Max open positions reached.", "max_open_positions")
    if context.max_daily_loss > 0 and context.realized_pnl_today <= -abs(context.max_daily_loss):
        return RiskDecision(False, "Daily loss limit reached.", "daily_loss_limit")
    if context.market_price <= 0:
        return RiskDecision(False, "Market price is not valid.", "bad_market_price")
    if context.tick_age_seconds is not None and context.tick_age_seconds > context.max_tick_age_seconds:
        return RiskDecision(False, "Market data is stale.", "stale_market_data")
    if (
        context.seconds_since_last_trade is not None
        and context.cooldown_seconds > 0
        and context.seconds_since_last_trade < context.cooldown_seconds
    ):
        return RiskDecision(False, "Cooldown rule still active.", "cooldown_active")
    return RiskDecision(True, "Intent approved.", "ok")
