# NIFTY ZLEMA Option Buying Strategy

This document describes the exact intraday NIFTY option buying strategy implemented in `scripts/backtest_zlema_option_buy.py` and `new_logic.py`.

It is written for two use cases:

- A manual trader who wants to follow the rules without discretion.
- An algo developer who wants to build the same strategy in a live execution system.

This is not financial advice. The strategy must be paper traded and forward tested before any live deployment.

## Strategy Summary

The strategy buys ITM NIFTY weekly options intraday when spot price momentum, ZLEMA trend, RSI range, candle strength, optional pullback, and optional 15-minute trend confirmation align.

It trades:

- Long NIFTY CE when bullish conditions are met.
- Long NIFTY PE when bearish conditions are met.

It does not sell options and does not hold overnight.

## Default Parameters

| Parameter | Default |
|---|---:|
| Instrument | NIFTY |
| Base lot size | 65 quantity per lot |
| Number of lots | 1 |
| Option expiry | Current active weekly expiry in the dataset |
| Strike step | 50 points |
| ITM offset | 150 points |
| Max trades per day | 2 |
| Cooldown after trade | 6 signal bars |
| Morning entry window | 09:25 to 11:45 |
| Afternoon entry window | 13:00 to 14:45 |
| No new entries during square-off window | 15:00 to 15:15 |
| ZLEMA length | 23 |
| ZLEMA slope lookback | 5 bars |
| RSI length | 12 |
| Bullish RSI band | 55 to 73 |
| Bearish RSI band | 26 to 43 |
| Minimum candle body ratio | 0.45 |
| Pullback filter | Enabled |
| Pullback lookback | 6 bars |
| 15-minute trend filter | Enabled |
| Stop loss | 15% below option entry |
| Partial exit | 25% above option entry |
| Full target | 55% above option entry |
| Move SL to breakeven after | 27% above option entry |
| Adverse time exit | 150 minutes if option is not above entry |
| Hard square-off | By 15:15 |
| Slippage assumption | 0.5 option points per unit |
| Brokerage assumption | Rs 20 per order |

## Data Timeframe

The signal engine uses 5-minute NIFTY spot OHLC candles.

The lower timeframe spot input is resampled to 5-minute candles before calculating ZLEMA, RSI, candle body, and pullback conditions.

The higher timeframe confirmation uses 15-minute NIFTY spot candles built from the same spot series.

The option execution engine uses the option OHLC candles available in the processed option parquet. With the current processed dataset, this is 1-minute option candle data.

Manual trading should therefore use:

- 5-minute NIFTY spot candles for the main signal.
- 15-minute NIFTY spot candles for higher timeframe trend confirmation.
- 1-minute option candles or live option ticks for stop, target, and square-off management.

## Expiry Day Filter

The strategy supports three expiry-day modes:

| Mode | Meaning |
|---|---|
| `all` | Trade all trading days |
| `exclude` | Skip expiry days |
| `only` | Trade only expiry days |

An expiry day is when `trade_date == active option expiry date`.

## Entry Windows

New trades are allowed only inside these windows:

- Morning: 09:25 to 11:45
- Afternoon: 13:00 to 14:45

No new trades are allowed from 15:00 to 15:15.

All open positions must be closed by the end of the square-off window.

## Bullish CE Entry Rules

Buy NIFTY CE only when all enabled bullish rules are true on the signal candle.

Required bullish rules:

1. ZLEMA slope is up:

```text
ZLEMA[current] > ZLEMA[current - zlema_slope_bars]
```

2. Spot close is above ZLEMA:

```text
Close > ZLEMA
```

3. Candle is bullish:

```text
Close > Open
```

4. Candle body is strong enough:

```text
abs(Close - Open) / (High - Low) >= 0.45
```

5. RSI is inside bullish band:

```text
55 <= RSI(12) <= 73
```

6. If pullback filter is enabled, price must have touched or crossed ZLEMA recently:

```text
Low <= ZLEMA at least once within the last 6 bars plus current bar
```

7. If 15-minute trend filter is enabled, higher timeframe trend must be bullish:

```text
15-minute Close > 15-minute ZLEMA
```

8. Direction setting must allow CE:

```text
trade_side is "Both" or "CE only"
```

## Bearish PE Entry Rules

Buy NIFTY PE only when all enabled bearish rules are true on the signal candle.

Required bearish rules:

1. ZLEMA slope is down:

