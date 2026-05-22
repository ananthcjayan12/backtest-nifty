# Simplified Market Data And Trading Flowcharts

This document explains the full system visually.

Simple mental model:

```text
FYERS gives us market and order data.
Coolify disk stores the fast local Parquet copy.
R2 stores the safe backup.
DuckDB queries local Parquet.
PostgreSQL stores app, backtest, and trading records.
Flask connects everything to the React UI.
```

Important update:

```text
We do not use Strategy-Ready Parquet.
We keep complete curated Parquet so strategy parameter changes remain safe.
Efficiency comes from DuckDB filters and contract manifests, not from deleting data.
```

## 1. Complete System Overview

```mermaid
flowchart TD
    UI[React UI] --> API[Flask Backend]

    API --> BT[Backtest Engine]
    API --> BOT[Paper / Live Trading Engine]
    API --> DATAOPS[Data Operations]

    DATAOPS --> FYERSH[FYERS Historical APIs]
    FYERSH --> RAW[Raw Daily Data]

    RAW --> CLEAN[Clean + Validate]
    CLEAN --> FULL[Complete Curated Parquet]

    FULL --> LOCAL[Coolify Local Disk Cache]
    RAW --> R2[Cloudflare R2 Archive]
    FULL --> R2

    LOCAL --> DUCK[DuckDB SQL Layer]
    DUCK --> BT

    BOT --> FYERSDATA[FYERS Data WebSocket]
    BOT --> FYERSORDERWS[FYERS Order WebSocket]
    BOT --> FYERSORDERAPI[FYERS REST Order APIs]

    API --> PG[(PostgreSQL)]
    BT --> PG
    BOT --> PG

    PG --> STATE[Settings / Runs / Orders / Fills / Logs]
```

## 2. Daily Data Capture Flow

```mermaid
flowchart TD
    START[Start Daily Data Job] --> SYMBOLS[Find NIFTY Expiry + Strike Range]
    SYMBOLS --> DOWNLOAD[Download 1-Min Option Data From FYERS]
    DOWNLOAD --> RAW[Save Raw FYERS Responses]
    RAW --> VALIDATE[Validate Data Quality]

    VALIDATE --> GOOD{Data Good Enough?}
    GOOD -- No --> REPORT[Create Warning Report]
    REPORT --> REVIEW[Mark Date Needs Review]

    GOOD -- Yes --> CLEAN[Normalize + Clean Candles]
    CLEAN --> FULL[Write Complete Curated Parquet]
    FULL --> LOCAL[Save To Coolify Local Disk]
    LOCAL --> MANIFEST[Update Local Manifest]
    MANIFEST --> UPLOAD[Upload Raw + Curated Data To R2]
    UPLOAD --> R2MANIFEST[Update R2 Manifest]
    R2MANIFEST --> DONE[Daily Data Ready]
```

Output on Coolify:

```text
/app/data/market_cache/
  raw/
  options_full/
  spot/
  quality_reports/
  catalog/cache_manifest.json
```

Backup in R2:

```text
r2://nifty-market-data/
  raw/
  curated/options_full/
  curated/spot/
  manifests/
  reports/
```

## 3. Data Cleaning Flow

```mermaid
flowchart TD
    RAW[Raw FYERS Candles] --> PARSE[Parse Timestamp + Symbol]
    PARSE --> TZ[Convert Timestamp To IST]
    TZ --> SCHEMA[Apply Standard Schema]
    SCHEMA --> DEDUPE[Remove Exact Duplicates]
    DEDUPE --> SORT[Sort By Time / Expiry / Type / Strike]
    SORT --> CHECKS[Run Quality Checks]

    CHECKS --> VALID{Pass Checks?}
    VALID -- Yes --> WRITE[Write Curated Parquet]
    VALID -- No --> FLAG[Write Quality Warning]
    FLAG --> WRITE

    WRITE --> HASH[Generate File Hash]
    HASH --> MANIFEST[Update Manifest]
```

