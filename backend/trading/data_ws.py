from __future__ import annotations

import datetime as dt
import threading
from threading import RLock


class DataWebSocketClient:
    def __init__(self):
        self._client = None
        self._connected = False
        self._subscriptions: set[str] = set()
        self._latest_ticks: dict[str, dict] = {}
        self._last_error: str | None = None
        self._last_connect_at: str | None = None
        self._runner_thread: threading.Thread | None = None
        self._lock = RLock()

    def connect(self, access_token: str, *, litemode: bool = True, reconnect: bool = True) -> None:
        from fyers_apiv3.FyersWebsocket import data_ws

        with self._lock:
            self._last_error = None
            self._client = data_ws.FyersDataSocket(
                access_token=access_token,
                write_to_file=False,
                log_path="",
                litemode=litemode,
                reconnect=reconnect,
                on_message=self._on_message,
                on_error=self._on_error,
                on_connect=self._on_connect,
                on_close=self._on_close,
            )
            self._connected = False
            self._runner_thread = threading.Thread(target=self._run_client, name="fyers-data-ws", daemon=True)
            self._runner_thread.start()

    def _run_client(self) -> None:
        with self._lock:
            client = self._client
            subscriptions = sorted(self._subscriptions)
        if client is None:
            return
        try:
            if hasattr(client, "keep_running"):
                client.keep_running()
            client.connect()
            if subscriptions and hasattr(client, "subscribe"):
                client.subscribe(symbols=subscriptions, data_type="SymbolUpdate")
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
                self._connected = False

    def _on_message(self, message):
        with self._lock:
            if isinstance(message, dict):
                symbol = str(message.get("symbol") or message.get("symbol_name") or message.get("fyToken") or "")
                if symbol:
                    self._latest_ticks[symbol] = message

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

    def subscribe(self, symbols: list[str], data_type: str = "SymbolUpdate") -> None:
        with self._lock:
            self._subscriptions.update(symbols)
            if self._client and hasattr(self._client, "subscribe"):
                self._client.subscribe(symbols=symbols, data_type=data_type)

    def unsubscribe(self, symbols: list[str]) -> None:
        with self._lock:
            for symbol in symbols:
                self._subscriptions.discard(symbol)
            if self._client and hasattr(self._client, "unsubscribe"):
                self._client.unsubscribe(symbols=symbols)

    def latest_tick(self, symbol: str) -> dict | None:
        with self._lock:
            return self._latest_ticks.get(symbol)

    def status(self) -> dict:
        with self._lock:
            return {
                "connected": self._connected,
                "subscriptions": sorted(self._subscriptions),
                "tick_count": len(self._latest_ticks),
                "last_connect_at": self._last_connect_at,
                "last_error": self._last_error,
            }
