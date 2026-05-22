# FYERS Paper Trading And API Compliance Runbook

This document explains how to configure FYERS API access, validate the April 2026 regulatory requirements, and run our ZLEMA option-buying bot in paper mode before any live order placement is enabled.

This is an operational runbook, not financial advice. Do not enable live order placement until the paper workflow, data checks, signal logs, and risk controls have been reviewed trade-by-trade.

## Sources Checked

Sources checked on 2026-05-21:

- FYERS notice board: New SEBI framework for retail algo trading from April 01, 2026: `https://fyers.in/notice-board/new-sebi-framework-for-retail-algo-trading-from-april-01-2026/`
- FYERS support: New SEBI rules from April 01, 2026: `https://support.fyers.in/portal/en/kb/articles/what-are-the-new-sebi-rules-for-retail-algo-trading-from-april-01-2026`
- FYERS support: Activate new API app after April 1, 2026: `https://support.fyers.in/portal/en/kb/articles/how-do-i-activate-the-new-app-for-api-trading-after-april-1-2026`
- FYERS support: Troubleshoot API order placement restrictions: `https://support.fyers.in/portal/en/kb/articles/how-to-troubleshoot-api-order-placement-restrictions-sebi-algo-rules`
- FYERS support: MPP order behavior: `https://support.fyers.in/portal/en/kb/articles/what-is-market-price-protection-mpp-in-fyers-and-how-does-it-work-for-different-order-types`
- FYERS support: API errors and daily session behavior: `https://support.fyers.in/portal/en/kb/articles/how-to-resolve-api-errors`
- FYERS support: Data websocket usage and limits from the API v3 knowledge base.

## Current Regulatory Reality

From April 1, 2026, FYERS API order placement is governed by the new retail algo framework.

Key points we must design around:

```text
Only the new activated order-placement app can place orders.
The new order app ID type ends with 200.
Old app IDs can still be useful for data/non-transactional APIs, but not order placement.
Order placement is accepted only from the static IP whitelisted against the App ID.
Daily 2FA login is mandatory.
Refresh-token style continuous sessions are discontinued.
Transactional API limit is 10 requests per second.
Market orders are converted to MPP orders by FYERS.
AMO/offline orders are not allowed for API order placement.
Third-party platforms cannot place orders unless approved/empanelled as required.
```

Transactional APIs include:

```text
Single Order
Multi-Order
Multi-Leg Order
Exit Order
Modify Order
Cancel Order
Smart Orders
Smart Exit
```

Non-transactional APIs include:

```text
Market data
Orderbook
Positions
Holdings
Reports
Other account-level data APIs
```

Important distinction:

```text
Static IP validation applies to order requests.
A successful profile, quote, history, orderbook, or position call does not prove that order placement will work from the same IP.
```

## What Paper Trading Means In This Repo

FYERS does not provide a separate paper-trading order endpoint in the Python SDK flow we are using. Therefore, paper trading in this repo means:

```text
Use real FYERS/data/local historical data.
Generate real strategy signals.
Resolve symbols as if we would trade.
Calculate intended entry/exit prices.
Record intended orders and virtual fills.
Do not call FYERS transactional order APIs.
Do not place, modify, cancel, or exit real orders.
```

Our current Flask/React bot is intentionally built this way:

```text
paper mode: allowed
live mode: rejected by backend
real order placement: not implemented yet
```

This gives us a safe runway: we can test login, data readiness, strategy parameters, signal generation, and journal behavior before enabling any live execution code.

## Files Involved

```text
backend/app.py
frontend/src/App.jsx
frontend/src/styles.css
docs/fyers_v3_python_usage_and_strategy_architecture.md
docs/fyers_paper_trading_setup_runbook.md
```

Runtime files are stored under ignored local data:

```text
data/live_bot/fyers_session.json
data/live_bot/buy_bot_config.json
```

These files may contain credentials/tokens. They are ignored by `.gitignore` through the `data/*` rule and should not be committed or shared.

## Prerequisites

### Local Python Environment

Use the repo virtual environment:

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty
.venv/bin/python -m pip install fyers-apiv3==3.1.12
```

Verify imports:

```bash
.venv/bin/python - <<'PY'
from fyers_apiv3 import fyersModel
print('FYERS SDK OK')
PY
```

### Frontend Dependencies

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty/frontend
npm install
npm run build
```

### Market Data Warm-Up

The bot expects enough NIFTY spot history for indicators.

Current local file:

```text
data/processed/nifty_spot_1min.parquet
```

Minimum live readiness gates:

```text
At least 50 valid 5-minute candles
At least 40 valid 15-minute candles if HTF trend is enabled
At least 2 trading days for recovery/pivot context
```

Recommended operating buffer:

```text
10 trading days of 1-minute NIFTY spot/futures candles
```

## FYERS API App Configuration

