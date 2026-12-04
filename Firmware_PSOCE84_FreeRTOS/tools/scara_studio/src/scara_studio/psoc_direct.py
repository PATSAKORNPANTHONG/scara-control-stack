"""Direct Unit-100 telemetry and explicitly armed control for PSoC.

Telemetry uses FC04 reads, with FC03 retained for unarmed AO mirrors and
legacy register access. Maps v7 and v8 carry verified Home Config masks in the
same full-map FC04 snapshot, avoiding a separate armed FC03 read. When
explicitly armed, the service renews the watchdog through a connection-bound
FC04 keepalive when supported, with the legacy HR48 heartbeat fallback. Motion
supports step jogs, guarded absolute encoder-count MoveJ targets for selected
axes, and single-axis Home + offset.
Multi-axis MoveJ commands use proportional constant speeds for nominal arrival
alignment; the MKS drives still start sequentially and control their own ramps.
Sparse DO groups use masked FC16 when the firmware advertises that capability.
This module has no Cartesian kinematics or synchronized-start guarantee.
"""

from __future__ import annotations

import logging
import math
import struct
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Callable, Iterator, Literal, Sequence

from .direct_motion_calibration import (
    DEFAULT_DIRECT_CALIBRATION,
    DirectMotionCalibration,
)
from .hardware_status import (
    DEFAULT_DAMAGED_DO_CHANNELS,
    PHYSICAL_DO_CHANNEL_COUNT,
    normalize_damaged_do_channels,
)
from .modbus import ModbusTcpClient, ModbusTcpError, ModbusTcpExceptionResponse
from .payload_inference import (
    PAYLOAD_INFERENCE_RESULT_IR,
    PAYLOAD_INFERENCE_RESULT_WORDS,
    PayloadInferenceResult,
    decode_payload_inference_words,
)
from .payload_tag import (
    PAYLOAD_TAG_BASE_HR,
    PAYLOAD_TAG_INFERENCE_FLAG,
    PAYLOAD_TAG_SCHEMA_VERSION,
    PAYLOAD_TAG_WORD_COUNT,
    validate_payload_tag_words,
)

DIRECT_PSoC_PORT = 502
DIRECT_PSoC_UNIT_ID = 100
DIRECT_INPUT_WORDS = 125
DIRECT_ARMED_SAFETY_BASE_IR = 0
DIRECT_ARMED_SAFETY_WORDS = DIRECT_INPUT_WORDS
# Map v8 adds DI acquisition identity without moving any v7 register offsets.
# Existing Direct controls remain compatible with both maps; SFC admission is
# separately restricted to v8 by the DI observation adapter.
DIRECT_MAP_VERSION = 8
DIRECT_SUPPORTED_MAP_VERSIONS = frozenset((7, DIRECT_MAP_VERSION))
DIRECT_HOME_CONFIG_BASE_IR = 121
DIRECT_HOME_CONFIG_WORDS = 4
DISABLED_DO_CHANNELS = frozenset(channel - 1 for channel in DEFAULT_DAMAGED_DO_CHANNELS)
DO_GROUP_MASKED_WRITE_HR = 120
DO_GROUP_MASKED_WRITE_CAPABILITY = 0x0040
DO_RELAY_SYNC_READY = 0x0080  # IR81 bit 7: LAN relay transport synchronized, not contact feedback.
PAYLOAD_INFERENCE_CAPABILITY = 0x0100  # IR81 bit 8.
PAYLOAD_INFERENCE_POLL_INTERVAL_S = 0.250
DO_GROUP_FORBIDDEN_MASK = sum(1 << channel for channel in DISABLED_DO_CHANNELS)
MOTION_BASE_IR = 96
MOTION_BASE_HR = 96
MOTION_INPUT_WORDS = 25
MOTION_COMMAND_WORDS = 16
PLC_WATCHDOG_HEARTBEAT_HR = 48
PLC_WATCHDOG_KEEPALIVE_HR = 95
PLC_WATCHDOG_KEEPALIVE_ARM = 0x4B41
PLC_WATCHDOG_KEEPALIVE_DISARM = 0x4B44
PLC_WATCHDOG_KEEPALIVE_CAPABILITY = 0x0020
# Keep paired with GATEWAY_PLC_TIMEOUT_MS in
# proj_cm33_ns/config/gateway_config.h; the wire protocol does not negotiate it.
PLC_WATCHDOG_TIMEOUT_MS = 500
PRE_POLL_HEARTBEAT_MARGIN_MS = 50
PRE_POLL_HEARTBEAT_RESPONSE_BUDGET_MS = 50
PRE_POLL_HEARTBEAT_RESPONSE_GUARD_MS = 10
# Preserve the established cached-state freshness bound independently of lease length.
PRE_POLL_HEARTBEAT_MAX_SNAPSHOT_AGE_MS = 250
HEARTBEAT_INTERVAL_S = 0.100
FEEDBACK_MAX_AGE_MS = 700
CHANNEL_SAMPLE_MAX_AGE_MS = 500
AO_COMMAND_MAX_AGE_MS = 500
COMMAND_TIMEOUT_MS = 8000
COMMAND_TIMEOUT_S = COMMAND_TIMEOUT_MS / 1000.0
HOME_OFFSET_TIMEOUT_MS = 60_000
HOME_CONFIG_WORDS = 4
HOME_CONFIG_MAX_AGE_MS = 10_000
HOME_CONFIG_DISPATCH_GUARD_MS = 1_000
STOP_TIMEOUT_S = 2.0
MAX_JOG_STEP_COUNTS = (1 << 31) - 1
MAX_UNREFERENCED_JOG_STEP_COUNTS = 1000
MAX_UNREFERENCED_J3_POSITIVE_JOG_STEP_COUNTS = 50_000
MOTION_TARGET_TOLERANCE_COUNTS = 64

_LOGGER = logging.getLogger(__name__)


def max_jog_step_counts(axis: int, command: str, referenced_axis_mask: int) -> int:
    if referenced_axis_mask & (1 << axis):
        return MAX_JOG_STEP_COUNTS
    if axis == 2 and command == "jog_plus":
        return MAX_UNREFERENCED_J3_POSITIVE_JOG_STEP_COUNTS
    return MAX_UNREFERENCED_JOG_STEP_COUNTS


def plan_coordinated_speeds(
    actual: tuple[int, int, int],
    target: tuple[int, int, int],
    axis_mask: int,
    master_rpm: int,
    motor_counts_rev: float,
) -> tuple[tuple[int, int, int], int, tuple[float, float, float]]:
    """Plan per-axis RPMs for similar nominal travel times on a multi-axis move.

    Distances are absolute encoder counts, as in the legacy Direct PSoC GUI.
    Axes within the firmware's completed-target tolerance are treated as
    stationary for planning, while every selected axis keeps a valid RPM in
    the command. The returned moving mask is diagnostic only: callers must
    retain the requested mask for command identity and correlated DONE.
    """
    if type(axis_mask) is not int or not 1 <= axis_mask <= 0x0007:
        raise ValueError("MoveJ axis mask must select one or more axes in 0b001..0b111")
    if type(master_rpm) is not int or not 1 <= master_rpm <= 3000:
        raise ValueError("Motion speed must be 1..3000 RPM")
    if (
        type(motor_counts_rev) not in (int, float)
        or not math.isfinite(motor_counts_rev)
        or motor_counts_rev <= 0
    ):
        raise ValueError("Motor counts/rev must be positive and finite")
    if (
        len(actual) != 3
        or len(target) != 3
        or any(type(count) is not int for count in (*actual, *target))
    ):
        raise ValueError("MoveJ actual and target positions must contain three integer counts")

    distances = tuple(
        abs(target[axis] - actual[axis]) if axis_mask & (1 << axis) else 0
        for axis in range(3)
    )
    moving_mask = sum(
        1 << axis for axis, distance in enumerate(distances)
        if distance > MOTION_TARGET_TOLERANCE_COUNTS
    )
    longest = max(
        (distance for axis, distance in enumerate(distances) if moving_mask & (1 << axis)),
        default=0,
    )
    speeds = [master_rpm] * 3
    estimated_seconds = [0.0] * 3
    if longest:
        for axis, distance in enumerate(distances):
            if moving_mask & (1 << axis):
                speeds[axis] = max(1, min(master_rpm, round(master_rpm * distance / longest)))
                estimated_seconds[axis] = 60.0 * distance / (motor_counts_rev * speeds[axis])
    return (speeds[0], speeds[1], speeds[2]), moving_mask, tuple(estimated_seconds)


def _log_diagnostic_warning(message: str) -> None:
    try:
        _LOGGER.warning(message)
    except Exception:
        # Diagnostics must never interrupt a safety shutdown.
        pass


def _diagnostic_ms(value: float | int | None) -> str:
    """Bound optional timing values used only in safety diagnostics."""
    try:
        if (
            value is None
            or type(value) not in (int, float)
            or not math.isfinite(value)
            or abs(value) > 9_999_999.9
        ):
            return "unavailable"
        return f"{value:.1f} ms"
    except (TypeError, ValueError, OverflowError):
        return "unavailable"


def _observed_modbus_rtt_ms(client: object, snapshot: DirectPsocSnapshot | None,
                            fallback_ms: float) -> float:
    """Return a conservative minimum response window from available samples.

    A recent successful FC03 sample is useful when present. The last exchange
    or FC04 timing remains the fail-closed fallback for services that do not
    retain an FC03 RTT while armed.
    """
    samples = [max(10.0, fallback_ms)]
    if snapshot is not None:
        sample = snapshot.fc03_elapsed_ms
        if type(sample) in (int, float) and math.isfinite(sample) and sample >= 0.0:
            samples.append(float(sample))
    try:
        exchange = getattr(client, "last_exchange", None)
        if exchange is not None and getattr(exchange, "failed", None) is False:
            sample = getattr(exchange, "total_ms", None)
            if type(sample) in (int, float) and math.isfinite(sample) and sample >= 0.0:
                samples.append(float(sample))
    except Exception:
        pass
    return max(samples)

CMD_MOVE_J = 1
CMD_ENABLE = 2
CMD_DISABLE = 3
CMD_STOP = 4
CMD_RESET_FAULT = 7
CMD_READ_HOME_CONFIG = 8
CMD_HOME_OFFSET = 10
CMD_SET_HOME_SPEED = 11
MOTION_IDLE = 0
MOTION_DISPATCHING = 1
MOTION_EXECUTING = 2
MOTION_DONE = 3
MOTION_FAULT = 4
MOTION_STOPPING = 5
MOTION_FAULT_INVALID_COMMAND = 0x0001
MOTION_FAULT_RTU = 0x0002
MOTION_FAULT_TIMEOUT = 0x0004
_MOTION_FAULT_LABELS = (
    (MOTION_FAULT_INVALID_COMMAND, "invalid command"),
    (MOTION_FAULT_RTU, "RTU error"),
    (MOTION_FAULT_TIMEOUT, "timeout"),
)
_MOTION_STATE_LABELS = {
    MOTION_IDLE: "idle",
    MOTION_DISPATCHING: "dispatching",
    MOTION_EXECUTING: "executing",
    MOTION_DONE: "done",
    MOTION_FAULT: "fault",
    MOTION_STOPPING: "stopping",
}
_RTU_DIAGNOSTIC_RESULT_LABELS = (
    "none", "success", "empty response timeout", "invalid frame", "TX timeout"
)
KNOWN_MOTION_STATES = frozenset(
    (MOTION_IDLE, MOTION_DISPATCHING, MOTION_EXECUTING, MOTION_DONE, MOTION_FAULT, MOTION_STOPPING)
)

_QUALITY_VALID = 0x0001
_QUALITY_OVERRANGE = 0x0002
_QUALITY_CALIBRATED = 0x0004
_QUALITY_STALE = 0x0008
_UINT16_MAX = 0xFFFF


class DirectPsocSafetyError(RuntimeError):
    """The current snapshot or service state is not safe for this operation."""


class DirectPsocBusyError(DirectPsocSafetyError):
    """A prior motion command has not reached its correlated terminal state."""


@dataclass(frozen=True)
class DirectPsocMotionIdentity:
    """Identity of the last FC16 motion mailbox write accepted by Modbus."""

    sequence: int
    command_code: int
    axis_mask: int
    session_generation: int | None


@dataclass(frozen=True)
class _HomeConfigCacheEntry:
    masks: tuple[int, int, int, int]
    axis: int
    sequence: int
    session: int
    command_started_s: float


def _u32(words: Sequence[int], offset: int) -> int:
    return ((words[offset] & 0xFFFF) << 16) | (words[offset + 1] & 0xFFFF)


def _i32(words: Sequence[int], offset: int) -> int:
    value = _u32(words, offset)
    return value - 0x1_0000_0000 if value & 0x8000_0000 else value


def _put_u32(words: list[int], offset: int, value: int, *, signed: bool = False) -> None:
    if signed:
        if not -(1 << 31) <= value <= (1 << 31) - 1:
            raise ValueError("Signed 32-bit count target is out of range")
        value &= 0xFFFF_FFFF
    elif not 0 <= value <= 0xFFFF_FFFF:
        raise ValueError("Unsigned 32-bit value is out of range")
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


@dataclass(frozen=True)
class DirectChannelQuality:
    status_word: int
    sample_age_ms: int | None
    available: bool
    max_age_ms: int = CHANNEL_SAMPLE_MAX_AGE_MS

    @property
    def valid(self) -> bool | None:
        return bool(self.status_word & _QUALITY_VALID) if self.available else None

    @property
    def over_range(self) -> bool | None:
        return bool(self.status_word & _QUALITY_OVERRANGE) if self.available else None

    @property
    def calibrated(self) -> bool | None:
        return bool(self.status_word & _QUALITY_CALIBRATED) if self.available else None

    @property
    def stale(self) -> bool | None:
        if not self.available:
            return None
        return bool(self.status_word & _QUALITY_STALE) or (
            self.sample_age_ms is not None
            and self.sample_age_ms >= self.max_age_ms
        )

    @property
    def fresh(self) -> bool:
        return bool(
            self.available
            and self.valid
            and not self.stale
            and self.sample_age_ms is not None
            and self.sample_age_ms < self.max_age_ms
        )


@dataclass(frozen=True)
class DirectPsocSnapshot:
    """Raw Unit-100 images with address-specific local receive times."""

    words: tuple[int, ...]
    ao_commands: tuple[int, int, int, int]
    received_monotonic_s: float
    fc04_elapsed_ms: float | None = None
    fc03_elapsed_ms: float | None = None
    ao_commands_fresh: bool = True
    input_word_received_monotonic_s: tuple[float | None, ...] = ()
    ao_commands_received_monotonic_s: float | None = None
    safety_fc04_elapsed_ms: float | None = None
    safety_received_monotonic_s: float | None = None
    payload_inference: PayloadInferenceResult | None = None
    payload_inference_transport_available: bool = True
    payload_offset_mg: int | None = None
    payload_offset_expected: bool = False

    def __post_init__(self) -> None:
        if len(self.words) != DIRECT_INPUT_WORDS:
            raise ValueError("Direct PSoC snapshot must contain exactly 125 FC04 words")
        if len(self.ao_commands) != 4:
            raise ValueError("Direct PSoC snapshot must contain four AO commands")
        if type(self.ao_commands_fresh) is not bool:
            raise ValueError("Direct PSoC AO command freshness flag must be bool")
        if any(type(word) is not int or not 0 <= word <= 0xFFFF for word in self.words):
            raise ValueError("Direct PSoC input image contains an invalid WORD")
        if any(type(word) is not int or not 0 <= word <= 0xFFFF for word in self.ao_commands):
            raise ValueError("Direct PSoC AO command image contains an invalid WORD")
        word_received_times = tuple(self.input_word_received_monotonic_s)
        if not word_received_times:
            # Keep source compatibility for callers constructing a full-image
            # snapshot directly. Phased monitor snapshots always pass explicit
            # per-word receipt times, including None for unread addresses.
            try:
                default_receive_time = (
                    self.received_monotonic_s
                    if math.isfinite(self.received_monotonic_s) else None
                )
            except (TypeError, ValueError, OverflowError):
                default_receive_time = None
            word_received_times = (default_receive_time,) * DIRECT_INPUT_WORDS
        elif len(word_received_times) != DIRECT_INPUT_WORDS:
            raise ValueError("Direct PSoC snapshot needs one receive time per FC04 word")
        object.__setattr__(self, "input_word_received_monotonic_s", word_received_times)
        for received_s in self.input_word_received_monotonic_s:
            if received_s is not None and (
                type(received_s) not in (int, float) or not math.isfinite(received_s)
            ):
                raise ValueError("Direct PSoC input receive times must be finite or None")
        if self.ao_commands_received_monotonic_s is None and self.ao_commands_fresh:
            try:
                ao_received_time = (
                    self.received_monotonic_s
                    if math.isfinite(self.received_monotonic_s) else None
                )
            except (TypeError, ValueError, OverflowError):
                ao_received_time = None
            object.__setattr__(self, "ao_commands_received_monotonic_s", ao_received_time)
        if self.ao_commands_received_monotonic_s is not None and (
            type(self.ao_commands_received_monotonic_s) not in (int, float)
            or not math.isfinite(self.ao_commands_received_monotonic_s)
        ):
            raise ValueError("Direct PSoC AO command receive time must be finite or None")
        if self.safety_received_monotonic_s is not None and (
            type(self.safety_received_monotonic_s) not in (int, float)
            or not math.isfinite(self.safety_received_monotonic_s)
        ):
            raise ValueError("Direct PSoC safety receive time must be finite or None")

    @property
    def map_version(self) -> int:
        return self.words[80]

    @property
    def map_version_sampled(self) -> bool:
        return self.input_word_received_monotonic_s[80] is not None

    @property
    def map_supported(self) -> bool:
        return (
            self.map_version_sampled
            and self.map_version in DIRECT_SUPPORTED_MAP_VERSIONS
        )

    @property
    def payload_inference_supported(self) -> bool:
        """Whether the current supported map explicitly advertises result IRs."""
        return (
            self.payload_inference_transport_available
            and self.map_supported
            and bool(self.words[81] & PAYLOAD_INFERENCE_CAPABILITY)
        )

    @property
    def digital_inputs(self) -> int:
        return self.words[4]

    @property
    def digital_outputs(self) -> int:
        return self.words[5]

    @property
    def ai_raw(self) -> tuple[int, int, int, int]:
        return self.words[0], self.words[1], self.words[2], self.words[3]

    @property
    def ai_engineering(self) -> tuple[int, int, int, int]:
        return tuple(_u32(self.words, 16 + 2 * channel) for channel in range(4))  # type: ignore[return-value]

    @property
    def ina_current_ma_x1000(self) -> tuple[int, int, int]:
        return tuple(_i32(self.words, 32 + 2 * channel) for channel in range(3))  # type: ignore[return-value]

    @property
    def ina_current_ma(self) -> tuple[float, float, float]:
        return tuple(value / 1000.0 for value in self.ina_current_ma_x1000)  # type: ignore[return-value]

    @property
    def ina_bus_mv(self) -> tuple[int, int, int]:
        return self.words[38], self.words[39], self.words[40]

    @property
    def ina_power_uw(self) -> tuple[int, int, int]:
        return tuple(_u32(self.words, 41 + 2 * channel) for channel in range(3))  # type: ignore[return-value]

    @property
    def ao_applied(self) -> tuple[int, int, int, int]:
        return tuple(_u32(self.words, 48 + 2 * channel) for channel in range(4))  # type: ignore[return-value]

    @property
    def ai_quality(self) -> tuple[DirectChannelQuality, ...]:
        return tuple(self._quality(64 + channel, 83 + channel) for channel in range(4))

    @property
    def ina_quality(self) -> tuple[DirectChannelQuality, ...]:
        return tuple(self._quality(68 + channel, 87 + channel) for channel in range(3))

    @property
    def digital_input_quality(self) -> DirectChannelQuality:
        return self._quality(71, 90, max_age_ms=FEEDBACK_MAX_AGE_MS)

    @property
    def ao_quality(self) -> tuple[DirectChannelQuality, ...]:
        return tuple(self._quality(72 + channel, None) for channel in range(4))

    @property
    def ina_conversion_masks(self) -> tuple[int, int, int]:
        return self.words[76], self.words[77], self.words[78]

    @property
    def io_ready_mask(self) -> int:
        return self.words[79]

    @property
    def gateway_status(self) -> int:
        return self.words[81]

    @property
    def plc_age_ms(self) -> int:
        return self.words[82]

    @property
    def ai_age_ms(self) -> tuple[int, int, int, int]:
        return self.words[83], self.words[84], self.words[85], self.words[86]

    @property
    def ina_age_ms(self) -> tuple[int, int, int]:
        return self.words[87], self.words[88], self.words[89]

    @property
    def di_age_ms(self) -> int:
        return self.words[90]

    @property
    def axis_status_age_ms(self) -> tuple[int, int, int]:
        return self.words[91], self.words[92], self.words[93]

    @property
    def stop_success_mask(self) -> int:
        return self.words[94]

    @property
    def stop_failure_mask(self) -> int:
        return self.words[95]

    @property
    def accepted_sequence(self) -> int:
        return self.words[96]

    @property
    def motion_state(self) -> int:
        return self.words[97]

    @property
    def motion_fault(self) -> int:
        return self.words[98]

    @property
    def online_mask(self) -> int:
        return self.words[99] & 0x0007

    @property
    def actual_counts(self) -> tuple[int, int, int]:
        return _i32(self.words, 100), _i32(self.words, 102), _i32(self.words, 104)

    @property
    def axis_status(self) -> tuple[int, int, int]:
        return self.words[106], self.words[107], self.words[108]

    @property
    def axis_speed_rpm(self) -> tuple[int, int, int]:
        values = tuple(self.words[index] for index in (109, 110, 111))
        return tuple(value - 0x10000 if value & 0x8000 else value for value in values)  # type: ignore[return-value]

    @property
    def motion_command_age_ms(self) -> int:
        return self.words[112]

    @property
    def active_command(self) -> int:
        return self.words[113]

    @property
    def position_feedback_age_ms(self) -> int | None:
        age = self.words[120]
        return None if age == _UINT16_MAX else age

    def received_elapsed_ms(self, now_monotonic_s: float) -> float | None:
        """Return finite, nonnegative host age since receipt, or None if invalid."""
        try:
            if not math.isfinite(now_monotonic_s) or not math.isfinite(self.received_monotonic_s):
                return None
            elapsed_s = now_monotonic_s - self.received_monotonic_s
            if not math.isfinite(elapsed_s) or elapsed_s < 0.0:
                return None
            elapsed_ms = elapsed_s * 1000.0
            return elapsed_ms if math.isfinite(elapsed_ms) else None
        except (TypeError, ValueError, OverflowError):
            return None

    def received_fresh(self, now_monotonic_s: float, *, max_age_ms: int = FEEDBACK_MAX_AGE_MS) -> bool:
        elapsed_ms = self.received_elapsed_ms(now_monotonic_s)
        return elapsed_ms is not None and elapsed_ms < max_age_ms

    def input_word_fresh(
        self,
        offset: int,
        now_monotonic_s: float,
        max_age_ms: int = FEEDBACK_MAX_AGE_MS,
    ) -> bool:
        """Whether one address-indexed FC04 word was recently received."""
        if type(offset) is not int or not 0 <= offset < DIRECT_INPUT_WORDS:
            return False
        if type(max_age_ms) is not int or max_age_ms < 0:
            return False
        elapsed_ms = self._elapsed_since(
            self.input_word_received_monotonic_s[offset], now_monotonic_s
        )
        return elapsed_ms is not None and elapsed_ms < max_age_ms

    def effective_source_age_ms(
        self, age_word_offset: int, now_monotonic_s: float
    ) -> int | None:
        """Age a PSoC source-age word forward from that word's host receipt."""
        if (
            type(age_word_offset) is not int
            or not 0 <= age_word_offset < DIRECT_INPUT_WORDS
        ):
            return None
        source_age_ms = self.words[age_word_offset]
        if source_age_ms == _UINT16_MAX:
            return None
        elapsed_ms = self._elapsed_since(
            self.input_word_received_monotonic_s[age_word_offset],
            now_monotonic_s,
        )
        if elapsed_ms is None:
            return None
        return source_age_ms + int(elapsed_ms)

    def ao_commands_fresh_at(
        self,
        now_monotonic_s: float,
        max_age_ms: int = AO_COMMAND_MAX_AGE_MS,
    ) -> bool:
        """Whether the last FC03 AO command read is within the requested age."""
        if type(max_age_ms) is not int or max_age_ms < 0:
            return False
        elapsed_ms = self._elapsed_since(
            self.ao_commands_received_monotonic_s, now_monotonic_s
        )
        return elapsed_ms is not None and elapsed_ms < max_age_ms

    @staticmethod
    def _elapsed_since(
        received_monotonic_s: float | None, now_monotonic_s: float
    ) -> float | None:
        try:
            if (
                received_monotonic_s is None
                or not math.isfinite(now_monotonic_s)
                or not math.isfinite(received_monotonic_s)
            ):
                return None
            elapsed_s = now_monotonic_s - received_monotonic_s
            if not math.isfinite(elapsed_s) or elapsed_s < 0.0:
                return None
            elapsed_ms = elapsed_s * 1000.0
            return elapsed_ms if math.isfinite(elapsed_ms) else None
        except (TypeError, ValueError, OverflowError):
            return None

    def required_motion_data_fresh(
        self,
        now_monotonic_s: float,
        max_age_ms: int = FEEDBACK_MAX_AGE_MS,
    ) -> bool:
        """Require a recent map-version sample and the complete motion block."""
        return bool(
            self.map_supported
            and self.input_word_fresh(80, now_monotonic_s, max_age_ms)
            and all(
                self.input_word_fresh(offset, now_monotonic_s, max_age_ms)
                for offset in range(MOTION_BASE_IR, MOTION_BASE_IR + MOTION_INPUT_WORDS)
            )
        )

    def axis_status_fresh(self, axis: int, now_monotonic_s: float) -> bool:
        if not 0 <= axis < 3 or not self.map_supported:
            return False
        status_offset = 106 + axis
        age_offset = 91 + axis
        online_offset = 99
        status_age = self.effective_source_age_ms(age_offset, now_monotonic_s)
        return bool(
            self.input_word_fresh(80, now_monotonic_s)
            and self.input_word_fresh(online_offset, now_monotonic_s)
            and self.input_word_fresh(status_offset, now_monotonic_s)
            and status_age is not None
            and status_age < FEEDBACK_MAX_AGE_MS
        )

    def motion_fresh(self, axis: int, now_monotonic_s: float) -> bool:
        if not 0 <= axis < 3 or not self.map_supported:
            return False
        feedback_age = self.effective_source_age_ms(120, now_monotonic_s)
        return bool(
            self.input_word_fresh(80, now_monotonic_s)
            and all(self.input_word_fresh(offset, now_monotonic_s) for offset in range(100, 106))
            and self.input_word_fresh(99, now_monotonic_s)
            and feedback_age is not None
            and feedback_age < FEEDBACK_MAX_AGE_MS
            and self.axis_status_fresh(axis, now_monotonic_s)
            and (self.online_mask & (1 << axis)) != 0
        )

    def _quality(
        self,
        status_offset: int,
        age_offset: int | None,
        *,
        max_age_ms: int = CHANNEL_SAMPLE_MAX_AGE_MS,
    ) -> DirectChannelQuality:
        status = self.words[status_offset]
        age_received_s = (
            self.input_word_received_monotonic_s[age_offset]
            if age_offset is not None else None
        )
        age_evaluation_s = (
            max(self.received_monotonic_s, age_received_s)
            if age_received_s is not None else None
        )
        age = (
            self.effective_source_age_ms(age_offset, age_evaluation_s)
            if age_offset is not None and age_evaluation_s is not None else None
        )
        available = bool(
            self.map_supported
            and self.input_word_received_monotonic_s[status_offset] is not None
        )
        if age_offset is not None:
            available = available and self.input_word_received_monotonic_s[age_offset] is not None
        return DirectChannelQuality(status, age, available, max_age_ms)


