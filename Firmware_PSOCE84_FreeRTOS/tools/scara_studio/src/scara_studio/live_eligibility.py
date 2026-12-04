"""Fail-closed precheck for a future live program upload.

This module only evaluates a local draft and an already-read PLC snapshot. It
does not create requests, open transports, or enable writes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .compiler import CompileResult, compile_project
from .domain import ProgramValidationError
from .live_monitor import LiveStatus
from .protocol import ProgramState, required_capabilities

MAX_LIVE_STATUS_AGE_MS = 1500
EXPECTED_INSTRUCTION_WORDS = 24
EXPECTED_CHUNK_WORDS = 120
EXPECTED_MAX_INSTRUCTIONS = 256
_IDLE_PROGRAM_STATES = {
    ProgramState.EMPTY,
    ProgramState.READY,
    ProgramState.DONE,
    ProgramState.ABORTED,
}


@dataclass(frozen=True)
class LiveDraftAnalysis:
    compiled: CompileResult | None
    blocker: str | None = None


@dataclass(frozen=True)
class LiveEligibilityReport:
    eligible: bool
    blockers: tuple[str, ...]
    required_capabilities: int
    available_capabilities: int
    missing_capabilities: int
    instruction_count: int
    image_crc32: int | None


def analyze_live_draft(document: dict) -> LiveDraftAnalysis:
    """Validate and compile one draft for live use without touching a PLC."""
    try:
        return LiveDraftAnalysis(compile_project(document, for_live=True))
    except ProgramValidationError as exc:
        message = str(exc).lower()
        if "simulation-only" in message or "machine binding" in message:
            blocker = "draft_not_live_bound"
        else:
            blocker = "draft_invalid"
        return LiveDraftAnalysis(None, blocker)
    except (TypeError, ValueError, KeyError):
        return LiveDraftAnalysis(None, "draft_invalid")


def evaluate_live_eligibility(
    draft: LiveDraftAnalysis,
    status: LiveStatus | None,
    now_monotonic_s: float,
    *,
    max_status_age_ms: int = MAX_LIVE_STATUS_AGE_MS,
) -> LiveEligibilityReport:
    """Evaluate upload readiness; a passing result still sends no command."""
    blockers: list[str] = []

    def block(code: str) -> None:
        if code not in blockers:
            blockers.append(code)

    compiled = draft.compiled
    if compiled is None:
        block(draft.blocker or "draft_invalid")
        required = 0
        instruction_count = 0
        image_crc32 = None
    else:
        required = required_capabilities(compiled.image)
        instruction_count = compiled.instruction_count
        image_crc32 = compiled.image_crc32

    available = status.control.capabilities if status is not None else 0
    missing = required & ~available

    if status is None:
        block("status_missing")
    else:
        control = status.control
        runtime = status.runtime

        transport_age_ms = (now_monotonic_s - status.received_monotonic_s) * 1000.0
        snapshot_age_ms = status.snapshot_age_ms(now_monotonic_s)
        if not math.isfinite(transport_age_ms) or not 0 <= transport_age_ms <= max_status_age_ms:
            block("status_stale")
        if not math.isfinite(snapshot_age_ms) or not 0 <= snapshot_age_ms <= max_status_age_ms:
            block("snapshot_stale")

        control_generation = control.snapshot_generation
        if (
            control_generation is None
            or control_generation <= 0
            or control_generation & 1
            or runtime.generation <= 0
            or runtime.generation & 1
        ):
            block("snapshot_incoherent")

        if (
            control.boot_id == 0
            or control.boot_id != runtime.boot_id
            or control.session_id != runtime.session_id
            or control.active_revision != runtime.program_revision
            or control.active_crc32 != runtime.image_crc32
        ):
            block("identity_mismatch")

        if control.session_id == 0 or control.lease_remaining_ms <= 0:
            block("session_inactive")

        if (
            control.max_instructions != EXPECTED_MAX_INSTRUCTIONS
            or control.instruction_words != EXPECTED_INSTRUCTION_WORDS
            or control.max_chunk_words != EXPECTED_CHUNK_WORDS
            or (compiled is not None and instruction_count > control.max_instructions)
        ):
            block("protocol_geometry")

        if missing:
            block("capabilities_missing")

        binding = compiled.machine_binding if compiled is not None else None
        if binding is not None:
            try:
                calibration_fingerprint = int(binding.calibration_fingerprint, 16)
                tool_fingerprint = int(binding.tool_fingerprint, 16)
            except (TypeError, ValueError):
                calibration_fingerprint = tool_fingerprint = 0
            if (
                calibration_fingerprint == 0
                or tool_fingerprint == 0
                or control.calibration_fingerprint != calibration_fingerprint
                or runtime.calibration_fingerprint != calibration_fingerprint
                or control.tool_fingerprint != tool_fingerprint
                or runtime.tool_fingerprint != tool_fingerprint
            ):
                block("binding_mismatch")
        elif compiled is not None:
            block("draft_not_live_bound")

        try:
            program_state = ProgramState(runtime.program_state)
        except ValueError:
            program_state = None
        if program_state not in _IDLE_PROGRAM_STATES:
            block("program_busy")
        if runtime.error != 0 or runtime.controller_fault_word != 0:
            block("controller_fault")
        if runtime.command_owner != 0 or control.command_owner != 0:
            block("controller_owned")
        if control.result == 3:
            block("operation_pending")
        if control.upload_state == 1:
            block("upload_in_progress")

    return LiveEligibilityReport(
        eligible=not blockers,
        blockers=tuple(blockers),
        required_capabilities=required,
        available_capabilities=available,
        missing_capabilities=missing,
        instruction_count=instruction_count,
        image_crc32=image_crc32,
    )
