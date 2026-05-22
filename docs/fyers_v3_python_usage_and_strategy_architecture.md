# FYERS API v3 Python Usage And Strategy Architecture

This document is a practical implementation guide for using FYERS API v3 from Python in this repository, then wiring it into the two NIFTY strategies already documented here:

- `docs/nifty_zlema_option_buy_algo_strategy.md`
- `docs/nifty_credit_spread_algo_strategy.md`

Sources checked on 2026-05-20:

- FYERS API docs route requested by the user: `https://myapi.fyers.in/docsv3`
- Official Python package: `https://pypi.org/project/fyers-apiv3/`
- Official sample code: `https://github.com/FyersDev/fyers-api-sample-code/tree/sample_v3/v3/python`
- FYERS support pages for API v3 changes and samples: `https://support.fyers.in/portal/en/kb/fyers-api-integrations/fyers-api/api-v3`

Note: `https://myapi.fyers.in/docsv3` is currently served as a client-side route from the FYERS API app. Direct static fetches of `/docsv3` returned a 404 object response, so this guide uses the official Python package and FYERS sample-code repository as the executable reference.

## Installation

```bash
pip install fyers-apiv3
```

As of 2026-05-20, the latest PyPI version observed is `3.1.12`.

## Imports

```python
from fyers_apiv3 import fyersModel
from fyers_apiv3.FyersWebsocket import data_ws, order_ws
from fyers_apiv3.FyersWebsocket.tbt_ws import FyersTbtSocket, SubscriptionModes
```

## Authentication Flow

FYERS v3 uses an auth-code flow. Create an app in the FYERS API dashboard first, then use the same `client_id`, `secret_key`, and `redirect_uri` in Python.

```python
from fyers_apiv3 import fyersModel
import webbrowser

client_id = "APP_ID-100"
secret_key = "APP_SECRET"
redirect_uri = "https://your-redirect-url.example/callback"

session = fyersModel.SessionModel(
    client_id=client_id,
    redirect_uri=redirect_uri,
    response_type="code",
    state="state",
    secret_key=secret_key,
    grant_type="authorization_code",
)

login_url = session.generate_authcode()
webbrowser.open(login_url, new=1)
```

After login, FYERS redirects to your redirect URL with an `auth_code`. Exchange it for an access token:

```python
auth_code = "PASTE_AUTH_CODE_FROM_REDIRECT_URL"
session.set_token(auth_code)
response = session.generate_token()

access_token = response["access_token"]
```

Create the REST client:

```python
fyers = fyersModel.FyersModel(
    client_id=client_id,
    token=access_token,
    is_async=False,
    log_path="",
)
```

For websocket clients, FYERS samples use this token format:

```python
socket_access_token = f"{client_id}:{access_token}"
```

## Client Modes

The REST client supports synchronous and asynchronous modes.

```python
sync_fyers = fyersModel.FyersModel(client_id=client_id, token=access_token, is_async=False, log_path="")
async_fyers = fyersModel.FyersModel(client_id=client_id, token=access_token, is_async=True, log_path="")
```

For this repo's first live-trading version, prefer `is_async=False` for order placement and use websockets for live data. The simpler execution path is easier to audit during paper trading.

## Common Constants

Order side:

```text
1  = Buy
-1 = Sell
```

Order type:

```text
1 = Limit
2 = Market
3 = Stop market / SL-M
4 = Stop limit / SL-L
```

Common product types:

```text
INTRADAY
MARGIN
CNC
CO
BO
```

Common validity values:

```text
DAY
IOC
```

## Account APIs

### Profile

```python
response = fyers.get_profile()
```

Use this at startup to verify credentials and log the active FYERS account.

### Funds

```python
response = fyers.funds()
```

Use this before strategy enablement to check available margin and available cash.

### Holdings

```python
response = fyers.holdings()
```

Mostly relevant for equity holdings, but useful for complete account reconciliation.

## Transaction Information APIs

### Tradebook

```python
response = fyers.tradebook()
```

Use this for end-of-day reconciliation and fill verification.

### Orderbook

```python
response = fyers.orderbook()
```

Fetch all orders for the day.

### Orderbook By ID

```python
response = fyers.orderbook(data={"id": "ORDER_ID"})
```

Use this after placing an order to confirm status, average fill price, and filled quantity.

### Positions

```python
response = fyers.positions()
```

Use this for startup recovery, intraday reconciliation, and emergency square-off checks.

### Order History

```python
response = fyers.orderhistory(data={"id": "ORDER_ID"})
```

Use this when debugging order lifecycle issues.

### Trade History

```python
response = fyers.tradehistory(data={
    "symbol": "NSE:SBIN-EQ",
    "from_date": "2026-05-01",
    "to_date": "2026-05-20",
})
```