### Step 1: Open The New API Dashboard

Go to:

```text
https://fyers.in/web/api-dashboard/user-apps
```

Use the new API dashboard flow, not only the older app flow.

### Step 2: Activate The New Order Placement App

FYERS states that after activation:

```text
You receive a new App ID and Secret.
The App ID type should end with 200.
Use this new App ID and Secret for API trading.
Old credentials should not be used for order placement after April 1, 2026.
```

During activation, configure:

```text
Primary static IP: mandatory
Secondary static IP: optional
Redirect URL: mandatory for login/auth code flow
Permissions: select only what the bot needs
API terms: accept in dashboard
```

For our bot, the redirect URL can be a simple URL you control. If running locally, many users use a localhost or personal callback URL, but it must exactly match what you enter in the FYERS app settings.

Example:

```text
http://127.0.0.1:5000/fyers/callback
```

Our app now receives the callback automatically at `/fyers/callback`. After FYERS redirects back with `auth_code` and `state`, the backend validates the state, exchanges the auth code for an access token, stores the session under runtime data, and shows a success page.

Manual auth-code paste is still available in the UI as a fallback if the browser redirect does not complete.

### Step 3: Record Credentials Locally

In the React app:

```text
Buying Bot Login -> FYERS Client ID
Buying Bot Login -> App Secret
Buying Bot Login -> Redirect URI
Generate FYERS Login URL
```

Open the generated FYERS login URL and complete 2FA. If the callback succeeds, the backend saves the token automatically and you can return to the dashboard.

If the callback does not complete, copy the `auth_code` from the redirected URL and paste it into:

```text
Buying Bot Login -> Auth Code
Save Access Token
```

Expected UI result:

```text
FYERS Token: Saved
```

## Static IP Setup

### What IP Must Be Static?

The whitelisted IP must be the public outgoing IP of the machine/server that sends order placement requests.

For a local laptop on home broadband, your public IP may change unless your ISP provides a static IP.

For a cloud server, use the provider's static public IP product:

```text
AWS Elastic IP
GCP Static External IP
Azure Static Public IP
A VPS provider static IPv4
A business ISP static IP
```

### Check Your Current Public IP

Run these from the exact machine that will run the bot:

```bash
curl -4 https://api.ipify.org && echo
curl -4 https://ifconfig.me && echo
curl -4 https://checkip.amazonaws.com
```

All should return the same public IPv4 in a clean setup.

If they differ or return unexpected values, check:

```text
VPN
Proxy
Corporate network
Cloud NAT
Load balancer
Container host NAT
IPv6 vs IPv4 path
```

### Check The Public IP From Python

```bash
.venv/bin/python - <<'PY'
import requests
for url in ['https://api.ipify.org', 'https://ifconfig.me', 'https://checkip.amazonaws.com']:
    try:
        print(url, requests.get(url, timeout=10).text.strip())
    except Exception as exc:
        print(url, exc)
PY
```

The IP printed here should match the primary static IP entered in the FYERS API dashboard.

### Static IP Validation Checklist

```text
Dashboard primary IP equals bot server public IPv4.
Bot is not running through VPN unless that VPN IP is the whitelisted static IP.
Cloud server has a static IP attached, not an ephemeral IP.
Outbound API requests leave from the same static IP.
If using Docker, NAT egress still leaves from the whitelisted host public IP.
If using cloud NAT, whitelist the NAT gateway static IP, not the private VM IP.
```

## Can We Test If FYERS Is Enforcing The IP Limit?

Yes, but with an important caveat.

```text
Non-transactional APIs do not prove static-IP order permission.
Only a transactional order API request can prove order placement is accepted from the whitelisted IP.
```

### Safe Tests That Do Not Place Orders

These are safe and should be done first:

```text
Generate access token successfully.
Call profile/funds/holdings.
Call quotes/history.
Call orderbook/positions.
Confirm dashboard app status shows Connected.
Confirm outgoing public IP matches dashboard IP.
```

These tests prove:

```text
Credentials work.
Daily 2FA/auth flow works.
Data APIs work.
Account APIs work.
The bot server public IP is what you expect.
```

They do not prove:

```text
Transactional order placement from whitelisted IP works.
```

### Transactional IP Test Options

There is no perfectly risk-free transactional IP test unless FYERS provides a broker-side dry-run/sandbox endpoint. The Python SDK order APIs are real order APIs.

Use this hierarchy:

#### Option A: Ask FYERS Support To Validate

Ask FYERS API support to confirm your new App ID and public IP mapping.

Provide:

```text
New App ID ending with 200
Public IP used by the server
Approximate timestamp of failed request if any
Exact error response
```

This is the safest way to validate IP mapping without sending test orders.

#### Option B: Use Dashboard Status Plus Non-Transactional Checks

This is safe but incomplete.

