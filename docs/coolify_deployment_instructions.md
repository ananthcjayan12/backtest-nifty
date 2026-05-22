# Coolify Deployment Instructions for the Trading Bot

This document explains how to run the Flask + React trading bot locally with Docker and how to deploy the same stack on a Hostinger VPS managed by Coolify.

The current deployment target is paper trading first. Keep `BOT_MODE=paper` until login, strategy parameters, data collection, and order simulation have been verified end to end.

## 1. What We Are Deploying

The stack has two services:

- `web`: Flask API served by Gunicorn, with the React frontend pre-built and served from the same container.
- `postgres`: PostgreSQL 16 for durable trading data, bot configuration, paper orders, audit logs, and future live-trading state.

The stack has two named volumes:

- `app_data`: Mounted at `/app/data` for runtime strategy files, token/session material, and local bot artifacts.
- `pg_data`: Mounted at `/var/lib/postgresql/data` for PostgreSQL persistence.

Coolify should route public HTTPS traffic to the `web` service on internal port `5000`. PostgreSQL must not be exposed publicly.

## 2. Local Docker Run

### 2.1 Start the App

If port `5000` is free on your laptop:

```bash
POSTGRES_PASSWORD=local-dev-password docker compose up -d --build
```

If port `5000` is already used, run the app on local port `5050` while keeping container port `5000`:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose up -d --build
```

Open the app:

```text
http://127.0.0.1:5050
```

Use `http://127.0.0.1:5000` instead if you did not override `APP_PORT`.

### 2.2 Verify Local Health

```bash
curl http://127.0.0.1:5050/api/health
```

Expected response:

```json
{"ok":true}
```

Check the running containers:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose ps
```

Check web logs:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose logs --tail=100 web
```

### 2.3 Stop Local Stack

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose stop
```

Use `down` only when you intentionally want to remove the containers. Do not remove volumes unless you are intentionally deleting local state.

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose down
```

## 3. Required Environment Variables

Create real production values in Coolify. Do not commit secrets to Git.

```env
APP_ENV=production
BOT_MODE=paper
PORT=5000
APP_PORT=5000
WEB_CONCURRENCY=2
WEB_THREADS=4
WEB_TIMEOUT=120

POSTGRES_DB=trading
POSTGRES_USER=trading_bot
POSTGRES_PASSWORD=<strong-password>
DATABASE_URL=postgresql://trading_bot:<strong-password>@postgres:5432/trading

FYERS_REDIRECT_URI=https://<your-domain>/fyers/callback
TOKEN_ENCRYPTION_KEY=<generate-a-long-random-secret>
```

Notes:

- `BOT_MODE=paper` is the safe default.
- `PORT=5000` is the internal Flask/Gunicorn port.
- `APP_PORT` controls host port publishing for local Docker. In Coolify, routing should target the `web` service internal port `5000`.
- `DATABASE_URL` must use `postgres` as the hostname because that is the Docker Compose service name.
- `TOKEN_ENCRYPTION_KEY` should be generated once and kept stable. Changing it later can make previously encrypted token material unreadable.

## 4. Coolify Deployment Steps

### 4.1 Prepare the Repository

Push these files to the Git repository connected to Coolify:

```text
Dockerfile
docker-compose.yml
requirements.txt
.dockerignore
.env.example
frontend/
backend/
scripts/
docs/
new_logic.py
```

Do not push `.env`, local token files, or runtime data.

### 4.2 Create a New Coolify Resource

1. Open Coolify.
2. Choose your Hostinger server.
3. Create a new resource from Git.
4. Select the repository for this project.
5. Choose Docker Compose deployment.
6. Set the compose file path to:

```text
docker-compose.yml
```

### 4.3 Configure Environment Variables

Add the production environment variables from section 3 in Coolify's environment variable UI.

Minimum required values:

```env
POSTGRES_PASSWORD=<strong-password>
DATABASE_URL=postgresql://trading_bot:<strong-password>@postgres:5432/trading
FYERS_REDIRECT_URI=https://<your-domain>/fyers/callback
TOKEN_ENCRYPTION_KEY=<long-random-secret>
BOT_MODE=paper
APP_ENV=production
```

Keep `POSTGRES_PASSWORD` and the password inside `DATABASE_URL` identical.

### 4.4 Configure Domain and Port

Attach your domain to the `web` service.

