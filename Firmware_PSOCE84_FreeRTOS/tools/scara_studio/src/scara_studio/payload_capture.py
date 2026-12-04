"""Nonblocking raw recorder for DeepCraft's 68-value SCARA stream.

CSV is intentionally label-free: its header is always ``f0`` through ``f67``.
Session conditions and verified outcomes live in separate JSON sidecars.

File contract:

* ``raw.csv`` contains exactly 68 feature columns in DeepCraft stream order.
* ``session.json`` contains frozen experiment metadata and the source clock
  origin mapping. A trainer reconstructs unwrapped ``source_ms`` by walking
  raw timestamp halves from that origin and applying legal 32-bit wraps.
* ``trials.json`` has a top-level ``trials`` array. Trial ``*_source_ms`` and
  ``trial_source_start_ms``/``trial_source_end_ms`` are unwrapped absolute
  source times. Bounds include the accepted command and matching DONE rows.
  ``command_sequence`` is the accepted firmware U16, scoped by session, boot,
  and unique trial UUID.
* Outcomes are annotations only. ``actual_mass_g`` stays null until an
  operator records verified truth through :meth:`mark_outcome`.
"""

from __future__ import annotations

import copy
import csv
import json
import math
import queue
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

FRAME_WIDTH = 68
U16_MASK = 0xFFFF
U32_MASK = 0xFFFFFFFF
U32_MODULUS = 0x100000000
U32_HALF_RANGE = 0x80000000
MAX_SOURCE_STEP_MS = 25
MAX_TRAINING_AGE_MS = 700

RAW_HEADER = tuple(f"f{index}" for index in range(FRAME_WIDTH))
FEATURE_NAMES = (
    "J1 current A", "J1 drive RPM", "J1 encoder counts",
    "J1 target counts", "J1 position error counts", "J1 command RPM",
    "J1 acceleration setting", "J1 requested command code",
    "J1 coordinator command code", "J1 motion state", "J1 motion fault",
    "J1 command axis selected", "J1 current valid", "J1 position valid",
    "J1 RPM valid", "J1 command valid", "J1 INA age ms",
    "J1 position age ms", "J1 RPM age ms", "J1 status age ms",
    "J2 current A", "J2 drive RPM", "J2 encoder counts",
    "J2 target counts", "J2 position error counts", "J2 command RPM",
    "J2 acceleration setting", "J2 requested command code",
    "J2 coordinator command code", "J2 motion state", "J2 motion fault",
    "J2 command axis selected", "J2 current valid", "J2 position valid",
    "J2 RPM valid", "J2 command valid", "J2 INA age ms",
    "J2 position age ms", "J2 RPM age ms", "J2 status age ms",
    "J3 current A", "J3 drive RPM", "J3 encoder counts",
    "J3 target counts", "J3 position error counts", "J3 command RPM",
    "J3 acceleration setting", "J3 requested command code",
    "J3 coordinator command code", "J3 motion state", "J3 motion fault",
    "J3 command axis selected", "J3 current valid", "J3 position valid",
    "J3 RPM valid", "J3 command valid", "J3 INA age ms",
    "J3 position age ms", "J3 RPM age ms", "J3 status age ms",
    "Source sequence low 16", "Source sequence high 16",
    "Source timestamp ms low 16", "Source timestamp ms high 16",
    "Source boot generation low 16", "Source boot generation high 16",
    "Command sequence", "Accepted command sequence",
)

# Low-level MKS coordinator enums in mks_motion_coordinator.c.
MOTION_COMMAND_MOVE_J = 1
MOTION_COMMAND_STOP = 4
MOTION_STATE_DISPATCHING = 1
MOTION_STATE_EXECUTING = 2
MOTION_STATE_DONE = 3
MOTION_STATE_FAULT = 4
MOTION_STATE_STOPPING = 5


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _finite_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be a finite number")
    return result


def _u16(value: float) -> int | None:
    if not math.isfinite(value) or value < 0 or value > U16_MASK:
        return None
    integer = int(value)
    return integer if value == integer else None


def _u32_from_halves(frame: Sequence[float], low_index: int) -> int | None:
    low = _u16(frame[low_index])
    high = _u16(frame[low_index + 1])
    if low is None or high is None:
        return None
    return (high << 16) | low


def _json_copy(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError("metadata must contain only finite JSON values") from exc


def _validate_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(metadata, Mapping):
        raise TypeError("metadata must be an object")
    copied = _json_copy(dict(metadata))
    for key in ("experiment_session_id", "object_id", "profile_id"):
        value = copied.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"metadata.{key} must be a non-empty string")
        copied[key] = value.strip()
        if key == "experiment_session_id" and len(copied[key]) > 128:
            raise ValueError("metadata.experiment_session_id must be at most 128 characters")

    if "placed_total_mass_g" not in copied:
        raise ValueError("metadata.placed_total_mass_g is required")
    total_mass = _finite_number(copied["placed_total_mass_g"], "placed_total_mass_g")
    if total_mass < 0:
        raise ValueError("placed_total_mass_g must be nonnegative")
    copied["placed_total_mass_g"] = total_mass

    if (
        "tare_mass_g" in copied
        and "container_tare_g" in copied
        and copied["tare_mass_g"] != copied["container_tare_g"]
    ):
        raise ValueError("tare_mass_g conflicts with legacy container_tare_g")
    tare_value = copied.get("tare_mass_g", copied.get("container_tare_g"))
    copied.pop("container_tare_g", None)
    if tare_value is not None:
        tare = _finite_number(tare_value, "tare_mass_g")
        if tare < 0 or tare > total_mass:
            raise ValueError("tare_mass_g must be between zero and placed total mass")
        copied["tare_mass_g"] = tare

    sign = copied.get("z_up_sign")
    if isinstance(sign, bool) or sign not in (-1, 1):
        raise ValueError("metadata.z_up_sign must be -1 or 1")
    copied["z_up_sign"] = int(sign)
    return copied