Accept that final order-IP validation happens only when live execution is intentionally enabled.

#### Option C: Controlled Real Order Test

Only do this after paper trading passes and you are intentionally ready for a tiny live test.

Rules:

```text
Use one small, liquid instrument.
Use limit orders only.
Do not use market orders.
Do not use AMO/offlineOrder.
Keep quantity minimum.
Place far enough from market that accidental fill is unlikely, but understand it is still a real order.
Cancel immediately if accepted.
Log request, response, orderbook, and cancellation response.
```

This still uses real transactional APIs and can create real orders. Treat it as live testing, not paper trading.

### Expected Static-IP Error

FYERS troubleshooting docs list errors like:

```text
Request rejected. Orders are only allowed from whitelisted IP addresses. This request was received from IP: XXXXXXXX
```

If you see this:

```text
Do not retry aggressively.
Verify outgoing public IP.
Verify dashboard primary/secondary IP.
Verify you are using new App ID ending with 200.
Verify the token was generated for the same App ID.
Contact FYERS support with App ID, IP, timestamp, and response.
```

## API Rate Limit Rules For Our Bot

FYERS states order API limit:

```text
10 transactional requests per second
```

Our bot should be stricter than the exchange/broker limit:

```text
Max 5 transactional requests per second internally
Max 1 new strategy entry at a time
No retry storm
No websocket reconnect storm
Backoff after error
Stop trading after unknown broker rejection
```

For paper trading, simulate these limits even though we are not placing orders.

Recommended internal throttle:

```python
class OrderThrottle:
    def __init__(self, min_interval_seconds=0.25):
        self.min_interval_seconds = min_interval_seconds
        self.last_request_at = 0.0

    def wait(self):
        import time
        now = time.monotonic()
        sleep_for = self.min_interval_seconds - (now - self.last_request_at)
        if sleep_for > 0:
            time.sleep(sleep_for)
        self.last_request_at = time.monotonic()
```

Use this even before live placement so paper logs reflect real-world timing constraints.

## Order Type Rules We Must Enforce

From April 2026 rules and FYERS behavior:

```text
Do not use type=2 market orders for algo execution.
Use controlled limit orders.
Keep offlineOrder=False always.
Avoid IOC for commodity segments.
Respect product/segment restrictions.
```

For NIFTY option buying:

```text
Entry: aggressive limit buy, not market
Partial exit: limit sell near bid/controlled price
Final exit: limit sell with escalation logic
Stop exit: controlled protective limit or carefully reviewed MPP-compatible behavior
Hard square-off: controlled limit with escalation, then emergency manual fallback if needed
```

Paper trading should log the intended limit price and whether it would have filled based on observed bid/ask/LTP.

## Running The Flask And React App

### Option 1: Flask Serves Built Frontend

Build frontend:

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty/frontend
npm run build
```

Run Flask:

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty
.venv/bin/python backend/app.py
```

Open:

```text
http://127.0.0.1:5000
```

### Option 2: Vite Dev UI Plus Flask API

Terminal 1:

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty
.venv/bin/python backend/app.py
```

Terminal 2:

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty/frontend
npm run dev
```

Open the Vite URL shown in the terminal. If API calls do not reach Flask, use the Flask-served built frontend path instead.

## Paper Trading Workflow

### Phase 0: Backtest Baseline

Before paper trading live sessions, run the ZLEMA option-buying backtest from the UI.

Recommended starting parameters:

```text
Strategy: ZLEMA Option Buyer
Direction: Both
Lots: 1
ZLEMA length: 23
Slope bars: 5
RSI length: 12
Pullback: enabled
15-min trend: enabled
ITM offset: 150
Stop loss: 15%
Partial exit: 25%
Full target: 55%
Move SL after: 27%
Adverse exit: 150 minutes
```

Save this as:

```text
Paper-ZLEMA-Default
```

### Phase 1: Login And Data Readiness

In the UI:

```text
Generate FYERS Login URL
Complete FYERS daily 2FA
Paste auth_code
Save Access Token
Check Data
```

Expected readiness:

```text
Spot file exists: PASS
Spot OHLC columns: PASS
At least 50 valid 5-minute candles: PASS
At least 40 valid 15-minute candles: PASS
At least 2 trading days: PASS
FYERS app credentials saved: PASS
FYERS access token saved: PASS
```

If token is missing but you are only doing local historical paper tests, data gates may still pass. For realistic live paper trading, token should be saved.

### Phase 2: Start Paper Monitor

Select:

```text
Bot Mode: Paper monitor
Start Bot
```

Expected behavior:

```text
Bot status becomes starting/monitoring.
Heartbeat appears in event log.
No real orders are placed.
No transactional FYERS APIs are called.
```

### Phase 3: Paper Signal Log

The next implementation step should add a signal journal. The paper journal should capture:

