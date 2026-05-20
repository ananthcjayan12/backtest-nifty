# NIFTY Intraday Credit Spread Algo Strategy

This document describes the current strategy logic for real algo-trading implementation.

Important: this is a strategy specification, not financial advice. Live execution can differ from backtest because of fills, latency, slippage, outages, margin changes, and fast market movement.

## Strategy Summary

- Instrument: NIFTY weekly index options
- Style: intraday directional credit spread
- Main setup:
  - Bull Put Spread when market is bullish/neutral
  - Bear Call Spread when market is bearish/neutral
- Signal source: NIFTY spot 1-minute data, converted to 5-minute candles
- Position holding: intraday only
- Overnight holding: not allowed
- Current preferred production version:
  - break-even stop enabled
  - no rollover
  - realistic costs included
  - slippage assumption: `0.5` point per option leg

## Time Rules

- Entry window starts: `09:45`
- Entry window ends: `10:30`
- Hard exit time: `15:15`
- Maximum trades per day: `1`
- If no valid signal appears before `10:30`, skip the day.

## Signal Timeframe

- Use NIFTY spot 1-minute data.
- Resample into 5-minute candles.
- Calculate indicators on 5-minute candles:
  - Central Pivot from previous trading day
  - EMA 20
  - VWAP proxy

Note: current NIFTY spot data has zero volume, so VWAP is calculated as a price-average proxy. If NIFTY futures data with volume is available, use futures VWAP for better live signal quality.

## Indicator Rules

### Pivot

Previous day central pivot:

```text
Pivot = (Previous Day High + Previous Day Low + Previous Day Close) / 3
```

### EMA

```text
EMA = 20-period EMA on 5-minute NIFTY spot candles
```

### VWAP Proxy

If volume is available:

```text
VWAP = cumulative typical price * volume / cumulative volume
```

If volume is not available:

```text
VWAP proxy = cumulative typical price average
Typical price = (High + Low + Close) / 3
```

## Entry Rules

### Bull Put Spread Entry

Enter Bull Put Spread only if all conditions are true on a closed 5-minute candle:

- Candle close > Pivot
- Candle close > EMA 20
- Candle close > VWAP proxy
- Candle close > Candle open
- Signal time is between `09:45` and `10:30`

This means the market is showing bullish/neutral strength.

### Bear Call Spread Entry

Enter Bear Call Spread only if all conditions are true on a closed 5-minute candle:

- Candle close < Pivot
- Candle close < EMA 20
- Candle close < VWAP proxy
- Candle close < Candle open
- Signal time is between `09:45` and `10:30`

This means the market is showing bearish/neutral weakness.

## Strike Selection

Use ATM based on NIFTY spot at signal candle close.

```text
ATM = nearest 50-point strike to spot
```

### Bull Put Spread

For Bull Put Spread:

- Sell Put: `short_otm = 3`
- Buy Put hedge: `long_otm = 8`

Example if spot is near `24,000`:

```text
ATM = 24,000
Sell PE = 24,000 - 3 * 50 = 23,850 PE
Buy PE = 24,000 - 8 * 50 = 23,600 PE
```

### Bear Call Spread

For Bear Call Spread:

- Sell Call: `short_otm = 3`
- Buy Call hedge: `long_otm = 8`

Example if spot is near `24,000`:

```text
ATM = 24,000
Sell CE = 24,000 + 3 * 50 = 24,150 CE
Buy CE = 24,000 + 8 * 50 = 24,400 CE
```

## Entry Price Rules

- Use nearest available option candle at or after signal time.
- Maximum allowed delay from signal timestamp: `2 minutes`.
- If either leg price is missing, skip the trade.
- Enter only if net credit is positive.

```text
Credit = Short Leg Sell Price - Long Leg Buy Price
```

## Exit Rules

The trade exits on the first event that happens:

1. Profit target
2. Break-even stop
3. Stop loss
4. Hard time exit

### Profit Target

```text
Target = 50% of collected credit
```

Exit when:

```text
Open PnL >= 0.50 * Credit
```

### Stop Loss

```text
Stop Loss = 75% of collected credit
```

Exit when:

```text
Open PnL <= -0.75 * Credit
```

### Break-even Stop

Break-even stop arms only after the trade first reaches:

```text
Open PnL >= 25% of collected credit
```

After break-even is armed, exit if:

```text
Open PnL <= 0
```

### Time Exit

Exit all open positions at:

```text
15:15
```

No position should remain open after this time.

