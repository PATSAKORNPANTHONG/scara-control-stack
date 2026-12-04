from __future__ import annotations

import ast
import copy
import json
import re
import zlib
from dataclasses import replace
from pathlib import Path
from types import CodeType, FunctionType, SimpleNamespace

import pytest
from scara_studio.compiler import compile_project
from scara_studio.domain import ProgramValidationError
from scara_studio.modbus import (
    MAX_READ_WORDS,
    MAX_WRITE_WORDS,
    MODBUS_TCP_PORT,
    MODBUS_UNIT_ID,
)
from scara_studio.legacy_telemetry import LEGACY_MODBUS_UNIT_ID
from scara_studio.protocol import (
    CAP_RETAINED_SETTINGS,
    CHUNK_HOLDING_OFFSET,
    CHUNK_WORDS,
    CONTROL_HOLDING_OFFSET,
    CONTROL_INPUT_OFFSET,
    CONTROL_MAGIC,
    CONTROL_RESULT_END_MARKER_OFFSET,
    CONTROL_SNAPSHOT_OFFSET,
    CONTROL_SNAPSHOT_WORDS,
    CONTROL_WORDS,
    RUNTIME_INPUT_OFFSET,
    RUNTIME_WORDS,
    ControlRequest,
    ControlResult,
    Operation,
    ProgramImageStore,
    RuntimeSnapshot,
    bytes_to_words,
    crc32_words,
    decode_control_request,
    join_i32,
    make_upload_chunks,
    missing_capabilities,
    required_capabilities,
    split_i32,
    validate_compiled_image,
    words_to_bytes,
)
from scara_studio.runtime_model import (
    ProtocolSessionModel,
    RuntimeSnapshotPublishModel,
    VisualRuntimeBridgeModel,
)
from scara_studio.upload import ProgramUploader, UploadRejected, UploadState

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


def _v41_native_binding_helpers():
    builder_path = ROOT / "Codesys_File" / "codesys_create_visual_runtime_v41.py"
    tree = ast.parse(builder_path.read_text(encoding="utf-8"))
    selected = []
    wanted_functions = {
        "verify_visu_staging_bindings", "remap_visu_staging_bindings", "validate_clean_build"
    }
    bindings = None
    for node in tree.body:
        is_binding = isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "VISU_STAGING_BINDINGS"
            for target in node.targets
        )
        is_helper = isinstance(node, ast.FunctionDef) and node.name in wanted_functions
        if is_binding:
            bindings = ast.literal_eval(node.value)
        if is_binding or is_helper:
            selected.append(node)
    module = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(module)
    code = compile(module, str(builder_path), "exec")
    namespace: dict[str, object] = {"VISU_STAGING_BINDINGS": bindings}
    function_codes = {item.co_name: item for item in code.co_consts if isinstance(item, CodeType)}
    namespace["verify_visu_staging_bindings"] = FunctionType(
        function_codes["verify_visu_staging_bindings"], namespace
    )
    namespace["remap_visu_staging_bindings"] = FunctionType(
        function_codes["remap_visu_staging_bindings"], namespace
    )
    namespace["validate_clean_build"] = FunctionType(
        function_codes["validate_clean_build"], namespace
    )
    return namespace


def test_v41_builder_remaps_all_native_setting_inputs_to_staging_bank():
    helpers = _v41_native_binding_helpers()
    native_path = ROOT / "Codesys_File" / "visual_programming" / "v39_device_tree_v40.native"
    native_text = native_path.read_text(encoding="utf-8")

    remapped = helpers["remap_visu_staging_bindings"](native_text)
    bindings = helpers["VISU_STAGING_BINDINGS"]
    assert len(bindings) == 37
    for active_name, staged_name in bindings:
        for property_name in ("Value", "InputBoxVariable"):
            active_tag = (
                f'<Single Name="{property_name}" Type="string">'
                f"PLC_PRG.fbScara.{active_name}</Single>"
            )
            staged_tag = (
                f'<Single Name="{property_name}" Type="string">'
                f"PLC_PRG.fbScara.{staged_name}</Single>"
            )
            assert active_tag not in remapped
            assert remapped.count(staged_tag) == 1
    for untouched_name in ("ManualIOArmed", "DO_Channel", "DO_Value", "AO_Channel", "AO_Value"):
        assert f"PLC_PRG.fbScara.{untouched_name}</Single>" in remapped


def test_v41_native_binding_remap_fails_closed_on_missing_or_duplicate_input():
    helpers = _v41_native_binding_helpers()
    native_path = ROOT / "Codesys_File" / "visual_programming" / "v39_device_tree_v40.native"
    native_text = native_path.read_text(encoding="utf-8")
    active_tag = (
        '<Single Name="InputBoxVariable" Type="string">'
        "PLC_PRG.fbScara.StepCounts</Single>"
    )
    with pytest.raises(Exception, match="exactly one Visu InputBoxVariable"):
        helpers["remap_visu_staging_bindings"](native_text.replace(active_tag, "", 1))
    with pytest.raises(Exception, match="exactly one Visu InputBoxVariable"):
        helpers["remap_visu_staging_bindings"](native_text + active_tag)


def test_v41_builder_requires_both_zero_error_build_summaries():
    validate = _v41_native_binding_helpers()["validate_clean_build"]
    validate([
        "Compile complete -- 0 errors, 0 warnings",
        "Additional code checks complete -- 0 errors",
    ])
    with pytest.raises(Exception, match="Compile complete -- 0 errors, 0 warnings"):
        validate(["Compile complete -- 1 errors, 0 warnings"])
    with pytest.raises(Exception, match="Additional code checks complete -- 0 errors"):
        validate(["Compile complete -- 0 errors, 0 warnings"])


def test_v41_visu_setting_save_is_staged_validated_and_manual_gated():
    controller = (ROOT / "Codesys_File" / "FB_SCARA_Controller.st").read_text(encoding="utf-8")
    input_section = controller.split("VAR_INPUT", maxsplit=1)[1].split("END_VAR", maxsplit=1)[0]
    retained_section = controller.split("VAR RETAIN", maxsplit=1)[1].split("END_VAR", maxsplit=1)[0]
    local_section = controller.split("HomeRequestEdge : BOOL := FALSE;", maxsplit=1)[1].split("END_VAR", maxsplit=1)[0]
    assert "VisuStepCounts : DINT" in local_section
    assert "VisuStepCounts : DINT" not in input_section
    assert "VisuStepCounts : DINT" not in retained_section
    assert "IF VisuSettingsValid AND StateIdle AND (FaultWord = WORD#0)" in controller
    assert "NOT CommandPending AND (HomePhase = WORD#0)" in controller
    assert "ManualEdgeSaveSettings := EdgeSaveSettings.Q AND ManualPermitted;" in controller
    assert "ManualMotionBlocked := VisuSettingsDirty AND" in controller
    assert "IF SettingsStatusText = 'STOP TO SAVE' THEN" in controller
    assert "SettingsStatusText := 'UNAPPLIED CHANGES';" in controller
    assert controller.index("StateIdle := (State = WORD#0)") < controller.index(
        "Keep a busy-save rejection visible"
    ) < controller.index("IF ManualEdgeSaveSettings THEN")
    for active_name, staged_name in _v41_native_binding_helpers()["VISU_STAGING_BINDINGS"]:
        if "[" in active_name:
            active_base = active_name.split("[", 1)[0]
            staged_base = staged_name.split("[", 1)[0]
            assert f"{active_base}[I] := {staged_base}[I];" in controller
        else:
            assert f"{active_name} := {staged_name};" in controller



@pytest.fixture
def example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _compile(example, revision=7):
    document = copy.deepcopy(example)
    document["revision"] = revision
    return compile_project(document)


def test_word_and_dint_big_endian_fixed_vector():
    words = (0x1234, 0xABCD, *split_i32(-1234567))
    assert words == (0x1234, 0xABCD, 0xFFED, 0x2979)
    packed = bytes.fromhex("1234abcdffed2979")
    assert words_to_bytes(words) == packed
    assert bytes_to_words(packed) == words
    assert join_i32(*words[2:]) == -1234567


def test_control_request_crc_commit_token_and_decode():
    request = ControlRequest(Operation.HELLO, request_id=0x10203040,
                             session_id=0x55667788, commit_token=91)
    header = request.header_words()
    assert header[:4] == (CONTROL_MAGIC, 1, 1, 0)
    assert header[4:6] == (0x1020, 0x3040)
    assert header[28:30] == (crc32_words(header[:28]) >> 16, crc32_words(header[:28]) & 0xFFFF)
    assert header[31] == 91
    decoded = decode_control_request(header)
    assert decoded.operation == Operation.HELLO
    assert decoded.request_id == request.request_id

    broken = list(header)
    broken[6] ^= 1
    with pytest.raises(ValueError, match="CRC"):
        decode_control_request(broken)


def test_chunk_request_checks_payload_and_rejects_wrong_crc():
    chunk = tuple((index * 257) & 0xFFFF for index in range(40))
    request = ControlRequest(Operation.UPLOAD_CHUNK, 11, session_id=7, boot_id=9,
                            upload_id=4, total_image_words=40, chunk_index=0,
                            chunk_words=chunk, commit_token=1)
    assert decode_control_request(request.header_words(), chunk).chunk_words == chunk
    with pytest.raises(ValueError, match="CRC"):
        decode_control_request(request.header_words(), (*chunk[:-1], 0))
    with pytest.raises(ValueError, match="count"):
        decode_control_request(request.header_words(), chunk[:-1])


def test_retained_settings_request_encoders_are_exact_and_candidate_is_prepare_only():
    fixture_path = ROOT / "docs" / "scara_visual_programming" / "implementation" / "fixtures" / "retained_settings_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    payload = tuple(fixture["candidate_payload_words"])
    candidate_crc = fixture["candidate_settings_crc32"]
    prepare = ControlRequest(
        Operation.PREPARE_SETTINGS,
        51,
        session_id=7,
        boot_id=fixture["boot_id"],
        upload_id=0x11223344,
        program_revision=fixture["base_settings_crc32"],
        total_image_words=58,
        image_crc32=candidate_crc,
        parameter=1,
        commit_token=20,
        settings_words=payload,
    )
    decoded = decode_control_request(
        prepare.header_words(), settings_payload=payload
    )
    assert decoded.operation == Operation.PREPARE_SETTINGS
    assert decoded.settings_words == payload
    assert decoded.upload_id == 0x11223344
    assert decoded.program_revision == fixture["base_settings_crc32"]
    assert decoded.total_image_words == 58
    assert decoded.image_crc32 == candidate_crc
    assert decoded.parameter == 1

    for operation in (Operation.COMMIT_SETTINGS, Operation.CANCEL_SETTINGS):
        request = ControlRequest(
            operation,
            52 + int(operation) - int(Operation.COMMIT_SETTINGS),
            session_id=7,
            boot_id=fixture["boot_id"],
            upload_id=0x11223344,
            program_revision=fixture["base_settings_crc32"],
            image_crc32=candidate_crc,
            parameter=1,
            commit_token=21 + int(operation) - int(Operation.COMMIT_SETTINGS),
        )
        parsed = decode_control_request(request.header_words())
        assert parsed.operation == operation
        assert parsed.settings_words == ()
        with pytest.raises(ValueError, match=f"{operation.name} has invalid"):
            decode_control_request(request.header_words(), settings_payload=payload)

    with pytest.raises(ValueError, match="candidate"):
        ControlRequest(
            Operation.PREPARE_SETTINGS,
            53,
            session_id=7,
            boot_id=fixture["boot_id"],
            upload_id=0x11223344,
            program_revision=fixture["base_settings_crc32"],
            total_image_words=58,
            image_crc32=candidate_crc ^ 1,
            parameter=1,
            settings_words=payload,
        ).header_words()
    assert CAP_RETAINED_SETTINGS == 1 << 6


def test_st_crc32_word_feed_matches_ieee_big_endian_fixed_vectors():
    def st_style_crc(words):
        crc = 0xFFFFFFFF
        for word in words:
            for byte in ((word >> 8) & 0xFF, word & 0xFF):
                crc ^= byte
                for _ in range(8):
                    crc = (crc >> 1) ^ (0xEDB88320 if crc & 1 else 0)
        return (~crc) & 0xFFFFFFFF

    for vector in ((), (0,), (0x1234,), (0x1234, 0xABCD, 0xFFFF, 0)):
        assert st_style_crc(vector) == crc32_words(vector)
    assert st_style_crc((0x1234, 0xABCD, 0xFFFF, 0)) == 0x05539725


def test_control_request_decoder_enforces_operation_fields_and_exact_chunk_range():
    heartbeat = ControlRequest(
        Operation.HEARTBEAT, request_id=3, session_id=7, boot_id=9,
    )
    assert decode_control_request(heartbeat.header_words()).operation == Operation.HEARTBEAT

    malformed_heartbeat = ControlRequest(
        Operation.HEARTBEAT, request_id=4, session_id=7, boot_id=9, run_id=11,
    )
    with pytest.raises(ValueError, match="HEARTBEAT"):
        decode_control_request(malformed_heartbeat.header_words())

    chunk = tuple(range(40))
    short_final = ControlRequest(
        Operation.UPLOAD_CHUNK, request_id=5, session_id=7, boot_id=9,
        upload_id=11, total_image_words=40, chunk_index=0,
        chunk_words=chunk[:-1],
    )
    with pytest.raises(ValueError, match="Chunk count"):
        decode_control_request(short_final.header_words(), short_final.chunk_payload())


def test_runtime_snapshot_rejects_torn_generation_and_decodes_negative_pose():
    words = [0] * 64
    words[:2] = [0x5254, 1]
    words[2:4] = [0, 28]
    words[38:44] = [0xFFFF, 0xFFFE, 0, 123, 0x8000, 0]
    words[62:64] = [0, 28]
    snapshot = RuntimeSnapshot.from_words(words)
    assert snapshot.generation == 28
    assert snapshot.pose_um == (-2, 123, -2147483648)
    assert snapshot.digital_inputs == 0
    assert snapshot.di_state == "UNAVAILABLE"
    words[63] = 30
    with pytest.raises(ValueError, match="torn"):
        RuntimeSnapshot.from_words(words)


@pytest.mark.parametrize(
    ("flags", "quality", "age", "expected_state"),
    [
        (0x0004, 0x0001, 699, "FRESH"),
        (0x0004, 0x0001, 700, "STALE"),
        (0x0004, 0x0001, 701, "STALE"),
        (0x0000, 0x0001, 10, "UNVERIFIED"),
        (0x0004, 0x0009, 10, "STALE"),
        (0x0004, 0x0000, 10, "INVALID"),
        (0x0000, 0x0001, 0xFFFF, "UNKNOWN"),
    ],
)
def test_runtime_snapshot_decodes_di_image_and_quality(flags, quality, age, expected_state):
    words = [0] * 64
    words[:2] = [0x5254, 1]
    words[2:4] = [0, 2]
    words[52:54] = [flags, 0xA55A]
    words[58:60] = [quality, age]
    words[62:64] = [0, 2]

    snapshot = RuntimeSnapshot.from_words(words)

    assert snapshot.digital_inputs == 0xA55A
    assert snapshot.di_quality == quality
    assert snapshot.di_age_ms == age
    assert snapshot.di_state == expected_state
    assert snapshot.di_fresh is (expected_state == "FRESH")


