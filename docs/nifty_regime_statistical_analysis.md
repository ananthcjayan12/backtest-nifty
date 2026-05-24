# Nifty 50 & India VIX: Historical Regime & Pullback Analysis (2015 - 2026)

This document provides a statistically rigorous, data-backed analysis of the Nifty 50 index and the India VIX over a **2,783 trading day period** (January 9, 2015 to April 8, 2026) to define high-expectancy trading rules and eliminate curve-fitting.

---

## 1. VIX Distribution & Volatility Baselines
To understand what constitutes "low volatility" or "high fear," we analyze the historical distribution of the India VIX across the entire period and under different trend regimes:

| Regime / State | Count (Days) | Mean VIX | 25th Pctl VIX | Median (50th) VIX | 75th Pctl VIX | Max VIX |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **All Market (11 Years)** | **2,783** | **16.64** | **13.21** | **15.35** | **18.39** | **81.90** |
| **Bull Regime (Spot > 200 EMA)** | **2,156** | **15.33** | **12.59** | **14.52** | **17.09** | **28.62** |
| **Bear Regime (Spot <= 200 EMA)** | **627** | **21.16** | **16.28** | **18.05** | **21.75** | **81.90** |

### Key Takeaways:
* **The Volatility Floor**: The median VIX in a bull market is **14.52**, and the 25th percentile is **12.59**. Entering option-selling campaigns when VIX is below **12.0** puts you in the bottom 15% of historical volatility. In this zone, options are underpriced, and any minor market correction triggers a rapid volatility expansion that inflates option prices and hits stop losses.
* **Regime Shifts**: In bear regimes (Spot <= 200 EMA), the median VIX shifts upward to **18.05**, indicating sustained market stress.

---

## 2. Testing the "Violent Bear Market Rally" Hypothesis
We measure the Rate of Change (ROC) over 5-day and 10-day windows when Nifty is in a Bull Regime (Spot > 200 EMA) versus a Bear Regime (Spot <= 200 EMA) to determine if selling Calls during down-trends is viable.

| Metric | Bull Regime (Spot > 200 EMA) | Bear Regime (Spot <= 200 EMA) |
| :--- | :---: | :---: |
| **5-Day ROC Std Dev** | **1.78%** | **3.24%** (Almost 2x volatility) |
| **Max 5-Day Rally** | **+9.37%** | **+10.49%** (Short-covering spike) |
| **99th Percentile 5-Day Rally** | **+5.37%** | **+7.80%** |
| **10-Day ROC Std Dev** | **2.38%** | **4.72%** (2x volatility) |
| **Max 10-Day Rally** | **+11.01%** | **+15.87%** (Massive V-shape recovery) |
| **99th Percentile 10-Day Rally** | **+6.88%** | **+11.97%** |

### Key Takeaway:
* **Why Call Selling Fails in Bear Markets**: In Indian markets, down-trends are highly volatile. A 10-day rally in a bear market can reach up to **+15.87%** (99th percentile is **+11.97%**). For a 45 DTE Call Credit Spread, a rapid 10-12% move against you in 2 weeks will run over your short strike and trigger maximum losses. The statistics confirm that **selling calls during bear markets has negative expectancy** due to these violent, high-volatility short-covering rallies.

---

## 3. Pullback Analysis & VIX Gating
We analyze every instance (71 events) where the Daily Close crossed **below the 50 EMA** while remaining **above the 200 EMA** (representing a pullback in a primary bull trend). We track the maximum drawdown (from the cross date close) and the recovery rate over the next 45 calendar days, gated by the VIX value at the time of the cross:

| VIX Gate at 50 EMA Cross | Event Count | Recovery Rate (Back above 50 EMA) | Broke 200 EMA Rate | Median Max Drawdown | 10th Percentile Max Drawdown |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **VIX < 14.0** (Low Fear) | **22** | **100.0%** | **22.7%** | **-2.20%** | **-6.74%** |
| **VIX >= 14.0** (High Fear) | **49** | **95.9%** | **67.3%** | **-5.90%** | **-16.62%** |
| **VIX < 14.5** (Low Fear) | **30** | **100.0%** | **36.7%** | **-3.43%** | **-8.60%** |
| **VIX >= 14.5** (High Fear) | **41** | **95.1%** | **65.9%** | **-4.75%** | **-11.64%** |

### Gating Insights:
1. **The VIX < 14.0 Rule**: 
   * When Nifty crosses below the 50 EMA and VIX is **below 14.0**, it is historically a "low-fear pullback" (or a bear trap). 
   * The recovery rate back above the 50 EMA is **100.0%** over the next 45 days. 
   * The median drawdown is a shallow **-2.20%**, and only **22.7%** of these events go on to break the 200 EMA.
   * *Conclusion*: This is the ideal environment to sell **Put Credit Spreads**, as the risk of a major trend breakdown is extremely low.
2. **The VIX >= 14.0 / 14.5 Warning**:
   * When Nifty crosses below the 50 EMA and VIX is **14.0 or higher**, the market is expressing genuine fear.
   * **67.3%** of these events lead to a breakdown below the 200 EMA. 
   * The 10th percentile drawdown cascades to **-16.62%** (e.g. a deep correction).
   * *Conclusion*: If the cross occurs with high VIX, do NOT sell Puts. The market is highly likely to continue crashing, which will blow past your Put protection.

---

## 4. Statistically Grounded Playbook Rules

Based on this 11-year dataset, we formulate the following rules:

1. **Put Credit Spreads ONLY**: Completely discard Call Credit Spreads. The structural upward bias of Nifty and the 2x volatility/extreme short-covering rallies in bear markets make Call selling a low-probability, high-risk trade.
2. **Bull Regime Filter**: Only enter Put Credit Spreads when the Daily Spot Close is **above the Daily 200 EMA** (identifying the primary uptrend).
3. **The Entry Window**:
   * **Base Entry**: Enter when Nifty is above both the 50 EMA and 200 EMA, and **VIX >= 12.0** (ensuring fatter premiums and avoiding the volatility floor trap).
   * **Pullback Entry (High Probability)**: If Nifty crosses below the 50 EMA but remains above the 200 EMA, only enter Puts if **VIX < 14.0**. If VIX >= 14.0, sit in cash, as a deeper correction (> 67% chance of breaking the 200 EMA) is likely underway.
