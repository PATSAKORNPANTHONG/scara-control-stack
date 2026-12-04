"""Deterministic encoder for the proposed CODESYS visual-program protocol."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from typing import Any

from .domain import DIRECT_PSOC_ONLY_NODE_TYPES, ProgramDocument, validate_project
from .models import MachineBinding, TypedProgramDocument
from .units import millimetres_to_micrometres

IMAGE_MAGIC = 0x5052
IMAGE_VERSION = 1
HEADER_WORDS = 16
INSTRUCTION_WORDS = 24
MAX_INSTRUCTIONS = 256
MAX_REPEAT_DEPTH = 4
MAX_REPEAT_COUNT = 100
MAX_IMAGE_WORDS = HEADER_WORDS + MAX_INSTRUCTIONS * INSTRUCTION_WORDS

OP_MOVE_POSE = 1
OP_MOVE_Z = 2
OP_SET_DO = 3
OP_SET_AO = 4
OP_WAIT_MS = 5
OP_WAIT_DI = 6
OP_END = 255


@dataclass(frozen=True)
class InstructionLocation:
    instruction_index: int
    source_node_id: str | None
    source_ordinal: int
    occurrence_ordinal: int
    repeat_path: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class CompiledInstruction:
    """Immutable decoded instruction plus its exact 24-WORD wire row."""

    instruction_index: int
    opcode: int
    axis_mask: int
    arguments: tuple[int, int, int]
    speed_rpm: int
    acceleration: int
    elbow: int
    timeout_ms: int
    location: InstructionLocation
    wire_words: tuple[int, ...]


@dataclass(frozen=True)
class CompileResult:
    document_id: str
    revision: int
    image: bytes
    image_crc32: int
    instruction_count: int
    locations: tuple[InstructionLocation, ...]
    instructions: tuple[CompiledInstruction, ...]
    machine_binding: MachineBinding | None

    @property
    def total_words(self) -> int:
        return len(self.image) // 2


def _words_u32(value: int) -> tuple[int, int]:
    if not 0 <= value <= 0xFFFFFFFF:
        raise ValueError(f"U32 out of range: {value}")
    return (value >> 16) & 0xFFFF, value & 0xFFFF


def _words_i32(value: int) -> tuple[int, int]:
    if not -0x80000000 <= value <= 0x7FFFFFFF:
        raise ValueError(f"DINT out of range: {value}")
    return _words_u32(value & 0xFFFFFFFF)


def _words(values: list[int] | tuple[int, ...]) -> bytes:
    if any(not isinstance(value, int) or not 0 <= value <= 0xFFFF for value in values):
        raise ValueError("Compiled image contains a non-WORD value")
    return struct.pack(f">{len(values)}H", *values)


def _reject_direct_psoc_features(document: ProgramDocument) -> None:
    if document.data.get("codesys_execution") == "encoder_counts":
        raise ValueError("CODESYS encoder-count recipes use the OPC UA count runner, not the Cartesian compiler")
    loop_count = document.data.get("sequence_loop_count", 1)
    if type(loop_count) is not int or not 0 <= loop_count <= 1000:
        raise ValueError("sequence_loop_count must be an integer from 0 through 1000")
    if loop_count == 0:
        raise ValueError("CODESYS compiler does not support continuous sequence loops (sequence_loop_count=0)")

    def visit(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            kind = node["type"]
            if kind in DIRECT_PSOC_ONLY_NODE_TYPES:
                raise ValueError(f"CODESYS compiler does not support Direct PSoC node {kind!r}")
            if kind == "repeat":
                visit(node["children"])

    visit(document.data["blocks"])


class _Compiler:
    def __init__(self, document: ProgramDocument) -> None:
        self.document = document.data
        self.points = {point["id"]: point for point in self.document["points"]}
        self.tools = {tool["id"]: tool for tool in self.document["tools"]}
        self.ordinals: dict[str, int] = {}
        self.occurrences: dict[str, int] = {}
        self.rows: list[list[int]] = []
        self.locations: list[InstructionLocation] = []
        self.instructions: list[CompiledInstruction] = []
        self._assign_ordinals(self.document["blocks"])

    def _assign_ordinals(self, nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            if node["type"] != "repeat":
                self.ordinals[node["id"]] = len(self.ordinals) + 1
            else:
                self.ordinals[node["id"]] = len(self.ordinals) + 1
                self._assign_ordinals(node["children"])

    def _emit(self, node: dict[str, Any], repeat_path: tuple[tuple[str, int], ...], opcode: int,
              axis_mask: int = 0, args: tuple[int, int, int] = (0, 0, 0),
              speed: int = 0, acceleration: int = 0, elbow: int = 0,
              timeout_ms: int = 1, *, source_occurrence: int | None = None) -> None:
        node_id = node["id"]
        if source_occurrence is None:
            occurrence = self.occurrences.get(node_id, 0) + 1
            self.occurrences[node_id] = occurrence
        else:
            occurrence = source_occurrence
        ordinal = self.ordinals[node_id]
        row = [0] * INSTRUCTION_WORDS
        row[0:2] = [opcode, axis_mask]
        row[2:4] = _words_u32(ordinal)
        # First occurrence outside a Repeat is encoded as zero. Repeated
        # occurrences are 1-based; repeat_path disambiguates nested groups.
        repeat_ordinal = occurrence if repeat_path else 0
        row[4:6] = _words_u32(repeat_ordinal)
        for offset, argument in zip((6, 8, 10), args):
            row[offset:offset + 2] = _words_i32(argument)
        row[12] = speed
        row[13] = acceleration
        row[14] = elbow & 0xFFFF
        row[16:18] = _words_u32(timeout_ms)
        index = len(self.rows)
        self.rows.append(row)
        location = InstructionLocation(index, node_id, ordinal, repeat_ordinal, repeat_path)
        self.locations.append(location)
        self.instructions.append(CompiledInstruction(
            instruction_index=index,
            opcode=opcode,
            axis_mask=axis_mask,
            arguments=args,
            speed_rpm=speed,
            acceleration=acceleration,
            elbow=elbow,
            timeout_ms=timeout_ms,
            location=location,
            wire_words=tuple(row),
        ))
        if len(self.rows) > MAX_INSTRUCTIONS - 1:
            raise ValueError(f"Compiled program exceeds {MAX_INSTRUCTIONS} instructions including END")

    def _compile_nodes(self, nodes: list[dict[str, Any]], repeat_path: tuple[tuple[str, int], ...] = (), depth: int = 0) -> None:
        for node in nodes:
            kind = node["type"]
            if kind == "repeat":
                if depth >= MAX_REPEAT_DEPTH or not 1 <= int(node["count"]) <= MAX_REPEAT_COUNT:
                    raise ValueError("Repeat limit exceeded")
                for iteration in range(1, int(node["count"]) + 1):
                    self._compile_nodes(node["children"], repeat_path + ((node["id"], iteration),), depth + 1)
                continue

            timeout = int(node.get("timeout_ms", 0))
            if kind == "move_point":
                pose = self.points[node["point_id"]]["pose_mm"]
                mask = 3 if node["axes"] == "xy" else 7
                elbow = {"auto": -1, "down": 0, "up": 1}[node["elbow"]]
                args = tuple(millimetres_to_micrometres(float(pose[axis])) for axis in ("x", "y", "z"))
                self._emit(node, repeat_path, OP_MOVE_POSE, mask, args, int(node["speed_rpm"]), int(node["acceleration"]), elbow, timeout)
            elif kind == "move_z":
                z_um = millimetres_to_micrometres(float(node["z_mm"]))
                self._emit(node, repeat_path, OP_MOVE_Z, 4, (z_um, 0, 0), int(node["speed_rpm"]), int(node["acceleration"]), 0, timeout)
            elif kind == "vacuum":
                tool = self.tools[node["tool_id"]]
                logical_on = bool(node["enabled"])
                value = int(tool["on_level"] if logical_on else not tool["on_level"])
                self._emit(node, repeat_path, OP_SET_DO, 0, (int(tool["do_channel"]), value, 0), timeout_ms=timeout)
            elif kind == "vacuum_cycle":
                action = node["action"]
                dwell_ms = int(node["suction_ms"])
                if action == "suction":
                    operations = (
                        (OP_SET_DO, (3, 0, 0), 2000),
                        (OP_SET_DO, (1, 1, 0), 2000),
                        (OP_SET_DO, (2, 1, 0), 2000),
                        (OP_WAIT_MS, (dwell_ms, 0, 0), dwell_ms + 5000),
                    )
                elif action == "hold":
                    operations = (
                        (OP_SET_DO, (1, 0, 0), 2000),
                        (OP_SET_DO, (2, 0, 0), 2000),
                        (OP_SET_DO, (3, 0, 0), 2000),
                    )
                elif action == "release":
                    operations = (
                        (OP_SET_DO, (1, 0, 0), 2000),
                        (OP_SET_DO, (2, 0, 0), 2000),
                        (OP_SET_DO, (3, 1, 0), 2000),
                    )
                else:
                    raise ValueError(f"Unsupported vacuum cycle action {action!r}")

                node_id = node["id"]
                source_occurrence = self.occurrences.get(node_id, 0) + 1
                self.occurrences[node_id] = source_occurrence
                for opcode, args, operation_timeout in operations:
                    self._emit(
                        node,
                        repeat_path,
                        opcode,
                        0,
                        args,
                        timeout_ms=operation_timeout,
                        source_occurrence=source_occurrence,
                    )
            elif kind == "set_do":
                self._emit(node, repeat_path, OP_SET_DO, 0, (int(node["channel"]), int(bool(node["value"])), 0), timeout_ms=timeout)
            elif kind == "set_ao":
                self._emit(node, repeat_path, OP_SET_AO, 0, (int(node["channel"]), int(node["value"]), 0), timeout_ms=timeout)
            elif kind == "wait_time":
                duration = int(node["duration_ms"])
                self._emit(node, repeat_path, OP_WAIT_MS, 0, (duration, 0, 0), timeout_ms=duration + 5000)
            elif kind == "wait_di":
                self._emit(node, repeat_path, OP_WAIT_DI, 0,
                           (int(node["channel"]), int(bool(node["expected"])), int(node["stable_ms"])),
                           timeout_ms=int(node["timeout_ms"]))
            else:
                raise ValueError(f"Unsupported instruction {kind!r}")

    def compile(self) -> CompileResult:
        loop_count = self.document.get("sequence_loop_count", 1)
        for iteration in range(1, loop_count + 1):
            # Keep root-loop identity in the source map without inventing a block node.
            repeat_path = (("__sequence_loop__", iteration),) if loop_count > 1 else ()
            self._compile_nodes(self.document["blocks"], repeat_path=repeat_path)
        if not 0 < len(self.rows) + 1 <= MAX_INSTRUCTIONS:
            raise ValueError("Program must compile to 1..255 instructions plus END")
        end_index = len(self.rows)
        end = [0] * INSTRUCTION_WORDS
        end[0] = OP_END
        self.rows.append(end)
        end_location = InstructionLocation(end_index, None, 0, 0, ())
        self.locations.append(end_location)
        self.instructions.append(CompiledInstruction(
            instruction_index=end_index,
            opcode=OP_END,
            axis_mask=0,
            arguments=(0, 0, 0),
            speed_rpm=0,
            acceleration=0,
            elbow=0,
            timeout_ms=0,
            location=end_location,
            wire_words=tuple(end),
        ))

        count = len(self.rows)
        total_words = HEADER_WORDS + count * INSTRUCTION_WORDS
        calibration = self.document["machine_binding"]
        calibration_crc = int(calibration["calibration_fingerprint"], 16) if calibration else 0
        tool_crc = int(calibration["tool_fingerprint"], 16) if calibration else 0
        header = [0] * HEADER_WORDS
        header[0:4] = [IMAGE_MAGIC, IMAGE_VERSION, count, INSTRUCTION_WORDS]
        header[4:6] = _words_u32(calibration_crc)
        header[6:8] = _words_u32(tool_crc)
        header[8:10] = _words_u32(int(self.document["revision"]))
        header[10:12] = _words_u32(total_words)
        image = _words(header) + b"".join(_words(row) for row in self.rows)
        machine_binding = (
            MachineBinding.from_mapping(calibration) if calibration is not None else None
        )
        return CompileResult(
            self.document["document_id"],
            int(self.document["revision"]),
            image,
            zlib.crc32(image) & 0xFFFFFFFF,
            count,
            tuple(self.locations),
            tuple(self.instructions),
            machine_binding,
        )


def compile_project(
    data: dict[str, Any] | ProgramDocument | TypedProgramDocument,
    *,
    for_live: bool = False,
) -> CompileResult:
    if isinstance(data, TypedProgramDocument):
        document = validate_project(data.to_mapping(), for_live=for_live)
    else:
        document = data if isinstance(data, ProgramDocument) else validate_project(data, for_live=for_live)
    if for_live:
        document = validate_project(document.data, for_live=True)
    _reject_direct_psoc_features(document)
    return _Compiler(document).compile()