Exact filters can vary by account/API version. Keep this as a reconciliation-only path, not a live trading dependency.

## Market Data APIs

### Quotes

```python
response = fyers.quotes(data={
    "symbols": "NSE:SBIN-EQ,NSE:NIFTY50-INDEX"
})
```

Use quotes for startup sanity checks and fallback LTP checks. For live strategy signals, prefer websocket ticks converted to candles.

### Historical Candles

```python
response = fyers.history(data={
    "symbol": "NSE:SBIN-EQ",
    "resolution": "5",
    "date_format": "1",
    "range_from": "2026-05-01",
    "range_to": "2026-05-20",
    "cont_flag": "1",
})
```

Common `resolution` examples:

```text
1, 2, 3, 5, 10, 15, 30, 60, 120, 240, D
```

For this repo:

- Use `NSE:NIFTY50-INDEX` or the accepted FYERS NIFTY index symbol for spot candles.
- Use `1` minute data for option execution simulation and recovery snapshots when websocket ticks are unavailable.
- Use `5` minute candles for strategy signals.
- Use `15` minute candles for the ZLEMA higher-timeframe filter.

### Market Depth

```python
response = fyers.depth(data={
    "symbol": "NSE:SBIN-EQ",
    "ohlcv_flag": "1",
})
```

Use this before order entry to reject illiquid options with poor bid-ask spread or low depth.

### Option Chain

```python
response = fyers.optionchain(data={
    "symbol": "NSE:NIFTY50-INDEX",
    "strikecount": 20,
    "timestamp": "",
})
```

Use option-chain data to discover available strikes, expiry contracts, and tradable symbols. Do not hardcode option symbols for production except as a fallback; generate and validate them every morning.

### Market Status

```python
response = fyers.market_status()
```

Use this at startup and before order placement to avoid sending orders when the exchange segment is closed.

## Data Sufficiency For Our Indicators

Short answer: FYERS API v3 is enough for live trading indicators if we preload historical candles before market open and then continue with websocket ticks. It is not enough by itself for full historical expired option-chain reconstruction, because FYERS states that the Options Chain view exposes active expiries only after contracts expire. For live trading, that is acceptable because we only need the current active weekly expiry and selected live option legs.

### FYERS Data Capabilities We Depend On

Based on FYERS support documentation and the official Python SDK:

```text
History API: historical OHLCV candles, not a real-time feed
Quotes API: real-time snapshots, up to 50 symbols per request according to FYERS support
Data websocket SymbolUpdate: real-time OHLCV and market fields
Data websocket DepthUpdate: real-time bid/ask depth
Data websocket subscription cap: 5000 unique symbols per API key according to FYERS support
Option Chain API: active/live expiries for strike discovery
Order websocket: order, trade, position, and general updates
```

For our two strategies, the 5000-symbol websocket cap is comfortably enough. We only need:

```text
1 NIFTY spot/index or NIFTY futures symbol
2 to 6 currently relevant option symbols for selected strikes
Optional nearby strikes for pre-entry monitoring
```

Even with a wider watchlist around ATM, we should remain far below the limit.

### Indicator Warm-Up Requirements

The live engine must not calculate signals using only candles collected after market open. Some indicators need previous-session warm-up data.

| Strategy | Indicator | Timeframe | Minimum Theoretical Bars | Recommended Startup Load |
|---|---:|---:|---:|---:|
| ZLEMA option buy | ZLEMA(23) | 5-minute | 34 bars before first valid ZLEMA | 10 trading days of 1-minute or 5-minute spot candles |
| ZLEMA option buy | ZLEMA slope lookback 5 | 5-minute | 39 bars before first slope-valid signal | 10 trading days |
| ZLEMA option buy | RSI(12) | 5-minute | about 12-13 bars | covered by 10 trading days |
| ZLEMA option buy | Pullback lookback 6 | 5-minute | 7 bars after ZLEMA is valid | covered by 10 trading days |
| ZLEMA option buy | HTF ZLEMA(23) | 15-minute | 34 bars, about 510 market minutes | 10 trading days |
| Credit spread | Previous-day pivot | Daily from intraday OHLC | previous complete trading day | 10 trading days |
| Credit spread | EMA(20) | 5-minute, current day | 20 same-day bars preferred | enough by about 11:10, but current backtest uses EWM from day start |
| Credit spread | VWAP/proxy | 5-minute, current day | starts from first candle | same-day live candles plus previous-day data |

Important nuance: the ZLEMA higher-timeframe filter uses 15-minute candles. A single Indian trading day has roughly 25 closed 15-minute candles, so a 23-length ZLEMA with lag cannot fully warm up from only today's session. The live engine should therefore preload previous trading days before enabling ZLEMA signals.