```text
ZLEMA[current] < ZLEMA[current - zlema_slope_bars]
```

2. Spot close is below ZLEMA:

```text
Close < ZLEMA
```

3. Candle is bearish:

```text
Close < Open
```

4. Candle body is strong enough:

```text
abs(Close - Open) / (High - Low) >= 0.45
```

5. RSI is inside bearish band:

```text
26 <= RSI(12) <= 43
```

6. If pullback filter is enabled, price must have touched or crossed ZLEMA recently:

```text
High >= ZLEMA at least once within the last 6 bars plus current bar
```

7. If 15-minute trend filter is enabled, higher timeframe trend must be bearish:

```text
15-minute Close < 15-minute ZLEMA
```

8. Direction setting must allow PE:

```text
trade_side is "Both" or "PE only"
```

## Trade Frequency Rules

The strategy limits overtrading.

Rules:

- Maximum 2 trades per day by default.
- After one trade is triggered, wait at least 6 signal bars before another trade.
- If both CE and PE signals appear on the same candle, CE has priority in the current implementation because CE is checked first.

## Strike Selection

The strategy buys ITM options.

First calculate ATM:

```text
ATM = round(NIFTY spot / 50) * 50
```

For CE:

```text
Buy strike = ATM - 150
```

For PE:

```text
Buy strike = ATM + 150
```

Examples:

| Spot | ATM | Signal | Buy Option |
|---:|---:|---|---|
| 23,710 | 23,700 | CE | 23,550 CE |
| 23,710 | 23,700 | PE | 23,850 PE |
| 23,776 | 23,800 | CE | 23,650 CE |
| 23,776 | 23,800 | PE | 23,950 PE |

## Entry Execution

When a valid signal candle appears:

1. Select the option strike using the strike selection rule.
2. Find the first matching option candle at or after the signal timestamp.
3. If the option candle is more than 2 minutes after the signal timestamp, skip the trade.
4. Enter long at the option close price of that option candle, adjusted for slippage.

In the backtest:

```text
entry_price = option_close + slippage_per_unit
```

With default slippage:

```text
entry_price = option_close + 0.5
```

For manual trading, this means enter immediately after the signal candle confirms, using a market or aggressive limit order.

## Exit Levels

All exit levels are calculated from the actual option entry price.

If option entry price is `E`:

```text
Stop loss = E * 0.85
Partial exit = E * 1.25
Full target = E * 1.55
Move SL to breakeven after = E * 1.27
```

Example if entry price is Rs 100:

| Exit Rule | Level |
|---|---:|
| Stop loss | Rs 85 |
| Partial exit | Rs 125 |
| Move SL to breakeven after | Rs 127 |
| Full target | Rs 155 |

## Exit Execution Rules

The backtest evaluates exits using option candle high and low, not only close.

Target checks:

```text
Use option candle high
```

Stop checks:

```text
Use option candle low
```

This avoids missing intrabar stop-losses or targets.

## Adverse Time Exit Rule

The strategy has an optional adverse time exit rule.

```text
Exit if trade is not in favour after 150 minutes
```

Default:

```text
adverse_exit_minutes = 150
```

The trade is considered not in favour if the option close at or after the adverse time threshold is less than or equal to the entry price:

```text
option_close <= entry_price
```

When this condition is true:

```text
Exit remaining quantity at option close, adjusted for sell-side slippage
```

This exit only applies if the trade has not already hit stop loss, full target, or another earlier exit.

Set `adverse_exit_minutes` to `0` to disable this rule in the backtest.

## Partial Exit Rule

If option candle high touches or crosses the partial target:

```text
Exit 50% of quantity at partial target price
```

In the backtest:

```text
partial_exit_price = partial_target - slippage_per_unit
```

If lot quantity is odd, the first partial quantity uses integer floor division.

For one NIFTY lot of 65 quantity:

```text
Partial exit quantity = 65 // 2 = 32
Remaining quantity = 33
```

## Breakeven Stop Rule

If option candle high touches or crosses the SL-change level:

```text
Trailing stop becomes entry price
```

After this happens:

```text
If option candle low <= entry price, exit remaining quantity at breakeven stop
```

In the backtest, breakeven exit price includes sell-side slippage:

```text
exit_price = entry_price - slippage_per_unit
```

## Stop Loss Rule

Before breakeven is armed:

```text
If option candle low <= stop loss, exit remaining quantity
```

In the backtest:

```text
exit_price = stop_loss - slippage_per_unit
```

## Full Target Rule

If option candle high touches or crosses full target:

```text
Exit remaining quantity
```

In the backtest:

```text
exit_price = full_target - slippage_per_unit
```

## Same-Candle Conflict Rule

Sometimes the same option candle may touch both stop loss and full target.

The current backtest uses a conservative rule:

```text
If stop and target are both touched in the same candle, assume stop happened first.
```

This avoids overstating performance when intrabar order is unknown.

## Time Exit Rule

If no stop, breakeven stop, partial exit, or full target closes the trade before square-off:

```text
Exit at the last available option candle close before or at 15:15
```

In the backtest:

```text
exit_price = option_close - slippage_per_unit
```

## Cost Model

The current backtest includes:

- Brokerage per order
- STT
- Exchange transaction charge
- SEBI fee
- Stamp duty
- GST
- Slippage

Default brokerage:

```text
Rs 20 per order
```

Default slippage:

```text
0.5 option points per unit
```

## Position Sizing

The UI uses number of lots.

Effective quantity:

```text
effective_quantity = number_of_lots * 65
```

Example:

| Lots | Effective Quantity |
|---:|---:|
| 1 | 65 |
| 2 | 130 |
| 3 | 195 |

For manual trading, position size should be capped by the maximum premium risk and account-level risk rules.

## Manual Trading Checklist

Before market opens:

1. Confirm whether today is an expiry day.
2. Choose expiry-day mode: all days, exclude expiry, or only expiry.
3. Confirm max lots allowed for the account.
4. Confirm there is no major event risk if manually filtering news.

During trading:

1. Watch NIFTY spot candles.
2. Calculate ZLEMA(23), RSI(12), candle body ratio, pullback condition, and 15-minute trend condition.
3. Trade only inside allowed entry windows.
4. When CE or PE signal appears, select ITM strike using ATM plus/minus 150.
5. Enter immediately using the selected option.
6. Place stop loss, partial exit, full target, and breakeven trigger.
7. Respect max 2 trades per day and 6-bar cooldown.
8. Close all open positions by 15:15.

## Algo Implementation Checklist

An algo trader should implement these modules:

- Spot candle ingestion.
- ZLEMA and RSI signal engine.
- 15-minute higher timeframe confirmation.
- Expiry-day filter.
- Trade-side filter.
- Max trades per day and cooldown state.
- ITM strike selection.
- Option quote lookup for selected strike and expiry.
- Entry order module.
- Stop, partial target, full target, and breakeven stop manager.
- Hard square-off module.
- Cost/slippage logging.
- Trade journal and daily risk guard.

## Algo State Variables

Maintain these state variables per trading day:

```text
trades_today
last_signal_bar
last_signal_time
active_position
entry_price
stop_price
partial_price
target_price
breakeven_trigger_price
partial_taken
trailing_stop
```

Reset daily:

```text
trades_today = 0
last_signal_bar = -10000
last_signal_time = None
active_position = None
```

## Important Implementation Notes

- The strategy must use completed candles for signal confirmation.
- Do not enter on an incomplete signal candle.
- Use option candle high for target detection.
- Use option candle low for stop detection.
- Same-candle stop/target conflicts should be treated conservatively unless tick data is available.
- If live algo uses tick data, replace the same-candle assumption with actual tick sequence.
- The backtest skips a trade if the option quote appears more than 2 minutes after the signal candle.
- The strategy currently prioritizes CE if CE and PE signals both occur on the same candle.

## CLI Example

```bash
.venv/bin/python scripts/backtest_zlema_option_buy.py \
  --data-dir data/processed/nifty_options_parquet \
  --spot-file data/processed/nifty_spot_1min.parquet \
  --start-date 2025-01-01 \
  --end-date 2025-03-31 \
  --num-lots 1 \
  --expiry-day-mode all \
  --out-trades data/sample/zlema_buy_trades.csv \
  --out-summary data/sample/zlema_buy_summary.json
```

Expiry-day variants:

```bash
--expiry-day-mode exclude
```

```bash
--expiry-day-mode only
```

Direction variants:

```bash
--trade-side "CE only"
```

```bash
--trade-side "PE only"
```

## Current Backtest Files

Main implementation:

```text
scripts/backtest_zlema_option_buy.py
```

Signal rules:

```text
new_logic.py
```

UI and API:

```text
frontend/src/App.jsx
backend/app.py
```
