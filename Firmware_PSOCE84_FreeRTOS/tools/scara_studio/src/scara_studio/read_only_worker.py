"""One serialized Qt worker for PLC monitoring and gated extension writes.

The extension snapshot and legacy FC04 telemetry may use different server
ports, but all client construction and Modbus transactions are owned by this
single thread. The shipped GUI omits the generic motion/upload write gate. It
supplies a separate safety-gated callback only for scoped retained-settings
transactions; normal monitor and telemetry polling remain FC04-only.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

from .installation_profile import build_installation_profile
from .legacy_telemetry import (
    LEGACY_MODBUS_TCP_PORT,
    LEGACY_MODBUS_UNIT_ID,
    LegacyTelemetryError,
    ReadOnlyLegacyTelemetry,
)
from .live_monitor import LiveStatus, LiveStatusError, ReadOnlyLiveMonitor
from .modbus import MODBUS_TCP_PORT, MODBUS_UNIT_ID, ModbusTcpClient
from .protocol import ControlRequest, Operation, decode_control_request
from .write_scheduler import BoundedWriteScheduler, ScheduledWrite, WritePriority


@dataclass(frozen=True)
class _Endpoint:
    host: str
    port: int
    unit_id: int


@dataclass(frozen=True)
class _ProfileCaptureRequest:
    machine_id: str
    destination: str
    endpoint_generation: int


@dataclass(frozen=True)
class _SettingsSnapshotRequest:
    endpoint_generation: int


class SharedReadOnlyMonitorWorker(QThread):
    """Serialize monitor traffic and gated extension writes on one thread.

    The worker is started lazily by the UI and opens a socket only after one
    monitor is explicitly requested. Each service has an independent poll
    interval; no Modbus transaction overlaps another. If configured, generic
    STOP/control writes outrank heartbeat writes, which outrank due reads;
    upload chunks are served only after due reads. The application supplies a
    separate gate for retained-settings writes, but no generic motion/upload
    write gate.
    """

    status_received = Signal(object)
    telemetry_received = Signal(object)
    connection_state = Signal(str)
    legacy_connection_state = Signal(str)
    error_message = Signal(str)
    legacy_error_message = Signal(str)
    request_published = Signal(object)
    request_rejected = Signal(object, str)
    write_error = Signal(str)
    installation_profile_received = Signal(str, object)
    installation_profile_error = Signal(str)
    settings_snapshot_received = Signal(object)
    settings_snapshot_error = Signal(str)
    settings_request_started = Signal(object)
    settings_request_published = Signal(object)
    settings_request_rejected = Signal(object, str)
    settings_request_uncertain = Signal(object, str)

    def __init__(
        self,
        *,
        extension_poll_interval_ms: int = 500,
        legacy_poll_interval_ms: int = 40,
        client_factory: Callable[..., ModbusTcpClient] = ModbusTcpClient,
        write_gate: Callable[[ControlRequest, LiveStatus | None], bool] | None = None,
        settings_write_gate: Callable[[ControlRequest, LiveStatus | None], bool] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        if not 100 <= extension_poll_interval_ms <= 10000:
            raise ValueError("Extension monitor interval must be 100..10000 ms")
        if not 40 <= legacy_poll_interval_ms <= 10000:
            raise ValueError("Legacy telemetry interval must be 40..10000 ms")
        self._extension_poll_interval_s = extension_poll_interval_ms / 1000.0
        self._legacy_poll_interval_s = legacy_poll_interval_ms / 1000.0
        self._client_factory = client_factory
        # MainWindow omits the generic control/upload write gate. It supplies
        # a separate gate for explicit, scoped retained-settings transactions;
        # normal monitor polling remains FC04-only.
        self._write_gate = write_gate
        self._settings_write_gate = settings_write_gate
        self._lock = threading.Lock()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._extension_endpoint: _Endpoint | None = None
        self._legacy_endpoint: _Endpoint | None = None
        self._extension_disconnect_pending = False
        self._legacy_disconnect_pending = False
        self._extension_request_generation = 0
        self._legacy_request_generation = 0
        self._extension_connected_generation: int | None = None
        self._profile_capture_request: _ProfileCaptureRequest | None = None
        self._settings_snapshot_request: _SettingsSnapshotRequest | None = None
        self._write_scheduler = BoundedWriteScheduler()
        self._settings_write_scheduler = BoundedWriteScheduler(
            max_pending=8,
            reserved_control_slots=2,
            reserved_stop_slots=1,
            max_upload_pending=1,
        )

    def connect_extension(
        self,
        host: str,
        port: int = MODBUS_TCP_PORT,
        unit_id: int = MODBUS_UNIT_ID,
    ) -> None:
        self._set_endpoint("extension", _Endpoint(host, port, unit_id))

    def disconnect_extension(self) -> None:
        self._set_endpoint("extension", None, notify_disconnect=True)

    def capture_installation_profile(self, machine_id: str, destination: str) -> bool:
        """Queue one operator-requested FC04 profile capture on the shared worker."""
        if (not isinstance(machine_id, str) or not machine_id.strip()
                or not isinstance(destination, str) or not destination.strip()):
            raise ValueError("A machine label and destination path are required")
        with self._lock:
            endpoint = self._extension_endpoint
            generation = self._extension_connected_generation
            if endpoint is None or generation is None:
                return False
            if self._profile_capture_request is not None:
                return False
            self._profile_capture_request = _ProfileCaptureRequest(
                machine_id=machine_id,
                destination=destination,
                endpoint_generation=generation,
            )
        self._wake_event.set()
        return True

    def read_settings_snapshot(self) -> bool:
        """Queue one coherent retained-settings FC04 read on the shared worker."""
        with self._lock:
            generation = self._extension_connected_generation
            if self._extension_endpoint is None or generation is None:
                return False
            if self._settings_snapshot_request is not None:
                return False
            self._settings_snapshot_request = _SettingsSnapshotRequest(generation)
        self._wake_event.set()
        return True

    def connect_legacy(
        self,
        host: str,
        port: int = LEGACY_MODBUS_TCP_PORT,
        unit_id: int = LEGACY_MODBUS_UNIT_ID,
    ) -> None:
        self._set_endpoint("legacy", _Endpoint(host, port, unit_id))

    def disconnect_legacy(self) -> None:
        self._set_endpoint("legacy", None, notify_disconnect=True)

    def queue_extension_request(self, request: ControlRequest, *, ttl_ms: int | None = None) -> bool:
        """Queue one mailbox request when an explicit integration gate exists.

        The FC16 acknowledgement is reported by ``request_published``; PLC
        acceptance still has to be correlated from ``status_received`` using
        the request ID. Queue entries are discarded on disconnect/reconnect,
        and no request is replayed onto a new endpoint generation.
        """
        if self._write_gate is None:
            self.request_rejected.emit(request, "Extension writes are disabled in this GUI build")
            return False
        try:
            if request.operation in (
                Operation.PREPARE_SETTINGS,
                Operation.COMMIT_SETTINGS,
                Operation.CANCEL_SETTINGS,
            ):
                raise ValueError("Retained-settings requests must use the settings-only queue")
            header = request.header_words()
            payload = request.chunk_payload() if request.operation == Operation.UPLOAD_CHUNK else ()
            decode_control_request(header, payload)
        except (TypeError, ValueError) as exc:
            self.request_rejected.emit(request, f"Invalid extension request: {exc}")
            return False
        priority = self._write_scheduler.priority_for(request)
        if ttl_ms is None:
            ttl_ms = {
                WritePriority.HEARTBEAT: 400,
                WritePriority.UPLOAD_CHUNK: 5000,
                WritePriority.STOP: 0,
            }.get(priority, 1000)
        if ttl_ms < 0 or ttl_ms > 30000 or (ttl_ms == 0 and priority != WritePriority.STOP):
            raise ValueError("Request TTL must be 1..30000 ms; only STOP may be unbounded")
        disconnected = False
        with self._lock:
            generation = self._extension_connected_generation
            if generation is None or self._extension_endpoint is None:
                disconnected = True
                accepted = False
            else:
                now = time.monotonic()
                expires_at = None if ttl_ms == 0 else now + ttl_ms / 1000.0
                accepted = self._write_scheduler.submit(
                    request,
                    endpoint_generation=generation,
                    now=now,
                    expires_at=expires_at,
                )
        if disconnected:
            self.request_rejected.emit(request, "Extension endpoint is not connected")
            return False
        if not accepted:
            self.request_rejected.emit(request, "Bounded extension request queue is full")
            return False
        self._wake_event.set()
        return True

    def queue_settings_request(self, request: ControlRequest, *, ttl_ms: int | None = None) -> bool:
        """Queue only the settings transaction's HELLO/heartbeat/settings/release operations.

        This gate and queue are separate from generic motion/upload writes and
        remain disabled unless an integration supplies ``settings_write_gate``.
        """
        allowed = {
            Operation.HELLO,
            Operation.HEARTBEAT,
            Operation.RELEASE_SESSION,
            Operation.PREPARE_SETTINGS,
            Operation.COMMIT_SETTINGS,
            Operation.CANCEL_SETTINGS,
        }
        if self._settings_write_gate is None:
            self.settings_request_rejected.emit(request, "Retained-settings writes are disabled in this GUI build")
            return False
        try:
            if request.operation not in allowed:
                raise ValueError("Settings queue accepts only HELLO, HEARTBEAT, settings, and RELEASE_SESSION")
            header = request.header_words()
            decode_control_request(
                header,
                request.chunk_payload() if request.operation == Operation.UPLOAD_CHUNK else (),
                request.settings_words,
            )
        except (TypeError, ValueError) as exc:
            self.settings_request_rejected.emit(request, f"Invalid retained-settings request: {exc}")
            return False
        priority = BoundedWriteScheduler.priority_for(request)
        if ttl_ms is None:
            ttl_ms = 400 if priority == WritePriority.HEARTBEAT else 5000
        if not 1 <= ttl_ms <= 30000:
            raise ValueError("Settings request TTL must be 1..30000 ms")
        with self._lock:
            generation = self._extension_connected_generation
            if generation is None or self._extension_endpoint is None:
                disconnected = True
                accepted = False
            else:
                now = time.monotonic()
                accepted = self._settings_write_scheduler.submit(
                    request,
                    endpoint_generation=generation,
                    now=now,
                    expires_at=now + ttl_ms / 1000.0,
                )
                disconnected = False
        if disconnected:
            self.settings_request_rejected.emit(request, "Extension endpoint is not connected")
            return False
        if not accepted:
            self.settings_request_rejected.emit(request, "Bounded retained-settings queue is full")
            return False
        self._wake_event.set()
        return True

    def stop_monitor(self) -> None:
        """Close all active services and stop the worker thread."""
        self._stop_event.set()
        self._wake_event.set()

    def _set_endpoint(
        self, service: str, endpoint: _Endpoint | None, *, notify_disconnect: bool = False
    ) -> None:
        if endpoint is not None and (
            not endpoint.host
            or not 1 <= endpoint.port <= 65535
            or not 0 <= endpoint.unit_id <= 255
        ):
            raise ValueError("Invalid read-only Modbus endpoint")
        with self._lock:
            if service == "extension":
                self._extension_endpoint = endpoint
                self._extension_disconnect_pending = notify_disconnect
                self._extension_request_generation += 1
                self._extension_connected_generation = None
                discarded = self._write_scheduler.clear()
                settings_discarded = self._settings_write_scheduler.clear()
                pending_snapshot = self._settings_snapshot_request
                self._settings_snapshot_request = None
            else:
                self._legacy_endpoint = endpoint
                self._legacy_disconnect_pending = notify_disconnect
                self._legacy_request_generation += 1
                discarded = ()
                settings_discarded = ()
                pending_snapshot = None
        for item in discarded:
            self.request_rejected.emit(item.request, "Extension endpoint changed; request discarded")
        for item in settings_discarded:
            self.settings_request_rejected.emit(item.request, "Extension endpoint changed; request discarded")
        if pending_snapshot is not None:
            self.settings_snapshot_error.emit("Extension endpoint changed before settings snapshot read")
        self._wake_event.set()

    def _request_snapshot(self):
        with self._lock:
            return (
                self._extension_endpoint,
                self._extension_request_generation,
                self._extension_disconnect_pending,
                self._legacy_endpoint,
                self._legacy_request_generation,
                self._legacy_disconnect_pending,
            )

    def _take_profile_capture_request(self) -> _ProfileCaptureRequest | None:
        with self._lock:
            request = self._profile_capture_request
            self._profile_capture_request = None
            return request

    def _acknowledge_disconnect(self, service: str) -> None:
        with self._lock:
            if service == "extension":
                self._extension_disconnect_pending = False
            else:
                self._legacy_disconnect_pending = False

    def _clear_failed_request(self, service: str, generation: int) -> None:
        with self._lock:
            if service == "extension":
                if self._extension_request_generation == generation:
                    self._extension_endpoint = None
                    self._extension_request_generation += 1
                    self._extension_connected_generation = None
                    discarded = self._write_scheduler.clear()
                    settings_discarded = self._settings_write_scheduler.clear()
                else:
                    discarded = ()
                    settings_discarded = ()
            elif self._legacy_request_generation == generation:
                self._legacy_endpoint = None
                self._legacy_request_generation += 1
                discarded = ()
                settings_discarded = ()
            else:
                discarded = ()
                settings_discarded = ()
        for item in discarded:
            self.request_rejected.emit(item.request, "Extension connection lost; request discarded")
        for item in settings_discarded:
            self.settings_request_rejected.emit(item.request, "Extension connection lost; request discarded")

    def _next_scheduled_write(
        self, *, now: float, endpoint_generation: int | None, pop: bool
    ) -> ScheduledWrite | None:
        generation = -1 if endpoint_generation is None else endpoint_generation
        with self._lock:
            if pop:
                item, dropped = self._write_scheduler.pop_next(
                    now=now, endpoint_generation=generation
                )
            else:
                item, dropped = self._write_scheduler.peek_next(
                    now=now, endpoint_generation=generation
                )
        for dropped_item in dropped:
            reason = (
                "Extension request expired before publication"
                if dropped_item.expires_at is not None and now >= dropped_item.expires_at
                else "Extension endpoint generation changed; request discarded"
            )
            self.request_rejected.emit(dropped_item.request, reason)
        return item

    def _next_scheduled_settings_write(
        self, *, now: float, endpoint_generation: int | None, pop: bool
    ) -> ScheduledWrite | None:
        generation = -1 if endpoint_generation is None else endpoint_generation
        with self._lock:
            if pop:
                item, dropped = self._settings_write_scheduler.pop_next(
                    now=now, endpoint_generation=generation
                )
            else:
                item, dropped = self._settings_write_scheduler.peek_next(
                    now=now, endpoint_generation=generation
                )
        for dropped_item in dropped:
            reason = (
                "Retained-settings request expired before publication"
                if dropped_item.expires_at is not None and now >= dropped_item.expires_at
                else "Extension endpoint generation changed; request discarded"
            )
            self.settings_request_rejected.emit(dropped_item.request, reason)
        return item

    def _claim_settings_dispatch(
        self, *, now: float, endpoint_generation: int | None
    ) -> tuple[ScheduledWrite | None, ScheduledWrite | None]:
        """Atomically let an already-queued STOP outrank a settings dispatch.

        The event loop's earlier generic-queue peek is only advisory. This
        claim is the ordering boundary immediately before a settings request
        leaves its queue, so a STOP submitted after that peek still wins.
        Returns ``(settings_item, stop_item)``; at most one is non-None.
        """
        generation = -1 if endpoint_generation is None else endpoint_generation
        now = time.monotonic() if now is None else now
        with self._lock:
            generic, generic_dropped = self._write_scheduler.peek_next(
                now=now, endpoint_generation=generation
            )
            settings_item = None
            stop_item = None
            settings_dropped: tuple[ScheduledWrite, ...] = ()
            preempted_settings: tuple[ScheduledWrite, ...] = ()
            if generic is not None and generic.priority == WritePriority.STOP:
                stop_item, extra_dropped = self._write_scheduler.pop_next(
                    now=now, endpoint_generation=generation
                )
                generic_dropped = (*generic_dropped, *extra_dropped)
                # A STOP may be rejected by the generic safety gate. Clear
                # settings now so that this transaction cannot publish on a
                # later loop turn after STOP has been consumed.
                preempted_settings = self._settings_write_scheduler.clear()
            else:
                settings_item, settings_dropped = self._settings_write_scheduler.pop_next(
                    now=now, endpoint_generation=generation
                )

        # Scheduler cleanup is performed under the same lock as the claim,
        # while callbacks run outside it to avoid re-entrant queue mutations.
        seen_generic: set[int] = set()
        for dropped_item in generic_dropped:
            if dropped_item.sequence in seen_generic:
                continue
            seen_generic.add(dropped_item.sequence)
            reason = (
                "Extension request expired before publication"
                if dropped_item.expires_at is not None and now >= dropped_item.expires_at
                else "Extension endpoint generation changed; request discarded"
            )
            self.request_rejected.emit(dropped_item.request, reason)
        seen_settings: set[int] = set()
        for dropped_item in settings_dropped:
            if dropped_item.sequence in seen_settings:
                continue
            seen_settings.add(dropped_item.sequence)
            reason = (
                "Retained-settings request expired before publication"
                if dropped_item.expires_at is not None and now >= dropped_item.expires_at
                else "Extension endpoint generation changed; request discarded"
            )
            self.settings_request_rejected.emit(dropped_item.request, reason)
        for preempted_item in preempted_settings:
            self.settings_request_rejected.emit(
                preempted_item.request,
                "Retained-settings request rejected because STOP preempted the settings transaction",
            )
        return settings_item, stop_item

    def _start_settings_publication_or_take_stop(
        self, item: ScheduledWrite
    ) -> ScheduledWrite | None:
        """Linearize settings publication start against a newly queued STOP.

        If STOP is already queued when the start is claimed, reject the
        selected request and clear the remaining settings queue before
        returning STOP for immediate execution. Otherwise
        ``settings_request_started`` is emitted while holding the same lock
        used by STOP submission; any later STOP is then ordered after this
        possibly in-flight publication.
        """
        now = time.monotonic()
        generation = item.endpoint_generation
        with self._lock:
            generic, generic_dropped = self._write_scheduler.peek_next(
                now=now, endpoint_generation=generation
            )
            stop_item = None
            preempted_settings: tuple[ScheduledWrite, ...] = ()
            if generic is not None and generic.priority == WritePriority.STOP:
                stop_item, extra_dropped = self._write_scheduler.pop_next(
                    now=now, endpoint_generation=generation
                )
                generic_dropped = (*generic_dropped, *extra_dropped)
                preempted_settings = (
                    item,
                    *self._settings_write_scheduler.clear(),
                )
            else:
                self.settings_request_started.emit(item.request)

        for dropped_item in generic_dropped:
            reason = (
                "Extension request expired before publication"
                if dropped_item.expires_at is not None and now >= dropped_item.expires_at
                else "Extension endpoint generation changed; request discarded"
            )
            self.request_rejected.emit(dropped_item.request, reason)
        for preempted_item in preempted_settings:
            self.settings_request_rejected.emit(
                preempted_item.request,
                "Retained-settings request rejected because STOP preempted the settings transaction",
            )
        return stop_item

    def _execute_scheduled_write(
        self, client: ModbusTcpClient | None, status: LiveStatus | None, item: ScheduledWrite
    ) -> str | None:
        if self._write_gate is None:
            self.request_rejected.emit(item.request, "Extension writes are disabled in this GUI build")
            return None
        try:
            if not self._write_gate(item.request, status):
                self.request_rejected.emit(item.request, "Extension write safety gate is closed")
                return None
            if client is None:
                self.request_rejected.emit(item.request, "Extension client is disconnected")
                return None
            client.write_control_request(item.request)
            # This means the Modbus FC16 exchange completed. It is not the
            # PLC-level acceptance/terminal acknowledgement.
            self.request_published.emit(item.request)
            return None
        except Exception as exc:  # noqa: BLE001 - QThread boundary
            return str(exc)

    def _execute_scheduled_settings_write(
        self, client: ModbusTcpClient | None, status: LiveStatus | None, item: ScheduledWrite
    ) -> str | None:
        if self._settings_write_gate is None:
            self.settings_request_rejected.emit(item.request, "Retained-settings writes are disabled in this GUI build")
            return None
        publication_started = False
        try:
            if not self._settings_write_gate(item.request, status):
                self.settings_request_rejected.emit(item.request, "Retained-settings write safety gate is closed")
                return None
            if client is None:
                self.settings_request_rejected.emit(item.request, "Extension client is disconnected")
                return None
            # This is the final STOP-priority check and the publication claim.
            # It shares the queue lock with generic STOP submission, so a STOP
            # that arrived after the event-loop peek cannot be bypassed.
            stop_item = self._start_settings_publication_or_take_stop(item)
            if stop_item is not None:
                return self._execute_scheduled_write(client, status, stop_item)
            publication_started = True
            client.write_control_request(item.request)
            self.settings_request_published.emit(item.request)
            return None
        except Exception as exc:  # noqa: BLE001 - QThread boundary
            from .modbus import SettingsRequestPublicationUncertain
            if isinstance(exc, SettingsRequestPublicationUncertain):
                self.settings_request_uncertain.emit(item.request, str(exc))
            elif publication_started:
                self.settings_request_uncertain.emit(
                    item.request,
                    f"Request failed after publication started; outcome is uncertain: {exc}",
                )
            else:
                self.settings_request_rejected.emit(item.request, f"Request failed before publication started: {exc}")
            return str(exc)

    def _take_settings_snapshot_request(self) -> _SettingsSnapshotRequest | None:
        with self._lock:
            request = self._settings_snapshot_request
            self._settings_snapshot_request = None
            return request

    def run(self) -> None:
        extension: ReadOnlyLiveMonitor | None = None
        extension_client: ModbusTcpClient | None = None
        extension_endpoint: _Endpoint | None = None
        latest_extension_status: LiveStatus | None = None
        legacy: ReadOnlyLegacyTelemetry | None = None
        legacy_endpoint: _Endpoint | None = None
        next_extension_poll = 0.0
        next_legacy_poll = 0.0

        try:
            while not self._stop_event.is_set():
                # Clear before reading desired state: requests arriving after
                # the snapshot set the event and cannot be lost before wait().
                self._wake_event.clear()
                (
                    requested_extension,
                    extension_generation,
                    extension_disconnect_pending,
                    requested_legacy,
                    legacy_generation,
                    legacy_disconnect_pending,
                ) = self._request_snapshot()

                if extension is not None and requested_extension != extension_endpoint:
                    extension.close()
                    extension = None
                    extension_client = None
                    extension_endpoint = None
                    latest_extension_status = None
                    self.connection_state.emit("disconnected")
                    self._acknowledge_disconnect("extension")
                elif extension is None and requested_extension is None and extension_disconnect_pending:
                    self.connection_state.emit("disconnected")
                    self._acknowledge_disconnect("extension")
                if legacy is not None and requested_legacy != legacy_endpoint:
                    legacy.close()
                    legacy = None
                    legacy_endpoint = None
                    self.legacy_connection_state.emit("disconnected")
                    self._acknowledge_disconnect("legacy")
                elif legacy is None and requested_legacy is None and legacy_disconnect_pending:
                    self.legacy_connection_state.emit("disconnected")
                    self._acknowledge_disconnect("legacy")

                if requested_extension is not None and extension is None:
                    self.connection_state.emit("connecting · read-only")
                    candidate: ReadOnlyLiveMonitor | None = None
                    client: ModbusTcpClient | None = None
                    try:
                        client = self._client_factory(
                            requested_extension.host,
                            requested_extension.port,
                            requested_extension.unit_id,
                        )
                        candidate = ReadOnlyLiveMonitor(client)
                        first = candidate.connect()
                        with self._lock:
                            current = (
                                self._extension_request_generation == extension_generation
                                and self._extension_endpoint == requested_extension
                            )
                            if current:
                                self._extension_connected_generation = extension_generation
                        if not current:
                            candidate.close()
                            self.connection_state.emit("disconnected")
                        else:
                            extension = candidate
                            extension_client = client
                            extension_endpoint = requested_extension
                            latest_extension_status = first
                            next_extension_poll = time.monotonic() + self._extension_poll_interval_s
                            self.connection_state.emit("connected · read-only")
                            self.status_received.emit(first)
                    except Exception as exc:  # noqa: BLE001 - QThread boundary
                        if candidate is not None:
                            candidate.close()
                        self.error_message.emit(str(exc))
                        self.connection_state.emit("disconnected")
                        self._acknowledge_disconnect("extension")
                        self._clear_failed_request("extension", extension_generation)
                        requested_extension = None

                if requested_legacy is not None and legacy is None:
                    self.legacy_connection_state.emit("connecting · read-only")
                    candidate_legacy: ReadOnlyLegacyTelemetry | None = None
                    try:
                        client = self._client_factory(
                            requested_legacy.host,
                            requested_legacy.port,
                            requested_legacy.unit_id,
                        )
                        candidate_legacy = ReadOnlyLegacyTelemetry(client)
                        first_legacy = candidate_legacy.connect()
                        legacy = candidate_legacy
                        legacy_endpoint = requested_legacy
                        next_legacy_poll = time.monotonic() + self._legacy_poll_interval_s
                        self.legacy_connection_state.emit(
                            "connected · legacy read-only · best-effort snapshot"
                        )
                        self.telemetry_received.emit(first_legacy)
                    except Exception as exc:  # noqa: BLE001 - QThread boundary
                        if candidate_legacy is not None:
                            candidate_legacy.close()
                        self.legacy_error_message.emit(str(exc))
                        self.legacy_connection_state.emit("disconnected")
                        self._acknowledge_disconnect("legacy")
                        self._clear_failed_request("legacy", legacy_generation)
                        requested_legacy = None

                if self._stop_event.is_set():
                    break

                now = time.monotonic()
                with self._lock:
                    active_generation = self._extension_connected_generation
                pending_write = self._next_scheduled_write(
                    now=now, endpoint_generation=active_generation, pop=False
                )
                pending_settings_write = self._next_scheduled_settings_write(
                    now=now, endpoint_generation=active_generation, pop=False
                )

                # STOP, other controls, and heartbeat writes preempt all
                # scheduled reads. Upload chunks remain below due telemetry.
                if pending_write is not None and pending_write.priority < WritePriority.UPLOAD_CHUNK:
                    selected = self._next_scheduled_write(
                        now=time.monotonic(), endpoint_generation=active_generation, pop=True
                    )
                    if selected is not None:
                        write_failure = self._execute_scheduled_write(
                            extension_client, latest_extension_status, selected
                        )
                        if write_failure is not None:
                            self.write_error.emit(write_failure)
                            if extension is not None:
                                extension.close()
                            extension = None
                            extension_client = None
                            extension_endpoint = None
                            latest_extension_status = None
                            self.connection_state.emit("disconnected")
                            self._clear_failed_request("extension", extension_generation)
                        continue

                due = []
                if extension is not None and now >= next_extension_poll:
                    due.append((0, "extension"))
                if legacy is not None and now >= next_legacy_poll:
                    due.append((1, "legacy"))
                if due:
                    # Deterministic tie-break; each poll returns before the
                    # next one begins, even when both endpoints are configured.
                    service_name = min(due)[1]
                    if service_name == "extension" and extension is not None:
                        try:
                            latest_extension_status = extension.poll()
                            self.status_received.emit(latest_extension_status)
                            next_extension_poll = time.monotonic() + self._extension_poll_interval_s
                        except LiveStatusError as exc:
                            self.error_message.emit(str(exc))
                            extension.close()
                            extension = None
                            extension_client = None
                            extension_endpoint = None
                            latest_extension_status = None
                            self.connection_state.emit("disconnected")
                            self._acknowledge_disconnect("extension")
                            self._clear_failed_request("extension", extension_generation)
                    elif service_name == "legacy" and legacy is not None:
                        try:
                            self.telemetry_received.emit(legacy.poll())
                            next_legacy_poll = time.monotonic() + self._legacy_poll_interval_s
                        except (LegacyTelemetryError, OSError, RuntimeError) as exc:
                            self.legacy_error_message.emit(str(exc))
                            legacy.close()
                            legacy = None
                            legacy_endpoint = None
                            self.legacy_connection_state.emit("disconnected")
                            self._acknowledge_disconnect("legacy")
                            self._clear_failed_request("legacy", legacy_generation)
                    continue

                profile_request = self._take_profile_capture_request()
                if profile_request is not None:
                    with self._lock:
                        request_is_current = (
                            self._extension_endpoint == requested_extension
                            and self._extension_request_generation == profile_request.endpoint_generation
                            and self._extension_connected_generation == profile_request.endpoint_generation
                        )
                    if not request_is_current or extension_client is None or extension is None:
                        self.installation_profile_error.emit(
                            "PLC connection changed before the profile could be read; reconnect and try again."
                        )
                    else:
                        try:
                            profile_snapshot = extension_client.read_installation_profile_snapshot()
                            profile = build_installation_profile(
                                profile_snapshot,
                                machine_id=profile_request.machine_id,
                            )
                            with self._lock:
                                still_current = (
                                    self._extension_request_generation == profile_request.endpoint_generation
                                    and self._extension_connected_generation == profile_request.endpoint_generation
                                )
                            if still_current:
                                self.installation_profile_received.emit(
                                    profile_request.destination, profile
                                )
                            else:
                                self.installation_profile_error.emit(
                                    "PLC endpoint changed during profile capture; the snapshot was discarded."
                                )
                        except Exception as exc:  # noqa: BLE001 - QThread boundary
                            self.installation_profile_error.emit(
                                f"Could not read a coherent PLC calibration profile: {exc}"
                            )
                    continue

                settings_snapshot_request = self._take_settings_snapshot_request()
                if settings_snapshot_request is not None:
                    with self._lock:
                        current = (
                            extension_client is not None
                            and self._extension_connected_generation == settings_snapshot_request.endpoint_generation
                            and self._extension_request_generation == settings_snapshot_request.endpoint_generation
                        )
                    if not current or extension_client is None:
                        self.settings_snapshot_error.emit(
                            "Extension connection changed before settings snapshot read"
                        )
                    else:
                        try:
                            snapshot = extension_client.read_settings_snapshot()
                            with self._lock:
                                still_current = (
                                    self._extension_connected_generation == settings_snapshot_request.endpoint_generation
                                    and self._extension_request_generation == settings_snapshot_request.endpoint_generation
                                )
                            if still_current:
                                self.settings_snapshot_received.emit(snapshot)
                            else:
                                self.settings_snapshot_error.emit(
                                    "Extension connection changed during settings snapshot read"
                                )
                        except Exception as exc:  # noqa: BLE001 - QThread boundary
                            self.settings_snapshot_error.emit(
                                f"Could not read coherent retained settings: {exc}"
                            )
                    continue

                # Settings operations share this worker's socket and never run
                # concurrently with generic writes or reads. The separate
                # queue remains default-deny and accepts no motion/upload op.
                if pending_settings_write is not None:
                    selected, selected_stop = self._claim_settings_dispatch(
                        now=time.monotonic(), endpoint_generation=active_generation
                    )
                    if selected_stop is not None:
                        write_failure = self._execute_scheduled_write(
                            extension_client, latest_extension_status, selected_stop
                        )
                        if write_failure is not None:
                            self.write_error.emit(write_failure)
                            if extension is not None:
                                extension.close()
                            extension = None
                            extension_client = None
                            extension_endpoint = None
                            latest_extension_status = None
                            self.connection_state.emit("disconnected")
                            self._clear_failed_request("extension", extension_generation)
                        continue
                    if selected is not None:
                        write_failure = self._execute_scheduled_settings_write(
                            extension_client, latest_extension_status, selected
                        )
                        if write_failure is not None:
                            self.write_error.emit(write_failure)
                            if extension is not None:
                                extension.close()
                            extension = None
                            extension_client = None
                            extension_endpoint = None
                            latest_extension_status = None
                            self.connection_state.emit("disconnected")
                            self._clear_failed_request("extension", extension_generation)
                        continue

                # Bulk image chunks are intentionally published one protocol
                # request at a time, allowing fresh STOP/control/heartbeat
                # requests and due monitor reads to preempt between chunks.
                if pending_write is not None:
                    selected = self._next_scheduled_write(
                        now=time.monotonic(), endpoint_generation=active_generation, pop=True
                    )
                    if selected is not None:
                        write_failure = self._execute_scheduled_write(
                            extension_client, latest_extension_status, selected
                        )
                        if write_failure is not None:
                            self.write_error.emit(write_failure)
                            if extension is not None:
                                extension.close()
                            extension = None
                            extension_client = None
                            extension_endpoint = None
                            latest_extension_status = None
                            self.connection_state.emit("disconnected")
                            self._clear_failed_request("extension", extension_generation)
                        continue

                deadlines = []
                if extension is not None:
                    deadlines.append(next_extension_poll)
                if legacy is not None:
                    deadlines.append(next_legacy_poll)
                timeout = max(0.0, min(deadlines) - time.monotonic()) if deadlines else None
                self._wake_event.wait(timeout)
        finally:
            pending_profile = self._take_profile_capture_request()
            if pending_profile is not None:
                self.installation_profile_error.emit(
                    "Read-only monitor stopped before profile capture completed."
                )
            if extension is not None:
                extension.close()
                self.connection_state.emit("disconnected")
            with self._lock:
                self._extension_connected_generation = None
                discarded = self._write_scheduler.clear()
                settings_discarded = self._settings_write_scheduler.clear()
                pending_settings_snapshot = self._settings_snapshot_request
                self._settings_snapshot_request = None
            for item in discarded:
                self.request_rejected.emit(item.request, "Worker stopped; request discarded")
            for item in settings_discarded:
                self.settings_request_rejected.emit(item.request, "Worker stopped; request discarded")
            if pending_settings_snapshot is not None:
                self.settings_snapshot_error.emit("Worker stopped before settings snapshot read")
            if legacy is not None:
                legacy.close()
                self.legacy_connection_state.emit("disconnected")
