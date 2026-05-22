from __future__ import annotations

import os
import datetime as dt
from contextlib import contextmanager

from sqlalchemy import create_engine, desc, select
from sqlalchemy.orm import Session, sessionmaker

from .models import AuditLog, Base, BotSession, PaperFill, PaperPosition, RiskEvent


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is required for trading database operations.")
    return url


def engine():
    return create_engine(database_url(), future=True, pool_pre_ping=True)

def session_local():
    return sessionmaker(bind=engine(), autoflush=False, autocommit=False, future=True)


def init_trading_db() -> None:
    Base.metadata.create_all(bind=engine())


def to_jsonable(value):
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    try:
        import pandas as pd  # local import to avoid hard dependency in pure schema paths

        if isinstance(value, pd.Timestamp):
            return value.isoformat()
    except Exception:
        pass
    return value


@contextmanager
def session_scope():
    session = session_local()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def insert_audit_log(session: Session, session_id: str, category: str, level: str, message: str, payload: dict | None = None) -> AuditLog:
    record = AuditLog(session_id=session_id, category=category, level=level, message=message, payload_json=to_jsonable(payload or {}))
    session.add(record)
    session.flush()
    return record


def insert_risk_event(session: Session, session_id: str, strategy: str, symbol: str, decision: str, reason: str, payload: dict | None = None) -> RiskEvent:
    record = RiskEvent(
        session_id=session_id,
        strategy=strategy,
        symbol=symbol,
        decision=decision,
        reason=reason,
        event_json=to_jsonable(payload or {}),
    )
    session.add(record)
    session.flush()
    return record


def upsert_bot_session(session: Session, session_id: str, mode: str, strategy: str, status: str, config_json: dict) -> BotSession:
    record = session.execute(select(BotSession).where(BotSession.session_id == session_id)).scalar_one_or_none()
    if record is None:
        record = BotSession(session_id=session_id, mode=mode, strategy=strategy, status=status, config_json=config_json)
        session.add(record)
    else:
        record.mode = mode
        record.strategy = strategy
        record.status = status
        record.config_json = config_json
    session.flush()
    return record


def get_runtime_snapshot(limit: int = 50) -> dict:
    with session_scope() as session:
        sessions = session.execute(select(BotSession).order_by(desc(BotSession.created_at)).limit(10)).scalars().all()
        paper_positions = session.execute(select(PaperPosition).order_by(desc(PaperPosition.updated_at)).limit(limit)).scalars().all()
        paper_fills = session.execute(select(PaperFill).order_by(desc(PaperFill.created_at)).limit(limit)).scalars().all()
        risk_events = session.execute(select(RiskEvent).order_by(desc(RiskEvent.created_at)).limit(limit)).scalars().all()
        audit_logs = session.execute(select(AuditLog).order_by(desc(AuditLog.created_at)).limit(limit)).scalars().all()
        return {
            "bot_sessions": [
                {
                    "session_id": row.session_id,
                    "mode": row.mode,
                    "strategy": row.strategy,
                    "status": row.status,
                    "started_at": row.started_at.isoformat() if row.started_at else None,
                    "stopped_at": row.stopped_at.isoformat() if row.stopped_at else None,
                    "heartbeat_at": row.heartbeat_at.isoformat() if row.heartbeat_at else None,
                }
                for row in sessions
            ],
            "paper_positions": [
                {
                    "session_id": row.session_id,
                    "symbol": row.symbol,
                    "side": row.side,
                    "quantity": row.quantity,
                    "avg_price": row.avg_price,
                    "unrealized_pnl": row.unrealized_pnl,
                    "realized_pnl": row.realized_pnl,
                    "status": row.status,
                }
                for row in paper_positions
            ],
            "paper_fills": [
                {
                    "session_id": row.session_id,
                    "paper_order_id": row.paper_order_id,
                    "symbol": row.symbol,
                    "side": row.side,
                    "quantity": row.quantity,
                    "price": row.price,
                    "created_at": row.created_at.isoformat(),
                }
                for row in paper_fills
            ],
            "risk_events": [
                {
                    "session_id": row.session_id,
                    "strategy": row.strategy,
                    "symbol": row.symbol,
                    "decision": row.decision,
                    "reason": row.reason,
                    "created_at": row.created_at.isoformat(),
                }
                for row in risk_events
            ],
            "audit_logs": [
                {
                    "session_id": row.session_id,
                    "category": row.category,
                    "level": row.level,
                    "message": row.message,
                    "created_at": row.created_at.isoformat(),
                }
                for row in audit_logs
            ],
        }