Use this internal port:

```text
5000
```

After deployment, Coolify should proxy HTTPS traffic to:

```text
web:5000
```

Do not attach a public domain or public port to the `postgres` service.

### 4.5 Configure Persistent Storage

Confirm that Coolify preserves these named volumes:

```text
app_data
pg_data
```

The PostgreSQL volume is mandatory. If `pg_data` is deleted, database state is deleted.

The app volume is also important because runtime bot files and future token/session artifacts may live under `/app/data`.

### 4.6 Configure Health Check

Use this health check path for the web service:

```text
/api/health
```

Expected response:

```json
{"ok":true}
```

### 4.7 Deploy

Trigger deployment from Coolify.

After the deployment completes, verify:

```text
https://<your-domain>/api/health
https://<your-domain>/
```

The first URL should return `{"ok":true}`. The second should load the React frontend.

## 5. FYERS Configuration for Coolify

### 5.1 Static IP Whitelisting

FYERS order placement now requires a whitelisted static IP for transactional APIs.

Use the public static IP of the Hostinger VPS where Coolify runs. This is usually the VPS public IPv4 address.

Add that IP in the FYERS API Dashboard during app activation.

Important:

- The IP must be stable.
- If Hostinger changes the server IP, FYERS order placement can fail.
- FYERS allows IP changes only within their configured policy window, so avoid unnecessary server migration.

### 5.2 Redirect URL

Set the FYERS app redirect URL to:

```text
https://<your-domain>/fyers/callback
```

The same value must be present in Coolify:

```env
FYERS_REDIRECT_URI=https://<your-domain>/fyers/callback
```

### 5.3 Daily Authentication

Because FYERS requires daily 2FA authentication, do not design this system to bypass login.

Recommended operating model:

1. Start the bot in paper mode.
2. Open the web UI each trading day.
3. Complete FYERS login/2FA manually.
4. Store the access token for the current session only.
5. Allow the bot to trade only after token validation succeeds.

## 6. Paper Trading Flow After Deployment

1. Open the Coolify domain.
2. Confirm the app shows paper mode.
3. Configure strategy parameters from the UI.
4. Connect FYERS login for market data access where required.
5. Run readiness checks.
6. Start the bot.
7. Watch simulated orders, logs, and risk limits.
8. Stop the bot before changing major parameters.

Do not switch to live order placement until the paper-trading ledger, parameter changes, and risk controls have been tested across multiple market sessions.

## 7. Troubleshooting

### Port 5000 Already Used Locally

Use local port `5050`:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose up -d
```

### Web Container Does Not Start

Check logs:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose logs --tail=100 web
```

Common causes:

- Missing `POSTGRES_PASSWORD`.
- Bad `DATABASE_URL`.
- Dependency build failed during image build.
- The selected host port is already occupied.

### PostgreSQL Is Unhealthy

Check logs:

```bash
APP_PORT=5050 POSTGRES_PASSWORD=local-dev-password docker compose logs --tail=100 postgres
```

Confirm `POSTGRES_PASSWORD`, `POSTGRES_DB`, and `POSTGRES_USER` are set.

### Coolify Domain Opens But API Fails

Check that Coolify routes to service `web` on port `5000`.

Validate:

```text
https://<your-domain>/api/health
```

### FYERS Orders Fail From Coolify

Check these first:

- VPS public IP is whitelisted in FYERS.
- You are using the new order-placement App ID.
- Daily FYERS 2FA login was completed.
- `BOT_MODE` is intentionally set to `paper` or `live`.
- Market orders are not being sent directly; use FYERS-compliant order handling.

## 8. Backup Basics

Create a PostgreSQL backup from the server before risky changes:

```bash
docker compose exec postgres pg_dump -U trading_bot trading > trading_backup.sql
```

For Coolify, use the terminal or backup feature available for your resource/server. Store backups outside the VPS if possible.

## 9. References

- Coolify Docker Compose docs: https://coolify.io/docs/knowledge-base/docker/compose
- Coolify environment variables docs: https://coolify.io/docs/knowledge-base/environment-variables
- Coolify health checks docs: https://coolify.io/docs/knowledge-base/health-checks
- Coolify persistent storage docs: https://coolify.io/docs/knowledge-base/persistent-storage
- Docker Compose volumes reference: https://docs.docker.com/reference/compose-file/volumes/