We automatically fix:

- Timestamp format.
- Timezone conversion.
- Exact duplicate rows.
- Sorting.
- Missing volume/OI only when source does not provide it.

We flag for review:

- Missing large time blocks.
- Bad OHLC candles.
- Huge price spikes.
- Missing ATM strikes.
- Missing CE/PE side.

## 4. Storage Flow

```mermaid
flowchart LR
    RAW[Raw Data] --> LOCALRAW[Local Raw Landing]
    LOCALRAW --> R2RAW[R2 Raw Archive]

    CLEAN[Complete Cleaned Data] --> LOCALFULL[Local Curated Parquet]
    LOCALFULL --> R2FULL[R2 Curated Archive]

    LOCALFULL --> DUCK[DuckDB]
    DUCK --> BACKTEST[Backtest Queries]
```

Why two copies:

```text
Coolify local disk = speed
R2 = safety and restore
```

## 5. Backtest Flow From UI

```mermaid
flowchart TD
    USER[User Opens React UI] --> PARAMS[Select Strategy + Parameters + Dates]
    PARAMS --> RUN[Click Run Backtest]
    RUN --> API[Flask /api/backtest]
    API --> CHECK[Check Local Data Cache]

    CHECK --> EXISTS{Required Dates Available Locally?}
    EXISTS -- No --> SYNC[Download Missing Dates From R2]
    SYNC --> REBUILD[Refresh DuckDB Catalog]
    REBUILD --> SIGNAL

    EXISTS -- Yes --> SIGNAL[Load Spot + Build Signals]
    SIGNAL --> CONTRACTS[Build Required Contract Manifest]
    CONTRACTS --> QUERY[Query DuckDB Local Parquet]
    QUERY --> SLICE[Return Compact Option Data]
    SLICE --> ENGINE[Run Strategy Engine]
    ENGINE --> RESULTS[Calculate Trades + Summary]
    RESULTS --> SAVE[Save Run Metadata To PostgreSQL]
    SAVE --> UIRESULT[Show Results In React UI]
```

Important:

```text
The backtest does not scan R2 directly.
The backtest does not need a reduced strategy dataset.
It queries the complete local dataset with precise filters.
```

## 6. Optimized Strategy Flow

### Old Slower Flow

```mermaid
flowchart TD
    START[Start Strategy] --> LOADBIG[Load Large Option Chain Segment]
    LOADBIG --> SIGNAL[Calculate Signal]
    SIGNAL --> PICK[Pick Required Strikes]
    PICK --> TRADE[Run Trade Simulation]
```

Problem:

```text
We load many contracts that are never traded.
```

### New Faster Flow

```mermaid
flowchart TD
    START[Start Strategy] --> SPOT[Load Spot Data]
    SPOT --> SIGNAL[Calculate Signals First]
    SIGNAL --> MANIFEST[Build Required Contract Manifest]
    MANIFEST --> QUERY[Query Only Needed Option Contracts]
    QUERY --> TRADE[Run Trade Simulation]
    TRADE --> RESULT[Return Trades + Summary]
```

Why this is safe:

```text
The full data still exists.
Only the query result is small.
Changing parameters simply changes the manifest/query.
```

## 7. Contract Manifest Flow

A contract manifest is a temporary shopping list for option candles.

```mermaid
flowchart TD
    SIGNALS[Spot Signals] --> DATE[Trade Date]
    SIGNALS --> SIDE[CE / PE Direction]
    SIGNALS --> ATM[ATM Strike]

    PARAMS[Strategy Parameters] --> STRIKES[Required Strikes]
    PARAMS --> ROLLS[Possible Roll Strikes]
    PARAMS --> WINDOW[From Time / To Time]

    DATE --> MANIFEST[Contract Manifest]
    SIDE --> MANIFEST
    ATM --> MANIFEST
    STRIKES --> MANIFEST
    ROLLS --> MANIFEST
    WINDOW --> MANIFEST

    MANIFEST --> DUCK[DuckDB Query]
    DUCK --> DATA[Only Needed Option Candles]
```