### Startup Historical Load

At startup, fetch NIFTY spot/index or NIFTY futures candles before subscribing to live ticks:

```python
history = fyers.history(data={
    "symbol": "NSE:NIFTY50-INDEX",
    "resolution": "1",
    "date_format": "1",
    "range_from": "YYYY-MM-DD",   # at least 10 trading days before today
    "range_to": "YYYY-MM-DD",     # today
    "cont_flag": "1",
})
```

Then:

```text
1-minute historical candles
  -> build 5-minute candles for both strategies
  -> build 15-minute candles for ZLEMA HTF confirmation
  -> append websocket ticks into today's 1-minute candle
  -> evaluate signals only when a 5-minute candle is closed
```

Recommended startup rule:

```text
Load at least 10 trading days of NIFTY spot/futures 1-minute candles.
Require at least 50 completed 5-minute candles before ZLEMA signals are allowed.
Require at least 40 completed 15-minute candles before HTF ZLEMA signals are allowed.
Require previous trading day OHLC before credit-spread signals are allowed.
```

The `10 trading days` buffer is intentionally larger than the strict math. It protects us from market holidays, missing candles, half sessions, API gaps, and restarts.

### Live Data Continuation

After warm-up, use the data websocket as the live source:

```text
NIFTY SymbolUpdate stream
  -> tick normalizer
  -> 1-minute candle builder
  -> 5-minute resampler
  -> 15-minute resampler
  -> strategy signal engines
```

Use REST history only for:

```text
startup warm-up
restart recovery
websocket gap repair
end-of-day reconciliation
```

Do not use the History API as the primary live feed. FYERS support states that the History API is for historical data, while real-time data should come from websocket/quotes.

### Option Data Sufficiency

For live entries and exits we need active option data only:

```text
Option chain: discover active weekly expiry and tradable strikes
Quotes/depth: validate entry price, bid-ask spread, and available liquidity
Data websocket: track selected option LTP/OHLCV during open trade
Order websocket: confirm actual fill prices and quantities
```

This is enough for live trading both strategies because:

```text
ZLEMA option buy needs only the selected ITM CE or PE after signal.
Credit spread needs only the selected short leg and long hedge leg after signal.
```

It is not enough for rebuilding old option chains after expiry. If we need historical expired option-chain analytics such as old OI/IV surfaces, use NSE archives or our own daily stored option-chain snapshots.

### Data Quality Gates Before Enabling Signals

The live process should block trading unless all checks pass:

```text
Historical warm-up loaded successfully
At least 50 valid 5-minute NIFTY candles available
At least 40 valid 15-minute NIFTY candles available if HTF filter is enabled
Previous trading day OHLC available for pivot
Current active weekly option chain loaded
Selected option symbols resolve successfully
NIFTY websocket has received a fresh tick within the last 10 seconds
Option quotes/depth are fresh before entry
Order websocket is connected
Journal/database writes are healthy
```

If any check fails:

```text
Do not open new positions.
If a position is already open, switch to defensive monitoring using quotes plus orderbook.
If live price cannot be trusted, flatten the position and lock trading for the day.
```

### Data Storage We Should Add

To make sure we are not dependent on external history during restarts or future backtests, store these locally every trading day:

```text
NIFTY 1-minute candles
NIFTY 5-minute candles generated by our engine
NIFTY 15-minute candles generated by our engine
Morning option-chain snapshot for active weekly expiry
Every quote/depth snapshot used for entry decisions
All selected option ticks while a strategy position is open
Orderbook, tradebook, positions, and fills
```

This gives us enough data for:

```text
live signal calculation
post-trade debugging
forward-test validation
future replay of our own live sessions
```

## Order Placement APIs

### Single Order

```python
order = {
    "symbol": "NSE:SBIN-EQ",
    "qty": 1,
    "type": 2,
    "side": 1,
    "productType": "INTRADAY",
    "limitPrice": 0,
    "stopPrice": 0,
    "validity": "DAY",
    "disclosedQty": 0,
    "offlineOrder": False,
    "stopLoss": 0,
    "takeProfit": 0,
    "isSliceOrder": False,
}

response = fyers.place_order(order)
```

For live NIFTY options, prefer controlled limit orders where possible. Market orders are simpler but can damage both strategies during wide-spread periods.

### Basket Orders

