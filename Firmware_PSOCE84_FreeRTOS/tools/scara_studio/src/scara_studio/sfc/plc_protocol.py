"""Pure, immutable codecs for the candidate PLC SFC OPC UA V1 contract.

This module only encodes and validates fixed WORD arrays. It performs no OPC UA
I/O and cannot establish PLC ownership or authorize chart execution.
"""

from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass
from typing import Iterable

from .plc_image import MAX_IMAGE_WORDS

REQUEST_WORDS = 192
FRAME_WORDS = 96
REQUEST_MAGIC = 0x5347
FRAME_MAGIC = 0x5348
INTERFACE_VERSION = 1
INTERFACE_SIGNATURE = "SCARA_STUDIO_OPCUA_SFC_V1"
REQUEST_CRC_WORD_OFFSET = 38
CHUNK_WORDS = 128
MAX_TRANSFER_WORDS = 4768
UINT16_MAX = 0xFFFF
UINT32_MAX = 0xFFFF_FFFF
UINT64_MAX = 0xFFFF_FFFF_FFFF_FFFF

OP_ACQUIRE = 1
OP_RELEASE = 2
OP_BEGIN = 3
OP_CHUNK = 4
OP_COMMIT = 5
OP_ABORT = 6
OP_RUN = 7
OP_RESET_CHART = 8
OP_SETUP = 9

SETUP_ARM = 3
SETUP_DISARM = 4
SETUP_ENABLE = 5
SETUP_DISABLE = 6
SETUP_RESET_FAULT = 8
SETUP_HOME = 10
SETUP_HOME_OFFSET = 11
SETUP_READ_HOME_CONFIG = 12
SETUP_OPERATIONS = frozenset((3, 4, 5, 6, 8, 10, 11, 12))

RESULT_IDLE = 0
RESULT_ACCEPTED = 1
RESULT_SUCCEEDED = 2
RESULT_REJECTED = 3
RESULT_UNKNOWN = 4

TRANSITION_FALSE = 0
TRANSITION_TRUE = 1
TRANSITION_PENDING = 2
TRANSITION_UNAVAILABLE = 3
TRANSITION_EXPIRED = 4
TRANSITION_INELIGIBLE = 5

FLAG_COMMISSIONED = 1 << 0
FLAG_SESSION_ACTIVE = 1 << 1
FLAG_ARMED = 1 << 2
FLAG_CONTROLLER_ENABLED = 1 << 3
FLAG_UPLOAD_BUSY = 1 << 4
FLAG_STOP_UNRESOLVED = 1 << 5
FLAG_PIPELINE_COHERENT = 1 << 6
FRAME_FLAGS_MASK = 0x7F


class SfcPlcProtocolError(ValueError):
    """A value or WORD array violates the frozen SFC OPC UA V1 contract."""


def validate_interface_signature(value: object) -> str:
    """Validate the separately read OPC UA InterfaceSignature scalar."""
    if type(value) is not str or value != INTERFACE_SIGNATURE:
        raise SfcPlcProtocolError("SFC OPC UA interface signature mismatch")
    return value


def _u16(value: int, label: str) -> int:
    if type(value) is not int or not 0 <= value <= UINT16_MAX:
        raise SfcPlcProtocolError(f"{label} must be an unsigned WORD")
    return value


def _u32(value: int, label: str, *, nonzero: bool = False) -> int:
    if type(value) is not int or not (1 if nonzero else 0) <= value <= UINT32_MAX:
        raise SfcPlcProtocolError(f"{label} must be a {'nonzero ' if nonzero else ''}UDINT")
    return value


def _dint(value: int, label: str) -> int:
    if type(value) is not int or not -(1 << 31) <= value < (1 << 31):
        raise SfcPlcProtocolError(f"{label} must be a signed DINT")
    return value


def _put_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & UINT16_MAX
    words[offset + 1] = value & UINT16_MAX


def _read_u32(words: tuple[int, ...], offset: int) -> int:
    return (words[offset] << 16) | words[offset + 1]


def _put_u64(words: list[int], offset: int, value: int) -> None:
    words[offset:offset + 4] = [
        (value >> 48) & UINT16_MAX,
        (value >> 32) & UINT16_MAX,
        (value >> 16) & UINT16_MAX,
        value & UINT16_MAX,
    ]