Example manifest:

```text
trade_date   expiry_date  option_type  strike  from_time  to_time
2025-01-02   2025-01-02   PE           23000   09:45      15:15
2025-01-02   2025-01-02   PE           22800   09:45      15:15
2025-01-02   2025-01-02   CE           23150   10:05      15:15
```

## 8. R2 Restore Flow

```mermaid
flowchart TD
    START[Fresh Coolify Server] --> LOCAL[Check Local Manifest]
    LOCAL --> EMPTY{Cache Empty Or Missing Dates?}

    EMPTY -- No --> READY[Use Local Cache]
    EMPTY -- Yes --> R2MANIFEST[Read R2 Manifest]
    R2MANIFEST --> COMPARE[Compare Local Vs R2]
    COMPARE --> DOWNLOAD[Download Missing Full Parquet Files]
    DOWNLOAD --> VERIFY[Verify Hashes]
    VERIFY --> CATALOG[Refresh DuckDB Catalog]
    CATALOG --> READY[Backtest Ready]
```

## 9. Actual Trading System Overview

Trading is different from backtesting.

Backtesting uses:

```text
Local Parquet + DuckDB
```

Live/paper trading uses:

```text
FYERS Data WebSocket
FYERS Order WebSocket
FYERS REST Order APIs
PostgreSQL state
```

```mermaid
flowchart TD
    UI[React Trading UI] --> API[Flask Backend]
    API --> AUTH[Daily FYERS Auth Check]
    AUTH --> READY{Readiness OK?}

    READY -- No --> BLOCK[Block Trading + Show Missing Checks]
    READY -- Yes --> BOT[Trading Bot Runtime]

    BOT --> DATAWS[FYERS Data WebSocket]
    DATAWS --> LIVEPRICE[Live LTP / OHLCV Updates]
    LIVEPRICE --> SIGNAL[Live Signal Engine]
    SIGNAL --> INTENT[Trade Intent]
    INTENT --> RISK[Risk Engine]

    RISK --> APPROVED{Risk Approved?}
    APPROVED -- No --> REJECT[Reject Intent + Log]
    APPROVED -- Yes --> EXEC[Execution Engine]

    EXEC --> ORDERAPI[FYERS REST Order API]
    ORDERAPI --> BROKER[FYERS Broker]
    BROKER --> ORDERWS[FYERS Order WebSocket]
    ORDERWS --> STATE[Order / Fill / Position Updates]

    STATE --> POS[Position Manager]
    POS --> SL[Stop-Loss / Target Monitor]
    SL --> EXIT{Exit Needed?}
    EXIT -- Yes --> EXEC
    EXIT -- No --> BOT

    INTENT --> PG[(PostgreSQL)]
    EXEC --> PG
    STATE --> PG
    RISK --> PG
```

## 10. FYERS Services In Trading

```mermaid
flowchart LR
    AUTH[Daily 2FA Auth] --> TOKEN[Access Token]
    TOKEN --> DATAWS[Data WebSocket]
    TOKEN --> ORDERWS[Order WebSocket]
    TOKEN --> REST[REST Order APIs]

    DATAWS --> PRICE[LTP / OHLCV]
    ORDERWS --> EVENTS[Orders / Trades / Positions]
    REST --> ACTIONS[Place / Modify / Cancel / Exit]
```

We use:

- Daily authentication with 2FA.
- Data WebSocket for live market data.
- Order WebSocket for order, trade, and position updates.
- REST APIs for order actions.
- PostgreSQL for storing the complete event trail.

## 11. Trading Readiness Checklist

