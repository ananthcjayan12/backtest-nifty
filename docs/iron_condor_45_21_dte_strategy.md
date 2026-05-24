# Trend-Following Credit Spread Campaign (45 DTE to 21 DTE)
*(Robust Version 3.0: Put-Only structural bias & VIX Floor Optimization)*

## Strategy Overview
* **Type**: Directional, Theta-Positive Option Selling (Put Credit Spreads ONLY).
* **Instrument**: Nifty 50 or BankNifty Options.
* **Core Philosophy**: Nifty is structurally bullish, and bear market rallies in India are famously violent (characterized by rapid short-covering gap-ups). Attempting to sell 45 DTE Call Credit Spreads is a statistically negative-expectancy play. Therefore, we **completely eliminate Call selling** and only trade **Put Credit Spreads** in bull regimes, sitting in cash during bear regimes.

---

## 1. Pre-Entry Filters (Whipsaw & Low-VIX Trap Prevention)

Before opening any trade, the backtester must check these conditions at exactly the entry time (e.g., 15:15 IST).

### The Trend Filter (EMA)
* **EMA Definition**: Calculate the **50-period and 200-period Exponential Moving Average (EMA)** on the **Daily (1D) timeframe** using the Spot Close price. 
* **Regime Definition**: 
  * **Primary Uptrend**: Daily Spot > Daily 200 EMA. (If Spot <= 200 EMA, sit in cash. Call selling is prohibited due to extreme bear market short-covering rally risk).
  * **Normal Bull Run**: Daily Spot > Daily 50 EMA and Daily Spot > Daily 200 EMA.
  * **Bull Market Pullback**: Daily Spot <= Daily 50 EMA and Daily Spot > Daily 200 EMA.

### The VIX Floor Filter (Avoiding the Volatility Spike Trap)
When VIX is too low, Puts are underpriced. A minor dip causes VIX to spike, inflating Put prices and triggering stop losses. 
* **Global Rule**: Only enter a trade if **VIX >= 12.0** (avoiding bottom 15% volatility trap).

### Execution Matrix
1. **Normal Bull Run (Spot > 50 EMA & Spot > 200 EMA) AND VIX >= 12.0**:
   * *Action*: Approved for **Put Credit Spread** entry.
2. **Bull Market Pullback (Spot <= 50 EMA & Spot > 200 EMA) AND 12.0 <= VIX < 14.0**:
   * *Action*: Approved for **Put Credit Spread** entry. (Low-fear pullback, statistically has 100% recovery rate).
3. **High-Fear Pullback (Spot <= 50 EMA & Spot > 200 EMA) AND VIX >= 14.0**:
   * *Action*: **DO NOTHING (Sit in Cash)**. (High-fear pullback, >67% chance of breaking 200 EMA).
4. **Bear Regime (Spot <= 200 EMA) OR VIX < 12.0**:
   * *Action*: **DO NOTHING (Sit in Cash)**.

---

## 2. Entry Rules

### Timing
* **Target DTE**: Open the position as close to **45 Days to Expiration (DTE)** as possible (scan between 40 and 50 DTE).
* **Time of Day**: Execute entries near the end of the day (e.g., 15:15 IST).

### Option Selection (The 2-Leg Put Spread)
* **Short Put**: Scan the EOD chain and sell the Put strike whose Close price is closest to **₹90 - ₹100**.
* **Long Put (Protection)**: Buy the Put strike further out whose Close price is closest to **₹15 - ₹20**.

*Coding Note*: Record the **Net Credit Received** (Premium Sold - Premium Bought).

---

## 3. Exit / Management Rules

### Rule A: The Profit Target
* **Take Profit**: Close the position when the MTM profit reaches **50% of the initial Net Credit Received**.

### Rule B: The Time Stop
* **Time Exit**: If the 50% profit target has NOT been hit by **21 DTE**, close the entire position at the market price.

### Rule C: The Hard Stop Loss
* **Initial Stop Loss**: Close the entire position if the total MTM loss reaches **100% of the initial Net Credit Received**.

### Rule D: The Breakeven Stop Adjustment (Winner Protection)
* **Rule**: Once the MTM profit of the spread reaches **25% of the initial Net Credit Received**, update the stop loss to **Breakeven (0% loss)**. 

---

## 4. Backtester Tasks for the Coding Agent

Please run two distinct backtest variations and compare their performance:

1. **Variation A (Responsive Trend)**: Use the **Daily 50 EMA** as the trend filter, with **VIX >= 12.0** for Put Spreads only.
2. **Variation B (Conservative Trend)**: Use the **Daily 200 EMA** as the trend filter, with **VIX >= 12.0** for Put Spreads only.

*Note*: Ensure that slippage of 0.5 per unit and commissions of ₹75-₹100 per cycle are deducted.
