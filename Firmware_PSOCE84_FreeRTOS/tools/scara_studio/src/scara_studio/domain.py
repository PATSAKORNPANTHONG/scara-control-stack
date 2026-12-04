"""UI-independent source document validation and typed validation errors."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .hardware_status import (
    DEFAULT_DAMAGED_DO_CHANNELS,
    PHYSICAL_DO_CHANNEL_COUNT,
    normalize_damaged_do_channels,
)
from .models import ExecutionMode, TypedProgramDocument
from .payload_tag import mass_grams_to_milligrams

DIRECT_PSOC_DISABLED_DO_CHANNELS = DEFAULT_DAMAGED_DO_CHANNELS
DEFAULT_MOTION_SPEED_RPM = 300
DIRECT_PSOC_ONLY_NODE_TYPES = frozenset(("move_xy_counts", "move_z_counts", "move_xyz_counts", "set_do_group", "payload_tag"))


class ProgramValidationError(ValueError):
    """Validation error with an optional source node/document path."""

    def __init__(self, message: str, path: str = "") -> None:
        self.path = path
        super().__init__(f"{path}: {message}" if path else message)


@dataclass(frozen=True)
class ProgramDocument:
    """Validated project data; use ``copy_data`` before applying an edit."""

    data: dict[str, Any]

    @property
    def revision(self) -> int:
        return int(self.data["revision"])

    @property
    def simulation_only(self) -> bool:
        return bool(self.data["simulation_only"])

    def copy_data(self) -> dict[str, Any]:
        return json.loads(json.dumps(self.data, allow_nan=False))

    @property
    def typed(self) -> TypedProgramDocument:
        """Return the validated document as immutable per-kind models."""
        return TypedProgramDocument.from_mapping(self.data)


def execution_mode(document: ProgramDocument | TypedProgramDocument | dict[str, Any]) -> ExecutionMode:
    """Return the selected execution mode, treating legacy documents as CodeSys."""
    if isinstance(document, ProgramDocument):
        value = document.data
    elif isinstance(document, TypedProgramDocument):
        return document.execution_mode or "codesys"
    else:
        value = document
    return value.get("execution_mode", "codesys")


def uses_count_backend(document: ProgramDocument | TypedProgramDocument | dict[str, Any]) -> bool:
    """Select count execution explicitly; legacy PLC Cartesian recipes stay distinct."""
    if isinstance(document, ProgramDocument):
        value = document.data
    elif isinstance(document, TypedProgramDocument):
        value = document.to_mapping()
    else:
        value = document
    mode = execution_mode(value)
    return mode == "direct_psoc" or (
        mode == "codesys" and value.get("codesys_execution") == "encoder_counts"
    )


def _reject_constant(token: str) -> None:
    raise ValueError(f"Non-finite JSON numeric value is forbidden: {token}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def load_schema() -> dict[str, Any]:
    raw = files("scara_studio.data").joinpath("program.schema.json").read_text(encoding="utf-8")
    return json.loads(raw)


def parse_project_bytes(raw: bytes) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8-sig")
        return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ProgramValidationError(f"Could not parse project JSON: {exc}") from exc


def _iter_nodes(nodes: Iterable[dict[str, Any]], path: str = "blocks"):
    for index, node in enumerate(nodes):
        node_path = f"{path}[{index}]"
        yield node, node_path
        if node.get("type") == "repeat":
            yield from _iter_nodes(node.get("children", []), f"{node_path}.children")


def _iter_values(value: Any, path: str = ""):
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ProgramValidationError("Numeric value must be finite", path)
    elif isinstance(value, dict):
        for key, item in value.items():
            _iter_values(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _iter_values(item, f"{path}[{index}]")


def _semantic_validate(data: dict[str, Any], *, for_live: bool) -> None:
    if data.get("codesys_execution") is not None and execution_mode(data) != "codesys":
        raise ProgramValidationError("codesys_execution requires CODESYS mode", "codesys_execution")
    if "sequence_loop_count" in data and type(data["sequence_loop_count"]) is not int:
        raise ProgramValidationError("sequence_loop_count must be a JSON integer", "sequence_loop_count")

    points = {point["id"]: point for point in data["points"]}
    tools = {tool["id"]: tool for tool in data["tools"]}
    all_ids = [data["document_id"], *points.keys(), *tools.keys()]
    source_nodes = list(_iter_nodes(data["blocks"]))
    all_ids.extend(node["id"] for node, _ in source_nodes)
    if len(all_ids) != len(set(all_ids)):
        raise ProgramValidationError("Document, point, tool, and node IDs must be globally unique")

    used_do: dict[int, str] = {}
    for tool in tools.values():
        channel = int(tool["do_channel"])
        other = used_do.get(channel)
        if other:
            raise ProgramValidationError(f"Vacuum tools {other!r} and {tool['id']!r} both claim DO channel {channel}")
        used_do[channel] = tool["id"]

    compiled_count = 1  # reserved END instruction
    for node, path in source_nodes:
        kind = node["type"]
        if kind in {"move_point", "move_xy_counts", "move_z_counts", "move_xyz_counts"}:
            point = points.get(node["point_id"])
            if point is None:
                raise ProgramValidationError(f"Unknown point {node['point_id']!r}", path)
            if kind == "move_point" and "pose_mm" not in point:
                raise ProgramValidationError(
                    f"Point {node['point_id']!r} has no pose_mm for Cartesian motion", path
                )
            if kind in {"move_xy_counts", "move_z_counts", "move_xyz_counts"} and "encoder_counts" not in point:
                raise ProgramValidationError(
                    f"Point {node['point_id']!r} has no encoder_counts for count motion", path
                )
        if kind == "vacuum" and node["tool_id"] not in tools:
            raise ProgramValidationError(f"Unknown tool {node['tool_id']!r}", path)
        if kind == "wait_di" and node["stable_ms"] > node["timeout_ms"]:
            raise ProgramValidationError("Stable interval cannot exceed the instruction timeout", path)
        if kind == "move_z_counts" and "payload_capture" in node:
            payload_capture = node["payload_capture"]
            try:
                mass_grams_to_milligrams(payload_capture["mass_g"])
            except ValueError as exc:
                raise ProgramValidationError(str(exc), path) from exc
            if not payload_capture["mass_known"] and payload_capture["mass_g"] != 0:
                raise ProgramValidationError(
                    "Unknown payload mass must be stored as zero grams", path
                )
        if kind == "payload_tag":
            try:
                mass_grams_to_milligrams(node["mass_g"])
            except ValueError as exc:
                raise ProgramValidationError(str(exc), path) from exc
            if not node["mass_known"] and node["mass_g"] != 0:
                raise ProgramValidationError(
                    "Unknown payload mass must be stored as zero grams", path
                )
            if node["phase"] == "clear" and (
                node["mass_known"] or node["mass_g"] != 0
            ):
                raise ProgramValidationError(
                    "Clear payload tags must have unknown zero mass", path
                )
        if kind == "set_ao":
            channel, value = int(node["channel"]), int(node["value"])
            low, high = (0, 10000) if channel <= 2 else (4000, 20000)
            if not low <= value <= high:
                unit = "mV" if channel <= 2 else "microamps"
                raise ProgramValidationError(f"AO channel {channel} must be {low}..{high} {unit}", path)
        if kind == "repeat":
            depth = path.count(".children[") + 1
            if depth > 4:
                raise ProgramValidationError("Repeat nesting is limited to depth 4", path)
            if not node["children"]:
                raise ProgramValidationError("Repeat must contain at least one block", path)
            # The compiler performs exact expansion with a hard early capacity limit.
        else:
            compiled_count += 1

    if data["simulation_only"] and for_live:
        raise ProgramValidationError("Simulation-only documents cannot be uploaded to a machine")
    if for_live and data["machine_binding"] is None:
        raise ProgramValidationError("A verified machine binding is required for live upload")
    if (
        not for_live
        and not data["simulation_only"]
        and data["machine_binding"] is None
        and not uses_count_backend(data)
    ):
        raise ProgramValidationError("A non-simulation document requires a machine binding")


def validate_project(data: Any, *, for_live: bool = False) -> ProgramDocument:
    if not isinstance(data, dict):
        raise ProgramValidationError("Project root must be a JSON object")
    _iter_values(data)
    validator = Draft202012Validator(load_schema(), format_checker=FormatChecker())
    issues = sorted(validator.iter_errors(data), key=lambda error: tuple(str(part) for part in error.absolute_path))
    if issues:
        issue = issues[0]
        path = ".".join(str(part) for part in issue.absolute_path)
        raise ProgramValidationError(issue.message, path)
    _semantic_validate(data, for_live=for_live)
    return ProgramDocument(json.loads(json.dumps(data, allow_nan=False)))


def validate_execution_mode(
    document: ProgramDocument | dict[str, Any],
    mode: str | None = None,
    *,
    damaged_do_channels: Iterable[int] | None = None,
    allow_hosted_codesys_count_payload_estimate: bool = False,
) -> list[str]:
    """Return mode-specific execution blockers without changing the document.

    The hosted CODESYS count runner may opt into Direct-compatible estimate
    markers. General CODESYS validation remains fail-closed by default.
    """
    data = document.data if isinstance(document, ProgramDocument) else document
    selected_mode = execution_mode(data) if mode is None else mode
    codesys_counts = selected_mode == "codesys" and data.get("codesys_execution") == "encoder_counts"
    physical_do_errors = (
        [] if data.get("simulation_only") is True else _physical_do_scope_errors(data)
    )
    if selected_mode == "codesys" and not codesys_counts:
        errors = list(physical_do_errors)
        loop_count = data.get("sequence_loop_count", 1)
        if type(loop_count) is not int or not 0 <= loop_count <= 1000:
            errors.append("sequence_loop_count must be an integer from 0 through 1000.")
        elif loop_count == 0:
            errors.append("CODESYS does not support continuous sequence loops (sequence_loop_count=0).")
        for node, _ in _iter_nodes(data.get("blocks", [])):
            if node.get("type") == "move_z_counts" and node.get("payload_estimate") is True:
                errors.append(
                    f"Block {node.get('id')}: CODESYS does not support the Direct PSoC weight estimate."
                )
            elif node.get("type") in DIRECT_PSOC_ONLY_NODE_TYPES:
                errors.append(
                    f"Block {node.get('id')}: CODESYS does not support Direct PSoC node {node.get('type')!r}."
                )
        return errors
    if selected_mode != "direct_psoc" and not codesys_counts:
        return [f"Unsupported execution mode: {selected_mode!r}"]

    try:
        disabled_do_channels = normalize_damaged_do_channels(
            DEFAULT_DAMAGED_DO_CHANNELS if damaged_do_channels is None else damaged_do_channels
        )
    except ValueError as exc:
        return [f"Invalid damaged DO channel configuration: {exc}"]

    try:
        validated = validate_project(data)
    except ProgramValidationError as exc:
        return [str(exc)]

    safe_data = validated.data
    errors: list[str] = list(physical_do_errors)
    if codesys_counts:
        for node, _path in _iter_nodes(safe_data["blocks"]):
            if node.get("type") == "payload_tag":
                errors.append(
                    f"Block {node['id']}: CODESYS OPC UA count backend does not support Direct PSoC node 'payload_tag'."
                )
            elif (
                node.get("type") == "move_z_counts"
                and node.get("payload_estimate") is True
                and allow_hosted_codesys_count_payload_estimate is not True
            ):
                errors.append(
                    f"Block {node['id']}: CODESYS OPC UA count backend does not support the Direct PSoC weight estimate."
                )
            elif node.get("type") == "move_z_counts" and "payload_capture" in node:
                errors.append(
                    f"Block {node['id']}: CODESYS OPC UA count backend does not support Direct PSoC payload capture."
                )
    if safe_data["simulation_only"]:
        errors.append(
            "Direct PSoC physical execution is blocked because this document is marked simulation-only."
        )

    tools = {tool["id"]: tool for tool in safe_data["tools"]}

    def validate_nodes(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            kind = node["type"]
            block_id = node["id"]
            if kind in {"move_point", "move_z"}:
                errors.append(
                    f"Block {block_id}: Direct PSoC cannot execute {kind} because Direct motion/sequence mapping is unavailable."
                )
            elif kind in {"set_ao", "wait_di"}:
                errors.append(f"Block {block_id}: Direct PSoC does not support {kind} in the current simple sequence scope.")
            elif kind == "vacuum_cycle":
                damaged_cycle_channels = disabled_do_channels.intersection((1, 2, 3))
                if damaged_cycle_channels:
                    numbers = ", ".join(str(channel) for channel in sorted(damaged_cycle_channels))
                    errors.append(
                        f"Block {block_id}: Direct PSoC cannot safely execute vacuum_cycle because its mapping includes damaged DO{numbers}."
                    )
            elif kind == "set_do":
                channel = int(node["channel"])
                if channel in disabled_do_channels:
                    errors.append(
                        f"Block {block_id}: DO{channel} is disabled because the channel is marked damaged."
                    )
            elif kind == "set_do_group":
                for channel in node["channels"]:
                    if channel in disabled_do_channels:
                        errors.append(
                            f"Block {block_id}: DO{channel} is disabled because the channel is marked damaged."
                        )
            elif kind == "vacuum":
                tool = tools[node["tool_id"]]
                channel = int(tool["do_channel"])
                message = (
                    f"Block {block_id}: Direct PSoC cannot execute named vacuum tool {tool['id']!r} "
                    "because the installed tool-to-DO map is not commissioned "
                    "(fingerprint 00000000)."
                )
                if channel in disabled_do_channels:
                    message += f" Its configured DO{channel} is also disabled because the channel is marked damaged."
                errors.append(message)
            elif kind == "repeat":
                validate_nodes(node["children"])

    validate_nodes(safe_data["blocks"])
    if codesys_counts:
        errors = [message.replace("Direct PSoC", "CODESYS OPC UA count backend") for message in errors]
    return errors


def _physical_do_scope_errors(data: dict[str, Any]) -> list[str]:
    """Keep hardware execution within the four outputs wired to the LAN relay."""
    errors: list[str] = []
    raw_tools = data.get("tools", [])
    raw_blocks = data.get("blocks", [])
    if not isinstance(raw_tools, list) or not isinstance(raw_blocks, list):
        return errors
    tools = {
        tool.get("id"): tool
        for tool in raw_tools
        if isinstance(tool, dict)
    }
    for node, _path in _iter_nodes(raw_blocks):
        if not isinstance(node, dict):
            continue
        channels: tuple[Any, ...] = ()
        if node.get("type") == "set_do":
            channels = (node.get("channel"),)
        elif node.get("type") == "set_do_group":
            raw_channels = node.get("channels", ())
            channels = tuple(raw_channels) if isinstance(raw_channels, (list, tuple)) else ()
        elif node.get("type") == "vacuum":
            tool = tools.get(node.get("tool_id"))
            if isinstance(tool, dict):
                channels = (tool.get("do_channel"),)
        for channel in channels:
            if type(channel) is int and channel > PHYSICAL_DO_CHANNEL_COUNT:
                errors.append(
                    f"Block {node.get('id')}: DO{channel} is unavailable; only physical DO1..DO4 are installed."
                )
    return errors
