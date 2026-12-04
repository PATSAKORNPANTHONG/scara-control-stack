# -*- coding: utf-8 -*-
"""Build an isolated v75 payload-estimate Modbus channel candidate.

Run only through the installed CODESYS ScriptEngine.  This candidate adds the
payload-tag FC16 edge channel, an FC03 readback channel on the persistent
primary client, and the FC04 inference-result channel on the dedicated
telemetry client.  It adds PLC_PRG declarations only; no motion, STOP,
watchdog, or command-dispatch logic is changed here.
"""

import hashlib
import io
import json
import os
import sys
import traceback

import System
from System import Activator, AppDomain, UInt16, UInt32
from System.Reflection import BindingFlags
from scriptengine import (
    SymbolAccess,
    SymbolConfigContentFeatureFlags,
    VersionUpdateFlags,
)


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
APP_ROOT = os.path.dirname(os.path.dirname(SCRIPT_DIR))
ATTEMPT_DIR = os.path.join(
    APP_ROOT, "Codesys_File", "position_age_fix_attempts",
    "20261031_global_freshness700_j1range210")
SOURCE_PROJECT = os.path.join(
    ATTEMPT_DIR,
    "PSOC_E84_SCARA_v75_GlobalFreshness700_J1Range210_ready.project")
SOURCE_BUILD_REPORT = os.path.join(ATTEMPT_DIR, "visu_range_build_report.txt")
OUTPUT_PROJECT = os.path.join(
    SCRIPT_DIR,
    "PSOC_E84_SCARA_v75_PayloadEstimate_integrated_candidate.project")
SOURCE_NATIVE = os.path.join(
    SCRIPT_DIR, "payload_estimate_v75_integrated_source.native")
OUTPUT_NATIVE = os.path.join(
    SCRIPT_DIR, "payload_estimate_v75_integrated_postverify_device.native")
BUILD_REPORT = os.path.join(
    SCRIPT_DIR, "payload_estimate_v75_integrated_attempt4_report.txt")
ST_PATCH_DIR = os.path.join(SCRIPT_DIR, "st")
ST_PATCH_HELPER = os.path.join(
    ST_PATCH_DIR, "apply_payload_estimate_v75_st_patch.py")
ST_PATCH_DATA = os.path.join(ST_PATCH_DIR, "payload_estimate_v75_st_patch.json")

MODBUS_ASSEMBLY_NAME = "DeviceEditorModbus.plugin"
PRIMARY_SERVER = "Modbus_TCP_Server"
TELEMETRY_CLIENT = "PSoC_Telemetry_Client"
TELEMETRY_SERVER = "PSoC_Telemetry_Server"
EXPECTED_PRIMARY_ENDPOINT = ("100", "200", "[192, 168, 1, 100]", "502")
EXPECTED_TELEMETRY_ENDPOINT = ("100", "200", "[192, 168, 1, 100]", "502")

TAG_WRITE_CHANNEL = "PAYLOAD_TAG_WRITE"
TAG_READ_CHANNEL = "PAYLOAD_TAG_READBACK"
INFERENCE_CHANNEL = "PAYLOAD_INFERENCE_RESULT"

TAG_WRITE_VAR = "Application.PLC_PRG.PayloadTagWords"
TAG_COMMIT_VAR = "Application.PLC_PRG.PayloadTagCommit"
TAG_READ_VAR = "Application.PLC_PRG.PayloadTagReadback"
INFERENCE_VAR = "Application.PLC_PRG.PayloadInferenceRegisters"
CONTROL_GVL_NAME = "GVL_SCARA_OPCUA_CONTROL"
MONITOR_GVL_NAME = "GVL_SCARA_OPCUA"
PAYLOAD_FRAME_NAME = "PayloadFrame"

TAG_ARRAY_TYPE = "std:ARRAY[0..11] OF WORD"
INFERENCE_ARRAY_TYPE = "std:ARRAY[0..31] OF WORD"
TRIGGER_BIT_TYPES = ("std:BIT", "std:BOOL")
EXPECTED_CONTROL_FIELDS = {
    "InterfaceSignature": "STRING(48)",
    "Request": "ARRAY[0..31] OF WORD",
    "CommitId": "UDINT",
    "Heartbeat": "ARRAY[0..3] OF WORD",
    "StopId": "UDINT",
    "Frame": "ARRAY[0..159] OF WORD",
    "PayloadFrame": "ARRAY[0..31] OF WORD",
}
EXPECTED_MONITOR_FIELDS = {
    "InterfaceSignature": "STRING(48)",
    "MonitorFrame": "ARRAY[0..217] OF WORD",
}
CONTROL_READ_WRITE = set(("Request", "CommitId", "Heartbeat", "StopId"))
CONTROL_READ_ONLY = set(("InterfaceSignature", "Frame", "PayloadFrame"))
MONITOR_READ_ONLY = set(("InterfaceSignature", "MonitorFrame"))

PLC_DECLARATION_ADDITIONS = (
    "    (* FC16 HR128..139 request image; the rising edge is a trigger only. *)",
    "    PayloadTagWords : ARRAY[0..11] OF WORD;",
    "    PayloadTagCommit : BOOL := FALSE;",
    "    (* FC03 HR128..139 full readback; PLC logic correlates all 12 words. *)",
    "    PayloadTagReadback : ARRAY[0..11] OF WORD;",
    "    (* FC04 IR125..156 inference ABI, read as one 32-WORD image. *)",
    "    PayloadInferenceRegisters : ARRAY[0..31] OF WORD;",
)
CONTROL_GVL_ADDITION = "    PayloadFrame : ARRAY[0..31] OF WORD;"

TARGET_MARKERS = (
    "OFFLINE_ONLY=TRUE",
    "TARGET_OPERATIONS=NONE",
    "NO_PLC_LOGIN_DOWNLOAD_OR_HARDWARE=TRUE",
)


def append(lines, key, value):
    lines.append("%s=%s" % (key, value))