def test_v41_runtime_bridge_publishes_di_snapshot_fields_and_freshness_flag():
    bridge = (ROOT / "Codesys_File" / "visual_programming" / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    publisher = (ROOT / "Codesys_File" / "visual_programming" / "FB_RobotRuntimeSnapshotPublisher.st").read_text(encoding="utf-8")
    assert "RuntimeSource[53] := DIImage;" in bridge
    assert "RuntimeSource[58] := DIQuality;" in bridge
    assert "RuntimeSource[59] := DISampleAgeMs;" in bridge
    assert "RuntimeSource[52] := RuntimeSource[52] OR WORD#4;" in bridge
    assert "FOR I := UINT#4 TO UINT#61 DO" in publisher


def test_snapshot_writer_model_rejects_every_torn_intermediate_then_accepts_final():
    publisher = RuntimeSnapshotPublishModel()
    input_image = [0] * 320
    first = [0] * 64
    first[0:2] = [0x5254, 1]
    first[4:6] = [0, 11]
    first[14] = 1
    first_states = publisher.publish(tuple(first), input_image)
    first_snapshot = RuntimeSnapshot.from_words(first_states[-1])
    assert first_snapshot.generation == 2
    assert first_snapshot.boot_id == 11

    updated = first.copy()
    updated[4:6] = [0, 11]  # Same boot identity, next cyclic runtime sample.
    updated[14] = 6  # DONE.
    updated[56:58] = [0, 1234]
    intermediate = publisher.publish(tuple(updated), input_image)

    assert len(intermediate) == 5
    for torn_words in intermediate[:-1]:
        with pytest.raises(ValueError, match="torn|odd/in progress"):
            RuntimeSnapshot.from_words(torn_words)
    final_snapshot = RuntimeSnapshot.from_words(intermediate[-1])
    assert final_snapshot.generation == 4
    assert final_snapshot.program_state == 6
    assert final_snapshot.uptime_ms == 1234


def test_snapshot_writer_st_source_invalidates_then_publishes_generation_markers_in_order():
    source = (ROOT / "Codesys_File" / "visual_programming" / "FB_RobotRuntimeSnapshotPublisher.st").read_text(encoding="utf-8")

    end_markers = [match.start() for match in re.finditer(r"InputImage\[318\] :=", source)]
    start_markers = [match.start() for match in re.finditer(r"InputImage\[258\] :=", source)]
    payload_start = source.index("InputImage[256] := RuntimeSource[0];")
    payload_loop = source.index("FOR I := UINT#4 TO UINT#61 DO")
    generation_publish = source.index("PublishedGeneration := NextGeneration;")

    assert len(end_markers) == len(start_markers) == 2
    assert end_markers[0] < start_markers[0] < payload_start < payload_loop
    assert payload_loop < end_markers[1] < start_markers[1] < generation_publish
    assert "IF PublishedGeneration >= UDINT#16#FFFFFFFE THEN" in source
    assert "GenerationExhausted := TRUE" in source


def test_v41_native_extension_register_windows_fit_the_saved_server_arrays():
    native_path = ROOT / "Codesys_File" / "visual_programming" / "v41_postverify_device.native"
    native = native_path.read_text(encoding="utf-8")
    plc_template = (ROOT / "Codesys_File" / "PLC_PRG_program_template.native").read_text(encoding="utf-8")

    assert MODBUS_TCP_PORT == 1503 and MODBUS_UNIT_ID == 255
    assert LEGACY_MODBUS_UNIT_ID == 1
    assert "wPort := WORD#1503" in native
    assert "pInputData := ADR(VisualExtensionInput)" in native
    assert "pOutputData := ADR(VisualExtensionHolding)" in native
    assert "uiInputDataSize := UINT#320" in native
    assert "uiOutputDataSize := UINT#376" in native
    assert "VisualExtensionHolding : ARRAY[0..375] OF WORD;" in native
    assert "VisualExtensionInput : ARRAY[0..319] OF WORD;" in native
    assert "HoldingImage := VisualExtensionHolding" in native
    assert "InputImage := VisualExtensionInput" in native
    assert "VisualExtensionServer : ModbusTCP_Server.ModbusServer;" in native
    assert "VisualExtensionServer(\n    wPort := WORD#1503" in plc_template

    # Client windows must remain within the native PLC server image, and each
    # request must stay inside the standard Modbus function-code count limits.
    assert CONTROL_HOLDING_OFFSET + CONTROL_WORDS <= 376
    assert CHUNK_HOLDING_OFFSET + CHUNK_WORDS <= 376
    assert CONTROL_INPUT_OFFSET + CONTROL_WORDS <= 320
    assert CONTROL_SNAPSHOT_OFFSET + CONTROL_SNAPSHOT_WORDS <= 320
    assert RUNTIME_INPUT_OFFSET + RUNTIME_WORDS <= 320
    assert CONTROL_WORDS <= MAX_READ_WORDS and RUNTIME_WORDS <= MAX_READ_WORDS
    assert CONTROL_SNAPSHOT_WORDS <= MAX_READ_WORDS
    assert CHUNK_WORDS <= MAX_WRITE_WORDS


def test_v46_saved_extension_server_sizes_match_arrays_and_preserve_legacy_map():
    native_path = ROOT / "Codesys_File" / "visual_programming" / "v46_postverify_device.native"
    report_path = ROOT / "Codesys_File" / "codesys_visual_runtime_v46_report.txt"
    assert native_path.is_file() and report_path.is_file()

    native = native_path.read_text(encoding="utf-8")
    report = report_path.read_text(encoding="utf-8")

    # The FB-backed visual endpoint must use matching array extents and server
    # sizes; the device-editor route previously retained a 10-WORD mapping.
    assert "wPort := WORD#1503" in native
    assert "pInputData := ADR(VisualExtensionInput)" in native
    assert "pOutputData := ADR(VisualExtensionHolding)" in native
    assert "uiInputDataSize := UINT#320" in native
    assert "uiOutputDataSize := UINT#376" in native
    assert "VisualExtensionInput : ARRAY[0..319] OF WORD;" in native
    assert "VisualExtensionHolding : ARRAY[0..375] OF WORD;" in native
    assert "HoldingImage := VisualExtensionHolding" in native
    assert "InputImage := VisualExtensionInput" in native

    # Preserve the legacy HMI image on its separate port instead of shifting
    # its established mailbox/status offsets into the extension image.
    assert "GuiCommand : ARRAY[0..31] OF WORD;" in native
    assert "GuiStatus : ARRAY[0..111] OF WORD;" in native
    assert "GuiStatus[0] := WORD#16#5343" in native
    assert "GuiStatus[52] := AO_Command[0]" in native
    assert "GuiStatus[55] := AO_Command[3]" in native
    assert "GuiStatus[56] := WORD#1502" in native
    assert "Legacy Python HMI remains on port 1502" in native
    assert "Compile complete -- 0 errors, 0 warnings" in report
    assert "Additional code checks complete -- 0 errors" in report
    assert "V46_REOPEN_SOURCE_ORDER_AND_FAIL_CLOSED_GATES_PASS; dirty=False" in report
    assert "V46_BUILD_AND_REOPEN_PASS" in report


def test_instruction_dut_matches_the_24_word_wire_layout_and_v47_builder_reloads_it():
    source_dir = ROOT / "Codesys_File" / "visual_programming"
    dut = (source_dir / "DUT_RobotInstruction.st").read_text(encoding="utf-8")
    enum_dir = source_dir / "protocol_enums"
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v45.py").read_text(encoding="utf-8")
    launcher = (ROOT / "Codesys_File" / "codesys_run_visual_runtime_v47_guarded.ps1").read_text(encoding="utf-8")

    expected_fields = (
        ("Opcode", "WORD", 1),
        ("AxisMask", "WORD", 1),
        ("SourceOrdinal", "UDINT", 2),
        ("OccurrenceOrdinal", "UDINT", 2),
        ("Arg0", "DINT", 2),
        ("Arg1", "DINT", 2),
        ("Arg2", "DINT", 2),
        ("SpeedRPM", "WORD", 1),
        ("Acceleration", "WORD", 1),
        ("ElbowMode", "WORD", 1),
        ("Reserved15", "WORD", 1),
        ("TimeoutMs", "UDINT", 2),
        ("Reserved18To23", "ARRAY[0..5] OF WORD", 6),
    )
    positions = []
    for name, type_name, _ in expected_fields:
        field = f"{name} : {type_name};"
        assert field in dut
        positions.append(dut.index(field))
    assert positions == sorted(positions)
    assert sum(width for _, _, width in expected_fields) == 24

    builder_tree = ast.parse(builder)
    enum_specs_node = next(
        node.value for node in builder_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "PROTOCOL_ENUM_SPECS"
                for target in node.targets)
    )
    enum_specs = ast.literal_eval(enum_specs_node)
    assert len(enum_specs) == 9
    protocol_text = (ROOT / "docs" / "scara_visual_programming" / "PROTOCOL.md").read_text(encoding="utf-8")

    def parse_table_codes(start_marker, end_marker):
        section = protocol_text.split(start_marker, 1)[1].split(end_marker, 1)[0]
        result = {}
        for line in section.splitlines():
            columns = [part.strip() for part in line.split("|") if part.strip()]
            if len(columns) >= 2 and columns[0].isdigit():
                result[columns[1]] = int(columns[0])
        return result

    def parse_inline_codes(marker, end_marker):
        section = protocol_text.split(marker, 1)[1].split(end_marker, 1)[0]
        return {
            name.strip().rstrip("|").strip().rstrip(".").upper(): int(value)
            for value, name in re.findall(r"(\d+)\s+([^,]+)", section)
        }

    authoritative = {
        "DUT_RobotOperation": parse_table_codes("### Operation codes", "\n\nSTOP is"),
        "DUT_RobotOpcode": parse_table_codes("| Opcode | Instruction |", "\n\nFinite Repeat"),
        "DUT_RobotCommandOwner": parse_inline_codes("Command owner:", "\n"),
        "DUT_RobotRequestResult": parse_inline_codes("Request result:", "\n"),
        "DUT_RobotUploadState": parse_inline_codes("Upload state:", "\n"),
        "DUT_RobotProgramState": parse_inline_codes("Program codes:", ". Action codes"),
        "DUT_RobotActionPhase": parse_inline_codes("Action codes:", "\n\nRuntime flags"),
        "DUT_RobotActionResult": parse_inline_codes("Last action result:", "\n"),
    }
    authoritative["DUT_RobotOpcode"]["END_OP"] = authoritative["DUT_RobotOpcode"].pop("END")
    authoritative["DUT_RobotRequestResult"]["COMPLETED"] = authoritative["DUT_RobotRequestResult"].pop("ACCEPTED/COMPLETED")
    reason_line = next(line for line in protocol_text.splitlines() if line.startswith("Proposed reason values:"))
    reason_aliases = (
        ("VERSION_OR_MAGIC", "version/magic"), ("BOUNDS", "bounds"),
        ("REQUEST_CRC", "request CRC"), ("SESSION_OR_BOOT", "session/boot"),
        ("OWNERSHIP_OR_BUSY", "ownership/busy"), ("CHUNK_ORDER", "out-of-order chunk"),
        ("CHUNK_CRC", "chunk CRC"), ("PROGRAM_CRC", "program CRC"),
        ("INSTRUCTION_UNSUPPORTED", "instruction/schema unsupported"),
        ("BINDING_MISMATCH", "calibration/tool mismatch"),
        ("PREREQUISITE_MISSING", "prerequisite not met"),
        ("STALE_RESULT", "unknown/stale result"), ("TIMEOUT", "timeout"),
        ("CAPABILITY_UNAVAILABLE", "unavailable capability"),
        ("DUPLICATE_PAYLOAD_MISMATCH", "duplicate ID with altered payload"),
    )
    authoritative["DUT_RobotErrorReason"] = {"NONE": 0}
    for value, (enum_name, meaning) in enumerate(reason_aliases, start=1):
        assert f"{value} {meaning}" in reason_line
        authoritative["DUT_RobotErrorReason"][enum_name] = value

    enum_functions = {
        node.name: node for node in builder_tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"normalize_native", "validate_protocol_enum"}
    }
    enum_namespace = {}
    enum_module = ast.Module(
        body=[enum_functions["normalize_native"], enum_functions["validate_protocol_enum"]],
        type_ignores=[],
    )
    ast.fix_missing_locations(enum_module)
    exec(compile(enum_module, "codesys_create_visual_runtime_v45.py", "exec"), enum_namespace)
    for enum_name, filename, members in enum_specs:
        if enum_name == "DUT_RobotOperation":
            # v45's frozen builder enum predates settings opcodes 14..16. The
            # current v56 source/builder contract checks all 16 values below.
            legacy_operations = {
                name: value for name, value in authoritative[enum_name].items()
                if value <= 13
            }
            assert dict(members) == legacy_operations
            continue
        assert dict(members) == authoritative[enum_name]
        enum_source = (enum_dir / filename).read_text(encoding="utf-8")
        assert "{attribute 'qualified_only'}" in enum_source
        assert "{attribute 'strict'}" in enum_source
        enum_namespace["validate_protocol_enum"](enum_source, enum_name, members)
    legacy_operation_source = """{attribute 'qualified_only'}
{attribute 'strict'}
TYPE DUT_RobotOperation :
(
    HELLO := 1,
    HEARTBEAT := 2,
    BEGIN_UPLOAD := 3,
    UPLOAD_CHUNK := 4,
    COMMIT_UPLOAD := 5,
    CANCEL_UPLOAD := 6,
    RUN := 7,
    STEP := 8,
    PAUSE := 9,
    RESUME := 10,
    STOP := 11,
    RESET_RUN := 12,
    RELEASE_SESSION := 13
) WORD;
END_TYPE
"""
    with pytest.raises(Exception, match="do not match protocol values"):
        enum_namespace["validate_protocol_enum"](
            legacy_operation_source.replace("RUN := 7", "RUN := 77"),
            "DUT_RobotOperation", enum_specs[0][2])

    assert '("45", "46", "47", "48", "49", "50", "51", "52")' in builder
    assert '"ProtocolDutEnumsAnd24WordRow"' in builder
    assert 'find_one_declaration(project, "DUT_RobotInstruction")' in builder
    assert "replace_dut_source(instruction_dut, INSTRUCTION_DUT_SOURCE)" in builder
    assert "validate_instruction_dut(native)" in builder
    assert 'application.create_dut(name, DutType.Enumeration, baseType="WORD")' in builder
    assert "create_protocol_enums(application)" in builder
    assert "validate_protocol_enums(project)" in builder
    assert "validate_protocol_enums_native(native)" in builder
    assert "--scriptargs:''47''" in launcher
    assert "V47_BUILD_AND_REOPEN_PASS" in launcher
    assert "No PLC download is part of this run." in launcher

    tree = ast.parse(builder)
    functions = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"normalize_native", "validate_instruction_dut"}
    }
    namespace = {"lines": []}
    module = ast.Module(
        body=[functions["normalize_native"], functions["validate_instruction_dut"]],
        type_ignores=[],
    )
    ast.fix_missing_locations(module)
    exec(compile(module, str(ROOT / "Codesys_File" / "codesys_create_visual_runtime_v45.py"), "exec"), namespace)
    namespace["validate_instruction_dut"](dut)
    assert namespace["lines"] == ["DUT_INSTRUCTION_LAYOUT_VALID: 24 WORDS"]
    with pytest.raises(Exception, match="exactly match"):
        namespace["validate_instruction_dut"](dut.replace("Reserved15 : WORD;", ""))