def _read_u64(words: tuple[int, ...], offset: int) -> int:
    return (words[offset] << 48) | (words[offset + 1] << 32) | (words[offset + 2] << 16) | words[offset + 3]


def _put_dint(words: list[int], offset: int, value: int) -> None:
    _put_u32(words, offset, value & UINT32_MAX)


def _read_dint(words: tuple[int, ...], offset: int) -> int:
    value = _read_u32(words, offset)
    return value - 0x1_0000_0000 if value & 0x8000_0000 else value


def _crc32_request(words: tuple[int, ...] | list[int]) -> int:
    values = list(words)
    values[REQUEST_CRC_WORD_OFFSET:REQUEST_CRC_WORD_OFFSET + 2] = (0, 0)
    return zlib.crc32(struct.pack(f">{REQUEST_WORDS}H", *values)) & UINT32_MAX


def _word_tuple(source: Iterable[int], width: int, label: str) -> tuple[int, ...]:
    try:
        words = tuple(source)
    except TypeError as exc:
        raise SfcPlcProtocolError(f"{label} must be a {width}-WORD array") from exc
    if len(words) != width:
        raise SfcPlcProtocolError(f"{label} must contain exactly {width} WORDs")
    if any(type(word) is not int or not 0 <= word <= UINT16_MAX for word in words):
        raise SfcPlcProtocolError(f"{label} contains a non-WORD value")
    return words


def _three_words(values: tuple[int, int, int], label: str, *, signed: bool = False) -> None:
    if type(values) is not tuple or len(values) != 3:
        raise SfcPlcProtocolError(f"{label} must be an immutable tuple of three values")
    validate = _dint if signed else _u16
    for index, value in enumerate(values):
        validate(value, f"{label}[{index}]")


def _empty_setup_payload(request: SfcPlcRequest) -> bool:
    return (
        request.axis_mask == 0
        and request.acceleration == 0
        and request.timeout_ms == 0
        and request.targets == (0, 0, 0)
        and request.rpm == (0, 0, 0)
    )