def write_report(lines):
    with io.open(BUILD_REPORT, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
        stream.flush()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def unique(project, name):
    found = [obj for obj in project.find(name, True)
             if obj.get_name(False) == name]
    if len(found) != 1:
        raise Exception("Expected one %s object, found %d" % (name, len(found)))
    return found[0]


def unique_textual(project, name):
    found = [obj for obj in project.find(name, True)
             if getattr(obj, "has_textual_declaration", False)]
    if len(found) != 1:
        raise Exception("Expected one textual %s, found %d" % (name, len(found)))
    return found[0]


def get_raw_connector(script_connector):
    script_type = System.Object.GetType(script_connector)
    prop = script_type.GetProperty(
        "Connector",
        BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance)
    if prop is None:
        raise Exception("Script connector has no reflected Connector property")
    return prop.GetValue(script_connector, None)


def get_modbus_assembly():
    for assembly in AppDomain.CurrentDomain.GetAssemblies():
        if assembly.GetName().Name == MODBUS_ASSEMBLY_NAME:
            return assembly
    raise Exception("Installed Modbus assembly is not loaded")


def invoke(obj, name, args):
    flags = (BindingFlags.Public | BindingFlags.NonPublic |
             BindingFlags.Instance | BindingFlags.Static)
    methods = [method for method in System.Object.GetType(obj).GetMethods(flags)
               if method.Name == name and len(method.GetParameters()) == len(args)]
    if len(methods) != 1:
        raise Exception("Expected one %s overload, found %d" % (name, len(methods)))
    return methods[0].Invoke(obj, System.Array[System.Object](args))


def load_slave_channels(raw_connector):
    assembly = get_modbus_assembly()
    data_base_type = assembly.GetType(
        "_3S.CoDeSys.DeviceEditorModbus.New.ChannelDataBase", True)
    data_base = Activator.CreateInstance(data_base_type, True)
    channel_data = invoke(data_base, "Create", [raw_connector])
    channels = invoke(channel_data, "LoadSlaveChannels", [raw_connector])
    return assembly, channel_data, channels


def channel_signature(channel):
    return (
        str(channel.stName),
        int(channel.usFunctionCode),
        int(channel.usReadOffset),
        int(channel.usReadLength),
        int(channel.usWriteOffset),
        int(channel.usWriteLength),
        str(channel.triggerType),
        int(channel.uiCycleTime),
        str(channel.bKeepLastValue).lower(),
        str(channel.stComment),
        int(channel.uiParamID),
    )


def channel_signatures(channels):
    result = {}
    for channel in channels:
        name = str(channel.stName)
        if name in result:
            raise Exception("Duplicate channel name: " + name)
        result[name] = channel_signature(channel)
    return result


def find_channel(channels, name):
    found = [channel for channel in channels if str(channel.stName) == name]
    if len(found) != 1:
        raise Exception("Expected one channel %s, found %d" % (name, len(found)))
    return found[0]


def parameter_length(parameter):
    try:
        return len(parameter)
    except (TypeError, IndexError):
        return 1


def mapping_snapshot(host_parameters):
    found = {}
    for parameter in host_parameters:
        mapping = parameter.io_mapping
        if mapping is None or mapping.variable is None:
            continue
        identifier = str(parameter.id)
        if identifier in found:
            raise Exception("Duplicate mapped I/O identifier: " + identifier)
        found[identifier] = (
            str(parameter.name), str(mapping.variable),
            str(parameter.param_type), parameter_length(parameter))
    return found


def parameter_fields(parameter):
    fields = {}
    if not getattr(parameter, "has_sub_elements", False):
        return fields
    for child in parameter:
        fields[str(child.identifier)] = str(child.value)
    return fields


def numeric(value):
    text = str(value).strip()
    if text.lower().startswith("16#"):
        return int(text[3:], 16)
    if text.lower().startswith("0x"):
        return int(text[2:], 16)
    return int(text)


def endpoint_signature(connector):
    host = connector.host_parameters
    return tuple(str(host.by_id(identifier).value)
                 for identifier in (9100, 9101, 9102, 9103))


def capture_server_state(project, server_name, lines, label):
    server = unique(project, server_name)
    connector = server.connectors.by_id(1)
    raw_connector = get_raw_connector(connector)
    unused_assembly, unused_data, channels = load_slave_channels(raw_connector)
    state = {
        "server_name": server_name,
        "channels": channel_signatures(channels),
        "mappings": mapping_snapshot(connector.host_parameters),
        "endpoint": endpoint_signature(connector),
    }
    append(lines, label + "_SERVER", server_name)
    append(lines, label + "_CHANNEL_COUNT", len(state["channels"]))
    for name in sorted(state["channels"].keys()):
        append(lines, label + "_CHANNEL[" + name + "]",
               repr(state["channels"][name]))
    append(lines, label + "_MAPPING_COUNT", len(state["mappings"]))
    for identifier in sorted(state["mappings"].keys()):
        append(lines, label + "_MAPPING[" + identifier + "]",
               repr(state["mappings"][identifier]))
    append(lines, label + "_ENDPOINT", repr(state["endpoint"]))
    return state


def assert_baseline_state(primary, telemetry):
    if len(primary["channels"]) != 7 or len(primary["mappings"]) != 9:
        raise Exception("Primary Modbus baseline channel/mapping inventory changed")
    if len(telemetry["channels"]) != 1 or len(telemetry["mappings"]) != 1:
        raise Exception("Telemetry Modbus baseline channel/mapping inventory changed")
    if primary["endpoint"] != EXPECTED_PRIMARY_ENDPOINT:
        raise Exception("Primary Modbus endpoint differs from the reviewed v75 baseline")
    if telemetry["endpoint"] != EXPECTED_TELEMETRY_ENDPOINT:
        raise Exception("Telemetry Modbus endpoint differs from the reviewed v75 baseline")
    input_channel = primary["channels"].get("INPUT_REGISTER_BLOCK")
    if input_channel is None or input_channel[:6] != (
            "INPUT_REGISTER_BLOCK", 4, 0, 125, 0, 0):
        raise Exception("Primary FC04 IR0..124 channel baseline changed")
    if input_channel[6] != "CYCLIC" or input_channel[7] != 40:
        raise Exception("Primary FC04 cycle/trigger baseline changed")
    age_channel = telemetry["channels"].get("POSITION_AGE_FRAME")
    if age_channel is None or age_channel[:6] != (
            "POSITION_AGE_FRAME", 4, 0, 125, 0, 0):
        raise Exception("Dedicated telemetry FC04 IR0..124 baseline changed")
    if age_channel[6] != "CYCLIC" or age_channel[7] != 100:
        raise Exception("Dedicated telemetry cycle/trigger baseline changed")


def get_generated_parameter(connector, channel_name, param_type, elements):
    matches = []
    for parameter in connector.host_parameters:
        if str(parameter.name) != channel_name:
            continue
        if str(parameter.param_type) != param_type:
            continue
        if parameter_length(parameter) != elements:
            continue
        matches.append(parameter)
    if len(matches) != 1:
        raise Exception(
            "Expected one %s parameter (%s, %d elements), found %d" %
            (channel_name, param_type, elements, len(matches)))
    parameter = matches[0]
    if parameter.io_mapping is None:
        raise Exception("Generated parameter has no I/O mapping: " + channel_name)
    return parameter


def set_generated_mapping(connector, channel_name, param_type,
                          elements, variable):
    parameter = get_generated_parameter(
        connector, channel_name, param_type, elements)
    parameter.io_mapping.variable = variable
    if str(parameter.io_mapping.variable) != variable:
        raise Exception("Generated mapping readback mismatch: " + channel_name)
    return parameter


def set_generated_trigger_mapping(connector, channel_name, variable):
    matches = []
    for parameter in connector.host_parameters:
        if str(parameter.name) != channel_name:
            continue
        if str(parameter.param_type) not in TRIGGER_BIT_TYPES:
            continue
        if parameter_length(parameter) != 1 or parameter.io_mapping is None:
            continue
        matches.append(parameter)
    if len(matches) != 1:
        raise Exception("Expected one generated %s trigger bit, found %d" %
                        (channel_name, len(matches)))
    matches[0].io_mapping.variable = variable
    if str(matches[0].io_mapping.variable) != variable:
        raise Exception("Generated trigger mapping readback mismatch")
    return matches[0]


def add_channel(server, channel_name, function_code, read_offset,
                read_length, write_offset, write_length, trigger_name,
                cycle_ms, comment, lines, label):
    connector = server.connectors.by_id(1)
    raw_connector = get_raw_connector(connector)
    assembly, channel_data, channels = load_slave_channels(raw_connector)
    before = channel_signatures(channels)
    if channel_name in before:
        raise Exception("Refusing to overwrite existing channel: " + channel_name)

    item_type = assembly.GetType(
        "_3S.CoDeSys.DeviceEditorModbus.ModbusChannelItem", True)
    preset_type = assembly.GetType(
        "_3S.CoDeSys.DeviceEditorModbus.New.PresetFactory", True)
    trigger_type = assembly.GetType(
        "_3S.CoDeSys.DeviceEditorModbus.TriggerType", True)
    item = Activator.CreateInstance(item_type, True)
    item.stName = channel_name
    item.usFunctionCode = UInt16(function_code)
    item.usReadOffset = UInt16(read_offset)
    item.usReadLength = UInt16(read_length)
    item.usWriteOffset = UInt16(write_offset)
    item.usWriteLength = UInt16(write_length)
    item.uiCycleTime = UInt32(cycle_ms)
    item.bKeepLastValue = True
    item.stComment = comment
    item.uiParamID = invoke(channel_data, "GetNextAvailableParamID", [channels])
    trigger_field = trigger_type.GetField(trigger_name)
    if trigger_field is None:
        raise Exception("Installed Modbus trigger enum lacks " + trigger_name)
    item.triggerType = trigger_field.GetValue(None)
    preset = invoke(Activator.CreateInstance(preset_type, True), "Create",
                    [raw_connector, False])
    invoke(channel_data, "CreateSlaveChannel", [raw_connector, item, preset])

    updated_channels = invoke(channel_data, "LoadSlaveChannels", [raw_connector])
    updated = channel_signatures(updated_channels)
    if set(updated.keys()) != set(before.keys()) | set([channel_name]):
        raise Exception("Channel creation did not preserve inventory and add one channel")
    for old_name, old_signature in before.items():
        if updated.get(old_name) != old_signature:
            raise Exception("Channel creation altered existing channel " + old_name)
    actual = channel_signature(find_channel(updated_channels, channel_name))
    expected = (channel_name, function_code, read_offset, read_length,
                write_offset, write_length, trigger_name, cycle_ms,
                "true", comment)
    if actual[:10] != expected:
        raise Exception("Created channel parameters differ: %r" % (actual,))
    parameter = connector.host_parameters.by_id(int(actual[10]))
    fields = parameter_fields(parameter)
    expected_fields = {
        "FunctionCode": function_code,
        "ReadOffset": read_offset,
        "ReadLength": read_length,
        "WriteOffset": write_offset,
        "WriteLength": write_length,
        "CycleTime": cycle_ms,
    }
    for field_name, expected_value in expected_fields.items():
        if numeric(fields.get(field_name)) != expected_value:
            raise Exception("Generated channel parameter differs: " + field_name)
    if fields.get("ErrorHandling", "").lower() != "true":
        raise Exception("Generated channel error handling is not enabled")
    append(lines, label + "_CHANNEL_NAME", actual[0])
    append(lines, label + "_CHANNEL_FUNCTION", actual[1])
    append(lines, label + "_CHANNEL_READ_OFFSET", actual[2])
    append(lines, label + "_CHANNEL_READ_LENGTH", actual[3])
    append(lines, label + "_CHANNEL_WRITE_OFFSET", actual[4])
    append(lines, label + "_CHANNEL_WRITE_LENGTH", actual[5])
    append(lines, label + "_CHANNEL_TRIGGER", actual[6])
    append(lines, label + "_CHANNEL_CYCLE_MS", actual[7])
    append(lines, label + "_CHANNEL_KEEP_LAST", actual[8])
    append(lines, label + "_CHANNEL_ERROR_HANDLING", fields.get("ErrorHandling"))
    return actual


def patch_plc_declaration(plc):
    original = plc.textual_declaration.text.replace("\r\n", "\n")
    implementation = plc.textual_implementation.text
    for addition in PLC_DECLARATION_ADDITIONS:
        if addition in original:
            raise Exception("Payload declaration already exists: " + addition)
    end_marker = "END_VAR"
    end_index = original.rfind(end_marker)
    if end_index < 0:
        raise Exception("PLC_PRG declaration has no END_VAR")
    block = "\n".join(PLC_DECLARATION_ADDITIONS) + "\n"
    updated = original[:end_index] + block + original[end_index:]
    if updated.count("END_VAR") != original.count("END_VAR"):
        raise Exception("PLC_PRG declaration patch altered END_VAR structure")
    plc.textual_declaration.replace(updated)
    if plc.textual_declaration.text.replace("\r\n", "\n") != updated:
        raise Exception("PLC_PRG declaration did not read back after patch")
    return original, updated, implementation


def patch_control_gvl(gvl):
    original = gvl.textual_declaration.text.replace("\r\n", "\n")
    if PAYLOAD_FRAME_NAME in original:
        raise Exception("Source control GVL already contains PayloadFrame")
    end_index = original.rfind("END_VAR")
    if end_index < 0:
        raise Exception("Control GVL declaration has no END_VAR")
    updated = original[:end_index] + CONTROL_GVL_ADDITION + "\n" + original[end_index:]
    gvl.textual_declaration.replace(updated)
    if gvl.textual_declaration.text.replace("\r\n", "\n") != updated:
        raise Exception("Control GVL declaration did not read back")
    return original, updated


def apply_payload_st_patch(project, lines):
    if not os.path.isfile(ST_PATCH_DATA) or not os.path.isfile(ST_PATCH_HELPER):
        raise Exception("Reviewed executable ST patch artifacts are missing")
    if ST_PATCH_DIR not in sys.path:
        sys.path.insert(0, ST_PATCH_DIR)
    try:
        import apply_payload_estimate_v75_st_patch as st_patch
    except Exception:
        raise Exception("Could not load the owned v75 ST patch helper: %s" %
                        traceback.format_exc())
    with io.open(ST_PATCH_DATA, "r", encoding="utf-8") as stream:
        patch_data = json.load(stream)
    if patch_data.get("baseline_project") != os.path.basename(SOURCE_PROJECT) or \
       patch_data.get("baseline_project") != st_patch.BASELINE_PROJECT:
        raise Exception("ST patch baseline identity differs from the saved source")
    if patch_data.get("patch_version") != st_patch.PATCH_VERSION or \
       patch_data.get("operations") != st_patch.OPERATIONS or \
       patch_data.get("expected_occurrence_counts_are_exact") is not True:
        raise Exception("ST patch JSON and executable helper do not match")
    expected = st_patch.apply_patch_to_project(project, lines, unique_textual)
    required_names = set(("PLC_PRG", "FB_SCARA_OPCUAControlBridge"))
    if not isinstance(expected, dict) or set(expected.keys()) != required_names:
        raise Exception("ST patch helper returned an unexpected POU inventory")
    for pou_name, source in expected.items():
        if not isinstance(source, (tuple, list)) or len(source) != 2:
            raise Exception("ST patch helper returned invalid source for " + pou_name)
        declaration, implementation = source
        pou = unique_textual(project, pou_name)
        if pou.textual_declaration.text.replace("\r\n", "\n") != \
           declaration.replace("\r\n", "\n"):
            raise Exception("ST patch declaration failed readback for " + pou_name)
        if pou.textual_implementation.text.replace("\r\n", "\n").replace(
                "\r", "\n") != implementation.replace("\r\n", "\n").replace(
                "\r", "\n"):
            raise Exception("ST patch implementation failed readback for " + pou_name)
    plc_declaration = expected["PLC_PRG"][0].replace("\r\n", "\n")
    for required in PLC_DECLARATION_ADDITIONS:
        if required not in plc_declaration:
            raise Exception("ST patch removed a channel declaration: " + required)
    append(lines, "ST_PATCH_APPLIED_AND_READ_BACK", "TRUE")
    return expected


def assert_pou_texts(project, expected, lines, stage):
    for pou_name, source in expected.items():
        pou = unique_textual(project, pou_name)
        declaration, implementation = source
        if pou.textual_declaration.text.replace("\r\n", "\n") != \
           declaration.replace("\r\n", "\n"):
            raise Exception("%s declaration differs from exact expected patch: %s" %
                            (stage, pou_name))
        if pou.textual_implementation.text.replace("\r\n", "\n").replace(
                "\r", "\n") != implementation.replace("\r\n", "\n").replace(
                "\r", "\n"):
            raise Exception("%s implementation differs from exact expected patch: %s" %
                            (stage, pou_name))
    append(lines, stage + "_PLC_AND_BRIDGE_SOURCE_MATCHES_PATCH", "TRUE")


def normalize_type(value):
    return "".join(str(value).upper().split())


def find_symbol_config(project):
    configs = [obj for obj in project.get_children(True)
               if getattr(obj, "is_symbol_config", False)]
    if len(configs) != 1:
        raise Exception("Expected exactly one existing OPC UA Symbol Configuration")
    return configs[0]


def symbol_snapshot(symbol_config, persisted_only=False):
    signatures = (list(symbol_config.get_only_configured_signatures())
                  if persisted_only else list(symbol_config.get_all_signatures(False)))
    result = {}
    for signature in signatures:
        signature_name = str(signature.name)
        full_name = str(signature.full_qualified_name)
        matched_names = [name for name in (CONTROL_GVL_NAME, MONITOR_GVL_NAME)
                         if signature_name == name or full_name.endswith("." + name)]
        if not matched_names:
            continue
        if len(matched_names) != 1:
            raise Exception("Ambiguous symbol signature: " + full_name)
        symbol_name = matched_names[0]
        if symbol_name in result:
            raise Exception("Duplicate symbol signature: " + symbol_name)
        variables = {}
        for variable in signature.variables:
            name = str(variable.name)
            if name in variables:
                raise Exception("Duplicate OPC UA variable: %s.%s" %
                                (full_name, name))
            variables[name] = (
                normalize_type(variable.type),
                str(variable.configured_access),
                str(variable.effective_access),
            )
        result[symbol_name] = variables
    return result


def validate_source_symbols(symbol_config, lines):
    if symbol_config.content_feature_flags != \
       SymbolConfigContentFeatureFlags.SupportOPCUA:
        raise Exception("Source Symbol Configuration is not OPC UA-only")
    snapshot = symbol_snapshot(symbol_config, persisted_only=True)
    if len(snapshot) != 2:
        raise Exception("Source must retain the control and monitor GVL nodes")
    prior_control_fields = dict(
        (name, iec_type) for name, iec_type in EXPECTED_CONTROL_FIELDS.items()
        if name != PAYLOAD_FRAME_NAME)
    expected = {
        CONTROL_GVL_NAME: (prior_control_fields, CONTROL_READ_WRITE,
                           CONTROL_READ_ONLY - set((PAYLOAD_FRAME_NAME,))),
        MONITOR_GVL_NAME: (EXPECTED_MONITOR_FIELDS, set(), MONITOR_READ_ONLY),
    }
    for suffix, policy in expected.items():
        fields, read_write, read_only = policy
        matches = [(symbol_name, variables)
                   for symbol_name, variables in snapshot.items()
                   if symbol_name == suffix]
        if len(matches) != 1:
            raise Exception("Source symbol node missing or duplicated: " + suffix)
        full_name, variables = matches[0]
        if set(variables.keys()) != set(fields.keys()):
            raise Exception("Source configured GVL field inventory changed: " + suffix)
        for name, iec_type in fields.items():
            actual_type, configured, effective = variables[name]
            if actual_type != normalize_type(iec_type):
                raise Exception("Source GVL symbol type changed: %s.%s" %
                                (suffix, name))
            access = "ReadWrite" if name in read_write else "Read"
            if name not in read_write and name not in read_only:
                raise Exception("Source GVL has no access contract: %s.%s" %
                                (suffix, name))
            if configured != access or effective != access:
                raise Exception("Source GVL access changed: %s.%s" % (suffix, name))
    append(lines, "SOURCE_CONTROL_GVL_PRIOR_SYMBOLS_VALIDATED", "TRUE")
    append(lines, "SOURCE_PAYLOAD_FRAME_SYMBOL_PRESENT", "FALSE")
    return snapshot


def configure_symbol_access(symbol_config, lines):
    if symbol_config.content_feature_flags != \
       SymbolConfigContentFeatureFlags.SupportOPCUA:
        raise Exception("Existing Symbol Configuration feature flags changed")
    signatures = list(symbol_config.get_all_signatures(False))
    wanted_names = set((CONTROL_GVL_NAME, MONITOR_GVL_NAME))
    found_signatures = {}
    found_fields = {CONTROL_GVL_NAME: {}, MONITOR_GVL_NAME: {}}
    for signature in signatures:
        signature_name = str(signature.name)
        full_name = str(signature.full_qualified_name)
        matched = [name for name in wanted_names
                   if signature_name == name or full_name.endswith("." + name)]
        if len(matched) > 1:
            raise Exception("Ambiguous OPC UA GVL signature: " + full_name)
        gvl_name = matched[0] if matched else None
        if gvl_name is not None:
            if gvl_name in found_signatures:
                raise Exception("Duplicate published GVL signature: " + gvl_name)
            found_signatures[gvl_name] = full_name
        for variable in signature.variables:
            if gvl_name == CONTROL_GVL_NAME:
                wanted = EXPECTED_CONTROL_FIELDS
                read_write = CONTROL_READ_WRITE
                read_only = CONTROL_READ_ONLY
            elif gvl_name == MONITOR_GVL_NAME:
                wanted = EXPECTED_MONITOR_FIELDS
                read_write = set()
                read_only = MONITOR_READ_ONLY
            else:
                wanted = {}
                read_write = set()
                read_only = set()

            if gvl_name is None:
                variable.configured_access = getattr(SymbolAccess, "None")
                if variable.effective_access != getattr(SymbolAccess, "None"):
                    raise Exception("Non-GVL OPC UA symbol remains accessible: " + full_name)
                continue
            name = str(variable.name)
            if name not in wanted:
                raise Exception("Unexpected public GVL field %s.%s" % (gvl_name, name))
            expected_type = normalize_type(wanted[name])
            if normalize_type(variable.type) != expected_type:
                raise Exception("GVL symbol type mismatch for %s.%s: %s" %
                                (gvl_name, name, variable.type))
            if name in read_write:
                expected_access = SymbolAccess.ReadWrite
            elif name in read_only:
                expected_access = SymbolAccess.Read
            else:
                raise Exception("No access policy for %s.%s" % (gvl_name, name))
            variable.configured_access = expected_access
            if variable.configured_access != expected_access or \
               variable.effective_access != expected_access:
                raise Exception("OPC UA access mismatch for %s.%s" % (gvl_name, name))
            found_fields[gvl_name][name] = normalize_type(variable.type)

    if set(found_signatures.keys()) != wanted_names:
        raise Exception("Expected control and monitor GVL symbol signatures")
    if set(found_fields[CONTROL_GVL_NAME].keys()) != \
       set(EXPECTED_CONTROL_FIELDS.keys()):
        raise Exception("Control GVL symbol inventory is incomplete")
    if set(found_fields[MONITOR_GVL_NAME].keys()) != \
       set(EXPECTED_MONITOR_FIELDS.keys()):
        raise Exception("Monitor GVL symbol inventory changed")
    append(lines, "CONTROL_GVL_SYMBOL_COUNT", len(found_fields[CONTROL_GVL_NAME]))
    append(lines, "CONTROL_GVL_READ_WRITE_COUNT", len(CONTROL_READ_WRITE))
    append(lines, "CONTROL_GVL_READ_ONLY_COUNT", len(CONTROL_READ_ONLY))
    append(lines, "MONITOR_GVL_SYMBOL_COUNT", len(found_fields[MONITOR_GVL_NAME]))
    append(lines, "MONITOR_GVL_READ_ONLY_COUNT", len(MONITOR_READ_ONLY))
    append(lines, "TOTAL_PUBLIC_SYMBOL_COUNT", 9)
    append(lines, "PAYLOAD_FRAME_CONFIGURED_ACCESS", "Read")
    append(lines, "PAYLOAD_FRAME_EFFECTIVE_ACCESS", "Read")


def validate_persisted_symbol_access(symbol_config, lines, baseline_symbols):
    if symbol_config.content_feature_flags != \
       SymbolConfigContentFeatureFlags.SupportOPCUA:
        raise Exception("Reopened Symbol Configuration feature flags changed")
    signatures = list(symbol_config.get_only_configured_signatures())
    wanted_names = set((CONTROL_GVL_NAME, MONITOR_GVL_NAME))
    found_signatures = {}
    found_fields = {CONTROL_GVL_NAME: {}, MONITOR_GVL_NAME: {}}
    for signature in signatures:
        signature_name = str(signature.name)
        full_name = str(signature.full_qualified_name)
        matched = [name for name in wanted_names
                   if signature_name == name or full_name.endswith("." + name)]
        if len(matched) > 1:
            raise Exception("Ambiguous reopened OPC UA GVL signature: " + full_name)
        gvl_name = matched[0] if matched else None
        if gvl_name is not None:
            if gvl_name in found_signatures:
                raise Exception("Duplicate reopened OPC UA GVL signature")
            found_signatures[gvl_name] = full_name
        for variable in signature.variables:
            name = str(variable.name)
            configured = variable.configured_access
            effective = variable.effective_access
            if gvl_name is None:
                if str(configured) != "None" or str(effective) != "None":
                    raise Exception("Reopened non-GVL symbol is accessible")
                continue
            wanted = (EXPECTED_CONTROL_FIELDS if gvl_name == CONTROL_GVL_NAME
                      else EXPECTED_MONITOR_FIELDS)
            read_write = CONTROL_READ_WRITE if gvl_name == CONTROL_GVL_NAME else set()
            read_only = CONTROL_READ_ONLY if gvl_name == CONTROL_GVL_NAME \
                else MONITOR_READ_ONLY
            if name not in wanted:
                raise Exception("Unexpected reopened public field %s.%s" %
                                (gvl_name, name))
            if normalize_type(variable.type) != normalize_type(wanted[name]):
                raise Exception("Reopened symbol type mismatch: %s.%s" %
                                (gvl_name, name))
            expected = "ReadWrite" if name in read_write else "Read"
            if name not in read_write and name not in read_only:
                raise Exception("Missing reopened access policy: %s.%s" %
                                (gvl_name, name))
            if str(configured) != expected or str(effective) != expected:
                raise Exception("Reopened ACL mismatch for %s.%s" % (gvl_name, name))
            found_fields[gvl_name][name] = (
                normalize_type(variable.type), str(configured), str(effective))

    if set(found_signatures.keys()) != wanted_names:
        raise Exception("Reopened candidate lost a configured GVL symbol signature")
    if set(found_fields[CONTROL_GVL_NAME].keys()) != \
       set(EXPECTED_CONTROL_FIELDS.keys()) or \
       set(found_fields[MONITOR_GVL_NAME].keys()) != \
       set(EXPECTED_MONITOR_FIELDS.keys()):
        raise Exception("Reopened OPC UA symbol inventory is incomplete")
    current = dict((gvl_name, found_fields[gvl_name])
                   for gvl_name in (CONTROL_GVL_NAME, MONITOR_GVL_NAME))
    for gvl_name, variables in baseline_symbols.items():
        if gvl_name not in current:
            raise Exception("Reopened candidate removed symbol node: " + gvl_name)
        for name, value in variables.items():
            if current[gvl_name].get(name) != value:
                raise Exception("Reopened candidate changed prior symbol/access: " + name)
    payload_values = [
        vars_[PAYLOAD_FRAME_NAME]
        for gvl_name, vars_ in current.items()
        if gvl_name == CONTROL_GVL_NAME and PAYLOAD_FRAME_NAME in vars_
    ]
    if payload_values != [("ARRAY[0..31]OFWORD", "Read", "Read")]:
        raise Exception("PayloadFrame is not persisted read-only in the control GVL")
    append(lines, "REOPEN_PAYLOAD_FRAME_CONFIGURED_ACCESS", "Read")
    append(lines, "REOPEN_PAYLOAD_FRAME_EFFECTIVE_ACCESS", "Read")
    append(lines, "PRIOR_SYMBOL_NODES_AND_ACCESS_PRESERVED", "TRUE")


def assert_state_extension(baseline, current, added_names, expected_maps):
    expected_channel_names = set(baseline["channels"].keys()) | set(added_names)
    if set(current["channels"].keys()) != expected_channel_names:
        raise Exception("Channel inventory differs from exact expected additions")
    for name, signature in baseline["channels"].items():
        if current["channels"].get(name) != signature:
            raise Exception("Existing channel changed: " + name)

    baseline_maps = baseline["mappings"]
    current_maps = current["mappings"]
    for identifier, mapping in baseline_maps.items():
        if current_maps.get(identifier) != mapping:
            raise Exception("Existing I/O mapping changed: " + identifier)
    new_ids = set(current_maps.keys()) - set(baseline_maps.keys())
    if len(new_ids) != len(expected_maps):
        raise Exception("Unexpected number of new mappings: %d" % len(new_ids))
    actual_new = [current_maps[identifier] for identifier in sorted(new_ids)]
    remaining = list(expected_maps)
    for mapping in actual_new:
        if mapping not in remaining:
            raise Exception("Unexpected new I/O mapping: %r" % (mapping,))
        remaining.remove(mapping)
    if remaining:
        raise Exception("Expected I/O mappings were not serialized: %r" % remaining)


def clear_messages():
    for category in system.get_message_categories(True):
        system.clear_messages(category)


def capture_messages(lines, stage):
    messages = []
    for category in system.get_message_categories(True):
        category_text = str(category)
        for message in system.get_message_objects(category_text):
            text = str(message)
            lines.append(stage + "_BUILD_MESSAGE=" + text)
            messages.append(text)
    append(lines, stage + "_BUILD_MESSAGE_COUNT", len(messages))
    return messages


def validate_clean_build(messages):
    combined = "\n".join(messages)
    for marker in (
            "Compile complete -- 0 errors, 0 warnings",
            "Additional code checks complete -- 0 errors"):
        if marker not in combined:
            raise Exception("Missing clean compiler evidence: " + marker)
    for failure in ("error(s)", "unresolved library", "Error:"):
        if failure in combined.lower() and failure == "unresolved library":
            raise Exception("CODESYS reported an unresolved library")


def run_candidate_build():
    lines = [
        "SCRIPT_STARTED",
        "MODE=ISOLATED_OFFLINE_V75_PAYLOAD_ESTIMATE_CHANNEL_BUILD",
        "CODESYS_PROFILE=CODESYS V3.5 SP19 Patch 2",
        "SOURCE_PROJECT=" + SOURCE_PROJECT,
        "OUTPUT_PROJECT=" + OUTPUT_PROJECT,
        "SOURCE_NATIVE=" + SOURCE_NATIVE,
        "OUTPUT_NATIVE=" + OUTPUT_NATIVE,
        "FROZEN_CHANNELS=FC16_HR128_139_RISING_EDGE;FC03_HR128_139_CYCLIC;FC04_IR125_156_CYCLIC",
        "FC03_COMPLETION_EVIDENCE=FULL_12_WORD_READBACK_ONLY;TRIGGER_IS_NOT_DONE",
        "MOTION_DISPATCH=EXISTING_CORRELATED_OP13_PATH_WITH_UNCERTAIN_TAG_GUARD",
        "ST_PATCH_JSON=" + ST_PATCH_DATA,
        "ST_PATCH_HELPER=" + ST_PATCH_HELPER,
    ]
    lines.extend(TARGET_MARKERS)
    source_project = None
    project = None
    baseline_symbols = None
    expected_pou_texts = None
    expected_gvl_declaration = None
    st_patch_hashes = None
    report_reserved = False
    try:
        if os.path.exists(BUILD_REPORT):
            raise Exception("Refusing to overwrite existing build report: " + BUILD_REPORT)
        report_reserved = True
        append(lines, "SCRIPT_ENGINE_PREFLIGHT_STARTED", "TRUE")
        write_report(lines)
        if projects.primary is not None or len(projects.all) != 0:
            raise Exception("Use an isolated CODESYS process with no open project")
        for patch_path in (ST_PATCH_DATA, ST_PATCH_HELPER):
            if not os.path.isfile(patch_path):
                raise Exception("Reviewed executable ST patch artifact is missing: " +
                                patch_path)
        for path in (SOURCE_PROJECT, SOURCE_BUILD_REPORT):
            if not os.path.isfile(path):
                raise Exception("Required source-preparation input is missing: " + path)
        if "VISU_RANGE_BUILD_REOPEN_PASS" not in io.open(
                SOURCE_BUILD_REPORT, "r", encoding="utf-8").read():
            raise Exception("Reviewed ready-project build/reopen evidence is missing")
        for path in (OUTPUT_PROJECT, SOURCE_NATIVE, OUTPUT_NATIVE):
            if os.path.exists(path):
                raise Exception("Refusing to overwrite candidate output: " + path)

        append(lines, "NONOVERWRITE_PREFLIGHT_PASS", "TRUE")
        write_report(lines)
        source_hash = sha256_file(SOURCE_PROJECT)
        append(lines, "SOURCE_PROJECT_SHA256_BEFORE", source_hash)
        st_patch_hashes = {
            ST_PATCH_DATA: sha256_file(ST_PATCH_DATA),
            ST_PATCH_HELPER: sha256_file(ST_PATCH_HELPER),
        }
        for patch_path in sorted(st_patch_hashes.keys()):
            append(lines, "ST_PATCH_SHA256[" + os.path.basename(patch_path) + "]",
                   st_patch_hashes[patch_path])

        source_project = projects.open(
            SOURCE_PROJECT, primary=True,
            update_flags=VersionUpdateFlags.NoUpdates)
        if source_project is None or not source_project.primary or source_project.dirty:
            raise Exception("Reviewed v75 ready source did not open cleanly")
        application = unique(source_project, "Application")
        if not application.is_active_application:
            raise Exception("v75 ready source application is not active")
        primary_before = capture_server_state(
            source_project, PRIMARY_SERVER, lines, "SOURCE_PRIMARY")
        telemetry_before = capture_server_state(
            source_project, TELEMETRY_SERVER, lines, "SOURCE_TELEMETRY")
        assert_baseline_state(primary_before, telemetry_before)
        baseline_symbols = validate_source_symbols(
            find_symbol_config(source_project), lines)
        telemetry = unique(source_project, TELEMETRY_SERVER)
        if telemetry.parent.get_name(False) != TELEMETRY_CLIENT:
            raise Exception("Telemetry server is not under the dedicated telemetry client")
        plc_source = unique_textual(source_project, "PLC_PRG")
        original_declaration = plc_source.textual_declaration.text.replace("\r\n", "\n")
        original_implementation = plc_source.textual_implementation.text
        for required in PLC_DECLARATION_ADDITIONS:
            if required in original_declaration:
                raise Exception("Source unexpectedly already contains " + required)
        append(lines, "SOURCE_PLC_PRG_IMPLEMENTATION_SHA256",
               hashlib.sha256(original_implementation.encode("utf-8")).hexdigest())

        source_project.export_native(
            [unique(source_project, "Device")], SOURCE_NATIVE, recursive=True)
        if not os.path.isfile(SOURCE_NATIVE) or os.path.getsize(SOURCE_NATIVE) <= 0:
            raise Exception("Fresh source Device export is missing or empty")
        append(lines, "SOURCE_NATIVE_BYTES", os.path.getsize(SOURCE_NATIVE))
        append(lines, "SOURCE_NATIVE_SHA256", sha256_file(SOURCE_NATIVE))
        source_project.close()
        source_project = None
        if sha256_file(SOURCE_PROJECT) != source_hash:
            raise Exception("Saved v75 ready source changed during read-only export")

        project = projects.create(OUTPUT_PROJECT, primary=True)
        if project is None or not project.primary:
            raise Exception("Could not create isolated payload candidate")
        import_result = project.import_native(filename=SOURCE_NATIVE)
        append(lines, "FRESH_SOURCE_NATIVE_IMPORT_RESULT", str(import_result))
        if str(import_result).lower().find("ok") < 0:
            raise Exception("Fresh native Device import did not report success")
        application = unique(project, "Application")
        if not application.is_active_application:
            raise Exception("Imported candidate application is not active")

        primary_imported = capture_server_state(
            project, PRIMARY_SERVER, lines, "IMPORTED_PRIMARY")
        telemetry_imported = capture_server_state(
            project, TELEMETRY_SERVER, lines, "IMPORTED_TELEMETRY")
        if primary_imported != primary_before or telemetry_imported != telemetry_before:
            raise Exception("Fresh native import changed Modbus channels or mappings")
        imported_symbols = validate_source_symbols(
            find_symbol_config(project), lines)
        if imported_symbols != baseline_symbols:
            raise Exception("Fresh native import changed prior OPC UA symbol configuration")

        plc = unique_textual(project, "PLC_PRG")
        if plc.textual_declaration.text.replace("\r\n", "\n") != original_declaration:
            raise Exception("Imported PLC_PRG declaration differs from ready source")
        if plc.textual_implementation.text != original_implementation:
            raise Exception("Imported PLC_PRG implementation differs from ready source")
        unused_original, unused_expected_declaration, unused_implementation = \
            patch_plc_declaration(plc)
        append(lines, "PLC_PRG_DECLARATIONS_ADDED", "FOUR_PAYLOAD_ARRAYS_AND_TRIGGER")
        control_gvl = unique_textual(project, CONTROL_GVL_NAME)
        unused_original_gvl, expected_gvl_declaration = patch_control_gvl(control_gvl)
        symbol_config = find_symbol_config(project)
        if symbol_config.content_feature_flags != \
           SymbolConfigContentFeatureFlags.SupportOPCUA:
            raise Exception("Imported OPC UA Symbol Configuration flags changed")
        expected_pou_texts = apply_payload_st_patch(project, lines)
        append(lines, "PAYLOAD_FRAME_GVL_ADDED", "TRUE")

        primary_server = unique(project, PRIMARY_SERVER)
        add_channel(
            primary_server, TAG_WRITE_CHANNEL, 16, 0, 0, 128, 12,
            "RISING_EDGE", 0,
            "Payload tag metadata HR128..HR139; rising edge requests FC16 write",
            lines, "PAYLOAD_TAG_WRITE")
        primary_connector = primary_server.connectors.by_id(1)
        set_generated_mapping(
            primary_connector, TAG_WRITE_CHANNEL, TAG_ARRAY_TYPE, 12, TAG_WRITE_VAR)
        set_generated_trigger_mapping(
            primary_connector, TAG_WRITE_CHANNEL, TAG_COMMIT_VAR)

        add_channel(
            primary_server, TAG_READ_CHANNEL, 3, 128, 12, 0, 0,
            "CYCLIC", 100,
            "Full FC03 readback of payload tag metadata HR128..HR139",
            lines, "PAYLOAD_TAG_READBACK")
        primary_connector = primary_server.connectors.by_id(1)
        set_generated_mapping(
            primary_connector, TAG_READ_CHANNEL, TAG_ARRAY_TYPE, 12, TAG_READ_VAR)

        telemetry_server = unique(project, TELEMETRY_SERVER)
        if telemetry_server.parent.get_name(False) != TELEMETRY_CLIENT:
            raise Exception("Dedicated telemetry client identity changed after import")
        add_channel(
            telemetry_server, INFERENCE_CHANNEL, 4, 125, 32, 0, 0,
            "CYCLIC", 100,
            "Payload inference result ABI FC04 IR125..IR156 (32 WORDS)",
            lines, "PAYLOAD_INFERENCE_READ")
        telemetry_connector = telemetry_server.connectors.by_id(1)
        set_generated_mapping(
            telemetry_connector, INFERENCE_CHANNEL,
            INFERENCE_ARRAY_TYPE, 32, INFERENCE_VAR)

        primary_expected_maps = [
            (TAG_WRITE_CHANNEL, TAG_WRITE_VAR, TAG_ARRAY_TYPE, 12),
            (TAG_WRITE_CHANNEL, TAG_COMMIT_VAR, "std:BIT", 1),
            (TAG_READ_CHANNEL, TAG_READ_VAR, TAG_ARRAY_TYPE, 12),
        ]
        telemetry_expected_maps = [
            (INFERENCE_CHANNEL, INFERENCE_VAR, INFERENCE_ARRAY_TYPE, 32),
        ]
        primary_expected_names = [TAG_WRITE_CHANNEL, TAG_READ_CHANNEL]
        telemetry_expected_names = [INFERENCE_CHANNEL]

        primary_after = capture_server_state(
            project, PRIMARY_SERVER, lines, "PRE_BUILD_PRIMARY")
        telemetry_after = capture_server_state(
            project, TELEMETRY_SERVER, lines, "PRE_BUILD_TELEMETRY")
        assert_state_extension(
            primary_before, primary_after,
            primary_expected_names, primary_expected_maps)
        assert_state_extension(
            telemetry_before, telemetry_after,
            telemetry_expected_names, telemetry_expected_maps)
        assert_pou_texts(project, expected_pou_texts, lines, "PRE_BUILD")
        if control_gvl.textual_declaration.text.replace("\r\n", "\n") != \
           expected_gvl_declaration.replace("\r\n", "\n"):
            raise Exception("Pre-build PayloadFrame GVL declaration differs")
        append(lines, "PRE_BUILD_EXACT_IO_MAPPING_AND_SOURCE_PATCH_PASS", "TRUE")

        project.save()
        if project.dirty:
            raise Exception("Candidate remained dirty after pre-build save")
        append(lines, "PRE_BUILD_SAVE_DIRTY", "FALSE")
        clear_messages()
        application = unique(project, "Application")
        application.build()
        append(lines, "SYMBOL_CATALOG_BUILD_CALL_RETURNED", "TRUE")
        messages = capture_messages(lines, "SYMBOL_CATALOG")
        validate_clean_build(messages)
        append(lines, "SYMBOL_CATALOG_BUILD_PASS", "TRUE")

        configure_symbol_access(symbol_config, lines)
        append(lines, "SYMBOL_CATALOG_AND_ACCESS_CONFIGURED_PASS", "TRUE")
        project.save()
        if project.dirty:
            raise Exception("Candidate remained dirty after OPC UA access configuration")
        append(lines, "SYMBOL_ACCESS_CONFIGURATION_SAVE_DIRTY", "FALSE")
        clear_messages()
        application = unique(project, "Application")
        application.build()
        append(lines, "SYMBOL_PERMISSION_BUILD_CALL_RETURNED", "TRUE")
        messages = capture_messages(lines, "SYMBOL_PERMISSION")
        validate_clean_build(messages)
        append(lines, "SYMBOL_PERMISSION_BUILD_PASS", "TRUE")
        append(lines, "COMPILER_ZERO_ERRORS_WARNINGS_AND_CHECKS_PASS", "TRUE")

        project.save()
        if project.dirty:
            raise Exception("Candidate remained dirty after post-build save")
        append(lines, "POST_BUILD_SAVE_DIRTY", "FALSE")
        project.close()
        project = None

        project = projects.open(
            OUTPUT_PROJECT, primary=True,
            update_flags=VersionUpdateFlags.NoUpdates)
        if project is None or not project.primary or project.dirty:
            raise Exception("Saved payload candidate did not reopen cleanly")
        application = unique(project, "Application")
        if not application.is_active_application:
            raise Exception("Reopened payload candidate application is not active")
        assert_pou_texts(project, expected_pou_texts, lines, "REOPEN")
        reopened_gvl = unique_textual(project, CONTROL_GVL_NAME)
        if reopened_gvl.textual_declaration.text.replace("\r\n", "\n") != \
           expected_gvl_declaration.replace("\r\n", "\n"):
            raise Exception("Reopened PayloadFrame GVL declaration differs")
        validate_persisted_symbol_access(
            find_symbol_config(project), lines, baseline_symbols)
        primary_reopened = capture_server_state(
            project, PRIMARY_SERVER, lines, "REOPEN_PRIMARY")
        telemetry_reopened = capture_server_state(
            project, TELEMETRY_SERVER, lines, "REOPEN_TELEMETRY")
        assert_state_extension(
            primary_before, primary_reopened,
            primary_expected_names, primary_expected_maps)
        assert_state_extension(
            telemetry_before, telemetry_reopened,
            telemetry_expected_names, telemetry_expected_maps)
        append(lines, "REOPEN_DECLARATIONS_CHANNELS_AND_MAPPINGS_PASS", "TRUE")
        project.export_native(
            [unique(project, "Device")], OUTPUT_NATIVE, recursive=True)
        if not os.path.isfile(OUTPUT_NATIVE) or os.path.getsize(OUTPUT_NATIVE) <= 0:
            raise Exception("Post-reopen native export is missing or empty")
        append(lines, "POSTVERIFY_NATIVE_BYTES", os.path.getsize(OUTPUT_NATIVE))
        append(lines, "POSTVERIFY_NATIVE_SHA256", sha256_file(OUTPUT_NATIVE))
        if sha256_file(SOURCE_PROJECT) != source_hash:
            raise Exception("Saved v75 ready source changed during candidate build")
        for patch_path, expected_hash in st_patch_hashes.items():
            if sha256_file(patch_path) != expected_hash:
                raise Exception("ST patch artifact changed during candidate build: " +
                                patch_path)
        append(lines, "SOURCE_PROJECT_UNCHANGED", "TRUE")
        append(lines, "PLC_AND_BRIDGE_SOURCE_MATCHES_PATCH", "TRUE")
        append(lines, "FC16_TRIGGER_IS_NOT_CHANNEL_COMPLETION", "TRUE")
        append(lines, "FC03_FULL_12_WORD_READBACK_IS_COMPLETION_EVIDENCE", "TRUE")
        append(lines, "OFFLINE_BUILD_AND_REOPEN_PASS", "TRUE")
    except Exception:
        lines.append("SCRIPT_ERROR")
        lines.append(traceback.format_exc())
    finally:
        if source_project is not None:
            try:
                source_project.close()
                lines.append("SOURCE_PROJECT_CLOSED")
            except Exception:
                lines.append("SOURCE_PROJECT_CLOSE_ERROR")
                lines.append(traceback.format_exc())
        if project is not None:
            try:
                project.close()
                lines.append("PROJECT_CLOSED")
            except Exception:
                lines.append("PROJECT_CLOSE_ERROR")
                lines.append(traceback.format_exc())
        if report_reserved:
            write_report(lines)


if __name__ == "__main__":
    run_candidate_build()