class PayloadRecorder:
    """Capture raw frames and command-correlated upward Z trial metadata.

    ``submit_frame`` only validates and queues data. File writes run on a
    separate bounded-queue worker; a full queue immediately invalidates the
    session/trial and returns ``False`` to its caller.
    """

    def __init__(
        self,
        output_root: Path,
        metadata: dict[str, Any],
        *,
        queue_capacity: int = 4096,
    ) -> None:
        if isinstance(queue_capacity, bool) or not isinstance(queue_capacity, int):
            raise TypeError("queue_capacity must be a positive integer")
        if queue_capacity < 1:
            raise ValueError("queue_capacity must be a positive integer")
        self.output_root = Path(output_root)
        self._metadata = _validate_metadata(metadata)
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(queue_capacity)
        self._lock = threading.Lock()
        self._state = "idle"
        self._session_path: Path | None = None
        self._session_id: str | None = None
        self._created_utc: str | None = None
        self._end_utc: str | None = None
        self._stop_reason: str | None = None
        self._session_valid = True
        self._error: str | None = None
        self._writer_error: BaseException | None = None
        self._writer_thread: threading.Thread | None = None
        self._writer_ready = threading.Event()
        self._writer_finished = threading.Event()
        self._rows_queued = 0
        self._rows_written = 0
        self._trials: list[dict[str, Any]] = []
        self._trials_by_id: dict[str, dict[str, Any]] = {}
        self._pending_trial_id: str | None = None
        self._active_trial_id: str | None = None
        self._last_trial_id: str | None = None
        self._last_frame: tuple[float, ...] | None = None
        self._last_raw_source_sequence: int | None = None
        self._last_source_sequence_unwrapped: int | None = None
        self._source_sequence_wrap_count = 0
        self._source_sequence_valid = True
        self._last_raw_timestamp_ms: int | None = None
        self._last_source_ms: int | None = None
        self._source_timestamp_wrap_count = 0
        self._source_clock_valid = True
        self._source_timestamp_origin_raw_ms: int | None = None
        self._source_timestamp_origin_unwrapped_ms: int | None = None
        self._source_sequence_origin_raw: int | None = None
        self._source_sequence_origin_unwrapped: int | None = None
        self._device_boot_generation: int | None = None
        self._overflow_pending = False
        self._shutdown_timed_out = False
        self._stop_item: dict[str, Any] | None = None
        self._stop_enqueued = False

    @property
    def metadata(self) -> dict[str, Any]:
        """A copy of the session metadata frozen at construction time."""
        return copy.deepcopy(self._metadata)

    def start(self) -> Path:
        with self._lock:
            if self._state != "idle":
                raise RuntimeError("recorder can only be started once")
            self.output_root.mkdir(parents=True, exist_ok=True)
            self._session_id = str(uuid.uuid4())
            self._created_utc = _utc_now()
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            self._session_path = self.output_root / (
                f"payload_capture_{stamp}_{self._session_id[:8]}"
            )
            self._session_path.mkdir(exist_ok=False)
            self._state = "starting"
            self._writer_thread = threading.Thread(
                target=self._writer_main,
                name=f"payload-capture-{self._session_id[:8]}",
                daemon=True,
            )
            self._writer_thread.start()

        self._writer_ready.wait()
        if self._writer_error is not None:
            raise OSError("payload capture writer failed to start") from self._writer_error

        with self._lock:
            self._state = "recording"
            event = self._event_locked("session_started")
            if not self._queue_event_locked(event):
                self._latch_overflow_locked("writer queue overflow while starting session")
                raise RuntimeError(self._error)
            assert self._session_path is not None
            return self._session_path

    def arm_trial(
        self,
        tag: str = "PICK_Z_LIFT",
        action_id: str | None = None,
    ) -> str:
        if tag not in ("PICK_Z_LIFT", "LOAD_Z_LIFT"):
            raise ValueError("tag must be PICK_Z_LIFT or LOAD_Z_LIFT")
        if action_id is not None and (not isinstance(action_id, str) or not action_id.strip()):
            raise ValueError("action_id must be a non-empty string when provided")
        with self._lock:
            self._require_recording_locked()
            if not self._session_valid or not self._source_clock_valid:
                raise RuntimeError("capture session is invalid and cannot arm another trial")
            if self._last_frame is None or self._last_raw_source_sequence is None:
                raise RuntimeError("a valid live frame is required before arming")
            baseline_identity, _ = self._extract_identity(self._last_frame)
            if baseline_identity is None or self._last_source_ms is None:
                raise RuntimeError("latest live frame has invalid source or command metadata")
            if self._pending_trial_id is not None or self._active_trial_id is not None:
                raise RuntimeError("a payload trial is already armed or in progress")

            trial_id = str(uuid.uuid4())
            command_sequence = baseline_identity["command_sequence"]
            trial = {
                "trial_id": trial_id,
                "capture_session_id": self._session_id,
                "tag": tag,
                "metadata": copy.deepcopy(self._metadata),
                "action_id": action_id.strip() if action_id else None,
                "armed_utc": _utc_now(),
                "armed_source_ms": self._last_source_ms,
                "armed_after_command_sequence": command_sequence,
                "last_considered_command_sequence": command_sequence,
                "device_boot_generation": self._device_boot_generation,
                "accepted_source_ms": None,
                "motion_start_source_ms": None,
                "end_source_ms": None,
                "trial_source_start_ms": None,
                "trial_source_end_ms": None,
                "source_sequence_start": None,
                "source_sequence_end": None,
                "source_sequence_start_unwrapped": None,
                "source_sequence_end_unwrapped": None,
                "command_sequence": None,
                "initial_z_counts": None,
                "target_z_counts": None,
                "z_up_sign": self.metadata["z_up_sign"],
                "state": "armed",
                "outcome": None,
                "actual_mass_g": None,
                "truth_status": "unverified",
                "exclusion_reasons": [],
            }
            event = self._event_locked(
                "trial_armed",
                source_ms=self._last_source_ms,
                trial_id=trial_id,
                tag=tag,
                action_id=trial["action_id"],
                armed_after_command_sequence=command_sequence,
                device_boot_generation=self._device_boot_generation,
            )
            if not self._queue_event_locked(event):
                self._latch_overflow_locked("writer queue overflow while arming trial")
                raise RuntimeError(self._error)
            self._trials.append(trial)
            self._trials_by_id[trial_id] = trial
            self._pending_trial_id = trial_id
            self._last_trial_id = trial_id
            return trial_id

    def submit_frame(self, frame: Sequence[float]) -> bool:
        """Queue one raw 68-float frame without waiting for disk I/O."""
        normalized, frame_errors = self._normalize_frame(frame)
        if normalized is None:
            acquired = self._lock.acquire(blocking=False)
            if acquired:
                try:
                    self._latch_frame_error_locked("frame must contain exactly 68 numbers")
                finally:
                    self._lock.release()
            else:
                self._overflow_pending = True
            return False

        if not self._lock.acquire(blocking=False):
            self._overflow_pending = True
            return False
        try:
            if self._state not in ("recording", "recording_invalid"):
                return False
            if self._overflow_pending:
                self._overflow_pending = False
                self._latch_overflow_locked("writer queue overflow or recorder contention")

            frame_errors.extend(self._frame_schema_errors(normalized))
            identity, identity_error = self._extract_identity(normalized)
            if identity_error is not None:
                frame_errors.append(identity_error)
            source_ms: int | None = None
            sequence_unwrapped: int | None = None
            if identity is not None:
                source_ms, sequence_unwrapped, clock_errors = self._advance_source_clock_locked(
                    identity
                )
                frame_errors.extend(clock_errors)

            generated_events: list[dict[str, Any]] = []
            if identity is not None and source_ms is not None:
                self._correlate_trial_locked(
                    normalized,
                    identity,
                    source_ms,
                    sequence_unwrapped,
                    frame_errors,
                    generated_events,
                )
            elif frame_errors:
                self._invalidate_pending_or_active_locked(
                    frame_errors[0], source_ms, generated_events
                )

            if frame_errors:
                generated_events.append(
                    self._event_locked(
                        "frame_quality_error",
                        source_ms=source_ms,
                        source_sequence=(identity["source_sequence"] if identity else None),
                        reasons=frame_errors,
                    )
                )
                if self._error is None:
                    self._error = frame_errors[0]

            if self._overflow_pending:
                generated_events.insert(
                    0,
                    self._event_locked(
                        "queue_overflow",
                        source_ms=source_ms,
                        detail=self._error,
                    ),
                )
                self._overflow_pending = False

            item = {
                "kind": "frame",
                "frame": normalized,
                "events": generated_events,
            }
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                self._latch_overflow_locked("writer queue overflow; raw frame dropped")
                return False

            self._rows_queued += 1
            self._last_frame = normalized
            return True
        finally:
            self._lock.release()

    def mark_outcome(
        self,
        trial_id: str,
        outcome: str,
        actual_mass_g: float | None,
    ) -> None:
        if outcome not in (
            "picked",
            "no_pick",
            "unknown",
            "slipped",
            "aborted",
            "rejected",
            "data_invalid",
        ):
            raise ValueError("unsupported trial outcome")
        mass: float | None = None
        if actual_mass_g is not None:
            mass = _finite_number(actual_mass_g, "actual_mass_g")
            if mass < 0:
                raise ValueError("actual_mass_g must be nonnegative")
        if outcome == "picked" and (mass is None or mass <= 0):
            raise ValueError("picked requires a verified actual_mass_g greater than zero")
        if outcome == "no_pick" and mass != 0:
            raise ValueError("no_pick requires verified actual_mass_g equal to zero")
        if outcome not in ("picked", "no_pick") and mass is not None:
            raise ValueError("numeric truth is only accepted for picked or no_pick outcomes")

        with self._lock:
            self._require_recording_locked()
            trial = self._trials_by_id.get(trial_id)
            if trial is None:
                raise KeyError(f"unknown trial_id: {trial_id}")
            if trial["state"] not in ("completed", "invalid", "aborted"):
                raise RuntimeError("outcomes can only be recorded after a trial is terminal")
            previous = {
                "outcome": trial["outcome"],
                "actual_mass_g": trial["actual_mass_g"],
                "truth_status": trial["truth_status"],
            }
            if outcome == "picked":
                truth_status = "verified"
            elif outcome == "no_pick":
                truth_status = "no_pick_verified"
            else:
                truth_status = "unknown"
            event = self._event_locked(
                "trial_outcome_recorded",
                source_ms=trial["end_source_ms"],
                trial_id=trial_id,
                outcome=outcome,
                actual_mass_g=mass,
                truth_status=truth_status,
                previous=previous,
            )
            if not self._queue_event_locked(event):
                self._latch_overflow_locked("writer queue overflow; outcome audit was not recorded")
                raise RuntimeError(self._error)
            trial["outcome"] = outcome
            trial["actual_mass_g"] = mass
            trial["truth_status"] = truth_status

    def stop(self, reason: str = "user_stop") -> Path:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be a non-empty string")
        deadline = time.monotonic() + 2.0
        with self._lock:
            if self._state == "stopped":
                assert self._session_path is not None
                return self._session_path
            if self._state == "idle":
                raise RuntimeError("recorder has not been started")
            if self._shutdown_timed_out or self._state == "stopping":
                path = self._session_path
                thread = self._writer_thread
                stop_item = self._stop_item if not self._stop_enqueued else None
            else:
                pending_events: list[dict[str, Any]] = []
                if self._overflow_pending:
                    self._overflow_pending = False
                    self._latch_overflow_locked(
                        "writer queue overflow or recorder contention before stop"
                    )
                    self._overflow_pending = False
                    pending_events.append(
                        self._event_locked(
                            "queue_overflow",
                            source_ms=self._last_source_ms,
                            detail=self._error,
                        )
                    )
                self._state = "stopping"
                self._end_utc = _utc_now()
                self._stop_reason = reason.strip()
                if self._pending_trial_id is not None:
                    trial = self._trials_by_id[self._pending_trial_id]
                    self._finish_trial_locked(
                        trial,
                        "aborted",
                        "session stopped while trial was armed",
                        self._last_source_ms,
                        self._last_source_sequence_unwrapped,
                        outcome="aborted",
                    )
                    self._pending_trial_id = None
                if self._active_trial_id is not None:
                    trial = self._trials_by_id[self._active_trial_id]
                    self._finish_trial_locked(
                        trial,
                        "aborted",
                        "session stopped while motion was in flight",
                        self._last_source_ms,
                        self._last_source_sequence_unwrapped,
                        outcome="aborted",
                    )
                    self._active_trial_id = None
                stop_event = self._event_locked(
                    "session_stopped",
                    source_ms=self._last_source_ms,
                    reason=self._stop_reason,
                )
                path = self._session_path
                thread = self._writer_thread
                stop_item = {
                    "kind": "stop",
                    "events": pending_events + [stop_event],
                    "trials": copy.deepcopy(self._trials),
                    "manifest": self._manifest_locked(),
                }
                self._stop_item = stop_item
            assert path is not None

        if thread is not None and stop_item is not None and thread.is_alive():
            while True:
                if self._writer_error is not None or time.monotonic() >= deadline:
                    break
                try:
                    self._queue.put(
                        stop_item,
                        timeout=min(0.05, max(0.001, deadline - time.monotonic())),
                    )
                    with self._lock:
                        self._stop_enqueued = True
                    break
                except queue.Full:
                    if not thread.is_alive():
                        break
        if thread is not None:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
            if thread.is_alive() and not self._writer_finished.is_set():
                with self._lock:
                    self._shutdown_timed_out = True
                    self._session_valid = False
                    self._state = "error"
                    self._error = self._error or "writer shutdown timed out; manifest may be incomplete"
                    if self._stop_item is not None:
                        self._stop_item["manifest"].update(
                            {
                                "state": "error",
                                "session_valid": False,
                                "error": self._error,
                            }
                        )
                raise TimeoutError("payload capture writer did not close within 2 seconds")

        with self._lock:
            if self._writer_error is not None:
                self._state = "error"
                raise OSError(f"payload capture writer failed: {self._writer_error}") from self._writer_error
            if self._shutdown_timed_out:
                self._state = "error"
                return path
            self._state = "stopped"
            return path

    @property
    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "session_path": str(self._session_path) if self._session_path else None,
                "state": self._state,
                "rows": self._rows_written,
                "trial_count": len(self._trials),
                "last_trial_id": self._last_trial_id,
                "error": self._error,
                "writer_alive": bool(self._writer_thread and self._writer_thread.is_alive()),
            }

    def trial(self, trial_id: str) -> dict[str, Any]:
        with self._lock:
            try:
                return copy.deepcopy(self._trials_by_id[trial_id])
            except KeyError as exc:
                raise KeyError(f"unknown trial_id: {trial_id}") from exc

    @staticmethod
    def _normalize_frame(frame: Sequence[float]) -> tuple[tuple[float, ...] | None, list[str]]:
        try:
            if len(frame) != FRAME_WIDTH:
                return None, ["frame must contain exactly 68 values"]
            values: list[float] = []
            errors: list[str] = []
            for index, value in enumerate(frame):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return None, [f"frame value {index} is not numeric"]
                numeric = float(value)
                values.append(numeric)
                if not math.isfinite(numeric):
                    errors.append(f"frame value {index} is not finite")
            return tuple(values), errors
        except (TypeError, ValueError, OverflowError):
            return None, ["frame must contain exactly 68 numbers"]

    @staticmethod
    def _frame_schema_errors(frame: Sequence[float]) -> list[str]:
        errors: list[str] = []
        for base, axis in ((0, "J1"), (20, "J2"), (40, "J3")):
            for offset, label in (
                (1, "drive RPM"),
                (2, "encoder counts"),
                (3, "target counts"),
                (4, "position error counts"),
            ):
                value = frame[base + offset]
                if (
                    not math.isfinite(value)
                    or value != int(value)
                    or not -(1 << 31) <= value < (1 << 31)
                ):
                    errors.append(f"{axis} {label} is not a signed int32 value")
                elif base == 40 and offset in (2, 3) and abs(value) > (1 << 24):
                    errors.append(f"J3 {label} exceeds exact integer range of F32 telemetry")
            for offset, label in (
                (5, "command RPM"),
                (6, "acceleration"),
                (7, "requested command code"),
                (8, "coordinator command code"),
                (9, "motion state"),
                (10, "motion fault"),
                (16, "INA age"),
                (17, "position age"),
                (18, "RPM age"),
                (19, "status age"),
            ):
                if _u16(frame[base + offset]) is None:
                    errors.append(f"{axis} {label} is not a uint16 value")
            for offset, label in (
                (11, "axis selected"),
                (12, "current valid"),
                (13, "position valid"),
                (14, "RPM valid"),
                (15, "command valid"),
            ):
                if frame[base + offset] not in (0.0, 1.0):
                    errors.append(f"{axis} {label} flag is not binary")
        return errors

    @staticmethod
    def _extract_identity(frame: Sequence[float]) -> tuple[dict[str, int] | None, str | None]:
        source_sequence = _u32_from_halves(frame, 60)
        timestamp_ms = _u32_from_halves(frame, 62)
        boot = _u32_from_halves(frame, 64)
        command_sequence = _u16(frame[66])
        accepted_sequence = _u16(frame[67])
        if None in (source_sequence, timestamp_ms, boot, command_sequence, accepted_sequence):
            return None, "source/command metadata must be integer uint16 parts"
        return {
            "source_sequence": int(source_sequence),
            "timestamp_ms": int(timestamp_ms),
            "boot": int(boot),
            "command_sequence": int(command_sequence),
            "accepted_sequence": int(accepted_sequence),
        }, None

    def _advance_source_clock_locked(
        self, identity: dict[str, int]
    ) -> tuple[int | None, int | None, list[str]]:
        errors: list[str] = []
        raw_sequence = identity["source_sequence"]
        raw_timestamp = identity["timestamp_ms"]
        boot = identity["boot"]
        if self._last_raw_source_sequence is None:
            self._last_raw_source_sequence = raw_sequence
            self._last_source_sequence_unwrapped = raw_sequence
            self._source_sequence_origin_raw = raw_sequence
            self._source_sequence_origin_unwrapped = raw_sequence
            self._last_raw_timestamp_ms = raw_timestamp
            self._last_source_ms = raw_timestamp
            self._source_timestamp_origin_raw_ms = raw_timestamp
            self._source_timestamp_origin_unwrapped_ms = raw_timestamp
            self._device_boot_generation = boot
            return raw_timestamp, raw_sequence, errors

        if boot != self._device_boot_generation:
            errors.append("device boot generation changed")
            self._source_clock_valid = False
            self._session_valid = False
            self._latch_error_locked(errors[0])
            return None, None, errors

        sequence_delta = (raw_sequence - self._last_raw_source_sequence) & U32_MASK
        if sequence_delta != 1:
            errors.append("source sequence gap" if sequence_delta > 1 else "duplicate or reordered source sequence")
        if sequence_delta >= U32_HALF_RANGE:
            errors.append("source sequence reset or wrap is ambiguous")
            self._source_sequence_valid = False
            self._session_valid = False
            self._latch_error_locked(errors[-1])
            self._last_source_sequence_unwrapped = None
        elif self._last_source_sequence_unwrapped is not None:
            self._last_source_sequence_unwrapped += sequence_delta
        if raw_sequence < self._last_raw_source_sequence and sequence_delta < U32_HALF_RANGE:
            self._source_sequence_wrap_count += 1
        self._last_raw_source_sequence = raw_sequence
        sequence_unwrapped = self._last_source_sequence_unwrapped

        timestamp_delta = (raw_timestamp - self._last_raw_timestamp_ms) & U32_MASK
        if timestamp_delta >= U32_HALF_RANGE:
            errors.append("source timestamp reset or wrap is ambiguous")
            self._source_clock_valid = False
            self._session_valid = False
            self._last_raw_timestamp_ms = raw_timestamp
            self._last_source_ms = None
            self._latch_error_locked(errors[-1])
            return None, sequence_unwrapped, errors

        if timestamp_delta > MAX_SOURCE_STEP_MS:
            errors.append("source timestamp gap exceeds 25 ms")
        if raw_timestamp < self._last_raw_timestamp_ms:
            self._source_timestamp_wrap_count += 1
        self._last_raw_timestamp_ms = raw_timestamp
        if self._last_source_ms is None:
            return None, sequence_unwrapped, errors
        source_ms = self._last_source_ms + timestamp_delta
        self._last_source_ms = source_ms
        return source_ms, sequence_unwrapped, errors

    def _correlate_trial_locked(
        self,
        frame: Sequence[float],
        identity: dict[str, int],
        source_ms: int,
        sequence_unwrapped: int | None,
        frame_errors: list[str],
        events: list[dict[str, Any]],
    ) -> None:
        if not self._session_valid:
            self._invalidate_pending_or_active_locked(
                self._error or "capture session invalid", source_ms, events
            )
            return

        if self._active_trial_id is not None:
            trial = self._trials_by_id[self._active_trial_id]
            self._track_active_trial_locked(
                trial,
                frame,
                identity,
                source_ms,
                sequence_unwrapped,
                frame_errors,
                events,
            )
            return

        if self._pending_trial_id is None:
            return
        trial = self._trials_by_id[self._pending_trial_id]
        if identity["boot"] != trial["device_boot_generation"]:
            self._finish_trial_locked(
                trial,
                "aborted",
                "device boot generation changed while trial was armed",
                source_ms,
                sequence_unwrapped,
                outcome="aborted",
            )
            self._pending_trial_id = None
            return

        command_sequence = identity["command_sequence"]
        accepted_sequence = identity["accepted_sequence"]
        if (
            command_sequence != accepted_sequence
            or frame[55] != 1.0
            or command_sequence == trial["last_considered_command_sequence"]
        ):
            return

        # Every newly accepted command consumes this sequence for this arm,
        # even when it is downward, HOME, stale, or otherwise ineligible.
        trial["last_considered_command_sequence"] = command_sequence
        is_z_only = frame[11] == 0.0 and frame[31] == 0.0 and frame[51] == 1.0
        if frame[47] != MOTION_COMMAND_MOVE_J or not is_z_only:
            return
        if frame[49] not in (
            MOTION_STATE_DISPATCHING,
            MOTION_STATE_EXECUTING,
            MOTION_STATE_DONE,
        ):
            return
        if not self._fresh_position(frame) or frame_errors:
            return

        initial_z = frame[42]
        target_z = frame[43]
        direction = (target_z - initial_z) * self.metadata["z_up_sign"]
        if direction <= 0:
            return

        trial.update(
            {
                "accepted_source_ms": source_ms,
                "trial_source_start_ms": source_ms,
                "source_sequence_start": identity["source_sequence"],
                "source_sequence_start_unwrapped": sequence_unwrapped,
                "command_sequence": command_sequence,
                "device_boot_generation": identity["boot"],
                "initial_z_counts": initial_z,
                "target_z_counts": target_z,
                "state": "accepted",
            }
        )
        self._pending_trial_id = None
        self._active_trial_id = trial["trial_id"]
        events.append(
            self._event_locked(
                "trial_accepted",
                source_ms=source_ms,
                source_sequence=identity["source_sequence"],
                trial_id=trial["trial_id"],
                device_boot_generation=identity["boot"],
                command_sequence=command_sequence,
                initial_z_counts=initial_z,
                target_z_counts=target_z,
            )
        )
        self._apply_trial_quality_locked(trial, frame, frame_errors, source_ms, events)

    def _track_active_trial_locked(
        self,
        trial: dict[str, Any],
        frame: Sequence[float],
        identity: dict[str, int],
        source_ms: int,
        sequence_unwrapped: int | None,
        frame_errors: list[str],
        events: list[dict[str, Any]],
    ) -> None:
        if identity["boot"] != trial["device_boot_generation"]:
            self._session_valid = False
            self._source_clock_valid = False
            self._latch_error_locked("device boot generation changed during trial")
            self._finish_trial_locked(
                trial,
                "aborted",
                "device boot generation changed during trial",
                source_ms,
                sequence_unwrapped,
                outcome="aborted",
            )
            self._active_trial_id = None
            return

        if (
            identity["command_sequence"] != trial["command_sequence"]
            or identity["accepted_sequence"] != trial["command_sequence"]
            or frame[55] != 1.0
            or frame[47] != MOTION_COMMAND_MOVE_J
            or frame[11] != 0.0
            or frame[31] != 0.0
            or frame[51] != 1.0
        ):
            self._finish_trial_locked(
                trial,
                "aborted",
                "command identity changed during trial",
                source_ms,
                sequence_unwrapped,
                outcome="aborted",
            )
            self._active_trial_id = None
            return

        self._apply_trial_quality_locked(trial, frame, frame_errors, source_ms, events)
        if frame[50] != 0.0 or frame[49] in (MOTION_STATE_FAULT, MOTION_STATE_STOPPING):
            self._finish_trial_locked(
                trial,
                "aborted",
                "motion fault or stop observed",
                source_ms,
                sequence_unwrapped,
                outcome="aborted",
            )
            self._active_trial_id = None
            return

        if self._fresh_position(frame):
            signed_delta = (frame[42] - trial["initial_z_counts"]) * trial["z_up_sign"]
            if signed_delta > 0 and trial["motion_start_source_ms"] is None:
                trial["motion_start_source_ms"] = source_ms
                trial["state"] = "moving" if not trial["exclusion_reasons"] else "invalid"
                events.append(
                    self._event_locked(
                        "motion_started",
                        source_ms=source_ms,
                        source_sequence=identity["source_sequence"],
                        trial_id=trial["trial_id"],
                        encoder_z_counts=frame[42],
                    )
                )

        if frame[49] == MOTION_STATE_DONE:
            state = "completed" if trial["motion_start_source_ms"] is not None and not trial["exclusion_reasons"] else "invalid"
            reason = None if state == "completed" else "DONE observed without a valid upward measurement interval"
            self._finish_trial_locked(
                trial,
                state,
                reason,
                source_ms,
                sequence_unwrapped,
                outcome="data_invalid" if state == "invalid" else None,
            )
            self._active_trial_id = None

    def _apply_trial_quality_locked(
        self,
        trial: dict[str, Any],
        frame: Sequence[float],
        frame_errors: list[str],
        source_ms: int,
        events: list[dict[str, Any]],
    ) -> None:
        reasons = list(frame_errors)
        reasons.extend(self._primary_quality_errors(frame))
        for reason in dict.fromkeys(reasons):
            if reason not in trial["exclusion_reasons"]:
                trial["exclusion_reasons"].append(reason)
                if trial["state"] != "aborted":
                    trial["state"] = "invalid"
                trial["outcome"] = "data_invalid"
                trial["truth_status"] = "unknown"
                events.append(
                    self._event_locked(
                        "trial_invalidated",
                        source_ms=source_ms,
                        trial_id=trial["trial_id"],
                        reason=reason,
                    )
                )

    def _primary_quality_errors(self, frame: Sequence[float]) -> list[str]:
        errors: list[str] = []
        if frame[52] != 1.0:
            errors.append("J3 INA current is not valid")
        if not self._fresh_age(frame[56]):
            errors.append("J3 INA current age is unavailable or at least 700 ms")
        if frame[53] != 1.0:
            errors.append("J3 encoder position is not valid")
        if not self._fresh_age(frame[57]):
            errors.append("J3 encoder position age is unavailable or at least 700 ms")
        if not self._fresh_age(frame[59]):
            errors.append("J3 motion status age is unavailable or at least 700 ms")
        if frame[50] != 0.0:
            errors.append("motion fault is active")
        return errors

    @staticmethod
    def _fresh_age(value: float) -> bool:
        age = _u16(value)
        return age is not None and age < MAX_TRAINING_AGE_MS

    def _fresh_position(self, frame: Sequence[float]) -> bool:
        return frame[53] == 1.0 and self._fresh_age(frame[57]) and self._fresh_age(frame[59])

    def _finish_trial_locked(
        self,
        trial: dict[str, Any],
        state: str,
        reason: str | None,
        end_source_ms: int | None,
        sequence_unwrapped: int | None,
        *,
        outcome: str | None = None,
    ) -> None:
        trial["state"] = state
        trial["end_source_ms"] = end_source_ms
        trial["trial_source_end_ms"] = end_source_ms
        trial["source_sequence_end"] = self._last_raw_source_sequence
        trial["source_sequence_end_unwrapped"] = sequence_unwrapped
        if reason and reason not in trial["exclusion_reasons"]:
            trial["exclusion_reasons"].append(reason)
        if outcome is not None and trial["outcome"] is None:
            trial["outcome"] = outcome
        if trial["outcome"] in ("aborted", "rejected", "data_invalid"):
            trial["actual_mass_g"] = None
            trial["truth_status"] = "unknown"
        self._active_trial_id = None if self._active_trial_id == trial["trial_id"] else self._active_trial_id
        self._pending_trial_id = None if self._pending_trial_id == trial["trial_id"] else self._pending_trial_id

    def _invalidate_pending_or_active_locked(
        self,
        reason: str,
        source_ms: int | None,
        events: list[dict[str, Any]],
    ) -> None:
        should_abort = (
            "device boot generation changed" in reason
            or "source timestamp reset or wrap is ambiguous" in reason
            or "source sequence reset or wrap is ambiguous" in reason
        )
        if self._pending_trial_id is not None:
            trial = self._trials_by_id[self._pending_trial_id]
            self._finish_trial_locked(
                trial,
                "aborted" if should_abort else "invalid",
                reason,
                source_ms,
                self._last_source_sequence_unwrapped,
                outcome="aborted" if should_abort else "data_invalid",
            )
            self._pending_trial_id = None
        if self._active_trial_id is not None:
            trial = self._trials_by_id[self._active_trial_id]
            if should_abort:
                self._finish_trial_locked(
                    trial,
                    "aborted",
                    reason,
                    source_ms,
                    self._last_source_sequence_unwrapped,
                    outcome="aborted",
                )
                self._active_trial_id = None
                return
            if reason not in trial["exclusion_reasons"]:
                trial["exclusion_reasons"].append(reason)
                trial["state"] = "invalid"
                trial["outcome"] = "data_invalid"
                trial["truth_status"] = "unknown"
                events.append(
                    self._event_locked(
                        "trial_invalidated",
                        source_ms=source_ms,
                        trial_id=trial["trial_id"],
                        reason=reason,
                    )
                )

    def _latch_frame_error_locked(self, reason: str) -> None:
        if self._state not in ("recording", "recording_invalid"):
            return
        self._error = self._error or reason
        self._invalidate_pending_or_active_locked(reason, self._last_source_ms, [])

    def _latch_overflow_locked(self, reason: str) -> None:
        self._session_valid = False
        self._error = self._error or reason
        self._state = "recording_invalid"
        self._overflow_pending = True
        self._invalidate_pending_or_active_locked(reason, self._last_source_ms, [])

    def _latch_error_locked(self, reason: str) -> None:
        if self._error is None:
            self._error = reason

    def _require_recording_locked(self) -> None:
        if self._state not in ("recording", "recording_invalid"):
            raise RuntimeError("recorder is not recording")

    def _event_locked(
        self,
        event_type: str,
        *,
        source_ms: int | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        event = {
            "event_id": str(uuid.uuid4()),
            "host_time_utc": _utc_now(),
            "type": event_type,
            "capture_session_id": self._session_id,
        }
        if source_ms is not None:
            event["source_ms"] = source_ms
        event.update(fields)
        return event

    def _queue_event_locked(self, event: dict[str, Any]) -> bool:
        if self._writer_error is not None or self._state not in ("recording", "starting"):
            return False
        try:
            self._queue.put_nowait({"kind": "event", "event": event})
            return True
        except queue.Full:
            return False

    def _manifest_locked(self) -> dict[str, Any]:
        session_id = self._session_id
        return {
            "schema_version": 1,
            "session_id": session_id,
            "capture_session_id": session_id,
            "created_utc": self._created_utc,
            "ended_utc": self._end_utc,
            "state": "stopped" if self._state == "stopping" else self._state,
            "stop_reason": self._stop_reason,
            "session_valid": self._session_valid,
            "error": self._error,
            "metadata": copy.deepcopy(self.metadata),
            "source_timestamp_origin_raw_ms": self._source_timestamp_origin_raw_ms,
            "source_timestamp_origin_unwrapped_ms": self._source_timestamp_origin_unwrapped_ms,
            "source_timestamp_wrap_count": self._source_timestamp_wrap_count,
            "source_clock_offset_ms": 0,
            "raw_file": "raw.csv",
            "events_file": "events.jsonl",
            "trials_file": "trials.json",
            "rows_queued": self._rows_queued,
            "rows_written": self._rows_written,
            "raw_schema": {
                "name": "SCARA synchronized telemetry v1",
                "stream_schema_version": 1,
                "frame_width": FRAME_WIDTH,
                "header": list(RAW_HEADER),
                "feature_names": list(FEATURE_NAMES),
                "feature_order": "DeepCraft live telemetry feature order; see docs/deepcraft_live_telemetry.md",
            },
            "source_clock": {
                "unit": "ms",
                "clock": "CM33 monotonic timestamp, unwrapped within this capture session",
                "valid": self._source_clock_valid,
                "source_timestamp_origin_raw_ms": self._source_timestamp_origin_raw_ms,
                "source_timestamp_origin_unwrapped_ms": self._source_timestamp_origin_unwrapped_ms,
                "source_clock_offset_ms": 0,
                "source_timestamp_wrap_count": self._source_timestamp_wrap_count,
                "source_sequence_origin_raw": self._source_sequence_origin_raw,
                "source_sequence_origin_unwrapped": self._source_sequence_origin_unwrapped,
                "source_sequence_wrap_count": self._source_sequence_wrap_count,
                "source_sequence_valid": self._source_sequence_valid,
                "device_boot_generation": self._device_boot_generation,
                "max_accepted_step_ms": MAX_SOURCE_STEP_MS,
            },
        }

    def _writer_main(self) -> None:
        assert self._session_path is not None
        assert self._session_id is not None
        raw_path = self._session_path / "raw.csv"
        events_path = self._session_path / "events.jsonl"
        session_path = self._session_path / "session.json"
        final_manifest: dict[str, Any] | None = None
        final_manifest_written = False
        try:
            with raw_path.open("x", newline="", encoding="utf-8") as raw_stream, events_path.open(
                "x", encoding="utf-8", newline="\n"
            ) as events_stream:
                writer = csv.writer(raw_stream)
                writer.writerow(RAW_HEADER)
                raw_stream.flush()
                with self._lock:
                    initial_manifest = self._manifest_locked()
                self._write_json_new(session_path, initial_manifest)
                self._writer_ready.set()

                final_item: dict[str, Any] | None = None
                while True:
                    item = self._queue.get()
                    try:
                        kind = item["kind"]
                        if kind == "frame":
                            self._write_frame(writer, item["frame"])
                            raw_stream.flush()
                            with self._lock:
                                self._rows_written += 1
                            self._write_events(events_stream, item["events"])
                        elif kind == "event":
                            self._write_event(events_stream, item["event"])
                        elif kind == "stop":
                            self._write_events(events_stream, item["events"])
                            raw_stream.flush()
                            events_stream.flush()
                            final_item = item
                            break
                    finally:
                        self._queue.task_done()

            if final_item is not None:
                self._write_json_new(
                    self._session_path / "trials.json",
                    {
                        "schema_version": 1,
                        "session_id": self._session_id,
                        "capture_session_id": self._session_id,
                        "trials": final_item["trials"],
                    },
                )
                with self._lock:
                    final_manifest = copy.deepcopy(final_item["manifest"])
                    if self._rows_queued != self._rows_written:
                        self._session_valid = False
                        self._error = self._error or "raw frame row count mismatch after writer drain"
                    final_manifest["rows_queued"] = self._rows_queued
                    final_manifest["rows_written"] = self._rows_written
                    final_manifest["session_valid"] = (
                        self._session_valid and not self._shutdown_timed_out
                    )
                    final_manifest["error"] = self._error
                    if self._shutdown_timed_out:
                        final_manifest["state"] = "error"
                        final_manifest["error"] = (
                            self._error or "writer shutdown timed out; manifest may be incomplete"
                        )
                self._write_json_replace(session_path, final_manifest)
                final_manifest_written = True
                with self._lock:
                    timed_out = self._shutdown_timed_out
                    timeout_error = self._error or "writer shutdown timed out; manifest may be incomplete"
                if timed_out:
                    final_manifest["state"] = "error"
                    final_manifest["session_valid"] = False
                    final_manifest["error"] = timeout_error
                    self._write_json_replace(session_path, final_manifest)
        except Exception as exc:  # noqa: BLE001 - surface every writer-thread failure
            with self._lock:
                if self._writer_error is None:
                    self._writer_error = exc
                self._state = "error"
                self._error = self._error or f"writer error: {exc}"
        finally:
            self._writer_ready.set()
            while True:
                with self._lock:
                    needs_timeout_manifest = (
                        self._shutdown_timed_out
                        and self._writer_error is None
                        and final_manifest_written
                        and final_manifest is not None
                        and final_manifest.get("state") != "error"
                    )
                    timeout_error = (
                        self._error or "writer shutdown timed out; manifest may be incomplete"
                    )
                    if not needs_timeout_manifest:
                        self._writer_finished.set()
                        break
                assert final_manifest is not None
                final_manifest["state"] = "error"
                final_manifest["session_valid"] = False
                final_manifest["error"] = timeout_error
                try:
                    self._write_json_replace(session_path, final_manifest)
                except Exception as exc:  # noqa: BLE001 - preserve finalization failures
                    with self._lock:
                        if self._writer_error is None:
                            self._writer_error = exc
                        self._state = "error"
                        self._error = self._error or f"writer error: {exc}"

    @staticmethod
    def _write_frame(writer: Any, frame: Sequence[float]) -> None:
        writer.writerow(frame)

    @staticmethod
    def _write_event(stream: TextIO, event: dict[str, Any]) -> None:
        stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
        stream.write("\n")
        stream.flush()

    def _write_events(self, stream: TextIO, events: Sequence[dict[str, Any]]) -> None:
        for event in events:
            self._write_event(stream, event)

    @staticmethod
    def _write_json_new(path: Path, value: dict[str, Any]) -> None:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
            stream.flush()

    @staticmethod
    def _write_json_replace(path: Path, value: dict[str, Any]) -> None:
        temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
                stream.write("\n")
                stream.flush()
            temporary.replace(path)
        finally:
            if temporary.exists():
                temporary.unlink()

