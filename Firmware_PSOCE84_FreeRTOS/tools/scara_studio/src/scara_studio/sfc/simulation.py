"""Deterministic, virtual-only SFC runner adapter for SCARA Studio."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from ..models import (
    MovePointNode,
    MoveXYCountsNode,
    MoveXYZCountsNode,
    MoveZCountsNode,
    MoveZNode,
    ProgramNode,
    RepeatNode,
    SetAONode,
    SetDOGroupNode,
    SetDONode,
    VacuumCycleNode,
    VacuumNode,
)
from .contract import SFCChart
from .events import ActionResult, ActionTicket, RuntimeEvent, RuntimeEventKind, RuntimeState
from .inputs import DIObservation
from .runtime import SfcRuntime

if TYPE_CHECKING:
    from .runtime import RuntimeSnapshot


_VIRTUAL_MAP_VERSION = 1


@dataclass(frozen=True, slots=True)
class SfcSimulationSnapshot:
    runtime: RuntimeSnapshot
    digital_inputs: tuple[bool, ...]
    digital_outputs: tuple[bool, ...]
    analog_outputs: tuple[int, ...]
    pose_mm: tuple[float, float, float]
    encoder_counts: tuple[int, int, int]
    input_sequence: int | None
    session_id: str
    boot_epoch: str
    link_available: bool
    payload_result: str | None


@dataclass(slots=True)
class _PendingAction:
    ticket: ActionTicket
    node: ProgramNode
    accept_at_ms: int
    complete_at_ms: int
    effects: tuple[tuple[int, ProgramNode], ...] = ()
    accepted: bool = False
    next_effect: int = 0


class SfcSimulation:
    """A manually clocked simulation; it never opens a hardware connection."""

    def __init__(
        self,
        chart: SFCChart,
        *,
        motion_duration_ms: int = 400,
        action_ack_delay_ms: int = 10,
        action_terminal_delay_ms: int = 20,
    ) -> None:
        for name, value, minimum in (
            ("motion_duration_ms", motion_duration_ms, 1),
            ("action_ack_delay_ms", action_ack_delay_ms, 0),
            ("action_terminal_delay_ms", action_terminal_delay_ms, 0),
        ):
            if type(value) is not int or value < minimum:
                raise ValueError(f"{name} must be an integer of at least {minimum}")
        self.chart = chart
        for step in chart.steps:
            for action in step.entry_actions:
                self._bounded_work(action)
        self.motion_duration_ms = motion_duration_ms
        self.action_ack_delay_ms = action_ack_delay_ms
        self.action_terminal_delay_ms = action_terminal_delay_ms
        self._points = {point.id: point for point in chart.points}
        self._nodes = self._index_nodes(chart.steps)
        self._digital_inputs = [False] * 16
        self._digital_outputs = [False] * 4
        self._analog_outputs = [0] * 4
        self._pose = [0.0, 0.0, 0.0]
        self._encoder_counts = [0, 0, 0]
        self._pending: dict[tuple[str, int, str, str], _PendingAction] = {}
        self._last_now_ms: int | None = None
        self._last_sample_ms: int | None = None
        self._sample_sequence = 0
        self._observation: DIObservation | None = None
        self._link_available = True
        self._link_loss_latched = False
        self._input_quality_valid = True
        self._payload_result: str | None = None
        self._started = False
        self._event_sequence = 0
        self._session_id = self._new_identity("sim-session")
        self._boot_epoch = self._new_identity("sim-boot")
        self._runtime = self._new_runtime()

    @staticmethod
    def _bounded_work(node: ProgramNode) -> int:
        """Reject impractical repeat expansion before scheduling or starting."""
        work = 1
        if isinstance(node, RepeatNode):
            work = node.count * sum(SfcSimulation._bounded_work(child) for child in node.children)
        if work > 4096:
            raise ValueError("Simulation entry action exceeds 4096 expanded operations; split the repeated work into Steps")
        return work

    @staticmethod
    def _new_identity(prefix: str) -> str:
        return f"{prefix}-{uuid4().hex}"

    @staticmethod
    def _index_nodes(steps) -> dict[str, ProgramNode]:
        nodes: dict[str, ProgramNode] = {}

        def add(node: ProgramNode) -> None:
            nodes[node.id] = node
            if isinstance(node, RepeatNode):
                for child in node.children:
                    add(child)

        for step in steps:
            for node in step.entry_actions:
                add(node)
        return nodes

    def _new_runtime(self) -> SfcRuntime:
        return SfcRuntime(
            self.chart,
            session_id=self._session_id,
            expected_map_version=_VIRTUAL_MAP_VERSION,
            max_age_ms=700,
            max_gap_ms=250,
            journal_capacity=256,
        )

    def _validate_now(self, now_ms: int) -> None:
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("now_ms must be monotonic integer milliseconds")
        if self._last_now_ms is not None and now_ms < self._last_now_ms:
            raise ValueError("now_ms must not move backwards")
        self._last_now_ms = now_ms

    def _sample_inputs(self, now_ms: int) -> DIObservation:
        if self._last_sample_ms == now_ms and self._observation is not None:
            return self._observation
        self._sample_sequence = (self._sample_sequence + 1) & 0xFFFFFFFF
        image = sum(1 << channel for channel, enabled in enumerate(self._digital_inputs) if enabled)
        self._observation = DIObservation(
            session_id=self._session_id,
            boot_epoch=self._boot_epoch,
            sample_sequence=self._sample_sequence,
            source_timestamp_ms=now_ms & 0xFFFFFFFF,
            image=image,
            valid=self._input_quality_valid,
            source_age_ms=0,
            received_at_ms=now_ms,
            map_version=_VIRTUAL_MAP_VERSION,
            source_schema_version=1,
        )
        self._last_sample_ms = now_ms
        return self._observation

    def start(self, now_ms: int) -> SfcSimulationSnapshot:
        self._validate_now(now_ms)
        if self._started:
            raise RuntimeError("Reset the simulation before starting another run")
        if self._link_loss_latched:
            raise RuntimeError("Reset after simulated link loss before starting another run")
        observation = self._sample_inputs(now_ms) if self._link_available else None
        self._runtime.start(now_ms, self._session_id)
        self._started = True
        self._last_runtime = self._runtime.tick(
            now_ms,
            observation=observation,
            payload_result=self._payload_result,
        )
        self._consume_events(self._last_runtime.events)
        return self.snapshot()

    def tick(self, now_ms: int) -> SfcSimulationSnapshot:
        self._validate_now(now_ms)
        if not self._started:
            raise RuntimeError("Start the simulation before ticking")
        if self._link_loss_latched and self._runtime.snapshot().state not in (
            RuntimeState.COMPLETED,
            RuntimeState.STOPPED,
            RuntimeState.FAULTED,
        ):
            self._runtime.stop(now_ms, reason="simulated_link_loss")
            self._pending.clear()
            self._set_safe_outputs()
            self._last_runtime = self._runtime.snapshot()
            self._consume_events(self._last_runtime.events)
            return self.snapshot()
        if self._link_available:
            if now_ms > (self._last_sample_ms if self._last_sample_ms is not None else -1):
                self._sample_inputs(now_ms)
            observation = self._observation
        else:
            observation = None
        self._last_runtime = self._runtime.tick(
            now_ms,
            observation=observation,
            payload_result=self._payload_result,
        )
        if self._last_runtime.state in (
            RuntimeState.COMPLETED,
            RuntimeState.STOPPED,
            RuntimeState.FAULTED,
        ):
            self._pending.clear()
            if self._last_runtime.state is RuntimeState.FAULTED:
                self._set_safe_outputs()
        else:
            self._process_due_actions(now_ms)
            self._last_runtime = self._runtime.snapshot()
        self._consume_events(self._last_runtime.events)
        return self.snapshot()

    def set_input(self, channel: int, value: bool) -> None:
        if type(channel) is not int or not 1 <= channel <= 16:
            raise ValueError("DI channel must be 1..16")
        if type(value) is not bool:
            raise ValueError("DI value must be boolean")
        self._digital_inputs[channel - 1] = value

    def set_input_quality(self, valid: bool) -> None:
        if type(valid) is not bool:
            raise ValueError("input quality must be boolean")
        self._input_quality_valid = valid

    def set_payload_result(self, result: str | None) -> None:
        """Set an explicit virtual estimate result for previewing payload branches."""
        if result is not None and (type(result) is not str or result not in (
            "underload", "good", "oversize", "overload"
        )):
            raise ValueError("payload result must be underload, good, oversize, overload or None")
        self._payload_result = result

    def set_link_available(self, available: bool) -> None:
        if type(available) is not bool:
            raise ValueError("link availability must be boolean")
        self._link_available = available
        if not available:
            self._link_loss_latched = True

    def stop(self, now_ms: int, reason: str = "operator_stop") -> SfcSimulationSnapshot:
        self._validate_now(now_ms)
        if self._started:
            self._runtime.stop(now_ms, reason=reason)
        self._pending.clear()
        self._digital_outputs[:] = [False] * 4
        self._analog_outputs[:] = [0] * 4
        if self._started:
            self._last_runtime = self._runtime.snapshot()
        return self.snapshot()

    def reset(self) -> SfcSimulationSnapshot:
        state = self._runtime.snapshot().state
        if self._started and state not in {
            RuntimeState.COMPLETED,
            RuntimeState.STOPPED,
            RuntimeState.FAULTED,
            RuntimeState.IDLE,
        }:
            raise RuntimeError("Stop or finish the simulation before resetting")
        self._pending.clear()
        self._digital_inputs[:] = [False] * 16
        self._digital_outputs[:] = [False] * 4
        self._analog_outputs[:] = [0] * 4
        self._pose[:] = [0.0, 0.0, 0.0]
        self._encoder_counts[:] = [0, 0, 0]
        self._sample_sequence = 0
        self._observation = None
        self._last_sample_ms = None
        self._link_available = True
        self._link_loss_latched = False
        self._input_quality_valid = True
        self._payload_result = None
        self._started = False
        self._event_sequence = 0
        self._session_id = self._new_identity("sim-session")
        self._boot_epoch = self._new_identity("sim-boot")
        self._runtime = self._new_runtime()
        self._last_runtime = self._runtime.snapshot()
        return self.snapshot()

    def snapshot(self) -> SfcSimulationSnapshot:
        runtime_snapshot = (
            self._last_runtime if hasattr(self, "_last_runtime") else self._runtime.snapshot()
        )
        return SfcSimulationSnapshot(
            runtime=runtime_snapshot,
            digital_inputs=tuple(self._digital_inputs),
            digital_outputs=tuple(self._digital_outputs),
            analog_outputs=tuple(self._analog_outputs),
            pose_mm=tuple(self._pose),
            encoder_counts=tuple(self._encoder_counts),
            input_sequence=self._observation.sample_sequence if self._observation else None,
            session_id=self._session_id,
            boot_epoch=self._boot_epoch,
            link_available=self._link_available,
            payload_result=self._payload_result,
        )

    def _consume_events(self, events: tuple[RuntimeEvent, ...]) -> None:
        for event in events:
            sequence = event.sequence
            if sequence <= self._event_sequence:
                continue
            self._event_sequence = sequence
            if event.kind is not RuntimeEventKind.ACTION_DISPATCHED or event.action_ticket is None:
                continue
            ticket = event.action_ticket
            action_id = ticket.action_id
            node = self._nodes.get(action_id)
            if node is None:
                raise RuntimeError(f"No simulation action matches dispatched action {action_id!r}")
            if isinstance(node, MoveZCountsNode) and node.payload_estimate is True:
                # A result selected for an earlier simulated estimate cannot
                # decide this action's later payload-result transition.
                self._payload_result = None
            dispatch_ms = event.at_ms
            accept_at_ms = dispatch_ms + self.action_ack_delay_ms
            if isinstance(node, RepeatNode):
                complete_at_ms, effects = self._schedule_repeat(node, accept_at_ms)
            elif isinstance(
                node,
                (MovePointNode, MoveZNode, MoveXYCountsNode, MoveZCountsNode, MoveXYZCountsNode),
            ):
                complete_at_ms = max(
                    accept_at_ms,
                    dispatch_ms + self.motion_duration_ms + self.action_terminal_delay_ms,
                )
                effects = ((complete_at_ms, node),)
            elif isinstance(node, VacuumCycleNode):
                dwell = node.suction_ms if node.action == "suction" else 0
                complete_at_ms = accept_at_ms + dwell + self.action_terminal_delay_ms
                effects = ((accept_at_ms, node),)
            else:
                complete_at_ms = accept_at_ms + self.action_terminal_delay_ms
                effects = ((accept_at_ms, node),)
            self._pending[self._ticket_key(ticket)] = _PendingAction(
                ticket, node, accept_at_ms, complete_at_ms, effects=effects
            )

    @staticmethod
    def _ticket_key(ticket: ActionTicket) -> tuple[str, int, str, str]:
        return (
            ticket.run_id,
            ticket.step_visit_id,
            ticket.action_id,
            ticket.dispatch_id,
        )

    def _process_due_actions(self, now_ms: int) -> None:
        runtime_state = self._runtime.snapshot().state
        if runtime_state in (RuntimeState.COMPLETED, RuntimeState.STOPPED, RuntimeState.FAULTED):
            self._pending.clear()
            return
        for key, pending in tuple(self._pending.items()):
            if not pending.accepted and now_ms >= pending.accept_at_ms:
                if not self._runtime.accept(pending.ticket, now_ms=now_ms):
                    del self._pending[key]
                    continue
                pending.accepted = True
            while (
                pending.accepted
                and pending.next_effect < len(pending.effects)
                and now_ms >= pending.effects[pending.next_effect][0]
            ):
                self._apply_action_effect(pending.effects[pending.next_effect][1])
                pending.next_effect += 1
            if not pending.accepted or now_ms < pending.complete_at_ms:
                continue
            if self._contains_motion(pending.node):
                result = ActionResult.MOTION_DONE
                settled_idle = True
            elif isinstance(pending.node, (VacuumCycleNode, RepeatNode)):
                result = ActionResult.ACTION_DONE
                settled_idle = False
            else:
                result = ActionResult.WRITE_ACK
                settled_idle = False
            self._runtime.complete(
                pending.ticket,
                now_ms=now_ms,
                result=result,
                settled_idle=settled_idle,
            )
            del self._pending[key]

    def _schedule_repeat(
        self, node: RepeatNode, start_ms: int
    ) -> tuple[int, tuple[tuple[int, ProgramNode], ...]]:
        effects: list[tuple[int, ProgramNode]] = []

        def schedule(action: ProgramNode, cursor_ms: int) -> int:
            if isinstance(action, RepeatNode):
                for _ in range(action.count):
                    for child in action.children:
                        cursor_ms = schedule(child, cursor_ms)
                return cursor_ms
            if action.type == "wait_time":
                return cursor_ms + action.duration_ms
            if isinstance(
                action,
                (MovePointNode, MoveZNode, MoveXYCountsNode, MoveZCountsNode, MoveXYZCountsNode),
            ):
                due_ms = cursor_ms + self.motion_duration_ms + self.action_terminal_delay_ms
                effects.append((due_ms, action))
                return due_ms
            due_ms = cursor_ms + self.action_ack_delay_ms
            effects.append((due_ms, action))
            dwell_ms = (
                action.suction_ms
                if isinstance(action, VacuumCycleNode) and action.action == "suction"
                else 0
            )
            return due_ms + dwell_ms + self.action_terminal_delay_ms

        cursor = start_ms
        for _ in range(node.count):
            for child in node.children:
                cursor = schedule(child, cursor)
        return cursor, tuple(effects)

    @staticmethod
    def _contains_motion(node: ProgramNode) -> bool:
        if isinstance(
            node,
            (MovePointNode, MoveZNode, MoveXYCountsNode, MoveZCountsNode, MoveXYZCountsNode),
        ):
            return True
        return isinstance(node, RepeatNode) and any(
            SfcSimulation._contains_motion(child) for child in node.children
        )

    def _apply_action_effect(self, node: ProgramNode) -> None:
        if isinstance(
            node,
            (MovePointNode, MoveZNode, MoveXYCountsNode, MoveZCountsNode, MoveXYZCountsNode),
        ):
            self._apply_motion_endpoint(node)
        else:
            self._apply_action_outputs(node)

    def _apply_action_outputs(self, node: ProgramNode) -> None:
        if isinstance(node, SetDONode):
            self._set_do(node.channel, node.value)
        elif isinstance(node, SetDOGroupNode):
            for channel in node.channels:
                self._set_do(channel, node.value)
        elif isinstance(node, SetAONode):
            if not 1 <= node.channel <= 4:
                raise ValueError("AO channel must be 1..4")
            self._analog_outputs[node.channel - 1] = node.value
        elif isinstance(node, VacuumNode):
            tool = next((item for item in self.chart.tools if item.id == node.tool_id), None)
            if tool is None:
                raise ValueError(f"Unknown vacuum tool {node.tool_id!r}")
            self._set_do(tool.do_channel, tool.on_level if node.enabled else not tool.on_level)
        elif isinstance(node, VacuumCycleNode):
            if node.action == "suction":
                self._set_do(3, False)
                self._set_do(1, True)
                self._set_do(2, True)
            elif node.action == "hold":
                for channel in (1, 2, 3):
                    self._set_do(channel, False)
            else:
                self._set_do(1, False)
                self._set_do(2, False)
                self._set_do(3, True)

    def _set_do(self, channel: int, value: bool) -> None:
        if not 1 <= channel <= 4:
            raise ValueError("DO channel must be physical DO1..DO4")
        self._digital_outputs[channel - 1] = value

    def _set_safe_outputs(self) -> None:
        self._digital_outputs[:] = [False] * 4
        self._analog_outputs[:] = [0] * 4

    def _apply_motion_endpoint(self, node: ProgramNode) -> None:
        if isinstance(node, MovePointNode):
            point = self._points[node.point_id]
            if point.pose_mm is None:
                raise ValueError(f"Point {point.id!r} has no Cartesian pose")
            self._pose[0] = point.pose_mm.x
            self._pose[1] = point.pose_mm.y
            if node.axes == "xyz":
                self._pose[2] = point.pose_mm.z
        elif isinstance(node, MoveZNode):
            self._pose[2] = node.z_mm
        else:
            point = self._points[node.point_id]
            if point.encoder_counts is None:
                raise ValueError(f"Point {point.id!r} has no encoder counts")
            if isinstance(node, MoveXYCountsNode):
                axes = (0, 1)
            elif isinstance(node, MoveZCountsNode):
                axes = (2,)
            else:
                axes = (0, 1, 2)
            for axis in axes:
                self._encoder_counts[axis] = point.encoder_counts[axis]