@dataclass(frozen=True, slots=True)
class SfcPlcRequest:
    """Named values for one complete immutable Request[0..191] payload."""

    plc_boot_id: int
    session_id: int
    request_id: int
    operation: int
    setup_operation: int = 0
    transfer_id: int = 0
    run_id: int = 0
    image_word_count: int = 0
    image_crc32: int = 0
    chunk_offset: int = 0
    chunk_words: tuple[int, ...] = ()
    axis_mask: int = 0
    acceleration: int = 0
    timeout_ms: int = 0
    targets: tuple[int, int, int] = (0, 0, 0)
    rpm: tuple[int, int, int] = (0, 0, 0)
    acquire_challenge: int = 0
    expected_source_sha256: str | None = None
    expected_revision: int = 0
    expected_image_crc32: int = 0

    def __post_init__(self) -> None:
        _u32(self.plc_boot_id, "PLC boot ID", nonzero=True)
        _u32(self.session_id, "Session ID")
        _u32(self.request_id, "Request ID", nonzero=True)
        if type(self.operation) is not int or self.operation not in range(OP_ACQUIRE, OP_SETUP + 1):
            raise SfcPlcProtocolError("Operation must be one of the SFC V1 operations 1..9")
        _u16(self.setup_operation, "Setup suboperation")
        _u32(self.transfer_id, "Transfer ID")
        _u32(self.run_id, "Run ID")
        _u32(self.image_word_count, "Image WORD count")
        _u32(self.image_crc32, "Image CRC32")
        _u16(self.chunk_offset, "Chunk offset")
        if type(self.chunk_words) is not tuple:
            raise SfcPlcProtocolError("Chunk data must be an immutable tuple")
        if len(self.chunk_words) > CHUNK_WORDS:
            raise SfcPlcProtocolError(f"Chunk cannot exceed {CHUNK_WORDS} WORDs")
        for index, word in enumerate(self.chunk_words):
            _u16(word, f"Chunk WORD {index}")
        _u16(self.axis_mask, "Setup axis mask")
        _u16(self.acceleration, "Setup acceleration")
        _u32(self.timeout_ms, "Setup timeout")
        _three_words(self.targets, "Setup targets", signed=True)
        _three_words(self.rpm, "Setup RPM values")
        if type(self.acquire_challenge) is not int or not 0 <= self.acquire_challenge <= UINT64_MAX:
            raise SfcPlcProtocolError("ACQUIRE challenge must be a UINT64")
        _u32(self.expected_revision, "Expected image revision")
        _u32(self.expected_image_crc32, "Expected image CRC32")

        if self.operation == OP_ACQUIRE:
            if self.session_id != 0:
                raise SfcPlcProtocolError("ACQUIRE must use session ID zero")
            if not self.acquire_challenge or self.acquire_challenge >> 32 != self.plc_boot_id or not (self.acquire_challenge & UINT32_MAX):
                raise SfcPlcProtocolError("ACQUIRE challenge must match boot and have a nonzero counter")
            if not _empty_setup_payload(self) or any((self.setup_operation, self.transfer_id, self.run_id,
                    self.image_word_count, self.image_crc32, self.chunk_offset, len(self.chunk_words),
                    self.expected_revision, self.expected_image_crc32)) or self.expected_source_sha256 is not None:
                raise SfcPlcProtocolError("ACQUIRE contains fields reserved for another operation")
        else:
            if self.operation == OP_RESET_CHART:
                if self.session_id != 0:
                    raise SfcPlcProtocolError("RESET_CHART must use session ID zero")
            elif self.session_id == 0:
                raise SfcPlcProtocolError("Only ACQUIRE and RESET_CHART may use session ID zero")
            if self.acquire_challenge != 0:
                raise SfcPlcProtocolError("Challenge is only valid for ACQUIRE")

        if self.operation == OP_BEGIN:
            if not 1 <= self.transfer_id <= UINT32_MAX:
                raise SfcPlcProtocolError("BEGIN requires a nonzero transfer ID")
            if not 32 <= self.image_word_count <= min(MAX_TRANSFER_WORDS, MAX_IMAGE_WORDS):
                raise SfcPlcProtocolError("BEGIN image length must be 32..4768 WORDs")
            if any((self.run_id, self.chunk_offset, len(self.chunk_words), self.setup_operation,
                    self.axis_mask, self.acceleration, self.timeout_ms, self.expected_revision,
                    self.expected_image_crc32)) or any(self.targets) or any(self.rpm) or self.expected_source_sha256 is not None:
                raise SfcPlcProtocolError("BEGIN contains fields reserved for another operation")
        elif self.operation == OP_CHUNK:
            if not 1 <= self.transfer_id <= UINT32_MAX:
                raise SfcPlcProtocolError("CHUNK requires a nonzero transfer ID")
            if not 1 <= len(self.chunk_words) <= CHUNK_WORDS:
                raise SfcPlcProtocolError("CHUNK requires 1..128 data WORDs")
            if self.chunk_offset + len(self.chunk_words) > MAX_TRANSFER_WORDS:
                raise SfcPlcProtocolError("CHUNK exceeds the 4768-WORD transfer bound")
            if any((self.run_id, self.image_word_count, self.image_crc32, self.setup_operation,
                    self.axis_mask, self.acceleration, self.timeout_ms, self.expected_revision,
                    self.expected_image_crc32)) or any(self.targets) or any(self.rpm) or self.expected_source_sha256 is not None:
                raise SfcPlcProtocolError("CHUNK contains fields reserved for another operation")
        elif self.operation in (OP_COMMIT, OP_ABORT):
            if not 1 <= self.transfer_id <= UINT32_MAX:
                raise SfcPlcProtocolError("Upload operation requires a nonzero transfer ID")
            if any((self.run_id, self.image_word_count, self.image_crc32, self.chunk_offset,
                    len(self.chunk_words), self.setup_operation, self.axis_mask, self.acceleration,
                    self.timeout_ms, self.expected_revision, self.expected_image_crc32)) or any(self.targets) or any(self.rpm) or self.expected_source_sha256 is not None:
                raise SfcPlcProtocolError("Upload operation contains fields reserved for another operation")
        elif self.operation == OP_RUN:
            if not 1 <= self.run_id <= UINT32_MAX:
                raise SfcPlcProtocolError("RUN requires a nonzero run ID")
            if (type(self.expected_source_sha256) is not str
                    or re.fullmatch(r"[0-9a-fA-F]{64}", self.expected_source_sha256) is None):
                raise SfcPlcProtocolError("RUN source SHA256 must contain exactly 64 hexadecimal digits")
            if self.expected_source_sha256.lower() == "0" * 64:
                raise SfcPlcProtocolError("RUN source SHA256 cannot be all zero")
            if not 1 <= self.expected_revision <= UINT32_MAX:
                raise SfcPlcProtocolError("RUN requires a nonzero image revision")
            if any((self.transfer_id, self.image_word_count, self.image_crc32, self.chunk_offset,
                    len(self.chunk_words), self.setup_operation, self.axis_mask, self.acceleration,
                    self.timeout_ms)) or any(self.targets) or any(self.rpm):
                raise SfcPlcProtocolError("RUN contains fields reserved for another operation")
        elif self.operation == OP_SETUP:
            self._validate_setup()
        else:
            if any((self.transfer_id, self.run_id, self.image_word_count, self.image_crc32,
                    self.chunk_offset, len(self.chunk_words), self.setup_operation, self.axis_mask,
                    self.acceleration, self.timeout_ms, self.expected_revision, self.expected_image_crc32)):
                raise SfcPlcProtocolError("Operation contains fields reserved for another operation")
            if any(self.targets) or any(self.rpm) or self.expected_source_sha256 is not None:
                raise SfcPlcProtocolError("Operation contains fields reserved for another operation")

    def _validate_setup(self) -> None:
        if self.setup_operation not in SETUP_OPERATIONS:
            raise SfcPlcProtocolError("Unsupported SETUP suboperation")
        if any((self.transfer_id, self.run_id, self.image_word_count, self.image_crc32,
                self.chunk_offset, len(self.chunk_words), self.expected_revision, self.expected_image_crc32)):
            raise SfcPlcProtocolError("SETUP contains fields reserved for another operation")
        if self.expected_source_sha256 is not None:
            raise SfcPlcProtocolError("SETUP cannot carry a source SHA256")

        if self.setup_operation in (SETUP_ARM, SETUP_DISARM):
            if not _empty_setup_payload(self):
                raise SfcPlcProtocolError("ARM/DISARM setup fields must be zero")
        elif self.setup_operation in (SETUP_ENABLE, SETUP_DISABLE):
            if not 1 <= self.axis_mask <= 0x7 or not 1 <= self.timeout_ms <= 600_000:
                raise SfcPlcProtocolError("ENABLE/DISABLE requires a valid axis mask and timeout")
            if self.acceleration or any(self.targets) or any(self.rpm):
                raise SfcPlcProtocolError("ENABLE/DISABLE acceleration, targets and RPMs must be zero")
        elif self.setup_operation == SETUP_RESET_FAULT:
            if self.axis_mask or self.acceleration or not 1 <= self.timeout_ms <= 600_000 or any(self.targets) or any(self.rpm):
                raise SfcPlcProtocolError("RESET_FAULT requires only a valid timeout")
        elif self.setup_operation in (SETUP_HOME, SETUP_HOME_OFFSET):
            if not 1 <= self.axis_mask <= 0x7 or not 1 <= self.acceleration <= 255 or not 1 <= self.timeout_ms <= 600_000:
                raise SfcPlcProtocolError("HOME setup requires valid mask, acceleration and timeout")
            for axis, speed in enumerate(self.rpm):
                selected = bool(self.axis_mask & (1 << axis))
                if selected and not 1 <= speed <= 3000:
                    raise SfcPlcProtocolError("Selected HOME axes require RPM in 1..3000")
                if not selected and speed != 0:
                    raise SfcPlcProtocolError("Unselected HOME RPMs must be zero")
            if self.setup_operation == SETUP_HOME and any(self.targets):
                raise SfcPlcProtocolError("HOME targets must be zero")
            if self.setup_operation == SETUP_HOME_OFFSET:
                for axis, target in enumerate(self.targets):
                    if not self.axis_mask & (1 << axis) and target != 0:
                        raise SfcPlcProtocolError("Unselected HOME_OFFSET targets must be zero")
        elif self.setup_operation == SETUP_READ_HOME_CONFIG:
            if self.axis_mask not in (1, 2, 4) or not 1 <= self.timeout_ms <= 600_000:
                raise SfcPlcProtocolError("READ_HOME_CONFIG requires one axis and a valid timeout")
            if self.acceleration or any(self.targets) or any(self.rpm):
                raise SfcPlcProtocolError("READ_HOME_CONFIG acceleration, targets and RPMs must be zero")


