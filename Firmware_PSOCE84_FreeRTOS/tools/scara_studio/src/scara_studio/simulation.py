"""Deterministic, hardware-free interpreter for compiled SCARA programs.

This backend is deliberately illustrative: it does not solve IK, validate a
physical path, or communicate with the robot. Motion blocks update a virtual
Cartesian endpoint after a configurable duration.
"""

from __future__ import annotations

import math
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from .backend import ProgramBackend
from .compiler import (
    HEADER_WORDS,
    INSTRUCTION_WORDS,
    OP_END,
    OP_MOVE_POSE,
    OP_MOVE_Z,
    OP_SET_AO,
    OP_SET_DO,
    OP_WAIT_DI,
    OP_WAIT_MS,
    CompileResult,
    compile_project,
)
from .domain import ProgramDocument, validate_project
from .runtime_model import ActionPhase, ActionResult


class ProgramState(StrEnum):
    EMPTY = "EMPTY"
    READY = "READY"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    DONE = "DONE"
    ABORTED = "ABORTED"
    FAULT = "FAULT"


class RobotState(StrEnum):
    IDLE = "IDLE"
    MOVING = "MOVING"
    DONE = "DONE"
    STOPPED = "STOPPED"
    FAULT = "FAULT"


class SimulationFault(StrEnum):
    """One-shot, virtual-only failure applied to the next matching source node."""

    REJECT = "reject"
    TIMEOUT = "timeout"
    LINK_LOSS = "link_loss"
    STALE_FEEDBACK = "stale_feedback"
    LATE_ACK = "late_ack"
    RESTART = "restart"


@dataclass(frozen=True)
class SimulationEvent:
    timestamp_s: float
    level: str
    message: str
    node_id: str | None = None
    sequence: int = 0
    run_id: int = 0
    action_id: int = 0


@dataclass(frozen=True)
class SimulationSnapshot:
    state: ProgramState
    run_id: int
    robot_state: RobotState
    pc: int
    instruction_count: int
    active_node_id: str | None
    active_occurrence: int
    completed_count: int
    pose_mm: tuple[float, float, float]
    digital_inputs: tuple[bool, ...]
    digital_outputs: tuple[bool, ...]
    analog_outputs: tuple[int, ...]
    fault: str | None
    events: tuple[SimulationEvent, ...]
    action_id: int
    action_phase: ActionPhase
    action_result: ActionResult


@dataclass
class _Active:
    pc: int
    opcode: int
    started_s: float
    deadline_s: float
    stable_since_s: float | None = None
    action_id: int = 0
    timeout_deadline_s: float | None = None
    ack_deadline_s: float | None = None
    injected_fault: SimulationFault | None = None
    late_ack_delay_ms: int = 0


@dataclass(frozen=True)
class _LateAck:
    due_s: float
    run_id: int
    action_id: int
    node_id: str | None


def _as_i32(high: int, low: int) -> int:
    value = (high << 16) | low
    return value - 0x100000000 if value & 0x80000000 else value


def _decode_rows(compiled: CompileResult) -> tuple[tuple[int, ...], ...]:
    rows: list[tuple[int, ...]] = []
    for index in range(compiled.instruction_count):
        start = (HEADER_WORDS + index * INSTRUCTION_WORDS) * 2
        rows.append(struct.unpack(">24H", compiled.image[start : start + 48]))
    return tuple(rows)


