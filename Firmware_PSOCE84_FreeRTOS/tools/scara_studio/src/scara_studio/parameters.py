"""Canonical codecs for the retained settings v1 contract.

These values describe a PLC-published snapshot or a local edit candidate. They
do not imply that a PLC accepted, applied, or durably retained the values.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from .fingerprints import calibration_config_from_words, calibration_words
from .protocol import crc32_words, join_u32, split_u32, words_to_bytes

SETTINGS_ENCODING_VERSION = 1
CALIBRATION_WORDS = 56
SETTINGS_PAYLOAD_WORDS = 58
SETTINGS_SNAPSHOT_WORDS = 66
SETTINGS_INPUT_OFFSET = 11584
SETTINGS_CANDIDATE_HOLDING_OFFSET = 160
SETTINGS_SPEED_RPM_MIN = 1
SETTINGS_SPEED_RPM_MAX = 3000
SETTINGS_ACCELERATION_MIN = 1
SETTINGS_ACCELERATION_MAX = 255


def _checked_optional_crc(value: int | None) -> int | None:
    if value is not None and (type(value) is not int or not 0 <= value <= 0xFFFF_FFFF):
        raise ValueError("base_settings_crc32 must be a U32 or None")
    return value


def _is_nonzero_even_generation_u32(value: object) -> bool:
    return (
        type(value) is int
        and 2 <= value <= 0xFFFF_FFFE
        and not value & 1
    )


def _is_nonzero_u32(value: object) -> bool:
    return type(value) is int and 1 <= value <= 0xFFFF_FFFF


def _is_u32(value: object) -> bool:
    return type(value) is int and 0 <= value <= 0xFFFF_FFFF


@dataclass(frozen=True)
class SettingsReadIdentity:
    """Semantic control/runtime identity validated around an FC04 settings read."""

    session_id: int
    program_revision: int
    program_crc32: int
    calibration_fingerprint: int
    tool_fingerprint: int

    def __post_init__(self) -> None:
        if any(
            not _is_u32(value)
            for value in (
                self.session_id,
                self.program_revision,
                self.program_crc32,
                self.calibration_fingerprint,
                self.tool_fingerprint,
            )
        ):
            raise ValueError("Settings read identity fields must be U32 values")

    def matches_live_windows(
        self,
        control: object,
        runtime: object,
        *,
        expected_session_ids: tuple[int, ...] | None = None,
    ) -> bool:
        """Check both current FC04 windows against this read-time identity.

        A transaction may establish a new session after the initial settings
        read. Callers can pass that expected session at the PREPARE boundary;
        all other semantic identity fields remain pinned to the read.
        """
        sessions = (self.session_id,) if expected_session_ids is None else expected_session_ids
        return bool(
            type(sessions) is tuple
            and sessions
            and all(_is_u32(value) for value in sessions)
            and getattr(control, "session_id", None) == getattr(runtime, "session_id", None)
            and getattr(control, "session_id", None) in sessions
            and getattr(control, "active_revision", None) == self.program_revision
            and getattr(runtime, "program_revision", None) == self.program_revision
            and getattr(control, "active_crc32", None) == self.program_crc32
            and getattr(runtime, "image_crc32", None) == self.program_crc32
            and getattr(control, "calibration_fingerprint", None) == self.calibration_fingerprint
            and getattr(runtime, "calibration_fingerprint", None) == self.calibration_fingerprint
            and getattr(control, "tool_fingerprint", None) == self.tool_fingerprint
            and getattr(runtime, "tool_fingerprint", None) == self.tool_fingerprint
        )


@dataclass(frozen=True)
class SettingsCandidate:
    """An editable canonical calibration vector plus speed and acceleration.

    ``base_settings_crc32`` binds an edit to the snapshot it was copied from.
    It is mandatory for a transaction, although an unbound candidate may be
    used as a local draft before it is associated with a fresh PLC snapshot.
    Calibration identity fields (SynchronizedArrival and planner version) are
    retained by the canonical codec and checked against the base snapshot by
    the transaction coordinator.
    """

    calibration: Mapping[str, Any]
    speed_rpm: int
    acceleration: int
    base_settings_crc32: int | None = None
    _calibration_words: tuple[int, ...] = field(init=False, repr=False, compare=True)

    def __post_init__(self) -> None:
        words = calibration_words(self.calibration)
        # The decoder performs both canonical reserved-field and controller
        # domain validation, including signed offsets and range ordering.
        normalized = calibration_config_from_words(words)
        if type(self.speed_rpm) is not int or not SETTINGS_SPEED_RPM_MIN <= self.speed_rpm <= SETTINGS_SPEED_RPM_MAX:
            raise ValueError("speed_rpm must be an integer in 1..3000")
        if type(self.acceleration) is not int or not SETTINGS_ACCELERATION_MIN <= self.acceleration <= SETTINGS_ACCELERATION_MAX:
            raise ValueError("acceleration must be an integer in 1..255")
        normalized["home_offset_counts"] = tuple(normalized["home_offset_counts"])
        object.__setattr__(self, "calibration", MappingProxyType(normalized))
        object.__setattr__(self, "_calibration_words", words)
        object.__setattr__(self, "base_settings_crc32", _checked_optional_crc(self.base_settings_crc32))

    @classmethod
    def from_words(
        cls,
        source: Sequence[int],
        *,
        base_settings_crc32: int | None = None,
    ) -> SettingsCandidate:
        words = tuple(source)
        words_to_bytes(words)
        if len(words) != SETTINGS_PAYLOAD_WORDS:
            raise ValueError("Settings candidate must be exactly 58 WORDs")
        return cls(
            calibration=calibration_config_from_words(words[:CALIBRATION_WORDS]),
            speed_rpm=words[56],
            acceleration=words[57],
            base_settings_crc32=base_settings_crc32,
        )

    @classmethod
    def from_snapshot(
        cls,
        snapshot: SettingsSnapshot,
        *,
        calibration: Mapping[str, Any] | None = None,
        speed_rpm: int | None = None,
        acceleration: int | None = None,
    ) -> SettingsCandidate:
        """Copy the snapshot and optionally replace editable parameter groups."""
        if not isinstance(snapshot, SettingsSnapshot):
            raise TypeError("snapshot must be a SettingsSnapshot")
        base = snapshot.parameters
        return cls(
            calibration=base.calibration if calibration is None else calibration,
            speed_rpm=base.speed_rpm if speed_rpm is None else speed_rpm,
            acceleration=base.acceleration if acceleration is None else acceleration,
            base_settings_crc32=snapshot.settings_crc32,
        )

    @property
    def calibration_words(self) -> tuple[int, ...]:
        return self._calibration_words

    def to_words(self) -> tuple[int, ...]:
        """Return the exact 58-WORD payload covered by the settings CRC."""
        return (*self._calibration_words, self.speed_rpm, self.acceleration)


@dataclass(frozen=True)
class SettingsSnapshot:
    """Validated PLC settings image with its local observation time."""

    generation: int
    boot_id: int
    settings_crc32: int
    parameters: SettingsCandidate
    received_monotonic_s: float | None = None
    control_generation: int | None = None
    runtime_generation: int | None = None
    control_boot_id: int | None = None
    runtime_boot_id: int | None = None
    read_identity: SettingsReadIdentity | None = None
    prototype_read_only: bool = False

    def __post_init__(self) -> None:
        if not _is_nonzero_even_generation_u32(self.generation):
            raise ValueError("Settings snapshot generation must be a nonzero even U32")
        if type(self.prototype_read_only) is not bool:
            raise ValueError("prototype_read_only must be a bool")
        if self.prototype_read_only:
            if type(self.boot_id) is not int or self.boot_id != 0:
                raise ValueError("Prototype settings snapshot requires a zero PLC boot ID")
        elif type(self.boot_id) is not int or not 1 <= self.boot_id <= 0xFFFF_FFFF:
            raise ValueError("Settings snapshot requires a nonzero PLC boot ID")
        if type(self.settings_crc32) is not int or not 0 <= self.settings_crc32 <= 0xFFFF_FFFF:
            raise ValueError("Settings CRC must be a U32")
        if not isinstance(self.parameters, SettingsCandidate):
            raise TypeError("parameters must be a SettingsCandidate")
        if crc32_words(self.parameters.to_words()) != self.settings_crc32:
            raise ValueError("Settings payload/scoped CRC mismatch")
        if self.parameters.base_settings_crc32 != self.settings_crc32:
            raise ValueError("Settings parameters are not bound to their snapshot CRC")
        if self.received_monotonic_s is not None and (
            type(self.received_monotonic_s) not in (int, float)
            or not math.isfinite(self.received_monotonic_s)
        ):
            raise ValueError("Settings snapshot receipt time must be finite")

        if self.control_generation is not None and not _is_nonzero_even_generation_u32(
            self.control_generation
        ):
            raise ValueError("Control snapshot generation must be a nonzero even U32")
        if self.runtime_generation is not None and not _is_nonzero_even_generation_u32(
            self.runtime_generation
        ):
            raise ValueError("Runtime snapshot generation must be a nonzero even U32")
        evidence = (
            self.control_generation,
            self.runtime_generation,
            self.control_boot_id,
            self.runtime_boot_id,
            self.read_identity,
        )
        if self.prototype_read_only and any(value is not None for value in evidence):
            raise ValueError("Prototype settings snapshot cannot include control/runtime identity evidence")
        if any(value is not None for value in evidence):
            if any(value is None for value in evidence):
                raise ValueError("Settings snapshot control/runtime evidence must be complete")
            if (
                not _is_nonzero_u32(self.control_boot_id)
                or not _is_nonzero_u32(self.runtime_boot_id)
                or self.control_boot_id != self.boot_id
                or self.runtime_boot_id != self.boot_id
            ):
                raise ValueError("Settings snapshot control/runtime boot IDs mismatch")
            if not isinstance(self.read_identity, SettingsReadIdentity):
                raise ValueError("Settings snapshot control/runtime identity evidence is incomplete")
            if self.read_identity.calibration_fingerprint != crc32_words(
                self.parameters.calibration_words
            ):
                raise ValueError("Settings snapshot read identity does not match its calibration payload")

    @property
    def is_control_runtime_coherent(self) -> bool:
        return (
            not self.prototype_read_only
            and _is_nonzero_even_generation_u32(self.control_generation)
            and _is_nonzero_even_generation_u32(self.runtime_generation)
            and _is_nonzero_u32(self.boot_id)
            and self.control_boot_id == self.boot_id
            and self.runtime_boot_id == self.boot_id
            and isinstance(self.read_identity, SettingsReadIdentity)
        )

    def matches_live_identity(
        self,
        control: object,
        runtime: object,
        *,
        expected_session_ids: tuple[int, ...] | None = None,
    ) -> bool:
        """Fail closed unless both live windows still match the read identity."""
        identity = self.read_identity
        if not self.is_control_runtime_coherent or identity is None:
            return False
        try:
            return bool(
                getattr(control, "boot_id", None)
                == getattr(runtime, "boot_id", None)
                == self.boot_id
                and identity.matches_live_windows(
                    control,
                    runtime,
                    expected_session_ids=expected_session_ids,
                )
            )
        except (AttributeError, TypeError, ValueError):
            return False

    @classmethod
    def from_words(
        cls,
        source: Sequence[int],
        *,
        received_monotonic_s: float | None = None,
        control_generation: int | None = None,
        runtime_generation: int | None = None,
        control_boot_id: int | None = None,
        runtime_boot_id: int | None = None,
        read_identity: SettingsReadIdentity | None = None,
        prototype_read_only: bool = False,
    ) -> SettingsSnapshot:
        if type(prototype_read_only) is not bool:
            raise ValueError("prototype_read_only must be a bool")
        words = tuple(source)
        words_to_bytes(words)
        if len(words) != SETTINGS_SNAPSHOT_WORDS:
            raise ValueError("Settings snapshot must be exactly 66 WORDs")
        start_generation = join_u32(words[0], words[1])
        end_generation = join_u32(words[64], words[65])
        if start_generation == 0 or start_generation & 1:
            raise ValueError("Settings snapshot generation is zero or odd/in progress")
        if start_generation != end_generation:
            raise ValueError("Settings snapshot generation markers mismatch")
        boot_id = join_u32(words[2], words[3])
        if boot_id == 0:
            if not prototype_read_only:
                raise ValueError("Settings snapshot requires a nonzero PLC boot ID")
        elif prototype_read_only:
            raise ValueError("Prototype settings snapshot requires a zero PLC boot ID")
        settings_crc = join_u32(words[4], words[5])
        payload = words[6:64]
        if crc32_words(payload) != settings_crc:
            raise ValueError("Settings payload/scoped CRC mismatch")
        parameters = SettingsCandidate.from_words(
            payload,
            base_settings_crc32=settings_crc,
        )
        return cls(
            generation=start_generation,
            boot_id=boot_id,
            settings_crc32=settings_crc,
            parameters=parameters,
            received_monotonic_s=received_monotonic_s,
            control_generation=control_generation,
            runtime_generation=runtime_generation,
            control_boot_id=control_boot_id,
            runtime_boot_id=runtime_boot_id,
            read_identity=read_identity,
            prototype_read_only=prototype_read_only,
        )

    def to_snapshot_words(self) -> tuple[int, ...]:
        """Encode a complete guarded FC04 image for fixtures and model tests."""
        marker = split_u32(self.generation)
        crc = crc32_words(self.parameters.to_words())
        if crc != self.settings_crc32:
            raise ValueError("Settings payload/scoped CRC mismatch")
        return (
            *marker,
            *split_u32(self.boot_id),
            *split_u32(self.settings_crc32),
            *self.parameters.to_words(),
            *marker,
        )