def test_v42_saved_native_has_control_result_guard_and_clean_build_evidence():
    native_path = ROOT / "Codesys_File" / "visual_programming" / "v42_postverify_device.native"
    project_path = ROOT / "Codesys_File" / "PSOC_E84_SCARA_Codesys_Integrated_v42_ControlSnapshot.project"
    report_path = ROOT / "Codesys_File" / "codesys_visual_runtime_v42_retry_report.txt"
    for artifact in (native_path, project_path, report_path):
        assert artifact.is_file() and artifact.stat().st_size > 0

    native = native_path.read_text(encoding="utf-8")
    report = report_path.read_text(encoding="utf-8")
    assert "V42_BUILD_AND_REOPEN_PASS" in report
    assert "Compile complete -- 0 errors, 0 warnings" in report
    assert "Additional code checks complete -- 0 errors" in report
    assert "SCRIPT_ERROR" not in report
    assert "V42_REOPEN_CHECKS_PASS; dirty=False; active primary Application=True" in report

    marker_assignments = (
        "InputImage[160] := UDINT_TO_WORD(SHR(InProgressResultGeneration, 16));",
        "InputImage[126] := UDINT_TO_WORD(SHR(InProgressResultGeneration, 16));",
        "InputImage[160] := UDINT_TO_WORD(SHR(NextResultGeneration, 16));",
        "InputImage[126] := UDINT_TO_WORD(SHR(NextResultGeneration, 16));",
    )
    for marker in marker_assignments:
        assert marker in native
    invalidate_end = native.index(marker_assignments[0])
    invalidate_start = native.index(marker_assignments[1])
    payload_update = native.index("InputImage[128] := WORD#16#5356;", invalidate_start)
    publish_end = native.index(marker_assignments[2], payload_update)
    publish_start = native.index(marker_assignments[3], publish_end)
    assert invalidate_end < invalidate_start < payload_update < publish_end < publish_start
    assert "Capabilities := WORD#0" in native
    assert "StartRequest := FALSE" in native and "Dispatch := FALSE" in native
    assert "wPort := WORD#1503" in native
    assert "uiInputDataSize := UINT#320" in native
    assert "uiOutputDataSize := UINT#376" in native


def test_runtime_snapshot_rejects_equal_but_in_progress_odd_generation():
    words = [0] * 64
    words[:2] = [0x5254, 1]
    words[2:4] = [0, 29]
    words[62:64] = [0, 29]
    with pytest.raises(ValueError, match="odd/in progress"):
        RuntimeSnapshot.from_words(words)


def test_upload_chunks_are_contiguous_and_last_chunk_is_short(example):
    result = compile_project(example)
    chunks = make_upload_chunks(result.image)
    assert [chunk.index for chunk in chunks] == list(range(7))
    assert [len(chunk.words) for chunk in chunks] == [120] * 6 + [40]
    assert tuple(word for chunk in chunks for word in chunk.words) == bytes_to_words(result.image)
    assert all(len(chunk.words) <= CHUNK_WORDS for chunk in chunks)


def test_machine_capability_gate_fails_closed_for_unimplemented_extension(example):
    result = compile_project(example)
    required = required_capabilities(result.image)
    assert required == 0x003F
    assert missing_capabilities(result.image, 0) == required
    assert missing_capabilities(result.image, required) == 0

    simple = copy.deepcopy(example)
    simple["blocks"] = [{"id": "wait", "type": "wait_time", "duration_ms": 100}]
    simple_result = compile_project(simple)
    assert required_capabilities(simple_result.image) == 0x000D


def test_image_validation_rejects_corrupt_crc_bad_end_and_reserved_fields(example):
    compiled = compile_project(example)
    assert validate_compiled_image(compiled.image, compiled.image_crc32)
    with pytest.raises(ValueError, match="CRC"):
        validate_compiled_image(compiled.image, compiled.image_crc32 ^ 1)

    words = list(bytes_to_words(compiled.image))
    words[-24] = 1  # Replace the terminal END with an unsupported motion opcode.
    with pytest.raises(ValueError, match="END"):
        validate_compiled_image(words_to_bytes(words))

    words = list(bytes_to_words(compiled.image))
    words[16 + 18] = 1
    with pytest.raises(ValueError, match="reserved"):
        validate_compiled_image(words_to_bytes(words))


def test_image_validation_rejects_wait_time_timeout_shorter_than_duration(example):
    image = copy.deepcopy(example)
    image["blocks"] = [{"id": "wait", "type": "wait_time", "duration_ms": 1000}]
    words = list(bytes_to_words(compile_project(image).image))
    words[16 + 16:16 + 18] = [0, 999]
    with pytest.raises(ValueError, match="timeout is shorter"):
        validate_compiled_image(words_to_bytes(words))


def test_compiled_image_v1_golden_vector_and_rejections():
    fixture_path = ROOT / "docs" / "scara_visual_programming" / "fixtures" / "compiled_image_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    words = tuple(fixture["words"])
    assert len(words) == fixture["word_count"] == 184
    assert crc32_words(words) == fixture["crc32"]
    assert tuple(validate_compiled_image(words_to_bytes(words), fixture["crc32"])) == words
    assert tuple(words[16 + pc * 24] for pc in range(7)) == (1, 2, 3, 4, 5, 6, 255)
    assert join_i32(words[22], words[23]) == -12345  # negative X coordinate in micrometres

    failure_messages = {
        "bad_magic": "magic/version",
        "bad_ao_range": "SET_AO operands",
        "short_wait_timeout": "timeout is shorter",
        "missing_terminal_end": "terminal END",
    }
    for case in fixture["invalid_cases"]:
        if "index" not in case:
            with pytest.raises(ValueError, match="CRC"):
                validate_compiled_image(words_to_bytes(words), fixture["crc32"] ^ case["expected_crc_xor"])
            continue
        changed = list(words)
        changed[case["index"]] = case["value"]
        with pytest.raises(ValueError, match=failure_messages[case["name"]]):
            validate_compiled_image(words_to_bytes(changed))


def test_control_result_v1_golden_vectors_decode_every_field():
    fixture_path = ROOT / "docs" / "scara_visual_programming" / "fixtures" / "control_result_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    assert fixture["fixture_version"] == 1
    assert fixture["word_count"] == CONTROL_WORDS

    for case in fixture["cases"]:
        words = tuple(case["words"])
        assert len(words) == CONTROL_WORDS, case["name"]
        decoded = ControlResult.from_words(words)
        assert decoded.to_words() == words
        for field_name, expected in case["expected"].items():
            assert getattr(decoded, field_name) == expected, (case["name"], field_name)
        assert decoded.latest_nonheartbeat_request_id == decoded.completed_request_id


def test_control_result_guarded_snapshot_round_trip_and_legacy_compatibility():
    fixture_path = ROOT / "docs" / "scara_visual_programming" / "fixtures" / "control_result_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    payload = tuple(fixture["cases"][1]["words"])
    result = ControlResult.from_words(payload)

    framed = result.to_snapshot_words(generation=0x12345678)
    assert len(framed) == CONTROL_SNAPSHOT_WORDS == CONTROL_WORDS + 4
    assert framed[:2] == framed[-2:] == (0x1234, 0x5678)
    decoded = ControlResult.from_words(framed)
    assert decoded.snapshot_generation == 0x12345678
    assert decoded.to_words() == payload

    # Previous PLC builds have no markers. They remain displayable only while
    # capabilities are zero; marker value zero explicitly means unsequenced.
    assert ControlResult.from_words(payload).snapshot_generation is None
    unsequenced = ControlResult.from_words((0, 0, *payload, 0, 0))
    assert unsequenced.snapshot_generation is None

    commissioned = replace(result, capabilities=1)
    commissioned_frame = commissioned.to_snapshot_words(generation=2)
    assert ControlResult.from_words(commissioned_frame).capabilities == 1
    with pytest.raises(ValueError, match="coherent control snapshot"):
        ControlResult.from_words(commissioned.to_words())


def test_control_result_guard_rejects_torn_or_in_progress_frames():
    fixture_path = ROOT / "docs" / "scara_visual_programming" / "fixtures" / "control_result_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    payload = tuple(fixture["cases"][1]["words"])

    mismatched = [0, 2, *payload, 0, 2]
    mismatched[-1] = 4
    with pytest.raises(ValueError, match="markers mismatch"):
        ControlResult.from_words(mismatched)

    in_progress = (0, 3, *payload, 0, 3)
    with pytest.raises(ValueError, match="odd/in progress"):
        ControlResult.from_words(in_progress)

    result = ControlResult.from_words(payload)
    for invalid_generation in (0, 1, 0xFFFF_FFFF, True):
        with pytest.raises(ValueError, match="nonzero even U32"):
            result.to_snapshot_words(generation=invalid_generation)


def test_control_result_writer_intermediates_are_never_accepted():
    fixture_path = ROOT / "docs" / "scara_visual_programming" / "fixtures" / "control_result_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    old_result = ControlResult.from_words(tuple(fixture["cases"][1]["words"]))
    new_result = replace(old_result, completed_request_id=17, result=1)
    old_payload = old_result.to_words()
    new_payload = new_result.to_words()

    # Match the PLC writer order: invalidate end, invalidate start, mutate
    # payload, publish even end, then publish even start last.
    intermediate_frames = (
        (0, 2, *old_payload, 0, 5),
        (0, 5, *old_payload, 0, 5),
        (0, 5, *new_payload, 0, 5),
        (0, 5, *new_payload, 0, 4),
    )
    for frame in intermediate_frames:
        with pytest.raises(ValueError, match="markers mismatch|odd/in progress"):
            ControlResult.from_words(frame)

    final_result = ControlResult.from_words((0, 4, *new_payload, 0, 4))
    assert final_result.snapshot_generation == 4
    assert final_result.completed_request_id == 17


def test_v39_bridge_model_emits_control_result_fixture_vectors():
    fixture_path = ROOT / "docs" / "scara_visual_programming" / "fixtures" / "control_result_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    vectors = {case["name"]: tuple(case["words"]) for case in fixture["cases"]}

    uncommissioned = VisualRuntimeBridgeModel()
    uncommissioned_hello = ControlRequest(
        Operation.HELLO, request_id=1, session_id=0x11223344, commit_token=1,
    )
    uncommissioned.process(
        uncommissioned_hello, now_ms=0, boot_id=0,
        boot_identity_valid=False, execution_busy=False,
    )
    assert uncommissioned.to_control_result(boot_id=0).to_words() == vectors[
        "uncommissioned_hello_rejected"
    ]

    boot_id, session_id = 0x01020304, 0x11223344
    accepted = VisualRuntimeBridgeModel()
    accepted_hello = ControlRequest(
        Operation.HELLO, request_id=16, session_id=session_id, commit_token=1,
    )
    accepted.process(
        accepted_hello, now_ms=0, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=False,
    )
    assert accepted.to_control_result(boot_id=boot_id).to_words() == vectors["hello_accepted"]

    bridge = VisualRuntimeBridgeModel()
    hello = ControlRequest(Operation.HELLO, 1, session_id=session_id, commit_token=1)
    bridge.process(hello, now_ms=0, boot_id=boot_id,
                   boot_identity_valid=True, execution_busy=False)

    upload_id = 0xA1B2C3D4
    image_crc = 0x55667788
    store = ProgramImageStore()
    store.begin(upload_id, 184, revision=8, image_crc32=image_crc)
    store.accept_chunk(upload_id, 0, tuple(range(CHUNK_WORDS)))
    store.accept_chunk(upload_id, 1, tuple(range(64)))

    begin = ControlRequest(
        Operation.BEGIN_UPLOAD, request_id=2, session_id=session_id,
        boot_id=boot_id, upload_id=upload_id, program_revision=8,
        total_image_words=184, image_crc32=image_crc, commit_token=2,
    )
    bridge.process(begin, now_ms=1, boot_id=boot_id,
                   boot_identity_valid=True, execution_busy=False)
    assert bridge.complete(2, 1)
    for request_id in range(3, 7):
        heartbeat = ControlRequest(
            Operation.HEARTBEAT, request_id=request_id,
            session_id=session_id, boot_id=boot_id, commit_token=60 + request_id,
        )
        bridge.process(heartbeat, now_ms=2, boot_id=boot_id,
                       boot_identity_valid=True, execution_busy=True)

    commit = ControlRequest(
        Operation.COMMIT_UPLOAD, request_id=7, session_id=session_id,
        boot_id=boot_id, upload_id=upload_id, program_revision=8,
        total_image_words=184, image_crc32=image_crc, commit_token=7,
    )
    bridge.process(commit, now_ms=2, boot_id=boot_id,
                   boot_identity_valid=True, execution_busy=True)
    heartbeat = ControlRequest(
        Operation.HEARTBEAT, request_id=8, session_id=session_id,
        boot_id=boot_id, commit_token=77,
    )
    bridge.process(heartbeat, now_ms=2, boot_id=boot_id,
                   boot_identity_valid=True, execution_busy=True)
    bridge.tick(now_ms=4, stop_on_lease_expiry=False)
    pending_words = bridge.to_control_result(boot_id=boot_id, store=store).to_words()
    assert pending_words == vectors["commit_pending_after_interleaved_heartbeat"]

    store.active_image = b"previous active image"
    store.active_revision = 85
    store.active_crc32 = 0x89ABCDEF
    store.reject_commit(14)
    bridge.tick(now_ms=252, stop_on_lease_expiry=False)
    assert bridge.complete(7, 2, 14)
    rejected_words = bridge.to_control_result(boot_id=boot_id, store=store).to_words()
    assert rejected_words == vectors["commit_rejected_preserves_previous_active_image"]


def test_control_result_v1_decoder_fails_closed_on_invalid_status_fields():
    fixture_path = ROOT / "docs" / "scara_visual_programming" / "fixtures" / "control_result_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    valid = list(fixture["cases"][1]["words"])

    invalid_cases = (
        (2, 0x0080, "unknown capability"),
        (3, 255, "geometry"),
        (12, 4, "result code"),
        (13, 16, "reason"),
        (28, 3, "owner"),
        (31, 4, "upload state"),
    )
    for index, value, message in invalid_cases:
        changed = valid.copy()
        changed[index] = value
        with pytest.raises(ValueError, match=message):
            ControlResult.from_words(changed)

    changed = valid.copy()
    changed[6:8] = [0, 0]
    with pytest.raises(ValueError, match="nonzero boot ID"):
        ControlResult.from_words(changed)
    changed = valid.copy()
    changed[16:18] = [0, 53]
    with pytest.raises(ValueError, match="chunk index"):
        ControlResult.from_words(changed)
    changed = valid.copy()
    changed[18:20] = [0, 6161]
    with pytest.raises(ValueError, match="received-word count"):
        ControlResult.from_words(changed)
    with pytest.raises(ValueError, match="exactly 32 WORDs"):
        ControlResult.from_words(valid[:-1])

    changed = valid.copy()
    changed[2] = True
    with pytest.raises(ValueError, match="unsigned WORDs"):
        ControlResult.from_words(changed)