```python
orders = [
    {
        "symbol": "NSE:SBIN-EQ",
        "qty": 1,
        "type": 2,
        "side": 1,
        "productType": "INTRADAY",
        "limitPrice": 0,
        "stopPrice": 0,
        "validity": "DAY",
        "disclosedQty": 0,
        "offlineOrder": False,
    },
    {
        "symbol": "NSE:IDEA-EQ",
        "qty": 1,
        "type": 2,
        "side": 1,
        "productType": "INTRADAY",
        "limitPrice": 0,
        "stopPrice": 0,
        "validity": "DAY",
        "disclosedQty": 0,
        "offlineOrder": False,
    },
]

response = fyers.place_basket_orders(orders)
```

FYERS sample comments state basket size can be up to 10 orders. For the credit spread, use basket orders for the two legs only if the API behavior and partial-fill handling have been paper-tested. Otherwise place hedge first, then short leg, with a strict failure rollback.

### Multileg Order

```python
multileg = {
    "orderTag": "credit_spread_entry",
    "productType": "MARGIN",
    "offlineOrder": False,
    "orderType": "2L",
    "validity": "IOC",
    "legs": {
        "leg1": {
            "symbol": "NSE:NIFTY26MAY23850PE",
            "qty": 65,
            "side": -1,
            "type": 1,
            "limitPrice": 100.0,
        },
        "leg2": {
            "symbol": "NSE:NIFTY26MAY23600PE",
            "qty": 65,
            "side": 1,
            "type": 1,
            "limitPrice": 45.0,
        },
    },
}

response = fyers.place_multileg_order(multileg)
```

Use this only after confirming FYERS accepts the exact NIFTY option symbols and product type for the account. Multileg behavior is attractive for spreads, but the first deployment should still reconcile both legs from order and trade websockets.

## Order Management APIs

### Modify Order

```python
response = fyers.modify_order(data={
    "id": "ORDER_ID",
    "type": 1,
    "limitPrice": 101.5,
    "qty": 65,
})
```

### Modify Basket Orders

```python
response = fyers.modify_basket_orders(data=[
    {"id": "ORDER_ID_1", "type": 1, "limitPrice": 101.5, "qty": 65},
    {"id": "ORDER_ID_2", "type": 1, "limitPrice": 44.5, "qty": 65},
])
```

### Cancel Order

```python
response = fyers.cancel_order(data={"id": "ORDER_ID"})
```

### Cancel Basket Orders

```python
response = fyers.cancel_basket_orders(data=[
    {"id": "ORDER_ID_1"},
    {"id": "ORDER_ID_2"},
])
```

### Exit Positions

Exit all positions:

```python
response = fyers.exit_positions(data={})
```

Exit one position by ID:

```python
response = fyers.exit_positions(data={
    "id": "NSE:SBIN-EQ-INTRADAY"
})
```

For our live algo, `exit_positions({})` is an emergency-only kill switch. Normal exits should send explicit closing orders for known strategy legs.

### Convert Position

```python
response = fyers.convert_position(data={
    "symbol": "NSE:SBIN-EQ",
    "positionSide": 1,
    "convertQty": 1,
    "convertFrom": "INTRADAY",
    "convertTo": "CNC",
})
```

Not expected for the two intraday NIFTY strategies, because overnight holding is disallowed.

## GTT, Alerts, Smart Orders, And Smart Exit

The installed `fyers-apiv3` package also exposes these methods:

```text
place_gtt_order(data)
modify_gtt_order(data)
cancel_gtt_order(data)
gtt_orderbook(data=None)
create_alert(data)
get_alert(data)
update_alert(data)
delete_alert(data)
toggle_alert(data)
create_smart_order_step(data)
create_smart_order_limit(data)
create_smart_order_trail(data)
create_smart_order_sip(data)
modify_smart_order(data)
cancel_smart_order(data)
pause_smart_order(data)
resume_smart_order(data)
smart_orderbook_with_filter(data)
create_smartexit_trigger(data)
get_smartexit_triggers(data)
update_smartexit_trigger(data)
activate_deactivate_smartexit_trigger(data)
```

These are not required for the first production design. Keep exits and risk logic inside our own strategy engine so the backtest and live behavior remain explainable.

## Data Websocket Usage

The data websocket provides live market updates.

```python
from fyers_apiv3.FyersWebsocket import data_ws

def onmessage(message):
    print("data", message)

def onerror(message):
    print("data error", message)

def onclose(message):
    print("data closed", message)

def onopen():
    fyers_data.subscribe(
        symbols=["NSE:NIFTY50-INDEX"],
        data_type="SymbolUpdate",
    )
    fyers_data.keep_running()

fyers_data = data_ws.FyersDataSocket(
    access_token=socket_access_token,
    log_path="",
    litemode=False,
    write_to_file=False,
    reconnect=True,
    on_connect=onopen,
    on_close=onclose,
    on_error=onerror,
    on_message=onmessage,
)

fyers_data.connect()
```

Supported sample data types:

```text
SymbolUpdate
DepthUpdate
```