def encode_request(request: SfcPlcRequest) -> tuple[int, ...]:
    """Encode a validated named request, including the full-array CRC32."""
    if type(request) is not SfcPlcRequest:
        raise SfcPlcProtocolError("Expected an SfcPlcRequest")
    words = [0] * REQUEST_WORDS
    words[0:2] = [REQUEST_MAGIC, INTERFACE_VERSION]
    _put_u32(words, 2, request.plc_boot_id)
    _put_u32(words, 4, request.session_id)
    _put_u32(words, 6, request.request_id)
    words[8:10] = [request.operation, request.setup_operation]
    _put_u32(words, 10, request.transfer_id)
    _put_u32(words, 12, request.run_id)
    _put_u32(words, 14, request.image_word_count)
    _put_u32(words, 16, request.image_crc32)
    words[18:20] = [request.chunk_offset, len(request.chunk_words)]
    words[20:22] = [request.axis_mask, request.acceleration]
    _put_u32(words, 22, request.timeout_ms)
    for axis, target in enumerate(request.targets):
        _put_dint(words, 24 + 2 * axis, target)
    words[30:33] = request.rpm
    _put_u64(words, 34, request.acquire_challenge)
    if request.operation == OP_RUN:
        digest_words = struct.unpack(">16H", bytes.fromhex(request.expected_source_sha256))
        words[40:56] = digest_words
        _put_u32(words, 56, request.expected_revision)
        _put_u32(words, 58, request.expected_image_crc32)
    if request.chunk_words:
        words[64:64 + len(request.chunk_words)] = request.chunk_words
    _put_u32(words, REQUEST_CRC_WORD_OFFSET, _crc32_request(words))
    return tuple(words)


