from __future__ import annotations

import datetime as dt
import threading
from threading import RLock


class OrderWebSocketClient:
    def __init__(self):
        self._client = None
        self._connected = False
        self._last_event: dict | None = None
        self._last_error: str | None = None
        self._last_connect_at: str | None = None
        self._subscribed_types = "OnOrders,OnTrades,OnPositions,OnGeneral"
        self._runner_thread: threading.Thread | None = None
        self._lock = RLock()

    def connect(self, access_token: str, reconnect: bool = True) -> None:
        from fyers_apiv3.FyersWebsocket import order_ws

        with self._lock:
            self._client = order_ws.FyersOrderSocket(
                access_token=access_token,
                write_to_file=False,
                log_path="",
                on_trades=self._on_event,
                on_positions=self._on_event,
                on_orders=self._on_event,
                on_general=self._on_event,
                on_error=self._on_error,
                on_connect=self._on_connect,
                on_close=self._on_close,
                reconnect=reconnect,
            )
            self._connected = False
            self._last_error = None
            self._runner_thread = threading.Thread(target=self._run_client, name="fyers-order-ws", daemon=True)
            self._runner_thread.start()

    def _run_client(self) -> None:
        with self._lock:
            client = self._client
            subscribed_types = self._subscribed_types
        if client is None:
            return
        try:
            if hasattr(client, "keep_running"):
                client.keep_running()
            client.connect()
            if hasattr(client, "subscribe"):
                client.subscribe(subscribed_types)
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
                self._connected = False

    def _on_event(self, event):
        with self._lock:
            self._last_event = event if isinstance(event, dict) else {"message": str(event)}

    def _on_error(self, message):
        with self._lock:
            self._last_error = str(message)

    def _on_connect(self):
        with self._lock:
            self._connected = True
            self._last_connect_at = dt.datetime.now(dt.timezone.utc).isoformat()

    def _on_close(self, message=None):
        with self._lock:
            self._connected = False
            if message:
                self._last_error = str(message)

    def disconnect(self) -> None:
        with self._lock:
            runner_thread = self._runner_thread
            if self._client and hasattr(self._client, "close_connection"):
                try:
                    self._client.close_connection()
                except Exception:
                    pass
            self._connected = False
            self._runner_thread = None
        if runner_thread and runner_thread.is_alive():
            runner_thread.join(timeout=2)

    def status(self) -> dict:
        with self._lock:
            return {
                "connected": self._connected,
                "subscriptions": self._subscribed_types.split(","),
                "last_event": self._last_event,
                "last_error": self._last_error,
                "last_connect_at": self._last_connect_at,
            }
