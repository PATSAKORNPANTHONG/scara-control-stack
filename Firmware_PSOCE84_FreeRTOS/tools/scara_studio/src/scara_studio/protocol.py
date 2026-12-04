"""Pure codecs and bounded upload planning for the SCARA extension protocol.

This module deliberately has no socket, PLC, or hardware side effects.  It is
the shared byte/WORD contract used by the desktop tests and future transport.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import IntEnum

CONTROL_MAGIC = 0x5356
CONTROL_VERSION = 1
RUNTIME_MAGIC = 0x5254
RUNTIME_VERSION = 1
IMAGE_MAGIC = 0x5052
IMAGE_VERSION = 1

CONTROL_HOLDING_OFFSET = 128
CONTROL_INPUT_OFFSET = 128
CONTROL_SNAPSHOT_OFFSET = CONTROL_INPUT_OFFSET - 2
CONTROL_SNAPSHOT_WORDS = 36
CHUNK_HOLDING_OFFSET = 256
RUNTIME_INPUT_OFFSET = 256
CONTROL_WORDS = 32
CONTROL_RESULT_END_MARKER_OFFSET = CONTROL_INPUT_OFFSET + CONTROL_WORDS
CALIBRATION_PROFILE_INPUT_OFFSET = 162
CALIBRATION_PROFILE_WORDS = 64
SETTINGS_INPUT_OFFSET = 11584
SETTINGS_SNAPSHOT_WORDS = 66
SETTINGS_CANDIDATE_HOLDING_OFFSET = 160
SETTINGS_CANDIDATE_WORDS = 58
CHUNK_WORDS = 120
RUNTIME_WORDS = 64
MAX_IMAGE_WORDS = 6160

CAP_SEQUENCER = 1 << 0
CAP_PURE_Z = 1 << 1
CAP_VERIFIED_BINDING = 1 << 2
CAP_COHERENT_SNAPSHOT = 1 << 3
CAP_FRESH_DI = 1 << 4
CAP_LATCHED_MOTION_RESULT = 1 << 5
CAP_RETAINED_SETTINGS = 1 << 6

RUNTIME_FLAG_POSE_VALID = 1 << 0
RUNTIME_FLAG_FEEDBACK_FRESH = 1 << 1
RUNTIME_FLAG_DI_FRESH = 1 << 2
RUNTIME_FLAG_PROGRAM_BINDING_VALID = 1 << 3
RUNTIME_FLAGS_MASK = 0x003F  # Runtime flags bits 0–5 are defined by protocol v1.
DI_QUALITY_VALID = 1 << 0
DI_QUALITY_STALE = 1 << 3
DI_QUALITY_MASK = 0x000F  # DI quality bits 0–3 are defined by protocol v1.
DI_FRESH_MAX_AGE_MS = 700
MOTION_FEEDBACK_MAX_AGE_MS = 700


class Operation(IntEnum):
    HELLO = 1
    HEARTBEAT = 2
    BEGIN_UPLOAD = 3
    UPLOAD_CHUNK = 4
    COMMIT_UPLOAD = 5
    CANCEL_UPLOAD = 6
    RUN = 7
    STEP = 8
    PAUSE = 9
    RESUME = 10
    STOP = 11
    RESET_RUN = 12
    RELEASE_SESSION = 13
    PREPARE_SETTINGS = 14
    COMMIT_SETTINGS = 15
    CANCEL_SETTINGS = 16


class ProgramState(IntEnum):
    EMPTY = 0
    READY = 1
    RUNNING = 2
    PAUSING = 3
    PAUSED = 4
    STOPPING = 5
    DONE = 6
    ABORTED = 7
    FAULT = 8


class ActionPhase(IntEnum):
    IDLE = 0
    DISPATCH = 1
    WAIT_ACCEPT = 2
    WAIT_TERMINAL = 3
    SUCCESS = 4
    FAILURE = 5


def words_to_bytes(words: Iterable[int]) -> bytes:
    values = tuple(words)
    if any(type(word) is not int or not 0 <= word <= 0xFFFF for word in values):
        raise ValueError("All protocol values must be unsigned WORDs")
    return struct.pack(f">{len(values)}H", *values)


def bytes_to_words(data: bytes) -> tuple[int, ...]:
    if len(data) % 2:
        raise ValueError("WORD image must contain an even number of bytes")
    return struct.unpack(f">{len(data) // 2}H", data)


def crc32_words(words: Iterable[int]) -> int:
    return zlib.crc32(words_to_bytes(words)) & 0xFFFFFFFF


def join_u32(high: int, low: int) -> int:
    return (high << 16) | low


def split_u32(value: int) -> tuple[int, int]:
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
        raise ValueError("U32 out of range")
    return (value >> 16) & 0xFFFF, value & 0xFFFF


def join_i32(high: int, low: int) -> int:
    value = join_u32(high, low)
    return value - 0x1_0000_0000 if value & 0x8000_0000 else value


def split_i32(value: int) -> tuple[int, int]:
    if type(value) is not int or not -0x8000_0000 <= value <= 0x7FFF_FFFF:
        raise ValueError("DINT out of range")
    return split_u32(value & 0xFFFF_FFFF)


def _put_u32(words: list[int], index: int, value: int) -> None:
    words[index:index + 2] = split_u32(value)


@dataclass(frozen=True)
class ControlRequest:
    operation: Operation
    request_id: int
    session_id: int = 0
    boot_id: int = 0
    upload_id: int = 0
    run_id: int = 0
    program_revision: int = 0
    total_image_words: int = 0
    image_crc32: int = 0
    chunk_index: int = 0
    chunk_words: tuple[int, ...] = ()
    parameter: int = 0
    commit_token: int = 1
    settings_words: tuple[int, ...] = ()

    def header_words(self) -> tuple[int, ...]:
        if not isinstance(self.operation, Operation):
            raise TypeError("operation must be a supported Operation")
        if not 1 <= self.request_id <= 0xFFFF_FFFF:
            raise ValueError("request_id must be a nonzero U32")
        if not 1 <= self.commit_token <= 0xFFFF:
            raise ValueError("commit_token must be a nonzero WORD")
        if type(self.parameter) is not int or not 0 <= self.parameter <= 0xFFFF:
            raise ValueError("parameter must be a WORD")
        if len(self.chunk_words) > CHUNK_WORDS:
            raise ValueError("Chunk exceeds the 120-WORD transfer window")
        if self.operation == Operation.UPLOAD_CHUNK and not self.chunk_words:
            raise ValueError("UPLOAD_CHUNK requires at least one WORD")
        settings = tuple(self.settings_words)
        words_to_bytes(settings)
        if self.operation == Operation.PREPARE_SETTINGS:
            if len(settings) != SETTINGS_CANDIDATE_WORDS:
                raise ValueError("PREPARE_SETTINGS requires exactly 58 candidate WORDs")
        elif settings:
            raise ValueError("Only PREPARE_SETTINGS may include a settings candidate")
        words = [0] * CONTROL_WORDS
        words[0:4] = [CONTROL_MAGIC, CONTROL_VERSION, int(self.operation), 0]
        _put_u32(words, 4, self.request_id)
        _put_u32(words, 6, self.session_id)
        _put_u32(words, 8, self.boot_id)
        _put_u32(words, 10, self.upload_id)
        _put_u32(words, 12, self.run_id)
        _put_u32(words, 14, self.program_revision)
        _put_u32(words, 16, self.total_image_words)
        _put_u32(words, 18, self.image_crc32)
        _put_u32(words, 20, self.chunk_index)
        words[22] = len(self.chunk_words)
        words[23] = 0
        _put_u32(words, 24, crc32_words(self.chunk_words) if self.chunk_words else 0)
        words[26] = self.parameter
        words[27] = 0
        _put_u32(words, 28, crc32_words(words[:28]))
        words[30] = 0
        words[31] = self.commit_token
        result = tuple(words)
        if self.operation in (
            Operation.PREPARE_SETTINGS,
            Operation.COMMIT_SETTINGS,
            Operation.CANCEL_SETTINGS,
        ):
            decode_control_request(result, settings_payload=settings)
        return result

    def chunk_payload(self) -> tuple[int, ...]:
        if any(type(word) is not int or not 0 <= word <= 0xFFFF for word in self.chunk_words):
            raise ValueError("Chunk contains a non-WORD value")
        return self.chunk_words


def decode_control_request(
    header: Sequence[int],
    chunk_payload: Sequence[int] = (),
    settings_payload: Sequence[int] = (),
) -> ControlRequest:
    """Validate a request snapshot exactly as the PLC-side mailbox should."""
    if len(header) != CONTROL_WORDS:
        raise ValueError("Control request must be exactly 32 WORDs")
    w = tuple(header)
    words_to_bytes(w)  # Validate every WORD, including the token and reserved tail.
    if w[0:2] != (CONTROL_MAGIC, CONTROL_VERSION):
        raise ValueError("Control request magic/version mismatch")
    try:
        operation = Operation(w[2])
    except ValueError as exc:
        raise ValueError("Unknown control operation") from exc
    if w[3] != 0 or w[23] != 0 or w[27] != 0 or w[30] != 0:
        raise ValueError("Reserved control request fields must be zero")
    if w[31] == 0:
        raise ValueError("Control request commit token must be nonzero")
    if join_u32(w[28], w[29]) != crc32_words(w[:28]):
        raise ValueError("Control request CRC mismatch")
    payload = tuple(chunk_payload)
    words_to_bytes(payload)
    settings = tuple(settings_payload)
    words_to_bytes(settings)
    count = w[22]
    if count != len(payload) or count > CHUNK_WORDS:
        raise ValueError("Chunk payload count does not match request")
    request_id = join_u32(w[4], w[5])
    session_id = join_u32(w[6], w[7])
    boot_id = join_u32(w[8], w[9])
    upload_id = join_u32(w[10], w[11])
    run_id = join_u32(w[12], w[13])
    program_revision = join_u32(w[14], w[15])
    total_image_words = join_u32(w[16], w[17])
    image_crc32 = join_u32(w[18], w[19])
    chunk_index = join_u32(w[20], w[21])
    chunk_crc32 = join_u32(w[24], w[25])
    parameter = w[26]
    if request_id == 0 or session_id == 0:
        raise ValueError("Request and session IDs must be nonzero")
    if (operation == Operation.HELLO and boot_id != 0) or (
        operation != Operation.HELLO and boot_id == 0
    ):
        raise ValueError("Expected boot ID must be zero only for HELLO")

    if operation == Operation.UPLOAD_CHUNK:
        if count == 0 or chunk_crc32 != crc32_words(payload):
            raise ValueError("Chunk payload is empty or CRC mismatch")
        if not 40 <= total_image_words <= MAX_IMAGE_WORDS:
            raise ValueError("Chunk total image WORD count is outside bounds")
        if chunk_index >= (MAX_IMAGE_WORDS + CHUNK_WORDS - 1) // CHUNK_WORDS:
            raise ValueError("Chunk index is outside image bounds")
        chunk_base = chunk_index * CHUNK_WORDS
        if chunk_base >= total_image_words:
            raise ValueError("Chunk index is outside the declared image")
        expected_count = min(CHUNK_WORDS, total_image_words - chunk_base)
        if count != expected_count:
            raise ValueError("Chunk count does not match its contiguous image range")
        if upload_id == 0 or run_id != 0 or parameter != 0:
            raise ValueError("UPLOAD_CHUNK has invalid upload/run/parameter fields")
    elif count != 0 or chunk_crc32 != 0 or chunk_index != 0:
        raise ValueError("Non-chunk operation contains chunk fields")

    no_image = program_revision == total_image_words == image_crc32 == 0
    no_chunk = chunk_index == 0 and count == 0 and chunk_crc32 == 0
    if operation == Operation.HELLO:
        if upload_id or run_id or not no_image or not no_chunk or parameter:
            raise ValueError("HELLO contains fields reserved for another operation")
    elif operation == Operation.HEARTBEAT:
        if upload_id or run_id or not no_image or not no_chunk or parameter:
            raise ValueError("HEARTBEAT contains fields reserved for another operation")
    elif operation in (Operation.BEGIN_UPLOAD, Operation.COMMIT_UPLOAD):
        if upload_id == 0 or run_id or not 40 <= total_image_words <= MAX_IMAGE_WORDS or parameter:
            raise ValueError("Upload operation has invalid IDs, image length, or parameter")
    elif operation == Operation.CANCEL_UPLOAD:
        if upload_id == 0 or run_id or not no_image or not no_chunk or parameter:
            raise ValueError("CANCEL_UPLOAD contains invalid fields")
    elif operation == Operation.RUN:
        if upload_id or run_id == 0 or total_image_words or not no_chunk or parameter:
            raise ValueError("RUN contains invalid IDs or fields")
    elif operation in (Operation.STEP, Operation.PAUSE, Operation.RESUME,
                       Operation.STOP, Operation.RESET_RUN):
        if upload_id or run_id == 0 or not no_image or not no_chunk or parameter:
            raise ValueError("Run-control operation contains invalid IDs or fields")
    elif operation == Operation.RELEASE_SESSION and (
        upload_id or run_id or not no_image or not no_chunk or parameter
    ):
        raise ValueError("RELEASE_SESSION contains fields reserved for another operation")
    elif operation == Operation.PREPARE_SETTINGS:
        if (
            upload_id == 0 or run_id or total_image_words != SETTINGS_CANDIDATE_WORDS
            or chunk_index or count or chunk_crc32 or parameter != 1
            or len(settings) != SETTINGS_CANDIDATE_WORDS
            or crc32_words(settings) != image_crc32
        ):
            raise ValueError("PREPARE_SETTINGS has invalid transaction, candidate, or encoding fields")
        # Import locally to keep protocol primitives below the fingerprint and
        # settings codecs in the module dependency graph.
        from .parameters import SettingsCandidate
        SettingsCandidate.from_words(settings, base_settings_crc32=program_revision)
    elif operation in (Operation.COMMIT_SETTINGS, Operation.CANCEL_SETTINGS):
        if (
            upload_id == 0 or run_id or total_image_words or not no_chunk
            or parameter != 1 or settings
        ):
            raise ValueError(f"{operation.name} has invalid transaction or encoding fields")
    elif settings:
        raise ValueError("Only PREPARE_SETTINGS may include a settings candidate")

    return ControlRequest(
        operation=operation, request_id=request_id,
        session_id=session_id, boot_id=boot_id,
        upload_id=upload_id, run_id=run_id,
        program_revision=program_revision, total_image_words=total_image_words,
        image_crc32=image_crc32, chunk_index=chunk_index,
        chunk_words=payload, parameter=w[26], commit_token=w[31],
        settings_words=settings,
    )


@dataclass(frozen=True)
class ControlResult:
    capabilities: int
    max_instructions: int
    instruction_words: int
    max_chunk_words: int
    boot_id: int
    session_id: int
    completed_request_id: int
    result: int
    reason: int
    staging_upload_id: int
    next_chunk_index: int
    received_words: int
    active_revision: int
    active_crc32: int
    calibration_fingerprint: int
    tool_fingerprint: int
    command_owner: int
    lease_remaining_ms: int
    heartbeat_token: int
    upload_state: int
    snapshot_generation: int | None = None

    def to_words(self) -> tuple[int, ...]:
        """Encode the fixed v1 32-WORD result payload, without read guards."""
        words = [0] * CONTROL_WORDS
        words[0:6] = [
            CONTROL_MAGIC, CONTROL_VERSION, self.capabilities,
            self.max_instructions, self.instruction_words, self.max_chunk_words,
        ]
        _put_u32(words, 6, self.boot_id)
        _put_u32(words, 8, self.session_id)
        _put_u32(words, 10, self.completed_request_id)
        words[12:14] = [self.result, self.reason]
        _put_u32(words, 14, self.staging_upload_id)
        _put_u32(words, 16, self.next_chunk_index)
        _put_u32(words, 18, self.received_words)
        _put_u32(words, 20, self.active_revision)
        _put_u32(words, 22, self.active_crc32)
        _put_u32(words, 24, self.calibration_fingerprint)
        _put_u32(words, 26, self.tool_fingerprint)
        words[28:32] = [
            self.command_owner, self.lease_remaining_ms,
            self.heartbeat_token, self.upload_state,
        ]
        result = tuple(words)
        # Validate the payload with a temporary coherent envelope when a
        # commissioned server advertises capabilities. The bare 32-WORD form
        # remains available for golden vectors and older PLCs.
        if self.capabilities:
            self.from_words(self._with_snapshot_markers(result, self.snapshot_generation or 2))
        else:
            self.from_words(result)
        return result

    @staticmethod
    def _with_snapshot_markers(payload: Sequence[int], generation: int) -> tuple[int, ...]:
        if (type(generation) is not int or not 2 <= generation <= 0xFFFF_FFFE
                or generation & 1):
            raise ValueError("Control snapshot generation must be a nonzero even U32")
        marker = (generation >> 16, generation & 0xFFFF)
        return (*marker, *payload, *marker)

    def to_snapshot_words(self, generation: int | None = None) -> tuple[int, ...]:
        """Encode one guarded FC04 image: start marker, result payload, end marker."""
        sequence = generation if generation is not None else self.snapshot_generation
        if sequence is None:
            sequence = 2
        words = self._with_snapshot_markers(self.to_words(), sequence)
        self.from_words(words)
        return words

    @property
    def latest_nonheartbeat_request_id(self) -> int:
        """Return the response identity (including while that request is pending).

        The legacy field name ``completed_request_id`` is retained for callers,
        but the PLC publishes the latest non-heartbeat request ID, not only a
        completed one. A matching result code of 3 means that request is pending.
        """
        return self.completed_request_id

    @classmethod
    def from_words(cls, source: Sequence[int]) -> ControlResult:
        raw_words = tuple(source)
        words_to_bytes(raw_words)  # Reject bools, signed values, and non-WORD input.
        snapshot_generation: int | None = None
        if len(raw_words) == CONTROL_SNAPSHOT_WORDS:
            start_generation = join_u32(raw_words[0], raw_words[1])
            end_generation = join_u32(raw_words[-2], raw_words[-1])
            if start_generation != end_generation:
                raise ValueError("Control result snapshot generation markers mismatch")
            if start_generation & 1:
                raise ValueError("Control result snapshot generation is odd/in progress")
            if start_generation:
                snapshot_generation = start_generation
            words = raw_words[2:-2]
        elif len(raw_words) == CONTROL_WORDS:
            # Legacy v1 callers and old server builds expose only the payload;
            # it can be displayed when capabilities are zero, never trusted
            # as a coherent commissioned control snapshot.
            words = raw_words
        else:
            raise ValueError("Control result must be exactly 32 WORDs (payload) or a 36-WORD guarded snapshot")
        if words[0:2] != (CONTROL_MAGIC, CONTROL_VERSION):
            raise ValueError("Control result magic/version mismatch")
        if words[2] & ~0x007F:
            raise ValueError("Control result contains unknown capability bits")
        if (words[3], words[4], words[5]) != (256, 24, CHUNK_WORDS):
            raise ValueError("Control result image/chunk geometry is incompatible")
        if words[12] not in (0, 1, 2, 3):
            raise ValueError("Unknown control result code")
        if words[13] > 15:
            raise ValueError("Unknown control result reason")
        if words[28] not in (0, 1, 2):
            raise ValueError("Unknown command owner")
        if words[31] not in (0, 1, 2, 3):
            raise ValueError("Unknown upload state")
        if words[2] and snapshot_generation is None:
            raise ValueError("Nonzero capabilities require a coherent control snapshot")

        boot_id = join_u32(words[6], words[7])
        session_id = join_u32(words[8], words[9])
        request_id = join_u32(words[10], words[11])
        result, reason = words[12], words[13]
        staging_upload_id = join_u32(words[14], words[15])
        next_chunk_index = join_u32(words[16], words[17])
        received_words = join_u32(words[18], words[19])

        if session_id != 0 and boot_id == 0:
            raise ValueError("An active session requires a nonzero boot ID")
        if next_chunk_index > (MAX_IMAGE_WORDS + CHUNK_WORDS - 1) // CHUNK_WORDS:
            raise ValueError("Control result chunk index exceeds image capacity")
        if received_words > MAX_IMAGE_WORDS:
            raise ValueError("Control result received-word count exceeds image capacity")

        return cls(
            capabilities=words[2], max_instructions=words[3],
            instruction_words=words[4], max_chunk_words=words[5],
            boot_id=boot_id,
            session_id=session_id,
            completed_request_id=request_id,
            result=result, reason=reason,
            staging_upload_id=staging_upload_id,
            next_chunk_index=next_chunk_index,
            received_words=received_words,
            active_revision=join_u32(words[20], words[21]),
            active_crc32=join_u32(words[22], words[23]),
            calibration_fingerprint=join_u32(words[24], words[25]),
            tool_fingerprint=join_u32(words[26], words[27]),
            command_owner=words[28], lease_remaining_ms=words[29],
            heartbeat_token=words[30], upload_state=words[31],
            snapshot_generation=snapshot_generation,
        )


@dataclass(frozen=True)
class CalibrationProfileSnapshot:
    """Coherent read-only copy of the PLC's active retained calibration."""

    generation: int
    boot_id: int
    calibration_fingerprint: int
    calibration_words: tuple[int, ...]

    @classmethod
    def from_words(cls, source: Sequence[int]) -> CalibrationProfileSnapshot:
        words = tuple(source)
        words_to_bytes(words)
        if len(words) != CALIBRATION_PROFILE_WORDS:
            raise ValueError("Calibration profile snapshot must be exactly 64 WORDs")
        start_generation = join_u32(words[0], words[1])
        end_generation = join_u32(words[62], words[63])
        if start_generation != end_generation:
            raise ValueError("Calibration profile generation markers mismatch")
        if start_generation == 0 or start_generation & 1:
            raise ValueError("Calibration profile generation is zero or odd/in progress")
        boot_id = join_u32(words[2], words[3])
        if boot_id == 0:
            raise ValueError("Calibration profile requires a nonzero PLC boot ID")
        fingerprint = join_u32(words[4], words[5])
        vector = words[6:62]
        if fingerprint == 0:
            raise ValueError("PLC has not published a valid calibration fingerprint")
        if vector[0] != 1 or vector[1] != 0 or vector[51] != 1:
            raise ValueError("Calibration profile encoding/planner version is unsupported")
        if crc32_words(vector) != fingerprint:
            raise ValueError("PLC calibration vector/fingerprint CRC mismatch")
        # The richer decoder checks reserved words, field ranges, signed values,
        # and the normalized-value round trip before the profile is trusted.
        from .fingerprints import calibration_config_from_words

        calibration_config_from_words(vector)
        return cls(start_generation, boot_id, fingerprint, vector)


