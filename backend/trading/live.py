from __future__ import annotations

from .auth import live_trading_enabled


def ensure_live_allowed() -> None:
    if not live_trading_enabled():
        raise RuntimeError("Live trading is disabled. Set LIVE_TRADING_ENABLED=true explicitly to enable it.")


def live_adapter_status() -> dict:
    return {
        "enabled": live_trading_enabled(),
        "mode_supported": False,
        "message": "Live adapter remains locked behind the feature flag and readiness checks.",
    }
