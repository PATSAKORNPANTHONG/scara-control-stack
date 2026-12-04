# -*- coding: utf-8 -*-
"""Create an isolated v95 PLC payload-weight offset candidate.

This script must run inside the installed CODESYS ScriptEngine. It clones the
verified v94 Device tree, adds a dedicated OPC UA GVL, decodes the existing
payload inference frame, builds offline, then saves and reopens the candidate.
"""

import ast
import hashlib
import io
import os
import traceback

import System
from System import Activator, AppDomain
from System.Reflection import BindingFlags
from scriptengine import (
    SymbolAccess,
    SymbolConfigContentFeatureFlags,
    VersionUpdateFlags,
)


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
APP_ROOT = os.path.dirname(os.path.dirname(SCRIPT_DIR))
BASELINE_DIR = os.path.join(
    APP_ROOT, "Codesys_File", "dashboard_v94_gripper_compatibility_20261126")
BASELINE_PROJECT = os.path.join(
    BASELINE_DIR, "PSOC_E84_SCARA_v94_GripperCompatibility_candidate.project")
BASELINE_REPORT = os.path.join(BASELINE_DIR, "v86_emergency_build_report.txt")
BASELINE_NATIVE = os.path.join(BASELINE_DIR, "v86_emergency_postverify_device.native")
SOURCE_NATIVE = os.path.join(SCRIPT_DIR, "v95_payload_weight_source_device.native")
OUTPUT_NATIVE = os.path.join(SCRIPT_DIR, "v95_payload_weight_postverify_device.native")
OUTPUT_PROJECT = os.path.join(
    SCRIPT_DIR, "PSOC_E84_SCARA_v95_PayloadWeight_candidate.project")
BUILD_REPORT = os.path.join(SCRIPT_DIR, "v95_payload_weight_build_report.txt")
GVL_SOURCE = os.path.join(SCRIPT_DIR, "GVL_SCARA_PAYLOAD_WEIGHT.st")
DECODE_SOURCE = os.path.join(SCRIPT_DIR, "PLC_PRG_payload_weight_decode.st")

MODBUS_ASSEMBLY_NAME = "DeviceEditorModbus.plugin"
PRIMARY_SERVER = "Modbus_TCP_Server"
TELEMETRY_SERVER = "PSoC_Telemetry_Server"
PLC_NAME = "PLC_PRG"
CONTROL_GVL_NAME = "GVL_SCARA_OPCUA_CONTROL"
WEIGHT_GVL_NAME = "GVL_SCARA_PAYLOAD_WEIGHT"
BASELINE_PUBLIC_GVLS = (
    "GVL_SCARA_OPCUA_CONTROL",
    "GVL_SCARA_OPCUA",
    "GVL_SCARA_STUDIO_PAYLOAD",
    "GVL_SCARA_EMERGENCY",
    "GVL_SCARA_GRIPPER",
)
EXPECTED_WEIGHT_FIELDS = {
    "PayloadOffsetMg": "DINT",
    "PayloadRawWeightG": "LREAL",
    "PayloadAdjustedWeightG": "LREAL",
    "PayloadWeightValid": "BOOL",
}
EXPECTED_WEIGHT_ACCESS = {
    "PayloadOffsetMg": SymbolAccess.ReadWrite,
    "PayloadRawWeightG": SymbolAccess.Read,
    "PayloadAdjustedWeightG": SymbolAccess.Read,
    "PayloadWeightValid": SymbolAccess.Read,
}
PAYLOAD_FRAME_COPY = (
    "FOR I := 0 TO 31 DO\n"
    "    GVL_SCARA_OPCUA_CONTROL.PayloadFrame[I] := PayloadInferenceRegisters[I];\n"
    "END_FOR;"
)
PLC_SCRATCH_DECLARATION = "    PayloadWeightMassMg : DINT;"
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