class SimulationBackend(
    ProgramBackend[dict | ProgramDocument, CompileResult, SimulationSnapshot, SimulationEvent]
):
    """A manually clockable simulation service suitable for GUI and tests."""

    mode = "simulation"

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        motion_duration_ms: int = 400,
        vacuum_response_ms: int = 100,
        action_ack_delay_ms: int = 10,
        action_terminal_delay_ms: int = 20,
        event_limit: int = 500,
    ) -> None:
        if (motion_duration_ms < 1 or vacuum_response_ms < 0 or
                action_ack_delay_ms < 0 or action_terminal_delay_ms < 0 or event_limit < 1):
            raise ValueError("Simulation timing values or event capacity are out of range")
        self._clock = clock
        self.motion_duration_ms = motion_duration_ms
        self.vacuum_response_ms = vacuum_response_ms
        self.action_ack_delay_ms = action_ack_delay_ms
        self.action_terminal_delay_ms = action_terminal_delay_ms
        self.event_limit = event_limit
        self._state = ProgramState.EMPTY
        self._robot_state = RobotState.IDLE
        self._compiled: CompileResult | None = None
        self._rows: tuple[tuple[int, ...], ...] = ()
        self._document: ProgramDocument | None = None
        self._pc = 0
        self._active: _Active | None = None
        self._step_mode = False
        self._step_start_completed = 0
        self._pause_requested = False
        self._pose = [0.0, 0.0, 0.0]
        self._di = [False] * 16
        self._do = [False] * 16
        self._ao = [0] * 4
        self._events: list[SimulationEvent] = []
        self._event_sequence = 0
        self._run_id = 0
        self._next_run_id = 1
        self._completed = 0
        self._fault: str | None = None
        self._action_id = 0
        self._next_action_id = 1
        self._action_phase = ActionPhase.IDLE
        self._action_result = ActionResult.NONE
        self._fault_injections: dict[str, list[tuple[SimulationFault, int]]] = {}
        self._late_acks: list[_LateAck] = []
        self._di_transitions: dict[int, tuple[float, bool]] = {}
        self._vacuum_by_do: dict[int, tuple[int, bool, bool]] = {}

    def load(self, data: dict | ProgramDocument) -> CompileResult:
        """Load an offline draft. Loading never creates a machine connection."""
        if self._state in (ProgramState.RUNNING, ProgramState.PAUSED):
            raise RuntimeError("Cannot replace the uploaded simulation snapshot while a run is active")
        raw = data.data if isinstance(data, ProgramDocument) else data
        document = validate_project(raw, for_live=False)
        compiled = compile_project(document)
        self._document = document
        self._compiled = compiled
        self._rows = _decode_rows(compiled)
        self._pc = 0
        self._active = None
        self._step_mode = False
        self._step_start_completed = 0
        self._pause_requested = False
        self._pose = [0.0, 0.0, 0.0]
        self._di = [False] * 16
        self._do = [False] * 16
        self._ao = [0] * 4
        self._events = []
        self._run_id = 0
        self._action_id = 0
        self._next_action_id = 1
        self._action_phase = ActionPhase.IDLE
        self._action_result = ActionResult.NONE
        self._completed = 0
        self._fault = None
        self._fault_injections = {}
        self._late_acks = []
        self._di_transitions = {}
        self._vacuum_by_do = {}
        for tool in document.data["tools"]:
            if tool["vacuum_ok_di"] is not None:
                self._vacuum_by_do[tool["do_channel"]] = (
                    tool["vacuum_ok_di"], tool["on_level"], tool["vacuum_ok_level"]
                )
        self._state = ProgramState.READY
        self._robot_state = RobotState.IDLE
        self._event("info", f"Loaded offline program {document.data['name']!r}; physical I/O is disabled.")
        return compiled

    def connect(self) -> None:
        """Activate the local simulator; this never opens a socket or device."""

    def status(self) -> SimulationSnapshot:
        return self.snapshot()

    @property
    def source_node_ids(self) -> tuple[str, ...]:
        """Source IDs in the currently loaded (uploaded-to-simulation) snapshot."""
        if self._compiled is None:
            return ()
        return tuple(dict.fromkeys(
            location.source_node_id for location in self._compiled.locations
            if location.source_node_id is not None
        ))

    @property
    def loaded_document_id(self) -> str | None:
        return self._document.data["document_id"] if self._document is not None else None

    @property
    def loaded_revision(self) -> int | None:
        return self._document.data["revision"] if self._document is not None else None

    def upload(self, data: dict | ProgramDocument) -> CompileResult:
        """Load a program into the simulator; no PLC upload is performed."""
        return self.load(data)

    def events(self, after_sequence: int = 0) -> tuple[SimulationEvent, ...]:
        if isinstance(after_sequence, bool) or not isinstance(after_sequence, int) or after_sequence < 0:
            raise ValueError("after_sequence must be a nonnegative integer")
        return tuple(event for event in self._events if event.sequence > after_sequence)

    def run(self) -> None:
        if self._state == ProgramState.PAUSED:
            self.resume()
            return
        if self._state != ProgramState.READY:
            raise RuntimeError(f"Run is not allowed from terminal state {self._state}; reset first")
        self._begin_run()
        self._state = ProgramState.RUNNING
        self._step_mode = False
        self._pause_requested = False
        self._event("info", "Simulation running.")

    def step(self) -> None:
        if self._state not in (ProgramState.READY, ProgramState.PAUSED):
            raise RuntimeError(f"Step is not allowed from terminal state {self._state}; reset first")
        if self._state == ProgramState.READY:
            self._begin_run()
        self._state = ProgramState.RUNNING
        self._step_mode = True
        self._step_start_completed = self._completed
        self._pause_requested = False
        self._event("info", "Simulation stepping one compiled instruction.")

    def pause(self) -> None:
        if self._state == ProgramState.RUNNING:
            self._pause_requested = True
            self._event("info", "Pause requested; it takes effect at the next instruction boundary.")

    def resume(self) -> None:
        if self._state != ProgramState.PAUSED:
            raise RuntimeError("Resume is allowed only from PAUSED")
        self._state = ProgramState.RUNNING
        self._step_mode = False
        self._pause_requested = False
        self._event("info", "Simulation resumed.")

    def stop(self) -> None:
        if self._state in (ProgramState.RUNNING, ProgramState.PAUSED):
            node_id = self._active_node_id()
            self._active = None
            self._state = ProgramState.ABORTED
            self._robot_state = RobotState.STOPPED
            self._pause_requested = False
            self._event("warning", "Simulation stopped; explicit reset is required before another run.", node_id)

    def reset(self) -> None:
        if self._state not in (ProgramState.DONE, ProgramState.ABORTED, ProgramState.FAULT):
            raise RuntimeError("Reset is available only after a terminal simulation state")
        if self._compiled is None:
            self._state = ProgramState.EMPTY
            return
        self._pc = 0
        self._active = None
        self._completed = 0
        self._fault = None
        self._run_id = 0
        self._action_id = 0
        self._action_phase = ActionPhase.IDLE
        self._action_result = ActionResult.NONE
        self._robot_state = RobotState.IDLE
        self._step_mode = False
        self._step_start_completed = 0
        self._pause_requested = False
        self._state = ProgramState.READY
        self._event("info", "Simulation reset to the first instruction.")

    def set_di(self, channel: int, value: bool) -> None:
        if not 1 <= channel <= 16:
            raise ValueError("DI channel must be in 1..16")
        self._di[channel - 1] = bool(value)
        self._di_transitions.pop(channel, None)
        self._event("info", f"Simulation DI{channel} set to {int(value)} (virtual input only).")

    def virtual_jog_endpoint(self, axis: int, delta_mm: float) -> None:
        """Move the illustrative Cartesian endpoint; this is not joint jog or IK."""
        if isinstance(axis, bool) or not isinstance(axis, int) or axis not in (0, 1, 2):
            raise ValueError("Virtual endpoint axis must be X=0, Y=1, or Z=2")
        if isinstance(delta_mm, bool) or not isinstance(delta_mm, (int, float)) or not math.isfinite(delta_mm):
            raise ValueError("Virtual endpoint increment must be a finite number")
        if delta_mm == 0 or abs(delta_mm) > 100:
            raise ValueError("Virtual endpoint increment must be nonzero and within ±100 mm")
        self._require_manual_simulation_idle()
        target = self._pose[axis] + float(delta_mm)
        if not -1000 <= target <= 1000:
            raise ValueError("Virtual endpoint preview is limited to ±1000 mm per axis")
        self._pose[axis] = target
        self._robot_state = RobotState.IDLE
        axis_name = "XYZ"[axis]
        self._event("info", f"Virtual endpoint jog {axis_name} by {delta_mm:g} mm; no IK or hardware motion.")

    def virtual_set_origin(self) -> None:
        """Set the virtual endpoint preview to the display origin, not machine HOME."""
        self._require_manual_simulation_idle()
        self._pose[:] = [0.0, 0.0, 0.0]
        self._robot_state = RobotState.IDLE
        self._event("info", "Virtual preview origin set to X/Y/Z = 0 mm; no homing command was sent.")

    def virtual_set_do(self, channel: int, value: bool) -> None:
        """Set a simulated DO only; output operations never leave the simulator."""
        if isinstance(channel, bool) or not isinstance(channel, int) or not 1 <= channel <= 16:
            raise ValueError("Virtual DO channel must be an integer in 1..16")
        if type(value) is not bool:
            raise TypeError("Virtual DO value must be bool")
        self._require_manual_simulation_idle()
        self._do[channel - 1] = value
        self._event("info", f"Simulation DO{channel} set to {int(value)} (virtual output only).")

    def _require_manual_simulation_idle(self) -> None:
        if self._state in (ProgramState.RUNNING, ProgramState.PAUSED):
            raise RuntimeError("Virtual manual preview controls are locked while the simulation is RUNNING or PAUSED")

    def inject_fault(
        self,
        node_id: str,
        fault: SimulationFault | str,
        *,
        late_ack_delay_ms: int = 100,
    ) -> None:
        """Queue a one-shot fault for the next execution of ``node_id``.

        Faults are consumed only by dispatched motion/output actions. They are
        deterministic test controls and never affect a PLC or physical device.
        """
        if self._compiled is None:
            raise RuntimeError("Load a simulation program before injecting a fault")
        if not isinstance(node_id, str) or not node_id:
            raise ValueError("node_id must be a non-empty source node ID")
        known_nodes = {location.source_node_id for location in self._compiled.locations
                       if location.source_node_id is not None}
        if node_id not in known_nodes:
            raise ValueError(f"Unknown simulation source node {node_id!r}")
        try:
            normalized_fault = SimulationFault(fault)
        except ValueError as exc:
            raise ValueError(f"Unsupported simulation fault {fault!r}") from exc
        if (isinstance(late_ack_delay_ms, bool) or not isinstance(late_ack_delay_ms, int) or
                late_ack_delay_ms < 1):
            raise ValueError("late_ack_delay_ms must be a positive integer")
        self._fault_injections.setdefault(node_id, []).append((normalized_fault, late_ack_delay_ms))
        self._event("warning", f"Queued one-shot {normalized_fault.value} injection for {node_id}.", node_id)

    def clear_fault_injections(self) -> None:
        """Discard queued virtual faults without changing the running instruction."""
        count = sum(len(items) for items in self._fault_injections.values())
        self._fault_injections.clear()
        self._event("info", f"Cleared {count} queued simulation fault injection(s).")

    def tick(self) -> SimulationSnapshot:
        """Advance due timers and instant actions using the injected clock."""
        now = self._clock()
        self._report_due_late_acks(now)
        if self._state != ProgramState.RUNNING:
            return self.snapshot()
        self._apply_due_di_transitions(now)
        if self._active is not None and not self._advance_active(now):
            return self.snapshot()

        # Allow a burst of immediate I/O instructions, but yield frequently so
        # a GUI timer cannot be starved by a long list of zero-duration blocks.
        for _ in range(32):
            if self._state != ProgramState.RUNNING:
                break
            if self._pause_requested or (self._step_mode and self._completed > self._step_start_completed):
                self._state = ProgramState.PAUSED
                self._pause_requested = False
                self._step_mode = False
                self._event("info", "Paused at an instruction boundary.")
                break
            if self._compiled is None or self._pc >= len(self._rows):
                self._fail("Program counter is outside the compiled image.")
                break
            row = self._rows[self._pc]
            opcode = row[0]
            if opcode == OP_END:
                self._completed += 1
                self._pc += 1
                self._state = ProgramState.DONE
                self._event("success", "Program reached END.")
                break
            timeout_ms = (row[16] << 16) | row[17]
            timeout_deadline = now + timeout_ms / 1000.0
            active = _Active(self._pc, opcode, now, timeout_deadline,
                             timeout_deadline_s=timeout_deadline)
            self._active = active
            if opcode in (OP_MOVE_POSE, OP_MOVE_Z):
                self._start_action(active, now)
                break
            if opcode == OP_WAIT_MS:
                duration_ms = _as_i32(row[6], row[7])
                active.deadline_s = now + duration_ms / 1000.0
                self._event("active", f"Started {self._opcode_name(opcode)}.", self._active_node_id())
                break
            if opcode == OP_WAIT_DI:
                self._event("active", f"Started {self._opcode_name(opcode)}.", self._active_node_id())
                channel = _as_i32(row[6], row[7])
                if not 1 <= channel <= 16:
                    self._fail(f"Compiled WAIT_DI channel {channel} is out of range.")
                    break
                if self._advance_wait_di(active, now):
                    self._complete_active(now)
                    continue
                break
            if opcode in (OP_SET_DO, OP_SET_AO):
                self._start_action(active, now)
                break
            self._fail(f"Unsupported simulated opcode {opcode}.")
            break
        return self.snapshot()

    def snapshot(self) -> SimulationSnapshot:
        active_occurrence = 0
        active_node = None
        if self._compiled and self._active and self._active.pc < len(self._compiled.locations):
            location = self._compiled.locations[self._active.pc]
            active_node = location.source_node_id
            active_occurrence = location.occurrence_ordinal
        return SimulationSnapshot(
            self._state,
            self._run_id,
            self._robot_state,
            self._pc,
            self._compiled.instruction_count if self._compiled else 0,
            active_node,
            active_occurrence,
            self._completed,
            tuple(self._pose),
            tuple(self._di),
            tuple(self._do),
            tuple(self._ao),
            self._fault,
            tuple(self._events),
            self._action_id,
            self._action_phase,
            self._action_result,
        )

    def _advance_active(self, now: float) -> bool:
        assert self._active is not None
        active = self._active
        row = self._rows[active.pc]
        if active.action_id:
            return self._advance_action(active, now)
        if active.opcode == OP_WAIT_MS:
            if active.timeout_deadline_s is not None and now >= active.timeout_deadline_s and now < active.deadline_s:
                self._fail("WAIT_MS timed out before its duration elapsed.")
                return False
            if now < active.deadline_s:
                return False
            self._complete_active(now)
            return True
        if active.opcode == OP_WAIT_DI:
            if self._advance_wait_di(active, now):
                self._complete_active(now)
                return True
            if now >= active.deadline_s:
                self._fail(f"WAIT_DI timed out on DI{_as_i32(row[6], row[7])}.")
            return False
        self._fail(f"Invalid active opcode {active.opcode}.")
        return False

    def _start_action(self, active: _Active, now: float) -> None:
        node_id = self._active_node_id()
        if self._next_action_id > 0xFFFF_FFFF:
            self._fail("Simulation action ID exhausted; create a fresh backend before rollover.")
            return
        active.action_id = self._next_action_id
        self._action_id = active.action_id
        self._next_action_id += 1
        active.injected_fault, active.late_ack_delay_ms = self._take_fault(node_id)
        assert active.timeout_deadline_s is not None
        active.ack_deadline_s = now + self.action_ack_delay_ms / 1000.0
        if active.injected_fault == SimulationFault.LATE_ACK:
            active.ack_deadline_s = active.timeout_deadline_s + active.late_ack_delay_ms / 1000.0
        self._action_phase = ActionPhase.WAIT_ACCEPT
        self._action_result = ActionResult.NONE
        action_id = active.action_id
        self._event("dispatch", f"Dispatched action #{action_id}; waiting for acceptance ACK.",
                    node_id, action_id=action_id)

    def _advance_action(self, active: _Active, now: float) -> bool:
        assert active.timeout_deadline_s is not None
        assert active.ack_deadline_s is not None
        node_id = self._active_node_id()
        action_id = active.action_id

        if self._action_phase == ActionPhase.WAIT_ACCEPT:
            if active.injected_fault == SimulationFault.LINK_LOSS:
                self._fail("Simulated link loss before action acceptance ACK.", ActionResult.FAULT)
                return False
            if now >= active.timeout_deadline_s:
                self._fail("Timed out waiting for action acceptance ACK.", ActionResult.TIMEOUT)
                return False
            if now < active.ack_deadline_s:
                return False
            if active.injected_fault == SimulationFault.REJECT:
                self._fail("Action was rejected by the simulated controller.", ActionResult.REJECTED)
                return False
            self._action_phase = ActionPhase.WAIT_TERMINAL
            self._event("accepted", f"Action #{action_id} acceptance ACK received; awaiting terminal result.",
                        node_id, action_id=action_id)
            if active.opcode in (OP_MOVE_POSE, OP_MOVE_Z):
                self._robot_state = RobotState.MOVING
                active.deadline_s = active.ack_deadline_s + self.motion_duration_ms / 1000.0
            else:
                self._execute_output(self._rows[active.pc], now)
                if self._state == ProgramState.FAULT:
                    return False
                active.deadline_s = now + self.action_terminal_delay_ms / 1000.0
            if active.injected_fault == SimulationFault.TIMEOUT:
                return False
            if active.injected_fault == SimulationFault.RESTART:
                self._fail(
                    "Simulated controller restart after acceptance ACK; terminal result was invalidated.",
                    ActionResult.FAULT,
                )
                return False
            if active.injected_fault == SimulationFault.STALE_FEEDBACK:
                return False

        if now >= active.timeout_deadline_s:
            self._fail("Timed out waiting for action terminal result.", ActionResult.TIMEOUT)
            return False
        if now < active.deadline_s:
            return False
        if active.injected_fault == SimulationFault.STALE_FEEDBACK:
            self._fail("Simulated stale feedback; terminal success cannot be confirmed.", ActionResult.FAULT)
            return False
        self._complete_active(now)
        return True

    def _take_fault(self, node_id: str | None) -> tuple[SimulationFault | None, int]:
        if node_id is None:
            return None, 0
        queued = self._fault_injections.get(node_id)
        if not queued:
            return None, 0
        result = queued.pop(0)
        if not queued:
            del self._fault_injections[node_id]
        return result

    def _advance_wait_di(self, active: _Active, now: float) -> bool:
        row = self._rows[active.pc]
        channel = _as_i32(row[6], row[7])
        expected = bool(_as_i32(row[8], row[9]))
        stable_ms = _as_i32(row[10], row[11])
        if self._di[channel - 1] != expected:
            active.stable_since_s = None
            return False
        if active.stable_since_s is None:
            active.stable_since_s = now
        return now - active.stable_since_s >= stable_ms / 1000.0

    def _complete_active(self, now: float) -> None:
        assert self._active is not None
        active = self._active
        row = self._rows[active.pc]
        if active.opcode == OP_MOVE_POSE:
            values = [_as_i32(row[i], row[i + 1]) / 1000.0 for i in (6, 8, 10)]
            for axis in range(3):
                if row[1] & (1 << axis):
                    self._pose[axis] = values[axis]
            self._robot_state = RobotState.DONE
        elif active.opcode == OP_MOVE_Z:
            self._pose[2] = _as_i32(row[6], row[7]) / 1000.0
            self._robot_state = RobotState.DONE
        node_id = self._active_node_id()
        if active.action_id:
            self._action_phase = ActionPhase.SUCCESS
            self._action_result = ActionResult.SUCCESS
            self._event("terminal", f"Action #{active.action_id} terminal result: SUCCESS.",
                        node_id, action_id=active.action_id)
        else:
            self._event("success", f"Completed {self._opcode_name(active.opcode)}.", node_id)
        self._pc = active.pc + 1
        self._active = None
        self._completed += 1

    def _execute_output(self, row: tuple[int, ...], now: float) -> None:
        channel, value = _as_i32(row[6], row[7]), _as_i32(row[8], row[9])
        if row[0] == OP_SET_DO:
            if not 1 <= channel <= 16 or value not in (0, 1):
                self._fail(f"Compiled SET_DO channel/value invalid: {channel}/{value}.")
                return
            self._do[channel - 1] = bool(value)
            mapping = self._vacuum_by_do.get(channel)
            if mapping:
                di_channel, on_level, success_level = mapping
                enabled = bool(value) == on_level
                self._di_transitions[di_channel] = (
                    now + self.vacuum_response_ms / 1000.0,
                    success_level if enabled else not success_level,
                )
        else:
            if not 1 <= channel <= 4:
                self._fail(f"Compiled SET_AO channel {channel} is out of range.")
                return
            self._ao[channel - 1] = value

    def _apply_due_di_transitions(self, now: float) -> None:
        for channel, (deadline, value) in tuple(self._di_transitions.items()):
            if now >= deadline:
                self._di[channel - 1] = value
                del self._di_transitions[channel]
                self._event("info", f"Simulated sensor DI{channel} changed to {int(value)}.")

    def _active_node_id(self) -> str | None:
        if self._compiled is None or self._active is None:
            return None
        return self._compiled.locations[self._active.pc].source_node_id

    def _event(self, level: str, message: str, node_id: str | None = None,
               *, action_id: int = 0, run_id: int | None = None) -> None:
        self._event_sequence += 1
        self._events.append(SimulationEvent(
            self._clock(), level, message, node_id, self._event_sequence,
            self._run_id if run_id is None else run_id, action_id,
        ))
        if len(self._events) > self.event_limit:
            del self._events[: len(self._events) - self.event_limit]

    def _begin_run(self) -> None:
        if self._next_run_id > 0xFFFF_FFFF:
            raise RuntimeError("Simulation run ID exhausted; create a fresh backend before rollover")
        self._run_id = self._next_run_id
        self._next_run_id += 1

    def _fail(self, reason: str, action_result: ActionResult = ActionResult.FAULT) -> None:
        node_id = self._active_node_id()
        active = self._active
        action_id = active.action_id if active is not None else 0
        if (self._active and self._active.opcode in (OP_MOVE_POSE, OP_MOVE_Z) and
                action_result != ActionResult.REJECTED):
            self._robot_state = RobotState.FAULT
        if active and active.action_id:
            self._action_phase = ActionPhase.FAILURE
            self._action_result = action_result
            if (active.injected_fault == SimulationFault.LATE_ACK and
                    active.ack_deadline_s is not None):
                self._late_acks.append(_LateAck(
                    active.ack_deadline_s, self._run_id, active.action_id, node_id,
                ))
        self._fault = reason
        self._active = None
        self._state = ProgramState.FAULT
        self._event("error", reason, node_id, action_id=action_id)

    def _report_due_late_acks(self, now: float) -> None:
        pending: list[_LateAck] = []
        for late_ack in self._late_acks:
            if now >= late_ack.due_s:
                self._event(
                    "warning",
                    f"Late acceptance ACK for action #{late_ack.action_id} ignored after terminal timeout.",
                    late_ack.node_id,
                    action_id=late_ack.action_id,
                    run_id=late_ack.run_id,
                )
            else:
                pending.append(late_ack)
        self._late_acks = pending

    @staticmethod
    def _opcode_name(opcode: int) -> str:
        return {
            OP_MOVE_POSE: "Move to point",
            OP_MOVE_Z: "Move Z",
            OP_SET_DO: "Set digital output",
            OP_SET_AO: "Set analog output",
            OP_WAIT_MS: "Wait time",
            OP_WAIT_DI: "Wait digital input",
            OP_END: "End",
        }.get(opcode, f"Opcode {opcode}")
