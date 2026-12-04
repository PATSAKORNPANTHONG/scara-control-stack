"""Map a live PLC program counter only to its exact compiled source image."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from .compiler import CompileResult
from .live_monitor import LiveStatus
from .protocol import ProgramState

ACTIVE_STATES = {
    ProgramState.RUNNING,
    ProgramState.PAUSING,
    ProgramState.PAUSED,
    ProgramState.STOPPING,
}


@dataclass(frozen=True)
class LiveSourceHighlight:
    boot_id: int
    session_id: int
    run_id: int
    program_revision: int
    image_crc32: int
    instruction_index: int
    source_node_id: str
    occurrence_ordinal: int
    completed: bool = False


def resolve_live_source(
    status: LiveStatus | None,
    compiled: CompileResult | None,
    *,
    now_monotonic_s: float | None = None,
    max_snapshot_age_ms: int = 1500,
) -> LiveSourceHighlight | None:
    """Return a source location only when PLC and compiled-image identity agree.

    Active states require the PLC's source ordinals to match. A fresh DONE
    snapshot must identify the last completed user block by exact source and
    occurrence ordinals. Its PC may be the synthetic END row, so the identity
    must match the last user row at or before that PC.
    """
    if status is None or compiled is None:
        return None
    now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
    snapshot_timestamp = status.snapshot_timestamp_monotonic_s
    if (not math.isfinite(now) or not math.isfinite(snapshot_timestamp) or
            not math.isfinite(status.received_monotonic_s)):
        return None
    snapshot_age_ms = status.snapshot_age_ms(now)
    transport_age_ms = (now - status.received_monotonic_s) * 1000.0
    if (snapshot_age_ms < 0 or snapshot_age_ms > max_snapshot_age_ms or
            transport_age_ms < 0 or transport_age_ms > max_snapshot_age_ms):
        return None
    control = status.control
    runtime = status.runtime
    if (control.boot_id == 0 or control.session_id == 0 or runtime.run_id == 0 or
            control.boot_id != runtime.boot_id or control.session_id != runtime.session_id):
        return None
    if (control.active_revision != runtime.program_revision or
            control.active_crc32 != runtime.image_crc32 or
            runtime.program_revision != compiled.revision or
            runtime.image_crc32 != compiled.image_crc32 or
            runtime.instruction_count != compiled.instruction_count):
        return None
    try:
        program_state = ProgramState(runtime.program_state)
    except ValueError:
        return None
    completed = program_state == ProgramState.DONE
    if program_state in ACTIVE_STATES:
        instruction_index = runtime.active_pc
        if not 0 <= instruction_index < len(compiled.locations):
            return None
        location = compiled.locations[instruction_index]
        if location.source_node_id is None:
            return None
        if (runtime.source_ordinal != location.source_ordinal or
                runtime.occurrence_ordinal != location.occurrence_ordinal):
            return None
    elif completed:
        # The PLC may set LastCompletedPC to its synthetic END row when the run
        # finishes. The completed source ordinals identify the last user row
        # at or before that PC; absent or mismatched identity is not mappable.
        instruction_index = runtime.last_completed_pc
        if (runtime.last_action_result != 1 or instruction_index == 0xFFFF or
                not 0 <= instruction_index < len(compiled.locations)):
            return None
        completed_ordinal = runtime.completed_source_ordinal
        completed_occurrence = runtime.completed_occurrence_ordinal
        prior_source_locations = tuple(
            candidate for candidate in compiled.locations[:instruction_index + 1]
            if candidate.source_node_id is not None
        )
        if not prior_source_locations:
            return None
        location = prior_source_locations[-1]
        if (completed_ordinal == 0 or
                location.source_ordinal != completed_ordinal or
                location.occurrence_ordinal != completed_occurrence):
            return None
        instruction_index = location.instruction_index
    else:
        return None
    return LiveSourceHighlight(
        boot_id=runtime.boot_id,
        session_id=runtime.session_id,
        run_id=runtime.run_id,
        program_revision=runtime.program_revision,
        image_crc32=runtime.image_crc32,
        instruction_index=instruction_index,
        source_node_id=location.source_node_id,
        occurrence_ordinal=location.occurrence_ordinal,
        completed=completed,
    )