def test_control_result_v1_offsets_match_v39_st_publisher():
    source = (
        ROOT / "Codesys_File" / "visual_programming" /
        "FB_RobotVisualRuntimeBridge.st"
    ).read_text(encoding="utf-8")
    assignments: dict[int, set[str]] = {}
    for index, expression in re.findall(r"InputImage\[(\d+)\]\s*:=\s*(.*?);", source):
        assignments.setdefault(int(index), set()).add(expression.strip())

    expected = {
        128: "WORD#16#5356", 129: "WORD#1", 130: "Capabilities",
        131: "WORD#256", 132: "WORD#24", 133: "WORD#120",
        134: "UDINT_TO_WORD(SHR(BootId, 16))", 135: "UDINT_TO_WORD(BootId)",
        136: "UDINT_TO_WORD(SHR(SessionGuard.ActiveSessionId, 16))",
        137: "UDINT_TO_WORD(SessionGuard.ActiveSessionId)",
        138: "UDINT_TO_WORD(SHR(ResponseRequestId, 16))",
        139: "UDINT_TO_WORD(ResponseRequestId)", 140: "ResponseResult",
        141: "ResponseReason",
        142: "UDINT_TO_WORD(SHR(ProgramStore.StagingUploadId, 16))",
        143: "UDINT_TO_WORD(ProgramStore.StagingUploadId)", 144: "WORD#0",
        145: "ProgramStore.NextChunkIndex", 146: "WORD#0",
        147: "UINT_TO_WORD(ProgramStore.StagingUploadWords)",
        148: "UDINT_TO_WORD(SHR(ProgramStore.ActiveRevision, 16))",
        149: "UDINT_TO_WORD(ProgramStore.ActiveRevision)",
        150: "UDINT_TO_WORD(SHR(ProgramStore.ActiveCRC32, 16))",
        151: "UDINT_TO_WORD(ProgramStore.ActiveCRC32)",
        152: "UDINT_TO_WORD(SHR(CalibrationFingerprint, 16))",
        153: "UDINT_TO_WORD(CalibrationFingerprint)",
        154: "WORD#0", 155: "WORD#0",
        156: "CommandArbiter.Owner", 157: "SessionGuard.LeaseRemainingMs",
        158: "LatestHeartbeatToken", 159: "ProgramStore.UploadState",
    }
    for index, expression in expected.items():
        assert expression in assignments.get(index, set()), (index, expression)

    assert CONTROL_SNAPSHOT_OFFSET == 126
    assert CONTROL_SNAPSHOT_WORDS == 36
    assert CONTROL_RESULT_END_MARKER_OFFSET == 160
    for index in (126, 127):
        assert any("InProgressResultGeneration" in expression
                   for expression in assignments.get(index, set()))
        assert any("NextResultGeneration" in expression
                   for expression in assignments.get(index, set()))
    for index in (160, 161):
        assert any("InProgressResultGeneration" in expression
                   for expression in assignments.get(index, set()))
        assert any("NextResultGeneration" in expression
                   for expression in assignments.get(index, set()))

    invalidate_end = source.index("InputImage[160] := UDINT_TO_WORD(SHR(InProgressResultGeneration, 16));")
    invalidate_start = source.index("InputImage[126] := UDINT_TO_WORD(SHR(InProgressResultGeneration, 16));")
    payload_update = source.index("InputImage[128] := WORD#16#5356;", invalidate_start)
    publish_end = source.index("InputImage[160] := UDINT_TO_WORD(SHR(NextResultGeneration, 16));", payload_update)
    publish_start = source.index("InputImage[126] := UDINT_TO_WORD(SHR(NextResultGeneration, 16));", publish_end)
    assert invalidate_end < invalidate_start < payload_update < publish_end < publish_start


def test_v39_plc_upload_slice_is_wired_fail_closed():
    plc_source = ROOT / "Codesys_File" / "visual_programming"
    bridge = (plc_source / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    store = (plc_source / "FB_RobotProgramStore.st").read_text(encoding="utf-8")
    image_validator = (plc_source / "FB_RobotCompiledImageValidator.st").read_text(encoding="utf-8")

    assert "RequestValidator(HoldingImage := HoldingImage)" in bridge
    assert "SessionGuard(" in bridge and "CompleteNonHeartbeat := CompletionAtStart" in bridge
    assert "StagingImage := StagingImage" in bridge and "Image := StagingImage" in bridge
    assert "Capabilities := WORD#0" in bridge
    assert "Run controls are intentionally unavailable" in bridge
    assert "GuardRequestEvent := RequestValidator.RequestEvent AND NOT StopBusyRejected;" in bridge
    assert "WORD#7, WORD#8, WORD#9, WORD#10, WORD#12:" in bridge
    assert "PendingCompletionReason := WORD#14;" in bridge
    assert "DirectUnsupported" not in bridge
    assert "StartRequest := FALSE" in bridge and "Dispatch := FALSE" in bridge
    assert "no verified calibration/tool binding" in bridge
    assert "IF ImageValidator.Valid THEN" in bridge
    assert "StoreCommitPassed := FALSE" in bridge
    assert "ActiveProgramBanks[DestinationBankIndex, I] := StagingImage[I]" in store
    assert "ActiveBankIndex := DestinationBankIndex;" in store
    assert "ActiveImageGeneration := ActiveImageGeneration + UDINT#1; (* even; publish last *)" in store
    assert "ActiveImage[I] := StagingImage[I]" not in store
    assert "LastAcceptedChunkWords" in store
    assert "ELSIF ChunkIndex <> NextChunkIndex" in store
    assert "CancelRequest : BOOL" in image_validator
    assert "IF CancelEdge.Q AND Busy THEN" in image_validator


def test_v48_program_store_publishes_inactive_bank_and_sequencer_samples_selector():
    source_dir = ROOT / "Codesys_File" / "visual_programming"
    store = (source_dir / "FB_RobotProgramStore.st").read_text(encoding="utf-8")
    bridge = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    sequencer = (source_dir / "FB_RobotSequencer.st").read_text(encoding="utf-8")
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v45.py").read_text(encoding="utf-8")
    launcher = (ROOT / "Codesys_File" / "codesys_run_visual_runtime_v48_guarded.ps1").read_text(encoding="utf-8")

    commit = store.split("ELSIF EdgeCommit.Q THEN", 1)[1]
    publish_markers = (
        "ActiveImageGeneration := ActiveImageGeneration + UDINT#1; (* odd *)",
        "ActiveProgramBanks[DestinationBankIndex, I] := StagingImage[I];",
        "ActiveRevision := StagingRevision;",
        "ActiveBankIndex := DestinationBankIndex;",
        "ActiveImageGeneration := ActiveImageGeneration + UDINT#1; (* even; publish last *)")
    positions = [commit.index(marker) for marker in publish_markers]
    assert positions == sorted(positions)
    assert "(ActiveImageGeneration MOD UDINT#2) <> UDINT#0" in store
    assert "ActiveImageGeneration > UDINT#16#FFFFFFFD" in store
    assert "ActiveBankIndex > UINT#1" in store
    assert "ActiveProgramBanks[ActiveBankIndex, I] := StagingImage[I]" not in store

    store_call = bridge.index("ProgramStore(")
    sequencer_call = bridge.index("Sequencer(")
    assert store_call < sequencer_call
    assert "ActiveProgramBanks := ActiveImageBanks" in bridge
    assert "ActiveBankIndex := ProgramStore.ActiveBankIndex" in bridge
    assert "ProgramBanks := ActiveImageBanks" in bridge
    assert "ProgramBanks[RunBankIndex," in sequencer
    assert "ProgramImage" not in sequencer
    assert "ActiveBankIndex <= UINT#1" in sequencer
    assert "RunImageGeneration := ActiveImageGeneration;" in sequencer
    assert "ActiveImageGeneration <> RunImageGeneration" in sequencer
    assert "ActiveImageGeneration := ProgramStore.ActiveImageGeneration," in bridge
    assert "ProgramStore.ActiveImageGeneration MOD UDINT#2" in bridge

    assert '48: "DoubleBufferedProgramCommit"' in builder
    assert "validate_program_store_banks" in builder
    assert "validate_sequencer_banks" in builder
    assert "validate_bridge_banks" in builder
    assert "V48_DOUBLE_BUFFER_COMMIT_AND_SEQUENCER_BANK_SELECTION_VALIDATED" in builder
    assert "--scriptargs:''48'' --noUI" in launcher
    assert "v47_postverify_device.native" in launcher
    assert "PSOC_E84_SCARA_Codesys_Integrated_v48_DoubleBufferedProgramCommit.project" in launcher
    assert "CODESYS process preflight blocked v48 build; no process was stopped" in launcher
    assert "-WindowStyle Hidden" in launcher

    builder_path = ROOT / "Codesys_File" / "codesys_create_visual_runtime_v45.py"
    tree = ast.parse(builder_path.read_text(encoding="utf-8"))
    names = {
        "normalize_native",
        "validate_program_store_banks",
        "validate_sequencer_banks",
        "validate_bridge_banks",
    }
    functions = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    }
    namespace = {}
    for name in ("normalize_native", "validate_program_store_banks",
                 "validate_sequencer_banks", "validate_bridge_banks"):
        module = ast.Module(body=[functions[name]], type_ignores=[])
        ast.fix_missing_locations(module)
        code = compile(module, str(builder_path), "exec")
        function_code = next(
            item for item in code.co_consts
            if isinstance(item, CodeType) and item.co_name == name
        )
        namespace[name] = FunctionType(function_code, namespace)
    namespace["validate_program_store_banks"](store)
    namespace["validate_sequencer_banks"](sequencer)
    namespace["validate_bridge_banks"](bridge)
    with pytest.raises(Exception, match="copy only to the inactive program bank"):
        namespace["validate_program_store_banks"](
            store.replace(
                "ActiveProgramBanks[DestinationBankIndex, I] := StagingImage[I];",
                "ActiveProgramBanks[ActiveBankIndex, I] := StagingImage[I];",
                1,
            ))
    with pytest.raises(Exception, match="latched run bank"):
        namespace["validate_sequencer_banks"](
            sequencer.replace("ProgramBanks[RunBankIndex,", "ProgramBanks[ActiveBankIndex,"))
    with pytest.raises(Exception, match="bank-wiring marker missing"):
        namespace["validate_bridge_banks"](
            bridge.replace("ActiveImageGeneration := ProgramStore.ActiveImageGeneration,", ""))


def test_v49_sequencer_publishes_active_and_completed_source_identity():
    source_dir = ROOT / "Codesys_File" / "visual_programming"
    sequencer = (source_dir / "FB_RobotSequencer.st").read_text(encoding="utf-8")
    bridge = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder_path = ROOT / "Codesys_File" / "codesys_create_visual_runtime_v45.py"
    builder = builder_path.read_text(encoding="utf-8")

    tree = ast.parse(builder)
    names = {"normalize_native", "validate_runtime_source_ordinals"}
    functions = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    }
    namespace = {}
    for name in ("normalize_native", "validate_runtime_source_ordinals"):
        module = ast.Module(body=[functions[name]], type_ignores=[])
        ast.fix_missing_locations(module)
        code = compile(module, str(builder_path), "exec")
        function_code = next(
            item for item in code.co_consts
            if isinstance(item, CodeType) and item.co_name == name
        )
        namespace[name] = FunctionType(function_code, namespace)

    namespace["validate_runtime_source_ordinals"](sequencer, bridge)
    assert "49: \"RuntimeSourceOrdinal\"" in builder
    assert "RuntimeSource[18] := UDINT_TO_WORD(SHR(Sequencer.SourceOrdinal, 16));" in bridge
    assert "RuntimeSource[48] := UDINT_TO_WORD(SHR(Sequencer.CompletedSourceOrdinal, 16));" in bridge

    reordered_completion = sequencer.replace(
        "    CompletedSourceOrdinal := SourceOrdinal;\n"
        "    CompletedOccurrenceOrdinal := OccurrenceOrdinal;\n"
        "    ActivePC := ActivePC + UINT#1;",
        "    ActivePC := ActivePC + UINT#1;\n"
        "    CompletedSourceOrdinal := SourceOrdinal;\n"
        "    CompletedOccurrenceOrdinal := OccurrenceOrdinal;",
        1,
    )
    with pytest.raises(Exception, match="before advancing PC"):
        namespace["validate_runtime_source_ordinals"](reordered_completion, bridge)
    with pytest.raises(Exception, match="bridge source-ordinal marker missing"):
        namespace["validate_runtime_source_ordinals"](
            sequencer, bridge.replace("RuntimeSource[51] := UDINT_TO_WORD(Sequencer.CompletedOccurrenceOrdinal);", ""))


def test_v50_calibration_fingerprint_is_read_only_canonical_and_fail_closed():
    codesys_dir = ROOT / "Codesys_File"
    controller = (codesys_dir / "FB_SCARA_Controller.st").read_text(encoding="utf-8")
    bridge = (codesys_dir / "visual_programming" / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder_path = codesys_dir / "codesys_create_visual_runtime_v45.py"
    builder = builder_path.read_text(encoding="utf-8")
    tree = ast.parse(builder)
    selected = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"normalize_native", "validate_calibration_fingerprint_project"}
    }
    module = ast.Module(
        body=[selected["normalize_native"], selected["validate_calibration_fingerprint_project"]],
        type_ignores=[],
    )
    ast.fix_missing_locations(module)
    namespace: dict[str, object] = {}
    exec(compile(module, str(builder_path), "exec"), namespace)

    plc_call = (
        "CalibrationFingerprint := fbScara.CalibrationFingerprint,\n"
        "CalibrationFingerprintValid := fbScara.CalibrationFingerprintValid,")
    namespace["validate_calibration_fingerprint_project"](controller, bridge, plc_call)
    assert "50: \"CanonicalCalibrationFingerprint\"" in builder
    assert "RuntimeSource[44] := UDINT_TO_WORD(SHR(CalibrationFingerprint, 16));" in bridge
    assert "RuntimeSource[45] := UDINT_TO_WORD(CalibrationFingerprint);" in bridge
    assert "RuntimeSource[46] := WORD#0; (* Tool map is not commissioned. *)" in bridge
    assert "Capabilities := WORD#0" in bridge and "Dispatch := FALSE" in bridge

    unsafe_controller = controller.replace(
        "CalibrationScaledLocal := Link1_cm * LREAL#10000.0;",
        "CalibrationScaledLocal := VisuLink1_cm * LREAL#10000.0;",
        1,
    )
    with pytest.raises(Exception, match="uncommitted editor"):
        namespace["validate_calibration_fingerprint_project"](
            unsafe_controller, bridge, plc_call)


