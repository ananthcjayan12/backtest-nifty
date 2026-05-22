from __future__ import annotations

import os


def live_trading_enabled() -> bool:
    return os.environ.get("LIVE_TRADING_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def trading_mode() -> str:
    return os.environ.get("TRADING_MODE", "paper").strip().lower()