@dataclass(frozen=True)
class RuntimeSnapshot:
    generation: int
    boot_id: int
    session_id: int
    run_id: int
    program_revision: int
    image_crc32: int
    program_state: int
    action_phase: int
    active_pc: int
    instruction_count: int
    source_ordinal: int
    occurrence_ordinal: int
    action_id: int
    last_completed_pc: int
    last_action_result: int
    completed_action_id: int
    error: int
    controller_reject_reason: int
    controller_fault_word: int
    command_owner: int
    elapsed_run_ms: int
    elapsed_action_ms: int
    heartbeat_age_ms: int
    pose_um: tuple[int, int, int]
    calibration_fingerprint: int
    tool_fingerprint: int
    completed_source_ordinal: int
    completed_occurrence_ordinal: int
    flags: int
    feedback_age_ms: int
    uptime_ms: int
    digital_inputs: int = 0
    di_quality: int = 0
    di_age_ms: int = 0xFFFF

    @property
    def pose_valid(self) -> bool:
        """Whether the controller explicitly validated the published FK pose."""
        return bool(self.flags & RUNTIME_FLAG_POSE_VALID)

    @property
    def motion_feedback_fresh(self) -> bool:
        """Whether pose feedback is explicitly fresh and within the contract age."""
        return (
            bool(self.flags & RUNTIME_FLAG_FEEDBACK_FRESH)
            and self.feedback_age_ms != 0xFFFF_FFFF
            and self.feedback_age_ms < MOTION_FEEDBACK_MAX_AGE_MS
        )

    @property
    def di_fresh(self) -> bool:
        return (
            not bool(self.di_quality & ~DI_QUALITY_MASK)
            and bool(self.flags & RUNTIME_FLAG_DI_FRESH)
            and bool(self.di_quality & DI_QUALITY_VALID)
            and not bool(self.di_quality & DI_QUALITY_STALE)
            and self.di_age_ms < DI_FRESH_MAX_AGE_MS
        )

    @property
    def di_state(self) -> str:
        if self.di_quality & ~DI_QUALITY_MASK:
            return "INVALID"
        if self.di_age_ms == 0xFFFF:
            return "UNKNOWN"
        if not self.di_quality & DI_QUALITY_VALID:
            return "UNAVAILABLE" if self.di_quality == 0 and self.di_age_ms == 0 else "INVALID"
        if self.di_quality & DI_QUALITY_STALE or self.di_age_ms >= DI_FRESH_MAX_AGE_MS:
            return "STALE"
        return "FRESH" if self.flags & RUNTIME_FLAG_DI_FRESH else "UNVERIFIED"

    @classmethod
    def from_words(cls, source: Sequence[int]) -> RuntimeSnapshot:
        if len(source) != RUNTIME_WORDS:
            raise ValueError("Runtime snapshot must be exactly 64 WORDs")
        w = tuple(source)
        if w[0:2] != (RUNTIME_MAGIC, RUNTIME_VERSION):
            raise ValueError("Runtime snapshot magic/version mismatch")
        start, end = join_u32(w[2], w[3]), join_u32(w[62], w[63])
        if start == 0 or start != end:
            raise ValueError("Runtime snapshot is torn or has an invalid generation")
        if start & 1:
            raise ValueError("Runtime snapshot generation is odd/in progress")
        if w[52] & ~RUNTIME_FLAGS_MASK:
            raise ValueError("Runtime snapshot contains unknown flag bits")
        if w[58] & ~DI_QUALITY_MASK:
            raise ValueError("Runtime snapshot contains unknown DI quality bits")
        if w[60] != 0 or w[61] != 0:
            raise ValueError("Runtime snapshot reserved words must be zero")
        return cls(
            generation=start, boot_id=join_u32(w[4], w[5]), session_id=join_u32(w[6], w[7]),
            run_id=join_u32(w[8], w[9]), program_revision=join_u32(w[10], w[11]),
            image_crc32=join_u32(w[12], w[13]), program_state=w[14], action_phase=w[15],
            active_pc=w[16], instruction_count=w[17], source_ordinal=join_u32(w[18], w[19]),
            occurrence_ordinal=join_u32(w[20], w[21]), action_id=join_u32(w[22], w[23]),
            last_completed_pc=w[24], last_action_result=w[25], completed_action_id=join_u32(w[26], w[27]),
            error=w[28], controller_reject_reason=w[29], controller_fault_word=w[30],
            command_owner=w[31], elapsed_run_ms=join_u32(w[32], w[33]),
            elapsed_action_ms=join_u32(w[34], w[35]), heartbeat_age_ms=join_u32(w[36], w[37]),
            pose_um=(join_i32(w[38], w[39]), join_i32(w[40], w[41]), join_i32(w[42], w[43])),
            calibration_fingerprint=join_u32(w[44], w[45]), tool_fingerprint=join_u32(w[46], w[47]),
            completed_source_ordinal=join_u32(w[48], w[49]),
            completed_occurrence_ordinal=join_u32(w[50], w[51]), flags=w[52],
            feedback_age_ms=join_u32(w[54], w[55]), uptime_ms=join_u32(w[56], w[57]),
            digital_inputs=w[53], di_quality=w[58], di_age_ms=w[59],
        )