def test_v51_retained_calibration_profile_is_read_only_and_seqlock_guarded():
    codesys_dir = ROOT / "Codesys_File"
    controller = (codesys_dir / "FB_SCARA_Controller.st").read_text(encoding="utf-8")
    bridge = (codesys_dir / "visual_programming" / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder_path = codesys_dir / "codesys_create_visual_runtime_v45.py"
    builder = builder_path.read_text(encoding="utf-8")
    tree = ast.parse(builder)
    selected = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"normalize_native", "validate_read_only_calibration_profile_project"}
    }
    module = ast.Module(
        body=[selected["normalize_native"], selected["validate_read_only_calibration_profile_project"]],
        type_ignores=[],
    )
    ast.fix_missing_locations(module)
    namespace: dict[str, object] = {}
    exec(compile(module, str(builder_path), "exec"), namespace)
    plc_call = "CalibrationVector := fbScara.CalibrationVector,\n"

    namespace["validate_read_only_calibration_profile_project"](controller, bridge, plc_call)
    assert "51: \"ReadOnlyCalibrationProfile\"" in builder
    assert "CalibrationVector[CalibrationIndexLocal] := WORD#0;" in controller
    assert "CalibrationVector[CalibrationIndexLocal] := CalibrationWords[CalibrationIndexLocal];" in controller
    assert "InputImage[168 + CalibrationProfileIndex] := CalibrationVector[CalibrationProfileIndex];" in bridge
    assert "Capabilities := WORD#0" in bridge and "Dispatch := FALSE" in bridge

    with pytest.raises(Exception, match="must not enable capabilities"):
        namespace["validate_read_only_calibration_profile_project"](
            controller, bridge.replace("Capabilities := WORD#0", "Capabilities := WORD#1"), plc_call)


def test_v52_encoder_feedback_age_gates_fk_pose_and_keeps_legacy_offsets():
    codesys_dir = ROOT / "Codesys_File"
    controller = (codesys_dir / "FB_SCARA_Controller.st").read_text(encoding="utf-8")
    bridge = (codesys_dir / "visual_programming" / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder_path = codesys_dir / "codesys_create_visual_runtime_v45.py"
    builder = builder_path.read_text(encoding="utf-8")
    tree = ast.parse(builder)
    selected = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"normalize_native", "validate_actual_pose_feedback_route"}
    }
    module = ast.Module(
        body=[selected["normalize_native"], selected["validate_actual_pose_feedback_route"]],
        type_ignores=[],
    )
    ast.fix_missing_locations(module)
    namespace: dict[str, object] = {}
    exec(compile(module, str(builder_path), "exec"), namespace)

    namespace["validate_actual_pose_feedback_route"](controller, bridge, builder)
    assert "52: \"FreshEncoderFeedbackAndFkPose\"" in builder
    assert "GATEWAY_IO_INPUT_COUNT   (125U)" in (
        (ROOT / "proj_cm33_ns" / "protocols" / "modbus" / "gateway_io_map.h")
        .read_text(encoding="utf-8")
    )
    gateway_header = (
        ROOT / "proj_cm33_ns" / "protocols" / "modbus" / "gateway_io_map.h"
    ).read_text(encoding="utf-8")
    assert "GATEWAY_IO_MAP_VERSION (8U)" in gateway_header
    assert "GATEWAY_DI_MIRROR_IR     (4U)" in gateway_header
    assert "GATEWAY_DO_MIRROR_IR     (5U)" in gateway_header

    stale_gate_removed = controller.replace(
        "(PositionFeedbackAgeMs < WORD#700)", "(PositionFeedbackAgeMs < WORD#7000)", 1
    )
    with pytest.raises(Exception, match="v52 encoder-age/FK-pose route marker missing"):
        namespace["validate_actual_pose_feedback_route"](stale_gate_removed, bridge, builder)