def decode_request(source: Iterable[int]) -> SfcPlcRequest:
    """Validate a complete Request array and return its immutable named values."""
    words = _word_tuple(source, REQUEST_WORDS, "Request")
    if words[:2] != (REQUEST_MAGIC, INTERFACE_VERSION):
        raise SfcPlcProtocolError("Request magic/version mismatch")
    if _read_u32(words, REQUEST_CRC_WORD_OFFSET) != _crc32_request(words):
        raise SfcPlcProtocolError("Request CRC32 mismatch")
    operation = words[8]
    if operation == OP_CHUNK:
        count = words[19]
        if not 1 <= count <= CHUNK_WORDS:
            raise SfcPlcProtocolError("CHUNK count must be 1..128")
        if any(words[64 + count:]):
            raise SfcPlcProtocolError("Unused CHUNK padding WORDs must be zero")
        chunk_words = words[64:64 + count]
    else:
        chunk_words = ()
        if any(words[64:]):
            raise SfcPlcProtocolError("Chunk data is reserved for CHUNK")
    if words[33] or any(words[60:64]):
        raise SfcPlcProtocolError("Request reserved WORDs are nonzero")
    source_sha = None
    revision = run_crc = 0
    if operation == OP_RUN:
        source_sha = struct.pack(">16H", *words[40:56]).hex()
        revision = _read_u32(words, 56)
        run_crc = _read_u32(words, 58)
    elif any(words[40:60]):
        raise SfcPlcProtocolError("RUN source identity is reserved for RUN")
    return SfcPlcRequest(
        plc_boot_id=_read_u32(words, 2),
        session_id=_read_u32(words, 4),
        request_id=_read_u32(words, 6),
        operation=operation,
        setup_operation=words[9],
        transfer_id=_read_u32(words, 10),
        run_id=_read_u32(words, 12),
        image_word_count=_read_u32(words, 14),
        image_crc32=_read_u32(words, 16),
        chunk_offset=words[18],
        chunk_words=chunk_words,
        axis_mask=words[20],
        acceleration=words[21],
        timeout_ms=_read_u32(words, 22),
        targets=(_read_dint(words, 24), _read_dint(words, 26), _read_dint(words, 28)),
        rpm=(words[30], words[31], words[32]),
        acquire_challenge=_read_u64(words, 34),
        expected_source_sha256=source_sha,
        expected_revision=revision,
        expected_image_crc32=run_crc,
    )