@dataclass(frozen=True)
class UploadChunk:
    index: int
    words: tuple[int, ...]


def make_upload_chunks(image: bytes) -> tuple[UploadChunk, ...]:
    """Split a compiled byte image into contiguous, exact-sized WORD chunks."""
    if not image or len(image) % 2:
        raise ValueError("Compiled image must be nonempty and WORD-aligned")
    validate_compiled_image(image)
    words = bytes_to_words(image)
    if len(words) > MAX_IMAGE_WORDS:
        raise ValueError("Compiled image exceeds PLC capacity")
    return tuple(
        UploadChunk(index, words[offset:offset + CHUNK_WORDS])
        for index, offset in enumerate(range(0, len(words), CHUNK_WORDS))
    )


def validate_compiled_image(image: bytes, expected_crc32: int | None = None) -> tuple[int, ...]:
    words = bytes_to_words(image)
    if len(words) < 40 or len(words) > MAX_IMAGE_WORDS:
        raise ValueError("Compiled image size is outside protocol bounds")
    if words[0:2] != (IMAGE_MAGIC, IMAGE_VERSION) or words[3] != 24:
        raise ValueError("Compiled image magic/version/instruction width mismatch")
    count = words[2]
    if not 1 <= count <= 256 or len(words) != 16 + count * 24:
        raise ValueError("Compiled image instruction count/length mismatch")
    if join_u32(words[10], words[11]) != len(words):
        raise ValueError("Compiled image header length mismatch")
    if any(words[i] for i in (12, 13, 14, 15)):
        raise ValueError("Compiled image reserved header fields must be zero")
    instructions = [words[16 + i * 24:16 + (i + 1) * 24] for i in range(count)]
    if instructions[-1][0] != 255 or any(row[0] == 255 for row in instructions[:-1]):
        raise ValueError("Compiled image must have exactly one terminal END")
    for index, row in enumerate(instructions):
        if any(row[i] for i in (*range(18, 24), 15)):
            raise ValueError("Instruction reserved fields must be zero")
        opcode = row[0]
        if opcode == 255:
            if index != count - 1 or any(row[1:]):
                raise ValueError("END must be the final instruction with zero arguments")
            continue
        timeout = join_u32(row[16], row[17])
        if not 1 <= timeout <= 3_600_000:
            raise ValueError("Instruction timeout is outside protocol bounds")
        if opcode == 1:
            if row[1] not in (3, 7) or not 1 <= row[12] <= 3000 or not 1 <= row[13] <= 255:
                raise ValueError("MOVE_POSE mask/speed/acceleration invalid")
            if row[14] not in (0xFFFF, 0, 1):
                raise ValueError("MOVE_POSE elbow mode invalid")
        elif opcode == 2:
            if row[1] != 4 or not 1 <= row[12] <= 3000 or not 1 <= row[13] <= 255 or row[14] != 0:
                raise ValueError("MOVE_Z mask/speed/acceleration invalid")
            if row[8:12] != (0, 0, 0, 0):
                raise ValueError("MOVE_Z unused coordinates must be zero")
        elif opcode == 3:
            channel = join_i32(row[6], row[7])
            value = join_i32(row[8], row[9])
            if row[1] != 0 or not 1 <= channel <= 16 or value not in (0, 1) or any(row[10:15]):
                raise ValueError("SET_DO operands invalid")
        elif opcode == 4:
            channel = join_i32(row[6], row[7])
            value = join_i32(row[8], row[9])
            low, high = (0, 10000) if channel in (1, 2) else (4000, 20000)
            if row[1] != 0 or not 1 <= channel <= 4 or not low <= value <= high or any(row[10:15]):
                raise ValueError("SET_AO operands invalid")
        elif opcode == 5:
            duration = join_i32(row[6], row[7])
            if row[1] != 0 or not 1 <= duration <= 600000 or any(row[8:15]):
                raise ValueError("WAIT_MS operands invalid")
            if timeout < duration:
                raise ValueError("WAIT_MS timeout is shorter than its duration")
        elif opcode == 6:
            channel = join_i32(row[6], row[7])
            expected = join_i32(row[8], row[9])
            stable_ms = join_i32(row[10], row[11])
            if row[1] != 0 or not 1 <= channel <= 16 or expected not in (0, 1):
                raise ValueError("WAIT_DI channel/expected value invalid")
            if not 0 <= stable_ms <= 5000 or stable_ms > timeout or any(row[12:15]):
                raise ValueError("WAIT_DI stability/unused fields invalid")
        else:
            raise ValueError(f"Unsupported instruction opcode {opcode}")
    actual_crc = crc32_words(words)
    if expected_crc32 is not None and actual_crc != expected_crc32:
        raise ValueError("Compiled image CRC mismatch")
    return words


