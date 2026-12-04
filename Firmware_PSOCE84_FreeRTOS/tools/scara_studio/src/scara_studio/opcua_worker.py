"""Session-scoped Qt worker for the read-only OPC UA telemetry monitor."""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
from collections.abc import Callable

from .live_monitor import LiveStatusError
from .opcua_monitor import (
    OpcUaLiveStatusAdapter,
    OpcUaMonitorError,
    OpcUaReadOnlySession,
    age_legacy_telemetry,
    validate_anonymous_loopback_endpoint,
)
from .read_only_worker import SharedReadOnlyMonitorWorker

_LOGGER = logging.getLogger("scara_studio.opcua_worker")


def _default_session_factory(endpoint: str) -> OpcUaReadOnlySession:
    """Import asyncua only after the operator explicitly requests a session."""
    try:
        from asyncua import Client, ua
    except ImportError as exc:
        raise RuntimeError(
            "asyncua 1.1.8 is unavailable in the SCARA Studio environment."
        ) from exc
    client = Client(endpoint, timeout=5.0)
    return OpcUaReadOnlySession(client, ua)


class OpcUaReadOnlyMonitorWorker(SharedReadOnlyMonitorWorker):
    """Read one validated UA frame at a time; never issue UA or Modbus writes.

    The inherited signal surface keeps the UI wiring uniform. The inherited
    worker run loop is replaced entirely, and both write gates remain unset.
    This worker has no persistent retry loop: after disconnect or error it
    closes its one session and the QThread finishes. The UI can then explicitly
    start a new session on the same worker object or construct another worker.
    """

    def __init__(
        self,
        parent=None,
        *,
        poll_interval_ms: int = 500,
        session_factory: Callable[[str], object] | None = None,
    ) -> None:
        if not 100 <= poll_interval_ms <= 10_000:
            raise ValueError("OPC UA monitor interval must be 100..10000 ms")
        super().__init__(parent=parent)
        self._opcua_poll_interval_s = poll_interval_ms / 1000.0
        self._opcua_session_factory = session_factory or _default_session_factory
        self._opcua_lock = threading.Lock()
        self._opcua_endpoint: str | None = None
        self._opcua_disconnect_requested = False
        self._opcua_stop_requested = False
        self._opcua_loop: asyncio.AbstractEventLoop | None = None
        self._opcua_wakeup: asyncio.Event | None = None
        self._opcua_main_task: asyncio.Task | None = None

    def connect_opcua(self, endpoint: str) -> None:
        """Queue an explicit loopback-only connection before starting the thread."""
        safe_endpoint = validate_anonymous_loopback_endpoint(endpoint)
        if self.isRunning():
            raise RuntimeError("Wait for the current OPC UA session to retire before reconnecting.")
        with self._opcua_lock:
            self._opcua_endpoint = safe_endpoint
            self._opcua_disconnect_requested = False
            self._opcua_stop_requested = False
        self._stop_event.clear()

    def connect_extension(self, *args, **kwargs) -> None:
        raise RuntimeError("OPC UA monitor accepts connect_opcua(endpoint) only.")

    def connect_legacy(self, *args, **kwargs) -> None:
        raise RuntimeError("Separate legacy Modbus connections are disabled in OPC UA mode.")

    def disconnect_legacy(self) -> None:
        raise RuntimeError("Separate legacy Modbus connections are disabled in OPC UA mode.")

    def queue_extension_request(self, request, *, ttl_ms: int | None = None) -> bool:
        self.request_rejected.emit(request, "OPC UA monitor is read-only")
        return False

    def queue_settings_request(self, request, *, ttl_ms: int | None = None) -> bool:
        self.settings_request_rejected.emit(request, "OPC UA monitor is read-only")
        return False

    def capture_installation_profile(self, machine_id: str, destination: str) -> bool:
        self.installation_profile_error.emit(
            "The OPC UA monitor frame does not contain installation-profile data."
        )
        return False

    def read_settings_snapshot(self) -> bool:
        self.settings_snapshot_error.emit(
            "The OPC UA monitor frame does not contain retained-settings data."
        )
        return False

    def disconnect_extension(self) -> None:
        self._request_shutdown(stop=False)

    def stop_monitor(self) -> None:
        self._request_shutdown(stop=True)

    def _request_shutdown(self, *, stop: bool) -> None:
        with self._opcua_lock:
            self._opcua_disconnect_requested = True
            self._opcua_stop_requested = self._opcua_stop_requested or stop
            loop = self._opcua_loop
            task = self._opcua_main_task
            wakeup = self._opcua_wakeup
        if loop is None or not self.isRunning():
            return

        def wake_and_cancel() -> None:
            if wakeup is not None:
                wakeup.set()
            if task is not None and not task.done():
                task.cancel()

        try:
            loop.call_soon_threadsafe(wake_and_cancel)
        except RuntimeError:
            # The event loop may already have finished its final cleanup.
            pass

    def run(self) -> None:
        try:
            asyncio.run(self._run_session())
        except Exception as exc:  # noqa: BLE001 - QThread boundary
            message = self._safe_error_text(exc)
            _LOGGER.warning("OPC UA worker failed (%s)", type(exc).__name__)
            self.error_message.emit(message)
            self.legacy_error_message.emit(message)
            self.connection_state.emit("disconnected")
            self.legacy_connection_state.emit("disconnected")
        finally:
            with self._opcua_lock:
                self._opcua_loop = None
                self._opcua_wakeup = None
                self._opcua_main_task = None
                self._opcua_endpoint = None
                self._opcua_disconnect_requested = False
                self._opcua_stop_requested = False

    async def _run_session(self) -> None:
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        wakeup = asyncio.Event()
        with self._opcua_lock:
            endpoint = self._opcua_endpoint
            self._opcua_loop = loop
            self._opcua_wakeup = wakeup
            self._opcua_main_task = task
            disconnect_requested = self._opcua_disconnect_requested
            stop_requested = self._opcua_stop_requested
        if endpoint is None:
            return

        session = None
        adapter: OpcUaLiveStatusAdapter | None = None
        connected_state_announced = False
        try:
            if disconnect_requested or stop_requested:
                return
            self.connection_state.emit("connecting · read-only")
            self.legacy_connection_state.emit("connecting · read-only")
            _LOGGER.info("OPC UA read-only monitor connection requested")
            session = self._opcua_session_factory(endpoint)
            if inspect.isawaitable(session):
                session = await session
            first_frame = await asyncio.wait_for(session.connect(), timeout=30.0)
            if self._shutdown_requested():
                return
            adapter = OpcUaLiveStatusAdapter(first_frame)
            first_status = adapter.connect(first_frame)
            connected_state_announced = True
            self.connection_state.emit("connected · read-only")
            self.legacy_connection_state.emit(
                "connected · legacy read-only · best-effort snapshot"
            )
            _LOGGER.info("OPC UA read-only monitor connected and schema validated")
            self.status_received.emit(first_status)
            self.telemetry_received.emit(
                age_legacy_telemetry(
                    first_frame.telemetry,
                    now_monotonic_s=time.monotonic(),
                )
            )

            while not self._shutdown_requested():
                try:
                    await asyncio.wait_for(
                        wakeup.wait(), timeout=self._opcua_poll_interval_s
                    )
                    wakeup.clear()
                    if self._shutdown_requested():
                        break
                except asyncio.TimeoutError:
                    pass
                if self._shutdown_requested():
                    break
                frame = await asyncio.wait_for(session.read_frame(), timeout=10.0)
                status = adapter.poll(frame)
                telemetry = age_legacy_telemetry(
                    frame.telemetry,
                    now_monotonic_s=time.monotonic(),
                )
                self.status_received.emit(status)
                self.telemetry_received.emit(telemetry)
        except asyncio.CancelledError:
            if not self._shutdown_requested():
                raise
        except (OpcUaMonitorError, LiveStatusError) as exc:
            message = self._safe_error_text(exc)
            _LOGGER.warning("OPC UA monitor error (%s)", type(exc).__name__)
            self.error_message.emit(message)
            self.legacy_error_message.emit(message)
        except Exception as exc:  # noqa: BLE001 - keep server text out of UI/logs
            message = self._safe_error_text(exc)
            _LOGGER.warning("OPC UA monitor failure (%s)", type(exc).__name__)
            self.error_message.emit(message)
            self.legacy_error_message.emit(message)
        finally:
            if adapter is not None:
                adapter.close()
            if session is not None:
                try:
                    await asyncio.wait_for(session.close(), timeout=3.0)
                except Exception as exc:  # noqa: BLE001 - bounded cleanup only
                    _LOGGER.warning(
                        "OPC UA session cleanup failed (%s)", type(exc).__name__
                    )
            self.connection_state.emit("disconnected")
            self.legacy_connection_state.emit("disconnected")
            if connected_state_announced:
                _LOGGER.info("OPC UA read-only monitor disconnected")

    def _shutdown_requested(self) -> bool:
        with self._opcua_lock:
            return self._opcua_disconnect_requested or self._opcua_stop_requested

    @staticmethod
    def _safe_error_text(exc: Exception) -> str:
        if isinstance(exc, OpcUaMonitorError):
            return str(exc)
        return f"OPC UA monitor failed ({type(exc).__name__})."