def test_wait_di_bridge_uses_gateway_quality_and_age_and_fails_closed():
    plc_source = ROOT / "Codesys_File" / "visual_programming"
    bridge = (plc_source / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    sequencer = (plc_source / "FB_RobotSequencer.st").read_text(encoding="utf-8")
    gateway_header = (ROOT / "proj_cm33_ns" / "protocols" / "modbus" / "gateway_io_map.h").read_text(encoding="utf-8")
    gateway_map = (ROOT / "proj_cm33_ns" / "protocols" / "modbus" / "gateway_io_map.c").read_text(encoding="utf-8")
    field_service = (ROOT / "proj_cm33_ns" / "devices" / "i2c" / "field_i2c_service.c").read_text(encoding="utf-8")
    gateway_app = (ROOT / "proj_cm33_ns" / "app" / "gateway_app.c").read_text(encoding="utf-8")
    legacy_plc = (ROOT / "Codesys_File" / "PLC_PRG_SCARA_LocalHMI.st").read_text(encoding="utf-8")
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v41.py").read_text(encoding="utf-8")

    # Map v8 retains the source-7 quality/age offsets and adds identity for
    # successful physical acquisitions; WAIT_DI consumes quality and age
    # fail-closed.
    assert "GATEWAY_IO_MAP_VERSION (8U)" in gateway_header
    assert "GATEWAY_DI_MIRROR_IR     (4U)" in gateway_header
    assert "GATEWAY_DO_MIRROR_IR     (5U)" in gateway_header
    assert "GATEWAY_DI_STATUS_IR     (71U)" in gateway_header
    assert "GATEWAY_DI_SAMPLE_AGE_IR (90U)" in gateway_header
    assert "GATEWAY_DI_BOOT_NONCE_IR        (6U)" in gateway_header
    assert "GATEWAY_DI_SAMPLE_SEQUENCE_IR   (10U)" in gateway_header
    assert "GATEWAY_DI_ACQUISITION_TIME_IR  (12U)" in gateway_header
    assert "GATEWAY_DI_SOURCE_FLAGS_IR      (14U)" in gateway_header
    assert "GATEWAY_DI_SOURCE_SCHEMA_IR     (15U)" in gateway_header
    assert "GATEWAY_IO_INPUT_COUNT   (125U)" in gateway_header
    assert "GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR (120U)" in gateway_header
    assert "FOR I := 0 TO 31 DO StatusWords[I] := Input_Registers[64 + I]; END_FOR;" in legacy_plc
    assert "input_regs[GATEWAY_DI_STATUS_IR] = GATEWAY_STATUS_VALID" in gateway_map
    assert "input_regs[GATEWAY_DI_SAMPLE_AGE_IR] = 0U" in gateway_map
    assert "GATEWAY_DI_SOURCE_SAMPLE_VALID   (1U << 1U)" in gateway_header
    assert "gateway_io_map_set_di_boot_identity(identity.nonce, identity.valid);" in gateway_app
    assert re.search(
        r"gateway_io_map_publish_di\(\s*"
        r"mcp23017_decode_inputs\(rx_data, 0xFFFFU\), now_ms\);",
        field_service,
    )
    assert "put32(input_regs, GATEWAY_DI_SAMPLE_SEQUENCE_IR," in gateway_map
    assert "put32(input_regs, GATEWAY_DI_ACQUISITION_TIME_IR, now_ms);" in gateway_map
    assert "flags |= GATEWAY_DI_SOURCE_SAMPLE_VALID;" in gateway_map
    legacy_di_update = gateway_map.split(
        "void gateway_io_map_set_di(", 1
    )[1].split("void gateway_io_map_set_di_boot_identity(", 1)[0]
    assert "GATEWAY_DI_SOURCE_IDENTITY_VALID" in legacy_di_update
    assert "GATEWAY_DI_SOURCE_SAMPLE_VALID" not in legacy_di_update
    assert "DIQuality : WORD" in bridge and "DISampleAgeMs : WORD" in bridge
    assert "((DIQuality AND WORD#1) <> WORD#0)" in bridge
    assert "((DIQuality AND WORD#8) = WORD#0)" in bridge
    assert "(DISampleAgeMs < WORD#700)" in bridge
    assert "DIFreshMaskLocal := WORD#16#FFFF" in bridge
    assert "DIFreshMask := DIFreshMaskLocal" in bridge
    assert "DIImage := DIImage" in bridge
    assert "Capabilities := WORD#0" in bridge
    assert "DIFreshMask : WORD" in sequencer
    assert "DIImage := BYTE_TO_WORD(DI_Bytes[0]) OR SHL(BYTE_TO_WORD(DI_Bytes[1]), 8)" in builder
    assert "DIQuality := StatusWords[7]" in builder
    assert "DISampleAgeMs := StatusWords[26]" in builder


def test_legacy_stop_edge_is_latched_until_mailbox_accepts_it():
    root = ROOT / "Codesys_File"
    controller = (root / "FB_SCARA_Controller.st").read_text(encoding="utf-8")
    plc = (root / "PLC_PRG_SCARA_LocalHMI.st").read_text(encoding="utf-8")

    assert "StopRequestPending : BOOL := FALSE;" in controller
    assert "IF EdgeStop.Q THEN\n    StopRequestPending := TRUE;" in controller
    assert "IF StopRequestPending THEN\n    SelectedCommand := WORD#4;" in controller
    assert "IF SelectedCommand = WORD#4 THEN StopRequestPending := FALSE; END_IF;" in controller
    assert "(NOT CommandPending) AND" in controller
    assert "6: fbScara.StopAll := TRUE;" in plc


def test_visual_stop_is_sequence_correlated_and_never_claims_unverified_stop():
    root = ROOT / "Codesys_File"
    source_dir = root / "visual_programming"
    bridge = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    monitor = (source_dir / "FB_RobotStopMonitor.st").read_text(encoding="utf-8")
    builder = (root / "codesys_create_visual_runtime_v41.py").read_text(encoding="utf-8")

    assert "StopConfirmed := StopMonitor.StopConfirmed" in bridge
    assert "StopConfirmed := TRUE" not in bridge
    assert "LegacyStopPulse := FALSE;" in bridge and "LegacyStopPulse := TRUE;" in bridge
    assert "StopBusyRejected" in bridge and "ResponseReason := WORD#5" in bridge
    assert "RequestIdValue <> SessionGuard.LatestNonHeartbeatRequestId" in bridge
    assert bridge.index("RequestIdValue := SHL(") < bridge.index("StopBusyRejected :=")
    assert "StopRequest := SessionGuard.StopRequest" in bridge
    assert "StartRequest := FALSE" in bridge and "Dispatch := FALSE" in bridge
    assert "Capabilities := WORD#0" in bridge

    assert "LegacySequence <> BaselineSequence" in monitor
    assert "GatewayStatus[0] = DispatchedSequence" in monitor
    assert "GatewayStatus[1] = WORD#5" in monitor and "AND SawStopping" in monitor
    assert "GatewayStatus[2] = WORD#0" in monitor
    assert "GatewaySafety[30] = WORD#16#0007" in monitor
    assert "GatewaySafety[31] = WORD#0" in monitor
    assert "GatewayStatus[10 + I] <> WORD#1" in monitor
    assert "GatewaySafety[27 + I] >= WORD#700" in monitor
    assert "PT := T#7s" in monitor
    assert "FailureReason := WORD#13" in monitor

    assert "LegacyStopPulse" in builder
    assert "LegacyCommand := Motion_Command[1]" in builder
    assert "GatewaySafety := StatusWords" in builder


def test_sequencer_stop_gate_requires_fresh_confirmation_and_is_wired_fail_closed():
    source_dir = ROOT / "Codesys_File" / "visual_programming"
    sequencer = (source_dir / "FB_RobotSequencer.st").read_text(encoding="utf-8")
    bridge = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v41.py").read_text(encoding="utf-8")
    sequencer_call = bridge.split("Sequencer(", 1)[1].split("ActionAdapter(", 1)[0]

    assert "StopConfirmationArmed : BOOL := FALSE;" in sequencer
    assert "IF NOT StopConfirmed THEN StopConfirmationArmed := TRUE; END_IF;" in sequencer
    assert "IF StopConfirmationArmed AND StopConfirmed THEN" in sequencer
    assert "StopRequest := SessionGuard.StopRequest" in sequencer_call
    assert "StopConfirmed := StopMonitor.StopConfirmed" in sequencer_call
    assert "replace_source(find_one(project, \"FB_RobotSequencer\"), SEQUENCER_SOURCE)" in builder
    assert "sequencer_impl" in builder and "sequencer_decl" in builder
    # Run remains disabled: this source-only STOP correction does not enable AUTO.
    assert "StartRequest := FALSE" in bridge and "Dispatch := FALSE" in bridge


def test_sequencer_pause_finishes_active_wait_instead_of_restarting_it():
    source_dir = ROOT / "Codesys_File" / "visual_programming"
    sequencer = (source_dir / "FB_RobotSequencer.st").read_text(encoding="utf-8")
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v41.py").read_text(encoding="utf-8")

    assert "CurrentInstructionActive : BOOL := FALSE;" in sequencer
    assert "CurrentInstructionActive := TRUE;\n        ImageOffset := UINT#16 + ActivePC * UINT#24;" in sequencer
    assert "(ActionPhase = WORD#0) AND PausePending AND\n          NOT CurrentInstructionActive" in sequencer
    assert "CurrentInstructionActive := FALSE;\n    TimerPC := UINT#65535;" in sequencer
    assert '"pause waits for the active instruction boundary"' in builder

    for opcode_section in ("ELSIF InstructionOpcode = WORD#5", "ELSIF InstructionOpcode = WORD#6"):
        start = sequencer.index(opcode_section)
        next_instruction = sequencer.find("ELSIF ", start + len(opcode_section))
        section = sequencer[start:next_instruction]
        assert "InstructionComplete := TRUE;" in section


def test_sequencer_accepts_correlated_terminal_without_observed_ack():
    source = ROOT / "Codesys_File" / "visual_programming" / "FB_RobotSequencer.st"
    sequencer = source.read_text(encoding="utf-8")
    action_start = sequencer.index("ELSIF (InstructionOpcode >= WORD#1)")
    action_end = sequencer.index(
        "\n        ELSE\n            ProgramState := WORD#8;\n            ErrorCode := WORD#9;",
        action_start,
    )
    action_logic = sequencer[action_start:action_end]

    # Action IDs are never reused by a Run Reset, so a retained terminal result
    # from a prior action cannot accidentally complete a later action.
    assert "ActiveActionId := UDINT#0" not in sequencer
    assert "IF ActiveActionId = UDINT#16#FFFFFFFF THEN" in action_logic
    assert action_logic.index("AcceptedResult <> WORD#1") < action_logic.index(
        "TerminalActionId = ActiveActionId",
    )
    assert action_logic.index("TerminalActionId = ActiveActionId") < action_logic.index(
        "AcceptedResult = WORD#1",
    )
    assert "IF TerminalResult = WORD#1 THEN\n                        InstructionComplete := TRUE;" in action_logic
    assert "ELSE\n                        ProgramState := WORD#5;\n                        FaultAfterStop := TRUE;" in action_logic


def test_sequencer_latches_reject_timeout_and_confirmed_stop_abort_to_active_action():
    codesys_dir = ROOT / "Codesys_File"
    visual_dir = codesys_dir / "visual_programming"
    sequencer = (visual_dir / "FB_RobotSequencer.st").read_text(encoding="utf-8")
    bridge = (visual_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder = (codesys_dir / "codesys_create_visual_runtime_v45.py").read_text(encoding="utf-8")

    stop_start = sequencer.index("IF EdgeStop.Q")
    stop_end = sequencer.index("IF ProgramState = WORD#5 THEN", stop_start)
    stop_edge = sequencer[stop_start:stop_end]
    assert "StopAbortsActiveAction := CurrentInstructionActive AND" in stop_edge
    assert stop_edge.index("StopAbortsActiveAction := CurrentInstructionActive") < stop_edge.index(
        "CurrentInstructionActive := FALSE;",
    )
    stop_confirm = sequencer[stop_end:sequencer.index("IF EdgeReset.Q", stop_end)]
    assert "IF StopAbortsActiveAction THEN\n            LastActionResult := WORD#4;" in stop_confirm
    assert "StopAbortsActiveAction := FALSE;" in stop_confirm

    action_start = sequencer.index("ELSIF (InstructionOpcode >= WORD#1)")
    action_end = sequencer.index(
        "\n        ELSE\n            ProgramState := WORD#8;\n            ErrorCode := WORD#9;",
        action_start,
    )
    action_logic = sequencer[action_start:action_end]
    timeout_start = action_logic.index("IF ActionTimeoutTimer.Q THEN")
    reject_start = action_logic.index("ELSIF (AcceptedActionId = ActiveActionId)")
    terminal_start = action_logic.index("ELSIF (TerminalActionId = ActiveActionId)")
    assert timeout_start < reject_start < terminal_start
    assert "LastActionResult := WORD#3;" in action_logic[timeout_start:reject_start]
    assert "LastActionResult := WORD#2;" in action_logic[reject_start:terminal_start]
    assert "LastActionResult := TerminalResult;" in action_logic[terminal_start:]

    # A failure result is paired with the retained active PC/node/action ID;
    # CompletedActionId remains the previous successful action.
    for marker in (
        "RuntimeSource[16] := UINT_TO_WORD(Sequencer.ActivePC);",
        "RuntimeSource[18] := UDINT_TO_WORD(SHR(Sequencer.SourceOrdinal, 16));",
        "RuntimeSource[19] := UDINT_TO_WORD(Sequencer.SourceOrdinal);",
        "RuntimeSource[22] := UDINT_TO_WORD(SHR(Sequencer.ActiveActionId, 16));",
        "RuntimeSource[23] := UDINT_TO_WORD(Sequencer.ActiveActionId);",
        "RuntimeSource[25] := Sequencer.LastActionResult;",
    ):
        assert marker in bridge
    assert "def validate_sequencer_terminal_contract(sequencer_text, bridge_text):" in builder
    assert "validate_sequencer_terminal_contract(native, native)" in builder
    assert builder.count("validate_sequencer_terminal_contract(") >= 5

    builder_path = codesys_dir / "codesys_create_visual_runtime_v45.py"
    builder_tree = ast.parse(builder_path.read_text(encoding="utf-8"))
    validator_node = next(
        node for node in builder_tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "validate_sequencer_terminal_contract"
    )
    validator_module = ast.Module(body=[validator_node], type_ignores=[])
    ast.fix_missing_locations(validator_module)
    validator_namespace = {
        "normalize_native": lambda text: text.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&amp;", "&"),
    }
    exec(compile(validator_module, str(builder_path), "exec"), validator_namespace)
    validator = validator_namespace["validate_sequencer_terminal_contract"]
    validator(sequencer, bridge)
    with pytest.raises(Exception, match="local action timeout must latch TIMEOUT"):
        validator(sequencer.replace("LastActionResult := WORD#3;", ""), bridge)


def test_sequencer_enters_ready_for_valid_image_and_store_is_idle_gated():
    source_dir = ROOT / "Codesys_File" / "visual_programming"
    sequencer = (source_dir / "FB_RobotSequencer.st").read_text(encoding="utf-8")
    bridge = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v41.py").read_text(encoding="utf-8")

    assert "(ProgramState = WORD#0) AND ProgramValid AND PrerequisitesOK" in sequencer
    assert "InstructionCount := WORD_TO_UINT(ProgramBanks[RunBankIndex, 2]);" in sequencer
    assert "IF (ProgramState = WORD#1) AND ProgramValid THEN" in sequencer
    reset_gate = sequencer.split("IF EdgeReset.Q", 1)[1].split("END_IF;", 1)[0]
    assert "AND PrerequisitesOK AND ProgramValid THEN" in reset_gate
    assert "RunIdle := (Sequencer.ProgramState <> WORD#2) AND" in bridge
    assert "(Sequencer.ProgramState <> WORD#3) AND" in bridge
    assert "(Sequencer.ProgramState <> WORD#4) AND" in bridge
    assert "(Sequencer.ProgramState <> WORD#5)," in bridge
    assert '"validated image becomes READY only with machine prerequisites"' in builder
    assert '"program store refuses image replacement during RUN/PAUSE/STOP states"' in builder
    assert '"Reset requires a validated active image"' in builder


def test_command_arbiter_stop_latch_requires_fresh_confirmation_and_builder_replaces_it():
    source = ROOT / "Codesys_File" / "visual_programming" / "FB_RobotCommandArbiter.st"
    builder_path = ROOT / "Codesys_File" / "codesys_create_visual_runtime_v41.py"
    arbiter = source.read_text(encoding="utf-8")
    builder = builder_path.read_text(encoding="utf-8")

    assert "StopConfirmationArmed : BOOL := FALSE;" in arbiter
    assert "IF NOT StopConfirmed THEN StopConfirmationArmed := TRUE; END_IF;" in arbiter
    assert "IF StopConfirmationArmed AND StopConfirmed AND" in arbiter
    assert "ManualPermitted := (Owner = WORD#1) AND NOT StopLatched;" in arbiter
    assert "ELSIF Owner <> WORD#1 THEN" in arbiter
    assert "ELSIF Owner <> WORD#2 THEN" in arbiter
    assert 'replace_source(find_one(project, "FB_RobotCommandArbiter"), ARBITER_SOURCE)' in builder
    assert '"FB_RobotCommandArbiter"' in builder


def test_action_adapter_requires_arbiter_auto_permission_and_builder_reloads_source():
    source_dir = ROOT / "Codesys_File" / "visual_programming"
    adapter = (source_dir / "FB_RobotActionAdapter.st").read_text(encoding="utf-8")
    bridge = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v41.py").read_text(encoding="utf-8")

    assert "AutoPermitted : BOOL := FALSE;" in adapter
    assert "ELSIF NOT AutoPermitted THEN" in adapter
    assert "RejectReason := WORD#5;" in adapter
    assert "ControllerStop := StopRequest;" in adapter
    action_call = bridge.split("ActionAdapter(", 1)[1].split(");", 1)[0]
    assert "Enable := FALSE" in action_call
    assert "AutoPermitted := CommandArbiter.AutoPermitted" in action_call
    assert 'replace_source(find_one(project, "FB_RobotActionAdapter"), ACTION_ADAPTER_SOURCE)' in builder
    assert '"ActionAdapter requires explicit AUTO ownership"' in builder
    assert '"ActionAdapter receives arbiter AUTO permission"' in builder
    assert '"priority STOP remains independent of AUTO ownership"' in builder


def test_action_adapter_emits_guarded_pure_z_intent_without_enabling_bridge():
    source_dir = ROOT / "Codesys_File" / "visual_programming"
    adapter = (source_dir / "FB_RobotActionAdapter.st").read_text(encoding="utf-8")
    bridge = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v44.py").read_text(encoding="utf-8")

    assert "ZAxisReady : BOOL := FALSE;" in adapter
    assert "DispatchedActionId := UDINT#0;" in adapter
    z_action = adapter.split(
        "ELSIF Opcode = WORD#2 THEN (* guarded absolute Z-only intent *)", 1)[1]
    z_action = z_action.split("ELSIF Opcode = WORD#3 THEN", 1)[0]
    assert "ELSIF AxisMask <> WORD#4 THEN" in z_action
    assert "ELSIF NOT ZAxisReady THEN" in z_action
    assert "TargetZ_mm := DINT_TO_LREAL(Arg0) / 1000.0;" in z_action
    assert "ControllerMoveZ := TRUE;" in z_action
    assert "ControllerMoveXYZ := TRUE" not in z_action

    xyz_action = adapter.split("ELSIF Opcode = WORD#1 THEN", 1)[1]
    assert "IF (AxisMask = WORD#7) AND NOT ZAxisReady THEN" in xyz_action
    action_call = bridge.split("ActionAdapter(", 1)[1].split(");", 1)[0]
    assert "Enable := FALSE" in action_call
    assert "Dispatch := FALSE" in action_call
    assert "ZAxisReady := FALSE" in action_call
    assert 'replace_source(find_one(project, "FB_RobotActionAdapter"), ACTION_SOURCE)' in builder
    assert 'replace_source(find_one(project, "FB_RobotVisualRuntimeBridge"), BRIDGE_SOURCE)' in builder


def test_v44_guarded_builder_checks_primary_build_messages_and_reopened_fail_closed_gates():
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v44.py").read_text(encoding="utf-8")
    launcher = (ROOT / "Codesys_File" / "codesys_run_visual_runtime_v44_guarded.ps1").read_text(encoding="utf-8")

    assert "projects.create(OUTPUT, primary=True)" in builder
    assert "if not application.is_active_application" in builder
    assert "application.build()" in builder
    assert "system.get_message_categories(True)" in builder
    assert "system.get_message_objects(category_text)" in builder
    assert 'projects.open(\n        OUTPUT, primary=True, update_flags=VersionUpdateFlags.NoUpdates)' in builder
    assert "V44_BUILD_AND_REOPEN_PASS" in builder
    assert "Get-Process" in launcher
    assert "no process was stopped" in launcher
    assert "do not retry blindly" in launcher


def test_v45_wires_correlated_pure_z_controller_route_but_keeps_dispatch_closed():
    codesys_dir = ROOT / "Codesys_File"
    visual_dir = codesys_dir / "visual_programming"
    controller = (codesys_dir / "FB_SCARA_Controller.st").read_text(encoding="utf-8")
    bridge = (visual_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    adapter = (visual_dir / "FB_RobotActionAdapter.st").read_text(encoding="utf-8")
    builder = (codesys_dir / "codesys_create_visual_runtime_v45.py").read_text(encoding="utf-8")
    launcher = (codesys_dir / "codesys_run_visual_runtime_v45_guarded.ps1").read_text(encoding="utf-8")

    assert "ELSIF AutoMoveZRequest THEN" in controller
    assert "SelectedMask := WORD#4;" in controller
    assert "TargetCounts[2] := AutoMoveZTargetCountLocal;" in controller
    assert "AutoMoveZTarget_mm * CountPerMmZ * SINT_TO_LREAL(Z_CountSign)" in controller
    assert "AutoMoveZTargetCountLocal < Z_Min_Count" in controller
    assert "AutoMoveZTargetCountLocal > Z_Max_Count" in controller
    assert "AutoMoveZExpectedSequence := Sequence;" in controller
    assert "AcceptedSequence = AutoMoveZExpectedSequence" in controller
    for terminal in ("WORD#1", "WORD#3", "WORD#4", "WORD#5"):
        assert f"VisualTerminalResult := {terminal};" in controller
    assert "SpeedLimitCountsPerSecond := UINT_TO_LREAL(MoveSpeedRequestRPM)" in controller
    assert "UINT_TO_LREAL(MoveAccelerationRequest)" in controller
    assert "MotionImage[2] := MoveAccelerationRequest;" in controller

    z_action = adapter.split(
        "ELSIF Opcode = WORD#2 THEN (* guarded absolute Z-only intent *)", 1)[1]
    z_action = z_action.split("ELSIF Opcode = WORD#3 THEN", 1)[0]
    assert "ControllerMoveZ := TRUE;" in z_action
    assert "ControllerMoveXYZ := TRUE" not in z_action

    assert "AcceptedActionId := ControllerAcceptedActionId" in bridge
    assert "TerminalActionId := ControllerTerminalActionId" in bridge
    assert "Dispatch := FALSE" in bridge
    assert "Enable := FALSE" in bridge
    assert "MachineBindingValid := FALSE" in bridge
    assert "TargetValidated := FALSE" in bridge
    assert "ZAxisReady := FALSE" in bridge
    assert "ActionAdapterReady := FALSE" in bridge
    assert "PrerequisitesOK := FALSE" in bridge
    assert "SfcCapabilityCommissioned : BOOL := FALSE;" in bridge
    assert "AutoAcquire := SfcCapabilityCommissioned AND SessionAdmissionMode AND SfcAcquireRequest" in bridge
    assert "Capabilities := WORD#0" in bridge
    assert "RequestIdValue <> SessionGuard.LatestNonHeartbeatRequestId" in bridge
    assert bridge.index("RequestIdValue := SHL(") < bridge.index("StopBusyRejected :=")
    assert "ImageValidator.ProgramRevision <> ProgramStore.StagingRevision" in bridge

    assert 'replace_source(find_one(project, "FB_SCARA_Controller"), CONTROLLER_SOURCE)' in builder
    assert 'replace_source(find_one(project, "FB_RobotActionAdapter"), ACTION_SOURCE)' in builder
    assert 'replace_source(find_one(project, "FB_RobotVisualRuntimeBridge"), BRIDGE_SOURCE)' in builder
    assert '"RequestIdValue <> SessionGuard.LatestNonHeartbeatRequestId"' in builder
    assert '"ImageValidator.ProgramRevision <> ProgramStore.StagingRevision"' in builder
    assert 'import_result_ok = getattr(type(imported), "ok", None)' in builder
    assert 'imported != import_result_ok' in builder
    assert 'str(imported).lower().find("ok")' not in builder
    assert 'request_id_read = text.find("RequestIdValue := SHL(")' in builder
    assert 'patch_plc_prg(project)' in builder
    assert 'VERSION_TAG + "_BUILD_AND_REOPEN_PASS"' in builder
    assert "Get-Process" in launcher
    assert "no process was stopped" in launcher
    assert "No PLC download was performed" in launcher


def test_v46_guarded_builder_uses_fresh_input_and_validates_lease_stop_split():
    codesys_dir = ROOT / "Codesys_File"
    builder_path = codesys_dir / "codesys_create_visual_runtime_v45.py"
    builder = builder_path.read_text(encoding="utf-8")
    launcher = (codesys_dir / "codesys_run_visual_runtime_v46_guarded.ps1").read_text(
        encoding="utf-8")
    bridge = (codesys_dir / "visual_programming" /
              "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    guard = (codesys_dir / "visual_programming" /
             "FB_RobotSessionGuard.st").read_text(encoding="utf-8")

    assert 'if sys.argv[1] not in ("45", "46", "47", "48", "49", "50", "51", "52")' in builder
    assert '"v" + str(SOURCE_VERSION) + "_postverify_device.native"' in builder
    assert 'SOURCE_VERSION = 50' in builder
    assert 'replace_source(find_one(project, "FB_RobotSessionGuard"), SESSION_GUARD_SOURCE)' in builder
    assert "validate_lease_stop_separation(native, native)" in builder
    assert "--scriptargs:''46'' --noUI" in launcher
    assert "v45_postverify_device.native" in launcher
    assert "v46_postverify_device.native" in launcher

    tree = ast.parse(builder)
    functions = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in {
            "normalize_native", "validate_lease_stop_separation",
        }
    }
    namespace = {}
    for name in ("normalize_native", "validate_lease_stop_separation"):
        module = ast.Module(body=[functions[name]], type_ignores=[])
        ast.fix_missing_locations(module)
        code = compile(module, str(builder_path), "exec")
        function_code = next(
            item for item in code.co_consts
            if isinstance(item, CodeType) and item.co_name == name
        )
        namespace[name] = FunctionType(function_code, namespace)
    namespace["validate_lease_stop_separation"](bridge, guard)
    with pytest.raises(Exception, match="must not latch physical STOP"):
        namespace["validate_lease_stop_separation"](
            bridge.replace(
                "GuardStopOnLeaseExpiry := StopMonitor.Active OR",
                "GuardStopOnLeaseExpiry := StopMonitor.Active OR ProgramStore.UploadState = WORD#1 OR",
            ),
            guard,
        )


def test_v45_builder_rejects_incomplete_manual_ownership_pipeline():
    builder_path = ROOT / "Codesys_File" / "codesys_create_visual_runtime_v45.py"
    tree = ast.parse(builder_path.read_text(encoding="utf-8"))
    assignments = {}
    functions = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {
                    "MANUAL_REQUEST_TERMS", "MANUAL_EDGE_GATES",
                }:
                    assignments[target.id] = ast.literal_eval(node.value)
        if isinstance(node, ast.FunctionDef) and node.name in {
            "normalize_native", "validate_manual_controller", "validate_manual_ownership",
        }:
            functions[node.name] = node
    namespace = dict(assignments)
    for name, function in functions.items():
        module = ast.Module(body=[function], type_ignores=[])
        ast.fix_missing_locations(module)
        code = compile(module, str(builder_path), "exec")
        function_code = next(
            item for item in code.co_consts
            if isinstance(item, CodeType) and item.co_name == name
        )
        namespace[name] = FunctionType(function_code, namespace)

    native_path = ROOT / "Codesys_File" / "visual_programming" / "v44_postverify_device.native"
    native = native_path.read_text(encoding="utf-8")
    controller_path = ROOT / "Codesys_File" / "FB_SCARA_Controller.st"
    controller = controller_path.read_text(encoding="utf-8")
    validate_manual_ownership = namespace["validate_manual_ownership"]
    validate_manual_controller = namespace["validate_manual_controller"]
    request_terms = namespace["MANUAL_REQUEST_TERMS"]
    assert len(request_terms) == 27

    # Current v44 native project and controller source satisfy the complete
    # lease pipeline which v45 relies on; deleting any producer must block the
    # next build/reopen instead of silently weakening the arbiter.
    validate_manual_ownership(native)
    validate_manual_controller(controller)
    validate_manual_controller(native)
    aggregate_start = native.index("ManualRequestPending := ManualRequestPending OR")
    aggregate_end = native.index(";", aggregate_start)
    for term in request_terms:
        aggregate = native[aggregate_start:aggregate_end]
        producer_clause = " OR\n    " + term
        assert producer_clause in aggregate
        mutated_aggregate = aggregate.replace(producer_clause, "", 1)
        mutated = (native[:aggregate_start] + mutated_aggregate
                   + native[aggregate_end:])
        with pytest.raises(Exception, match="missing producers"):
            validate_manual_ownership(mutated)

    aggregate = native[aggregate_start:aggregate_end]
    with_stop = (native[:aggregate_start] + aggregate + " OR fbScara.StopAll"
                 + native[aggregate_end:])
    with pytest.raises(Exception, match="priority STOP"):
        validate_manual_ownership(with_stop)

    bypass = native.replace(
        "VisualRuntimeBridge(",
        "Motion_Command[1] := WORD#0;\nVisualRuntimeBridge(",
        1,
    )
    with pytest.raises(Exception, match="bypass the gated controller"):
        validate_manual_ownership(bypass)

    ungated = controller.replace(
        namespace["MANUAL_EDGE_GATES"][0],
        namespace["MANUAL_EDGE_GATES"][0].replace(" AND ManualPermitted", "", 1),
        1,
    )
    with pytest.raises(Exception, match="Manual-permission edge gate missing"):
        validate_manual_controller(ungated)


def test_legacy_visu_and_gui_action_edges_are_gated_by_manual_lease():
    source_dir = ROOT / "Codesys_File" / "visual_programming"
    controller = (ROOT / "Codesys_File" / "FB_SCARA_Controller.st").read_text(encoding="utf-8")
    bridge = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    builder = (ROOT / "Codesys_File" / "codesys_create_visual_runtime_v41.py").read_text(encoding="utf-8")

    assert "ManualPermitted : BOOL := FALSE;" in controller
    edges = {
        "Enable": "EdgeEnable", "Disable": "EdgeDisable", "Reset": "EdgeReset",
        "Home": "EdgeHome", "HomeJ1": "EdgeHomeJ1", "HomeJ2": "EdgeHomeJ2",
        "HomeJ3": "EdgeHomeJ3", "HomeOffset": "EdgeHomeOffset",
        "SaveSettings": "EdgeSaveSettings", "J1Minus": "EdgeJ1Minus",
        "J1Plus": "EdgeJ1Plus", "J2Minus": "EdgeJ2Minus", "J2Plus": "EdgeJ2Plus",
        "J3Minus": "EdgeJ3Minus", "J3Plus": "EdgeJ3Plus", "MoveXY": "EdgeMoveXY",
        "MoveXYZ": "EdgeMoveXYZ", "Preview": "EdgePreview", "MoveSaved": "EdgeMoveSaved",
        "SavePoint": "EdgeSavePoint", "Release": "EdgeRelease", "Hold": "EdgeHold",
        "DO": "EdgeDO", "AO": "EdgeAO",
    }
    for name, edge in edges.items():
        assert f"ManualEdge{name} := {edge}.Q AND ManualPermitted;" in controller
    assert "IF GuiApplySettings THEN\n    IF ManualPermitted THEN" in controller
    assert "IF ManualEdgeMoveXYZ THEN\n                    PreviewJ3_Counts" in controller
    assert "IF (MoveXYZ AND ManualPermitted) OR ManualEdgeMoveXYZ" not in controller
    assert "IF EdgeStop.Q THEN" in controller

    assert "ManualAcquire := ManualRequestPending" in bridge
    assert "ManualPermitted := CommandArbiter.ManualPermitted;" in bridge
    assert "NOT ManualRequestPending AND NOT SessionAcquireRequest AND" in bridge
    assert "NOT LegacyBusy AND NOT FallbackStopHold AND NOT SfcStopHold AND" in bridge
    assert "SfcCapabilityCommissioned : BOOL := FALSE;" in bridge
    assert "AutoAcquire := SfcCapabilityCommissioned AND SessionAdmissionMode AND SfcAcquireRequest" in bridge
    assert 'replace_source(find_one(project, "FB_SCARA_Controller"), CONTROLLER_SOURCE)' in builder
    assert ("ManualRequestPending := (GuiOpcode >= WORD#1) AND "
            "(GuiOpcode <= WORD#17) AND (GuiOpcode <> WORD#6);" in builder)
    assert 'ManualPermitted := VisualRuntimeBridge.ManualPermitted' in builder
    assert 'implementation.index("VisualRuntimeBridge(\\n") < implementation.index(gated_fb_call)' in builder
    assert "all controller Manual command edges require arbiter permission" in builder
    assert "all(term in manual_aggregate for term in MANUAL_REQUEST_TERMS)" in builder
    assert 'all inventoried non-STOP legacy Manual producers request ownership' in builder
    assert 'native export has one legacy controller instance/call site' in builder
    assert 'native export has no direct legacy mailbox write bypass' in builder
    assert '"GUI parameter commits require Manual permission"' in builder


def test_v41_builder_places_manual_arbiter_before_legacy_controller_call():
    builder_path = ROOT / "Codesys_File" / "codesys_create_visual_runtime_v41.py"
    tree = ast.parse(builder_path.read_text(encoding="utf-8"))
    manual_terms_assignment = next(
        node for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "MANUAL_REQUEST_TERMS"
            for target in node.targets
        )
    )
    manual_request_terms = ast.literal_eval(manual_terms_assignment.value)
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "update_plc_wiring"
    )
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {
        "find_one": lambda project, _name: project.pou,
        "MANUAL_REQUEST_TERMS": manual_request_terms,
    }
    module_code = compile(isolated, str(builder_path), "exec")
    function_code = next(
        code for code in module_code.co_consts
        if isinstance(code, CodeType) and code.co_name == "update_plc_wiring"
    )
    update_plc_wiring = FunctionType(function_code, namespace)

    class SourceText:
        def __init__(self, text):
            self.text = text

        def replace(self, text):
            self.text = text

    implementation = """IF GuiFirstScan THEN
    GuiFirstScan := FALSE;
ELSIF GuiCommand[0] <> GuiLastSequence THEN
    GuiLastSequence := GuiCommand[0];
    GuiOpcode := GuiCommand[1];
    GuiAcceptedSequence := GuiCommand[0];
END_IF;

fbScara(
    StatusImage := Motion_Status,
    MotionImage := Motion_Command);

VisualRuntimeBridge(
    PersistenceCommissioned := FALSE,
    HoldingImage := VisualExtensionHolding,
    InputImage := VisualExtensionInput);
"""
    pou = SimpleNamespace(
        textual_declaration=SourceText("VAR\n    fbScara : FB_SCARA_Controller;\nEND_VAR"),
        textual_implementation=SourceText(implementation),
    )
    lines: list[str] = []
    update_plc_wiring(SimpleNamespace(pou=pou), lines)
    result = pou.textual_implementation.text
    bridge_at = result.index("VisualRuntimeBridge(\n")
    controller_at = result.index("fbScara(\n    ManualPermitted := VisualRuntimeBridge.ManualPermitted,")
    assert bridge_at < controller_at
    assert result.count("VisualRuntimeBridge(\n") == 1
    assert ("ManualRequestPending := (GuiOpcode >= WORD#1) AND "
            "(GuiOpcode <= WORD#17) AND (GuiOpcode <> WORD#6);" in result)
    assert "ManualRequestPending := ManualRequestPending OR" in result
    assert "fbScara.JogJ1Minus" in result and "fbScara.DO_Apply" in result
    assert "fbScara.ControlEnable" in result and "fbScara.ManualIOArmed" in result
    expected_manual_request_terms = {
        "fbScara.EnableDrives", "fbScara.DisableDrives", "fbScara.ResetFault",
        "fbScara.Home", "fbScara.HomeJ1", "fbScara.HomeJ2", "fbScara.HomeJ3",
        "fbScara.HomeOffset", "fbScara.JogJ1Minus", "fbScara.JogJ1Plus",
        "fbScara.JogJ2Minus", "fbScara.JogJ2Plus", "fbScara.JogJ3Minus",
        "fbScara.JogJ3Plus", "fbScara.MoveXY", "fbScara.MoveXYZ",
        "fbScara.SolvePreview", "fbScara.MoveSavedPoint", "fbScara.SavePoint",
        "fbScara.ReleaseRequest", "fbScara.HoldRequest", "fbScara.SaveSettings",
        "fbScara.GuiApplySettings", "fbScara.DO_Apply", "fbScara.AO_Apply",
        "fbScara.ControlEnable", "fbScara.ManualIOArmed",
    }
    assert set(manual_request_terms) == expected_manual_request_terms
    assert all(term in result for term in expected_manual_request_terms)
    request_aggregate = result.split(
        "ManualRequestPending := ManualRequestPending OR", 1
    )[1].split(";", 1)[0]
    assert "fbScara.StopAll" not in request_aggregate
    assert "LegacyBusy := fbScara.Busy OR fbScara.CommandPending" in result
    assert result.index("fbScara.StopAll := fbScara.StopAll OR VisualRuntimeBridge.LegacyStopPulse;") > bridge_at
    assert "Manual lease" in lines[0]

    legacy_input = implementation.replace(
        "fbScara(\n    StatusImage := Motion_Status,",
        "fbScara(\n    ManualPermitted := TRUE,\n    StatusImage := Motion_Status,",
        1,
    )
    legacy_pou = SimpleNamespace(
        textual_declaration=SourceText("VAR\n    fbScara : FB_SCARA_Controller;\nEND_VAR"),
        textual_implementation=SourceText(legacy_input),
    )
    update_plc_wiring(SimpleNamespace(pou=legacy_pou), [])
    assert "ManualPermitted := VisualRuntimeBridge.ManualPermitted" in legacy_pou.textual_implementation.text