```text
timestamp
spot OHLC
5-minute candle close
15-minute candle close
ZLEMA
ZLEMA slope condition
RSI
body ratio
pullback condition
HTF trend condition
CE/PE signal decision
selected ATM
selected strike
resolved FYERS option symbol
intended entry limit price
virtual fill status
exit levels
virtual exit reason
paper PnL
```

Do not move to live testing until at least 10-20 paper signals have been reviewed.

### Phase 4: Manual Shadow Trading

For each paper signal:

```text
Let the bot produce the intended trade.
Manually check FYERS Web option chain.
Verify strike and expiry are correct.
Verify bid/ask spread is acceptable.
Do not place API orders.
If desired, place a manual trade separately and compare with bot paper fill.
```

This helps separate strategy quality from API execution risk.

### Phase 5: Controlled Live Readiness Review

Only after paper trading passes:

```text
Static IP confirmed
New App ID ending 200 confirmed
Daily 2FA flow confirmed
Order websocket plan ready
Order throttling implemented
Limit-order-only execution implemented
Kill switch implemented
Manual emergency exit plan ready
```

Then we can add live execution behind a second explicit safety lock.

## Paper Trading Checklist For Each Day

Before market open:

```text
Confirm internet/server is on the whitelisted static IP.
Run public IP commands.
Login to FYERS and save daily access token.
Check FYERS app status is Connected.
Run Check Data in UI.
Confirm NIFTY historical warm-up loaded.
Confirm bot mode is Paper monitor.
Confirm no real order placement is enabled.
Save current parameters.
```

During market:

```text
Start Bot.
Monitor heartbeat.
Record paper signals.
Compare selected option symbols with FYERS Web.
Check if intended limit prices are realistic.
Watch for stale data warnings.
Do not modify parameters mid-trade unless testing intentionally.
```

After market:

```text
Stop Bot.
Export or copy paper signal logs once implemented.
Compare paper trades with chart behavior.
Review missed fills and slippage assumptions.
Update parameters only after review.
Record notes in a daily trading journal.
```

## How To Interpret Common Failures

### Login URL Does Not Work

Check:

```text
Client ID is from new activated app.
Redirect URI exactly matches dashboard.
Secret belongs to the same app.
Daily 2FA is completed.
```

### Access Token Exchange Fails

Check:

```text
Auth code was copied fully.
Auth code has not expired.
Client ID/secret are same as login URL generation.
System clock is correct.
```

### Static IP Rejection On Order Test

Check:

```text
Request came from expected public IP.
Dashboard IP matches request IP.
No VPN/proxy/cloud NAT mismatch.
Using new App ID ending 200.
Token generated using same App ID.
```

### Data Readiness Fails

Check:

```text
Spot file path is correct.
Spot file has timestamp/open/high/low/close columns.
There are enough historical candles.
Timezone is interpreted correctly.
```

### Bot Starts But Shows Waiting

This means the paper bot is alive but one or more readiness gates are failing. Read the readiness chips in the UI.

## What We Still Need To Build Before Live Orders

The current implementation is intentionally not a live trading bot yet. Before live order placement, add:

```text
FYERS data websocket ingestion
NIFTY live candle builder
ZLEMA live signal evaluator
Option-chain symbol resolver
Option quote/depth validator
Paper signal journal
Virtual fill simulator
Order websocket listener
Order throttle
Limit-order execution module
Partial-fill handler
Kill switch
Daily max-loss guard
Manual emergency square-off playbook
```

## Final Go/No-Go Criteria

Do not enable live API order placement unless all are true:

```text
At least 5 full paper sessions completed.
No unexplained signal mismatches.
No stale data incidents during signal windows.
Static IP and new App ID verified.
Daily 2FA token flow is reliable.
Order placement design uses only controlled limit orders.
Transactional API throttling is implemented.
Manual kill switch is tested.
Live mode requires explicit confirmation and cannot start accidentally.
```

If any item is not true, continue paper trading.

## Quick Command Reference

Check public IP:

```bash
curl -4 https://api.ipify.org && echo
```

Run backend:

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty
.venv/bin/python backend/app.py
```

Build frontend:

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty/frontend
npm run build
```

Verify backend routes:

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty
.venv/bin/python - <<'PY'
from backend.app import app
client = app.test_client()
print(client.get('/api/health').json)
print(client.get('/api/fyers/session').json)
print(client.get('/api/buy-bot/status').json['status'])
PY
```

Check data readiness:

```bash
cd /Users/ananthu/Desktop/new_repos/backtest-nifty
.venv/bin/python - <<'PY'
from backend.app import build_data_readiness
result = build_data_readiness({'spot_file': 'data/processed/nifty_spot_1min.parquet', 'use_htf_trend': True})
print(result['ready'])
for check in result['checks']:
    print(check['ok'], check['label'], '-', check['detail'])
PY
```