## Rollover Rule

Current production candidate:

```text
Rollover = disabled
```

Reason:

- rolling improved gross opportunity in some tests
- but it added execution complexity
- it increased costs
- it worsened drawdown in some cases
- no-roll version is simpler and cleaner for first live deployment

Rolling can be researched later as a separate strategy variant.

## Cost And Slippage Assumptions

Backtest includes:

- Brokerage: `Rs 20` per executed order
- Exchange transaction charges
- SEBI turnover charges
- Stamp duty on buy-side option premium
- GST
- STT on sell-side option premium

Slippage used for production-style analysis:

```text
0.5 point per option leg
```

Stress-tested slippage:

```text
1.0 point per option leg
```

The strategy remained profitable at `0.5` point slippage but turned weak/negative at `1.0` point slippage. Execution quality is therefore important.

## Position Sizing

Current backtest unit:

```text
1 NIFTY lot
```

For live trading with capital around `Rs 7,00,000`:

- start with `1 lot`
- do not scale until live/paper execution matches backtest behavior
- keep max daily loss limit
- stop trading after 1 strategy trade per day

Suggested live risk guardrails:

- Max trades per day: `1`
- Max daily loss: `1.0%` to `1.5%` of capital
- Max consecutive losing days before pause: `3`
- Pause after unusual slippage or execution failure

## Skip Conditions

These are not fully encoded yet, but should be considered before real deployment:

- Skip major event days:
  - RBI policy
  - Union Budget
  - major election result days
  - large global event days

- Skip if execution quality is poor:
  - wide bid-ask spread
  - option depth too thin
  - broker/order API unstable

- Skip if opening move is abnormal:
  - very large gap
  - very large first 15-minute candle

These filters should be separately backtested before being added to live algo.

## Backtest Result Snapshot

For this production-style version:

- Break-even stop: enabled
- Rollover: disabled
- Slippage: `0.5` point per leg
- Costs: included
- Period: `2024-10-01` to `2026-03-24`

Result:

- Trades: `337`
- Win rate: `55.49%`
- Net PnL per 1 lot: `Rs 31,629.29`
- Average monthly PnL: `Rs 1,757.18`
- Profitable months: `12 / 18`

Stress result with `1.0` point slippage:

- Trades: `335`
- Win rate: `49.85%`
- Net PnL per 1 lot: `-Rs 12,036.55`

Interpretation:

- strategy is execution-sensitive
- use limit or carefully controlled orders
- avoid bad liquidity
- do not deploy with loose market-order execution

## Live Algo Execution Checklist

Before live trading:

- Confirm NIFTY spot/futures data feed is stable.
- Confirm options chain data is stable.
- Confirm entry signal uses closed 5-minute candles only.
- Confirm no look-ahead data is used.
- Confirm order placement handles both legs correctly.
- Confirm stop-loss and target monitor spread-level PnL.
- Confirm all positions are force-closed by `15:15`.
- Confirm kill switch works.
- Confirm max daily loss rule works.
- Confirm broker rejects/partial fills are handled.

## Implementation Notes

For live trading, treat the spread as one strategy position, not two independent trades.

Track:

- short leg symbol
- long leg symbol
- entry credit
- live spread value
- open PnL
- target
- stop loss
- break-even armed status
- final exit reason

Recommended execution style:

- enter using controlled limit orders
- avoid market orders in illiquid options
- validate both legs are filled
- if one leg fills and the other does not, hedge or exit immediately based on predefined fail-safe logic

## Current Strategy Parameters

```json
{
  "signal_scope": "spot",
  "entry_start": "09:45",
  "entry_end": "10:30",
  "exit_time": "15:15",
  "short_otm": 3,
  "long_otm": 8,
  "profit_target_pct_credit": 0.5,
  "stop_loss_pct_credit": 0.75,
  "breakeven_trigger_pct_credit": 0.25,
  "enable_roll": false,
  "brokerage_per_order": 20,
  "slippage_per_unit": 0.5
}
```

## Future Improvements To Test

- Add bid-ask spread based slippage instead of fixed-point slippage.
- Add liquidity filter based on minimum premium and volume/open interest.
- Add gap filter.
- Add trend-day filter.
- Add no-trade event calendar.
- Test NIFTY futures VWAP instead of spot VWAP proxy.
- Compare stop-loss based on spread value instead of credit percentage.
- Test target `40%` and stop `75%` with break-even.
- Test shorter exit time such as `15:00`.

