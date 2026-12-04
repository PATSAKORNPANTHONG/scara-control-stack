"""Read-only decoder and service for the legacy 112-WORD SCARA status image.

The legacy image is published by the existing Local HMI PLC program. It has
no generation counter, so a single Modbus read is best-effort and must not be
described as an atomic/coherent snapshot. This module intentionally exposes
no command or register-write operation.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from .protocol import join_i32, join_u32, words_to_bytes

LEGACY_STATUS_MAGIC = 0x5343
LEGACY_STATUS_VERSION = 2
LEGACY_STATUS_WORDS = 112
LEGACY_MAP_VERSION_WITH_QUALITY = 5
LEGACY_SENSOR_STALE_AFTER_MS = 500
LEGACY_MODBUS_TCP_PORT = 1502
LEGACY_MODBUS_UNIT_ID = 1


class LegacyTelemetryError(RuntimeError):
    """Legacy status image is unavailable or incompatible."""


@dataclass(frozen=True)
class AxisTelemetry:
    actual_counts: int
    target_counts: int
    speed_rpm: int
    drive_status: int


@dataclass(frozen=True)
class ChannelQuality:
    """Quality flags and age, with unknown kept distinct from false."""

    status_word: int
    sample_age_ms: int | None
    available: bool

    @property
    def valid(self) -> bool | None:
        return bool(self.status_word & 0x0001) if self.available else None

    @property
    def over_range(self) -> bool | None:
        return bool(self.status_word & 0x0002) if self.available else None

    @property
    def calibrated(self) -> bool | None:
        return bool(self.status_word & 0x0004) if self.available else None

    @property
    def stale(self) -> bool | None:
        if not self.available:
            return None
        # A publisher may leave the explicit stale bit clear while a sample
        # ages out. The Unit-100 consumers use the strict <500 ms freshness
        # gate, so the read-only UI must apply the same rule independently.
        return bool(self.status_word & 0x0008) or (
            self.sample_age_ms is not None
            and self.sample_age_ms >= LEGACY_SENSOR_STALE_AFTER_MS
        )


@dataclass(frozen=True)
class InaTelemetry:
    current_ma: float
    bus_voltage_v: float
    power_mw: float
    quality: ChannelQuality
    conversion_mask: int


@dataclass(frozen=True)
class LegacyTelemetrySnapshot:
    received_monotonic_s: float
    state: int
    fault_word: int
    online_mask: int
    sequence: int
    accepted_sequence: int
    controller_reject_reason: int
    axes: tuple[AxisTelemetry, AxisTelemetry, AxisTelemetry]
    homed_mask: int
    released_mask: int
    home_phase: int
    home_config_valid_mask: int
    home_no_limit_mask: int
    digital_inputs: int
    digital_outputs: int
    io_ready_mask: int
    ai_raw: tuple[int, int, int, int]
    ai_engineering: tuple[int, int, int, int]
    ai_quality: tuple[ChannelQuality, ChannelQuality, ChannelQuality, ChannelQuality]
    ao_command: tuple[int, int, int, int]
    ao_applied: tuple[int, int, int, int]
    ao_quality: tuple[ChannelQuality, ChannelQuality, ChannelQuality, ChannelQuality]
    ina: tuple[InaTelemetry, InaTelemetry, InaTelemetry]
    gateway_map_version: int
    gateway_status: int
    plc_command_age_ms: int
    snapshot_atomic: bool = False

    @property
    def quality_metadata_available(self) -> bool:
        return self.gateway_map_version >= LEGACY_MAP_VERSION_WITH_QUALITY


def decode_legacy_telemetry(
    source: Sequence[int], *, received_monotonic_s: float | None = None
) -> LegacyTelemetrySnapshot:
    """Decode exactly one legacy v2 FC04 image using the PLC ST field map."""
    if len(source) != LEGACY_STATUS_WORDS:
        raise LegacyTelemetryError(
            f"Legacy status image must contain exactly {LEGACY_STATUS_WORDS} WORDs"
        )
    try:
        words_to_bytes(source)
    except (TypeError, ValueError) as exc:
        raise LegacyTelemetryError(f"Legacy status image contains an invalid WORD: {exc}") from exc
    if source[0] != LEGACY_STATUS_MAGIC or source[1] != LEGACY_STATUS_VERSION:
        raise LegacyTelemetryError("CODESYS legacy status map/version mismatch")

    # The Local HMI publisher copies the 32-word gateway status window into
    # GuiStatus[88..111]. Map version v5 introduced per-channel quality/age.
    gateway_map_version = source[109]
    quality_available = gateway_map_version >= LEGACY_MAP_VERSION_WITH_QUALITY

    def quality(status_offset: int, age_offset: int | None = None) -> ChannelQuality:
        return ChannelQuality(
            status_word=source[status_offset],
            sample_age_ms=(source[age_offset] if quality_available and age_offset is not None else None),
            available=quality_available,
        )

    axes = tuple(
        AxisTelemetry(
            actual_counts=join_i32(source[10 + axis * 2], source[11 + axis * 2]),
            target_counts=join_i32(source[16 + axis * 2], source[17 + axis * 2]),
            speed_rpm=source[22 + axis] - 0x10000 if source[22 + axis] & 0x8000 else source[22 + axis],
            drive_status=source[25 + axis],
        )
        for axis in range(3)
    )

    # AI engineering channels 1–2 are unsigned mV; 3–4 are signed mA×1000.
    ai_engineering = (
        join_u32(source[72], source[73]),
        join_u32(source[74], source[75]),
        join_i32(source[76], source[77]),
        join_i32(source[78], source[79]),
    )
    ao_applied = tuple(join_u32(source[80 + axis * 2], source[81 + axis * 2]) for axis in range(4))
    ina = tuple(
        InaTelemetry(
            current_ma=join_i32(source[57 + axis * 2], source[58 + axis * 2]) / 1000.0,
            bus_voltage_v=source[63 + axis] / 1000.0,
            power_mw=join_u32(source[66 + axis * 2], source[67 + axis * 2]) / 1000.0,
            quality=quality(92 + axis, 106 + axis),
            conversion_mask=source[95 + axis],
        )
        for axis in range(3)
    )
    ai_quality = tuple(quality(88 + channel, 102 + channel) for channel in range(4))
    ao_quality = tuple(quality(98 + channel) for channel in range(4))

    return LegacyTelemetrySnapshot(
        received_monotonic_s=time.monotonic() if received_monotonic_s is None else received_monotonic_s,
        state=source[4],
        fault_word=source[5],
        online_mask=source[6],
        sequence=source[8],
        accepted_sequence=source[2],
        controller_reject_reason=source[42],
        axes=axes,  # type: ignore[arg-type] -- fixed three-axis wire image
        homed_mask=source[28],
        released_mask=source[29],
        home_phase=source[30],
        home_config_valid_mask=source[31],
        home_no_limit_mask=source[32],
        digital_inputs=source[33],
        digital_outputs=source[34],
        io_ready_mask=source[35],
        ai_raw=tuple(source[48:52]),  # type: ignore[arg-type] -- fixed four-channel wire image
        ai_engineering=ai_engineering,
        ai_quality=ai_quality,  # type: ignore[arg-type] -- fixed four-channel wire image
        ao_command=tuple(source[52:56]),  # type: ignore[arg-type] -- fixed four-channel wire image
        ao_applied=ao_applied,  # type: ignore[arg-type] -- fixed four-channel wire image
        ao_quality=ao_quality,  # type: ignore[arg-type] -- fixed four-channel wire image
        ina=ina,  # type: ignore[arg-type] -- fixed three-channel wire image
        gateway_map_version=gateway_map_version,
        gateway_status=source[110],
        plc_command_age_ms=source[111],
    )


class LegacyStatusTransport(Protocol):
    """Narrow FC04-only transport required by the legacy telemetry service."""

    def connect(self) -> None: ...

    def close(self) -> None: ...

    def read_input_registers(self, offset: int, count: int) -> tuple[int, ...]: ...


class ReadOnlyLegacyTelemetry:
    """Explicitly connected, FC04-only access to the legacy status image."""

    def __init__(self, transport: LegacyStatusTransport, *, clock=time.monotonic) -> None:
        self._transport = transport
        self._clock = clock
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def connect(self) -> LegacyTelemetrySnapshot:
        if self._connected:
            return self.poll()
        try:
            self._transport.connect()
            self._connected = True
            return self.poll()
        except Exception:
            self.close()
            raise

    def poll(self) -> LegacyTelemetrySnapshot:
        if not self._connected:
            raise LegacyTelemetryError("Legacy monitor is disconnected; connect explicitly first")
        try:
            words = self._transport.read_input_registers(0, LEGACY_STATUS_WORDS)
            return decode_legacy_telemetry(words, received_monotonic_s=self._clock())
        except LegacyTelemetryError:
            raise
        except Exception as exc:
            raise LegacyTelemetryError(f"Legacy read-only telemetry poll failed: {exc}") from exc

    def close(self) -> None:
        try:
            self._transport.close()
        finally:
            self._connected = False