def test_store_duplicate_chunk_is_idempotent_and_swaps_only_after_commit(example):
    compiled = _compile(example)
    chunks = make_upload_chunks(compiled.image)
    store = ProgramImageStore()
    store.begin(77, compiled.total_words, compiled.revision, compiled.image_crc32)
    assert store.accept_chunk(77, 0, chunks[0].words) == 1
    assert store.accept_chunk(77, 0, chunks[0].words) == 1
    with pytest.raises(ValueError, match="differs"):
        store.accept_chunk(77, 0, (*chunks[0].words[:-1], chunks[0].words[-1] ^ 1))
    with pytest.raises(ValueError, match="out of order"):
        store.accept_chunk(77, 2, chunks[2].words)
    for chunk in chunks[1:]:
        store.accept_chunk(77, chunk.index, chunk.words)
    assert store.commit() == compiled.image
    previous = store.active_image
    assert (store.active_bank_index, store.active_image_generation) == (1, 2)
    assert store.active_banks == [None, compiled.image]

    bad = bytearray(compiled.image)
    bad[-1] ^= 1
    store.begin(78, compiled.total_words, compiled.revision + 1, zlib.crc32(bad) & 0xFFFFFFFF)
    bad_words = bytes_to_words(bytes(bad))
    for index, offset in enumerate(range(0, len(bad_words), CHUNK_WORDS)):
        store.accept_chunk(78, index, bad_words[offset:offset + CHUNK_WORDS])
    with pytest.raises(ValueError, match="END|Unsupported|reserved"):
        store.commit()
    assert store.active_image == previous
    assert (store.active_bank_index, store.active_image_generation) == (1, 2)
    assert store.active_banks == [None, previous]
    assert store.upload_state == 3


def test_store_alternates_inactive_bank_and_refuses_unstable_generation(example):
    first = _compile(example, revision=1)
    second = _compile(example, revision=2)
    store = ProgramImageStore()

    for upload_id, compiled in ((11, first), (12, second)):
        chunks = make_upload_chunks(compiled.image)
        store.begin(upload_id, compiled.total_words, compiled.revision, compiled.image_crc32)
        for chunk in chunks:
            store.accept_chunk(upload_id, chunk.index, chunk.words)
        assert store.commit() == compiled.image

    assert store.active_bank_index == 0
    assert store.active_image_generation == 4
    assert store.active_banks == [second.image, first.image]
    assert store.active_image == store.active_banks[store.active_bank_index]
    active_before = (
        tuple(store.active_banks), store.active_bank_index,
        store.active_image_generation, store.active_image,
        store.active_revision, store.active_crc32,
    )

    third = _compile(example, revision=3)
    chunks = make_upload_chunks(third.image)
    store.begin(13, third.total_words, third.revision, third.image_crc32)
    for chunk in chunks:
        store.accept_chunk(13, chunk.index, chunk.words)
    store.active_image_generation += 1  # simulate an interrupted odd publication
    active_odd = (
        tuple(store.active_banks), store.active_bank_index,
        store.active_image_generation, store.active_image,
        store.active_revision, store.active_crc32,
    )
    with pytest.raises(ValueError, match="selector/generation is not stable"):
        store.commit()
    assert (
        tuple(store.active_banks), store.active_bank_index,
        store.active_image_generation, store.active_image,
        store.active_revision, store.active_crc32,
    ) == active_odd
    assert active_before[0] == tuple(store.active_banks)