class DirectPsocClient(ModbusTcpClient):
    """Unit-100 Modbus client using Studio's bounded TCP framing transport."""

    def __init__(
        self,
        host: str,
        port: int = DIRECT_PSoC_PORT,
        unit_id: int = DIRECT_PSoC_UNIT_ID,
        timeout_s: float = 1.0,
        *,
        connection_factory=None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        kwargs = {"clock": clock}
        if connection_factory is not None:
            kwargs["connection_factory"] = connection_factory
        super().__init__(host, port, unit_id, timeout_s, **kwargs)
        self._connection_generation = 0

    @property
    def connection_generation(self) -> int:
        """Incremented whenever the TCP session opens or closes."""
        return self._connection_generation

    def connect(self) -> None:
        was_connected = self.connected
        super().connect()
        if not was_connected and self.connected:
            self._connection_generation += 1

    def close(self) -> None:
        was_connected = self.connected
        super().close()
        if was_connected:
            self._connection_generation += 1

    def reset_monitor_cache(self) -> None:
        """Keep the service's cache-reset hook; complete snapshots need no cache."""

    def read_holding_registers(self, offset: int, count: int) -> tuple[int, ...]:
        if not 0 <= offset <= 0xFFFF or not 1 <= count <= 125 or offset + count > 0x10000:
            raise ValueError("FC03 range outside Modbus limits")
        with self._lock:
            response = self._exchange_locked(struct.pack(">BHH", 3, offset, count), 3)
            if len(response) != 2 + count * 2 or response[1] != count * 2:
                self.close()
                raise ModbusTcpError("FC03 response byte count mismatch")
            return tuple(struct.unpack(f">{count}H", response[2:]))

    def write_single_coil(self, address: int, enabled: bool) -> None:
        if not 0 <= address < PHYSICAL_DO_CHANNEL_COUNT or type(enabled) is not bool:
            raise ValueError("FC05 requires a physical DO coil offset 0..3 and a bool value")
        value = 0xFF00 if enabled else 0x0000
        with self._lock:
            response = self._exchange_locked(struct.pack(">BHH", 5, address, value), 5)
            if response != struct.pack(">BHH", 5, address, value):
                self.close()
                raise ModbusTcpError("FC05 echo does not match the requested coil")

    def write_single_register(self, address: int, value: int) -> None:
        if not 0 <= address <= 0xFFFF or type(value) is not int or not 0 <= value <= 0xFFFF:
            raise ValueError("FC06 address/value outside WORD range")
        with self._lock:
            response = self._exchange_locked(struct.pack(">BHH", 6, address, value), 6)
            if response != struct.pack(">BHH", 6, address, value):
                self.close()
                raise ModbusTcpError("FC06 echo does not match the requested register")

    def write_multiple_registers(self, offset: int, words: Sequence[int]) -> None:
        self._write_multiple_registers(offset, words)

    def read_snapshot(
        self,
        *,
        include_ao_commands: bool = True,
        cached_ao_commands: tuple[int, int, int, int] | None = None,
        cached_ao_commands_received_monotonic_s: float | None = None,
    ) -> DirectPsocSnapshot:
        """Read one 125-word FC04 image and optionally AO command HR0..3.

        This method contains no heartbeat or write operation. Call it freely in
        a read-only monitor; writes are available only through explicit service
        methods. Armed service polls may reuse the last AO command image to avoid
        spending watchdog time on the secondary FC03 mirror read.
        """
        if not include_ao_commands and cached_ao_commands is None:
            raise ValueError("Skipping FC03 requires a cached AO command image")
        fc04_started_s = self._clock()
        try:
            words = self.read_input_registers(0, DIRECT_INPUT_WORDS)
        except Exception as exc:
            elapsed_ms = max(0.0, (self._clock() - fc04_started_s) * 1000.0)
            raise ModbusTcpError(
                f"FC04 input-image read failed after {elapsed_ms:.1f} ms: {exc}"
            ) from exc
        received_monotonic_s = self._clock()
        fc04_elapsed_ms = max(0.0, (received_monotonic_s - fc04_started_s) * 1000.0)
        if include_ao_commands:
            fc03_started_s = self._clock()
            try:
                ao_commands = self.read_holding_registers(0, 4)
            except Exception as exc:
                elapsed_ms = max(0.0, (self._clock() - fc03_started_s) * 1000.0)
                raise ModbusTcpError(
                    f"FC03 AO-command read failed after {elapsed_ms:.1f} ms: {exc}"
                ) from exc
            ao_commands_received_monotonic_s = self._clock()
            fc03_elapsed_ms = max(0.0, (ao_commands_received_monotonic_s - fc03_started_s) * 1000.0)
            ao_commands_fresh = True
        else:
            ao_commands = cached_ao_commands
            ao_commands_received_monotonic_s = cached_ao_commands_received_monotonic_s
            fc03_elapsed_ms = None
            ao_commands_fresh = False
        snapshot = DirectPsocSnapshot(
            tuple(words),
            tuple(ao_commands),  # type: ignore[arg-type]
            received_monotonic_s,
            fc04_elapsed_ms,
            fc03_elapsed_ms,
            ao_commands_fresh,
            (received_monotonic_s,) * DIRECT_INPUT_WORDS,
            ao_commands_received_monotonic_s,
        )
        return snapshot

    def read_armed_snapshot(
        self, previous_snapshot: DirectPsocSnapshot
    ) -> DirectPsocSnapshot:
        """Refresh the complete input image while retaining the AO command cache.

        Each armed poll reads IR0..IR124 once, so monitor values and their local
        receive times describe the same current FC04 response. The AO command
        mirror remains cached because reading FC03 would spend watchdog budget.
        """
        fc04_started_s = self._clock()
        try:
            input_words = self.read_input_registers(
                DIRECT_ARMED_SAFETY_BASE_IR, DIRECT_ARMED_SAFETY_WORDS
            )
        except Exception as exc:
            elapsed_ms = max(0.0, (self._clock() - fc04_started_s) * 1000.0)
            raise ModbusTcpError(
                f"FC04 armed input-image read failed after {elapsed_ms:.1f} ms: {exc}"
            ) from exc
        received_monotonic_s = self._clock()
        elapsed_ms = max(0.0, (received_monotonic_s - fc04_started_s) * 1000.0)
        if len(input_words) != DIRECT_ARMED_SAFETY_WORDS:
            raise ModbusTcpError(
                "FC04 armed input-image read returned an unexpected word count"
            )

        return replace(
            previous_snapshot,
            words=tuple(input_words),
            received_monotonic_s=received_monotonic_s,
            fc04_elapsed_ms=elapsed_ms,
            fc03_elapsed_ms=None,
            ao_commands_fresh=False,
            input_word_received_monotonic_s=(received_monotonic_s,) * DIRECT_INPUT_WORDS,
            safety_fc04_elapsed_ms=elapsed_ms,
            safety_received_monotonic_s=received_monotonic_s,
        )

    def read_monitor_snapshot(self) -> DirectPsocSnapshot:
        """Read one complete read-only Unit-100 snapshot without writes."""
        with self._lock:
            return self.read_snapshot()


class DirectPsocService:
    """Explicitly armed manual service layered over a direct Unit-100 client."""

    def __init__(
        self,
        client: DirectPsocClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        calibration: DirectMotionCalibration = DEFAULT_DIRECT_CALIBRATION,
    ) -> None:
        self.client = client
        self._damaged_do_channels = DEFAULT_DAMAGED_DO_CHANNELS
        self._clock = clock
        self._sleep = sleeper
        self.snapshot: DirectPsocSnapshot | None = None
        self._payload_inference_visible: PayloadInferenceResult | None = None
        self._payload_inference_last_generation: int | None = None
        self._payload_inference_producer_boot: int | None = None
        self._payload_inference_last_read_s: float | None = None
        self._payload_inference_requested = False
        self._payload_inference_request_identity: tuple[int, int, int] | None = None
        self._armed = False
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._teach_hold_required = False
        self._calibration_generation = 0
        self._active_home_calibration_generation: int | None = None
        self._calibration = DEFAULT_DIRECT_CALIBRATION
        self.calibration = calibration
        self._sequence = 0
        self._sequence_seeded = False
        self._client_session = getattr(client, "connection_generation", None)
        self._home_config_masks: tuple[int, int, int, int] | None = None
        self._home_config_axis: int | None = None
        self._home_config_sequence: int | None = None
        self._home_config_received_s: float | None = None
        self._home_config_session: int | None = None
        self._home_config_read_pending: tuple[int, int, int, float] | None = None
        self._home_config_identity_rejected = False
        self._home_config_by_axis: dict[int, _HomeConfigCacheEntry] = {}
        self._active_started_s: float | None = None
        self._last_heartbeat_s: float | None = None
        self._armed_since_s: float | None = None
        self._active_motion_identity: DirectPsocMotionIdentity | None = None
        self._heartbeat_response_budget_ms = PRE_POLL_HEARTBEAT_RESPONSE_BUDGET_MS
        self._last_heartbeat_rtt_ms: float | None = None
        self._last_armed_safety_read_ms: float | None = None
        self._watchdog_pre_read_elapsed_ms: float | None = None
        self._watchdog_pre_write_elapsed_ms: float | None = None
        self._watchdog_pre_write_budget_ms: float | None = None
        self._watchdog_current_fc04_ms: float | None = None
        self._heartbeat_word = 0
        self._busy = False
        self._command_status = "idle"
        self._active_command: str | None = None
        self._active_sequence: int | None = None
        self._active_axis_mask = 0
        self._active_targets: tuple[int, int, int] | None = None
        self._active_deadline_s = 0.0
        self._timeout_stop_sent = False
        self._timed_out_command = False
        self._home_timeout_diagnostic_key: tuple[str, int | None, float | None] | None = None

    @property
    def enabled(self) -> bool:
        """Whether cyclic HR48 heartbeat writes are explicitly armed."""
        return self._armed

    @property
    def damaged_do_channels(self) -> frozenset[int]:
        """One-based, immutable user-reported damaged DO channel numbers."""
        return self._damaged_do_channels

    def set_damaged_do_channels(self, channels: Iterable[int]) -> None:
        """Set per-instance DO status before arming or dispatching work."""
        if (
            self._armed
            or self._busy
            or getattr(self.client, "pending", False)
            or getattr(self, "_arm_in_progress", False)
            or getattr(self, "_flow", None) is not None
            or bool(getattr(self, "_actions", ()))
        ):
            raise DirectPsocSafetyError(
                "Disarm and finish pending Direct PSoC work before changing damaged DO channels"
            )
        self._damaged_do_channels = normalize_damaged_do_channels(channels)

    @property
    def enabled_mask(self) -> int:
        """Axes whose enable command reached a correlated DONE response."""
        return self._enabled_mask

    @property
    def enable_known_mask(self) -> int:
        """Axes whose enabled/disabled state is known from a matching DONE."""
        return self._enable_known_mask

    @property
    def teach_hold_required(self) -> bool:
        """Whether motion stays blocked until all three drives are held again."""
        return self._teach_hold_required

    def restore_teach_hold_required(self, required: bool) -> None:
        """Restore a panel-owned hold latch without allowing it to be cleared."""
        if type(required) is not bool:
            raise ValueError("teach_hold_required must be bool")
        if required:
            self._teach_hold_required = True

    @property
    def calibration(self) -> DirectMotionCalibration:
        return self._calibration

    @calibration.setter
    def calibration(self, value: DirectMotionCalibration) -> None:
        if not isinstance(value, DirectMotionCalibration):
            raise TypeError("calibration must be a DirectMotionCalibration")
        previous = getattr(self, "_calibration", None)
        if previous is not None and previous is not value and (
            getattr(self, "_armed", False) or getattr(self, "_busy", False)
        ):
            raise DirectPsocSafetyError(
                "Disarm and wait for motion to finish before changing direct motion calibration"
            )
        self._calibration = value
        if previous is not None and previous is not value:
            self._calibration_generation += 1
            self._referenced_axis_mask = 0
            if hasattr(self, "_home_config_by_axis"):
                self._clear_home_config()

    @property
    def referenced_axis_mask(self) -> int:
        """Axes whose HOME OFFSET completed with a matching DONE in this session."""
        return self._referenced_axis_mask

    @property
    def home_config_masks(self) -> tuple[int, int, int, int] | None:
        """Fresh FC03 HR112..115 masks: direction, valid, EndLimit, noLimit."""
        current = self._current_home_config()
        return current[:4] if current else None

    @property
    def home_config_axis(self) -> int | None:
        current = self._current_home_config()
        return current[4] if current else None

    @property
    def home_config_sequence(self) -> int | None:
        current = self._current_home_config()
        return current[5] if current else None

    @property
    def home_config_session(self) -> int | None:
        """Connection generation that produced the fresh HOME CONFIG image."""
        return self._home_config_session if self._current_home_config() else None

    def home_config_for_axis(
        self, axis: int
    ) -> tuple[tuple[int, int, int, int], int, int, int] | None:
        """Return one fresh per-axis config as (masks, axis, sequence, session)."""
        self._validate_axis(axis)
        entry = self._home_config_by_axis.get(axis)
        current_session = getattr(
            self.client, "connection_generation", self._client_session
        )
        if (
            entry is None
            or not self.client.connected
            or entry.session != self._client_session
            or entry.session != current_session
        ):
            return None
        age_ms = (self._clock() - entry.command_started_s) * 1000.0
        if (
            not math.isfinite(age_ms)
            or age_ms < 0.0
            or age_ms >= HOME_CONFIG_MAX_AGE_MS - HOME_CONFIG_DISPATCH_GUARD_MS
        ):
            self._home_config_by_axis.pop(axis, None)
            return None
        return entry.masks, entry.axis, entry.sequence, entry.session

    @property
    def command_status(self) -> str:
        return self._command_status

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def active_motion_identity(self) -> DirectPsocMotionIdentity | None:
        """Last confirmed FC16 mailbox identity for the current TCP session."""
        self._sync_client_session()
        return self._active_motion_identity

    def _current_home_config(self):
        if (
            self._home_config_masks is None
            or self._home_config_axis is None
            or self._home_config_sequence is None
            or self._home_config_received_s is None
            or self._home_config_session != self._client_session
            or self._home_config_session != getattr(
                self.client, "connection_generation", self._client_session
            )
            or not self.client.connected
        ):
            return None
        elapsed_s = self._clock() - self._home_config_received_s
        if not math.isfinite(elapsed_s) or elapsed_s < 0.0 or elapsed_s * 1000.0 >= HOME_CONFIG_MAX_AGE_MS:
            return None
        return (
            *self._home_config_masks,
            self._home_config_axis,
            self._home_config_sequence,
        )

    def _clear_home_config(self) -> None:
        self._clear_latest_home_config()
        self._home_config_read_pending = None
        self._home_config_by_axis.clear()

    def _clear_latest_home_config(self) -> None:
        self._home_config_masks = None
        self._home_config_axis = None
        self._home_config_sequence = None
        self._home_config_received_s = None
        self._home_config_session = None

    def _store_home_config(
        self,
        masks: Sequence[int],
        axis: int,
        sequence: int,
        session: int,
        command_started_s: float,
    ) -> None:
        frozen_masks = tuple(masks)
        self._home_config_masks = frozen_masks
        self._home_config_axis = axis
        self._home_config_sequence = sequence
        # Freshness begins at CMD8 publication, not at the later FC03 mirror.
        self._home_config_received_s = command_started_s
        self._home_config_session = session
        self._home_config_by_axis[axis] = _HomeConfigCacheEntry(
            frozen_masks, axis, sequence, session, command_started_s
        )

    def _sync_client_session(self) -> None:
        current = getattr(self.client, "connection_generation", None)
        if current is None:
            return
        if self._client_session is None:
            self._client_session = current
            if self._referenced_axis_mask or self._busy:
                self._clear_after_transport_failure("disconnected")
            return
        if current != self._client_session:
            self._client_session = current
            self._clear_after_transport_failure("disconnected")

    def _require_arm_snapshot(
        self, now: float, *, require_ao_read_in_snapshot: bool = True
    ) -> DirectPsocSnapshot:
        snapshot = self.snapshot
        self._sync_client_session()
        if not self.client.connected:
            raise DirectPsocSafetyError("Connect and read a fresh PSoC snapshot before arming")
        if snapshot is None or not snapshot.required_motion_data_fresh(now):
            raise DirectPsocSafetyError("Arming requires a fresh supported Unit-100 map snapshot")
        if (
            (require_ao_read_in_snapshot and snapshot.ao_commands_fresh is not True)
            or not snapshot.ao_commands_fresh_at(now)
            or any(value == _UINT16_MAX for value in snapshot.ao_commands)
        ):
            raise DirectPsocSafetyError(
                "Arming requires a fresh, valid FC03 AO command mirror"
            )
        if self._busy:
            raise DirectPsocBusyError("Wait for the current PSoC command before arming")
        if snapshot.motion_state in (MOTION_DISPATCHING, MOTION_EXECUTING, MOTION_STOPPING):
            raise DirectPsocBusyError("PSoC motion is active; monitor it or send STOP before arming")
        if snapshot.motion_fault != 0 or snapshot.motion_state == MOTION_FAULT:
            labels = [
                label for mask, label in _MOTION_FAULT_LABELS
                if snapshot.motion_fault & mask
            ]
            unknown_bits = snapshot.motion_fault & ~sum(
                mask for mask, _label in _MOTION_FAULT_LABELS
            )
            if unknown_bits:
                labels.append(f"unknown bits 0x{unknown_bits:04X}")
            detail = f" ({', '.join(labels)})" if labels else ""
            raise DirectPsocSafetyError(
                "PSoC reports a motion fault "
                f"(state={snapshot.motion_state}, fault=0x{snapshot.motion_fault:04X}{detail}); "
                "use Reset PSoC Fault only after the fault source is understood"
            )
        if snapshot.motion_state not in (MOTION_IDLE, MOTION_DONE):
            raise DirectPsocSafetyError("PSoC motion state is unknown or not safe for arming")
        return snapshot

    def arm(self) -> None:
        self._sync_client_session()
        if self._armed:
            raise DirectPsocSafetyError("PSoC controls are already armed")
        self._watchdog_pre_read_elapsed_ms = None
        self._watchdog_pre_write_elapsed_ms = None
        self._watchdog_pre_write_budget_ms = None
        self._watchdog_current_fc04_ms = None
        self._require_arm_snapshot(self._clock())
        try:
            self._seed_sequence()
        except Exception:
            self._clear_after_transport_failure("disconnected")
            raise

        # Seeding HR96 may block long enough for either the FC04 motion/map
        # snapshot or the last FC03 AO mirror to expire. Read the full FC04
        # image after seeding, then validate it and the cached FC03 timestamp
        # before starting the lease.
        try:
            safety_snapshot = self.client.read_armed_snapshot(self.snapshot)
        except Exception:
            self._clear_after_transport_failure("disconnected")
            raise
        self.snapshot = safety_snapshot
        self._last_armed_safety_read_ms = safety_snapshot.safety_fc04_elapsed_ms
        self._watchdog_current_fc04_ms = safety_snapshot.safety_fc04_elapsed_ms
        arm_started_s = self._clock()
        try:
            self._require_arm_snapshot(
                arm_started_s, require_ao_read_in_snapshot=False
            )
        except Exception:
            # A stale snapshot is not a transport failure: retain it for the
            # UI to report, and preserve command correlation state. Only clear
            # the arming lease and permissive enable cache.
            self._armed = False
            self._last_heartbeat_s = None
            self._armed_since_s = None
            self._enabled_mask = 0
            self._enable_known_mask = 0
            raise
        safety_read_ms = self._last_armed_safety_read_ms
        if (
            safety_read_ms is None
            or not math.isfinite(safety_read_ms)
            or safety_read_ms < 0.0
        ):
            self._armed = False
            self._last_heartbeat_s = None
            self._armed_since_s = None
            self._enabled_mask = 0
            self._enable_known_mask = 0
            self._command_status = "watchdog_budget"
            raise DirectPsocSafetyError(
                "Cannot arm: armed safety FC04 duration is unavailable; "
                "controls disarmed without sending a heartbeat"
            )
        self._last_heartbeat_s = None
        # Start the lease only after sequence seeding has completed. A slow
        # first telemetry poll must not send HR48 after the firmware watchdog
        # window has already elapsed. Start it immediately after the final
        # safety revalidation so the worker's next polling cadence does not
        # consume the initial lease.
        self._armed_since_s = arm_started_s
        self._armed = True
        self._write_watchdog_heartbeat()

    def disarm(self) -> None:
        """Stop active motion once, then stop heartbeating and forget enables."""
        self._sync_client_session()
        if self._busy and self._active_command != "stop" and self.client.connected:
            try:
                self._issue_stop(now=self._clock(), timed_out=False)
            except Exception:
                self._clear_after_transport_failure("uncertain")
                return
        self._armed = False
        self._last_heartbeat_s = None
        self._armed_since_s = None
        self._last_armed_safety_read_ms = None
        self._enabled_mask = 0
        self._enable_known_mask = 0

    def reset_fault(self) -> int:
        """Clear the PSoC motion-fault latch after two fresh, disarmed checks.

        This does not reset an alarm latched inside an MKS drive. The firmware
        remains disarmed after the reset command completes.
        """
        self._sync_client_session()
        self._require_reset_fault_snapshot(self._clock())
        self._clear_home_config()
        self._enable_known_mask = 0
        try:
            self._seed_sequence()
        except Exception:
            self._clear_after_transport_failure("disconnected")
            raise

        # HR96 seeding is a blocking read. Recheck the same map, freshness,
        # fault state, and service gates before publishing the reset command.
        now = self._clock()
        snapshot = self._require_reset_fault_snapshot(now)
        sequence = self._next_sequence(snapshot.accepted_sequence)
        words = [0] * MOTION_COMMAND_WORDS
        words[0] = sequence
        words[1] = CMD_RESET_FAULT
        words[12] = 0x0007
        self._publish_command(words, "reset_fault", 0x0007, now)
        return sequence

    def _require_reset_fault_snapshot(self, now: float) -> DirectPsocSnapshot:
        if not self.client.connected:
            raise DirectPsocSafetyError("Reset fault requires a connected PSoC service")
        if self._armed:
            raise DirectPsocSafetyError("Disarm the direct PSoC service before resetting a fault")
        if self._busy:
            raise DirectPsocBusyError("Wait for the current PSoC command before resetting a fault")
        snapshot = self.snapshot
        if (
            snapshot is None
            or not snapshot.map_supported
            or not snapshot.required_motion_data_fresh(now)
        ):
            raise DirectPsocSafetyError(
                "Reset fault requires a fresh supported Unit-100 map snapshot"
            )
        if snapshot.motion_state != MOTION_FAULT or snapshot.motion_fault == 0:
            raise DirectPsocSafetyError(
                "Reset fault requires state FAULT with nonzero fault bits"
            )
        return snapshot

    def submit(
        self,
        command: Literal[
            "enable", "disable", "jog_plus", "jog_minus", "stop",
            "read_home_config", "home_offset", "set_home_speed",
        ] | str,
        axis: int = 0,
        step_counts: int = 100,
        speed_rpm: int = 10,
        acceleration: int = 10,
        timeout_ms: int | None = None,
        *,
        axis_mask: int | None = None,
    ) -> int:
        self._sync_client_session()
        normalized = command.strip().lower() if isinstance(command, str) else ""
        if normalized not in {
            "enable", "disable", "jog_plus", "jog_minus", "stop",
            "read_home_config", "home_offset", "set_home_speed",
        }:
            raise ValueError(
                "Command must be enable, disable, jog_plus, jog_minus, stop, "
                "read_home_config, home_offset, or set_home_speed"
            )
        if axis_mask is not None:
            if normalized not in {"enable", "disable"}:
                raise ValueError("axis_mask is only supported for enable or disable")
            axis_mask = self._validate_axis_mask(axis_mask)
        if timeout_ms is not None and normalized != "home_offset":
            raise ValueError("timeout_ms is only supported for home_offset")
        if normalized == "stop":
            self._clear_home_config()
            self._referenced_axis_mask = 0
            if not self.client.connected:
                raise DirectPsocSafetyError("Cannot send STOP while the PSoC connection is closed")
            if self.snapshot is None or not self.snapshot.map_supported:
                raise DirectPsocSafetyError(
                    "STOP requires a previously verified supported Unit-100 map snapshot"
                )
            if self._busy and self._active_command == "stop":
                raise DirectPsocBusyError("A STOP command is already awaiting confirmation")
            self._seed_sequence()
            return self._issue_stop(now=self._clock(), timed_out=False)

        if normalized == "read_home_config":
            # Keep other axes' correlated CMD8 images for the multi-axis flow,
            # while the legacy latest-config properties show no pending image.
            self._clear_latest_home_config()
            self._home_config_read_pending = None
        elif normalized not in {"home_offset", "set_home_speed"}:
            self._clear_home_config()
        if self._active_command == "read_home_config" and normalized != "read_home_config":
            self._home_config_identity_rejected = True
        if normalized == "read_home_config":
            self._home_config_identity_rejected = False
        if not self._armed:
            raise DirectPsocSafetyError("Arm the direct PSoC service before sending commands")
        if self._busy:
            raise DirectPsocBusyError("Wait for the correlated command result; only STOP can preempt it")
        self._validate_axis(axis)
        if normalized == "read_home_config":
            self._home_config_by_axis.pop(axis, None)
        now = self._clock()
        snapshot = self._require_fresh_snapshot(now)
        selected_axis_mask = (
            axis_mask if normalized in {"enable", "disable"} and axis_mask is not None
            else 1 << axis
        )
        axis_mask = selected_axis_mask
        self._require_axis_mask_status(
            snapshot, selected_axis_mask, now, require_stopped=normalized == "disable"
        )

        if normalized in {"enable", "disable"}:
            motion_command = CMD_ENABLE if normalized == "enable" else CMD_DISABLE
            words = self._base_command_words(
                sequence=self._next_sequence(snapshot.accepted_sequence),
                command=motion_command,
                axis_mask=selected_axis_mask,
                acceleration=acceleration,
                speed_rpm=speed_rpm,
            )
            axis_mask = selected_axis_mask
        elif normalized == "read_home_config":
            self._require_home_axis_ready(snapshot, axis, now)
            words = self._base_command_words(
                sequence=self._next_sequence(snapshot.accepted_sequence),
                command=CMD_READ_HOME_CONFIG,
                axis_mask=axis_mask,
                acceleration=0,
                speed_rpm=1,
            )
        elif normalized == "home_offset":
            self._require_teach_hold_released("Home")
            self._require_home_axis_ready(snapshot, axis, now)
            config = self._current_home_config()
            if config is None or self._home_config_masks is None:
                self._clear_home_config()
                raise DirectPsocSafetyError(
                    "Home offset requires a matching fresh HOME CONFIG DONE "
                    "for this axis and TCP session"
                )
            direction_mask, valid_mask, _end_limit_mask, no_limit_mask, config_axis, _config_seq = config
            if config_axis != axis:
                raise DirectPsocSafetyError(
                    "Home offset requires a matching fresh HOME CONFIG DONE for this axis"
                )
            if not (valid_mask & axis_mask):
                raise DirectPsocSafetyError(
                    f"MKS {axis + 1} home configuration is not valid"
                )
            if no_limit_mask & axis_mask:
                raise DirectPsocSafetyError(
                    f"MKS {axis + 1} is configured for noLimit homing; "
                    "limit-switch mode is required"
                )
            del direction_mask  # Direction and EndLimit are read-only drive settings.
            if type(step_counts) is not int:
                raise ValueError("Home offset target must be a signed 32-bit absolute count")
            if axis == 2 and not self.calibration.z_min_count <= step_counts <= self.calibration.z_max_count:
                raise DirectPsocSafetyError(
                    f"Z offset count must be inside configured limits "
                    f"{self.calibration.z_min_count}..{self.calibration.z_max_count}"
                )
            command_timeout_ms = (
                HOME_OFFSET_TIMEOUT_MS if timeout_ms is None else timeout_ms
            )
            if (
                type(command_timeout_ms) is not int
                or not 1 <= command_timeout_ms <= 0xFFFF_FFFF
            ):
                raise ValueError("Home offset timeout must be 1..4294967295 ms")
            targets = [0, 0, 0]
            targets[axis] = step_counts
            words = self._base_command_words(
                sequence=self._next_sequence(snapshot.accepted_sequence),
                command=CMD_HOME_OFFSET,
                axis_mask=axis_mask,
                acceleration=acceleration,
                speed_rpm=speed_rpm,
                targets=tuple(targets),
                timeout_ms=command_timeout_ms,
            )
        elif normalized == "set_home_speed":
            self._validate_motion_parameters(speed_rpm, acceleration)
            self._require_home_axis_ready(snapshot, axis, now)
            self._require_axis_mask_status(
                snapshot, selected_axis_mask, now, require_stopped=True
            )
            config = self.home_config_for_axis(axis)
            if config is None:
                raise DirectPsocSafetyError(
                    "Home speed change requires a matching fresh HOME CONFIG DONE "
                    "for this axis and TCP session"
                )
            masks, config_axis, _config_sequence, _config_session = config
            _direction_mask, valid_mask, _end_limit_mask, no_limit_mask = masks
            if config_axis != axis:
                raise DirectPsocSafetyError(
                    "Home speed change requires a matching fresh HOME CONFIG DONE for this axis"
                )
            if not (valid_mask & selected_axis_mask):
                raise DirectPsocSafetyError(
                    f"MKS {axis + 1} home configuration is not valid"
                )
            if no_limit_mask & selected_axis_mask:
                raise DirectPsocSafetyError(
                    f"MKS {axis + 1} is configured for noLimit homing; "
                    "limit-switch mode is required"
                )
            words = self._base_command_words(
                sequence=self._next_sequence(snapshot.accepted_sequence),
                command=CMD_SET_HOME_SPEED,
                axis_mask=selected_axis_mask,
                acceleration=acceleration,
                speed_rpm=speed_rpm,
            )
            words[13:16] = [0, 0, 0]
            words[13 + axis] = speed_rpm
        else:
            self._require_teach_hold_released("Jog")
            if not snapshot.motion_fresh(axis, now):
                raise DirectPsocSafetyError("Jog requires fresh encoder feedback younger than 700 ms")
            if not (self._enabled_mask & axis_mask):
                raise DirectPsocSafetyError("Jog requires an enable command confirmed by matching sequence and DONE")
            max_step_counts = max_jog_step_counts(
                axis, normalized, self._referenced_axis_mask
            )
            if type(step_counts) is not int or not 1 <= step_counts <= max_step_counts:
                raise ValueError(f"Jog step must be 1..{max_step_counts} encoder counts")
            self._validate_motion_parameters(speed_rpm, acceleration)
            targets, axis_mask, delta_j1, delta_j2 = self._jog_targets(
                snapshot, axis, step_counts if normalized == "jog_plus" else -step_counts
            )
            if axis_mask != 1 << axis:
                self._require_move_counts_ready(snapshot, now, axis_mask)
            if self._referenced_axis_mask & (1 << axis):
                self._validate_referenced_jog_target(axis, targets, axis_mask)
            sequence = self._next_sequence(snapshot.accepted_sequence)
            self._log_referenced_j1_jog(
                axis, sequence, snapshot.actual_counts, targets, delta_j1, delta_j2, axis_mask
            )
            words = self._base_command_words(
                sequence=sequence,
                command=CMD_MOVE_J,
                axis_mask=axis_mask,
                acceleration=acceleration,
                speed_rpm=speed_rpm,
                targets=targets,
                timeout_ms=COMMAND_TIMEOUT_MS,
            )

        seq = words[0]
        if normalized == "home_offset":
            self._referenced_axis_mask &= ~axis_mask
            self._active_home_calibration_generation = self._calibration_generation
        if normalized == "disable":
            self._teach_hold_required = True
        self._publish_command(
            words,
            normalized,
            axis_mask,
            now,
            timeout_ms=(command_timeout_ms if normalized == "home_offset" else None),
        )
        return seq

    def move_counts(
        self,
        axis_mask: int,
        targets3: Sequence[int],
        rpm: int,
        accel: int,
        timeout_ms: int,
    ) -> int:
        """Publish one guarded absolute MoveJ target for the selected axes."""
        self._sync_client_session()
        axis_mask, targets = self._validate_move_counts_request(
            axis_mask, targets3, rpm, accel, timeout_ms
        )
        if not self._armed or not self.client.connected:
            raise DirectPsocSafetyError("Arm the connected direct PSoC service before moving")
        if self._busy:
            raise DirectPsocBusyError("Wait for the correlated command result before moving")
        now = self._clock()
        snapshot = self._require_fresh_snapshot(now)
        self._require_move_counts_ready(snapshot, now, axis_mask)
        words = self._base_command_words(
            sequence=self._next_sequence(snapshot.accepted_sequence),
            command=CMD_MOVE_J,
            axis_mask=axis_mask,
            acceleration=accel,
            speed_rpm=rpm,
            targets=targets,
            timeout_ms=timeout_ms,
        )
        self._apply_coordinated_move_speeds(words, snapshot.actual_counts, targets, axis_mask)
        self._publish_command(
            words, "move_counts", axis_mask, now, timeout_ms=timeout_ms
        )
        return words[0]

    def _apply_coordinated_move_speeds(
        self,
        words: list[int],
        actual: tuple[int, int, int],
        targets: tuple[int, int, int],
        axis_mask: int,
    ) -> None:
        """Apply nominal arrival planning without changing command identity."""
        if axis_mask.bit_count() < 2:
            return
        speeds, moving_mask, estimates = plan_coordinated_speeds(
            actual, targets, axis_mask, words[3], self.calibration.motor_counts_rev
        )
        words[13:16] = list(speeds)
        try:
            _LOGGER.info(
                "Direct PSoC multi-axis MoveJ speed plan: seq=%d requested_mask=0x%02X "
                "planning_mask=0x%02X actual=%s target=%s axis_rpm=%s nominal_s=%s "
                "(MKS acceleration and sequential RTU starts affect arrival)",
                words[0], axis_mask, moving_mask, actual, targets, speeds,
                tuple(round(seconds, 3) for seconds in estimates),
            )
        except Exception:
            pass

    def home_offset_all(
        self,
        targets3: Sequence[int],
        rpm: int,
        accel: int,
        timeout_ms: int = HOME_OFFSET_TIMEOUT_MS,
    ) -> int:
        """Publish one guarded CMD10 for all three axes after fresh CMD8 reads."""
        self._sync_client_session()
        words, axis_mask, now, command_timeout_ms = self._prepare_home_offset_all(
            targets3, rpm, accel, timeout_ms
        )
        self._referenced_axis_mask &= ~axis_mask
        self._active_home_calibration_generation = self._calibration_generation
        self._publish_command(
            words, "home_offset_all", axis_mask, now, timeout_ms=command_timeout_ms
        )
        return words[0]

    def _prepare_home_offset_all(
        self,
        targets3: Sequence[int],
        rpm: int,
        accel: int,
        timeout_ms: int,
    ) -> tuple[list[int], int, float, int]:
        self._require_teach_hold_released("Home")
        try:
            targets = tuple(targets3)
        except TypeError as exc:
            raise ValueError("Home + Offset ALL targets must contain three signed encoder counts") from exc
        if len(targets) != 3 or any(
            type(target) is not int or not -(1 << 31) <= target <= (1 << 31) - 1
            for target in targets
        ):
            raise ValueError("Home + Offset ALL targets must be three signed 32-bit encoder counts")
        self._validate_motion_parameters(rpm, accel)
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= 0xFFFF_FFFF:
            raise ValueError("Home + Offset ALL timeout must be 1..4294967295 ms")
        if not self.calibration.z_min_count <= targets[2] <= self.calibration.z_max_count:
            raise DirectPsocSafetyError(
                f"Z offset count must be inside configured limits "
                f"{self.calibration.z_min_count}..{self.calibration.z_max_count}"
            )
        if not self._armed or not self.client.connected:
            raise DirectPsocSafetyError("Arm the connected direct PSoC service before homing")
        if self._busy:
            raise DirectPsocBusyError(
                "Wait for the correlated command result before Home + Offset ALL"
            )

        now = self._clock()
        snapshot = self._require_fresh_snapshot(now)
        configs: list[tuple[int, int, int, int]] = []
        for axis in range(3):
            self._require_home_axis_ready(snapshot, axis, now)
            if not snapshot.axis_status_fresh(axis, now):
                raise DirectPsocSafetyError(f"Axis {axis + 1} online/status data is stale")
            if not snapshot.online_mask & (1 << axis):
                raise DirectPsocSafetyError(f"Axis {axis + 1} is not reported online")
            cached = self.home_config_for_axis(axis)
            if cached is None:
                raise DirectPsocSafetyError(
                    f"Home + Offset ALL requires fresh HOME CONFIG DONE for axis {axis + 1}"
                )
            masks, config_axis, _sequence, config_session = cached
            current_session = getattr(
                self.client, "connection_generation", self._client_session
            )
            if (
                config_axis != axis
                or config_session != self._client_session
                or config_session != current_session
            ):
                raise DirectPsocSafetyError(
                    f"Home + Offset ALL requires fresh HOME CONFIG DONE for axis {axis + 1}"
                )
            axis_bit = 1 << axis
            if not masks[1] & axis_bit:
                raise DirectPsocSafetyError(
                    f"MKS axis {axis + 1} home configuration is not valid"
                )
            if masks[3] & axis_bit:
                raise DirectPsocSafetyError(
                    f"MKS axis {axis + 1} is configured for noLimit homing; "
                    "limit-switch mode is required"
                )
            configs.append(masks)

        del configs  # Access above proves all three cached FC03 images are guarded.
        axis_mask = 0x0007
        words = self._base_command_words(
            sequence=self._next_sequence(snapshot.accepted_sequence),
            command=CMD_HOME_OFFSET,
            axis_mask=axis_mask,
            acceleration=accel,
            speed_rpm=rpm,
            targets=targets,  # type: ignore[arg-type]
            timeout_ms=timeout_ms,
        )
        return words, axis_mask, now, timeout_ms

    def write_do(self, channel: int, value: bool | int) -> None:
        if (type(channel) is not int or not 0 <= channel < PHYSICAL_DO_CHANNEL_COUNT
                or not (type(value) is bool or (type(value) is int and value in (0, 1)))):
            raise ValueError("DO requires a physical channel offset 0..3 and a bool or 0/1 value")
        if channel + 1 in self._damaged_do_channels:
            raise DirectPsocSafetyError(
                f"DO{channel + 1} is disabled because the channel is marked damaged"
            )
        self._require_armed_io()
        self._require_do_relay_sync()
        write_started_s, lease_reference_s = self._begin_watchdog_write("DO write")
        try:
            self.client.write_single_coil(channel, bool(value))
        except Exception:
            self._clear_after_transport_failure("uncertain")
            raise
        self._ensure_watchdog_write_returned_in_time(
            write_started_s, "DO write", lease_reference_s
        )

    def write_do_group(self, channels: Sequence[int], value: bool | int) -> None:
        """Atomically set one sparse group of healthy DOs through masked FC16."""
        channel_tuple, enabled = self._validate_do_group(
            channels, value, damaged_do_channels=self._damaged_do_channels
        )
        now = self._clock()
        self._require_armed_io()
        snapshot = self._require_fresh_snapshot(now)
        self._require_do_relay_sync(snapshot, now)
        if not snapshot.input_word_fresh(81, now):
            raise DirectPsocSafetyError("Masked DO capability must be fresh before a group write")
        if not snapshot.words[81] & DO_GROUP_MASKED_WRITE_CAPABILITY:
            raise DirectPsocSafetyError("PSoC does not advertise the masked DO group capability")
        mask = sum(1 << channel for channel in channel_tuple)
        output = mask if enabled else 0
        write_started_s, lease_reference_s = self._begin_watchdog_write("DO group write")
        try:
            self.client.write_multiple_registers(
                DO_GROUP_MASKED_WRITE_HR, (mask, output)
            )
            self._ensure_watchdog_write_returned_in_time(
                write_started_s, "DO group write", lease_reference_s
            )
        except Exception:
            self._clear_after_transport_failure("uncertain")
            raise

    @staticmethod
    def _validate_do_group(
        channels: Sequence[int],
        value: bool | int,
        *,
        damaged_do_channels: Iterable[int] = DEFAULT_DAMAGED_DO_CHANNELS,
    ) -> tuple[tuple[int, ...], bool]:
        if not (type(value) is bool or (type(value) is int and value in (0, 1))):
            raise ValueError("DO group value must be bool or 0/1")
        try:
            channel_tuple = tuple(channels)
        except TypeError as exc:
            raise ValueError("DO group channels must be a nonempty sequence") from exc
        if not channel_tuple:
            raise ValueError("DO group requires at least one channel")
        if any(
            type(channel) is not int or not 0 <= channel < PHYSICAL_DO_CHANNEL_COUNT
            for channel in channel_tuple
        ):
            raise ValueError("DO group channels must be physical zero-based offsets 0..3")
        if len(set(channel_tuple)) != len(channel_tuple):
            raise ValueError("DO group channels must be unique")
        damaged_set = normalize_damaged_do_channels(damaged_do_channels)
        damaged = tuple(channel for channel in channel_tuple if channel + 1 in damaged_set)
        if damaged:
            numbers = ", ".join(str(channel + 1) for channel in damaged)
            raise DirectPsocSafetyError(f"DO group includes damaged channel(s): DO{numbers}")
        mask = sum(1 << channel for channel in channel_tuple)
        forbidden_mask = sum(
            1 << channel for channel in range(PHYSICAL_DO_CHANNEL_COUNT)
            if channel + 1 in damaged_set
        )
        if not mask or mask & forbidden_mask:
            raise DirectPsocSafetyError("DO group mask includes a damaged channel")
        return channel_tuple, bool(value)

    def write_ao(self, channel: int, value: int) -> None:
        self._require_armed_io()
        if type(channel) is not int or not 0 <= channel < 4:
            raise ValueError("AO channel must be 0..3")
        if type(value) is not int:
            raise ValueError("AO value must be an integer engineering command")
        if channel < 2 and not 0 <= value <= 10_000:
            raise ValueError("AO0/AO1 commands are 0..10000 mV")
        if channel >= 2 and not 4_000 <= value <= 20_000:
            raise ValueError("AO2/AO3 commands are 4000..20000 µA")
        write_started_s, lease_reference_s = self._begin_watchdog_write("AO write")
        try:
            self.client.write_single_register(channel, value)
            self._ensure_watchdog_write_returned_in_time(
                write_started_s, "AO write", lease_reference_s
            )
            if self.snapshot is not None:
                commands = list(self.snapshot.ao_commands)
                commands[channel] = value
                self.snapshot = replace(
                    self.snapshot,
                    ao_commands=tuple(commands),
                    ao_commands_fresh=False,
                )
        except Exception:
            self._clear_after_transport_failure("uncertain")
            raise

    def poll(self) -> DirectPsocSnapshot:
        """Poll telemetry, progressing one command state if present.

        When armed, one FC06 write to HR48 is made no more often than every
        100 ms. A due heartbeat is sent before the blocking telemetry read only
        when the last snapshot is recent and still describes a safe state. When
        disarmed this method is read-only and sends no writes.
        """
        self._sync_client_session()
        if not self.client.connected:
            self._clear_after_transport_failure("disconnected")
            raise DirectPsocSafetyError("PSoC connection is closed; reconnect and arm explicitly")
        poll_started_s = self._clock()
        self._watchdog_pre_read_elapsed_ms = None
        self._watchdog_pre_write_elapsed_ms = None
        self._watchdog_pre_write_budget_ms = None
        self._watchdog_current_fc04_ms = None
        watchdog_reference_s = self._watchdog_reference_s() if self._armed else None
        if (
            watchdog_reference_s is not None
            and not self._watchdog_deadline_window_fits(
                max(0.0, (poll_started_s - watchdog_reference_s) * 1000.0), 0.0
            )
        ):
            timing = self._watchdog_timing_context()
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                "Output watchdog lease expired before heartbeat refresh; "
                "controls disarmed without sending a heartbeat" + timing
            )
        if self._armed and self._heartbeat_due_before_poll(poll_started_s):
            if self._cached_snapshot_allows_heartbeat(poll_started_s):
                self._write_watchdog_heartbeat()
        if self._armed and not self._watchdog_renewal_fits_safety_read(
            record_pre_read=True
        ):
            error = self._watchdog_budget_error("Armed poll refused")
            self._clear_after_transport_failure("uncertain")
            raise error
        try:
            if self._armed:
                if self.snapshot is None:
                    raise DirectPsocSafetyError(
                        "Armed telemetry has no cached full monitor image"
                    )
                snapshot = self.client.read_armed_snapshot(self.snapshot)
                # FC04 refreshes the full image, while AO commands remain cached.
                snapshot = replace(
                    snapshot, fc03_elapsed_ms=None, ao_commands_fresh=False
                )
            else:
                snapshot = self.client.read_monitor_snapshot()
        except Exception:
            # A broken telemetry stream never triggers an automatic STOP or reconnect.
            # The firmware watchdog expires safely after the last accepted write.
            self.client.reset_monitor_cache()
            self._clear_after_transport_failure("disconnected")
            raise
        if self._armed:
            self._watchdog_current_fc04_ms = snapshot.safety_fc04_elapsed_ms
        poll_finished_s = self._clock()
        watchdog_reference_s = (
            self._last_heartbeat_s
            if self._last_heartbeat_s is not None
            else self._armed_since_s
        )
        if (
            self._armed
            and watchdog_reference_s is not None
            and poll_finished_s - watchdog_reference_s
            >= PLC_WATCHDOG_TIMEOUT_MS / 1000.0
        ):
            read_total_ms = max(0.0, (poll_finished_s - poll_started_s) * 1000.0)
            watchdog_elapsed_ms = max(
                0.0, (poll_finished_s - watchdog_reference_s) * 1000.0
            )
            fc04_timing = (
                f"{snapshot.safety_fc04_elapsed_ms:.1f} ms"
                if snapshot.safety_fc04_elapsed_ms is not None
                else f"{snapshot.fc04_elapsed_ms:.1f} ms"
                if snapshot.fc04_elapsed_ms is not None else "unavailable"
            )
            fc03_timing = (
                f"{snapshot.fc03_elapsed_ms:.1f} ms"
                if snapshot.fc03_elapsed_ms is not None
                else "not polled (AO command cached)"
                if not snapshot.ao_commands_fresh
                else "unavailable"
            )
            timing = self._watchdog_timing_context()
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                "Output watchdog lease expired before heartbeat refresh; "
                f"elapsed since last heartbeat/arm {watchdog_elapsed_ms:.1f} ms, "
                "controls disarmed without sending a heartbeat "
                f"(FC04 {fc04_timing}, FC03 {fc03_timing}, "
                f"poll total {read_total_ms:.1f} ms)" + timing
            )
        self.snapshot = snapshot
        if snapshot.map_version_sampled and not snapshot.map_supported:
            # HR48 is not safe to address on an incompatible register map.
            self._armed = False
            self._last_heartbeat_s = None
            self._armed_since_s = None
            self._enabled_mask = 0
            self._enable_known_mask = 0
            self._referenced_axis_mask = 0
            self._clear_home_config()
            self._busy = False
            self._active_command = None
            self._active_sequence = None
            self._command_status = "map_mismatch"
            return snapshot
        if snapshot.motion_fault != 0 or snapshot.motion_state == MOTION_FAULT:
            if self._busy and self._active_command == "reset_fault":
                self._advance_command(snapshot, self._clock())
            else:
                self._fail_closed_motion_state("fault")
            return snapshot
        if not snapshot.map_version_sampled:
            if self._command_status in ("idle", "map_pending", "map_stale"):
                self._command_status = "map_pending"
            return snapshot
        now = self._clock()
        if not snapshot.required_motion_data_fresh(now):
            if self._armed or self._busy:
                self._fail_closed_motion_state("stale_status")
            elif self._command_status in ("idle", "map_pending", "map_stale"):
                self._command_status = "map_stale"
            return snapshot
        if self._command_status in ("map_pending", "map_stale"):
            self._command_status = "idle"
        if (
            (self._armed and not self._busy
             and snapshot.motion_state not in (MOTION_IDLE, MOTION_DONE))
            or ((self._armed or self._busy)
                and snapshot.motion_state not in KNOWN_MOTION_STATES)
        ):
            self._fail_closed_motion_state("motion_state_unknown")
            return snapshot
        if self._armed:
            self._last_armed_safety_read_ms = snapshot.safety_fc04_elapsed_ms
        if self._armed and (
            self._last_heartbeat_s is None
            or now - self._last_heartbeat_s >= HEARTBEAT_INTERVAL_S
        ):
            self._write_watchdog_heartbeat()
        elif self._armed:
            self._wait_for_heartbeat_interval()
            if (
                self._armed
                and self._last_heartbeat_s is not None
                and self._clock() - self._last_heartbeat_s >= HEARTBEAT_INTERVAL_S
            ):
                self._write_watchdog_heartbeat()
        if self._home_config_read_pending is not None:
            self._read_pending_home_config(snapshot, self._clock())
            return snapshot
        self._advance_command(snapshot, self._clock())
        return snapshot

    def _heartbeat_due_before_poll(self, now: float) -> bool:
        """Refresh before FC04 if its expected cost plus FC06 budget risks lease."""
        reference_s = (
            self._last_heartbeat_s
            if self._last_heartbeat_s is not None
            else self._armed_since_s
        )
        if reference_s is None:
            return False
        elapsed_ms = (now - reference_s) * 1000.0
        snapshot = self.snapshot
        last_fc04_ms = self._last_armed_safety_read_ms
        return (
            HEARTBEAT_INTERVAL_S * 1000.0 <= elapsed_ms
            < PLC_WATCHDOG_TIMEOUT_MS - PRE_POLL_HEARTBEAT_MARGIN_MS
            and last_fc04_ms is not None
            and elapsed_ms + last_fc04_ms + self._heartbeat_response_budget_ms
            >= PLC_WATCHDOG_TIMEOUT_MS - PRE_POLL_HEARTBEAT_MARGIN_MS
        )

    def _cached_snapshot_allows_heartbeat(self, now: float) -> bool:
        """Use a recent, already-validated state to renew before FC04 blocks."""
        snapshot = self.snapshot
        if (
            snapshot is None
            or not snapshot.map_supported
            or not snapshot.required_motion_data_fresh(
                now, max_age_ms=PRE_POLL_HEARTBEAT_MAX_SNAPSHOT_AGE_MS
            )
            or snapshot.motion_fault != 0
            or snapshot.motion_state == MOTION_FAULT
            or snapshot.motion_state not in KNOWN_MOTION_STATES
        ):
            return False
        return self._busy or snapshot.motion_state in (MOTION_IDLE, MOTION_DONE)

    def _write_watchdog_heartbeat(self) -> None:
        write_started_s, lease_reference_s = self._begin_watchdog_write(
            "HR48 heartbeat",
            minimum_response_window_ms=self._heartbeat_response_budget_ms,
        )
        try:
            self._heartbeat_word = (self._heartbeat_word + 1) & 0xFFFF
            self.client.write_single_register(
                PLC_WATCHDOG_HEARTBEAT_HR, self._heartbeat_word
            )
        except Exception:
            self._clear_after_transport_failure("uncertain")
            raise
        response_elapsed_ms = self._ensure_watchdog_write_returned_in_time(
            write_started_s, "HR48 heartbeat", lease_reference_s
        )
        if response_elapsed_ms is not None:
            self._heartbeat_response_budget_ms = max(
                self._heartbeat_response_budget_ms,
                response_elapsed_ms + PRE_POLL_HEARTBEAT_RESPONSE_GUARD_MS,
            )
        if not self._watchdog_renewal_fits_safety_read():
            error = self._watchdog_budget_error(
                "HR48 accepted", current_heartbeat_rtt_ms=response_elapsed_ms
            )
            self._clear_after_transport_failure("uncertain")
            raise error
        if response_elapsed_ms is not None:
            self._last_heartbeat_rtt_ms = response_elapsed_ms

    def _publish_command(
        self,
        words: list[int],
        command: str,
        axis_mask: int,
        now: float,
        *,
        timeout_ms: int | None = None,
    ) -> None:
        write_started_s, lease_reference_s = self._begin_watchdog_write(
            "Motion command write"
        )
        try:
            self.client.write_multiple_registers(MOTION_BASE_HR, words)
        except Exception as exc:
            # FC16's response may be lost after PSoC accepted the mailbox. Never replay.
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                "PSoC command write outcome is uncertain; command was not replayed, reconnect and arm again"
            ) from exc
        self._ensure_watchdog_write_returned_in_time(
            write_started_s, "Motion command write", lease_reference_s
        )
        self._record_motion_identity(words, axis_mask)
        self._active_command = command
        self._active_sequence = words[0]
        self._active_axis_mask = axis_mask
        self._active_targets = (
            tuple(_i32(words, 4 + 2 * axis) for axis in range(3))
            if int(words[1]) == CMD_HOME_OFFSET else None
        )
        self._home_timeout_diagnostic_key = None
        self._active_started_s = now
        if command == "stop":
            deadline_s = STOP_TIMEOUT_S
        elif timeout_ms is not None:
            deadline_s = timeout_ms / 1000.0
        else:
            deadline_s = COMMAND_TIMEOUT_S
        self._active_deadline_s = now + deadline_s
        self._timeout_stop_sent = False
        self._timed_out_command = False
        if command in ("enable", "disable", "home_offset", "home_offset_all"):
            self._enable_known_mask &= ~axis_mask
        self._busy = True
        self._command_status = "awaiting_acceptance"

    def _issue_stop(self, *, now: float, timed_out: bool) -> int:
        if timed_out:
            self._log_home_command_timeout(now)
        self._referenced_axis_mask = 0
        self._active_home_calibration_generation = None
        if not self._sequence_seeded:
            self._seed_sequence()
        accepted_sequence = (
            self.snapshot.accepted_sequence if self.snapshot is not None else self._sequence
        )
        seq = self._next_sequence(accepted_sequence)
        words = self._base_command_words(
            sequence=seq,
            command=CMD_STOP,
            axis_mask=0x0007,
            acceleration=0,
            speed_rpm=1,
        )
        write_started_s, lease_reference_s = self._begin_watchdog_write("STOP write")
        try:
            self.client.write_multiple_registers(MOTION_BASE_HR, words)
        except Exception as exc:
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                "STOP write outcome is uncertain; no automatic retry was sent"
            ) from exc
        if self._armed:
            self._ensure_watchdog_write_returned_in_time(
                write_started_s, "STOP write", lease_reference_s
            )
        self._record_motion_identity(words, 0x0007)
        self._armed = False if timed_out or not self._armed else self._armed
        self._last_heartbeat_s = None if not self._armed else write_started_s
        self._armed_since_s = None if not self._armed else self._armed_since_s
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._active_home_calibration_generation = None
        self._clear_home_config()
        self._active_command = "stop"
        self._active_sequence = seq
        self._active_axis_mask = 0x0007
        self._active_targets = None
        self._active_started_s = now
        self._active_deadline_s = now + STOP_TIMEOUT_S
        self._timeout_stop_sent = True
        self._timed_out_command = timed_out
        self._busy = True
        self._command_status = "timeout_stopping" if timed_out else "awaiting_acceptance"
        return seq

    def _advance_command(self, snapshot: DirectPsocSnapshot, now: float) -> None:
        if not self._busy or self._active_sequence is None or self._active_command is None:
            return
        if not snapshot.required_motion_data_fresh(now):
            self._clear_after_transport_failure("stale_status")
            return
        # Home commands treat a terminal image at or after the deadline as
        # late. Let a correlated fault take precedence over timeout handling.
        home_command = self._active_command in (
            "read_home_config", "home_offset", "home_offset_all", "set_home_speed"
        )
        correlated_fault = bool(
            snapshot.accepted_sequence == self._active_sequence
            and (
                snapshot.motion_state == MOTION_FAULT
                or snapshot.motion_fault != 0
            )
        )
        if home_command and now >= self._active_deadline_s and not correlated_fault:
            self._log_home_command_timeout(now)
            timed_out_command = self._active_command
            self._referenced_axis_mask = 0
            self._active_home_calibration_generation = None
            if timed_out_command != "stop" and not self._timeout_stop_sent and self.client.connected:
                self._issue_stop(now=now, timed_out=True)
                return
            self._command_status = "timeout"
            self._busy = False
            self._enabled_mask = 0
            self._enable_known_mask = 0
            self._referenced_axis_mask = 0
            self._clear_home_config()
            self._armed = False
            self._last_heartbeat_s = None
            self._armed_since_s = None
            self._active_command = None
            self._active_sequence = None
            self._active_axis_mask = 0
            self._active_started_s = None
            return
        if snapshot.accepted_sequence == self._active_sequence:
            if self._active_command == "reset_fault":
                if snapshot.motion_state == MOTION_IDLE and snapshot.motion_fault == 0:
                    self._enabled_mask = 0
                    self._enable_known_mask = 0
                    self._referenced_axis_mask = 0
                    self._command_status = "done"
                    self._busy = False
                    self._active_command = None
                    self._active_sequence = None
                    self._active_axis_mask = 0
                    self._active_started_s = None
                    return
                if snapshot.motion_state == MOTION_FAULT or snapshot.motion_fault != 0:
                    self._enabled_mask = 0
                    self._enable_known_mask = 0
                    self._referenced_axis_mask = 0
                    self._clear_home_config()
                    self._command_status = "fault"
                    self._busy = False
                    self._active_command = None
                    self._active_sequence = None
                    self._active_axis_mask = 0
                    return
                self._command_status = "executing" if snapshot.motion_state in (
                    MOTION_DISPATCHING, MOTION_EXECUTING, MOTION_STOPPING
                ) else "awaiting_acceptance"
            else:
                if snapshot.motion_state == MOTION_FAULT or snapshot.motion_fault != 0:
                    self._command_status = "fault"
                    self._busy = False
                    self._enabled_mask = 0
                    self._enable_known_mask = 0
                    self._referenced_axis_mask = 0
                    self._clear_home_config()
                    self._armed = False
                    self._last_heartbeat_s = None
                    self._armed_since_s = None
                    self._active_command = None
                    self._active_sequence = None
                    self._active_started_s = None
                    return
                if snapshot.motion_state == MOTION_DONE:
                    completed = self._active_command
                    expected_command = {
                        "enable": CMD_ENABLE,
                        "disable": CMD_DISABLE,
                        "jog_plus": CMD_MOVE_J,
                        "jog_minus": CMD_MOVE_J,
                        "move_counts": CMD_MOVE_J,
                        "read_home_config": CMD_READ_HOME_CONFIG,
                        "home_offset": CMD_HOME_OFFSET,
                        "home_offset_all": CMD_HOME_OFFSET,
                        "set_home_speed": CMD_SET_HOME_SPEED,
                        "stop": CMD_STOP,
                    }.get(completed)
                    if expected_command is not None and snapshot.active_command != expected_command:
                        if completed == "read_home_config":
                            self._home_config_identity_rejected = True
                            self._clear_home_config()
                        self._command_status = "awaiting_acceptance"
                    elif completed == "read_home_config" and self._home_config_identity_rejected:
                        self._command_status = "awaiting_acceptance"
                    elif completed == "read_home_config":
                        session = self._client_session
                        if session is None:
                            session = getattr(self.client, "connection_generation", 0)
                        self._home_config_read_pending = (
                            int(session),
                            self._active_axis_mask.bit_length() - 1,
                            self._active_sequence,
                            self._active_started_s if self._active_started_s is not None else now,
                        )
                        self._command_status = "reading_home_config"
                        return
                    else:
                        if completed == "enable":
                            self._enabled_mask |= self._active_axis_mask
                            self._enable_known_mask |= self._active_axis_mask
                            if self._active_axis_mask == 0x0007:
                                self._teach_hold_required = False
                        elif completed == "disable":
                            self._enabled_mask &= ~self._active_axis_mask
                            self._enable_known_mask |= self._active_axis_mask
                        elif completed in ("home_offset", "home_offset_all"):
                            self._enabled_mask |= self._active_axis_mask
                            self._enable_known_mask |= self._active_axis_mask
                            if self._home_done_matches_active_identity(snapshot):
                                self._referenced_axis_mask |= self._active_axis_mask
                                try:
                                    _LOGGER.info(
                                        "PSoC matching HOME OFFSET DONE: seq=%d axis_mask=0x%02X "
                                        "session=%s reference_mask=0x%02X",
                                        self._active_sequence,
                                        self._active_axis_mask,
                                        self._client_session,
                                        self._referenced_axis_mask,
                                    )
                                except Exception:
                                    pass
                        self._command_status = "timeout" if self._timed_out_command else "done"
                        self._busy = False
                        self._active_command = None
                        self._active_sequence = None
                        self._active_axis_mask = 0
                        self._active_started_s = None
                        self._active_home_calibration_generation = None
                        return
                self._command_status = "executing" if snapshot.motion_state in (
                    MOTION_DISPATCHING, MOTION_EXECUTING, MOTION_STOPPING
                ) else "awaiting_acceptance"
        if now >= self._active_deadline_s:
            timed_out_command = self._active_command
            self._referenced_axis_mask = 0
            self._active_home_calibration_generation = None
            if timed_out_command != "stop" and not self._timeout_stop_sent and self.client.connected:
                self._issue_stop(now=now, timed_out=True)
                return
            self._command_status = "timeout"
            self._busy = False
            self._enabled_mask = 0
            self._enable_known_mask = 0
            self._clear_home_config()
            self._armed = False
            self._last_heartbeat_s = None
            self._armed_since_s = None
            self._active_command = None
            self._active_sequence = None
            self._active_axis_mask = 0
            self._active_started_s = None
            self._referenced_axis_mask = 0
            self._active_home_calibration_generation = None

    def _seed_sequence(self) -> None:
        """Use the current mailbox token, which can be ahead of accepted IR96."""
        words = self.client.read_holding_registers(MOTION_BASE_HR, 1)
        if (len(words) != 1 or type(words[0]) is not int
                or not 0 <= words[0] <= 0xFFFF):
            raise DirectPsocSafetyError("Unable to seed command sequence from Unit-100 HR96")
        self._sequence = words[0]
        self._sequence_seeded = True

    def _read_pending_home_config(
        self, snapshot: DirectPsocSnapshot, now: float
    ) -> None:
        """Cache Home Config from the correlated full-map FC04 image."""
        pending = self._home_config_read_pending
        if pending is None:
            return
        session, axis, sequence, command_started_s = pending
        current_session = getattr(
            self.client, "connection_generation", self._client_session
        )
        if (
            not self._armed
            or not self.client.connected
            or session != self._client_session
            or session != current_session
            or not self._busy
            or self._active_command != "read_home_config"
            or self._active_sequence != sequence
            or self._active_axis_mask != (1 << axis)
            or not snapshot.required_motion_data_fresh(now)
            or snapshot.accepted_sequence != sequence
            or snapshot.active_command != CMD_READ_HOME_CONFIG
            or snapshot.motion_state != MOTION_DONE
            or snapshot.motion_fault != 0
            or not math.isfinite(now - command_started_s)
            or now < command_started_s
            or (now - command_started_s) * 1000.0 >= HOME_CONFIG_MAX_AGE_MS
        ):
            self._clear_home_config()
            self._busy = False
            self._active_command = None
            self._active_sequence = None
            self._active_axis_mask = 0
            self._active_started_s = None
            self._command_status = "home_config_stale"
            return

        if now >= self._active_deadline_s:
            if not self._timeout_stop_sent and self.client.connected:
                self._issue_stop(now=now, timed_out=True)
            else:
                self._clear_after_transport_failure("timeout")
            return

        self._home_config_read_pending = None
        masks = snapshot.words[
            DIRECT_HOME_CONFIG_BASE_IR:
            DIRECT_HOME_CONFIG_BASE_IR + DIRECT_HOME_CONFIG_WORDS
        ]
        try:
            valid_words = bool(
                len(masks) == HOME_CONFIG_WORDS
                and all(type(word) is int and 0 <= word <= 0xFFFF for word in masks)
                and all((word & ~0x0007) == 0 for word in masks)
            )
        except (TypeError, ValueError):
            valid_words = False
        if not valid_words or not (masks[1] & (1 << axis)):
            self._clear_home_config()
            self._busy = False
            self._active_command = None
            self._active_sequence = None
            self._active_axis_mask = 0
            self._active_started_s = None
            self._command_status = "home_config_invalid"
            return
        self._store_home_config(masks, axis, sequence, session, command_started_s)
        self._busy = False
        self._active_command = None
        self._active_sequence = None
        self._active_axis_mask = 0
        self._active_started_s = None
        self._command_status = "done"

    def _require_fresh_snapshot(self, now: float) -> DirectPsocSnapshot:
        snapshot = self.snapshot
        if snapshot is None or not snapshot.map_supported:
            raise DirectPsocSafetyError("Command requires a supported Unit-100 map snapshot")
        if not snapshot.required_motion_data_fresh(now):
            raise DirectPsocSafetyError("Command requires a received snapshot younger than 700 ms")
        return snapshot

    def _require_home_axis_ready(
        self, snapshot: DirectPsocSnapshot, axis: int, now: float
    ) -> None:
        if not snapshot.motion_fresh(axis, now):
            raise DirectPsocSafetyError(
                "Home command requires fresh online, axis status, and encoder position data"
            )
        if snapshot.motion_fault != 0 or snapshot.motion_state == MOTION_FAULT:
            detail = self._motion_closure_diagnostic("fault", now)
            raise DirectPsocSafetyError(
                "Home command is blocked by a PSoC motion fault; " + detail
            )
        if snapshot.motion_state not in (MOTION_IDLE, MOTION_DONE):
            raise DirectPsocSafetyError("Home command requires an idle or done motion state")

    def _require_armed_io(self) -> None:
        if not self._armed or not self.client.connected:
            raise DirectPsocSafetyError("Arm the connected direct PSoC service before writing local outputs")
        if self._busy:
            raise DirectPsocBusyError("Local output writes are blocked while a motion command is active")
        self._require_fresh_snapshot(self._clock())

    def _require_do_relay_sync(
        self,
        snapshot: DirectPsocSnapshot | None = None,
        now: float | None = None,
    ) -> DirectPsocSnapshot:
        """Require fresh IR81 relay transport synchronization before any DO write."""
        current = self._clock() if now is None else now
        current_snapshot = snapshot or self._require_fresh_snapshot(current)
        if not current_snapshot.input_word_fresh(81, current):
            raise DirectPsocSafetyError(
                "LAN relay synchronization status IR81.7 is stale or unavailable"
            )
        if not current_snapshot.gateway_status & DO_RELAY_SYNC_READY:
            raise DirectPsocSafetyError(
                "LAN relay is not synchronized (IR81.7); DO command is blocked"
            )
        return current_snapshot

    def _require_teach_hold_released(self, action: str) -> None:
        if self._teach_hold_required:
            raise DirectPsocSafetyError(
                f"{action} is blocked while the Direct Teach hold is required; "
                "hold all three drives again"
            )

    def _require_axis_mask_status(
        self,
        snapshot: DirectPsocSnapshot,
        axis_mask: int,
        now: float,
        *,
        require_stopped: bool = False,
    ) -> None:
        for axis in range(3):
            axis_bit = 1 << axis
            if not axis_mask & axis_bit:
                continue
            if not snapshot.axis_status_fresh(axis, now):
                raise DirectPsocSafetyError("Axis online/status data is stale")
            if not snapshot.online_mask & axis_bit:
                raise DirectPsocSafetyError(f"Axis {axis + 1} is not reported online")
        if require_stopped:
            if snapshot.motion_state not in (MOTION_IDLE, MOTION_DONE):
                raise DirectPsocSafetyError(
                    "Disable requires an idle or done PSoC motion state"
                )
            for axis in range(3):
                axis_bit = 1 << axis
                if axis_mask & axis_bit and snapshot.axis_status[axis] != 1:
                    raise DirectPsocSafetyError(
                        f"Axis {axis + 1} is not stopped (status={snapshot.axis_status[axis]})"
                    )

    @staticmethod
    def _validate_move_counts_request(
        axis_mask: int,
        targets3: Sequence[int],
        rpm: int,
        accel: int,
        timeout_ms: int,
    ) -> tuple[int, tuple[int, int, int]]:
        if type(axis_mask) is not int or not 1 <= axis_mask <= 0x0007:
            raise ValueError("MoveJ axis mask must select one or more axes in 0b001..0b111")
        try:
            targets = tuple(targets3)
        except TypeError as exc:
            raise ValueError("MoveJ targets must contain three signed encoder counts") from exc
        if len(targets) != 3 or any(
            type(target) is not int or not -(1 << 31) <= target <= (1 << 31) - 1
            for target in targets
        ):
            raise ValueError("MoveJ targets must be three signed 32-bit encoder counts")
        DirectPsocService._validate_motion_parameters(rpm, accel)
        if not 1 <= accel <= 255:
            raise ValueError("MoveJ acceleration must be 1..255")
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= 600_000:
            raise ValueError("MoveJ timeout must be 1..600000 ms")
        return axis_mask, targets  # type: ignore[return-value]

    @staticmethod
    def _validate_axis_mask(axis_mask: int) -> int:
        if type(axis_mask) is not int or not 1 <= axis_mask <= 0x0007:
            raise ValueError("Enable/disable axis mask must select axes in 0b001..0b111")
        return axis_mask

    def _require_move_counts_ready(
        self, snapshot: DirectPsocSnapshot, now: float, axis_mask: int
    ) -> None:
        self._require_teach_hold_released("MoveJ")
        if snapshot.motion_fault != 0 or snapshot.motion_state == MOTION_FAULT:
            raise DirectPsocSafetyError("MoveJ is blocked by a PSoC motion fault")
        if snapshot.motion_state not in (MOTION_IDLE, MOTION_DONE):
            raise DirectPsocBusyError("MoveJ requires an idle or done PSoC motion state")
        for axis in range(3):
            axis_bit = 1 << axis
            if not axis_mask & axis_bit:
                continue
            if not snapshot.axis_status_fresh(axis, now):
                raise DirectPsocSafetyError(f"Axis {axis + 1} online/status data is stale")
            if not snapshot.online_mask & axis_bit:
                raise DirectPsocSafetyError(f"Axis {axis + 1} is not reported online")
            if not snapshot.motion_fresh(axis, now):
                raise DirectPsocSafetyError(
                    f"Axis {axis + 1} encoder feedback is stale or unavailable"
                )
        if self._enabled_mask & axis_mask != axis_mask:
            raise DirectPsocSafetyError(
                "MoveJ requires confirmed enable for every selected axis"
            )

    def _jog_targets(
        self, snapshot: DirectPsocSnapshot, axis: int, delta: int
    ) -> tuple[tuple[int, int, int], int, int, int]:
        targets = list(snapshot.actual_counts)
        targets[axis] += delta
        axis_mask = 1 << axis
        delta_j1 = delta if axis == 0 else 0
        delta_j2 = delta if axis == 1 else 0
        if axis == 0 and self._referenced_axis_mask & 0x03 == 0x03:
            delta_j2 = self.calibration.compensation_counts(delta)
            if delta_j2:
                targets[1] += delta_j2
                axis_mask |= 0x02
        if any(not -(1 << 31) <= target <= (1 << 31) - 1 for target in targets):
            raise ValueError("Jog target is out of range for signed 32-bit encoder counts")
        return tuple(targets), axis_mask, delta_j1, delta_j2  # type: ignore[return-value]

    def _validate_referenced_jog_target(
        self, axis: int, targets: tuple[int, int, int], axis_mask: int
    ) -> None:
        calibration = self.calibration
        if axis == 2:
            if not calibration.z_min_count <= targets[2] <= calibration.z_max_count:
                raise DirectPsocSafetyError(
                    f"Z jog blocked: target {targets[2]:,} is outside soft count limits "
                    f"{calibration.z_min_count}..{calibration.z_max_count}"
                )
            return

        counts_per_degree = calibration.motor_counts_rev * (
            calibration.gear_j1 if axis == 0 else calibration.gear_j2
        ) / 360.0
        if axis == 0:
            angle = (
                (targets[0] - calibration.zero_j1) / counts_per_degree
                * calibration.j1_count_sign
            )
            if not calibration.j1_min_deg <= angle <= calibration.j1_max_deg:
                raise DirectPsocSafetyError(
                    f"J1 jog blocked: target angle {angle:+.2f}° would exceed soft limits "
                    f"{calibration.j1_min_deg:+g}..{calibration.j1_max_deg:+g}°"
                )
            if not axis_mask & 0x02:
                return

        j2_compensation = calibration.compensation_counts(targets[0] - calibration.zero_j1)
        j2_angle = (
            (targets[1] - calibration.zero_j2 - j2_compensation)
            / (calibration.motor_counts_rev * calibration.gear_j2 / 360.0)
            * calibration.j2_count_sign
        )
        if not calibration.j2_min_deg <= j2_angle <= calibration.j2_max_deg:
            axis_name = "Compensated J2" if axis == 0 else "J2"
            raise DirectPsocSafetyError(
                f"{axis_name} jog blocked: target angle {j2_angle:+.2f}° would exceed soft limits "
                f"{calibration.j2_min_deg:+g}..{calibration.j2_max_deg:+g}°"
            )

    def _log_referenced_j1_jog(
        self,
        axis: int,
        sequence: int,
        current: tuple[int, int, int],
        targets: tuple[int, int, int],
        delta_j1: int,
        delta_j2: int,
        axis_mask: int,
    ) -> None:
        if axis != 0 or self._referenced_axis_mask & 0x03 != 0x03:
            return
        calibration = self.calibration
        try:
            _LOGGER.info(
                "PSoC referenced J1 compensated jog before write: seq=%d current=%s target=%s "
                "delta_j1=%d delta_j2=%d mask=0x%02X calibration={home_offsets=%s, "
                "j2_comp_enable=%d, j2_comp_j1_ref_counts=%d, j2_comp_counts=%d} "
                "reference_mask=0x%02X",
                sequence,
                current,
                targets,
                delta_j1,
                delta_j2,
                axis_mask,
                calibration.home_offsets,
                calibration.j2_comp_enable,
                calibration.j2_comp_j1_ref_counts,
                calibration.j2_comp_counts,
                self._referenced_axis_mask,
            )
        except Exception:
            pass

    def _home_done_matches_active_identity(self, snapshot: DirectPsocSnapshot) -> bool:
        identity = self._active_motion_identity
        current_session = getattr(self.client, "connection_generation", self._client_session)
        current_session = current_session if type(current_session) is int else None
        valid_home_mask = (
            self._active_axis_mask in (0x01, 0x02, 0x04)
            if self._active_command == "home_offset"
            else self._active_command == "home_offset_all"
            and self._active_axis_mask == 0x07
        )
        return bool(
            identity is not None
            and identity.command_code == CMD_HOME_OFFSET
            and identity.sequence == self._active_sequence == snapshot.accepted_sequence
            and identity.axis_mask == self._active_axis_mask
            and valid_home_mask
            and identity.session_generation == current_session
            and current_session == self._client_session
            and self._active_home_calibration_generation == self._calibration_generation
        )

    def _next_sequence(self, accepted_sequence: int) -> int:
        accepted_sequence &= 0xFFFF
        if not self._sequence_seeded:
            self._sequence = accepted_sequence
            self._sequence_seeded = True
        for _ in range(3):
            self._sequence = (self._sequence + 1) & 0xFFFF
            if self._sequence != 0 and self._sequence != accepted_sequence:
                return self._sequence
        raise DirectPsocSafetyError(
            "Unable to allocate a nonzero sequence distinct from the accepted command"
        )

    @staticmethod
    def _validate_axis(axis: int) -> None:
        if type(axis) is not int or not 0 <= axis < 3:
            raise ValueError("Axis must be 0, 1, or 2")

    @staticmethod
    def _validate_motion_parameters(speed_rpm: int, acceleration: int) -> None:
        if type(speed_rpm) is not int or not 1 <= speed_rpm <= 3000:
            raise ValueError("Motion speed must be 1..3000 RPM")
        if type(acceleration) is not int or not 0 <= acceleration <= 255:
            raise ValueError("Motion acceleration must be 0..255")

    @classmethod
    def _base_command_words(
        cls,
        *,
        sequence: int,
        command: int,
        axis_mask: int,
        acceleration: int,
        speed_rpm: int,
        targets: tuple[int, int, int] | None = None,
        timeout_ms: int = 0,
    ) -> list[int]:
        cls._validate_motion_parameters(speed_rpm, acceleration)
        words = [0] * MOTION_COMMAND_WORDS
        words[0] = sequence
        words[1] = command
        words[2] = acceleration
        words[3] = speed_rpm
        if targets is not None:
            for axis, target in enumerate(targets):
                _put_u32(words, 4 + 2 * axis, target, signed=True)
        _put_u32(words, 10, timeout_ms)
        words[12] = axis_mask
        words[13:16] = [speed_rpm, speed_rpm, speed_rpm]
        return words

    def _record_motion_identity(
        self, words: Sequence[int], axis_mask: int
    ) -> None:
        generation = getattr(self.client, "connection_generation", self._client_session)
        if int(words[1]) != CMD_HOME_OFFSET:
            self._active_home_calibration_generation = None
        self._active_motion_identity = DirectPsocMotionIdentity(
            sequence=int(words[0]) & 0xFFFF,
            command_code=int(words[1]) & 0xFFFF,
            axis_mask=int(axis_mask) & 0x0007,
            session_generation=generation if type(generation) is int else None,
        )

    def _clear_after_transport_failure(self, status: str) -> None:
        self._armed = False
        # This is an async-service-only policy bit. A closed/replaced session
        # must not carry FC04 keepalive assumptions onto its next connection.
        if hasattr(self, "_keepalive_mode"):
            self._keepalive_mode = ""
        if hasattr(self, "_async_arm_confirmed"):
            self._async_arm_confirmed = False
            self._arm_in_progress = False
        if hasattr(self, "_force_poll_before_actions"):
            self._force_poll_before_actions = False
        self._armed_since_s = None
        self._last_armed_safety_read_ms = None
        self._last_heartbeat_rtt_ms = None
        self._watchdog_pre_read_elapsed_ms = None
        self._watchdog_pre_write_elapsed_ms = None
        self._watchdog_pre_write_budget_ms = None
        self._watchdog_current_fc04_ms = None
        self.snapshot = None
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._active_home_calibration_generation = None
        self._clear_home_config()
        self._last_heartbeat_s = None
        self._busy = False
        self._command_status = status
        self._active_command = None
        self._active_sequence = None
        self._active_axis_mask = 0
        self._active_targets = None
        self._active_started_s = None
        self._active_motion_identity = None
        self._sequence_seeded = False
        self._payload_inference_visible = None
        self._payload_inference_last_generation = None
        self._payload_inference_producer_boot = None
        self._payload_inference_last_read_s = None
        self._payload_inference_requested = False
        self._payload_inference_request_identity = None

    def _watchdog_reference_s(self) -> float | None:
        return (
            self._last_heartbeat_s
            if self._last_heartbeat_s is not None
            else self._armed_since_s
        )

    def _watchdog_renewal_fits_safety_read(
        self, *, record_pre_read: bool = False
    ) -> bool:
        """Whether the next safety read and following HR48 response fit.

        Before the first HR48 request there is no completed RTT to reuse, so
        budget its response ahead of the first safety read in the projected
        renewal cycle. Once a heartbeat has returned, its actual elapsed time
        from request start is known; use that value instead of charging its
        guarded high-water budget again.
        """
        read_ms = self._last_armed_safety_read_ms
        if read_ms is None or not math.isfinite(read_ms) or read_ms < 0.0:
            return False
        response_budget_ms = self._heartbeat_response_budget_ms
        if not math.isfinite(response_budget_ms) or response_budget_ms < 0.0:
            return False
        if self._last_heartbeat_s is None:
            # The next HR48 is the first request. Its response precedes the
            # next safety read, so this estimate still needs the budget once
            # before the read and once for the following HR48 response.
            elapsed_before_read_ms = response_budget_ms
        else:
            reference_s = self._watchdog_reference_s()
            if reference_s is None:
                return False
            elapsed_before_read_ms = max(
                0.0, (self._clock() - reference_s) * 1000.0
            )
        if record_pre_read:
            self._watchdog_pre_read_elapsed_ms = elapsed_before_read_ms
        next_heartbeat_start_ms = max(
            HEARTBEAT_INTERVAL_S * 1000.0,
            elapsed_before_read_ms + read_ms,
        )
        # Every response is measured from request start. Equality reaches the
        # prior lease deadline and is therefore not a viable renewal cycle.
        return self._watchdog_deadline_window_fits(
            next_heartbeat_start_ms, response_budget_ms
        )

    @staticmethod
    def _watchdog_deadline_window_fits(elapsed_ms: float, required_ms: float) -> bool:
        """Require positive deadline headroom despite float clock rounding."""
        projected_ms = elapsed_ms + required_ms
        return bool(
            projected_ms < PLC_WATCHDOG_TIMEOUT_MS
            and not math.isclose(
                projected_ms,
                PLC_WATCHDOG_TIMEOUT_MS,
                rel_tol=0.0,
                abs_tol=1e-9,
            )
        )

    @staticmethod
    def _watchdog_timing_ms_text(value: float | None) -> str:
        try:
            if value is None or not math.isfinite(value):
                return "unavailable"
            return f"{value:.1f} ms"
        except Exception:
            return "unavailable"

    def _watchdog_timing_context(
        self, *, current_heartbeat_rtt_ms: float | None = None
    ) -> str:
        """Format bounded local timing samples without affecting a safety error."""
        try:
            return (
                "; timing ["
                f"previous HR48 RTT={self._watchdog_timing_ms_text(self._last_heartbeat_rtt_ms)}, "
                f"response budget={self._watchdog_timing_ms_text(self._heartbeat_response_budget_ms)}, "
                f"pre-read elapsed={self._watchdog_timing_ms_text(self._watchdog_pre_read_elapsed_ms)}, "
                f"pre-write elapsed={self._watchdog_timing_ms_text(self._watchdog_pre_write_elapsed_ms)}, "
                f"pre-write budget={self._watchdog_timing_ms_text(self._watchdog_pre_write_budget_ms)}, "
                f"last completed FC04={self._watchdog_timing_ms_text(self._last_armed_safety_read_ms)}, "
                f"current FC04={self._watchdog_timing_ms_text(self._watchdog_current_fc04_ms)}, "
                f"current HR48 RTT={self._watchdog_timing_ms_text(current_heartbeat_rtt_ms)}]"
            )
        except Exception:
            # Diagnostics must never replace or obscure the underlying refusal.
            return "; timing [unavailable]"

    def _watchdog_budget_error(
        self,
        context: str,
        *,
        current_heartbeat_rtt_ms: float | None = None,
    ) -> DirectPsocSafetyError:
        read_ms = self._last_armed_safety_read_ms
        read_text = f"{read_ms:.1f} ms" if read_ms is not None else "unavailable"
        return DirectPsocSafetyError(
            f"{context}: armed safety FC04 ({read_text}) plus HR48 response "
            f"budget ({self._heartbeat_response_budget_ms:.1f} ms) cannot fit "
            f"a renewal inside the {PLC_WATCHDOG_TIMEOUT_MS} ms request-start "
            "watchdog lease; controls disarmed without another write"
            + self._watchdog_timing_context(
                current_heartbeat_rtt_ms=current_heartbeat_rtt_ms
            )
        )

    def _wait_for_heartbeat_interval(self) -> None:
        """Keep a sub-100 ms safety read from stranding the next worker tick."""
        reference_s = self._watchdog_reference_s()
        if reference_s is None:
            return
        now = self._clock()
        wait_s = reference_s + HEARTBEAT_INTERVAL_S - now
        if wait_s <= 0.0:
            return
        required_ms = wait_s * 1000.0 + self._heartbeat_response_budget_ms
        elapsed_ms = max(0.0, (now - reference_s) * 1000.0)
        if not self._watchdog_deadline_window_fits(elapsed_ms, required_ms):
            error = self._watchdog_budget_error("Heartbeat spacing wait refused")
            self._clear_after_transport_failure("uncertain")
            raise error
        self._sleep(wait_s)

    def _begin_watchdog_write(
        self,
        operation: str,
        *,
        minimum_response_window_ms: float = 0.0,
    ) -> tuple[float, float | None]:
        """Refuse to start a write after the previously accepted lease elapsed."""
        write_started_s = self._clock()
        is_heartbeat = operation == "HR48 heartbeat"
        if is_heartbeat:
            self._watchdog_pre_write_elapsed_ms = None
            self._watchdog_pre_write_budget_ms = minimum_response_window_ms
        if not self._armed:
            return write_started_s, None
        lease_reference_s = self._watchdog_reference_s()
        if lease_reference_s is None:
            timing = self._watchdog_timing_context() if is_heartbeat else ""
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                f"Output watchdog lease expired before {operation}; "
                "controls disarmed without sending a write" + timing
            )
        elapsed_ms = max(0.0, (write_started_s - lease_reference_s) * 1000.0)
        if is_heartbeat:
            self._watchdog_pre_write_elapsed_ms = elapsed_ms
        remaining_ms = PLC_WATCHDOG_TIMEOUT_MS - elapsed_ms
        if remaining_ms <= 0.0:
            timing = self._watchdog_timing_context() if is_heartbeat else ""
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                f"Output watchdog lease expired before {operation}; "
                "controls disarmed without sending a write" + timing
            )
        if not self._watchdog_deadline_window_fits(
            elapsed_ms, minimum_response_window_ms
        ):
            timing = self._watchdog_timing_context() if is_heartbeat else ""
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                f"{operation} not sent: remaining output watchdog lease "
                f"{remaining_ms:.1f} ms is not greater than the measured "
                f"response budget {minimum_response_window_ms:.1f} ms; "
                "controls disarmed without sending a write" + timing
            )
        return write_started_s, lease_reference_s

    def _ensure_watchdog_write_returned_in_time(
        self,
        write_started_s: float,
        operation: str,
        lease_reference_s: float | None,
    ) -> float | None:
        if not self._armed:
            return None
        response_returned_s = self._clock()
        elapsed_from_previous_lease_s = (
            response_returned_s - lease_reference_s
            if lease_reference_s is not None else PLC_WATCHDOG_TIMEOUT_MS / 1000.0
        )
        if lease_reference_s is None or not self._watchdog_deadline_window_fits(
            max(0.0, elapsed_from_previous_lease_s * 1000.0), 0.0
        ):
            previous_lease_elapsed_ms = (
                max(0.0, elapsed_from_previous_lease_s * 1000.0)
                if lease_reference_s is not None else PLC_WATCHDOG_TIMEOUT_MS
            )
            response_elapsed_ms = max(0.0, response_returned_s - write_started_s) * 1000.0
            timing = (
                self._watchdog_timing_context(
                    current_heartbeat_rtt_ms=response_elapsed_ms
                )
                if operation == "HR48 heartbeat" else ""
            )
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                f"{operation} response returned after the previous output watchdog "
                f"lease elapsed ({previous_lease_elapsed_ms:.1f} ms); controls "
                "disarmed without another write" + timing
            )
        # Use request start as the conservative lease reference. The device may
        # have accepted the write any time before its response reached us.
        self._last_heartbeat_s = write_started_s
        return max(0.0, response_returned_s - write_started_s) * 1000.0

    def _fail_closed_motion_state(self, status: str) -> None:
        """Stop the watchdog heartbeat when the map reports a fault/unknown state."""
        should_log = self._armed or self._busy or self._command_status != status
        if should_log:
            _log_diagnostic_warning(self._motion_closure_diagnostic(status, self._clock()))
        self._armed = False
        if hasattr(self, "_async_arm_confirmed"):
            self._async_arm_confirmed = False
            self._arm_in_progress = False
        self._armed_since_s = None
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._active_home_calibration_generation = None
        self._clear_home_config()
        self._last_heartbeat_s = None
        self._busy = False
        self._command_status = status
        self._active_command = None
        self._active_sequence = None
        self._active_axis_mask = 0
        self._active_targets = None
        self._active_started_s = None

    def _motion_closure_diagnostic(self, reason: str, now: float) -> str:
        snapshot = self.snapshot
        if snapshot is None:
            return (
                f"PSoC motion safety closure reason={reason} state=unavailable "
                "fault=unavailable accepted_sequence=unavailable "
                "done_identity=unavailable axes=unavailable"
            )
        try:
            fault_labels = [
                label for mask, label in _MOTION_FAULT_LABELS
                if snapshot.motion_fault & mask
            ]
            unknown_fault_bits = snapshot.motion_fault & ~sum(
                mask for mask, _label in _MOTION_FAULT_LABELS
            )
            if unknown_fault_bits:
                fault_labels.append(f"unknown bits 0x{unknown_fault_bits:04X}")
            fault_meaning = ", ".join(fault_labels) if fault_labels else "none"
            state_name = _MOTION_STATE_LABELS.get(snapshot.motion_state, "unknown")
            identity = self._active_motion_identity
            command_sequence = self._active_sequence
            if command_sequence is None and identity is not None:
                command_sequence = identity.sequence
            sequence_matches = (
                command_sequence is not None
                and snapshot.accepted_sequence == command_sequence
            )
            done_identity = (
                "sequence_matching_done" if snapshot.motion_state == MOTION_DONE and sequence_matches
                else "not_done" if sequence_matches
                else "sequence_mismatch" if command_sequence is not None
                else "unavailable"
            )
            rtu_words = []
            for offset, name in zip(
                range(114, 120),
                ("requests", "success", "empty_timeout", "invalid_frame", "last_rx_bytes", "last_result"),
            ):
                value = (
                    str(snapshot.words[offset])
                    if snapshot.input_word_fresh(offset, now) else "unavailable"
                )
                rtu_words.append(f"rtu_{name}={value}")
            result_code = snapshot.words[119]
            result_name = (
                _RTU_DIAGNOSTIC_RESULT_LABELS[result_code]
                if result_code < len(_RTU_DIAGNOSTIC_RESULT_LABELS)
                and snapshot.input_word_fresh(119, now)
                else "unavailable"
            )
            axes_mask = self._active_axis_mask & 0x0007
            if not axes_mask:
                axes_mask = 0x0007
            ages = []
            for axis in range(3):
                if not axes_mask & (1 << axis):
                    continue
                status_source_age = snapshot.effective_source_age_ms(91 + axis, now)
                status_received_age = snapshot._elapsed_since(
                    snapshot.input_word_received_monotonic_s[106 + axis], now
                )
                position_source_age = snapshot.effective_source_age_ms(120, now)
                position_received_age = snapshot._elapsed_since(
                    snapshot.input_word_received_monotonic_s[100 + 2 * axis], now
                )
                ages.append(
                    f"J{axis + 1} status_source_age={_diagnostic_ms(status_source_age)} "
                    f"status_received_age={_diagnostic_ms(status_received_age)} "
                    f"position_source_age={_diagnostic_ms(position_source_age)} "
                    f"position_received_age={_diagnostic_ms(position_received_age)}"
                )
            return (
                f"PSoC motion safety closure reason={reason} "
                f"state={snapshot.motion_state} fault=0x{snapshot.motion_fault:04X} "
                f"state_name={state_name} fault_meaning={fault_meaning} "
                f"accepted_sequence={snapshot.accepted_sequence} "
                f"command_sequence={command_sequence if command_sequence is not None else 'unavailable'} "
                f"active_command={snapshot.active_command} done_identity={done_identity} "
                f"{' '.join(rtu_words)} rtu_last_result_name={result_name} "
                "rtu_causality=unconfirmed "
                f"axes={'; '.join(ages) if ages else 'unavailable'}"
            )
        except Exception:
            # Diagnostics must never interfere with the fail-closed path.
            return (
                f"PSoC motion safety closure reason={reason} "
                "state/fault/axis_ages=unavailable"
            )

    def _log_home_command_timeout(self, now: float) -> None:
        command = self._active_command
        if command not in {
            "read_home_config", "home_offset", "home_offset_all", "set_home_speed"
        }:
            return
        key = (command, self._active_sequence, self._active_started_s)
        if key == self._home_timeout_diagnostic_key:
            return
        self._home_timeout_diagnostic_key = key
        try:
            started = self._active_started_s
            elapsed_ms = (
                (now - started) * 1000.0
                if started is not None and math.isfinite(now) and math.isfinite(started)
                else None
            )
            deadline_ms = (
                (self._active_deadline_s - started) * 1000.0
                if started is not None and math.isfinite(self._active_deadline_s)
                and math.isfinite(started) else None
            )
            targets = "unavailable"
            if self._active_targets is not None:
                targets = "(" + ",".join(
                    str(value) if self._active_axis_mask & (1 << axis) else "-"
                    for axis, value in enumerate(self._active_targets)
                ) + ")"
            try:
                exchange = getattr(self.client, "last_exchange", None)
                if exchange is None:
                    exchange_text = "unavailable"
                else:
                    tid = getattr(exchange, "transaction_id", None)
                    function = getattr(exchange, "function", None)
                    exchange_text = (
                        f"tid={tid if type(tid) is int else 'unavailable'},"
                        f"function=FC{function:02d}" if type(function) is int else "function=unavailable"
                    )
                    exchange_text += (
                        f",header={_diagnostic_ms(getattr(exchange, 'response_header_wait_ms', None))}"
                        f",failed={getattr(exchange, 'failed', 'unavailable')}"
                    )
            except Exception:
                exchange_text = "unavailable"
            diagnostic = self._motion_closure_diagnostic("home_timeout", now)
            _log_diagnostic_warning(
                "HOME command timeout "
                f"command={command} sequence={self._active_sequence if self._active_sequence is not None else 'unavailable'} "
                f"axis_mask=0x{self._active_axis_mask:02X} "
                f"elapsed={_diagnostic_ms(elapsed_ms)} deadline={_diagnostic_ms(deadline_ms)} "
                f"targets={targets} snapshot=[{diagnostic}] "
                f"last_exchange=[{exchange_text}] last_exchange_causality=unconfirmed"
            )
        except Exception:
            # Diagnostics must never interrupt STOP dispatch or state closure.
            _log_diagnostic_warning(
                "HOME command timeout identity/snapshot diagnostics unavailable"
            )


