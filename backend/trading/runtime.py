from __future__ import annotations

import datetime as dt
import secrets
import threading
import pandas as pd

from .data_ws import DataWebSocketClient
from .db import init_trading_db, insert_audit_log, insert_risk_event, session_scope, upsert_bot_session
from .order_ws import OrderWebSocketClient
from .paper import execute_paper_fill
from .risk import RiskContext, evaluate_context
from .strategy_loop import PaperStrategyLoop


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class TradingRuntime:
    def __init__(self):
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.session_id: str | None = None
        self.mode = "paper"
        self.strategy = "zlema_buy"
        self.status_value = "stopped"
        self.last_heartbeat: str | None = None
        self.data_ws = DataWebSocketClient()
        self.order_ws = OrderWebSocketClient()
        self.config: dict = {}
        self.last_trade_at: dt.datetime | None = None
        self.strategy_loop = PaperStrategyLoop()
        init_trading_db()

    def start(self, mode: str, strategy: str, config: dict | None = None) -> dict:
        with self.lock:
            if self.status_value in {"starting", "running"}:
                return self.status()
            self.stop_event.clear()
            self.session_id = f"runtime_{secrets.token_hex(8)}"
            self.mode = mode
            self.strategy = strategy
            self.config = config or {}
            self.status_value = "starting"
            self.thread = threading.Thread(target=self._run_loop, name="trading-runtime", daemon=True)
            self.thread.start()
            return self.status()

    def submit_paper_intent(self, *, symbol: str, side: str, quantity: int, price: float, metadata: dict | None = None) -> dict:
        if not self.session_id:
            raise RuntimeError("Trading runtime is not started.")
        latest_tick = self.data_ws.latest_tick(symbol)
        tick_age_seconds = None
        if latest_tick and isinstance(latest_tick, dict):
            tick_time = latest_tick.get("timestamp") or latest_tick.get("timestamp_ist") or latest_tick.get("t")
            if tick_time:
                try:
                    ts = pd.Timestamp(tick_time)
                    if ts.tzinfo is None:
                        ts = ts.tz_localize("Asia/Kolkata")
                    tick_age_seconds = max(0.0, (dt.datetime.now(dt.timezone.utc) - ts.tz_convert("UTC").to_pydatetime()).total_seconds())
                except Exception:
                    tick_age_seconds = None
        snapshot = self._risk_snapshot()
        seconds_since_last_trade = None
        if self.last_trade_at is not None:
            seconds_since_last_trade = max(0.0, (now_utc() - self.last_trade_at).total_seconds())
        decision = evaluate_context(
            RiskContext(
                mode=self.mode,
                quantity=quantity,
                symbol=symbol,
                live_enabled=False,
                lot_size=int(self.config.get("lot_size") or quantity or 1),
                trades_today=snapshot["trades_today"],
                max_trades_per_day=int(self.config.get("max_trades_per_day") or 2),
                open_positions=snapshot["open_positions"],
                max_open_positions=int(self.config.get("max_open_positions") or 2),
                realized_pnl_today=snapshot["realized_pnl_today"],
                max_daily_loss=float(self.config.get("max_daily_loss") or 0.0),
                market_price=float(price),
                tick_age_seconds=tick_age_seconds,
                max_tick_age_seconds=float(self.config.get("max_tick_age_seconds") or 120.0),
                seconds_since_last_trade=seconds_since_last_trade,
                cooldown_seconds=float(self.config.get("cooldown_seconds") or 300.0),
                metadata=metadata or {},
            )
        )
        with session_scope() as session:
            insert_risk_event(
                session,
                self.session_id,
                self.strategy,
                symbol,
                "approved" if decision.allowed else "rejected",
                decision.reason,
                payload={"code": decision.code, "side": side, "quantity": quantity},
            )
            insert_audit_log(
                session,
                self.session_id,
                "risk",
                "info" if decision.allowed else "warn",
                decision.reason,
                payload={"code": decision.code, "symbol": symbol, "side": side, "quantity": quantity},
            )
            if not decision.allowed:
                return {"ok": False, "decision": {"allowed": decision.allowed, "reason": decision.reason, "code": decision.code}}
            fill = execute_paper_fill(
                session,
                session_id=self.session_id,
                symbol=symbol,
                side=side,
                quantity=quantity,
                price=price,
                slippage_per_unit=float(self.config.get("slippage_per_unit", 0.5) or 0.5),
                metadata=metadata or {},
            )
            self.last_trade_at = now_utc()
            return {"ok": True, "decision": {"allowed": True, "reason": decision.reason, "code": decision.code}, "fill": fill}

    def _risk_snapshot(self) -> dict:
        from .db import get_runtime_snapshot

        snapshot = get_runtime_snapshot(limit=200)
        trades_today = 0
        open_positions = 0
        realized_pnl_today = 0.0
        today = now_utc().date().isoformat()
        for fill in snapshot.get("paper_fills", []):
            if fill.get("session_id") == self.session_id and str(fill.get("created_at", "")).startswith(today):
                trades_today += 1
        for pos in snapshot.get("paper_positions", []):
            if pos.get("session_id") == self.session_id and pos.get("status") == "open":
                open_positions += 1
                realized_pnl_today += float(pos.get("realized_pnl") or 0.0)
        return {
            "trades_today": trades_today,
            "open_positions": open_positions,
            "realized_pnl_today": realized_pnl_today,
        }

    def stop(self) -> dict:
        self.stop_event.set()
        with self.lock:
            self.status_value = "stopping"
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=3)
        with self.lock:
            self.status_value = "stopped"
        return self.status()

    def heartbeat(self) -> None:
        with self.lock:
            self.last_heartbeat = now_utc().isoformat()
            self.status_value = "running"
        if self.session_id:
            with session_scope() as session:
                record = upsert_bot_session(session, self.session_id, self.mode, self.strategy, self.status_value, self.config)
                record.heartbeat_at = now_utc()

    def status(self) -> dict:
        with self.lock:
            return {
                "session_id": self.session_id,
                "mode": self.mode,
                "strategy": self.strategy,
                "status": self.status_value,
                "last_heartbeat": self.last_heartbeat,
                "data_ws": self.data_ws.status(),
                "order_ws": self.order_ws.status(),
                "config": self.config,
            }

    def _run_loop(self) -> None:
        access_token = str((self.config or {}).get("access_token") or "")
        if access_token:
            try:
                self.data_ws.connect(access_token=access_token, litemode=True, reconnect=True)
            except Exception:
                pass
            try:
                self.order_ws.connect(access_token=access_token, reconnect=True)
            except Exception:
                pass
        if self.session_id:
            with session_scope() as session:
                record = upsert_bot_session(session, self.session_id, self.mode, self.strategy, "running", self.config)
                record.started_at = now_utc()
                insert_audit_log(session, self.session_id, "runtime", "info", "Trading runtime started.", payload=self.config)
        while not self.stop_event.is_set():
            self.heartbeat()
            try:
                plan = self.strategy_loop.evaluate(self)
                if plan:
                    self.submit_paper_intent(**plan)
            except Exception:
                pass
            self.stop_event.wait(5)
        self.data_ws.disconnect()
        self.order_ws.disconnect()
        if self.session_id:
            with session_scope() as session:
                record = upsert_bot_session(session, self.session_id, self.mode, self.strategy, "stopped", self.config)
                record.stopped_at = now_utc()
                insert_audit_log(session, self.session_id, "runtime", "info", "Trading runtime stopped.", payload={})