def test_store_rejects_header_revision_mismatch_without_replacing_active(example):
    active = _compile(example, revision=7)
    candidate = _compile(example, revision=8)
    store = ProgramImageStore()

    active_chunks = make_upload_chunks(active.image)
    store.begin(77, active.total_words, active.revision, active.image_crc32)
    for chunk in active_chunks:
        store.accept_chunk(77, chunk.index, chunk.words)
    store.commit()
    active_before = (store.active_image, store.active_revision, store.active_crc32)

    candidate_chunks = make_upload_chunks(candidate.image)
    store.begin(78, candidate.total_words, candidate.revision + 1, candidate.image_crc32)
    for chunk in candidate_chunks:
        store.accept_chunk(78, chunk.index, chunk.words)
    with pytest.raises(ValueError, match="revision does not match image header"):
        store.commit()

    assert (store.active_image, store.active_revision, store.active_crc32) == active_before
    assert store.upload_state == 3


def test_store_rejects_short_middle_chunk_and_cancellation_keeps_active(example):
    compiled = _compile(example)
    store = ProgramImageStore()
    store.begin(1, compiled.total_words, compiled.revision, compiled.image_crc32)
    with pytest.raises(ValueError, match="incorrect word count"):
        store.accept_chunk(1, 0, (1, 2))
    store.cancel()
    assert store.upload_state == 0
    assert store.active_image is None


def test_v39_session_store_flow_matches_fail_closed_st_contract(example):
    previous = _compile(example, revision=7)
    candidate = _compile(example, revision=8)
    previous_chunks = make_upload_chunks(previous.image)
    candidate_chunks = make_upload_chunks(candidate.image)

    store = ProgramImageStore()
    store.begin(70, previous.total_words, previous.revision, previous.image_crc32)
    for chunk in previous_chunks:
        store.accept_chunk(70, chunk.index, chunk.words)
    store.commit()
    active_before = (store.active_image, store.active_revision, store.active_crc32)

    session = ProtocolSessionModel()
    session_id, boot_id = 0x11223344, 55

    hello = ControlRequest(Operation.HELLO, request_id=1, session_id=session_id, commit_token=1)
    decision = session.process(
        hello, now_ms=0, boot_id=boot_id, boot_identity_valid=True, execution_busy=False,
    )
    assert (decision.result, decision.reason, decision.session_active) == (1, 0, True)

    begin = ControlRequest(
        Operation.BEGIN_UPLOAD, request_id=2, session_id=session_id, boot_id=boot_id,
        upload_id=88, program_revision=candidate.revision,
        total_image_words=candidate.total_words, image_crc32=candidate.image_crc32,
        commit_token=2,
    )
    decision = session.process(
        begin, now_ms=10, boot_id=boot_id, boot_identity_valid=True, execution_busy=False,
    )
    assert decision.new_command and decision.result == 3
    store.begin(88, candidate.total_words, candidate.revision, candidate.image_crc32)
    assert session.complete(begin.request_id, 1)

    first_chunk = candidate_chunks[0]
    chunk_request = ControlRequest(
        Operation.UPLOAD_CHUNK, request_id=3, session_id=session_id, boot_id=boot_id,
        upload_id=88, program_revision=candidate.revision,
        total_image_words=candidate.total_words, image_crc32=candidate.image_crc32,
        chunk_index=first_chunk.index, chunk_words=first_chunk.words, commit_token=3,
    )
    decision = session.process(
        chunk_request, now_ms=20, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=True,
    )
    assert decision.new_command and decision.result == 3
    store.accept_chunk(88, first_chunk.index, first_chunk.words)
    assert session.complete(chunk_request.request_id, 1)

    heartbeat = ControlRequest(
        Operation.HEARTBEAT, request_id=4, session_id=session_id, boot_id=boot_id,
        commit_token=4,
    )
    decision = session.process(
        heartbeat, now_ms=25, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=True,
    )
    assert decision.result == 1 and session.last_heartbeat_token == 4

    retry = ControlRequest(
        Operation.UPLOAD_CHUNK, request_id=3, session_id=session_id, boot_id=boot_id,
        upload_id=88, program_revision=candidate.revision,
        total_image_words=candidate.total_words, image_crc32=candidate.image_crc32,
        chunk_index=first_chunk.index, chunk_words=first_chunk.words, commit_token=99,
    )
    received_before_retry = len(store._staging_words)
    decision = session.process(
        retry, now_ms=30, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=True,
    )
    assert decision.duplicate and not decision.new_command and decision.result == 1
    assert len(store._staging_words) == received_before_retry

    for chunk in candidate_chunks[1:]:
        request_id = 4 + chunk.index
        request = ControlRequest(
            Operation.UPLOAD_CHUNK, request_id=request_id,
            session_id=session_id, boot_id=boot_id, upload_id=88,
            program_revision=candidate.revision,
            total_image_words=candidate.total_words,
            image_crc32=candidate.image_crc32,
            chunk_index=chunk.index, chunk_words=chunk.words,
            commit_token=request_id,
        )
        decision = session.process(
            request, now_ms=40 + chunk.index, boot_id=boot_id,
            boot_identity_valid=True, execution_busy=True,
        )
        assert decision.new_command and decision.result == 3
        store.accept_chunk(88, chunk.index, chunk.words)
        assert session.complete(request.request_id, 1)

    commit_id = 4 + len(candidate_chunks)
    commit = ControlRequest(
        Operation.COMMIT_UPLOAD, request_id=commit_id,
        session_id=session_id, boot_id=boot_id, upload_id=88,
        program_revision=candidate.revision,
        total_image_words=candidate.total_words,
        image_crc32=candidate.image_crc32, commit_token=commit_id,
    )
    decision = session.process(
        commit, now_ms=100, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=True,
    )
    assert decision.new_command and decision.result == 3

    later_heartbeat = ControlRequest(
        Operation.HEARTBEAT, request_id=commit_id + 1,
        session_id=session_id, boot_id=boot_id, commit_token=77,
    )
    decision = session.process(
        later_heartbeat, now_ms=110, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=True,
    )
    assert decision.result == 1
    assert session.last_nonheartbeat_request_id == commit_id
    assert session.last_nonheartbeat_result == 3

    forbidden_followup = ControlRequest(
        Operation.CANCEL_UPLOAD, request_id=commit_id + 2,
        session_id=session_id, boot_id=boot_id, upload_id=88,
        commit_token=commit_id + 2,
    )
    decision = session.process(
        forbidden_followup, now_ms=120, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=True,
    )
    assert decision.result == 2 and decision.reason == 5
    assert session.last_request_id == commit_id + 1

    store.reject_commit(14)  # v39's valid-image binding/capability gate.
    assert session.complete(commit_id, 2, 14)
    assert store.upload_state == 3
    assert (store.active_image, store.active_revision, store.active_crc32) == active_before

    source_dir = ROOT / "Codesys_File" / "visual_programming"
    bridge_source = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    store_source = (source_dir / "FB_RobotProgramStore.st").read_text(encoding="utf-8")
    assert "StoreCommitPassed := FALSE" in bridge_source
    assert "PendingCompletionReason := WORD#14" in bridge_source
    assert "StoreCommitReason := WORD#14" in bridge_source
    assert "ImageValidationPassed := StoreCommitPassed" in bridge_source
    assert "ELSIF NOT ImageValidationPassed THEN" in store_source
    assert "UploadState := WORD#3" in store_source

    commit_retry = ControlRequest(
        Operation.COMMIT_UPLOAD, request_id=commit_id,
        session_id=session_id, boot_id=boot_id, upload_id=88,
        program_revision=candidate.revision,
        total_image_words=candidate.total_words,
        image_crc32=candidate.image_crc32, commit_token=0xFFFF,
    )
    decision = session.process(
        commit_retry, now_ms=130, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=True,
    )
    assert decision.duplicate and not decision.new_command
    assert decision.result == 2 and decision.reason == 14


def test_v39_session_expiry_cancels_staging_and_never_commits(example):
    session = ProtocolSessionModel()
    compiled = _compile(example, revision=3)
    chunks = make_upload_chunks(compiled.image)
    store = ProgramImageStore()
    hello = ControlRequest(Operation.HELLO, request_id=1, session_id=13, commit_token=1)
    assert session.process(
        hello, now_ms=0, boot_id=7, boot_identity_valid=True, execution_busy=False,
    ).session_active

    begin = ControlRequest(
        Operation.BEGIN_UPLOAD, request_id=2, session_id=13, boot_id=7,
        upload_id=51, program_revision=compiled.revision,
        total_image_words=compiled.total_words,
        image_crc32=compiled.image_crc32, commit_token=2,
    )
    decision = session.process(
        begin, now_ms=100, boot_id=7, boot_identity_valid=True, execution_busy=False,
    )
    assert decision.new_command and session.complete(2, 1)
    store.begin(51, compiled.total_words, compiled.revision, compiled.image_crc32)
    store.accept_chunk(51, chunks[0].index, chunks[0].words)

    heartbeat_after_expiry = ControlRequest(
        Operation.HEARTBEAT, request_id=3, session_id=13, boot_id=7, commit_token=3,
    )
    decision = session.process(
        heartbeat_after_expiry, now_ms=1100, boot_id=7,
        boot_identity_valid=True, execution_busy=True,
        stop_on_lease_expiry=False,
    )
    assert decision.lease_expired and not decision.stop_request
    assert not decision.session_active and decision.result == 2 and decision.reason == 4
    store.cancel()  # Bridge performs this cleanup internally on lease expiry.
    assert store.upload_state == 0 and store.active_image is None

    source_dir = ROOT / "Codesys_File" / "visual_programming"
    bridge = (source_dir / "FB_RobotVisualRuntimeBridge.st").read_text(encoding="utf-8")
    guard = (source_dir / "FB_RobotSessionGuard.st").read_text(encoding="utf-8")
    assert "IF ProgramStore.UploadState = WORD#1 THEN" in bridge
    assert "StoreCancelPulse := TRUE" in bridge
    assert "LatestNonHeartbeatReason := WORD#13" in guard
    assert "ExecutionBusy : BOOL; (* In-flight operation that blocks HELLO/RELEASE. *)" in guard
    assert "StopOnLeaseExpiry : BOOL; (* True only when lease loss requires physical/program STOP. *)" in guard
    assert "ELSIF IsRelease AND ExecutionBusy THEN" in guard
    assert "IF StopOnLeaseExpiry THEN\n            StopLatched := TRUE;" in guard
    assert "StopOnLeaseExpiry := GuardStopOnLeaseExpiry" in bridge
    stop_guard = bridge.split("GuardStopOnLeaseExpiry :=", 1)[1].split(";", 1)[0]
    assert "StopMonitor.Active" in stop_guard and "Sequencer.ProgramState" in stop_guard
    assert "ProgramStore.UploadState" not in stop_guard
    assert "CommitPending" not in stop_guard and "ImageValidator.Busy" not in stop_guard


def test_bad_i32_bounds_are_rejected():
    with pytest.raises(ValueError, match="DINT"):
        split_i32(0x80000000)


def _bound_live_document(example):
    document = copy.deepcopy(example)
    document["simulation_only"] = False
    document["machine_binding"] = {
        "machine_id": "test_scara",
        "calibration_fingerprint": "11223344",
        "tool_fingerprint": "55667788",
        "verified_at": "2026-10-08T00:00:00Z",
    }
    return document


def _status(**changes):
    status = ControlResult(
        capabilities=0x003F, max_instructions=256, instruction_words=24, max_chunk_words=120,
        boot_id=55, session_id=77, completed_request_id=0, result=1, reason=0,
        staging_upload_id=0, next_chunk_index=0, received_words=0,
        active_revision=0, active_crc32=0, calibration_fingerprint=0x11223344,
        tool_fingerprint=0x55667788, command_owner=0, lease_remaining_ms=1000,
        heartbeat_token=1, upload_state=0,
    )
    return replace(status, **changes)


def test_ack_driven_upload_emits_one_request_at_a_time_and_checks_fingerprints(example):
    document = _bound_live_document(example)
    uploader = ProgramUploader(
        session_id=77, boot_id=55, last_request_id=100, last_commit_token=20,
        capabilities=0x003F, max_instructions=256, instruction_words=24, max_chunk_words=120,
        calibration_fingerprint=0x11223344, tool_fingerprint=0x55667788,
    )
    request = uploader.start(document, upload_id=88)
    assert request.operation == Operation.BEGIN_UPLOAD
    assert request.request_id == 101
    assert uploader.accept_result(_status(completed_request_id=100)) is None  # stale

    result = compile_project(document)
    chunks = make_upload_chunks(result.image)
    request = uploader.accept_result(_status(
        completed_request_id=request.request_id, staging_upload_id=88, upload_state=1,
    ))
    assert request.operation == Operation.UPLOAD_CHUNK
    for chunk in chunks:
        assert request.chunk_index == chunk.index
        received = min((chunk.index + 1) * CHUNK_WORDS, result.total_words)
        request = uploader.accept_result(_status(
            completed_request_id=request.request_id,
            staging_upload_id=88,
            next_chunk_index=chunk.index + 1,
            received_words=received,
            upload_state=1,
        ))
    assert request.operation == Operation.COMMIT_UPLOAD
    assert uploader.accept_result(_status(
        completed_request_id=request.request_id,
        active_revision=result.revision,
        active_crc32=result.image_crc32,
        upload_state=2,
    )) is None
    assert uploader.state == UploadState.COMPLETE


def test_upload_gate_rejects_missing_caps_and_mismatched_machine_profile(example):
    document = _bound_live_document(example)
    no_caps = ProgramUploader(77, 55, 1, 1, 0, 256, 24, 120, 0x11223344, 0x55667788)
    with pytest.raises(ProgramValidationError, match="lacks required"):
        no_caps.start(document, 88)

    wrong_binding = ProgramUploader(77, 55, 1, 1, 0x003F, 256, 24, 120, 0, 0x55667788)
    with pytest.raises(ProgramValidationError, match="calibration fingerprint"):
        wrong_binding.start(document, 88)


def test_upload_stops_on_boot_or_session_change(example):
    uploader = ProgramUploader(77, 55, 2, 2, 0x003F, 256, 24, 120, 0x11223344, 0x55667788)
    request = uploader.start(_bound_live_document(example), 88)
    with pytest.raises(UploadRejected, match="boot/session"):
        uploader.accept_result(_status(boot_id=56, completed_request_id=request.request_id))