@dataclass(frozen=True)
class _AsyncDirectExchange:
    pdu: bytes
    function: int
    timeout_s: float | None = None


class DirectPsocAsyncService(DirectPsocService):
    """Incremental Unit-100 service for a socket-readiness-driven UI loop.

    The synchronous ``DirectPsocService`` API remains available to existing
    callers. This facade never waits for network progress: ``advance`` starts
    at most one exchange or pumps once after a readiness notification.
    """

    def __init__(
        self,
        client: DirectPsocClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        poll_interval_s: float = 0.100,
        calibration: DirectMotionCalibration = DEFAULT_DIRECT_CALIBRATION,
    ) -> None:
        super().__init__(client, clock=clock, calibration=calibration)
        if not math.isfinite(poll_interval_s) or poll_interval_s <= 0:
            raise ValueError("Poll interval must be positive and finite")
        self._poll_interval_s = poll_interval_s
        self._events: deque[tuple[str, object]] = deque()
        self._telemetry_diagnostic_reported = False
        self._actions: deque[tuple[str, tuple, str]] = deque()
        self._next_poll_s = self._clock()
        self._flow: Iterator[_AsyncDirectExchange] | None = None
        self._flow_kind: str | None = None
        self._flow_token = ""
        self._flow_action_kind = ""
        self._flow_session = getattr(client, "connection_generation", None)
        self._pending_tid: int | None = None
        self._pending_request: _AsyncDirectExchange | None = None
        self._pending_session = self._flow_session
        self._pending_started_s: float | None = None
        self._last_advance_s: float | None = None
        self._advance_gap_ms: float | None = None
        self._advance_io_ready: bool | None = None
        self._stop_preempts_poll = False
        self._stop_preempts_flow = False
        self._stop_requested = False
        self._timeout_stop_due = False
        self._force_poll_before_actions = False
        self._keepalive_mode = ""
        self._async_arm_confirmed = False
        self._arm_in_progress = False
        self._capture_async_timeout_stop = False
        self._async_timeout_stop_request: tuple[float, bool] | None = None

    @property
    def enabled(self) -> bool:
        """Expose armed only after this connection's handshake is confirmed."""
        return self._armed and self._async_arm_confirmed

    def queue_action(
        self,
        kind: str,
        *args,
        token: str = "",
        axis_mask: int | None = None,
    ) -> bool:
        queued_args = args
        inference_tag_requested = False
        if kind == "write_payload_tag":
            if len(args) != 1:
                raise ValueError("write_payload_tag requires one immutable 12-WORD payload")
            queued_args = (validate_payload_tag_words(args[0]),)
            inference_tag_requested = bool(
                queued_args[0][7] & PAYLOAD_TAG_INFERENCE_FLAG
            )
        if axis_mask is not None:
            if (
                kind != "submit"
                or not args
                or not isinstance(args[0], str)
                or args[0].strip().lower() not in {"enable", "disable"}
            ):
                raise ValueError("axis_mask is only supported for enable or disable")
            axis_mask = self._validate_axis_mask(axis_mask)
            if len(args) > 6:
                raise ValueError("axis_mask cannot be combined with extra submit arguments")
            defaults = (0, 100, 10, 10, None)
            provided_arguments = len(args) - 1
            queued_args = (*args, *defaults[provided_arguments:], axis_mask)
        if not self.client.connected:
            return False
        if kind == "arm" and (self._arm_in_progress or self._armed):
            return False
        physical_action = kind in {
            "submit", "write_do", "write_do_group", "write_ao", "reset_fault",
            "move_counts", "home_offset_all",
        }
        is_stop = kind == "stop" or (kind == "submit" and bool(args) and args[0] == "stop")
        if physical_action and not is_stop and (
            self._arm_in_progress or (self._armed and not self._async_arm_confirmed)
        ):
            return False
        if kind == "stop":
            if (
                self._flow_kind == "action"
                and self._flow_action_kind in {"stop", "stop_timeout"}
                and getattr(self.client, "pending", False)
            ):
                if token:
                    self._events.append(("action_finished", (token, True, "STOP ALL already in flight", "stop")))
                return True
            cancelled = tuple(self._actions)
            self._actions.clear()
            self._actions.appendleft((kind, queued_args, token))
            self._stop_requested = True
            self._stop_preempts_flow = self._flow is not None and self._flow_kind != "poll"
            self._stop_preempts_poll = self._flow_kind == "poll"
            for _old_kind, _old_args, old_token in cancelled:
                if old_token:
                    self._events.append(("action_finished", (old_token, False, "Canceled by STOP", _old_kind)))
        else:
            if len(self._actions) >= 8:
                return False
            self._actions.append((kind, queued_args, token))
        if inference_tag_requested:
            words = queued_args[0]
            self._payload_inference_request_identity = (
                words[1],
                (words[2] << 16) | words[3],
                (words[4] << 16) | words[5],
            )
            self._invalidate_payload_inference()
        return True

    def _invalidate_payload_inference(self) -> None:
        """Hide the previous estimate as soon as a new request is queued."""
        if self._payload_inference_visible is not None:
            self._payload_inference_last_generation = (
                self._payload_inference_visible.generation
            )
            if self._payload_inference_visible.producer_boot > 0:
                self._payload_inference_producer_boot = (
                    self._payload_inference_visible.producer_boot
                )
        self._payload_inference_visible = None
        self._payload_inference_requested = True
        if self.snapshot is not None:
            self.snapshot = replace(self.snapshot, payload_inference=None)
            self._events.append(("snapshot", self.snapshot))

    @property
    def pending_io_interest(self) -> frozenset[str]:
        return frozenset(getattr(self.client, "pending_io_interest", frozenset()))

    @property
    def fileno(self) -> int:
        getter = getattr(self.client, "fileno", None)
        return int(getter()) if callable(getter) else -1

    @property
    def pending_deadline_s(self) -> float | None:
        return getattr(self.client, "pending_deadline_s", None)

    @property
    def next_deadline_s(self) -> float | None:
        # Do not leave an expired poll tick in the timer calculation while an
        # exchange is pending: that would turn the Qt timer into a 0 ms spin.
        pending = bool(getattr(self.client, "pending", False))
        deadlines = (
            [] if pending or self._flow is not None or not self.client.connected
            else [self._next_poll_s]
        )
        if not pending and self._flow is None and self._actions and self.client.connected:
            deadlines.append(self._clock())
        transport_deadline = self.pending_deadline_s
        if transport_deadline is not None:
            deadlines.append(transport_deadline)
        if self._busy and math.isfinite(self._active_deadline_s) and self._active_deadline_s > self._clock():
            deadlines.append(self._active_deadline_s)
        if self._armed:
            reference = self._watchdog_reference_s()
            if reference is not None:
                deadlines.append(reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0)
        return min(deadlines) if deadlines else None

    def drain_events(self) -> tuple[tuple[str, object], ...]:
        events = tuple(self._events)
        self._events.clear()
        return events

    def advance(self, *, now: float | None = None, io_ready: bool = False) -> None:
        """Progress one state-machine edge without waiting for socket I/O."""
        current = self._clock() if now is None else now
        previous_advance_s = self._last_advance_s
        if type(current) in (int, float) and math.isfinite(current):
            if previous_advance_s is not None:
                gap_ms = (current - previous_advance_s) * 1000.0
                self._advance_gap_ms = (
                    gap_ms if math.isfinite(gap_ms) and gap_ms >= 0.0 else None
                )
            else:
                self._advance_gap_ms = None
            self._last_advance_s = float(current)
        else:
            self._last_advance_s = None
            self._advance_gap_ms = None
        self._advance_io_ready = io_ready if type(io_ready) is bool else None
        self._sync_client_session()
        if not self.client.connected and self._actions:
            self._cancel_queued_actions("Canceled because the PSoC connection is closed")
        if not self.client.connected and self._armed:
            self._clear_after_transport_failure("disconnected")
        if self._flow is not None and self._flow_session != getattr(
            self.client, "connection_generation", self._flow_session
        ):
            self._drop_flow("TCP session changed while a direct exchange was pending")

        lease_reference = self._watchdog_reference_s() if self._armed else None
        if (
            self._armed and lease_reference is not None
            and current >= lease_reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0
        ):
            self._expire_watchdog_lease(current)
            return

        if self._busy and current >= self._active_deadline_s and not getattr(self.client, "pending", False):
            if (
                self._active_command != "stop" and not self._timeout_stop_sent
                and self.client.connected and not self._stop_requested
            ):
                self._log_home_command_timeout(current)
                self._actions.appendleft(("stop_timeout", (), ""))
            elif self._active_command == "stop" or self._timeout_stop_sent:
                self._command_status = "timeout"
                self._busy = False
                self._enabled_mask = 0
                self._enable_known_mask = 0
                self._clear_home_config()
                self._armed = False
                self._last_heartbeat_s = None
                self._armed_since_s = None
                self._active_command = None
                self._active_sequence = None
                self._active_axis_mask = 0
                self._active_started_s = None

        if getattr(self.client, "pending", False):
            deadline = self.pending_deadline_s
            if self._busy and current >= self._active_deadline_s:
                timeout_stop_in_flight = (
                    self._flow_kind == "action"
                    and self._flow_action_kind == "stop_timeout"
                )
                self._timeout_stop_due = bool(
                    self._active_command != "stop"
                    and not timeout_stop_in_flight
                    and not self._stop_requested
                )
            if not io_ready and (deadline is None or current < deadline):
                return
            request_started_s = self._pending_started_s
            try:
                response = self.client.pump_exchange()
            except Exception as exc:
                if self._timeout_stop_due:
                    self._log_home_command_timeout(current)
                self._handle_async_error(exc)
                return
            if response is None:
                return
            completed_s = self._clock()
            session = getattr(self.client, "connection_generation", self._pending_session)
            tid = self._pending_tid
            started_s = request_started_s
            completed_request = self._pending_request
            self._pending_tid = None
            self._pending_started_s = None
            self._pending_request = None
            if (
                self._flow is None
                or session != self._pending_session
                or session != self._flow_session
                or tid is None
                or started_s is None
            ):
                return
            if self._stop_preempts_flow and self._flow_kind != "poll":
                old_kind, old_token, old_action = self._flow_kind, self._flow_token, self._flow_action_kind
                if not self._consume_interrupted_write(
                    completed_request, response, started_s, completed_s, old_action
                ):
                    self._fail_interrupted_write(old_token, old_action)
                    return
                self._flow = None
                self._flow_kind = None
                self._flow_token = ""
                self._flow_action_kind = ""
                if old_action == "arm":
                    self._arm_in_progress = False
                self._pending_tid = None
                self._pending_started_s = None
                self._stop_preempts_flow = False
                self._stop_preempts_poll = False
                if old_kind == "action" and old_token:
                    self._events.append(("action_finished", (old_token, False, "Canceled by STOP", old_action)))
                if old_kind == "poll":
                    self._next_poll_s = current
            elif self._timeout_stop_due and not self._stop_requested:
                is_full_safety_read = bool(
                    self._flow_kind == "poll" and completed_request is not None
                    and completed_request.function == 4
                    and completed_request.pdu == struct.pack(">BHH", 4, 0, DIRECT_ARMED_SAFETY_WORDS)
                )
                self._timeout_stop_due = False
                if is_full_safety_read:
                    # Process the validated FC04 facts first: its exact request
                    # can refresh this owner's lease before the timeout STOP.
                    try:
                        self._run_flow((response, started_s, completed_s))
                    except Exception as exc:
                        self._handle_async_error(exc)
                        return
                else:
                    self._log_home_command_timeout(current)
                    old_kind, old_token, old_action = self._flow_kind, self._flow_token, self._flow_action_kind
                    if not self._consume_interrupted_write(
                        completed_request, response, started_s, completed_s, old_action,
                        operation="Timed-out direct write",
                    ):
                        self._fail_interrupted_write(old_token, old_action)
                        return
                    self._flow = None
                    self._flow_kind = None
                    self._flow_token = ""
                    self._flow_action_kind = ""
                    self._pending_request = None
                    self._actions.appendleft(("stop_timeout", (), ""))
                    if old_kind == "action" and old_token:
                        self._events.append(("action_finished", (
                            old_token, False, "Canceled by command timeout STOP", old_action
                        )))
            else:
                try:
                    self._run_flow((response, started_s, completed_s))
                except Exception as exc:
                    self._handle_async_error(exc)
                    return
        elif self._flow is not None and self._stop_preempts_flow:
            old_kind, old_token, old_action = self._flow_kind, self._flow_token, self._flow_action_kind
            self._flow = None
            self._flow_kind = None
            self._flow_token = ""
            self._flow_action_kind = ""
            if old_action == "arm":
                self._arm_in_progress = False
            self._stop_preempts_flow = False
            self._stop_preempts_poll = False
            if old_kind == "action" and old_token:
                self._events.append(("action_finished", (old_token, False, "Canceled by STOP", old_action)))
        elif self._flow is not None and self._pending_tid is None:
            try:
                self._run_flow()
            except Exception as exc:
                self._handle_async_error(exc)
                return

        queued_action_preempts_keepalive = bool(
            self._actions
            and self._actions[0][0] in {"stop", "disarm"}
        ) or bool(
            self._actions
            and self._actions[0][0] == "submit"
            and self._actions[0][1]
            and isinstance(self._actions[0][1][0], str)
            and self._actions[0][1][0].strip().lower() == "stop"
        )
        force_poll = self._force_poll_before_actions and not queued_action_preempts_keepalive
        if self._flow is None and self._actions and self.client.connected and not force_poll:
            kind, args, token = self._actions.popleft()
            if kind == "stop_timeout":
                self._timeout_stop_due = False
            if kind == "stop":
                self._stop_preempts_flow = False
                self._stop_preempts_poll = False
            try:
                self._start_flow("action", self._action_flow(kind, args), token, kind)
            except Exception as exc:
                self._handle_async_error(exc)
        elif self._flow is None and current >= self._next_poll_s and self.client.connected:
            self._force_poll_before_actions = False
            try:
                self._start_flow("poll", self._poll_monitor(), "")
            except Exception as exc:
                self._handle_async_error(exc)

    def _start_flow(
        self, kind: str, flow: Iterator[_AsyncDirectExchange], token: str,
        action_kind: str = "",
    ) -> None:
        self._flow = flow
        self._flow_kind = kind
        self._flow_token = token
        self._flow_action_kind = action_kind
        self._flow_session = getattr(self.client, "connection_generation", None)
        self._run_flow()

    def _run_flow(self, response_context=None) -> None:
        assert self._flow is not None
        try:
            request = next(self._flow) if response_context is None else self._flow.send(response_context)
        except StopIteration as completed:
            self._finish_flow(completed.value)
            return
        if not isinstance(request, _AsyncDirectExchange):
            raise DirectPsocSafetyError("Async direct service yielded an invalid exchange")
        session = getattr(self.client, "connection_generation", None)
        if session != self._flow_session:
            raise DirectPsocSafetyError("TCP session changed before the exchange started")
        started_s = self._clock()
        tid = self.client.begin_exchange(request.pdu, request.function, request.timeout_s)
        self._pending_tid = tid
        self._pending_request = request
        self._pending_session = session
        self._pending_started_s = started_s

    def _finish_flow(self, result: object) -> None:
        kind, token = self._flow_kind, self._flow_token
        action_kind = self._flow_action_kind
        if action_kind == "arm":
            self._arm_in_progress = False
        self._flow = None
        self._flow_kind = None
        self._flow_token = ""
        self._flow_action_kind = ""
        if action_kind == "stop":
            self._stop_requested = False
            self._stop_preempts_flow = False
            self._stop_preempts_poll = False
        self._pending_tid = None
        self._pending_request = None
        self._pending_started_s = None
        if kind == "poll":
            self._next_poll_s = (
                self._clock() if self._armed and self._keepalive_mode == "fc04"
                else self._clock() + self._poll_interval_s
            )
            if self._stop_requested:
                self._stop_preempts_flow = False
                self._stop_preempts_poll = False
            if isinstance(result, DirectPsocSnapshot):
                self._events.append(("snapshot", result))
        elif kind == "action":
            ok, message = result if isinstance(result, tuple) and len(result) == 2 else (True, str(result))
            self._events.append(("action_finished", (token, bool(ok), str(message), action_kind)))

    def _drop_flow(self, message: str) -> None:
        if getattr(self.client, "pending", False):
            self.client.close()
        if self._flow_action_kind == "arm":
            self._arm_in_progress = False
        self._flow = None
        self._flow_kind = None
        self._flow_token = ""
        self._flow_action_kind = ""
        self._pending_tid = None
        self._pending_request = None
        self._pending_started_s = None
        self._events.append(("error", message))

    def _watchdog_expiry_diagnostic(self, now: float) -> str:
        mode = self._keepalive_mode if self._keepalive_mode in {"fc04", "legacy"} else "unavailable"
        reference = self._watchdog_reference_s()
        lease_elapsed = (
            _diagnostic_ms((now - reference) * 1000.0)
            if reference is not None and math.isfinite(now) and math.isfinite(reference)
            else "unavailable"
        )
        request = self._pending_request
        tid = self._pending_tid
        tid_text = str(tid) if type(tid) is int and 0 <= tid <= 0xFFFF else "unavailable"
        function = request.function if request is not None else None
        function_text = f"FC{function:02d}" if type(function) is int and 0 <= function <= 255 else "unavailable"
        request_elapsed = "unavailable"
        if self._pending_started_s is not None and math.isfinite(now):
            request_elapsed = _diagnostic_ms((now - self._pending_started_s) * 1000.0)

        try:
            deadline = getattr(self.client, "pending_deadline_s", None)
        except Exception:
            deadline = None
        deadline_text = "unavailable"
        deadline_remaining = "unavailable"
        deadline_lateness = "unavailable"
        if (
            type(deadline) in (int, float)
            and math.isfinite(deadline)
            and abs(deadline) <= 999_999_999.0
            and math.isfinite(now)
        ):
            deadline_text = f"{deadline:.6f} s"
            deadline_remaining = _diagnostic_ms((deadline - now) * 1000.0)
            deadline_lateness = _diagnostic_ms((now - deadline) * 1000.0)

        advance_gap = _diagnostic_ms(self._advance_gap_ms)
        io_ready = (
            str(self._advance_io_ready).lower()
            if type(self._advance_io_ready) is bool else "unavailable"
        )

        try:
            interest_values = frozenset(getattr(self.client, "pending_io_interest"))
            interest = ",".join(name for name in ("read", "write") if name in interest_values)
            if not interest:
                interest = "none"
        except Exception:
            interest = "unavailable"

        snapshot = self.snapshot
        last_completed_fc04 = self._last_armed_safety_read_ms
        snapshot_fc04 = (
            snapshot.safety_fc04_elapsed_ms if snapshot is not None
            and snapshot.safety_fc04_elapsed_ms is not None
            else snapshot.fc04_elapsed_ms if snapshot is not None else None
        )
        snapshot_fc03 = snapshot.fc03_elapsed_ms if snapshot is not None else None
        try:
            last_exchange = getattr(self.client, "last_exchange", None)
        except Exception:
            last_exchange = None
        if last_exchange is None:
            exchange_text = "unavailable"
        else:
            try:
                exchange_tid = getattr(last_exchange, "transaction_id", None)
                exchange_function = getattr(last_exchange, "function", None)
                exchange_tid_text = (
                    str(exchange_tid) if type(exchange_tid) is int
                    and 0 <= exchange_tid <= 0xFFFF else "unavailable"
                )
                exchange_function_text = (
                    f"FC{exchange_function:02d}" if type(exchange_function) is int
                    and 0 <= exchange_function <= 255 else "unavailable"
                )
                failed = getattr(last_exchange, "failed", None)
                failed_text = str(failed).lower() if type(failed) is bool else "unavailable"
                exchange_text = (
                    f"tid={exchange_tid_text} function={exchange_function_text} "
                    f"total={_diagnostic_ms(getattr(last_exchange, 'total_ms', None))} "
                    f"send={_diagnostic_ms(getattr(last_exchange, 'sendall_ms', None))} "
                    f"response={_diagnostic_ms(getattr(last_exchange, 'response_ms', None))} "
                    f"header={_diagnostic_ms(getattr(last_exchange, 'response_header_wait_ms', None))} "
                    f"body={_diagnostic_ms(getattr(last_exchange, 'response_body_wait_ms', None))} "
                    f"failed={failed_text}"
                )
            except Exception:
                exchange_text = "unavailable"
        last_transport = (
            f"snapshot_FC04={_diagnostic_ms(snapshot_fc04)} "
            f"snapshot_FC03={_diagnostic_ms(snapshot_fc03)} "
            f"HR48_RTT={_diagnostic_ms(self._last_heartbeat_rtt_ms)} "
            f"HR48_budget={_diagnostic_ms(self._heartbeat_response_budget_ms)} "
            f"last_exchange=[{exchange_text}]"
        )
        token = self._flow_token
        token_text = "none"
        if isinstance(token, str) and token:
            token_text = "".join(char if char.isalnum() or char in "_.-" else "?" for char in token[:32])
        action = self._flow_action_kind
        action_text = action if action in {
            "arm", "disarm", "submit", "reset_fault", "write_do", "write_ao", "stop", "stop_timeout"
        } else "other" if action else "none"
        flow_text = self._flow_kind if self._flow_kind in {"action", "poll"} else "none"
        return (
            "WARNING: output watchdog lease expired; "
            f"keepalive={mode} lease={lease_elapsed}/{PLC_WATCHDOG_TIMEOUT_MS} ms "
            f"flow={flow_text} action={action_text} token={token_text}; "
            f"pending_tid={tid_text} function={function_text} "
            f"request_elapsed={request_elapsed} deadline={deadline_text} "
            f"remaining={deadline_remaining} interest={interest} "
            f"advance_gap={advance_gap} io_ready={io_ready} "
            f"pending_deadline_lateness={deadline_lateness}; "
            f"last_FC04_duration={_diagnostic_ms(last_completed_fc04)}; "
            f"last_transport=[{last_transport}]; status=uncertain socket=closed"
        )

    def _expire_watchdog_lease(self, now: float) -> None:
        token, kind, action_kind = self._flow_token, self._flow_kind, self._flow_action_kind
        queued = tuple(self._actions)
        self._actions.clear()
        message = self._watchdog_expiry_diagnostic(now)
        _log_diagnostic_warning(message)
        self.client.close()
        self._clear_after_transport_failure("uncertain")
        self._flow = None
        self._flow_kind = None
        self._flow_token = ""
        self._flow_action_kind = ""
        self._pending_tid = None
        self._pending_request = None
        self._pending_started_s = None
        self._stop_requested = False
        self._stop_preempts_flow = False
        self._stop_preempts_poll = False
        self._events.append(("error", message))
        if kind == "action" and token:
            self._events.append(("action_finished", (token, False, message, action_kind)))
        for _queued_kind, _queued_args, queued_token in queued:
            if queued_token:
                self._events.append(("action_finished", (queued_token, False, "Canceled after watchdog expiry", _queued_kind)))

    def _cancel_queued_actions(self, message: str) -> None:
        queued = tuple(self._actions)
        self._actions.clear()
        for kind, _args, token in queued:
            if token:
                self._events.append(("action_finished", (token, False, message, kind)))

    def _consume_interrupted_write(
        self,
        request: _AsyncDirectExchange | None,
        response: bytes,
        started_s: float,
        completed_s: float,
        action_kind: str,
        *,
        operation: str = "Interrupted direct write",
    ) -> bool:
        """Account for a completed write before STOP drops its continuation."""
        if request is None or request.function not in (5, 6, 16):
            return True
        pdu = request.pdu
        if request.function in (5, 6) and len(pdu) == 5:
            expected_echo = pdu
        elif request.function == 16 and len(pdu) >= 6:
            offset, count = struct.unpack(">HH", pdu[1:5])
            expected_echo = struct.pack(">BHH", 16, offset, count)
        else:
            return False
        if response != expected_echo:
            return False

        address = struct.unpack(">H", pdu[1:3])[0] if request.function in (5, 6) else -1
        value = struct.unpack(">H", pdu[3:5])[0] if request.function == 6 and len(pdu) == 5 else -1
        if (
            action_kind == "arm" and request.function == 6
            and address == PLC_WATCHDOG_KEEPALIVE_HR
            and value == PLC_WATCHDOG_KEEPALIVE_ARM
        ):
            if completed_s >= started_s + PLC_WATCHDOG_TIMEOUT_MS / 1000.0:
                return False
            self._armed = True
            self._keepalive_mode = "fc04"
            self._armed_since_s = started_s
            self._last_heartbeat_s = started_s
            self._async_arm_confirmed = False
        elif (
            action_kind == "arm" and request.function == 6
            and address == PLC_WATCHDOG_HEARTBEAT_HR
        ):
            self._armed = True
            self._keepalive_mode = "legacy"
            self._armed_since_s = self._armed_since_s or started_s
            self._last_heartbeat_s = started_s
            self._last_heartbeat_rtt_ms = max(0.0, (completed_s - started_s) * 1000.0)
            self._async_arm_confirmed = True
        elif (
            action_kind == "disarm" and request.function == 6
            and address == PLC_WATCHDOG_KEEPALIVE_HR
            and value == PLC_WATCHDOG_KEEPALIVE_DISARM
        ):
            self._armed = False
            self._last_heartbeat_s = None
            self._armed_since_s = None
            self._keepalive_mode = ""
            self._async_arm_confirmed = False
        elif self._armed and action_kind == "write_payload_tag" and request.function == 16:
            try:
                self._confirm_nonrenewing_tag_write(
                    started_s,
                    completed_s,
                    self._watchdog_reference_s(),
                )
            except Exception:
                return False
        elif self._armed:
            try:
                self._confirm_watchdog_write(
                    started_s, completed_s, operation, self._watchdog_reference_s()
                )
            except Exception:
                return False

        if action_kind == "write_ao" and request.function == 6 and self.snapshot is not None:
            channel, output = struct.unpack(">HH", pdu[1:])
            if channel < 4:
                commands = list(self.snapshot.ao_commands)
                commands[channel] = output
                self.snapshot = replace(
                    self.snapshot, ao_commands=tuple(commands), ao_commands_fresh=False
                )
        return True

    def _fail_interrupted_write(self, token: str, action_kind: str) -> None:
        queued = tuple(self._actions)
        self._actions.clear()
        self.client.close()
        self._clear_after_transport_failure("uncertain")
        self._flow = None
        self._flow_kind = None
        self._flow_token = ""
        self._flow_action_kind = ""
        self._pending_tid = None
        self._pending_request = None
        self._pending_started_s = None
        self._stop_requested = False
        self._stop_preempts_flow = False
        self._stop_preempts_poll = False
        message = "Interrupted write response was not a validated echo; session closed without replay"
        self._events.append(("error", message))
        if token:
            self._events.append(("action_finished", (token, False, message, action_kind)))
        for queued_kind, _queued_args, queued_token in queued:
            if queued_token:
                self._events.append(("action_finished", (queued_token, False, "Canceled after uncertain write", queued_kind)))

    def _handle_async_error(self, error: Exception) -> None:
        token, kind = self._flow_token, self._flow_kind
        action_kind = self._flow_action_kind
        rejected_do_busy = (
            isinstance(error, ModbusTcpExceptionResponse)
            and error.function == 5
            and error.exception_code == 6
            and self._pending_request is not None
            and self._pending_request.function == 5
            and kind == "action"
            and action_kind == "write_do"
            and self.client.connected
        )
        if action_kind == "arm":
            self._arm_in_progress = False
        self._flow = None
        self._flow_kind = None
        self._flow_token = ""
        self._flow_action_kind = ""
        if action_kind == "stop":
            self._stop_requested = False
            self._stop_preempts_flow = False
            self._stop_preempts_poll = False
        self._pending_tid = None
        self._pending_started_s = None
        self._pending_request = None
        if rejected_do_busy:
            # A validated exception response proves that this FC05 was rejected
            # without an uncertain coil write. Keep the connection, report the
            # action failure, and refresh telemetry before dispatching another
            # ordinary action. The configured lease deadline remains active.
            self._next_poll_s = self._clock()
            self._force_poll_before_actions = True
            self._events.append((
                "action_finished",
                (token, False, str(error), action_kind),
            ))
            return
        if kind == "action" and isinstance(error, (ValueError, DirectPsocSafetyError)):
            self._events.append(("action_finished", (token, False, str(error), action_kind)))
            return
        if self._keepalive_mode == "fc04":
            # Closing clears the firmware's socket-bound keepalive ownership.
            self.client.close()
        self._clear_after_transport_failure("uncertain" if self.client.connected else "disconnected")
        if not self.client.connected:
            self._stop_requested = False
            self._stop_preempts_flow = False
            self._stop_preempts_poll = False
            self._cancel_queued_actions("Canceled because the PSoC connection is closed")
        self._events.append(("error", str(error)))
        if kind == "action":
            self._events.append(("action_finished", (token, False, str(error), action_kind)))

    def _exchange(self, pdu: bytes, function: int, timeout_s: float | None = None):
        response, started_s, completed_s = yield _AsyncDirectExchange(pdu, function, timeout_s)
        return response, started_s, completed_s

    def _read_words(
        self, function: int, offset: int, count: int, timeout_s: float | None = None
    ):
        response, started_s, completed_s = yield from self._exchange(
            struct.pack(">BHH", function, offset, count), function, timeout_s
        )
        expected_bytes = count * 2
        if (
            len(response) != expected_bytes + 2
            or response[0] != function
            or response[1] != expected_bytes
        ):
            received_function = response[0] if response else None
            received_byte_count = response[1] if len(response) > 1 else None
            raise ModbusTcpError(
                f"FC{function:02d} response shape mismatch: requested {count} registers "
                f"({expected_bytes} data bytes), received PDU {len(response)} bytes "
                f"(function={received_function}, byte_count={received_byte_count})"
            )
        return tuple(struct.unpack(f">{count}H", response[2:])), started_s, completed_s

    def _read_full_snapshot(self, *, include_ao_commands: bool, timeout_s: float | None = None):
        words, fc04_started_s, received_s = yield from self._read_words(
            4, DIRECT_ARMED_SAFETY_BASE_IR, DIRECT_ARMED_SAFETY_WORDS, timeout_s
        )
        elapsed_ms = (received_s - fc04_started_s) * 1000.0
        if include_ao_commands:
            ao_commands, fc03_started_s, ao_received_s = yield from self._read_words(3, 0, 4)
            fc03_elapsed_ms = (ao_received_s - fc03_started_s) * 1000.0
            ao_fresh = True
        else:
            if self.snapshot is None:
                raise DirectPsocSafetyError("Armed telemetry has no cached full monitor image")
            ao_commands = self.snapshot.ao_commands
            ao_received_s = self.snapshot.ao_commands_received_monotonic_s
            fc03_elapsed_ms = None
            ao_fresh = False
        return DirectPsocSnapshot(
            tuple(words),
            tuple(ao_commands),
            received_s,
            elapsed_ms,
            fc03_elapsed_ms,
            ao_fresh,
            (received_s,) * DIRECT_INPUT_WORDS,
            ao_received_s,
            elapsed_ms if self._armed else None,
            received_s if self._armed else None,
        )

    def _write_single_register(self, address: int, value: int, timeout_s: float | None = None):
        request = struct.pack(">BHH", 6, address, value)
        response, started_s, completed_s = yield from self._exchange(request, 6, timeout_s)
        if response != request:
            raise ModbusTcpError("FC06 echo does not match the requested register")
        return started_s, completed_s

    def _write_single_coil(
        self, address: int, enabled: bool, timeout_s: float | None = None
    ):
        request = struct.pack(">BHH", 5, address, 0xFF00 if enabled else 0)
        response, started_s, completed_s = yield from self._exchange(request, 5, timeout_s)
        if response != request:
            raise ModbusTcpError("FC05 echo does not match the requested coil")
        return started_s, completed_s

    def _write_multiple_registers(self, offset: int, words: Sequence[int], timeout_s: float | None = None):
        values = tuple(words)
        request = struct.pack(">BHHB", 16, offset, len(values), len(values) * 2)
        request += struct.pack(f">{len(values)}H", *values)
        response, started_s, completed_s = yield from self._exchange(request, 16, timeout_s)
        if response != struct.pack(">BHH", 16, offset, len(values)):
            raise ModbusTcpError("FC16 echo does not match the requested range")
        return started_s, completed_s

    def _confirm_watchdog_write(
        self, request_started_s: float, completed_s: float, operation: str,
        lease_reference_s: float | None,
    ) -> float:
        """Use only a validated full FC04 or write echo as lease renewal."""
        if not self._armed:
            return max(0.0, (completed_s - request_started_s) * 1000.0)
        if self._keepalive_mode != "fc04":
            return self._ensure_watchdog_write_returned_in_time(
                request_started_s, operation, lease_reference_s
            ) or 0.0
        expiry = (
            lease_reference_s + PLC_WATCHDOG_TIMEOUT_MS / 1000.0
            if lease_reference_s is not None else -math.inf
        )
        if lease_reference_s is None or completed_s >= expiry:
            self.client.close()
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                f"{operation} response returned after the confirmed FC04 watchdog lease elapsed"
            )
        # Firmware admits valid writes from the owner session as renewals.
        # The response must be checked by the operation helper before this is
        # called; request start is the conservative renewal reference.
        self._last_heartbeat_s = request_started_s
        return max(0.0, (completed_s - request_started_s) * 1000.0)

    def _mark_command_published(
        self, words: Sequence[int], command: str, axis_mask: int,
        request_started_s: float, *, timeout_ms: int | None = None,
        timed_out: bool = False,
    ) -> None:
        self._active_command = command
        self._active_sequence = int(words[0])
        self._active_axis_mask = axis_mask
        self._active_targets = (
            tuple(_i32(words, 4 + 2 * axis) for axis in range(3))
            if int(words[1]) == CMD_HOME_OFFSET else None
        )
        self._home_timeout_diagnostic_key = None
        self._active_started_s = request_started_s
        duration_s = (
            STOP_TIMEOUT_S if command == "stop" else
            (timeout_ms / 1000.0 if timeout_ms is not None else COMMAND_TIMEOUT_S)
        )
        self._active_deadline_s = request_started_s + duration_s
        self._timeout_stop_sent = command == "stop"
        self._timed_out_command = timed_out
        if command in ("enable", "disable", "home_offset", "home_offset_all"):
            self._enable_known_mask &= ~axis_mask
        self._busy = True
        self._command_status = "timeout_stopping" if timed_out else "awaiting_acceptance"

    def _write_command_async(
        self, words: Sequence[int], command: str, axis_mask: int,
        *, timeout_ms: int | None = None, timed_out: bool = False,
    ):
        write_started_s, lease_reference_s = self._begin_watchdog_write(
            "STOP write" if command == "stop" else "Motion command write"
        )
        timeout_s = self._heartbeat_timeout(lease_reference_s) if self._armed else None
        actual_started_s, completed_s = yield from self._write_multiple_registers(
            MOTION_BASE_HR, words, timeout_s
        )
        self._confirm_watchdog_write(
            actual_started_s,
            completed_s,
            "STOP write" if command == "stop" else "Motion command write",
            lease_reference_s,
        )
        self._record_motion_identity(words, axis_mask)
        self._mark_command_published(
            words, command, axis_mask, actual_started_s,
            timeout_ms=timeout_ms, timed_out=timed_out,
        )
        return actual_started_s, completed_s

    def _poll_monitor(self):
        if not self.client.connected:
            raise DirectPsocSafetyError("PSoC connection is closed; reconnect and arm explicitly")
        poll_started_s = self._clock()
        if self._armed and self._keepalive_mode == "legacy":
            reference = self._watchdog_reference_s()
            if reference is None or poll_started_s >= reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0:
                raise DirectPsocSafetyError("Output watchdog lease expired before telemetry refresh")
            if self._heartbeat_due_before_poll(poll_started_s):
                if not self._cached_snapshot_allows_heartbeat(poll_started_s):
                    raise DirectPsocSafetyError("HR48 heartbeat refused because cached motion status is unsafe or stale")
                yield from self._send_legacy_heartbeat()
            if not self._watchdog_renewal_fits_safety_read(record_pre_read=True):
                raise self._watchdog_budget_error("Armed poll refused")
        words, fc04_started_s, received_s = yield from self._read_words(
            4, DIRECT_ARMED_SAFETY_BASE_IR, DIRECT_ARMED_SAFETY_WORDS,
            self._keepalive_read_timeout(self._watchdog_reference_s(), self._clock())
            if self._armed and self._keepalive_mode == "fc04"
            else None,
        )
        elapsed_ms = max(0.0, (received_s - fc04_started_s) * 1000.0)
        include_ao = not self._armed
        if include_ao and not self._stop_requested:
            ao_commands, fc03_started_s, ao_received_s = yield from self._read_words(3, 0, 4)
            fc03_elapsed_ms = max(0.0, (ao_received_s - fc03_started_s) * 1000.0)
            ao_fresh = True
        else:
            if self.snapshot is None:
                # No FC03 result exists yet. Use the protocol's invalid-word
                # sentinel and mark the AO mirror unavailable, never as zero.
                ao_commands = (_UINT16_MAX,) * 4
                ao_received_s = None
            else:
                ao_commands = self.snapshot.ao_commands
                ao_received_s = self.snapshot.ao_commands_received_monotonic_s
            fc03_elapsed_ms = None
            ao_fresh = False
        snapshot = DirectPsocSnapshot(
            tuple(words), tuple(ao_commands), received_s, elapsed_ms,
            fc03_elapsed_ms, ao_fresh, (received_s,) * DIRECT_INPUT_WORDS,
            ao_received_s,
            elapsed_ms if self._armed else None,
            received_s if self._armed else None,
        )
        if snapshot.payload_inference_supported:
            snapshot = replace(
                snapshot, payload_inference=self._payload_inference_visible
            )
        else:
            self._payload_inference_visible = None
            self._payload_inference_last_generation = None
            self._payload_inference_producer_boot = None
            self._payload_inference_request_identity = None
        if not self._telemetry_diagnostic_reported:
            self._telemetry_diagnostic_reported = True
            map_version = words[80] if len(words) > 80 else None
            self._events.append((
                "diagnostic",
                "Direct telemetry response validated: "
                f"FC04 {len(words)}/{DIRECT_INPUT_WORDS} registers "
                f"({len(words) * 2} data bytes), map version={map_version}; "
                f"FC03 {len(ao_commands)}/4 registers "
                f"({len(ao_commands) * 2} data bytes), snapshot constructed",
            ))
        input_received_s = snapshot.received_monotonic_s
        self.snapshot = snapshot
        self._watchdog_current_fc04_ms = elapsed_ms if self._armed else None
        if snapshot.map_version_sampled and not snapshot.map_supported:
            self._fail_closed_motion_state("map_mismatch")
        elif self._armed and (
            snapshot.motion_fault != 0
            or snapshot.motion_state == MOTION_FAULT
            or snapshot.motion_state not in KNOWN_MOTION_STATES
        ):
            self._fail_closed_motion_state("fault" if snapshot.motion_fault else "motion_state_unknown")
        elif snapshot.map_version_sampled and not snapshot.required_motion_data_fresh(input_received_s):
            if self._armed or self._busy:
                self._fail_closed_motion_state("stale_status")
            else:
                self._command_status = "map_stale"
        elif not snapshot.map_version_sampled:
            self._command_status = "map_pending"
        else:
            self._command_status = "idle" if self._command_status in ("map_pending", "map_stale") else self._command_status
        if (
            self._keepalive_mode == "fc04" and not self._armed
            and self._command_status in {"map_mismatch", "fault", "motion_state_unknown", "stale_status"}
        ):
            status = self._command_status
            diagnostic = self._motion_closure_diagnostic(status, input_received_s)
            self._events.append(("snapshot", snapshot))
            self.client.close()
            raise DirectPsocSafetyError(
                f"PSoC safety state {status}; FC04 keepalive owner session closed; {diagnostic}"
            )
        if self._armed and self._keepalive_mode == "fc04":
            reference = self._watchdog_reference_s()
            fc04_started_s = input_received_s - (snapshot.fc04_elapsed_ms or 0.0) / 1000.0
            if reference is None or input_received_s >= reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0:
                raise DirectPsocSafetyError("Full-map FC04 response missed the output watchdog lease")
            self._last_heartbeat_s = fc04_started_s
            self._last_armed_safety_read_ms = elapsed_ms
            if (
                snapshot.map_supported
                and snapshot.required_motion_data_fresh(input_received_s)
                and snapshot.motion_fault == 0
                and snapshot.motion_state in KNOWN_MOTION_STATES
            ):
                self._async_arm_confirmed = True
        elif self._armed and elapsed_ms is not None:
            self._last_armed_safety_read_ms = elapsed_ms
            reference = self._watchdog_reference_s()
            if reference is None or self._clock() >= reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0:
                raise DirectPsocSafetyError("Output watchdog lease expired during telemetry refresh")
            if not self._watchdog_renewal_fits_safety_read():
                raise self._watchdog_budget_error("Armed poll refused")
        if self._home_config_read_pending is not None and self._armed:
            if not self._stop_requested:
                yield from self._read_pending_home_config_async(snapshot, self._clock())
        elif self._busy and not self._stop_requested:
            yield from self._advance_command_async(snapshot, self._clock())
        if not self._busy and not self._stop_requested and not self._actions:
            snapshot = yield from self._poll_payload_inference(snapshot)
            self.snapshot = snapshot
        self._next_poll_s = (
            self._clock() if self._armed and self._keepalive_mode == "fc04"
            else max(poll_started_s + self._poll_interval_s, self._clock())
        )
        return snapshot

    def _payload_inference_read_timeout(
        self, snapshot: DirectPsocSnapshot, now: float
    ) -> float | None:
        if not snapshot.payload_inference_supported:
            return None
        previous_read = self._payload_inference_last_read_s
        if previous_read is not None and now - previous_read < PAYLOAD_INFERENCE_POLL_INTERVAL_S:
            return None
        if self._actions or self._stop_requested or self._busy:
            return None
        configured = getattr(self.client, "timeout_s", 1.0)
        if type(configured) not in (int, float) or not math.isfinite(configured) or configured <= 0:
            return None
        if not self._armed:
            return float(configured)
        lease_reference = self._watchdog_reference_s()
        safety_read_ms = self._last_armed_safety_read_ms
        response_budget_ms = self._heartbeat_response_budget_ms
        if (
            lease_reference is None
            or type(safety_read_ms) not in (int, float)
            or not math.isfinite(safety_read_ms)
            or safety_read_ms < 0
            or not math.isfinite(response_budget_ms)
            or response_budget_ms < 0
        ):
            return None
        reserve_s = (safety_read_ms + response_budget_ms + 10.0) / 1000.0
        remaining_s = (
            lease_reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0 - now - reserve_s
        )
        return min(float(configured), remaining_s) if remaining_s > 0 else None

    def _poll_payload_inference(self, snapshot: DirectPsocSnapshot):
        """Read the optional result after safety/command work, at low priority."""
        now = self._clock()
        timeout_s = self._payload_inference_read_timeout(snapshot, now)
        if timeout_s is None:
            return snapshot
        if self._armed:
            lease_reference = self._watchdog_reference_s()
            safety_read_ms = self._last_armed_safety_read_ms or 0.0
            response_budget_ms = self._heartbeat_response_budget_ms
            reserve_s = (safety_read_ms + response_budget_ms + 10.0) / 1000.0
            if lease_reference is None:
                return snapshot
            allowed_completion_s = (
                lease_reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0 - reserve_s
            )
            timeout_s = min(timeout_s, max(0.0, allowed_completion_s - now))
            if timeout_s <= 0:
                return snapshot
        words, _started_s, completed_s = yield from self._read_words(
            4,
            PAYLOAD_INFERENCE_RESULT_IR,
            PAYLOAD_INFERENCE_RESULT_WORDS,
            timeout_s,
        )
        if self._armed:
            lease_reference = self._watchdog_reference_s()
            safety_read_ms = self._last_armed_safety_read_ms or 0.0
            reserve_s = (
                safety_read_ms + self._heartbeat_response_budget_ms + 10.0
            ) / 1000.0
            if lease_reference is None or completed_s + reserve_s >= (
                lease_reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0
            ):
                self.client.close()
                self._clear_after_transport_failure("uncertain")
                raise DirectPsocSafetyError(
                    "Optional inference result read returned too late to preserve the next guarded keepalive"
                )

        self._payload_inference_last_read_s = completed_s
        result = decode_payload_inference_words(words)
        if result is None:
            self._payload_inference_visible = None
            self._payload_inference_requested = False
            self._payload_inference_request_identity = None
            return replace(snapshot, payload_inference=None)

        if result.producer_boot > 0:
            if (
                self._payload_inference_producer_boot is not None
                and result.producer_boot != self._payload_inference_producer_boot
            ):
                self._payload_inference_visible = None
                self._payload_inference_last_generation = None
                self._payload_inference_requested = False
                self._payload_inference_request_identity = None
            self._payload_inference_producer_boot = result.producer_boot

        request_identity = self._payload_inference_request_identity
        if request_identity is not None and (
            result.tag_revision,
            result.session_id,
            result.trial_id,
        ) != request_identity:
            self._payload_inference_visible = None
            return replace(snapshot, payload_inference=None)

        if result.generation != self._payload_inference_last_generation:
            self._payload_inference_last_generation = result.generation
            self._payload_inference_visible = result
            if result.terminal:
                self._payload_inference_requested = False
                self._payload_inference_request_identity = None
        elif self._payload_inference_visible is None:
            # A repeated generation cannot restore a result hidden by a new tag.
            return replace(snapshot, payload_inference=None)
        return replace(snapshot, payload_inference=self._payload_inference_visible)

    def _action_flow(self, kind: str, args: tuple):
        try:
            if kind == "arm":
                message = yield from self._arm_async()
            elif kind == "disarm":
                message = yield from self._disarm_async()
            elif kind == "submit":
                message = yield from self._submit_async(*args)
            elif kind == "move_counts":
                sequence = yield from self._move_counts_async(*args)
                message = f"MoveJ sequence {sequence} published"
            elif kind == "home_offset_all":
                sequence = yield from self._home_offset_all_async(*args)
                message = (
                    f"Home + Offset ALL sequence {sequence} accepted; "
                    "waiting for correlated DONE."
                )
            elif kind == "stop":
                yield from self._send_stop_async(now=self._clock(), timed_out=False)
                message = "STOP ALL"
            elif kind == "stop_timeout":
                yield from self._send_stop_async(now=self._clock(), timed_out=True)
                message = "STOP ALL after command timeout"
            elif kind == "write_do":
                message = yield from self._write_do_async(*args)
            elif kind == "write_do_group":
                message = yield from self._write_do_group_async(*args)
            elif kind == "write_ao":
                message = yield from self._write_ao_async(*args)
            elif kind == "write_payload_tag":
                message = yield from self._write_payload_tag_async(*args)
            elif kind == "reset_fault":
                message = yield from self._reset_fault_async()
            else:
                raise ValueError(f"Unknown direct PSoC action: {kind}")
        except (DirectPsocSafetyError, ValueError) as exc:
            return False, str(exc)
        return True, message

    def _payload_tag_exchange_timeout(self) -> float:
        """Bound a tag exchange while reserving time for the normal keepalive."""

        if not self._armed:
            timeout = getattr(self.client, "timeout_s", 1.0)
            if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
                raise DirectPsocSafetyError("Payload tag exchange timeout is unavailable")
            return float(timeout)
        lease_reference = self._watchdog_reference_s()
        if lease_reference is None:
            raise DirectPsocSafetyError(
                "Payload tag exchange is blocked because the watchdog lease is unavailable"
            )
        timeout_s = self._heartbeat_timeout(lease_reference)
        read_budget_ms = self._last_armed_safety_read_ms
        if (
            type(read_budget_ms) not in (int, float)
            or not math.isfinite(read_budget_ms)
            or read_budget_ms < 0.0
        ):
            raise DirectPsocSafetyError(
                "Payload tag exchange is blocked because the safety FC04 budget is unavailable"
            )
        if self._keepalive_mode == "fc04":
            keepalive_budget_ms = max(
                PRE_POLL_HEARTBEAT_MARGIN_MS,
                read_budget_ms + PRE_POLL_HEARTBEAT_RESPONSE_GUARD_MS,
            )
        elif self._keepalive_mode == "legacy":
            keepalive_budget_ms = max(
                PRE_POLL_HEARTBEAT_MARGIN_MS,
                read_budget_ms + self._heartbeat_response_budget_ms,
            )
        else:
            raise DirectPsocSafetyError(
                "Payload tag exchange is blocked because the watchdog mode is unavailable"
            )
        exchange_budget_s = timeout_s - keepalive_budget_ms / 1000.0
        if exchange_budget_s <= 0.0:
            raise DirectPsocSafetyError(
                "Payload tag exchange has no safe time remaining before the watchdog keepalive"
            )
        return exchange_budget_s

    def _payload_tag_keepalive_guard(self):
        """Interleave the ordinary guarded poll before a tag step can starve it."""

        if not self._armed:
            return
        lease_reference = self._watchdog_reference_s()
        if lease_reference is None:
            raise DirectPsocSafetyError(
                "Payload tag exchange is blocked because the watchdog lease is unavailable"
            )
        now = self._clock()
        elapsed_ms = max(0.0, (now - lease_reference) * 1000.0)
        refresh_due = elapsed_ms >= HEARTBEAT_INTERVAL_S * 1000.0
        if self._keepalive_mode == "legacy":
            refresh_due = refresh_due or not self._watchdog_renewal_fits_safety_read()
        if refresh_due:
            yield from self._poll_monitor()
            if not self.client.connected or not self._armed:
                raise DirectPsocSafetyError(
                    "Payload tag exchange stopped because the normal watchdog poll closed control"
                )

    def _confirm_nonrenewing_tag_write(
        self,
        request_started_s: float,
        completed_s: float,
        lease_reference_s: float | None,
    ) -> float:
        """Validate an FC16 reply against the old lease without renewing it."""

        if not self._armed:
            return max(0.0, (completed_s - request_started_s) * 1000.0)
        expiry_s = (
            lease_reference_s + PLC_WATCHDOG_TIMEOUT_MS / 1000.0
            if lease_reference_s is not None else -math.inf
        )
        if lease_reference_s is None or completed_s >= expiry_s:
            self.client.close()
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError(
                "Payload tag FC16 response returned after the existing watchdog lease elapsed"
            )
        return max(0.0, (completed_s - request_started_s) * 1000.0)

    def _write_payload_tag_async(self, words: tuple[int, ...]):
        """Write and read back one tag image without touching motion identity."""

        values = validate_payload_tag_words(words)
        inference_requested = bool(values[7] & PAYLOAD_TAG_INFERENCE_FLAG)
        self._sync_client_session()
        if not self.client.connected:
            raise DirectPsocSafetyError("Payload tag requires an open direct PSoC connection")
        if self._busy:
            raise DirectPsocBusyError(
                "Payload tag is blocked while a correlated PSoC command is active"
            )

        yield from self._payload_tag_keepalive_guard()
        if inference_requested:
            snapshot = self.snapshot
            now = self._clock()
            if (
                snapshot is None
                or not snapshot.map_supported
                or not snapshot.payload_inference_supported
                or not snapshot.input_word_fresh(81, now)
            ):
                raise DirectPsocSafetyError(
                    "Payload inference is unsupported or its IR81 capability is stale; no tag was written"
                )
        try:
            schema, _started_s, _completed_s = yield from self._read_words(
                3,
                PAYLOAD_TAG_BASE_HR,
                2,
                self._payload_tag_exchange_timeout(),
            )
        except ModbusTcpError as exc:
            raise DirectPsocSafetyError(
                "PSoC payload tag schema/revision capability is unavailable; no tag was written"
            ) from exc
        if schema[0] != PAYLOAD_TAG_SCHEMA_VERSION:
            raise DirectPsocSafetyError(
                "PSoC payload tag schema is unavailable or unsupported; no tag was written"
            )
        retained_revision = schema[1]
        wire_revision = retained_revision + 1 if retained_revision < 0xFFFF else 1
        values = (values[0], wire_revision, *values[2:])
        if inference_requested:
            self._payload_inference_request_identity = (
                wire_revision,
                (values[2] << 16) | values[3],
                (values[4] << 16) | values[5],
            )

        yield from self._payload_tag_keepalive_guard()
        _write_started_s, lease_reference_s = self._begin_watchdog_write(
            "Payload tag FC16 write"
        )
        timeout_s = (
            self._heartbeat_timeout(lease_reference_s)
            if self._armed else self._payload_tag_exchange_timeout()
        )
        actual_started_s, completed_s = yield from self._write_multiple_registers(
            PAYLOAD_TAG_BASE_HR, values, timeout_s
        )
        self._confirm_nonrenewing_tag_write(
            actual_started_s,
            completed_s,
            lease_reference_s,
        )

        yield from self._payload_tag_keepalive_guard()
        readback, _readback_started_s, _readback_completed_s = yield from self._read_words(
            3,
            PAYLOAD_TAG_BASE_HR,
            PAYLOAD_TAG_WORD_COUNT,
            self._payload_tag_exchange_timeout(),
        )
        if readback != values:
            raise DirectPsocSafetyError(
                "Payload tag HR128 readback mismatch; commit was not confirmed and was not retried"
            )
        if inference_requested:
            return (
                f"Payload inference tag commit confirmed; revision={wire_revision}; "
                "the estimate remains pending correlated MoveJ completion"
            )
        return "Payload tag commit confirmed by FC16 echo and HR128 readback"

    def _move_counts_async(
        self,
        axis_mask: int,
        targets3: Sequence[int],
        rpm: int,
        accel: int,
        timeout_ms: int,
    ):
        self._sync_client_session()
        axis_mask, targets = self._validate_move_counts_request(
            axis_mask, targets3, rpm, accel, timeout_ms
        )
        if not self._armed or not self.client.connected:
            raise DirectPsocSafetyError("Arm the connected direct PSoC service before moving")
        if self._busy:
            raise DirectPsocBusyError("Wait for the correlated command result before moving")
        now = self._clock()
        snapshot = self._require_fresh_snapshot(now)
        self._require_move_counts_ready(snapshot, now, axis_mask)
        words = self._base_command_words(
            sequence=self._next_sequence(snapshot.accepted_sequence),
            command=CMD_MOVE_J,
            axis_mask=axis_mask,
            acceleration=accel,
            speed_rpm=rpm,
            targets=targets,
            timeout_ms=timeout_ms,
        )
        self._apply_coordinated_move_speeds(words, snapshot.actual_counts, targets, axis_mask)
        yield from self._write_command_async(
            words, "move_counts", axis_mask, timeout_ms=timeout_ms
        )
        return words[0]

    def _home_offset_all_async(
        self,
        targets3: Sequence[int],
        rpm: int,
        accel: int,
        timeout_ms: int = HOME_OFFSET_TIMEOUT_MS,
    ):
        self._sync_client_session()
        words, axis_mask, _now, command_timeout_ms = self._prepare_home_offset_all(
            targets3, rpm, accel, timeout_ms
        )
        self._referenced_axis_mask &= ~axis_mask
        self._active_home_calibration_generation = self._calibration_generation
        yield from self._write_command_async(
            words, "home_offset_all", axis_mask, timeout_ms=command_timeout_ms
        )
        return words[0]

    def _submit_async(
        self, command: str, axis: int = 0, step_counts: int = 100,
        speed_rpm: int = 10, acceleration: int = 10,
        timeout_ms: int | None = None,
        axis_mask: int | None = None,
    ):
        self._sync_client_session()
        normalized = command.strip().lower() if isinstance(command, str) else ""
        allowed = {
            "enable", "disable", "jog_plus", "jog_minus", "stop",
            "read_home_config", "home_offset", "set_home_speed",
        }
        if normalized not in allowed:
            raise ValueError(
                "Command must be enable, disable, jog_plus, jog_minus, stop, "
                "read_home_config, home_offset, or set_home_speed"
            )
        if axis_mask is not None:
            if normalized not in {"enable", "disable"}:
                raise ValueError("axis_mask is only supported for enable or disable")
            axis_mask = self._validate_axis_mask(axis_mask)
        if timeout_ms is not None and normalized != "home_offset":
            raise ValueError("timeout_ms is only supported for home_offset")
        if normalized == "stop":
            self._clear_home_config()
            self._referenced_axis_mask = 0
            self._active_home_calibration_generation = None
            if not self.client.connected:
                raise DirectPsocSafetyError("Cannot send STOP while the PSoC connection is closed")
            if self.snapshot is None or not self.snapshot.map_supported:
                raise DirectPsocSafetyError("STOP requires a previously verified supported Unit-100 map snapshot")
            if self._busy and self._active_command == "stop":
                raise DirectPsocBusyError("A STOP command is already awaiting confirmation")
            if not self._sequence_seeded:
                mailbox, _started, _ended = yield from self._read_words(3, MOTION_BASE_HR, 1)
                self._sequence = mailbox[0]
                self._sequence_seeded = True
            seq = self._next_sequence(self.snapshot.accepted_sequence)
            words = self._base_command_words(
                sequence=seq, command=CMD_STOP, axis_mask=0x0007,
                acceleration=0, speed_rpm=1,
            )
            yield from self._write_command_async(words, "stop", 0x0007)
            return seq

        if normalized == "read_home_config":
            self._clear_latest_home_config()
            self._home_config_read_pending = None
        elif normalized not in {"home_offset", "set_home_speed"}:
            self._clear_home_config()
        if self._active_command == "read_home_config" and normalized != "read_home_config":
            self._home_config_identity_rejected = True
        if normalized == "read_home_config":
            self._home_config_identity_rejected = False
        if not self._armed:
            raise DirectPsocSafetyError("Arm the direct PSoC service before sending commands")
        if self._busy:
            raise DirectPsocBusyError("Wait for the correlated command result; only STOP can preempt it")
        self._validate_axis(axis)
        if normalized == "read_home_config":
            self._home_config_by_axis.pop(axis, None)
        now = self._clock()
        snapshot = self._require_fresh_snapshot(now)
        selected_axis_mask = (
            axis_mask if normalized in {"enable", "disable"} and axis_mask is not None
            else 1 << axis
        )
        axis_mask = selected_axis_mask
        self._require_axis_mask_status(
            snapshot, selected_axis_mask, now, require_stopped=normalized == "disable"
        )

        command_timeout_ms = None
        if normalized in {"enable", "disable"}:
            motion_command = CMD_ENABLE if normalized == "enable" else CMD_DISABLE
            words = self._base_command_words(
                sequence=self._next_sequence(snapshot.accepted_sequence),
                command=motion_command, axis_mask=axis_mask,
                acceleration=acceleration, speed_rpm=speed_rpm,
            )
        elif normalized == "read_home_config":
            self._require_home_axis_ready(snapshot, axis, now)
            words = self._base_command_words(
                sequence=self._next_sequence(snapshot.accepted_sequence),
                command=CMD_READ_HOME_CONFIG, axis_mask=axis_mask,
                acceleration=0, speed_rpm=1,
            )
        elif normalized == "home_offset":
            self._require_teach_hold_released("Home")
            self._require_home_axis_ready(snapshot, axis, now)
            config = self._current_home_config()
            if config is None or self._home_config_masks is None:
                self._clear_home_config()
                raise DirectPsocSafetyError(
                    "Home offset requires a matching fresh HOME CONFIG DONE for this axis and TCP session"
                )
            _direction, valid_mask, _end_limit, no_limit_mask, config_axis, _config_seq = config
            if config_axis != axis:
                raise DirectPsocSafetyError("Home offset requires a matching fresh HOME CONFIG DONE for this axis")
            if not (valid_mask & axis_mask):
                raise DirectPsocSafetyError(f"MKS {axis + 1} home configuration is not valid")
            if no_limit_mask & axis_mask:
                raise DirectPsocSafetyError(
                    f"MKS {axis + 1} is configured for noLimit homing; limit-switch mode is required"
                )
            if type(step_counts) is not int:
                raise ValueError("Home offset target must be a signed 32-bit absolute count")
            if axis == 2 and not self.calibration.z_min_count <= step_counts <= self.calibration.z_max_count:
                raise DirectPsocSafetyError(
                    f"Z offset count must be inside configured limits "
                    f"{self.calibration.z_min_count}..{self.calibration.z_max_count}"
                )
            command_timeout_ms = HOME_OFFSET_TIMEOUT_MS if timeout_ms is None else timeout_ms
            if type(command_timeout_ms) is not int or not 1 <= command_timeout_ms <= 0xFFFF_FFFF:
                raise ValueError("Home offset timeout must be 1..4294967295 ms")
            targets = [0, 0, 0]
            targets[axis] = step_counts
            words = self._base_command_words(
                sequence=self._next_sequence(snapshot.accepted_sequence),
                command=CMD_HOME_OFFSET, axis_mask=axis_mask,
                acceleration=acceleration, speed_rpm=speed_rpm,
                targets=tuple(targets), timeout_ms=command_timeout_ms,
            )
        elif normalized == "set_home_speed":
            self._validate_motion_parameters(speed_rpm, acceleration)
            self._require_home_axis_ready(snapshot, axis, now)
            self._require_axis_mask_status(
                snapshot, selected_axis_mask, now, require_stopped=True
            )
            config = self.home_config_for_axis(axis)
            if config is None:
                raise DirectPsocSafetyError(
                    "Home speed change requires a matching fresh HOME CONFIG DONE for this axis and TCP session"
                )
            masks, config_axis, _config_sequence, _config_session = config
            _direction, valid_mask, _end_limit, no_limit_mask = masks
            if config_axis != axis:
                raise DirectPsocSafetyError("Home speed change requires a matching fresh HOME CONFIG DONE for this axis")
            if not (valid_mask & axis_mask):
                raise DirectPsocSafetyError(f"MKS {axis + 1} home configuration is not valid")
            if no_limit_mask & axis_mask:
                raise DirectPsocSafetyError(
                    f"MKS {axis + 1} is configured for noLimit homing; limit-switch mode is required"
                )
            words = self._base_command_words(
                sequence=self._next_sequence(snapshot.accepted_sequence),
                command=CMD_SET_HOME_SPEED, axis_mask=axis_mask,
                acceleration=acceleration, speed_rpm=speed_rpm,
            )
            words[13:16] = [0, 0, 0]
            words[13 + axis] = speed_rpm
        else:
            self._require_teach_hold_released("Jog")
            if not snapshot.motion_fresh(axis, now):
                raise DirectPsocSafetyError("Jog requires fresh encoder feedback younger than 700 ms")
            if not (self._enabled_mask & axis_mask):
                raise DirectPsocSafetyError("Jog requires an enable command confirmed by matching sequence and DONE")
            max_step_counts = max_jog_step_counts(
                axis, normalized, self._referenced_axis_mask
            )
            if type(step_counts) is not int or not 1 <= step_counts <= max_step_counts:
                raise ValueError(f"Jog step must be 1..{max_step_counts} encoder counts")
            self._validate_motion_parameters(speed_rpm, acceleration)
            targets, axis_mask, delta_j1, delta_j2 = self._jog_targets(
                snapshot, axis, step_counts if normalized == "jog_plus" else -step_counts
            )
            if axis_mask != 1 << axis:
                self._require_move_counts_ready(snapshot, now, axis_mask)
            if self._referenced_axis_mask & (1 << axis):
                self._validate_referenced_jog_target(axis, targets, axis_mask)
            sequence = self._next_sequence(snapshot.accepted_sequence)
            self._log_referenced_j1_jog(
                axis, sequence, snapshot.actual_counts, targets, delta_j1, delta_j2, axis_mask
            )
            words = self._base_command_words(
                sequence=sequence,
                command=CMD_MOVE_J, axis_mask=axis_mask,
                acceleration=acceleration, speed_rpm=speed_rpm,
                targets=targets, timeout_ms=COMMAND_TIMEOUT_MS,
            )
        if normalized == "home_offset":
            self._referenced_axis_mask &= ~axis_mask
            self._active_home_calibration_generation = self._calibration_generation
        if normalized == "disable":
            self._teach_hold_required = True
        yield from self._write_command_async(
            words, normalized, axis_mask, timeout_ms=command_timeout_ms
        )
        return words[0]

    def _write_do_async(self, channel: int, value: bool | int):
        if (type(channel) is not int or not 0 <= channel < PHYSICAL_DO_CHANNEL_COUNT
                or not (type(value) is bool or (type(value) is int and value in (0, 1)))):
            raise ValueError("DO requires a physical channel offset 0..3 and a bool or 0/1 value")
        if channel + 1 in self._damaged_do_channels:
            raise DirectPsocSafetyError(
                f"DO{channel + 1} is disabled because the channel is marked damaged"
            )
        self._require_armed_io()
        self._require_do_relay_sync()
        write_started_s, lease_reference_s = self._begin_watchdog_write("DO write")
        timeout_s = self._heartbeat_timeout(lease_reference_s) if self._armed else None
        actual_started_s, completed_s = yield from self._write_single_coil(
            channel, bool(value), timeout_s
        )
        self._confirm_watchdog_write(actual_started_s, completed_s, "DO write", lease_reference_s)
        del write_started_s
        return "DO written"

    def _write_do_group_async(self, channels: Sequence[int], value: bool | int):
        channel_tuple, enabled = self._validate_do_group(
            channels, value, damaged_do_channels=self._damaged_do_channels
        )
        now = self._clock()
        self._require_armed_io()
        snapshot = self._require_fresh_snapshot(now)
        self._require_do_relay_sync(snapshot, now)
        if not snapshot.input_word_fresh(81, now):
            raise DirectPsocSafetyError("Masked DO capability must be fresh before a group write")
        if not snapshot.words[81] & DO_GROUP_MASKED_WRITE_CAPABILITY:
            raise DirectPsocSafetyError("PSoC does not advertise the masked DO group capability")
        mask = sum(1 << channel for channel in channel_tuple)
        output = mask if enabled else 0
        _write_started_s, lease_reference_s = self._begin_watchdog_write("DO group write")
        timeout_s = self._heartbeat_timeout(lease_reference_s) if self._armed else None
        actual_started_s, completed_s = yield from self._write_multiple_registers(
            DO_GROUP_MASKED_WRITE_HR, (mask, output), timeout_s
        )
        self._confirm_watchdog_write(
            actual_started_s, completed_s, "DO group write", lease_reference_s
        )
        return "DO group written"

    def _write_ao_async(self, channel: int, value: int):
        self._require_armed_io()
        if type(channel) is not int or not 0 <= channel < 4:
            raise ValueError("AO channel must be 0..3")
        if type(value) is not int:
            raise ValueError("AO value must be an integer engineering command")
        if channel < 2 and not 0 <= value <= 10_000:
            raise ValueError("AO0/AO1 commands are 0..10000 mV")
        if channel >= 2 and not 4_000 <= value <= 20_000:
            raise ValueError("AO2/AO3 commands are 4000..20000 µA")
        _write_started_s, lease_reference_s = self._begin_watchdog_write("AO write")
        timeout_s = self._heartbeat_timeout(lease_reference_s) if self._armed else None
        actual_started_s, completed_s = yield from self._write_single_register(
            channel, value, timeout_s
        )
        self._confirm_watchdog_write(actual_started_s, completed_s, "AO write", lease_reference_s)
        if self.snapshot is not None:
            commands = list(self.snapshot.ao_commands)
            commands[channel] = value
            self.snapshot = replace(self.snapshot, ao_commands=tuple(commands), ao_commands_fresh=False)
        return "AO written"

    def _reset_fault_async(self):
        self._sync_client_session()
        self._require_reset_fault_snapshot(self._clock())
        self._clear_home_config()
        self._enable_known_mask = 0
        mailbox, _started, _ended = yield from self._read_words(3, MOTION_BASE_HR, 1)
        self._sequence = mailbox[0]
        self._sequence_seeded = True
        now = self._clock()
        snapshot = self._require_reset_fault_snapshot(now)
        sequence = self._next_sequence(snapshot.accepted_sequence)
        words = [0] * MOTION_COMMAND_WORDS
        words[0] = sequence
        words[1] = CMD_RESET_FAULT
        words[12] = 0x0007
        yield from self._write_command_async(words, "reset_fault", 0x0007)
        return sequence

    def _advance_command_async(self, snapshot: DirectPsocSnapshot, now: float):
        if not self._busy or self._active_sequence is None or self._active_command is None:
            return
        # Reuse the base correlation ordering. In particular, a matching fault
        # or terminal DONE image at the deadline takes precedence where the
        # synchronous service already grants it. Intercept only its final
        # timeout STOP dispatch so the async facade never blocks on that write.
        self._async_timeout_stop_request = None
        self._capture_async_timeout_stop = True
        try:
            DirectPsocService._advance_command(self, snapshot, now)
        finally:
            self._capture_async_timeout_stop = False
        timeout_stop = self._async_timeout_stop_request
        self._async_timeout_stop_request = None
        if timeout_stop is not None:
            yield from self._send_stop_async(now=timeout_stop[0], timed_out=timeout_stop[1])
            return
        if self._home_config_read_pending is not None and self._armed:
            yield from self._read_pending_home_config_async(snapshot, now)

    def _issue_stop(self, *, now: float, timed_out: bool) -> int:
        if self._capture_async_timeout_stop:
            if timed_out:
                self._log_home_command_timeout(now)
            self._async_timeout_stop_request = (now, timed_out)
            return 0
        return super()._issue_stop(now=now, timed_out=timed_out)

    def _read_pending_home_config_async(
        self, snapshot: DirectPsocSnapshot, now: float
    ):
        """Cache Home Config directly from the correlated full-map FC04 image.

        Map v7 mirrors the verified CMD8 result into IR121..IR124. Consuming
        that image avoids an armed FC03 transaction competing with the
        connection-bound FC04 lease.
        """
        pending = self._home_config_read_pending
        if pending is None:
            return
        session, axis, sequence, command_started_s = pending
        current_session = getattr(self.client, "connection_generation", self._client_session)
        if (
            not self._armed or not self.client.connected
            or session != self._client_session or session != current_session
            or not self._busy or self._active_command != "read_home_config"
            or self._active_sequence != sequence or self._active_axis_mask != (1 << axis)
            or not snapshot.required_motion_data_fresh(now)
            or snapshot.accepted_sequence != sequence
            or snapshot.active_command != CMD_READ_HOME_CONFIG
            or snapshot.motion_state != MOTION_DONE or snapshot.motion_fault != 0
            or not math.isfinite(now - command_started_s) or now < command_started_s
            or (now - command_started_s) * 1000.0 >= HOME_CONFIG_MAX_AGE_MS
        ):
            self._clear_home_config()
            self._busy = False
            self._active_command = None
            self._active_sequence = None
            self._active_axis_mask = 0
            self._active_started_s = None
            self._command_status = "home_config_stale"
            return
        if now >= self._active_deadline_s:
            if not self._timeout_stop_sent and self.client.connected:
                yield from self._send_stop_async(now=now, timed_out=True)
            else:
                self._clear_after_transport_failure("timeout")
            return

        masks = snapshot.words[
            DIRECT_HOME_CONFIG_BASE_IR:
            DIRECT_HOME_CONFIG_BASE_IR + DIRECT_HOME_CONFIG_WORDS
        ]
        self._home_config_read_pending = None
        valid_words = len(masks) == HOME_CONFIG_WORDS and all(
            type(word) is int and 0 <= word <= 0xFFFF and (word & ~0x0007) == 0
            for word in masks
        )
        if not valid_words or not (masks[1] & (1 << axis)):
            self._clear_home_config()
            self._busy = False
            self._active_command = None
            self._active_sequence = None
            self._active_axis_mask = 0
            self._active_started_s = None
            self._command_status = "home_config_invalid"
            return
        self._store_home_config(masks, axis, sequence, session, command_started_s)
        self._busy = False
        self._active_command = None
        self._active_sequence = None
        self._active_axis_mask = 0
        self._active_started_s = None
        self._command_status = "done"

    def _arm_async(self):
        self._sync_client_session()
        if self._armed:
            raise DirectPsocSafetyError("PSoC controls are already armed")
        self._require_arm_snapshot(self._clock())
        self._arm_in_progress = True
        self._async_arm_confirmed = False
        if not self._sequence_seeded:
            mailbox, _started, _ended = yield from self._read_words(3, MOTION_BASE_HR, 1)
            self._sequence = mailbox[0]
            self._sequence_seeded = True
        safety_snapshot = yield from self._read_full_snapshot(include_ao_commands=False)
        self.snapshot = safety_snapshot
        safety_read_ms = (
            safety_snapshot.safety_fc04_elapsed_ms
            if safety_snapshot.safety_fc04_elapsed_ms is not None
            else safety_snapshot.fc04_elapsed_ms
        )
        self._last_armed_safety_read_ms = safety_read_ms
        self._watchdog_current_fc04_ms = safety_read_ms
        now = self._clock()
        self._require_arm_snapshot(now, require_ao_read_in_snapshot=False)
        if safety_read_ms is None or not math.isfinite(safety_read_ms) or safety_read_ms < 0.0:
            self._command_status = "watchdog_budget"
            raise DirectPsocSafetyError(
                "Cannot arm: armed safety FC04 duration is unavailable; controls remain disarmed"
            )
        use_fc04_keepalive = bool(safety_snapshot.gateway_status & PLC_WATCHDOG_KEEPALIVE_CAPABILITY)
        self._last_heartbeat_s = None
        self._armed_since_s = now
        self._armed = True
        if use_fc04_keepalive:
            self._keepalive_mode = "fc04"
            started_s, completed_s = yield from self._write_single_register(
                PLC_WATCHDOG_KEEPALIVE_HR, PLC_WATCHDOG_KEEPALIVE_ARM
            )
            if completed_s >= started_s + PLC_WATCHDOG_TIMEOUT_MS / 1000.0:
                self.client.close()
                self._clear_after_transport_failure("uncertain")
                raise DirectPsocSafetyError("FC04 keepalive arm reply missed the output watchdog lease")
            self._armed_since_s = started_s
            self._last_heartbeat_s = started_s
            timeout_s = self._keepalive_read_timeout(started_s, self._clock())
            refreshed = yield from self._read_full_snapshot(
                include_ao_commands=False, timeout_s=timeout_s
            )
            if refreshed.received_monotonic_s >= started_s + PLC_WATCHDOG_TIMEOUT_MS / 1000.0:
                self.client.close()
                self._clear_after_transport_failure("uncertain")
                raise DirectPsocSafetyError("First full-map FC04 missed the output watchdog lease")
            self.snapshot = refreshed
            self._last_armed_safety_read_ms = refreshed.fc04_elapsed_ms
            self._watchdog_current_fc04_ms = refreshed.fc04_elapsed_ms
            self._last_heartbeat_s = refreshed.received_monotonic_s - (refreshed.fc04_elapsed_ms or 0.0) / 1000.0
            self._validate_armed_snapshot(refreshed)
            self._async_arm_confirmed = True
        else:
            self._keepalive_mode = "legacy"
            yield from self._send_legacy_heartbeat()
            self._async_arm_confirmed = True
        return (
            f"armed · FC04 connection-bound keepalive ({PLC_WATCHDOG_TIMEOUT_MS} ms lease)"
            if use_fc04_keepalive
            else "armed · legacy HR48 heartbeat"
        )

    def _keepalive_read_timeout(self, lease_reference_s: float, now: float) -> float:
        configured = float(getattr(self.client, "timeout_s", 1.0))
        remaining = lease_reference_s + PLC_WATCHDOG_TIMEOUT_MS / 1000.0 - now - 0.010
        if remaining <= 0.0:
            self.client.close()
            self._clear_after_transport_failure("uncertain")
            raise DirectPsocSafetyError("No output watchdog lease remains for the full-map FC04")
        return min(configured, remaining)

    def _validate_armed_snapshot(self, snapshot: DirectPsocSnapshot) -> None:
        if not snapshot.map_supported or not snapshot.required_motion_data_fresh(self._clock()):
            raise DirectPsocSafetyError("Full-map FC04 is stale or has an incompatible Unit-100 map")
        if snapshot.motion_fault != 0 or snapshot.motion_state == MOTION_FAULT:
            raise DirectPsocSafetyError("PSoC reports a motion fault")
        if snapshot.motion_state not in (MOTION_IDLE, MOTION_DONE):
            raise DirectPsocSafetyError("PSoC motion is active or unknown during arm")

    def _send_legacy_heartbeat(self):
        write_started_s, lease_reference_s = self._begin_watchdog_write(
            "HR48 heartbeat",
            minimum_response_window_ms=self._heartbeat_response_budget_ms,
        )
        self._heartbeat_word = (self._heartbeat_word + 1) & 0xFFFF
        timeout_s = self._heartbeat_timeout(lease_reference_s)
        actual_started_s, completed_s = yield from self._write_single_register(
            PLC_WATCHDOG_HEARTBEAT_HR, self._heartbeat_word, timeout_s
        )
        response_elapsed_ms = max(0.0, (completed_s - actual_started_s) * 1000.0)
        self._ensure_watchdog_write_returned_in_time(
            write_started_s, "HR48 heartbeat", lease_reference_s
        )
        self._heartbeat_response_budget_ms = max(
            self._heartbeat_response_budget_ms,
            response_elapsed_ms + PRE_POLL_HEARTBEAT_RESPONSE_GUARD_MS,
        )
        if not self._watchdog_renewal_fits_safety_read():
            error = self._watchdog_budget_error(
                "HR48 accepted", current_heartbeat_rtt_ms=response_elapsed_ms
            )
            self._clear_after_transport_failure("uncertain")
            raise error
        self._last_heartbeat_rtt_ms = response_elapsed_ms

    def _heartbeat_timeout(self, lease_reference_s: float | None) -> float | None:
        configured = float(getattr(self.client, "timeout_s", 1.0))
        if lease_reference_s is None:
            return configured
        remaining = PLC_WATCHDOG_TIMEOUT_MS / 1000.0 - (self._clock() - lease_reference_s)
        if remaining <= 0.0:
            raise self._watchdog_budget_error("Heartbeat deadline elapsed")
        return min(configured, remaining)

    def _disarm_async(self):
        if self._busy and self._active_command != "stop" and self.client.connected:
            yield from self._send_stop_async(now=self._clock(), timed_out=False)
        snapshot = self.snapshot
        capability_seen = bool(
            snapshot is not None and snapshot.map_supported
            and snapshot.gateway_status & PLC_WATCHDOG_KEEPALIVE_CAPABILITY
        )
        if (
            self.client.connected
            and (self._keepalive_mode == "fc04" or (not self._armed and capability_seen))
        ):
            lease_reference = self._watchdog_reference_s()
            timeout_s = (
                self._heartbeat_timeout(lease_reference)
                if self._armed and lease_reference is not None
                else float(getattr(self.client, "timeout_s", 1.0))
            )
            started_s, completed_s = yield from self._write_single_register(
                PLC_WATCHDOG_KEEPALIVE_HR,
                PLC_WATCHDOG_KEEPALIVE_DISARM,
                timeout_s,
            )
            if self._armed and (
                lease_reference is None
                or completed_s >= lease_reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0
            ):
                self.client.close()
                self._clear_after_transport_failure("uncertain")
                raise DirectPsocSafetyError("Keepalive disarm reply missed the output watchdog lease")
            del started_s
        self._armed = False
        self._armed_since_s = None
        self._last_heartbeat_s = None
        self._last_armed_safety_read_ms = None
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._keepalive_mode = ""
        self._async_arm_confirmed = False
        self._arm_in_progress = False
        return (
            "disarmed · FC04 keepalive released"
            if capability_seen or self._keepalive_mode == "fc04"
            else "disarmed · legacy HR48 heartbeat stopped"
        )

    def _send_stop_async(self, *, now: float, timed_out: bool):
        if timed_out:
            self._log_home_command_timeout(now)
        self._referenced_axis_mask = 0
        self._active_home_calibration_generation = None
        if not self.client.connected:
            raise DirectPsocSafetyError("Cannot send STOP while the PSoC connection is closed")
        if self.snapshot is None or not self.snapshot.map_supported:
            raise DirectPsocSafetyError("STOP requires a previously verified supported Unit-100 map snapshot")
        if self._busy and self._active_command == "stop":
            raise DirectPsocBusyError("A STOP command is already awaiting confirmation")
        if not self._sequence_seeded:
            mailbox, _started, _ended = yield from self._read_words(3, MOTION_BASE_HR, 1)
            self._sequence = mailbox[0]
            self._sequence_seeded = True
        seq = self._next_sequence(self.snapshot.accepted_sequence)
        words = self._base_command_words(
            sequence=seq, command=CMD_STOP, axis_mask=0x0007,
            acceleration=0, speed_rpm=1,
        )
        write_started_s, lease_reference_s = self._begin_watchdog_write("STOP write")
        timeout_s = self._heartbeat_timeout(lease_reference_s) if self._armed else None
        actual_started_s, completed_s = yield from self._write_multiple_registers(
            MOTION_BASE_HR, words, timeout_s
        )
        if self._armed:
            self._confirm_watchdog_write(
                actual_started_s, completed_s, "STOP write", lease_reference_s
            )
        if timed_out and self._armed and self._keepalive_mode == "fc04" and self.client.connected:
            # Release the socket-bound keepalive owner after a timeout STOP.
            # This is a best-effort cleanup FC06, still bounded by the lease.
            disarm_reference = self._watchdog_reference_s()
            disarm_timeout = self._heartbeat_timeout(disarm_reference)
            disarm_started_s, disarm_completed_s = yield from self._write_single_register(
                PLC_WATCHDOG_KEEPALIVE_HR,
                PLC_WATCHDOG_KEEPALIVE_DISARM,
                disarm_timeout,
            )
            if (
                disarm_reference is None
                or disarm_completed_s >= disarm_reference + PLC_WATCHDOG_TIMEOUT_MS / 1000.0
            ):
                self.client.close()
                self._clear_after_transport_failure("uncertain")
                raise DirectPsocSafetyError("Keepalive disarm reply missed the output watchdog lease")
            self._keepalive_mode = ""
            del disarm_started_s
        self._armed = False if timed_out or not self._armed else self._armed
        if not self._armed:
            self._last_heartbeat_s = None
            self._armed_since_s = None
        elif self._keepalive_mode != "fc04":
            self._last_heartbeat_s = actual_started_s
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._active_home_calibration_generation = None
        self._clear_home_config()
        self._active_command = "stop"
        self._active_sequence = seq
        self._active_axis_mask = 0x0007
        self._active_targets = None
        self._active_started_s = actual_started_s
        self._active_deadline_s = actual_started_s + STOP_TIMEOUT_S
        self._timeout_stop_sent = True
        self._timed_out_command = timed_out
        self._busy = True
        self._command_status = "timeout_stopping" if timed_out else "awaiting_acceptance"
        del completed_s
        del write_started_s
        return seq

