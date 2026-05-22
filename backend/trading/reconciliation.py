from __future__ import annotations


def runtime_reconciliation_summary() -> dict:
    return {
        "status": "not_started",
        "message": "Order/fill reconciliation will attach once websocket and live adapters are active.",
    }