```mermaid
flowchart TD
    START[Start Bot] --> TOKEN[Valid FYERS Token?]
    TOKEN --> IP[Static IP Whitelisted?]
    IP --> APP[Order App Activated?]
    APP --> MODE[Paper Or Live Mode Selected?]
    MODE --> LIMITS[Risk Limits Configured?]
    LIMITS --> WS[WebSockets Connected?]
    WS --> DATA[Live Data Fresh?]
    DATA --> READY[Bot Ready]
```

If any check fails, trading should not start.

## 12. Order Execution Flow

```mermaid
flowchart TD
    INTENT[Trade Intent] --> PRE[Pre-Trade Risk Check]
    PRE --> OK{Allowed?}
    OK -- No --> LOGREJECT[Log Rejection]

    OK -- Yes --> PRICE[Get LTP / Bid-Ask / Price Band]
    PRICE --> ORDER[Create Controlled Order]
    ORDER --> RATE[Order Rate Limiter]
    RATE --> SEND[Send Order To FYERS REST API]
    SEND --> ACK[Broker Response]
    ACK --> TRACK[Track Via Order WebSocket]

    TRACK --> FILLED{Filled?}
    FILLED -- Yes --> POSITION[Update Position]
    FILLED -- Partial --> PARTIAL[Handle Partial Fill]
    FILLED -- Rejected --> REJECTED[Record Reject Reason]
    FILLED -- Pending --> MANAGE[Modify / Cancel If Needed]

    POSITION --> PROTECT[Place/Track Stop-Loss + Target]
```

Order policy:

```text
Normal entry/exit:
  Prefer controlled limit orders.

Emergency exit:
  Use aggressive limit or MPP-compatible behavior carefully.

Stop-loss:
  Prefer broker-side protective order where supported.
  Also run app-side websocket monitor.
```

## 13. Stop-Loss And Target Flow

```mermaid
flowchart TD
    POS[Open Position] --> BROKERSL[Broker-Side SL If Supported]
    POS --> APPSL[App-Side WebSocket Monitor]

    APPSL --> LTP[Live LTP Updates]
    LTP --> HIT{SL/Target Hit?}
    HIT -- No --> CONTINUE[Continue Monitoring]
    HIT -- Yes --> EXITORDER[Send Exit Order]

    BROKERSL --> ORDERWS[Order WebSocket Updates]
    EXITORDER --> ORDERWS
    ORDERWS --> RECON[Reconcile Position]
    RECON --> PG[(PostgreSQL Logs)]
```

Why both:

```text
Broker-side order gives protection.
App-side monitor gives strategy control and visibility.
Reconciliation catches mismatches.
```

## 14. Paper Trading Flow

```mermaid
flowchart TD
    DATAWS[FYERS Data WebSocket] --> SIGNAL[Signal Engine]
    SIGNAL --> INTENT[Trade Intent]
    INTENT --> RISK[Risk Engine]
    RISK --> PAPER[Paper Execution Adapter]
    PAPER --> FILL[Simulated Fill]
    FILL --> PAPERPOS[Paper Position]
    PAPERPOS --> PAPERMON[Paper SL/Target Monitor]
    PAPERMON --> PG[(PostgreSQL)]
    PG --> UI[React Paper Trading UI]
```

Paper trading should use the same:

- Signal engine.
- Risk engine.
- Position model.
- Logs.
- UI.

Only the execution adapter changes.

## 15. Live Trading Regulatory Constraints

```mermaid
flowchart TD
    ORDER[Order Request] --> DAILY[Daily 2FA Done?]
    DAILY --> STATICIP[From Whitelisted Static IP?]
    STATICIP --> RATE[Within Order Rate Limit?]
    RATE --> MKT[Order Type Safe?]
    MKT --> OFFLINE[offlineOrder=false?]
    OFFLINE --> SEND[Send To FYERS]
```

Rules we must enforce in our app:

- Daily 2FA is mandatory.
- Order placement must come from whitelisted static IP.
- Enforce maximum order rate before hitting broker limits.
- Do not rely on old refresh-token automation.
- Do not use AMO/offline order flow for algo orders.
- Treat market orders as MPP-converted behavior, not guaranteed unlimited market execution.

