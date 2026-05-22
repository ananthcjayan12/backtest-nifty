from __future__ import annotations

import datetime as dt

from .db import insert_audit_log, to_jsonable
from .models import PaperFill, PaperPosition


def apply_slippage(price: float, side: str, slippage_per_unit: float) -> float:
    if side.lower() in {"buy", "long"}:
        return price + slippage_per_unit
    return max(0.0, price - slippage_per_unit)


def execute_paper_fill(session, *, session_id: str, symbol: str, side: str, quantity: int, price: float, slippage_per_unit: float, metadata: dict | None = None) -> dict:
    fill_price = apply_slippage(float(price), side, slippage_per_unit)
    paper_order_id = f"paper_{session_id}_{int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)}"
    fill = PaperFill(
        session_id=session_id,
        paper_order_id=paper_order_id,
        symbol=symbol,
        side=side,
        quantity=int(quantity),
        price=fill_price,
        fill_json=to_jsonable(metadata or {}),
    )
    session.add(fill)

    position = (
        session.query(PaperPosition)
        .filter(PaperPosition.session_id == session_id, PaperPosition.symbol == symbol, PaperPosition.status == "open")
        .one_or_none()
    )
    signed_qty = int(quantity) if side.lower() in {"buy", "long"} else -int(quantity)
    if position is None:
        position = PaperPosition(
            session_id=session_id,
            symbol=symbol,
            side="long" if signed_qty > 0 else "short",
            quantity=signed_qty,
            avg_price=fill_price,
            unrealized_pnl=0.0,
            realized_pnl=0.0,
            metadata_json=to_jsonable(metadata or {}),
        )
        session.add(position)
    else:
        new_qty = position.quantity + signed_qty
        if new_qty == 0:
            position.status = "closed"
            position.quantity = 0
        else:
            position.avg_price = ((position.avg_price * abs(position.quantity)) + (fill_price * abs(signed_qty))) / abs(new_qty)
            position.quantity = new_qty
    insert_audit_log(session, session_id, "paper_execution", "info", f"Paper fill {side} {quantity} {symbol} @ {fill_price}", payload=metadata or {})
    session.flush()
    return {"paper_order_id": paper_order_id, "fill_price": fill_price}
