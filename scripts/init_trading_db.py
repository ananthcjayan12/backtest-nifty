#!/usr/bin/env python3
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.trading.db import init_trading_db


def main() -> None:
    init_trading_db()
    print(json.dumps({"ok": True, "message": "Trading database schema initialized."}, indent=2))


if __name__ == "__main__":
    main()
