from __future__ import annotations

import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"

MARKET_CACHE_DIR = Path(os.environ.get("MARKET_CACHE_DIR", str(DATA_DIR / "market_cache")))
MARKET_CACHE_CATALOG_DIR = MARKET_CACHE_DIR / "catalog"
MARKET_CACHE_SPOT_DIR = MARKET_CACHE_DIR / "spot"
MARKET_CACHE_OPTIONS_DIR = MARKET_CACHE_DIR / "options_full"
MARKET_CACHE_QUALITY_DIR = MARKET_CACHE_DIR / "quality_reports"
MARKET_LANDING_RAW_DIR = DATA_DIR / "market_landing" / "raw"
BACKTEST_RESULTS_DIR = DATA_DIR / "backtest_results"


def required_runtime_directories() -> list[Path]:
    return [
        DATA_DIR,
        MARKET_CACHE_DIR,
        MARKET_CACHE_CATALOG_DIR,
        MARKET_CACHE_SPOT_DIR,
        MARKET_CACHE_OPTIONS_DIR,
        MARKET_CACHE_QUALITY_DIR,
        MARKET_LANDING_RAW_DIR,
        BACKTEST_RESULTS_DIR,
    ]


def ensure_runtime_directories() -> dict[str, str]:
    created: dict[str, str] = {}
    for path in required_runtime_directories():
        path.mkdir(parents=True, exist_ok=True)
        created[path.name] = str(path)
    return created