def read_text(path):
    with io.open(path, "r", encoding="utf-8") as stream:
        return stream.read().replace("\r\n", "\n").replace("\r", "\n")


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def sha256_text(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_type(value):
    return "".join(str(value).upper().split())


def unique(parent, name):
    found = [obj for obj in parent.find(name, True)
             if obj.get_name(False) == name]
    if len(found) != 1:
        raise Exception("Expected one %s object; found %d" % (name, len(found)))
    return found[0]


def unique_textual(parent, name):
    found = [obj for obj in parent.find(name, True)
             if obj.get_name(False) == name and
             getattr(obj, "has_textual_declaration", False)]
    if len(found) != 1:
        raise Exception("Expected one textual %s object; found %d" %
                        (name, len(found)))
    return found[0]


def source_pair(obj):
    declaration = obj.textual_declaration.text.replace("\r\n", "\n")
    implementation = ""
    if getattr(obj, "has_textual_implementation", False):
        implementation = obj.textual_implementation.text.replace("\r\n", "\n")
    return declaration, implementation


def source_snapshot(application):
    result = {}
    for obj in application.get_children(True):
        if not getattr(obj, "has_textual_declaration", False):
            continue
        name = obj.get_name(False)
        if name in result:
            raise Exception("Duplicate textual application object: " + name)
        result[name] = source_pair(obj)
    return result


def assert_source_snapshot(application, expected, lines, label):
    actual = source_snapshot(application)
    if actual != expected:
        missing = sorted(set(expected.keys()) - set(actual.keys()))
        extra = sorted(set(actual.keys()) - set(expected.keys()))
        changed = sorted(name for name in set(actual.keys()) & set(expected.keys())
                         if actual[name] != expected[name])
        raise Exception("%s source mismatch: missing=%r extra=%r changed=%r" %
                        (label, missing, extra, changed))
    append(lines, label + "_SOURCE_OBJECT_COUNT", len(actual))
    for name in sorted(actual.keys()):
        pair = actual[name]
        append(lines, label + "_SOURCE_SHA256[" + name + "]",
               sha256_text(pair[0] + "\n---IMPLEMENTATION---\n" + pair[1]))
    append(lines, label + "_SOURCE_READBACK_PASS", "TRUE")


def get_raw_connector(script_connector):
    script_type = System.Object.GetType(script_connector)
    prop = script_type.GetProperty(
        "Connector",
        BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance)
    if prop is None:
        raise Exception("Script connector has no reflected Connector property")
    return prop.GetValue(script_connector, None)


def invoke(obj, name, args):
    flags = (BindingFlags.Public | BindingFlags.NonPublic |
             BindingFlags.Instance | BindingFlags.Static)
    methods = [method for method in System.Object.GetType(obj).GetMethods(flags)
               if method.Name == name and len(method.GetParameters()) == len(args)]
    if len(methods) != 1:
        raise Exception("Expected one %s overload, found %d" % (name, len(methods)))
    return methods[0].Invoke(obj, System.Array[System.Object](args))


def load_slave_channels(raw_connector):
    assembly = None
    for candidate in AppDomain.CurrentDomain.GetAssemblies():
        if candidate.GetName().Name == MODBUS_ASSEMBLY_NAME:
            assembly = candidate
            break
    if assembly is None:
        raise Exception("Installed Modbus assembly is not loaded")
    data_base_type = assembly.GetType(
        "_3S.CoDeSys.DeviceEditorModbus.New.ChannelDataBase", True)
    data_base = Activator.CreateInstance(data_base_type, True)
    channel_data = invoke(data_base, "Create", [raw_connector])
    return invoke(channel_data, "LoadSlaveChannels", [raw_connector])


def channel_signature(channel):
    return (
        str(channel.stName), int(channel.usFunctionCode),
        int(channel.usReadOffset), int(channel.usReadLength),
        int(channel.usWriteOffset), int(channel.usWriteLength),
        str(channel.triggerType), int(channel.uiCycleTime),
        str(channel.bKeepLastValue).lower(), str(channel.stComment),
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


def parameter_length(parameter):
    try:
        return len(parameter)
    except (TypeError, IndexError):
        return 1


def mapping_snapshot(host_parameters):
    result = {}
    for parameter in host_parameters:
        mapping = parameter.io_mapping
        if mapping is None or mapping.variable is None:
            continue
        identifier = str(parameter.id)
        if identifier in result:
            raise Exception("Duplicate mapped I/O identifier: " + identifier)
        result[identifier] = (
            str(parameter.name), str(mapping.variable),
            str(parameter.param_type), parameter_length(parameter))
    return result


def endpoint_signature(connector):
    host = connector.host_parameters
    return tuple(str(host.by_id(identifier).value)
                 for identifier in (9100, 9101, 9102, 9103))


def capture_server_state(project, server_name, lines, label):
    server = unique(project, server_name)
    connector = server.connectors.by_id(1)
    channels = load_slave_channels(get_raw_connector(connector))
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


def report_inventory(report, prefix):
    result = {}
    marker = prefix + "["
    for line in report.splitlines():
        if not line.startswith(marker):
            continue
        close = line.find("]=")
        if close < len(marker):
            raise Exception("Malformed baseline inventory line: " + line)
        key = line[len(marker):close]
        if key in result:
            raise Exception("Duplicate baseline inventory key: " + key)
        result[key] = ast.literal_eval(line[close + 2:])
    return result


def validate_report_inventory(report, state, prefix):
    expected_channels = report_inventory(report, prefix + "_CHANNEL")
    expected_mappings = report_inventory(report, prefix + "_MAPPING")
    endpoint_line = prefix + "_ENDPOINT="
    endpoint_values = [line[len(endpoint_line):] for line in report.splitlines()
                       if line.startswith(endpoint_line)]
    if len(endpoint_values) != 1:
        raise Exception("Baseline report has no unique %s endpoint" % prefix)
    expected_endpoint = ast.literal_eval(endpoint_values[0])
    if (expected_channels != state["channels"] or
            expected_mappings != state["mappings"] or
            expected_endpoint != state["endpoint"]):
        raise Exception("Opened baseline %s server differs from its v94 report" % prefix)


def symbol_config(project):
    configs = [obj for obj in project.get_children(True)
               if getattr(obj, "is_symbol_config", False)]
    if len(configs) != 1:
        raise Exception("Expected exactly one existing OPC UA Symbol Configuration")
    if configs[0].content_feature_flags != SymbolConfigContentFeatureFlags.SupportOPCUA:
        raise Exception("Symbol Configuration is not OPC UA-only")
    return configs[0]


def signature_name(signature):
    name = str(signature.name)
    full_name = str(signature.full_qualified_name)
    matches = [candidate for candidate in BASELINE_PUBLIC_GVLS + (WEIGHT_GVL_NAME,)
               if name == candidate or full_name.endswith("." + candidate)]
    if len(matches) > 1:
        raise Exception("Ambiguous OPC UA GVL signature: " + full_name)
    return matches[0] if matches else None


def symbol_snapshot(config, names, persisted_only=True):
    signatures = (list(config.get_only_configured_signatures()) if persisted_only
                  else list(config.get_all_signatures(False)))
    result = {}
    for signature in signatures:
        gvl_name = signature_name(signature)
        variables = {}
        for variable in signature.variables:
            name = str(variable.name)
            if name in variables:
                raise Exception("Duplicate symbol %s.%s" % (gvl_name, name))
            variables[name] = (
                normalize_type(variable.type),
                str(variable.configured_access),
                str(variable.effective_access),
            )
        if gvl_name is None:
            for name, value in variables.items():
                if value[1] != "None" or value[2] != "None":
                    raise Exception("Unexpected accessible non-GVL symbol: " + name)
            continue
        if gvl_name not in names:
            continue
        if gvl_name in result:
            raise Exception("Duplicate configured GVL signature: " + gvl_name)
        result[gvl_name] = variables
    return result


def baseline_symbol_snapshot(config, lines):
    snapshot = symbol_snapshot(config, set(BASELINE_PUBLIC_GVLS), True)
    if set(snapshot.keys()) != set(BASELINE_PUBLIC_GVLS):
        raise Exception("v94 public GVL symbol inventory changed: %r" %
                        sorted(snapshot.keys()))
    append(lines, "BASELINE_PUBLIC_GVL_COUNT", len(snapshot))
    for gvl_name in sorted(snapshot.keys()):
        for name, value in sorted(snapshot[gvl_name].items()):
            append(lines, "BASELINE_SYMBOL[" + gvl_name + "." + name + "]",
                   repr(value))
    return snapshot


def configure_weight_symbols(config, lines):
    matches = [signature for signature in config.get_all_signatures(False)
               if signature_name(signature) == WEIGHT_GVL_NAME]
    if len(matches) != 1:
        raise Exception("Expected one compiled payload weight GVL symbol signature")
    signature = matches[0]
    variables = {}
    for variable in signature.variables:
        name = str(variable.name)
        if name in variables:
            raise Exception("Duplicate payload weight variable: " + name)
        variables[name] = variable
    if set(variables.keys()) != set(EXPECTED_WEIGHT_FIELDS.keys()):
        raise Exception("Payload weight OPC UA field inventory changed: %r" %
                        sorted(variables.keys()))
    for name, expected_type in EXPECTED_WEIGHT_FIELDS.items():
        variable = variables[name]
        if normalize_type(variable.type) != normalize_type(expected_type):
            raise Exception("Payload weight type mismatch for %s: %s" %
                            (name, variable.type))
        expected_access = EXPECTED_WEIGHT_ACCESS[name]
        variable.configured_access = expected_access
        if variable.configured_access != expected_access or \
           variable.effective_access != expected_access:
            raise Exception("Payload weight OPC UA access mismatch for " + name)
        append(lines, "WEIGHT_SYMBOL[" + name + "]",
               "%s configured=%s effective=%s" %
               (normalize_type(variable.type), variable.configured_access,
                variable.effective_access))


def capture_build_messages(lines, application, stage):
    for category in system.get_message_categories(True):
        system.clear_messages(category)
    application.build()
    append(lines, stage + "_BUILD_CALL_RETURNED", "TRUE")
    messages = []
    for category in system.get_message_categories(True):
        for message in system.get_message_objects(str(category)):
            messages.append(str(message))
    lines.extend(stage + "_MESSAGE=" + message for message in messages)
    combined = "\n".join(messages)
    required = (
        "Compile complete -- 0 errors, 0 warnings",
        "Additional code checks complete -- 0 errors",
    )
    for marker in required:
        if marker not in combined:
            raise Exception("%s missing clean build diagnostic: %s" % (stage, marker))
    append(lines, stage + "_COMPILE_ERRORS", 0)
    append(lines, stage + "_COMPILE_WARNINGS", 0)
    append(lines, stage + "_ADDITIONAL_CHECK_ERRORS", 0)


def insert_before_end_var(source, addition, label):
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    if addition.strip() in source:
        raise Exception(label + " already exists in source")
    index = source.rfind("END_VAR")
    if index < 0:
        raise Exception(label + " declaration has no END_VAR")
    return source[:index] + addition + "\n" + source[index:]


def replace_once(source, old, new, label):
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    count = source.count(old)
    if count != 1:
        raise Exception("Expected one %s anchor; found %d" % (label, count))
    return source.replace(old, new, 1)


def prepare_baseline_report(lines):
    report = read_text(BASELINE_REPORT)
    required = (
        "V86_EMERGENCY_DURABLE_STOP_COALESCE_BUILD_AND_REOPEN_PASS=TRUE",
        "REOPEN_SOURCE_SYMBOL_AND_CRITICAL_MAPPING_CHECKS_PASS=TRUE",
        "SOURCE_PROJECT_UNCHANGED=TRUE",
        "TARGET_OPERATIONS=NONE",
    )
    for marker in required:
        if marker not in report:
            raise Exception("v94 baseline report lacks evidence: " + marker)
    if "SCRIPT_ERROR" in report:
        raise Exception("v94 baseline report contains SCRIPT_ERROR")
    if sha256_file(BASELINE_NATIVE) != _report_value(report, "POSTVERIFY_NATIVE_SHA256"):
        raise Exception("v94 native artifact hash differs from its report")
    output_project = _report_value(report, "OUTPUT_PROJECT")
    if os.path.normcase(output_project) != os.path.normcase(BASELINE_PROJECT):
        raise Exception("v94 report points at a different candidate project")
    append(lines, "BASELINE_REPORT_SHA256", sha256_file(BASELINE_REPORT))
    append(lines, "BASELINE_NATIVE_SHA256", sha256_file(BASELINE_NATIVE))
    append(lines, "BASELINE_PROJECT_SHA256", sha256_file(BASELINE_PROJECT))
    return report


def _report_value(report, key):
    values = [line.split("=", 1)[1].strip() for line in report.splitlines()
              if line.startswith(key + "=")]
    if len(values) != 1:
        raise Exception("Expected one %s in baseline report" % key)
    return values[0]


def run_build():
    lines = [
        "SCRIPT_STARTED",
        "MODE=ISOLATED_OFFLINE_V95_PAYLOAD_WEIGHT_OFFSET",
        "CODESYS_PROFILE=CODESYS V3.5 SP19 Patch 2",
        "BASELINE_PROJECT=" + BASELINE_PROJECT,
        "OUTPUT_PROJECT=" + OUTPUT_PROJECT,
        "SOURCE_NATIVE=" + SOURCE_NATIVE,
        "OUTPUT_NATIVE=" + OUTPUT_NATIVE,
        "GVL_SOURCE=" + GVL_SOURCE,
        "PLC_DECODE_SOURCE=" + DECODE_SOURCE,
        "MASS_SOURCE=GVL_SCARA_OPCUA_CONTROL.PayloadFrame[14..15]",
        "MASS_WORD_ORDER=SIGNED_DINT_HIGH_WORD_FIRST",
        "MASS_UNITS=mg; published raw and adjusted values are g",
        "FRAME_VALIDATION=Studio_decoder_v1_semantics_MODEL_SAMPLE_1_150_2_75_3_55_NONZERO_TAG_MOTION_BOOT_SESSION_TRIAL_EVEN_NONZERO_GENERATION_RESERVED_26_31_ZERO",
        "OFFSET_POLICY=USE_EXACT_SIGNED_DINT_NO_CLAMP; CONVERT_TO_LREAL_BEFORE_ADD",
        "FRESHNESS_LIMITATION=PayloadWeightValid reflects ABI/state validity only; KeepLastValue may retain a historical frame",
        "PAYLOADFRAME_ABI_CHANGE=NONE",
        "CONTROL_GVL_ABI_CHANGE=NONE",
        "NEW_OPCUA_GVL=" + WEIGHT_GVL_NAME,
        "OFFLINE_ONLY=TRUE",
        "TARGET_OPERATIONS=NONE",
        "NO_PLC_LOGIN_DOWNLOAD_OR_HARDWARE=TRUE",
    ]
    source_project = None
    project = None
    report_reserved = False
    baseline_project_hash = None
    try:
        for path in (BASELINE_PROJECT, BASELINE_REPORT, BASELINE_NATIVE,
                     GVL_SOURCE, DECODE_SOURCE):
            if not os.path.isfile(path):
                raise Exception("Required input is missing: " + path)
        for path in (SOURCE_NATIVE, OUTPUT_NATIVE, OUTPUT_PROJECT, BUILD_REPORT):
            if os.path.exists(path):
                raise Exception("Refusing to overwrite existing output: " + path)
        report_reserved = True
        write_report(lines)
        baseline_report = prepare_baseline_report(lines)
        baseline_project_hash = sha256_file(BASELINE_PROJECT)

        gvl_declaration = read_text(GVL_SOURCE).strip() + "\n"
        decode_block = read_text(DECODE_SOURCE).strip()
        append(lines, "GVL_SOURCE_SHA256", sha256_file(GVL_SOURCE))
        append(lines, "PLC_DECODE_SOURCE_SHA256", sha256_file(DECODE_SOURCE))

        source_project = projects.open(
            BASELINE_PROJECT, primary=True,
            update_flags=VersionUpdateFlags.NoUpdates)
        if source_project is None or not source_project.primary or source_project.dirty:
            raise Exception("v94 source project did not open cleanly as primary")
        application = unique(source_project, "Application")
        if not application.is_active_application:
            raise Exception("v94 source application is not active")
        baseline_sources = source_snapshot(application)
        baseline_symbols = baseline_symbol_snapshot(
            symbol_config(source_project), lines)
        baseline_primary = capture_server_state(
            source_project, PRIMARY_SERVER, lines, "BASELINE_PRIMARY")
        baseline_telemetry = capture_server_state(
            source_project, TELEMETRY_SERVER, lines, "BASELINE_TELEMETRY")
        validate_report_inventory(baseline_report, baseline_primary, "REOPEN_PRIMARY")
        validate_report_inventory(baseline_report, baseline_telemetry, "REOPEN_TELEMETRY")
        append(lines, "OPENED_V94_SOURCES_SYMBOLS_AND_MAPS_MATCH_REPORT", "TRUE")

        source_project.export_native(
            [unique(source_project, "Device")], SOURCE_NATIVE, recursive=True)
        if not os.path.isfile(SOURCE_NATIVE) or os.path.getsize(SOURCE_NATIVE) <= 0:
            raise Exception("Fresh v94 native export is missing")
        append(lines, "FRESH_SOURCE_NATIVE_BYTES", os.path.getsize(SOURCE_NATIVE))
        append(lines, "FRESH_SOURCE_NATIVE_SHA256", sha256_file(SOURCE_NATIVE))
        source_project.close()
        source_project = None
        if sha256_file(BASELINE_PROJECT) != baseline_project_hash:
            raise Exception("v94 baseline project changed while exporting its Device tree")

        project = projects.create(OUTPUT_PROJECT, primary=True)
        if project is None or not project.primary:
            raise Exception("Could not create isolated v95 project")
        import_result = project.import_native(filename=SOURCE_NATIVE)
        append(lines, "FRESH_NATIVE_IMPORT_RESULT", str(import_result))
        if str(import_result).lower().find("ok") < 0:
            raise Exception("Fresh v94 Device native import did not report success")
        application = unique(project, "Application")
        if not application.is_active_application:
            raise Exception("Imported candidate application is not active")
        assert_source_snapshot(application, baseline_sources, lines, "IMPORTED_BASELINE")
        imported_symbols = baseline_symbol_snapshot(symbol_config(project), lines)
        if imported_symbols != baseline_symbols:
            raise Exception("Native import changed existing OPC UA symbols")
        imported_primary = capture_server_state(
            project, PRIMARY_SERVER, lines, "IMPORTED_PRIMARY")
        imported_telemetry = capture_server_state(
            project, TELEMETRY_SERVER, lines, "IMPORTED_TELEMETRY")
        if imported_primary != baseline_primary or imported_telemetry != baseline_telemetry:
            raise Exception("Fresh v94 native import changed a Modbus channel or mapping")

        if [obj for obj in application.get_children(False)
                if obj.get_name(False) == WEIGHT_GVL_NAME]:
            raise Exception("Candidate already contains the new weight GVL")
        plc = unique_textual(application, PLC_NAME)
        original_declaration, original_implementation = source_pair(plc)
        updated_declaration = insert_before_end_var(
            original_declaration, PLC_SCRATCH_DECLARATION, "PLC weight scratch")
        updated_implementation = replace_once(
            original_implementation,
            PAYLOAD_FRAME_COPY,
            PAYLOAD_FRAME_COPY + "\n\n" + decode_block,
            "existing PayloadFrame copy")
        plc.textual_declaration.replace(updated_declaration)
        plc.textual_implementation.replace(updated_implementation)
        if source_pair(plc) != (updated_declaration, updated_implementation):
            raise Exception("PLC_PRG weight decode source did not read back")

        weight_gvl = application.create_gvl(WEIGHT_GVL_NAME)
        if weight_gvl is None:
            raise Exception("CODESYS did not create the payload weight GVL")
        weight_gvl.textual_declaration.replace(gvl_declaration)
        if weight_gvl.textual_declaration.text.replace("\r\n", "\n") != gvl_declaration:
            raise Exception("Payload weight GVL source did not read back")

        expected_sources = dict(baseline_sources)
        expected_sources[PLC_NAME] = (updated_declaration, updated_implementation)
        expected_sources[WEIGHT_GVL_NAME] = (gvl_declaration, "")
        assert_source_snapshot(application, expected_sources, lines, "PRE_BUILD")
        for name, pair in baseline_sources.items():
            if name != PLC_NAME and source_hash_pair(pair) != source_hash_pair(expected_sources[name]):
                raise Exception("Unexpected existing source change: " + name)
        append(lines, "ONLY_PLC_PRG_AND_NEW_WEIGHT_GVL_SOURCE_CHANGED", "TRUE")

        if capture_server_state(project, PRIMARY_SERVER, lines, "PRE_BUILD_PRIMARY") != baseline_primary:
            raise Exception("Primary channel/map changed before build")
        if capture_server_state(project, TELEMETRY_SERVER, lines, "PRE_BUILD_TELEMETRY") != baseline_telemetry:
            raise Exception("Telemetry channel/map changed before build")

        project.save()
        if project.dirty:
            raise Exception("Candidate remained dirty after pre-build save")
        application = unique(project, "Application")
        capture_build_messages(lines, application, "INITIAL")
        append(lines, "INITIAL_BUILD_PASS", "TRUE")

        config = symbol_config(project)
        configure_weight_symbols(config, lines)
        expected_symbols = dict(baseline_symbols)
        expected_symbols[WEIGHT_GVL_NAME] = {
            name: (normalize_type(iec_type),
                   str(EXPECTED_WEIGHT_ACCESS[name]),
                   str(EXPECTED_WEIGHT_ACCESS[name]))
            for name, iec_type in EXPECTED_WEIGHT_FIELDS.items()
        }
        configured = symbol_snapshot(
            config, set(BASELINE_PUBLIC_GVLS) | set((WEIGHT_GVL_NAME,)), True)
        if configured != expected_symbols:
            raise Exception("OPC UA symbol configuration differs from exact expected inventory")
        append(lines, "EXISTING_OPCUA_SYMBOLS_PRESERVED", "TRUE")
        append(lines, "WEIGHT_GVL_RW_RO_ACL_VERIFIED", "TRUE")

        project.save()
        if project.dirty:
            raise Exception("Candidate remained dirty after OPC UA access save")
        application = unique(project, "Application")
        capture_build_messages(lines, application, "ACCESS")
        append(lines, "ACCESS_BUILD_PASS", "TRUE")
        project.save()
        if project.dirty:
            raise Exception("Candidate remained dirty after post-build save")

        assert_source_snapshot(application, expected_sources, lines, "PRE_REOPEN")
        if capture_server_state(project, PRIMARY_SERVER, lines, "PRE_REOPEN_PRIMARY") != baseline_primary:
            raise Exception("Primary channel/map changed during build")
        if capture_server_state(project, TELEMETRY_SERVER, lines, "PRE_REOPEN_TELEMETRY") != baseline_telemetry:
            raise Exception("Telemetry channel/map changed during build")
        project.close()
        project = None

        project = projects.open(
            OUTPUT_PROJECT, primary=True,
            update_flags=VersionUpdateFlags.NoUpdates)
        if project is None or not project.primary or project.dirty:
            raise Exception("Saved v95 candidate did not reopen cleanly as primary")
        application = unique(project, "Application")
        if not application.is_active_application:
            raise Exception("Reopened v95 application is not active")
        assert_source_snapshot(application, expected_sources, lines, "REOPEN")
        reopened_symbols = symbol_snapshot(
            symbol_config(project),
            set(BASELINE_PUBLIC_GVLS) | set((WEIGHT_GVL_NAME,)), True)
        if reopened_symbols != expected_symbols:
            raise Exception("Reopened OPC UA symbols/access differ from expected inventory")
        append(lines, "REOPEN_SYMBOL_TYPES_AND_ACCESS_PASS", "TRUE")
        if capture_server_state(project, PRIMARY_SERVER, lines, "REOPEN_PRIMARY") != baseline_primary:
            raise Exception("Reopened primary channel/map differs from v94")
        if capture_server_state(project, TELEMETRY_SERVER, lines, "REOPEN_TELEMETRY") != baseline_telemetry:
            raise Exception("Reopened telemetry channel/map differs from v94")
        append(lines, "REOPEN_CRITICAL_MAPPING_AND_MOTION_SOURCE_PASS", "TRUE")

        project.export_native(
            [unique(project, "Device")], OUTPUT_NATIVE, recursive=True)
        if not os.path.isfile(OUTPUT_NATIVE) or os.path.getsize(OUTPUT_NATIVE) <= 0:
            raise Exception("Post-reopen v95 Device export is missing")
        append(lines, "POSTVERIFY_NATIVE_BYTES", os.path.getsize(OUTPUT_NATIVE))
        append(lines, "POSTVERIFY_NATIVE_SHA256", sha256_file(OUTPUT_NATIVE))
        if sha256_file(BASELINE_PROJECT) != baseline_project_hash:
            raise Exception("v94 source project changed during v95 build")
        if sha256_file(BASELINE_NATIVE) != _report_value(
                baseline_report, "POSTVERIFY_NATIVE_SHA256"):
            raise Exception("v94 reference native changed during v95 build")
        append(lines, "V94_BASELINE_PROJECT_AND_NATIVE_UNCHANGED", "TRUE")
        append(lines, "PAYLOAD_WEIGHT_OFFSET_BUILD_AND_REOPEN_PASS", "TRUE")
    except Exception:
        lines.append("SCRIPT_ERROR")
        lines.append(traceback.format_exc())
    finally:
        for current, label in ((source_project, "BASELINE_PROJECT"),
                                (project, "CANDIDATE_PROJECT")):
            if current is not None:
                try:
                    if current.dirty:
                        current.save()
                        lines.append(label + "_PARTIAL_STATE_SAVED_FOR_REVIEW")
                    current.close()
                    lines.append(label + "_CLOSED")
                except Exception:
                    lines.append(label + "_CLOSE_ERROR")
                    lines.append(traceback.format_exc())
        if report_reserved:
            try:
                if baseline_project_hash is not None and \
                   sha256_file(BASELINE_PROJECT) != baseline_project_hash:
                    lines.append("BASELINE_PROJECT_HASH_CHANGED=TRUE")
                write_report(lines)
            except Exception:
                lines.append("REPORT_WRITE_ERROR")
                lines.append(traceback.format_exc())


def source_hash_pair(pair):
    return sha256_text(pair[0] + "\n---IMPLEMENTATION---\n" + pair[1])


run_build()
