# Coolify Docker Deployment HLD

This document describes the high-level design for deploying the NIFTY trading dashboard and bot on a Hostinger VPS running Coolify.

Sources checked on 2026-05-21:

- Coolify Docker Compose docs: `https://coolify.io/docs/knowledge-base/docker/compose`
- Coolify environment variable docs: `https://coolify.io/docs/knowledge-base/environment-variables`
- Coolify health check docs: `https://coolify.io/docs/knowledge-base/health-checks`
- Coolify persistent storage docs: `https://coolify.io/docs/knowledge-base/persistent-storage`
- Docker Compose volume reference: `https://docs.docker.com/reference/compose-file/volumes/`

## Goal

Deploy one self-contained application stack:

```text
React UI
  served as static files by Flask/Gunicorn
Flask API
  strategy config, FYERS auth, bot control, paper trading APIs
PostgreSQL
  durable storage for sessions, configs, candles, signals, paper orders, events
Docker volumes
  runtime data and database persistence
Coolify proxy
  HTTPS/domain routing to the web container
```

The stack must be easy to deploy from Git in Coolify and safe for paper trading first.

## Non-Goals For This Phase

```text
No live order placement enablement.
No managed external database dependency.
No parquet market-data bundle inside the image.
No Kubernetes.
No multi-server high availability.
```

The first deployment is a robust single-VPS paper/live-readiness setup.

## Deployment Architecture

```text
User Browser
    |
    | HTTPS domain managed by Coolify proxy
    v
Coolify / Traefik Proxy
    |
    | forwards to port 5000 inside app container
    v
web container
    |-- Gunicorn
    |-- Flask API
    |-- built React assets under frontend/dist
    |-- FYERS auth endpoints
    |-- buying bot paper-mode endpoints
    |
    | DATABASE_URL
    v
postgres container
    |-- PostgreSQL 16
    |-- persistent Docker volume
```

## Container Services

### web

Responsibilities:

```text
Serve React frontend.
Expose Flask API.
Run FYERS login/token endpoints.
Run buying bot paper-mode control loop.
Perform readiness checks.
Later: connect to DB repositories and live websocket ingestion.
```

Build strategy:

```text
Stage 1: Node builds frontend.
Stage 2: Python installs backend dependencies.
Stage 2 copies backend, scripts, docs, strategy logic, and built frontend/dist.
Run with Gunicorn on 0.0.0.0:5000.
```

Runtime port:

```text
5000
```

Coolify should route the configured domain to this service/port.

### postgres

Responsibilities:

```text
Store bot state.
Store FYERS session metadata.
Store strategy configs.
Store candles/signals/paper orders/events after DB phase is implemented.
```

Storage:

```text
pg_data Docker volume mounted at /var/lib/postgresql/data
```

Postgres is internal-only. It should not be exposed publicly.

## Persistent Storage

Use two named Docker volumes:

```text
pg_data: PostgreSQL data directory
app_data: local runtime files used before all state is moved to DB
```

`app_data` is mounted at:

```text
/app/data
```

This keeps local runtime files persistent across deployments:

```text
data/live_bot/fyers_session.json
data/live_bot/buy_bot_config.json
data/strategy_settings/*.json
```

Important: historical parquet data is intentionally not copied into the Docker image. Live/paper trading should migrate toward PostgreSQL. If old backtests are needed in the container, upload/import data separately or mount a dedicated data volume.

## Environment Variables

Required in Coolify:

```text
POSTGRES_DB=trading
POSTGRES_USER=trading_bot
POSTGRES_PASSWORD=<strong password>
DATABASE_URL=postgresql://trading_bot:<strong password>@postgres:5432/trading
APP_ENV=production
BOT_MODE=paper
PORT=5000
```

Optional:

```text
FYERS_REDIRECT_URI=https://your-domain.example/fyers/callback
TOKEN_ENCRYPTION_KEY=<future Fernet key>
```

Coolify can inject these as environment variables. For Docker Compose deployments, Coolify supports runtime `.env` handling and compose variables.

## Health Checks

The app exposes:

```text
GET /api/health
```

Container healthcheck calls:

```text
http://127.0.0.1:5000/api/health
```

Coolify health checks should match the internal service port. If the container is unhealthy, Coolify may not route traffic.

## Static IP And FYERS

FYERS order placement requires a whitelisted static public IP. In this architecture:

```text
Outgoing FYERS API requests come from the Hostinger VPS public IP.
Whitelist that VPS public IP in the FYERS API dashboard.
Do not run order placement from a laptop while the FYERS app is whitelisted to the VPS.
```

For paper mode, no transactional order APIs are called.

## Docker Image Contents

Included:

```text
backend/
frontend/dist/
scripts/
docs/
new_logic.py
requirements.txt
```

Excluded by `.dockerignore`:

```text
.git
.venv
frontend/node_modules
frontend/dist
data/processed
data/cache
data/sample outputs
logs
.env files
```

This keeps image builds small and avoids leaking local runtime secrets.

## Coolify Deployment Model

Use Coolify's Docker Compose deployment type.

Recommended flow:

```text
Push repo to GitHub/Git provider.
In Coolify, create new resource from repository.
Choose Docker Compose build pack.
Set docker-compose.yml as compose file.
Set required environment variables.
Set domain on web service, port 5000.
Deploy.
Open /api/health.
Open the React UI.
```

Coolify docs note that compose service ports tell Coolify/proxy where traffic should go inside the container. Do not expose PostgreSQL publicly.

## Security Design

```text
Only web service is routed publicly.
Postgres is internal to Docker network.
Secrets are injected through Coolify environment variables.
Runtime token files are in Docker volume, not in Git.
No FYERS password or TOTP seed is stored.
Live mode remains locked until execution layer is reviewed.
```

Before real live order placement:

```text
Use HTTPS domain.
Restrict admin dashboard access if possible.
Add app-level login/auth for the bot UI.
Encrypt stored access tokens.
Add DB migrations and backups.
```

## Operational Commands

Local build:

```bash
docker build -t backtest-nifty .
```

Local compose run:

```bash
cp .env.example .env
# edit passwords
docker compose up --build
```

Health check:

```bash
curl http://127.0.0.1:5000/api/health
```

View logs:

```bash
docker compose logs -f web
```

Stop:

```bash
docker compose down
```

Stop and delete DB volume only when intentionally resetting:

```bash
docker compose down -v
```

## Implementation Phases

### Phase 1: Dockerize Current App

```text
Dockerfile
.dockerignore
docker-compose.yml
requirements.txt
.env.example
Gunicorn runtime
Healthchecks
```

### Phase 2: Add PostgreSQL Repositories

```text
SQLAlchemy/psycopg
DB connection health endpoint
Migrations
Move JSON session/config/event state into Postgres
```

### Phase 3: Paper Trading Engine

```text
FYERS auth callback
Live data websocket
Candle builder
Signal journal
Paper order simulator
Dashboard logs from DB
```

### Phase 4: Live Execution Review

```text
Static IP validation
Limit-order-only execution
Order throttling
Order websocket reconciliation
Kill switch
Manual emergency workflow
```

## Final Deployment Shape

```text
Hostinger VPS public IP
  -> Coolify
    -> web container: Flask/Gunicorn + React, port 5000
    -> postgres container: internal, port 5432 only inside Docker network
    -> volumes: pg_data and app_data
```

This is the cheapest sane deployment shape for our current app while keeping a clean path toward a real DB-backed paper/live trading system.