## 16. PostgreSQL Flow

```mermaid
flowchart TD
    API[Flask Backend] --> PG[(PostgreSQL)]

    PG --> SETTINGS[Strategy Settings]
    PG --> RUNS[Backtest Runs]
    PG --> INTENTS[Trade Intents]
    PG --> ORDERS[Order Requests]
    PG --> EVENTS[Order Events]
    PG --> FILLS[Fills]
    PG --> POSITIONS[Positions]
    PG --> RISK[Risk Events]
    PG --> TOKENS[FYERS Session Metadata]
    PG --> AUDIT[Audit Logs]
```

PostgreSQL does not store:

```text
Full historical option candles
Full historical spot candles
Large Parquet datasets
```

## 17. End-To-End Daily Update

```mermaid
sequenceDiagram
    participant Job as Daily Job
    participant Fyers as FYERS API
    participant Disk as Coolify Disk
    participant Duck as DuckDB
    participant R2 as Cloudflare R2
    participant UI as React UI

    Job->>Fyers: Request NIFTY option candles
    Fyers-->>Job: Return 1-minute candles
    Job->>Disk: Save raw data
    Job->>Job: Validate and clean data
    Job->>Disk: Write complete curated Parquet
    Job->>R2: Upload raw + curated files
    Job->>Disk: Update local manifest
    Job->>R2: Update R2 manifest
    Job->>Duck: Refresh catalog/views
    UI-->>Disk: User can backtest this date
```

## 18. End-To-End Backtest Run

```mermaid
sequenceDiagram
    participant UI as React UI
    participant API as Flask Backend
    participant Disk as Local Cache
    participant R2 as Cloudflare R2
    participant Duck as DuckDB
    participant Engine as Backtest Engine
    participant PG as PostgreSQL

    UI->>API: Run backtest with parameters
    API->>Disk: Check local cache/manifest
    alt Missing dates
        API->>R2: Download missing partitions
        API->>Disk: Save missing files
        API->>Duck: Refresh catalog
    end
    API->>Engine: Calculate signals and contract manifest
    API->>Duck: Query required contracts
    Duck-->>API: Return compact option data
    API->>Engine: Run strategy simulation
    Engine-->>API: Trades and summary
    API->>PG: Save run metadata
    API-->>UI: Return results
```

## 19. End-To-End Live Trade

```mermaid
sequenceDiagram
    participant UI as React UI
    participant API as Flask Backend
    participant DataWS as FYERS Data WS
    participant Bot as Trading Bot
    participant Risk as Risk Engine
    participant OrderAPI as FYERS Order API
    participant OrderWS as FYERS Order WS
    participant PG as PostgreSQL

    UI->>API: Start bot
    API->>Bot: Verify readiness
    DataWS-->>Bot: Live price updates
    Bot->>Bot: Build signal
    Bot->>Risk: Validate trade intent
    Risk-->>Bot: Approved
    Bot->>OrderAPI: Place controlled order
    OrderAPI-->>Bot: Broker response
    OrderWS-->>Bot: Order/fill update
    Bot->>PG: Save intent/order/fill/position
    Bot-->>UI: Update status
```

## 20. Most Important Design Rules

1. Keep one complete curated Parquet dataset.
2. Do not create strategy-ready/reduced Parquet.
3. Use DuckDB filters and contract manifests for speed.
4. Run backtests from local Coolify disk, not directly from R2.
5. Use R2 as backup and restore source.
6. Use PostgreSQL only for app/trading records.
7. Use FYERS Data WebSocket for live prices.
8. Use FYERS Order WebSocket for order/fill/position updates.
9. Use FYERS REST APIs for place/modify/cancel/exit actions.
10. Use paper trading first with the same risk and signal pipeline.
11. Live trading must pass daily auth, static IP, websocket, and risk checks.
12. Every trade decision and broker response must be logged.