The official package also has lite mode:

```python
fyers_data = data_ws.FyersDataSocket(
    access_token=socket_access_token,
    litemode=True,
    reconnect=True,
    on_message=onmessage,
)
```

For this repo:

- Subscribe to NIFTY index or futures for signal candles.
- Subscribe to selected option symbols only after strike selection.
- Use `DepthUpdate` for entry-time liquidity validation where needed.
- Keep a REST quote fallback for websocket gaps.

## Order Websocket Usage

The order websocket gives live order, trade, position, and general updates.

```python
from fyers_apiv3.FyersWebsocket import order_ws

def on_order(message):
    print("order", message)

def on_trade(message):
    print("trade", message)

def on_position(message):
    print("position", message)

def on_general(message):
    print("general", message)

def on_error(message):
    print("order socket error", message)

def on_close(message):
    print("order socket closed", message)

def on_open():
    fyers_order.subscribe(data_type="OnOrders,OnTrades,OnPositions,OnGeneral")
    fyers_order.keep_running()

fyers_order = order_ws.FyersOrderSocket(
    access_token=socket_access_token,
    write_to_file=False,
    log_path="",
    on_connect=on_open,
    on_close=on_close,
    on_error=on_error,
    on_general=on_general,
    on_orders=on_order,
    on_positions=on_position,
    on_trades=on_trade,
)

fyers_order.connect()
```

Supported sample subscription types:

```text
OnOrders
OnTrades
OnPositions
OnGeneral
```

For both strategies, this socket is mandatory for live trading because order placement response alone is not enough. The strategy state should advance only after fills are confirmed.

## TBT Depth Websocket Usage

The package includes a tick-by-tick depth socket for depth mode.

```python
from fyers_apiv3.FyersWebsocket.tbt_ws import FyersTbtSocket, SubscriptionModes

def on_depth_update(ticker, message):
    print("depth", ticker, message)

def on_error_message(message):
    print("server error", message)

def on_error(message):
    print("socket error", message)

def on_close(message):
    print("closed", message)

def on_open():
    fyers_tbt.subscribe(
        symbol_tickers={"NSE:NIFTY26MAY24000CE"},
        channelNo="1",
        mode=SubscriptionModes.DEPTH,
    )
    fyers_tbt.switchChannel(resume_channels={"1"}, pause_channels=set())
    fyers_tbt.keep_running()

fyers_tbt = FyersTbtSocket(
    access_token=socket_access_token,
    write_to_file=False,
    log_path="",
    on_open=on_open,
    on_close=on_close,
    on_error=on_error,
    on_depth_update=on_depth_update,
    on_error_message=on_error_message,
    diff_only=False,
)

fyers_tbt.connect()
```

Use TBT only if we need deeper execution-quality monitoring. For first paper trading, standard data websocket plus REST depth is enough.

## Symbol Handling For NIFTY Options

Do not let strategy code depend on hand-written symbols. Use a `SymbolResolver` module:

```text
Input: underlying=NIFTY, expiry=current weekly expiry, strike, option_type=CE/PE
Output: verified FYERS tradable symbol
Validation: optionchain response contains the symbol, quote/depth succeeds, lot size matches expected NIFTY lot
```

Recommended morning flow:

1. Fetch option chain for NIFTY.
2. Determine active weekly expiry.
3. Cache all CE/PE strikes for that expiry.
4. Validate lot size, strike step, and symbol format.
5. Expose `resolve_option(strike, option_type)` to strategies.

## Live Trading Architecture

### High-Level Components

```text
                    +----------------------+
                    | Config / Secrets     |
                    | app id, token, risk  |
                    +----------+-----------+
                               |
                               v
+------------------+   +-------+--------+   +------------------+
| FYERS REST       |   | Broker Gateway |   | FYERS Websockets |
| orders/history   +<->+ normalized API +<->+ market/order data |
+------------------+   +-------+--------+   +------------------+
                               |
                               v
                    +----------+-----------+
                    | Market Data Bus      |
                    | ticks, candles, LTP  |
                    +----------+-----------+
                               |
             +-----------------+-----------------+
             |                                   |
             v                                   v
+------------+-------------+       +-------------+------------+
| ZLEMA Option Buy Engine |       | Credit Spread Engine     |
| CE/PE long premium      |       | Bull put / bear call     |
+------------+-------------+       +-------------+------------+
             |                                   |
             +-----------------+-----------------+
                               |
                               v
                    +----------+-----------+
                    | Risk Manager        |
                    | daily loss, limits  |
                    +----------+-----------+
                               |
                               v
                    +----------+-----------+
                    | Execution Engine    |
                    | orders, fills, exit |
                    +----------+-----------+
                               |
                               v
                    +----------+-----------+
                    | Journal / Recovery  |
                    | sqlite/csv/logs     |
                    +----------------------+
```

