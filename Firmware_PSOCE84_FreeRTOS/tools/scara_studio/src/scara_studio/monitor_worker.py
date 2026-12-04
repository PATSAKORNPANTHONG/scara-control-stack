"""Single-owner Qt worker for explicitly requested, read-only PLC monitoring."""

from __future__ import annotations

import threading
from collections.abc import Callable

from PySide6.QtCore import QThread, Signal

from .live_monitor import LiveStatusError, ReadOnlyLiveMonitor
from .modbus import MODBUS_TCP_PORT, MODBUS_UNIT_ID, ModbusTcpClient


class ReadOnlyMonitorWorker(QThread):
    """Connects/polls only after ``start``; never exposes a command operation."""

    status_received = Signal(object)
    connection_state = Signal(str)
    error_message = Signal(str)

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = MODBUS_TCP_PORT,
        unit_id: int = MODBUS_UNIT_ID,
        poll_interval_ms: int = 500,
        client_factory: Callable[..., ModbusTcpClient] = ModbusTcpClient,
        parent=None,
    ) -> None:
        super().__init__(parent)
        if not 100 <= poll_interval_ms <= 10000:
            raise ValueError("Read-only monitor interval must be 100..10000 ms")
        self._host = host
        self._port = port
        self._unit_id = unit_id
        self._poll_interval_ms = poll_interval_ms
        self._client_factory = client_factory
        self._stop_event = threading.Event()

    def stop_monitor(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        monitor: ReadOnlyLiveMonitor | None = None
        try:
            # No socket is constructed until this worker's thread starts.
            client = self._client_factory(self._host, self._port, self._unit_id)
            monitor = ReadOnlyLiveMonitor(client)
            first = monitor.connect()
            self.connection_state.emit("connected · read-only")
            self.status_received.emit(first)
            while not self._stop_event.wait(self._poll_interval_ms / 1000.0):
                try:
                    self.status_received.emit(monitor.poll())
                except LiveStatusError as exc:
                    self.error_message.emit(str(exc))
                    break
        except Exception as exc:  # noqa: BLE001 - no exception may escape a QThread entry point
            self.error_message.emit(str(exc))
        finally:
            if monitor is not None:
                monitor.close()
            self.connection_state.emit("disconnected")