@dataclass(frozen=True, slots=True)
class SfcPlcFrame:
    """Parsed, immutable readbacks from one coherent Frame[0..95] sample."""

    words: tuple[int, ...]
    generation: int
    plc_boot_id: int
    session_id: int
    acknowledged_request_id: int
    acknowledged_operation: int
    result: int
    reason: int
    arbiter_owner: int
    owner_epoch: int
    chart_state: int
    step_index: int
    run_id: int
    visit_id: int
    action_index: int
    flags: int
    dispatch_id: int
    committed_revision: int
    committed_crc32: int
    bank_generation: int
    received_word_count: int
    acquire_challenge: int
    acknowledged_challenge: int
    enabled_mask: int
    enable_known_mask: int
    referenced_mask: int
    di_reason: int
    chart_reason: int
    journal_reason: int
    setup_reason: int
    setup_state: int
    plc_tick: int
    di_image: int
    di_quality: int
    di_effective_age_ms: int
    di_sequence: int
    source_boot_id: int
    acquisition_tick: int
    first_eligible_transition: int
    eligible_transition_count: int
    transition_states: tuple[int, ...]
    step_remaining_ms: int
    earliest_transition_remaining_ms: int
    command_identity: int
    expected_stop_generation: int
    stop_state: int
    image_validation_reason: int
    observed_stop_id: int

    def matches_acquisition(self, request: SfcPlcRequest) -> bool:
        """Correlate an ACQUIRE echo; this does not itself grant or prove ownership."""
        return (
            type(request) is SfcPlcRequest
            and request.operation == OP_ACQUIRE
            and self.plc_boot_id == request.plc_boot_id
            and self.acknowledged_request_id == request.request_id
            and self.acknowledged_operation == OP_ACQUIRE
            and self.acknowledged_challenge == request.acquire_challenge
        )