### Recommended Python Package Layout

```text
live_trading/
  config.py
  auth.py
  broker/
    fyers_client.py
    order_mapper.py
    symbol_resolver.py
  data/
    websocket_feed.py
    candle_builder.py
    historical_loader.py
    option_chain.py
  strategies/
    zlema_option_buy.py
    credit_spread.py
  execution/
    order_manager.py
    spread_executor.py
    option_buy_executor.py
    fill_tracker.py
  risk/
    risk_manager.py
    kill_switch.py
  state/
    journal.py
    recovery.py
  main.py
```

This can be introduced gradually without disturbing the existing backtest scripts.

## Shared Runtime Flow

### Startup

1. Load secrets from environment variables or a local ignored `.env` file.
2. Generate or load today's FYERS access token.
3. Create `FyersModel` REST client.
4. Start order websocket and subscribe to all order/trade/position updates.
5. Fetch profile, funds, positions, orderbook, and market status.
6. Fetch NIFTY option chain and build the expiry/strike symbol map.
7. Start market data websocket for NIFTY spot/index or NIFTY futures.
8. Warm up historical candles for indicators.
9. Set strategy state to `READY` only after all checks pass.

### During Market

1. Convert live ticks into 1-minute candles.
2. Resample 1-minute candles into 5-minute strategy candles.
3. For ZLEMA option buying, also resample into 15-minute candles.
4. Evaluate strategy signals only on closed candles.
5. Ask `RiskManager` whether a new trade is allowed.
6. Resolve required option symbols from option chain.
7. Validate quote/depth/spread before entry.
8. Submit orders through `ExecutionEngine`.
9. Move position state only after order websocket confirms fills.
10. Monitor exits from live option LTP/depth and order updates.
11. Force square-off before or at 15:15.
12. Save every signal, decision, order, fill, and exit to the journal.

### Shutdown

1. Cancel open entry orders.
2. Close known strategy positions.
3. Verify `positions()` is flat for all strategy symbols.
4. Save final orderbook, tradebook, and strategy PnL.
5. Close websocket connections.
6. Mark the trading day complete.

## Strategy 1 Architecture: ZLEMA Option Buying

### Strategy Intent

Buy ITM NIFTY weekly CE/PE options intraday when spot momentum aligns with ZLEMA, RSI, candle body, pullback, and optional 15-minute trend confirmation.

### Required Data

```text
NIFTY spot/index ticks or 1-minute candles
NIFTY weekly option chain
Selected option live LTP/depth after signal
Order/trade updates from order websocket
```

### Signal Engine

Input candles:

```text
5-minute NIFTY spot candles
15-minute NIFTY spot candles for higher-timeframe confirmation
```

Indicators:

```text
ZLEMA(23)
RSI(12)
Candle body ratio
Pullback touch/cross check over recent bars
15-minute close vs 15-minute ZLEMA
```

Signal output object:

```python
{
    "strategy": "zlema_option_buy",
    "side": "CE",                 # CE or PE
    "signal_time": candle_time,
    "spot": spot_close,
    "atm": atm,
    "strike": selected_strike,
    "option_type": "CE",
    "reason": "bullish_zlema_rsi_pullback_htf",
}
```

### Entry Flow

1. Check entry window: `09:25-11:45` or `13:00-14:45`.
2. Reject during no-entry square-off window.
3. Check max trades per day and cooldown.
4. Calculate ATM to nearest 50.
5. For CE, choose `ATM - 150`.
6. For PE, choose `ATM + 150`.
7. Resolve FYERS option symbol from option chain.
8. Subscribe to option live data if not already subscribed.
9. Validate bid-ask spread and depth.
10. Place buy order for `lots * 65` quantity.
11. Confirm fill from order websocket.
12. Store actual fill price as entry price.

### Position State

```python
{
    "state": "OPEN",
    "symbol": option_symbol,
    "side": "LONG_OPTION",
    "option_type": "CE",
    "qty": 65,
    "entry_price": 100.0,
    "stop_loss": 85.0,
    "partial_target": 125.0,
    "breakeven_trigger": 127.0,
    "full_target": 155.0,
    "partial_done": False,
    "breakeven_armed": False,
    "entry_time": entry_time,
}
```

### Exit Manager

Exit checks run on live option ticks and confirmed candle updates:

```text
Full target: option price >= entry * 1.55
Partial exit: option price >= entry * 1.25, sell 50% quantity
Breakeven arm: option price >= entry * 1.27
Breakeven stop: if armed and option price <= entry
Stop loss: option price <= entry * 0.85 before breakeven
Adverse time exit: after 150 minutes if option price <= entry
Hard square-off: 15:15
```

