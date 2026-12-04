"""Frozen FC16 payload-tag register image shared by Studio command paths."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from enum import IntEnum
from typing import TypeAlias

PAYLOAD_TAG_BASE_HR = 128
PAYLOAD_TAG_WORD_COUNT = 12
PAYLOAD_TAG_SCHEMA_VERSION = 1
PAYLOAD_TAG_MAX_REVISION = 0xFFFF
PAYLOAD_TAG_MAX_U32 = 0xFFFF_FFFF
PAYLOAD_TAG_MAX_MASS_MG = 1_000_000_000
PAYLOAD_TAG_MASS_KNOWN_FLAG = 0x0001
PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG = 0x0002
PAYLOAD_TAG_INFERENCE_FLAG = 0x0004
PAYLOAD_TAG_KNOWN_FLAGS = (
    PAYLOAD_TAG_MASS_KNOWN_FLAG
    | PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG
    | PAYLOAD_TAG_INFERENCE_FLAG
)


class PayloadTagPhase(IntEnum):
    """Lifecycle phase values in holding register 134."""

    CLEAR = 0
    PICKING = 1
    LIFTING = 2
    FINISHED = 3
    ABORTED = 4


_PHASES_BY_NAME = {
    "clear": PayloadTagPhase.CLEAR,
    "picking": PayloadTagPhase.PICKING,
    "lifting": PayloadTagPhase.LIFTING,
    "finished": PayloadTagPhase.FINISHED,
    "aborted": PayloadTagPhase.ABORTED,
}
PayloadTagWords: TypeAlias = tuple[int, ...]


def mass_grams_to_milligrams(mass_g: int | float | Decimal | None) -> int | None:
    """Convert grams to whole milligrams without silently rounding precision.

    ``None`` remains unavailable. The wire format separately carries the
    ``mass_known`` flag, so callers must not turn an unavailable value into 0.
    """

    if mass_g is None:
        return None
    if type(mass_g) not in (int, float, Decimal):
        raise ValueError("Payload mass must be a finite numeric value in grams")
    try:
        grams = Decimal(str(mass_g))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Payload mass must be a finite numeric value in grams") from exc
    if not grams.is_finite() or grams < 0:
        raise ValueError("Payload mass must be finite and nonnegative")
    milligrams = grams * 1000
    if milligrams != milligrams.to_integral_value():
        raise ValueError("Payload mass must not exceed milligram precision")
    result = int(milligrams)
    if result > PAYLOAD_TAG_MAX_MASS_MG:
        raise ValueError(
            f"Payload mass must be at most {PAYLOAD_TAG_MAX_MASS_MG} mg"
        )
    return result


def _phase_value(phase: str | int) -> PayloadTagPhase:
    if isinstance(phase, PayloadTagPhase):
        return phase
    if type(phase) is str:
        value = _PHASES_BY_NAME.get(phase.strip().lower())
        if value is not None:
            return value
        raise ValueError("Payload tag phase must be clear, picking, lifting, finished, or aborted")
    if type(phase) is int:
        try:
            return PayloadTagPhase(phase)
        except ValueError as exc:
            raise ValueError("Payload tag phase must be an integer from 0 through 4") from exc
    raise ValueError("Payload tag phase must be a phase name or integer from 0 through 4")


def encode_payload_tag(
    phase: str | int,
    *,
    revision: int,
    session_id: int,
    trial_id: int,
    mass_g: int | float | Decimal | None,
    mass_known: bool,
    capture_move_z: bool = False,
    payload_inference: bool = False,
) -> tuple[int, ...]:
    """Encode the exact schema-v1 HR128..HR139 image for one tag action."""

    phase_value = _phase_value(phase)
    if type(revision) is not int or not 1 <= revision <= PAYLOAD_TAG_MAX_REVISION:
        raise ValueError("Payload tag revision must be a WORD from 1 through 65535")
    if type(session_id) is not int or not 0 <= session_id <= PAYLOAD_TAG_MAX_U32:
        raise ValueError("Payload tag session_id must be an unsigned 32-bit integer")
    if type(trial_id) is not int or not 0 <= trial_id <= PAYLOAD_TAG_MAX_U32:
        raise ValueError("Payload tag trial_id must be an unsigned 32-bit integer")
    if type(mass_known) is not bool:
        raise ValueError("Payload tag mass_known must be bool")
    if type(capture_move_z) is not bool:
        raise ValueError("Payload tag capture_move_z must be bool")
    if type(payload_inference) is not bool:
        raise ValueError("Payload tag payload_inference must be bool")
    if capture_move_z and phase_value is not PayloadTagPhase.PICKING:
        raise ValueError("Payload tag capture_move_z is allowed only for the Picking phase")
    if payload_inference and (
        phase_value is not PayloadTagPhase.PICKING or not capture_move_z
    ):
        raise ValueError(
            "Payload inference requires the Picking phase and capture_move_z flag"
        )

    converted_mass = mass_grams_to_milligrams(mass_g)
    if converted_mass is None:
        if mass_known:
            raise ValueError("Payload mass is required when mass_known is true")
        mass_mg = 0
    else:
        mass_mg = converted_mass
    if not mass_known and mass_mg != 0:
        raise ValueError("Unknown payload mass must be encoded as zero milligrams")

    if phase_value is PayloadTagPhase.CLEAR:
        if session_id != 0 or trial_id != 0 or mass_known or mass_mg != 0:
            raise ValueError("Clear payload tag must have zero identities, flags, and mass")
    elif session_id == 0 or trial_id == 0:
        raise ValueError("Active payload tag phases require nonzero session_id and trial_id")

    flags = (PAYLOAD_TAG_MASS_KNOWN_FLAG if mass_known else 0) | (
        PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG if capture_move_z else 0
    ) | (
        PAYLOAD_TAG_INFERENCE_FLAG if payload_inference else 0
    )
    words = (
        PAYLOAD_TAG_SCHEMA_VERSION,
        revision,
        (session_id >> 16) & 0xFFFF,
        session_id & 0xFFFF,
        (trial_id >> 16) & 0xFFFF,
        trial_id & 0xFFFF,
        int(phase_value),
        flags,
        (mass_mg >> 16) & 0xFFFF,
        mass_mg & 0xFFFF,
        0,
        0,
    )
    return validate_payload_tag_words(words)


def validate_payload_tag_words(words: object) -> tuple[int, ...]:
    """Validate and return an immutable 12-WORD tag image."""

    if type(words) is not tuple or len(words) != PAYLOAD_TAG_WORD_COUNT:
        raise ValueError("Payload tag must be exactly twelve immutable WORDs")
    if any(type(word) is not int or not 0 <= word <= 0xFFFF for word in words):
        raise ValueError("Payload tag words must be unsigned 16-bit integers")
    if words[0] != PAYLOAD_TAG_SCHEMA_VERSION:
        raise ValueError("Payload tag schema version must be 1")
    if not 1 <= words[1] <= PAYLOAD_TAG_MAX_REVISION:
        raise ValueError("Payload tag revision must be nonzero")
    try:
        phase = PayloadTagPhase(words[6])
    except ValueError as exc:
        raise ValueError("Payload tag phase must be from 0 through 4") from exc
    flags = words[7]
    if flags & ~PAYLOAD_TAG_KNOWN_FLAGS:
        raise ValueError("Payload tag contains unsupported flags")
    if words[10:] != (0, 0):
        raise ValueError("Payload tag reserved words must be zero")

    session_id = (words[2] << 16) | words[3]
    trial_id = (words[4] << 16) | words[5]
    mass_mg = (words[8] << 16) | words[9]
    mass_known = bool(flags & PAYLOAD_TAG_MASS_KNOWN_FLAG)
    capture_next_z = bool(flags & PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG)
    inference_requested = bool(flags & PAYLOAD_TAG_INFERENCE_FLAG)
    if capture_next_z and phase is not PayloadTagPhase.PICKING:
        raise ValueError("Capture-next-Z flag is allowed only for the Picking phase")
    if inference_requested and (phase is not PayloadTagPhase.PICKING or not capture_next_z):
        raise ValueError("Payload inference requires a Picking capture-next-Z tag")
    if mass_mg > PAYLOAD_TAG_MAX_MASS_MG:
        raise ValueError("Payload tag mass exceeds the 1,000,000,000 mg limit")
    if phase is PayloadTagPhase.CLEAR:
        if session_id or trial_id or flags or mass_mg:
            raise ValueError("Clear payload tag must have zero identities, flags, and mass")
    elif not session_id or not trial_id:
        raise ValueError("Active payload tag phases require nonzero session and trial IDs")
    if not mass_known and mass_mg != 0:
        raise ValueError("Unknown payload mass must be encoded as zero milligrams")
    return words


__all__ = [
    "PAYLOAD_TAG_BASE_HR",
    "PAYLOAD_TAG_WORD_COUNT",
    "PAYLOAD_TAG_SCHEMA_VERSION",
    "PAYLOAD_TAG_MAX_REVISION",
    "PAYLOAD_TAG_MAX_U32",
    "PAYLOAD_TAG_MAX_MASS_MG",
    "PAYLOAD_TAG_MASS_KNOWN_FLAG",
    "PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG",
    "PAYLOAD_TAG_INFERENCE_FLAG",
    "PAYLOAD_TAG_KNOWN_FLAGS",
    "PayloadTagPhase",
    "PayloadTagWords",
    "encode_payload_tag",
    "mass_grams_to_milligrams",
    "validate_payload_tag_words",
]
