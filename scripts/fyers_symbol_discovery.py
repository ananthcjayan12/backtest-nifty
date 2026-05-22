#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
LIVE_BOT_DIR = ROOT / "data" / "live_bot"
FYERS_SESSION_FILE = LIVE_BOT_DIR / "fyers_session.json"
OUTPUT_DIR = ROOT / "data" / "market_landing" / "symbol_discovery"
SYMBOL_PATTERN = re.compile(r"(?P<prefix>.*?)(?P<strike>\d+)(?P<option_type>CE|PE)$")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Discover daily NIFTY option symbols for FYERS downloads.")
    parser.add_argument("--trade-date", default=dt.date.today().isoformat())
    parser.add_argument("--strike-range", type=int, default=12, help="Number of strikes above and below ATM to keep per side.")
    parser.add_argument("--output", default="")
    return parser.parse_args()


def load_session() -> dict:
    if not FYERS_SESSION_FILE.exists():
        raise SystemExit(f"Missing FYERS session file: {FYERS_SESSION_FILE}")
    return json.loads(FYERS_SESSION_FILE.read_text())


def fyers_client():
    saved = load_session()
    client_id = saved.get("client_id")
    access_token = saved.get("access_token")
    if not client_id or not access_token:
        raise SystemExit("FYERS client_id/access_token missing. Complete FYERS login first.")
    from fyers_apiv3 import fyersModel

    return fyersModel.FyersModel(client_id=client_id, token=access_token, is_async=False, log_path="")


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


def parse_symbol(symbol: str) -> dict | None:
    match = SYMBOL_PATTERN.search(symbol)
    if not match:
        return None
    strike = int(match.group("strike"))
    option_type = match.group("option_type")
    prefix = match.group("prefix")
    expiry_hint = prefix.rstrip("_")
    return {
        "symbol": symbol,
        "strike": strike,
        "option_type": option_type,
        "expiry_hint": expiry_hint,
    }


def get_spot_reference(fyers) -> float:
    response = fyers.quotes(data={"symbols": "NSE:NIFTY50-INDEX"})
    quote_items = response.get("d") or []
    for item in quote_items:
        values = item.get("v") or {}
        price = values.get("lp") or values.get("prev_close_price") or values.get("prev_close")
        if price:
            return float(price)
    raise SystemExit(f"Could not extract NIFTY spot reference from FYERS quotes response: {response}")


def atm_strike(price: float, step: int = 50) -> int:
    return int(round(price / step) * step)


def discover_symbols(trade_date: str, strike_range: int) -> dict:
    fyers = fyers_client()
    spot = get_spot_reference(fyers)
    chain_response = fyers.optionchain(data={"symbol": "NSE:NIFTY50-INDEX", "strikecount": max(1, strike_range), "timestamp": trade_date})
    raw_symbols = extract_option_symbols(chain_response)
    parsed = [item for item in (parse_symbol(symbol) for symbol in raw_symbols) if item]
    if not parsed:
        raise SystemExit("No NIFTY option symbols discovered from FYERS optionchain response.")

    frame = pd.DataFrame(parsed)
    atm = atm_strike(spot)
    min_strike = atm - (strike_range * 50)
    max_strike = atm + (strike_range * 50)
    frame = frame[(frame["strike"] >= min_strike) & (frame["strike"] <= max_strike)].copy()
    frame = frame.sort_values(["expiry_hint", "option_type", "strike"]).reset_index(drop=True)

    expiries = sorted(frame["expiry_hint"].unique().tolist())
    return {
        "trade_date": trade_date,
        "generated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec="seconds"),
        "underlying": "NSE:NIFTY50-INDEX",
        "spot_reference": spot,
        "atm_strike": atm,
        "strike_step": 50,
        "strike_range": strike_range,
        "expiries": expiries,
        "symbols": frame.to_dict(orient="records"),
        "count": int(len(frame)),
    }


def main() -> None:
    args = parse_args()
    payload = discover_symbols(args.trade_date, args.strike_range)
    output = Path(args.output) if args.output else OUTPUT_DIR / f"nifty_symbols_{args.trade_date}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2))
    print(json.dumps({"output": str(output), "count": payload["count"], "atm_strike": payload["atm_strike"]}, indent=2))


if __name__ == "__main__":
    main()
