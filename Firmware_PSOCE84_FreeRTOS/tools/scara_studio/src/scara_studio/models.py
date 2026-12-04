"""Immutable, typed authoring and compiled-instruction models.

The JSON schema remains the persistence and interchange format. These models
provide a safer in-process representation without changing that schema.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, fields
from types import MappingProxyType
from typing import Any, Literal, Mapping, TypeAlias

from .payload_tag import mass_grams_to_milligrams

PointSource: TypeAlias = Literal["manual", "teach", "simulation"]
FaultOutputPolicy: TypeAlias = Literal["hold_last", "set_off"]
Axes: TypeAlias = Literal["xy", "xyz"]
Elbow: TypeAlias = Literal["auto", "down", "up"]
VacuumCycleAction: TypeAlias = Literal["suction", "hold", "release"]
PayloadTagPhase: TypeAlias = Literal["picking", "lifting", "finished", "aborted", "clear"]
ExecutionMode: TypeAlias = Literal["codesys", "direct_psoc"]


def _json_bool(value: Any, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a JSON boolean")
    return value


def _json_int(value: Any, field_name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{field_name} must be a JSON integer")
    return value


def _json_number(value: Any, field_name: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{field_name} must be a JSON number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{field_name} must be a finite JSON number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field_name} must be a finite JSON number")
    if type(value) is int and number.as_integer_ratio() != (value, 1):
        raise ValueError(f"{field_name} cannot be represented without loss")
    return number


def _payload_mass_g(value: Any) -> float:
    number = _json_number(value, "mass_g")
    try:
        mass_grams_to_milligrams(value)
    except ValueError as exc:
        raise ValueError(f"mass_g: {exc}") from exc
    return number


def _encoder_counts(value: Any) -> tuple[int, int, int]:
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError("encoder_counts must be a JSON array of three signed 32-bit integers")
    counts = tuple(_json_int(item, f"encoder_counts[{index}]") for index, item in enumerate(value))
    if any(not -0x80000000 <= count <= 0x7FFFFFFF for count in counts):
        raise ValueError("encoder_counts values must be signed 32-bit integers")
    return counts


@dataclass(frozen=True)
class CartesianPoseMM:
    x: float
    y: float
    z: float

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> CartesianPoseMM:
        return cls(
            _json_number(value["x"], "pose_mm.x"),
            _json_number(value["y"], "pose_mm.y"),
            _json_number(value["z"], "pose_mm.z"),
        )

    def to_mapping(self) -> dict[str, float]:
        return {"x": self.x, "y": self.y, "z": self.z}


@dataclass(frozen=True)
class PointProvenance:
    source: PointSource
    calibration_fingerprint: str | None
    actual_counts: tuple[int, int, int] | None = None
    captured_at: str | None = None

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> PointProvenance:
        counts = value.get("actual_counts")
        if counts is not None and not isinstance(counts, list):
            raise ValueError("actual_counts must be a JSON array")
        return cls(
            source=value["source"],
            calibration_fingerprint=value["calibration_fingerprint"],
            actual_counts=(
                tuple(_json_int(item, f"actual_counts[{index}]") for index, item in enumerate(counts))
                if counts is not None
                else None
            ),
            captured_at=value.get("captured_at"),
        )

    def to_mapping(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "source": self.source,
            "calibration_fingerprint": self.calibration_fingerprint,
        }
        if self.actual_counts is not None:
            value["actual_counts"] = list(self.actual_counts)
        if self.captured_at is not None:
            value["captured_at"] = self.captured_at
        return value


@dataclass(frozen=True)
class ProgramPoint:
    id: str
    name: str
    pose_mm: CartesianPoseMM | None
    provenance: PointProvenance
    encoder_counts: tuple[int, int, int] | None = None

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> ProgramPoint:
        return cls(
            id=value["id"],
            name=value["name"],
            pose_mm=CartesianPoseMM.from_mapping(value["pose_mm"]) if "pose_mm" in value else None,
            provenance=PointProvenance.from_mapping(value["provenance"]),
            encoder_counts=(
                _encoder_counts(value["encoder_counts"]) if "encoder_counts" in value else None
            ),
        )

    def to_mapping(self) -> dict[str, Any]:
        result: dict[str, Any] = {"id": self.id, "name": self.name, "provenance": self.provenance.to_mapping()}
        if self.pose_mm is not None:
            result["pose_mm"] = self.pose_mm.to_mapping()
        if self.encoder_counts is not None:
            result["encoder_counts"] = list(self.encoder_counts)
        return result


@dataclass(frozen=True)
class VacuumTool:
    id: str
    name: str
    do_channel: int
    on_level: bool
    vacuum_ok_di: int | None
    vacuum_ok_level: bool
    fault_output_policy: FaultOutputPolicy
    type: Literal["vacuum"] = field(default="vacuum", init=False)

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> VacuumTool:
        return cls(
            id=value["id"],
            name=value["name"],
            do_channel=_json_int(value["do_channel"], "do_channel"),
            on_level=_json_bool(value["on_level"], "on_level"),
            vacuum_ok_di=(
                _json_int(value["vacuum_ok_di"], "vacuum_ok_di")
                if value["vacuum_ok_di"] is not None
                else None
            ),
            vacuum_ok_level=_json_bool(value["vacuum_ok_level"], "vacuum_ok_level"),
            fault_output_policy=value["fault_output_policy"],
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "do_channel": self.do_channel,
            "on_level": self.on_level,
            "vacuum_ok_di": self.vacuum_ok_di,
            "vacuum_ok_level": self.vacuum_ok_level,
            "fault_output_policy": self.fault_output_policy,
        }


@dataclass(frozen=True)
class MachineBinding:
    machine_id: str
    calibration_fingerprint: str
    tool_fingerprint: str
    verified_at: str

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> MachineBinding:
        return cls(
            machine_id=value["machine_id"],
            calibration_fingerprint=value["calibration_fingerprint"],
            tool_fingerprint=value["tool_fingerprint"],
            verified_at=value["verified_at"],
        )

    def to_mapping(self) -> dict[str, str]:
        return {
            "machine_id": self.machine_id,
            "calibration_fingerprint": self.calibration_fingerprint,
            "tool_fingerprint": self.tool_fingerprint,
            "verified_at": self.verified_at,
        }


@dataclass(frozen=True)
class MovePointNode:
    id: str
    point_id: str
    axes: Axes
    speed_rpm: int
    acceleration: int
    elbow: Elbow
    timeout_ms: int
    type: Literal["move_point"] = field(default="move_point", init=False)


@dataclass(frozen=True)
class MoveZNode:
    id: str
    z_mm: float
    speed_rpm: int
    acceleration: int
    timeout_ms: int
    type: Literal["move_z"] = field(default="move_z", init=False)


@dataclass(frozen=True)
class VacuumNode:
    id: str
    tool_id: str
    enabled: bool
    timeout_ms: int
    type: Literal["vacuum"] = field(default="vacuum", init=False)


@dataclass(frozen=True)
class VacuumCycleNode:
    id: str
    action: VacuumCycleAction
    suction_ms: int
    type: Literal["vacuum_cycle"] = field(default="vacuum_cycle", init=False)


@dataclass(frozen=True)
class SetDONode:
    id: str
    channel: int
    value: bool
    timeout_ms: int
    marks_no_payload: bool | None = None
    type: Literal["set_do"] = field(default="set_do", init=False)


@dataclass(frozen=True)
class SetDOGroupNode:
    id: str
    channels: tuple[int, ...]
    value: bool
    timeout_ms: int
    marks_no_payload: bool | None = None
    type: Literal["set_do_group"] = field(default="set_do_group", init=False)


@dataclass(frozen=True)
class MoveXYCountsNode:
    id: str
    point_id: str
    speed_rpm: int
    acceleration: int
    timeout_ms: int
    type: Literal["move_xy_counts"] = field(default="move_xy_counts", init=False)


@dataclass(frozen=True)
class MoveZCountsNode:
    id: str
    point_id: str
    speed_rpm: int
    acceleration: int
    timeout_ms: int
    payload_capture: PayloadCapture | None = None
    payload_estimate: bool | None = None
    type: Literal["move_z_counts"] = field(default="move_z_counts", init=False)


@dataclass(frozen=True)
class MoveXYZCountsNode:
    id: str
    point_id: str
    speed_rpm: int
    acceleration: int
    timeout_ms: int
    type: Literal["move_xyz_counts"] = field(default="move_xyz_counts", init=False)


@dataclass(frozen=True)
class SetAONode:
    id: str
    channel: int
    value: int
    timeout_ms: int
    type: Literal["set_ao"] = field(default="set_ao", init=False)


@dataclass(frozen=True)
class WaitTimeNode:
    id: str
    duration_ms: int
    type: Literal["wait_time"] = field(default="wait_time", init=False)


@dataclass(frozen=True)
class WaitDINode:
    id: str
    channel: int
    expected: bool
    stable_ms: int
    timeout_ms: int
    type: Literal["wait_di"] = field(default="wait_di", init=False)


@dataclass(frozen=True)
class PayloadTagNode:
    id: str
    phase: PayloadTagPhase
    mass_g: float
    mass_known: bool
    timeout_ms: int
    type: Literal["payload_tag"] = field(default="payload_tag", init=False)


@dataclass(frozen=True)
class PayloadCapture:
    mass_g: float
    mass_known: bool

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> PayloadCapture:
        mass_g = _payload_mass_g(value["mass_g"])
        mass_known = _json_bool(value["mass_known"], "payload_capture.mass_known")
        if not mass_known and mass_g != 0:
            raise ValueError("Unknown payload mass must be stored as zero grams")
        return cls(mass_g, mass_known)

    def to_mapping(self) -> dict[str, float | bool]:
        return {"mass_g": self.mass_g, "mass_known": self.mass_known}


@dataclass(frozen=True)
class RepeatNode:
    id: str
    count: int
    children: tuple[ProgramNode, ...]
    type: Literal["repeat"] = field(default="repeat", init=False)


ProgramNode: TypeAlias = (
    MovePointNode | MoveZNode | MoveXYCountsNode | MoveZCountsNode | MoveXYZCountsNode | VacuumNode | VacuumCycleNode |
    SetDONode | SetDOGroupNode | SetAONode | WaitTimeNode | WaitDINode | PayloadTagNode | RepeatNode
)


def node_from_mapping(value: dict[str, Any]) -> ProgramNode:
    kind = value["type"]
    if kind == "move_point":
        return MovePointNode(
            value["id"], value["point_id"], value["axes"], _json_int(value["speed_rpm"], "speed_rpm"),
            _json_int(value["acceleration"], "acceleration"), value["elbow"],
            _json_int(value["timeout_ms"], "timeout_ms"),
        )
    if kind == "move_z":
        return MoveZNode(
            value["id"], _json_number(value["z_mm"], "z_mm"), _json_int(value["speed_rpm"], "speed_rpm"),
            _json_int(value["acceleration"], "acceleration"), _json_int(value["timeout_ms"], "timeout_ms"),
        )
    if kind in {"move_xy_counts", "move_z_counts", "move_xyz_counts"}:
        if kind == "move_z_counts":
            return MoveZCountsNode(
                value["id"], value["point_id"], _json_int(value["speed_rpm"], "speed_rpm"),
                _json_int(value["acceleration"], "acceleration"),
                _json_int(value["timeout_ms"], "timeout_ms"),
                PayloadCapture.from_mapping(value["payload_capture"])
                if "payload_capture" in value else None,
                _json_bool(value["payload_estimate"], "payload_estimate")
                if "payload_estimate" in value else None,
            )
        node_type = {
            "move_xy_counts": MoveXYCountsNode,
            "move_xyz_counts": MoveXYZCountsNode,
        }[kind]
        return node_type(
            value["id"], value["point_id"], _json_int(value["speed_rpm"], "speed_rpm"),
            _json_int(value["acceleration"], "acceleration"), _json_int(value["timeout_ms"], "timeout_ms"),
        )
    if kind == "vacuum":
        return VacuumNode(
            value["id"], value["tool_id"], _json_bool(value["enabled"], "enabled"),
            _json_int(value["timeout_ms"], "timeout_ms"),
        )
    if kind == "vacuum_cycle":
        return VacuumCycleNode(
            value["id"], value["action"], _json_int(value["suction_ms"], "suction_ms"),
        )
    if kind == "set_do":
        return SetDONode(
            value["id"], _json_int(value["channel"], "channel"), _json_bool(value["value"], "value"),
            _json_int(value["timeout_ms"], "timeout_ms"),
            _json_bool(value["marks_no_payload"], "marks_no_payload")
            if "marks_no_payload" in value else None,
        )
    if kind == "set_do_group":
        channels = value["channels"]
        if not isinstance(channels, list):
            raise ValueError("channels must be a JSON array")
        return SetDOGroupNode(
            value["id"], tuple(_json_int(channel, "channels") for channel in channels),
            _json_bool(value["value"], "value"), _json_int(value["timeout_ms"], "timeout_ms"),
            _json_bool(value["marks_no_payload"], "marks_no_payload")
            if "marks_no_payload" in value else None,
        )
    if kind == "set_ao":
        return SetAONode(
            value["id"], _json_int(value["channel"], "channel"), _json_int(value["value"], "value"),
            _json_int(value["timeout_ms"], "timeout_ms"),
        )
    if kind == "wait_time":
        return WaitTimeNode(value["id"], _json_int(value["duration_ms"], "duration_ms"))
    if kind == "wait_di":
        return WaitDINode(
            value["id"], _json_int(value["channel"], "channel"), _json_bool(value["expected"], "expected"),
            _json_int(value["stable_ms"], "stable_ms"), _json_int(value["timeout_ms"], "timeout_ms"),
        )
    if kind == "payload_tag":
        return PayloadTagNode(
            value["id"], value["phase"], _payload_mass_g(value["mass_g"]),
            _json_bool(value["mass_known"], "mass_known"),
            _json_int(value["timeout_ms"], "timeout_ms"),
        )
    if kind == "repeat":
        return RepeatNode(
            value["id"], _json_int(value["count"], "count"),
            tuple(node_from_mapping(child) for child in value["children"]),
        )
    raise ValueError(f"Unsupported program node type: {kind!r}")


def node_to_mapping(node: ProgramNode) -> dict[str, Any]:
    result = {item.name: getattr(node, item.name) for item in fields(node)}
    if isinstance(node, SetDOGroupNode):
        result["channels"] = list(node.channels)
    if isinstance(node, (SetDONode, SetDOGroupNode)) and node.marks_no_payload is None:
        result.pop("marks_no_payload")
    if isinstance(node, MoveZCountsNode):
        if node.payload_capture is None:
            result.pop("payload_capture")
        else:
            result["payload_capture"] = node.payload_capture.to_mapping()
        if node.payload_estimate is None:
            result.pop("payload_estimate")
    if isinstance(node, RepeatNode):
        result["children"] = [node_to_mapping(child) for child in node.children]
    return result


@dataclass(frozen=True)
class TypedProgramDocument:
    schema_version: int
    document_id: str
    name: str
    revision: int
    simulation_only: bool
    machine_binding: MachineBinding | None
    points: tuple[ProgramPoint, ...]
    tools: tuple[VacuumTool, ...]
    blocks: tuple[ProgramNode, ...]
    description: str | None = None
    editor_layout_json: str | None = None
    execution_mode: ExecutionMode | None = None
    codesys_execution: Literal["encoder_counts"] | None = None
    do_names: Mapping[str, str] | None = None
    sequence_loop_count: int = 1
    _sequence_loop_count_present: bool = field(default=True, repr=False, compare=False)

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> TypedProgramDocument:
        profile = value.get("codesys_execution")
        if profile is not None and (
            profile != "encoder_counts" or value.get("execution_mode", "codesys") != "codesys"
        ):
            raise ValueError("codesys_execution must select encoder_counts in CODESYS mode")
        layout = value.get("editor_layout")
        return cls(
            schema_version=_json_int(value["schema_version"], "schema_version"),
            document_id=value["document_id"],
            name=value["name"],
            revision=_json_int(value["revision"], "revision"),
            simulation_only=_json_bool(value["simulation_only"], "simulation_only"),
            machine_binding=(MachineBinding.from_mapping(value["machine_binding"])
                             if value["machine_binding"] is not None else None),
            points=tuple(ProgramPoint.from_mapping(item) for item in value["points"]),
            tools=tuple(VacuumTool.from_mapping(item) for item in value["tools"]),
            blocks=tuple(node_from_mapping(item) for item in value["blocks"]),
            description=value.get("description"),
            editor_layout_json=(json.dumps(layout, sort_keys=True, separators=(",", ":"), allow_nan=False)
                                if layout is not None else None),
            execution_mode=value.get("execution_mode"),
            codesys_execution=value.get("codesys_execution"),
            do_names=MappingProxyType(dict(value["do_names"])) if "do_names" in value else None,
            sequence_loop_count=(
                _json_int(value["sequence_loop_count"], "sequence_loop_count")
                if "sequence_loop_count" in value else 1
            ),
            _sequence_loop_count_present="sequence_loop_count" in value,
        )

    def to_mapping(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "schema_version": self.schema_version,
            "document_id": self.document_id,
            "name": self.name,
            "revision": self.revision,
            "simulation_only": self.simulation_only,
            "machine_binding": self.machine_binding.to_mapping() if self.machine_binding else None,
            "points": [point.to_mapping() for point in self.points],
            "tools": [tool.to_mapping() for tool in self.tools],
            "blocks": [node_to_mapping(node) for node in self.blocks],
        }
        if self.description is not None:
            result["description"] = self.description
        if self.editor_layout_json is not None:
            result["editor_layout"] = json.loads(self.editor_layout_json)
        if self.execution_mode is not None:
            result["execution_mode"] = self.execution_mode
        if self.codesys_execution is not None:
            result["codesys_execution"] = self.codesys_execution
        if self.do_names is not None:
            result["do_names"] = dict(self.do_names)
        if self._sequence_loop_count_present:
            result["sequence_loop_count"] = self.sequence_loop_count
        return result
