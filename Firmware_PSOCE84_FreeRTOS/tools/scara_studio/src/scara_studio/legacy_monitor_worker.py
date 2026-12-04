"""Single-owner Qt worker for explicitly requested legacy FC04 monitoring."""

from __future__ import annotations

import threading
from collections.abc import Callable

from PySide6.QtCore import QThread, Signal

from .legacy_telemetry import (
    LEGACY_MODBUS_TCP_PORT,
    LEGACY_MODBUS_UNIT_ID,
    LegacyTelemetryError,
    ReadOnlyLegacyTelemetry,
)
from .modbus import ModbusTcpClient


class LegacyTelemetryWorker(QThread):
    """Polls only the legacy FC04 status image; it has no write path."""

    telemetry_received = Signal(object)
    connection_state = Signal(str)
    error_message = Signal(str)

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = LEGACY_MODBUS_TCP_PORT,
        unit_id: int = LEGACY_MODBUS_UNIT_ID,
        poll_interval_ms: int = 40,
        client_factory: Callable[..., ModbusTcpClient] = ModbusTcpClient,
        parent=None,
    ) -> None:
        super().__init__(parent)
        if not 40 <= poll_interval_ms <= 10000:
            raise ValueError("Legacy telemetry interval must be 40..10000 ms")
        self._host = host
        self._port = port
        self._unit_id = unit_id
        self._poll_interval_ms = poll_interval_ms
        self._client_factory = client_factory
        self._stop_event = threading.Event()

    def stop_monitor(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        service: ReadOnlyLegacyTelemetry | None = None
        try:
            # The client is constructed only after the operator starts the worker.
            transport = self._client_factory(self._host, self._port, self._unit_id)
            service = ReadOnlyLegacyTelemetry(transport)
            self.telemetry_received.emit(service.connect())
            self.connection_state.emit("connected · legacy read-only · best-effort snapshot")
            while not self._stop_event.wait(self._poll_interval_ms / 1000.0):
                self.telemetry_received.emit(service.poll())
        except (LegacyTelemetryError, OSError, RuntimeError) as exc:
            self.error_message.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - nothing may escape the QThread entry point
            self.error_message.emit(f"Unexpected legacy monitor error: {exc}")
        finally:
            if service is not None:
                service.close()
            self.connection_state.emit("disconnected")
