# Trading Infrastructure And Daily Authentication Recommendation

This document answers two practical questions:

1. How much of FYERS daily authentication can we automate after the April 2026 changes?
2. What is the best cheap-but-robust infrastructure for running our paper/live trading bot without relying on daily parquet files?

Sources checked on 2026-05-21:

- FYERS notice: New SEBI framework for retail algo trading from April 01, 2026: `https://fyers.in/notice-board/new-sebi-framework-for-retail-algo-trading-from-april-01-2026/`
- FYERS support: Activate the new API app after April 1, 2026: `https://support.fyers.in/portal/en/kb/articles/how-do-i-activate-the-new-app-for-api-trading-after-april-1-2026`
- Oracle Cloud Free Tier: `https://www.oracle.com/cloud/free/`
- AWS Lightsail pricing: `https://aws.amazon.com/lightsail/pricing/`
- AWS Lightsail FAQ: `https://aws.amazon.com/lightsail/faq/`
- DigitalOcean Droplet pricing: `https://www.digitalocean.com/pricing/droplets`
- DigitalOcean Reserved IP pricing: `https://docs.digitalocean.com/products/networking/reserved-ips/details/pricing/`

## Short Recommendation

Use this setup first:

```text
Server: AWS Lightsail or DigitalOcean VPS with static IPv4
Size: 1 GB RAM minimum, 2 GB preferred
Database: PostgreSQL on the same VPS
Bot runtime: Flask backend + Python bot process under systemd
Frontend: built React files served by Flask or Nginx
Backups: nightly encrypted PostgreSQL dump to object storage
Authentication: semi-automated daily login, not fully automated 2FA bypass
```

My practical pick:

```text
Best cheap production pick: AWS Lightsail 1 GB or 2 GB in Mumbai
Best simple developer pick: DigitalOcean 1 GB or 2 GB in Bangalore/Singapore
Best zero-cost experiment: Oracle Cloud Always Free, but not my first choice for real money trading
```

Why:

```text
Broker order requests must leave from a whitelisted static IP.
A single VPS gives us one stable egress IP.
PostgreSQL gives us reliable state, journal, signals, candles, and audit history.
Keeping DB and bot on the same VPS is cheaper and simpler than managed DB.
```

## Daily FYERS Authentication: What Can Be Automated?

### Regulatory Constraint

FYERS states that from April 1, 2026:

```text
Daily 2FA authentication is required once every trading day.
Continuous refresh-token sessions are no longer supported.
```

This means we should not design the system around unattended refresh-token renewal.

### Can We Fully Automate Daily Login?

In a compliant and stable design: no.

We can automate everything around the login, but the user should still complete the FYERS 2FA step each trading day.

Safe automation:

```text
Generate the FYERS auth URL automatically every morning.
Open or display the login URL in the dashboard.
Receive the redirect automatically in our Flask server.
Extract auth_code from callback URL.
Exchange auth_code for access_token.
Store the token securely for that trading day.
Show app/session status in the UI.
Block trading if token is missing or expired.
```

Do not automate or bypass:

```text
FYERS user login credentials
TOTP generation from a stored 2FA seed
OTP interception from SMS/email
Headless browser login that hides the 2FA step
Refresh-token replacement flow
```

There are unofficial scripts on the internet that automate broker logins using TOTP seeds or browser automation. I do not recommend that for this bot because:

```text
It may violate the intent of mandatory daily 2FA.
It stores highly sensitive login/2FA secrets on a server.
It can break without warning when FYERS changes UI/API behavior.
It creates a much larger security blast radius if the VPS is compromised.
```

### Best Daily Auth Workflow

Use a semi-automated flow:

```text
08:45 IST: Bot sends reminder: FYERS login required.
User opens dashboard.
User clicks Generate FYERS Login URL.
User completes FYERS login + 2FA.
FYERS redirects to our callback URL.
Backend exchanges auth_code for access_token.
Dashboard shows Token Saved / App Connected.
Bot enables paper/live data checks.
```

This is fast, compliant, and robust.

### Better UX We Should Build Next

Currently our UI asks the user to paste `auth_code`. Better flow:

```text
Add Flask route: /fyers/callback
Set FYERS Redirect URL to: http://SERVER_IP:5000/fyers/callback
After FYERS login, callback receives auth_code automatically.
Backend exchanges token automatically.
UI shows Login Complete.
```

Recommended callback behavior:

```python
@app.get('/fyers/callback')
def fyers_callback():
    auth_code = request.args.get('auth_code') or request.args.get('code')
    state = request.args.get('state')
    # validate state, exchange auth_code, save access_token
    return 'FYERS login complete. You can close this tab.'
```

Add a random `state` value for CSRF protection:

```text
Generate state before login.
Store state locally.
Require callback state to match.
Reject callback if state is missing or mismatched.
```

## Why Parquet Is Not Enough For Live Trading

Parquet is good for backtests and historical datasets. It is not ideal as the primary live trading store.

Problems with parquet for live trading:

```text
Not transactional for frequent small writes.
Harder to update order state safely.
Not ideal for concurrent bot/UI reads and writes.
Not good for audit tables with many event types.
Recovery logic becomes awkward.
Partial writes can be painful if process crashes.
```

For live trading, we need a database that can answer:

```text
What is the latest token/session state?
What bot config was active when this signal fired?
Which orders did we intend to send?
Which fills did broker confirm?
What position state should we recover after restart?
What candles/signals were available at that exact time?
Why did we skip or enter a trade?
```

Use PostgreSQL for this.

## Recommended Database

### Pick PostgreSQL

Use PostgreSQL as the source of truth.

Why PostgreSQL:

```text
Reliable transactions
Good indexing
JSONB for raw broker payloads
Time-series tables work well enough for our scale
Easy backups with pg_dump/WAL tools
Easy local development
Mature operational tooling
Can later add TimescaleDB if needed
```

Do not start with MongoDB, Firebase, or a custom file store. They add complexity without solving our main problem better than Postgres.

### Do We Need TimescaleDB?

Not immediately.

Use plain PostgreSQL first. Add TimescaleDB only if we later store high-volume ticks for many symbols.

Our first bot only needs:

```text
NIFTY 1-minute candles
NIFTY 5-minute candles
NIFTY 15-minute candles
Selected option ticks/quotes while a trade is open
Signals
Virtual orders
Fills
Positions
Events
```

That is small enough for normal PostgreSQL.

### SQLite?

SQLite is acceptable for quick local prototypes, but not the recommended production store.

Use SQLite only if:

```text
single process
local paper trading only
no remote UI users
no concurrent writes
```

Move to Postgres before serious paper/live trading.

## Database Schema Recommendation

Create these tables first.

### sessions

Stores daily FYERS auth/session metadata.

```sql
CREATE TABLE sessions (
  id BIGSERIAL PRIMARY KEY,
  broker TEXT NOT NULL DEFAULT 'fyers',
  app_id TEXT NOT NULL,
  trading_date DATE NOT NULL,
  access_token_encrypted TEXT,
  token_saved_at TIMESTAMPTZ,
  expires_at TIMESTAMPTZ,
  status TEXT NOT NULL,
  raw_response JSONB DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (broker, app_id, trading_date)
);
```

### bot_configs

Stores strategy parameters exactly as used.

```sql
CREATE TABLE bot_configs (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  strategy TEXT NOT NULL,
  mode TEXT NOT NULL,
  config JSONB NOT NULL,
  is_active BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

### candles

Stores generated candles. Use this for NIFTY and selected options.

```sql
CREATE TABLE candles (
  id BIGSERIAL PRIMARY KEY,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  ts TIMESTAMPTZ NOT NULL,
  open NUMERIC(14, 4) NOT NULL,
  high NUMERIC(14, 4) NOT NULL,
  low NUMERIC(14, 4) NOT NULL,
  close NUMERIC(14, 4) NOT NULL,
  volume BIGINT,
  source TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (symbol, timeframe, ts)
);