Use explicit sell orders for the open quantity. After every exit order, wait for order websocket fill confirmation before mutating final state.

## Strategy 2 Architecture: Intraday Credit Spread

### Strategy Intent

Sell a defined-risk NIFTY weekly credit spread in the morning when spot is bullish/neutral or bearish/neutral. Hold intraday only.

### Required Data

```text
NIFTY spot/index or futures ticks
5-minute NIFTY signal candles
Previous day OHLC for pivot
NIFTY option chain for current weekly expiry
Live quotes/depth for both spread legs
Order/trade/position updates
```

### Signal Engine

Input candles:

```text
1-minute NIFTY feed resampled to 5-minute closed candles
```

Indicators:

```text
Previous-day central pivot
EMA(20)
VWAP or VWAP proxy
Candle direction
```

Bull put spread signal:

```text
close > pivot
close > EMA20
close > VWAP/proxy
close > open
signal time between 09:45 and 10:30
```

Bear call spread signal:

```text
close < pivot
close < EMA20
close < VWAP/proxy
close < open
signal time between 09:45 and 10:30
```

Signal output object:

```python
{
    "strategy": "intraday_credit_spread",
    "spread_type": "BULL_PUT",    # or BEAR_CALL
    "signal_time": candle_time,
    "spot": spot_close,
    "atm": atm,
    "short_strike": short_strike,
    "long_strike": long_strike,
}
```

### Strike Selection

Bull put spread:

```text
ATM = nearest 50-point strike
Short PE = ATM - 3 * 50
Long PE  = ATM - 8 * 50
```

Bear call spread:

```text
ATM = nearest 50-point strike
Short CE = ATM + 3 * 50
Long CE  = ATM + 8 * 50
```

### Entry Flow

1. Check entry window: `09:45-10:30`.
2. Enforce max one strategy trade per day.
3. Resolve both leg symbols from option chain.
4. Fetch quote/depth for both legs.
5. Calculate expected credit:

```text
credit = short_leg_bid_or_limit - long_leg_ask_or_limit
```

6. Reject if credit is not positive.
7. Reject if spread is too wide, depth is thin, or either quote is stale.
8. Execute using one of these controlled modes:

```text
Mode A: multileg order, if paper-tested and reliable
Mode B: buy hedge first, then sell short leg
Mode C: basket order with strict partial-fill recovery
```

For first production, Mode B is safest operationally because the account is never naked short without the hedge. It may reduce fill quality, so compare it in paper trading.

### Spread Position State

```python
{
    "state": "OPEN",
    "spread_type": "BULL_PUT",
    "short_leg": {
        "symbol": short_symbol,
        "side": "SELL",
        "qty": 65,
        "entry_price": 100.0,
    },
    "long_leg": {
        "symbol": long_symbol,
        "side": "BUY",
        "qty": 65,
        "entry_price": 45.0,
    },
    "entry_credit": 55.0,
    "target_pnl": 27.5,
    "stop_pnl": -41.25,
    "breakeven_trigger_pnl": 13.75,
    "breakeven_armed": False,
    "entry_time": entry_time,
}
```

### Exit Manager

Calculate spread PnL using live prices:

```text
current_debit_to_close = short_leg_ask - long_leg_bid
open_pnl = entry_credit - current_debit_to_close
```

Exit checks:

```text
Profit target: open_pnl >= 50% of entry credit
Breakeven arm: open_pnl >= 25% of entry credit
Breakeven stop: if armed and open_pnl <= 0
Stop loss: open_pnl <= -75% of entry credit
Hard square-off: 15:15
```

Exit execution should close the short leg and long leg as one spread. If using sequential orders, buy back the short leg first, then sell the hedge.

## Risk Architecture

### Global Risk Guards

```text
No live order before profile/funds/market-status checks pass
No trade if order websocket is disconnected
No trade if market data websocket is stale
No trade if option chain is stale
No trade if strategy journal cannot write
No trade after max daily loss
No trade after max trades per day
No new entries after strategy entry window
Force square-off at 15:15
Emergency square-off if unreconciled position is detected
```

### Suggested First-Live Limits

```text
ZLEMA option buy: 1 lot, max 2 trades per day
Credit spread: 1 lot, max 1 trade per day
Combined max daily loss: 1.0% to 1.5% of capital
Pause after 3 consecutive losing days
Pause after any partial-fill incident until reviewed
```

### Strategy Conflict Rule

If both strategies are enabled on the same account, use a `PortfolioRiskManager`:

```text
Only one strategy may open a new NIFTY option position at a time for first deployment.
If credit spread is open, block ZLEMA entries.
If ZLEMA option buy is open, block credit spread entries.
```