def required_capabilities(image_or_words: bytes | Sequence[int]) -> int:
    """Return capability bits needed to execute a compiled program live."""
    words = validate_compiled_image(image_or_words) if isinstance(image_or_words, bytes) else tuple(image_or_words)
    if len(words) < 40 or words[0:2] != (IMAGE_MAGIC, IMAGE_VERSION):
        raise ValueError("Compiled image is invalid")
    required = CAP_SEQUENCER | CAP_VERIFIED_BINDING | CAP_COHERENT_SNAPSHOT
    for pc in range(words[2]):
        row = words[16 + pc * 24:16 + (pc + 1) * 24]
        if row[0] in (1, 2):
            required |= CAP_LATCHED_MOTION_RESULT
        if row[0] == 2:
            required |= CAP_PURE_Z
        if row[0] == 6:
            required |= CAP_FRESH_DI
    return required


def missing_capabilities(image_or_words: bytes | Sequence[int], available: int) -> int:
    if type(available) is not int or not 0 <= available <= 0xFFFF:
        raise ValueError("Capability flags must be a WORD")
    return required_capabilities(image_or_words) & ~available


class ProgramImageStore:
    """Offline reference for bounded staging and selector-published image banks."""

    def __init__(self) -> None:
        self.active_image: bytes | None = None
        self.active_banks: list[bytes | None] = [None, None]
        self.active_bank_index = 0
        self.active_image_generation = 0
        self.active_revision = 0
        self.active_crc32 = 0
        self.upload_id = 0
        self.expected_words = 0
        self.expected_revision = 0
        self.expected_crc32 = 0
        self.next_chunk_index = 0
        self._staging_words: list[int] = []
        self._accepted_chunks: dict[int, tuple[int, ...]] = {}
        self.upload_state = 0
        self.last_error = ""

    @property
    def staging_upload_words(self) -> int:
        return len(self._staging_words)

    def begin(self, upload_id: int, total_words: int, revision: int, image_crc32: int) -> None:
        if self.upload_state == 1:
            raise ValueError("An upload is already receiving")
        if not 1 <= upload_id <= 0xFFFF_FFFF:
            raise ValueError("upload_id must be a nonzero U32")
        if not 40 <= total_words <= MAX_IMAGE_WORDS:
            raise ValueError("Program image length is outside capacity")
        if not 1 <= revision <= 0xFFFF_FFFF or not 0 <= image_crc32 <= 0xFFFF_FFFF:
            raise ValueError("Program revision/CRC invalid")
        self.upload_id = upload_id
        self.expected_words = total_words
        self.expected_revision = revision
        self.expected_crc32 = image_crc32
        self.next_chunk_index = 0
        self._staging_words = []
        self._accepted_chunks = {}
        self.upload_state = 1
        self.last_error = ""

    def accept_chunk(self, upload_id: int, index: int, words: Sequence[int]) -> int:
        payload = tuple(words)
        if self.upload_state != 1 or upload_id != self.upload_id:
            raise ValueError("No matching upload is receiving")
        if not payload or len(payload) > CHUNK_WORDS:
            raise ValueError("Chunk size outside bounds")
        if any(type(word) is not int or not 0 <= word <= 0xFFFF for word in payload):
            raise ValueError("Chunk contains a non-WORD value")
        old = self._accepted_chunks.get(index)
        if old is not None:
            if old != payload:
                raise ValueError("Duplicate chunk payload differs from accepted chunk")
            return self.next_chunk_index
        expected_count = min(CHUNK_WORDS, self.expected_words - len(self._staging_words))
        if index != self.next_chunk_index or len(payload) != expected_count:
            raise ValueError("Chunk is out of order or has an incorrect word count")
        self._accepted_chunks[index] = payload
        self._staging_words.extend(payload)
        self.next_chunk_index += 1
        return self.next_chunk_index

    def commit(self) -> bytes:
        if self.upload_state != 1 or len(self._staging_words) != self.expected_words:
            self.upload_state = 3
            self.last_error = "Staging image is incomplete"
            raise ValueError(self.last_error)
        image = words_to_bytes(self._staging_words)
        try:
            words = validate_compiled_image(image, self.expected_crc32)
            if join_u32(words[8], words[9]) != self.expected_revision:
                raise ValueError("Staged revision does not match image header")
        except ValueError as exc:
            self.upload_state = 3
            self.last_error = str(exc)
            raise
        if (self.active_bank_index not in (0, 1) or
                not 0 <= self.active_image_generation <= 0xFFFF_FFFD or
                self.active_image_generation & 1):
            self.upload_state = 3
            self.last_error = "Active image selector/generation is not stable"
            raise ValueError(self.last_error)

        # Mirror the PLC's dual-bank publication: fill only the inactive bank,
        # update the descriptor while generation is odd, then switch the
        # selector and publish an even generation last. Failed validation above
        # leaves both banks and the active descriptor untouched.
        destination = 1 - self.active_bank_index
        self.active_image_generation += 1
        self.active_banks[destination] = image
        self.active_revision = self.expected_revision
        self.active_crc32 = self.expected_crc32
        self.active_image = image
        self.active_bank_index = destination
        self.active_image_generation += 1
        self.upload_state = 2
        return image

    def reject_commit(self, reason: int) -> None:
        """Mirror the PLC's post-validation gate rejection without swapping active data.

        This models a complete, well-formed staged image that is refused by a
        later integration gate (for example, missing commissioned binding or
        capability). It is intentionally separate from ``commit()``, which
        models successful image validation and atomic selection.
        """
        if self.upload_state != 1 or len(self._staging_words) != self.expected_words:
            raise ValueError("Only a complete receiving image can be rejected at commit")
        if type(reason) is not int or not 1 <= reason <= 15:
            raise ValueError("Commit rejection reason must be a v1 protocol reason")
        self.upload_state = 3
        self.last_error = f"Upload commit rejected: reason {reason}"

    def cancel(self) -> None:
        self._staging_words = []
        self._accepted_chunks = {}
        self.expected_words = 0
        self.expected_revision = 0
        self.expected_crc32 = 0
        self.upload_id = 0
        self.next_chunk_index = 0
        self.upload_state = 0
        self.last_error = ""