def decode_frame(source: Iterable[int], *, expected_boot_id: int | None = None) -> SfcPlcFrame:
    """Validate fixed metadata, seqlock, enums, bounds and packed guard states."""
    words = _word_tuple(source, FRAME_WORDS, "Frame")
    if words[:2] != (FRAME_MAGIC, INTERFACE_VERSION):
        raise SfcPlcProtocolError("Frame magic/version mismatch")
    generation = _read_u32(words, 2)
    if generation == 0 or generation & 1 or generation != _read_u32(words, 94):
        raise SfcPlcProtocolError("Frame generation is zero, odd or torn")
    plc_boot_id = _read_u32(words, 4)
    if plc_boot_id == 0:
        raise SfcPlcProtocolError("Frame PLC boot ID must be nonzero")
    if expected_boot_id is not None:
        _u32(expected_boot_id, "Expected PLC boot ID", nonzero=True)
        if plc_boot_id != expected_boot_id:
            raise SfcPlcProtocolError("Frame PLC boot ID does not match the expected boot")
    if words[10] not in range(OP_ACQUIRE, OP_SETUP + 1) and words[10] != 0:
        raise SfcPlcProtocolError("Frame acknowledged operation is unsupported")
    if words[13] not in (0, 1, 2, UINT16_MAX):
        raise SfcPlcProtocolError("Frame arbiter owner is unsupported")
    if words[11] not in (RESULT_IDLE, RESULT_ACCEPTED, RESULT_SUCCEEDED, RESULT_REJECTED, RESULT_UNKNOWN):
        raise SfcPlcProtocolError("Frame result is unsupported")
    if words[16] > 5:
        raise SfcPlcProtocolError("Frame chart state must be 0..5")
    if words[17] >= 32 or words[22] > 128:
        raise SfcPlcProtocolError("Frame Step or Action index exceeds the image capacity")
    if words[23] & ~FRAME_FLAGS_MASK:
        raise SfcPlcProtocolError("Frame contains unsupported flag bits")
    for offset, label in ((42, "enabled"), (43, "enable-known"), (44, "referenced")):
        if words[offset] & ~0x7:
            raise SfcPlcProtocolError(f"Frame {label} mask selects an unknown axis")
    first_transition, transition_count = words[64:66]
    if first_transition > 64 or transition_count > 64 or first_transition + transition_count > 64:
        raise SfcPlcProtocolError("Frame eligible Transition range exceeds 64 rows")
    states = tuple(
        (words[66 + index // 4] >> (4 * (index % 4))) & 0xF
        for index in range(64)
    )
    if any(state > TRANSITION_INELIGIBLE for state in states):
        raise SfcPlcProtocolError("Frame contains an unsupported Transition state nibble")
    return SfcPlcFrame(
        words=words,
        generation=generation,
        plc_boot_id=plc_boot_id,
        session_id=_read_u32(words, 6),
        acknowledged_request_id=_read_u32(words, 8),
        acknowledged_operation=words[10],
        result=words[11],
        reason=words[12],
        arbiter_owner=words[13],
        owner_epoch=_read_u32(words, 14),
        chart_state=words[16],
        step_index=words[17],
        run_id=_read_u32(words, 18),
        visit_id=_read_u32(words, 20),
        action_index=words[22],
        flags=words[23],
        dispatch_id=_read_u32(words, 24),
        committed_revision=_read_u32(words, 26),
        committed_crc32=_read_u32(words, 28),
        bank_generation=_read_u32(words, 30),
        received_word_count=_read_u32(words, 32),
        acquire_challenge=_read_u64(words, 34),
        acknowledged_challenge=_read_u64(words, 38),
        enabled_mask=words[42],
        enable_known_mask=words[43],
        referenced_mask=words[44],
        di_reason=words[45],
        chart_reason=words[46],
        journal_reason=words[47],
        setup_reason=words[48],
        setup_state=words[49],
        plc_tick=_read_u32(words, 50),
        di_image=words[52],
        di_quality=words[53],
        di_effective_age_ms=_read_u32(words, 54),
        di_sequence=_read_u32(words, 56),
        source_boot_id=_read_u64(words, 58),
        acquisition_tick=_read_u32(words, 62),
        first_eligible_transition=first_transition,
        eligible_transition_count=transition_count,
        transition_states=states,
        step_remaining_ms=_read_u32(words, 82),
        earliest_transition_remaining_ms=_read_u32(words, 84),
        command_identity=_read_u32(words, 86),
        expected_stop_generation=_read_u32(words, 88),
        stop_state=words[90],
        image_validation_reason=words[91],
        observed_stop_id=_read_u32(words, 92),
    )


__all__ = [
    "CHUNK_WORDS", "FRAME_FLAGS_MASK", "FRAME_MAGIC", "FRAME_WORDS", "INTERFACE_SIGNATURE", "INTERFACE_VERSION",
    "MAX_TRANSFER_WORDS", "OP_ABORT", "OP_ACQUIRE", "OP_BEGIN", "OP_CHUNK", "OP_COMMIT",
    "OP_RELEASE", "OP_RESET_CHART", "OP_RUN", "OP_SETUP", "REQUEST_MAGIC", "REQUEST_WORDS",
    "RESULT_ACCEPTED", "RESULT_IDLE", "RESULT_REJECTED", "RESULT_SUCCEEDED", "RESULT_UNKNOWN",
    "SETUP_ARM", "SETUP_DISABLE", "SETUP_DISARM", "SETUP_ENABLE", "SETUP_HOME",
    "SETUP_HOME_OFFSET", "SETUP_OPERATIONS", "SETUP_READ_HOME_CONFIG", "SETUP_RESET_FAULT",
    "SfcPlcFrame", "SfcPlcProtocolError", "SfcPlcRequest", "decode_frame", "decode_request",
    "encode_request", "validate_interface_signature",
]