This avoids accidental directional overexposure and simplifies debugging. After paper trading proves stability, this can be relaxed.

## Execution Safety Patterns

### Order Lifecycle

```text
NEW_SIGNAL
  -> RISK_APPROVED
  -> ORDER_SUBMITTED
  -> ACKNOWLEDGED
  -> PARTIALLY_FILLED or FILLED or REJECTED
  -> OPEN_POSITION
  -> EXIT_SUBMITTED
  -> EXIT_FILLED
  -> CLOSED
```

Never treat a REST order response as a final fill. The source of truth should be:

```text
Order websocket fill event
Then orderbook/tradebook reconciliation
Then internal journal update
```

### Partial Fill Handling

ZLEMA long option:

```text
If partial fill occurs, either accept filled quantity and cancel remainder, or complete remainder within a strict timeout.
If stop/target manager cannot attach to filled quantity, exit immediately.
```

Credit spread:

```text
If hedge fills and short leg fails, either retry short leg briefly or exit hedge.
If short leg fills and hedge fails, immediately buy hedge at controlled aggressive price or close short leg.
This incident should trip a no-new-trades lock for the day.
```

### Stale Data Handling

```text
If NIFTY signal data stale > 10 seconds during entry window: block entries.
If option LTP stale > 5 seconds while position open: fetch REST quote.
If websocket remains stale: flatten position.
```

## Persistence And Recovery

Use a simple local SQLite database or append-only JSONL files initially.

Minimum tables/files:

```text
sessions: trading day, token status, startup checks
signals: every strategy signal and rejection reason
orders: order id, symbol, side, qty, type, submitted price, status
fills: order id, fill qty, fill price, fill time
positions: strategy position state snapshots
risk_events: kill switch, stale data, max loss, partial fill
pnl: realized and unrealized PnL snapshots
```

On restart during market hours:

1. Load last journal state.
2. Fetch FYERS positions, orderbook, and tradebook.
3. Compare broker reality against local state.
4. If mismatch is safe and explainable, repair state.
5. If mismatch is unsafe, flatten all strategy positions and lock new entries.

## Paper Trading Plan

### Phase 1: Data-Only

```text
Run live data feed.
Build candles.
Generate signals.
Do not place orders.
Compare generated signals with backtest rules.
```

### Phase 2: Shadow Orders

```text
Generate intended orders but do not submit.
Record expected entry, exit, slippage, and rejected trades.
Validate option symbol resolution and quote freshness.
```

### Phase 3: One-Lot Paper/Small Live

```text
Enable one strategy at a time.
Use 1 lot only.
Disable concurrent strategies.
Verify every fill and exit manually.
```

### Phase 4: Controlled Expansion

```text
Enable both strategies only with portfolio-level conflict rules.
Increase size only after execution slippage matches assumptions.
Keep daily loss and kill-switch limits unchanged.
```

## Implementation Priority

1. Build `FyersBrokerGateway` wrapper around REST and websockets.
2. Build `SymbolResolver` from option-chain data.
3. Build `CandleBuilder` for 1-minute, 5-minute, and 15-minute candles.
4. Port ZLEMA signal rules from `scripts/backtest_zlema_option_buy.py` into a live pure function.
5. Port credit-spread signal rules from `scripts/backtest_intraday_credit_spread.py` into a live pure function.
6. Build `OrderManager` with fill confirmation and journal writes.
7. Build `RiskManager` and kill switch.
8. Run data-only paper trading for both strategies.
9. Enable one strategy with one lot after paper validation.

## Minimal Broker Wrapper Sketch

```python
class FyersBrokerGateway:
    def __init__(self, client_id: str, access_token: str):
        self.client_id = client_id
        self.access_token = access_token
        self.rest = fyersModel.FyersModel(
            client_id=client_id,
            token=access_token,
            is_async=False,
            log_path="",
        )
        self.socket_token = f"{client_id}:{access_token}"

    def place_limit_buy(self, symbol: str, qty: int, limit_price: float):
        return self.rest.place_order({
            "symbol": symbol,
            "qty": qty,
            "type": 1,
            "side": 1,
            "productType": "INTRADAY",
            "limitPrice": limit_price,
            "stopPrice": 0,
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
        })

    def place_limit_sell(self, symbol: str, qty: int, limit_price: float):
        return self.rest.place_order({
            "symbol": symbol,
            "qty": qty,
            "type": 1,
            "side": -1,
            "productType": "INTRADAY",
            "limitPrice": limit_price,
            "stopPrice": 0,
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
        })
```

Keep this wrapper thin. Strategy logic should not call `fyers.place_order()` directly; it should emit an intent, and the execution layer should own broker-specific details.