CREATE INDEX candles_symbol_tf_ts_idx ON candles (symbol, timeframe, ts DESC);
```

### option_chain_snapshots

Stores option-chain snapshots so we can debug expiry/strike selection later.

```sql
CREATE TABLE option_chain_snapshots (
  id BIGSERIAL PRIMARY KEY,
  underlying TEXT NOT NULL,
  expiry DATE NOT NULL,
  captured_at TIMESTAMPTZ NOT NULL,
  chain JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX option_chain_snapshots_lookup_idx
ON option_chain_snapshots (underlying, expiry, captured_at DESC);
```

### signals

Stores every evaluated strategy signal and skip reason.

```sql
CREATE TABLE signals (
  id BIGSERIAL PRIMARY KEY,
  strategy TEXT NOT NULL,
  bot_config_id BIGINT REFERENCES bot_configs(id),
  ts TIMESTAMPTZ NOT NULL,
  symbol TEXT NOT NULL,
  side TEXT,
  decision TEXT NOT NULL,
  reason TEXT,
  indicators JSONB NOT NULL,
  selected_contract JSONB DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX signals_strategy_ts_idx ON signals (strategy, ts DESC);
```

### paper_orders

Stores virtual orders in paper mode.

```sql
CREATE TABLE paper_orders (
  id BIGSERIAL PRIMARY KEY,
  signal_id BIGINT REFERENCES signals(id),
  strategy TEXT NOT NULL,
  symbol TEXT NOT NULL,
  side TEXT NOT NULL,
  qty INTEGER NOT NULL,
  order_type TEXT NOT NULL,
  limit_price NUMERIC(14, 4),
  status TEXT NOT NULL,
  virtual_fill_price NUMERIC(14, 4),
  virtual_fill_ts TIMESTAMPTZ,
  metadata JSONB DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

### broker_orders

For future live mode. Keep separate from paper orders.

```sql
CREATE TABLE broker_orders (
  id BIGSERIAL PRIMARY KEY,
  strategy TEXT NOT NULL,
  broker TEXT NOT NULL DEFAULT 'fyers',
  broker_order_id TEXT,
  symbol TEXT NOT NULL,
  side TEXT NOT NULL,
  qty INTEGER NOT NULL,
  order_type TEXT NOT NULL,
  limit_price NUMERIC(14, 4),
  status TEXT NOT NULL,
  request_payload JSONB NOT NULL,
  response_payload JSONB DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX broker_orders_broker_order_id_idx ON broker_orders (broker_order_id);
```

### positions

Stores paper/live strategy position state.

```sql
CREATE TABLE positions (
  id BIGSERIAL PRIMARY KEY,
  strategy TEXT NOT NULL,
  mode TEXT NOT NULL,
  symbol TEXT NOT NULL,
  side TEXT NOT NULL,
  qty INTEGER NOT NULL,
  entry_price NUMERIC(14, 4),
  exit_price NUMERIC(14, 4),
  status TEXT NOT NULL,
  opened_at TIMESTAMPTZ,
  closed_at TIMESTAMPTZ,
  exit_reason TEXT,
  pnl NUMERIC(14, 2),
  state JSONB DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

### bot_events

Append-only operational log.

```sql
CREATE TABLE bot_events (
  id BIGSERIAL PRIMARY KEY,
  level TEXT NOT NULL,
  component TEXT NOT NULL,
  message TEXT NOT NULL,
  data JSONB DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX bot_events_created_at_idx ON bot_events (created_at DESC);
```

## Infrastructure Options Compared

### Option A: Oracle Cloud Always Free

Pros:

```text
Can be zero-cost.
Always Free includes compute and database-related services.
Can work for paper trading or low-cost experiments.
```

Cons:

```text
Free capacity can be hard to obtain in some regions.
Accounts/resources may face idle/abuse controls.
Operational experience is less predictable for beginners.
Not my first choice for real-money trading reliability.
```

Use Oracle if:

```text
You want the cheapest experiment.
You are comfortable with OCI networking.
You accept that free-tier reliability/support may be less predictable.
```

### Option B: AWS Lightsail

Pros:

```text
Predictable monthly price.
Static IP is included in Lightsail features.
Mumbai region available.
Good enough reliability for a small bot.
Simpler than full EC2/VPC setup.
```

Official pricing page currently lists Linux bundles with public IPv4 starting at:

```text
$5/month: 0.5 GB RAM, 2 vCPU, 20 GB SSD
$7/month: 1 GB RAM, 2 vCPU, 40 GB SSD
$12/month: 2 GB RAM, 2 vCPU, 60 GB SSD
```

Use Lightsail if:

```text
You want a simple VPS with static IP and predictable cost.
You prefer AWS Mumbai for Indian market latency.
You are okay managing PostgreSQL yourself.
```

My suggested size:

```text
Minimum: $7/month 1 GB RAM
Preferred: $12/month 2 GB RAM
```

### Option C: DigitalOcean Droplet

Pros:

```text
Very simple UI.
Predictable pricing.
Reserved IPs are free while assigned to a Droplet.
Basic Droplets start at $4/month.
Good documentation and developer experience.
```

Official pricing currently lists Basic Droplets starting at:

```text
$4/month: 512 MB RAM, 1 vCPU, 10 GB SSD
$6/month: 1 GB RAM, 1 vCPU, 25 GB SSD
$12/month: 2 GB RAM, 1 vCPU, 50 GB SSD
```

Use DigitalOcean if:

```text
You want the easiest VPS experience.
You are okay with Bangalore/Singapore region choices depending on availability.
You want simple reserved IP management.
```

My suggested size:

```text
Minimum: $6/month 1 GB RAM
Preferred: $12/month 2 GB RAM
```

## Final Infrastructure Pick

For our bot, choose one of these two.

### Cheapest Serious Setup

```text
Provider: DigitalOcean
Plan: 1 GB Basic Droplet
Estimated cost: about $6/month
IP: Reserved IP attached to Droplet
DB: PostgreSQL on same Droplet
Backups: nightly pg_dump to Backblaze B2 or S3-compatible storage
```

This is the lowest paid setup I would consider for serious paper trading.

### Best Cheap Production Setup

```text
Provider: AWS Lightsail Mumbai
Plan: 2 GB Linux bundle
Estimated cost: about $12/month
IP: Lightsail static IP
DB: PostgreSQL on same instance
Backups: nightly pg_dump to S3 or Backblaze B2
Process manager: systemd
Reverse proxy: Nginx optional
```

This is my preferred setup for live-readiness because it has more RAM headroom and predictable networking.

## Deployment Layout

Use this directory layout on the VPS:

```text
/opt/backtest-nifty/
  backend/
  frontend/
  scripts/
  docs/
  live_trading/
  .venv/
  .env
  data/
    live_bot/
    exports/
```

Use PostgreSQL for runtime data, not parquet.

Keep parquet only for:

```text
historical research
large backtest datasets
offline archival exports
```

## Server Setup Commands

Example for Ubuntu 24.04:

```bash
sudo apt update
sudo apt install -y python3.12-venv python3-pip nodejs npm postgresql postgresql-contrib nginx ufw git
```

Create app user:

```bash
sudo adduser trader
sudo usermod -aG sudo trader
```

Create database:

```bash
sudo -u postgres psql
```

Inside psql:

```sql
CREATE USER trading_bot WITH PASSWORD 'CHANGE_ME_STRONG_PASSWORD';
CREATE DATABASE trading OWNER trading_bot;
\q
```

Set `.env`:

```bash
DATABASE_URL=postgresql://trading_bot:CHANGE_ME_STRONG_PASSWORD@127.0.0.1:5432/trading
FYERS_REDIRECT_URI=http://YOUR_STATIC_IP:5000/fyers/callback
APP_ENV=production
BOT_MODE=paper
```

Firewall:

```bash
sudo ufw allow OpenSSH
sudo ufw allow 5000/tcp
sudo ufw enable
```

For production, prefer HTTPS with Nginx and a domain, but do not let HTTPS work delay paper trading.

## Process Management

Use systemd for the Flask/bot backend.

Example service:

```ini
[Unit]
Description=NIFTY Trading Bot Backend
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
User=trader
WorkingDirectory=/opt/backtest-nifty
EnvironmentFile=/opt/backtest-nifty/.env
ExecStart=/opt/backtest-nifty/.venv/bin/python backend/app.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Install:

```bash
sudo nano /etc/systemd/system/nifty-bot.service
sudo systemctl daemon-reload
sudo systemctl enable nifty-bot
sudo systemctl start nifty-bot
sudo systemctl status nifty-bot
```

## Backup Plan

Minimum backup:

```bash
mkdir -p /opt/backups/trading
pg_dump "$DATABASE_URL" | gzip > /opt/backups/trading/trading_$(date +%F).sql.gz
```

Better backup:

```text
Nightly pg_dump
Upload encrypted dump to Backblaze B2 or S3
Keep 30 daily backups
Keep 12 monthly backups
Test restore once per month
```

Restore test command:

```bash
gunzip -c trading_YYYY-MM-DD.sql.gz | psql "$DATABASE_URL"
```

## Security Rules

```text
Never commit .env or token files.
Do not store FYERS password or TOTP seed on the server.
Encrypt access tokens before storing in PostgreSQL if possible.
Restrict SSH to your IP where practical.
Use SSH keys, not password login.
Keep the VPS patched.
Expose only ports 22, 80/443, or 5000 during testing.
Use HTTPS before live trading.
```

## Daily Operating Workflow On VPS

Morning:

```text
Server already running from systemd.
User opens dashboard.
User completes FYERS daily 2FA login.
Backend receives/saves token.
Bot runs data readiness checks.
Paper bot starts.
```

During market:

```text
Bot stores candles in PostgreSQL.
Bot stores signals in PostgreSQL.
Bot stores paper orders/virtual fills in PostgreSQL.
Dashboard reads status from PostgreSQL/API.
```

After market:

```text
Bot stops new entries.
Bot writes final day summary.
Nightly backup runs.
Review signal/order journal.
```

## Implementation Plan For This Repo

### Phase 1: Add PostgreSQL Layer

Add dependencies:

```bash
.venv/bin/python -m pip install sqlalchemy psycopg[binary] alembic cryptography
```

Add modules:

```text
backend/db.py
backend/models.py
backend/repositories.py
backend/migrations/
```

Move from JSON files to DB:

```text
FYERS session
Bot config
Bot events
Readiness checks
```

### Phase 2: Add Auth Callback

Add:

```text
GET /fyers/callback
POST /api/fyers/start-login
GET /api/fyers/session
```

Flow:

```text
start-login creates state
user completes FYERS 2FA
callback receives code/auth_code
backend exchanges token
session saved in PostgreSQL
UI shows connected
```

### Phase 3: Add Paper Trading Tables

Write to DB:

```text
candles
signals
paper_orders
positions
bot_events
option_chain_snapshots
```

### Phase 4: Replace Parquet Daily Dependency

Use this rule:

```text
Historical backtest can still read parquet.
Live/paper trading reads/writes PostgreSQL.
Startup warm-up fetches FYERS history into PostgreSQL candles table.
Websocket updates append to PostgreSQL candles/signals/events.
```

### Phase 5: Prepare Live Execution

Do only after paper mode is stable:

```text
order throttle
limit-order-only execution
order websocket reconciliation
kill switch
static IP validation
manual emergency playbook
```

## Cost Summary

Approximate monthly cost:

| Setup | Monthly Cost | Good For | Notes |
|---|---:|---|---|
| Oracle Always Free | $0 | experiments | Cheapest, but less predictable for real-money ops |
| DigitalOcean 1 GB | about $6 | serious paper trading | Reserved IP free while assigned |
| DigitalOcean 2 GB | about $12 | paper/live-ready | Better DB headroom |
| AWS Lightsail 1 GB | about $7 | serious paper trading | Static IP included in Lightsail features |
| AWS Lightsail 2 GB | about $12 | preferred cheap production | Better RAM and Mumbai option |
| Managed PostgreSQL | $15+ extra | lower DB ops | Not needed at our current scale |

## Final Answer

For this project, I would not try to fully automate FYERS daily 2FA. I would automate the login URL, callback, token exchange, storage, reminder, and status checks, while keeping the user-completed 2FA step manual.

For infrastructure, I would use:

```text
AWS Lightsail Mumbai 2 GB VPS
Static IP attached and whitelisted in FYERS
PostgreSQL on the same VPS
Flask + bot under systemd
React built and served by Flask/Nginx
Nightly encrypted database backup
```

If we want the absolute cheapest paid setup:

```text
DigitalOcean 1 GB Droplet + Reserved IP + PostgreSQL on same Droplet
```

If we want free experimentation:

```text
Oracle Cloud Always Free, but do not rely on it as the first real-money production host.
```
