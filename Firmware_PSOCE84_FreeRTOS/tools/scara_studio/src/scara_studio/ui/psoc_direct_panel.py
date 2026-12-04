"""Read-only telemetry and explicitly enabled controls for a direct PSoC link.

All Modbus work is serialized in one QThread. The default endpoint is fixed to
the Unit-100 PSoC gateway; this widget never falls back to the Studio/CODESYS
monitor.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QEventLoop, QSettings, QSocketNotifier, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QIcon, QPainter, QPolygonF
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import (
    QComboBox,
    QCheckBox,
    QDoubleSpinBox,
    QBoxLayout,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..psoc_direct import (
    DirectPsocClient,
    DirectPsocAsyncService,
    DirectPsocService,
    DirectPsocSafetyError,
    DIRECT_INPUT_WORDS,
    DIRECT_SUPPORTED_MAP_VERSIONS,
    AO_COMMAND_MAX_AGE_MS,
    CHANNEL_SAMPLE_MAX_AGE_MS,
    MOTION_DONE,
    MOTION_DISPATCHING,
    MOTION_EXECUTING,
    MOTION_IDLE,
    MOTION_FAULT,
    MOTION_BASE_IR,
    MOTION_INPUT_WORDS,
    CMD_ENABLE,
    CMD_HOME_OFFSET,
    MAX_JOG_STEP_COUNTS,
    MAX_UNREFERENCED_JOG_STEP_COUNTS,
    max_jog_step_counts,
    PLC_WATCHDOG_KEEPALIVE_CAPABILITY,
    DO_RELAY_SYNC_READY,
    plan_coordinated_speeds,
)
from ..direct_motion_calibration import DEFAULT_DIRECT_CALIBRATION
from ..domain import DEFAULT_MOTION_SPEED_RPM
from ..execution.direct_psoc_runner import DirectPsocSequenceRunner, DirectSequenceStatus
from ..hardware_status import (
    DEFAULT_DAMAGED_DO_CHANNELS,
    PHYSICAL_DO_CHANNEL_COUNT,
    normalize_damaged_do_channels,
)
from ..opcua_control import OpcUaControlRejectedError
from ..payload_inference import (
    PAYLOAD_INFERENCE_REASON_SHORT,
    PAYLOAD_OFFSET_DEFAULT_MG,
    PAYLOAD_OFFSET_MAX_MG,
    PAYLOAD_OFFSET_MIN_MG,
)
from ..payload_range import PayloadRange, classify_payload
from ..payload_tag import PAYLOAD_TAG_INFERENCE_FLAG
from ..sfc.codesys_di_adapter import adapt_codesys_di_observation
from ..sfc.di_adapter import (
    DIRECT_DI_MAP_VERSION,
    adapt_direct_di_observation,
)
from ..sfc.hosted_adapter import HostedSfcState, HostedSfcStatus, StudioHostedSfcAdapter
from .di_status import DIStatusPresenter
from .axis_trend_plot import AxisTrendPlot
from .industrial_theme import COLORS, apply_role, configure_table, icon


HOST = "192.168.1.100"
PORT = 502
UNIT_ID = 100
SOCKET_TIMEOUT_S = 1.0
POLL_INTERVAL_S = 0.1
STALE_AFTER_MS = 700
SFC_FRESH_START_TIMEOUT_MS = 1000
HOME_OFFSET_FRESH_FEEDBACK_TIMEOUT_S = 1.0
HOME_OFFSET_TEACH_HOLD_TIMEOUT_S = 10.0
HOME_OFFSET_CORRELATED_DONE_TIMEOUT_S = 62.0
HOME_SPEED_FLOW_TIMEOUT_S = 15.0
HOME_SPEED_READ_COMMAND = 8
HOME_SPEED_WRITE_COMMAND = 11
STATUS_VALID = 0x0001
STATUS_OVERRANGE = 0x0002
STATUS_CALIBRATED = 0x0004
STATUS_STALE = 0x0008
UNKNOWN_WORD = 0xFFFF
_MISSING = object()
_REQUIRED_MOTION_OFFSETS = (80, *range(MOTION_BASE_IR, MOTION_BASE_IR + MOTION_INPUT_WORDS))
_SFC_FRESHNESS_PRECONDITION = "fresh supported map and motion feedback are unavailable"


@dataclass(slots=True)
class _PendingHostedSfcStart:
    chart: object
    host: StudioHostedSfcAdapter
    backend: str
    control_session: object
    transport_session: object
    control_owner_session_id: int
    runtime_session_id: str
    baseline_control_generation: int | None
    deadline_ms: int
    draft_chart_supplier: Callable[[], object] | None
    freshness_diagnostic: str


_TEXT = {
    "en": {
        "connect": "Connect · 192.168.1.100:502 · Unit 100",
        "disconnect": "Disconnect",
        "status_disconnected": "Disconnected",
        "status_connecting": "Connecting to direct PSoC…",
        "status_disconnecting": "Disconnecting…",
        "status_connected": "Connected · direct PSoC · Unit 100 · frame age {age}",
        "status_error": "Connection error: {message}",
        "connect_denied": "Connection blocked: Studio CODESYS monitor is active.",
        "connect_denied_reason": "Connection blocked: {reason}",
        "io_group": "Digital I/O · 16 DI readback channels and four physical DO controls",
        "di_status_group": "Digital input readback · 16 channels",
        "do_command_group": "Digital output commands · 4 physical channels",
        "do_relay_sync": "LAN relay transport synchronized (IR81.7=1); physical contact state is not measured.",
        "do_relay_unsynchronized": "LAN relay transport is not synchronized (IR81.7=0); physical relay state is unavailable, and OFF is not confirmed. DO commands are blocked.",
        "do_relay_stale": "LAN relay synchronization status is stale or unavailable; physical relay state is unknown and DO commands are blocked.",
        "analog_group": "Analog I/O · AO applied is the DAC driver image, not terminal measurement",
        "ina_group": "INA226 current and bus readings",
        "payload_estimate_group": "Estimated payload weight",
        "payload_presence_unknown": "Logical payload presence: Unknown · no physical sensor confirmation.",
        "payload_presence_present": "Logical payload presence: Present · set by a correlated lift estimate classified Good.",
        "payload_presence_no_payload": "Logical payload presence: No payload · marked by a completed release action.",
        "payload_estimate_disconnected": "Connect to a controller to see the current lift result.",
        "payload_estimate_codesys": "Weight estimation is unavailable on the connected CODESYS project or PSoC firmware.",
        "payload_estimate_unavailable": "Weight estimate data is unavailable.",
        "payload_estimate_idle": "No estimate requested yet.",
        "payload_estimate_pending": "Estimate requested; waiting for the J3 lift.",
        "payload_estimate_collecting": "Estimating from the J3 lift…",
        "payload_estimate_waiting": "Lift finished; confirming the estimate…",
        "payload_estimate_aborted": "Weight estimation was aborted.",
        "payload_estimate_short": "The lift ended before enough samples were collected.",
        "payload_estimate_error": "The weight estimate could not be completed.",
        "payload_estimate_invalid": "The current estimate is unavailable.",
        "payload_estimate_value": "Estimated weight: {mass_g:.3f} g",
        "payload_estimate_last": "Last completed estimate: {mass_g:.3f} g",
        "payload_offset_label": "CODESYS weight offset",
        "direct_payload_offset_label": "Debug weight offset",
        "payload_offset_apply": "Apply offset",
        "payload_offset_active": "PLC offset: {offset_g:+.3f} g",
        "payload_offset_controls": "Disable Studio controls to edit the offset.",
        "payload_offset_unavailable": "PLC offset unavailable",
        "payload_offset_applied": "PLC offset write confirmed",
        "payload_offset_failed": "Offset write failed: {reason}",
        "payload_estimate_raw": "Raw: {mass_g:.3f} g · offset {offset_g:+.3f} g",
        "payload_estimate_offset_missing": "Raw: {mass_g:.3f} g · PLC offset unavailable",
        "payload_estimate_details": "Run {trial} · session {session} · model {model}",
        "payload_estimate_inference_runtime": "Inference runtime: {duration_ms:.3f} ms",
        "payload_estimate_inference_runtime_unavailable": "Inference runtime: unavailable",
        "payload_estimate_reason": "Reason: {value}",
        "payload_estimate_samples": "Samples: {value}",
        "payload_estimate_trial": "Run {value}",
        "payload_estimate_session": "session {value}",
        "payload_estimate_tag": "tag {value}",
        "payload_estimate_motion": "motion {value}",
        "payload_estimate_boot": "boot {value}",
        "payload_estimate_model": "model {value}",
        "axis_group": "Drive feedback · counts only (no position-unit conversion)",
        "digital_header": ("DO name", "", "", "", "DO requested image", "ON", "OFF", "Result", "Hardware status"),
        "di_header": ("DI channel", "Input state", "Freshness", "Input age"),
        "do_result_pending": "Pending",
        "do_result_acknowledged": "Write acknowledged",
        "do_result_error": "Error",
        "do_result_cancelled": "Canceled by STOP",
        "do_result_disconnected": "Canceled by disconnect",
        "do_result_unknown": "Outcome unknown · disconnected",
        "hardware_status": "Damaged",
        "hardware_status_tooltip": "Marked damaged based on the user's report. This is a local annotation, not PLC telemetry. DO controls are disabled.",
        "hardware_status_normal": "Normal",
        "hardware_status_normal_tooltip": "Marked normal based on the user's report. This is a local annotation, not PLC telemetry.",
        "hardware_status_edit_blocked": "Disconnect to edit hardware status",
        "do_channel_tooltip": "DO channel {channel}{name}",
        "analog_header": ("Channel", "AI raw", "AI engineering", "AI quality", "AI age", "AO command", "AO applied", "AO quality", "AO age", "AO input", "Apply"),
        "analog_details_tooltip": "AI raw and source-age detail columns are hidden to keep per-channel AO controls visible. AO age is not provided by telemetry and remains Not provided.",
        "ao_apply": "Apply",
        "ao_input_tooltip": "AO{channel} command draft in {unit}. Refreshes update readback only and do not change this draft.",
        "ao_apply_tooltip": "Apply the AO{channel} command when Direct controls are enabled.",
        "ina_header": ("Channel", "Current (µA)", "Bus (mV)", "Power (µW)", "Quality", "Mask", "Age"),
        "axis_header": ("Axis", "Actual counts", "Drive F1 state", "Status age", "Enable command state"),
        "axis_status_tooltip": "Drive F1 status code is not an enable bit. Only code 0x0001 is confirmed as Stopped; other values are shown as raw codes.",
        "stopped_state": "Stopped",
        "drive_status_value": "Drive status 0x{value:04X}",
        "tab_digital": "Digital I/O",
        "tab_analog": "Analog I/O",
        "tab_drives": "Drives",
        "tab_diagnostics": "Diagnostics",
        "tab_trends": "Trends",
        "tab_home_speed": "Home Speed",
        "home_speed_title": "Direct PSoC Home Speed",
        "home_speed_axis": "Axis",
        "home_speed_requested": "Requested Home Speed (RPM)",
        "home_speed_help": "Requested RPM settings only; defaults are not read from the drive. A matching controller DONE confirms each write, but numerical Home Speed readback is unavailable.",
        "home_speed_write": "Write HmSpeed (no movement)",
        "home_speed_confirm_title": "Confirm Home Speed write",
        "home_speed_confirm": "Write HmSpeed sequentially: J1 {j1} RPM, J2 {j2} RPM, J3 {j3} RPM. Each axis will first read Home Config and wait for its matching DONE, then write the requested RPM and wait for matching DONE. This sends no Home or movement command. These are requested values, not numerical drive readback. Continue?",
        "home_speed_unconfirmed": "Not confirmed for this requested value",
        "home_speed_waiting_config": "J{axis}: waiting for matching Home Config DONE",
        "home_speed_waiting_write": "J{axis}: waiting for matching Home Speed DONE",
        "home_speed_confirmed": "Write confirmed by matching DONE this connection · {rpm} RPM requested",
        "home_speed_failed": "Write not confirmed · {reason}",
        "home_speed_flow_complete": "Requested writes for J1, J2, and J3 were confirmed by matching DONE. Numerical drive readback is unavailable.",
        "home_speed_flow_stopped": "Home Speed sequence stopped. Only axes marked as confirmed have a matching DONE in this connection.",
        "home_speed_blocked": "Home Speed write blocked: enable Direct PSoC controls and use fresh stopped-axis feedback first.",
        "home_speed_cancelled": "Home Speed sequence canceled: {reason}",
        "home_speed_local_profile": "Local profile seek RPM (not drive readback)",
        "ao_write_group": "Analog output command",
        "rtu_group": "PSoC↔MKS RTU diagnostics · read-only",
        "motion_readout": "PSoC motion · state IR97={state} ({state_name}) · fault IR98=0x{fault}{detail}{stale}",
        "motion_states": ("Idle", "Dispatching", "Executing", "Done", "Fault", "Stopping"),
        "motion_tooltip": "Read-only PSoC Unit-100 FC04 words: IR97 motion state, IR98 motion fault",
        "motion_fault_none": " · no motion fault",
        "motion_fault_invalid": " · invalid command",
        "motion_fault_rtu": " · RTU error",
        "motion_fault_timeout": " · timeout",
        "motion_fault_unknown": " · unknown fault bits 0x{bits:04X}",
        "motion_stale": " · stale",
        "cached_stale_suffix": " · cached · stale",
        "rtu_readout": "PSoC↔MKS RS-485 · requests {requests} · success {success} · empty timeout {empty} · invalid frame {invalid} · last RX {rx_length} B · last result {result_code} ({result_name}){stale}",
        "rtu_tooltip": "Read-only aggregate PSoC-to-MKS RTU diagnostics from the existing Unit-100 FC04 snapshot, IR114..IR119. These are not Studio-to-PSoC TCP diagnostics. The counters are unsigned 16-bit values and may wrap, so 65535 is displayed as a value, not an unavailable marker. The last result can be overwritten by background polling; compare counters over time. No additional request is sent.",
        "rtu_result_names": ("none", "success", "empty response timeout", "invalid frame", "TX timeout"),
        "rtu_stale": " · stale",
        "arm_fault_blocked": "Enable blocked · PSoC motion fault is active.",
        "arm_state_blocked": "Enable blocked · PSoC state is not idle/done.",
        "arm_telemetry_unavailable": "Enable blocked · PSoC motion state/fault is unavailable.",
        "arm_ao_unavailable": "Enable blocked · waiting for a fresh FC03 read of the four AO command mirror words.",
        "unknown": "Unknown",
        "unknown_quality": "Unknown / —",
        "unavailable": "—",
        "mirror": "Mirror only",
        "cached": "cached",
        "not_provided": "Not provided",
        "valid": "Valid",
        "invalid": "Invalid",
        "stale": "Stale",
        "overrange": "Overrange",
        "calibrated": "Calibrated",
        "uncalibrated": "Uncalibrated",
        "digital_on": "ON",
        "digital_off": "OFF",
        "controls": "Physical test controls",
        "arm": "Enable controls",
        "disarm": "Disable controls",
        "arm_confirmation_title": "Enable physical controls?",
        "arm_confirmation": "Confirm that CODESYS and all other command producers are stopped. Enable the direct PSoC physical controls?",
        "arm_blocked": "Enable blocked · connection or fresh safe motion/AO telemetry is unavailable.",
        "enable_action_failed": "Enable controls failed: {message}",
        "disable_action_failed": "Disable controls failed: {message}",
        "reset_fault": "Reset PSoC Fault",
        "reset_fault_confirmation_title": "Reset PSoC motion fault?",
        "reset_fault_confirmation": "Confirm that CODESYS and all other command producers are stopped. Reset clears only the PSoC motion-fault latch; it does not itself move the robot or clear an MKS drive alarm. A later MOVE_J may re-enable the selected axis (F3=1) before moving. Continue?",
        "cached_stale": "cached · stale",
        "arm_status": "Controls disabled",
        "armed_status": "Controls enabled · physical test",
        "motion": "Drive commands",
        "axis": "Axis",
        "step": "Jog counts",
        "speed": "Speed (RPM)",
        "acceleration": "Acceleration",
        "enable": "Enable axis",
        "disable": "Disable axis",
        "jog_plus": "Jog +",
        "jog_minus": "Jog −",
        "jog_step_limit_error": "Jog step must be 1..{max} encoder counts",
        "stop": "STOP ALL",
        "do_on": "ON",
        "do_off": "OFF",
        "ao_channel": "AO channel",
        "ao_value": "AO command",
        "write_ao": "Write AO",
        "state": "Service state",
        "enabled": "Watchdog enabled",
        "disabled": "Monitor only",
        "busy": "Busy",
        "idle": "Idle",
        "drive_enabled_short": "WDG on",
        "drive_disabled_short": "Monitor only",
        "drive_busy_short": "Busy",
        "drive_idle_short": "Idle",
        "command_status": "Command status",
        "pending": "Pending",
        "action_denied": "Physical write blocked: enable controls after confirming other command producers are stopped.",
        "do_damaged_blocked": "DO{channel} is reported damaged; command blocked.",
        "stop_sent": "STOP ALL queued with priority.",
        "stop_outcome_pending": "STOP/control disable is pending or unresolved. Do not send another STOP from this control.",
        "relay_recovery_button": "Verify relays & resume Direct Sequence",
        "relay_recovery_status": (
            "{message}\nRequested relay outputs were cleared. Physical LAN relay contact state is not measured. "
            "Part, gripper, and payload presence are unknown; verify them before continuing."
        ),
        "relay_recovery_pending_status": "LAN RELAY RECOVERY: operator verification is required.",
        "relay_recovery_waiting": "Recovery is waiting for readiness: {reason}",
        "relay_recovery_confirm_title": "Confirm Direct Sequence relay recovery",
        "relay_recovery_confirm": (
            "This will resubmit the interrupted Direct Sequence DO command once and allow the program to continue; "
            "later blocks may move the robot. Requested relay outputs were cleared. "
            "Physical relay contact state is not measured, and part, gripper, and payload presence are unknown. "
            "Verify the relay contacts and machine/part state before continuing. The runner will recheck its "
            "readiness gates. Continue?"
        ),
        "relay_recovery_accepted": (
            "Relay recovery resume accepted by the runner; waiting for Direct Sequence status."
        ),
        "relay_recovery_rejected": (
            "Relay recovery was not accepted. Check the Direct Sequence status and readiness before proceeding."
        ),
        "relay_recovery_no_longer_pending": (
            "Direct Sequence relay recovery is no longer pending; no resume request was sent."
        ),
        "home_group": "Home + Offset · selected axis or all axes",
        "home_description": "Seek limit → absolute target; RPM applies to offset.",
        "home_config": "Read Home Config",
        "home_offset": "Home + Offset",
        "home_offset_all": "Home + Offset ALL (J1, J2, J3)",
        "home_offset_all_tooltip": "Seek each configured limit, then move J1, J2, and J3 to their saved absolute targets using the displayed shared Offset RPM.",
        "home_target": "Target counts",
        "home_speed": "Offset RPM (shared for ALL)",
        "home_target_tooltip": "Absolute encoder target in counts, used after seeking the configured limit.",
        "home_speed_tooltip": "Offset-move speed in RPM. Home + Offset ALL applies the selected RPM to J1, J2, and J3. It does not change the drive's stored limit-seek HmSpeed.",
        "home_calibration_summary": (
            "Offsets J1 {j1} · J2 {j2} · J3 {j3} counts"
        ),
        "home_calibration_tooltip": (
            "Bundled calibration snapshot copied from saved tools/scara_kinematics.json "
            "(the external file is not loaded automatically). Home + Offset targets: "
            "J1 {j1}, J2 {j2}, J3 {j3} counts. Local profile seek RPM "
            "(not read from the drive): J1 {s1}, J2 {s2}, J3 {s3} RPM. "
            "Home + Offset leaves the drive's stored Home Speed unchanged. "
            "The Offset RPM field applies only to the offset move. J2 compensation {comp_state}: "
            "{comp_counts} J2 counts per {ref_counts} J1 counts."
        ),
        "reference_state_unknown": "Reference/coupling state unavailable.",
        "reference_state_summary": "Ref J1 {j1} · J2 {j2} · J3 {j3} | J2 comp {coupling}",
        "reference_state_tooltip": "Axis references: J1 {j1}, J2 {j2}, J3 {j3}. J2 compensation is {coupling}. Ratio: {comp_counts} J2 counts per {ref_counts} J1 counts.",
        "reference_state_unknown_tooltip": "Reference/coupling state unavailable. J2 compensation ratio: {comp_counts} J2 counts per {ref_counts} J1 counts.",
        "axis_referenced": "yes",
        "axis_not_referenced": "no",
        "coupling_active": "active",
        "coupling_waiting": "wait J1+J2",
        "coupling_disabled": "disabled",
        "calibration_enabled": "enabled",
        "calibration_disabled": "disabled",
        "home_confirm_title": "Confirm Home + Offset",
        "home_confirm": "J{axis}: seek the configured limit, then move to absolute encoder target {target} counts at {speed} RPM (acceleration {acceleration}). Stored drive homing speed remains unchanged. Continue?",
        "home_confirm_all_title": "Confirm Home + Offset ALL",
        "home_confirm_all": "J1: seek the configured limit, then move to {target1} counts; J2: seek the configured limit, then move to {target2} counts; J3: seek the configured limit, then move to {target3} counts. All offset moves use {speed} RPM and acceleration {acceleration}. Stored drive homing speeds remain unchanged. Continue with all three axes?",
        "enable_command_confirmed_on": "Enabled (command confirmed)",
        "enable_command_confirmed_off": "Disabled (command confirmed)",
        "enable_command_unknown": "Unknown / not confirmed",
        "enable_command_cached_stale": "Unknown / not confirmed · cached {state} · stale",
        "teach_state_mask_invalid": "Select one or more valid axes.",
        "teach_state_disconnected": "Connect to the direct PSoC controller first.",
        "teach_state_unarmed": "Enable Direct controls before changing drive state.",
        "teach_state_busy": "Wait for the current controller action to finish.",
        "teach_state_sequence": "Drive controls are unavailable while a sequence is active.",
        "teach_state_feedback": "Fresh feedback is unavailable for selected axis {axis}.",
        "teach_state_unknown": "Selected drive state is not confirmed.",
        "teach_state_hold_to_confirm": "Hold selected axes to confirm their drive state.",
        "teach_state_stopped": "Selected drives must be confirmed stopped before release.",
        "teach_state_hold_required": "Hold all three axes and wait for confirmation before releasing a drive.",
        "home_hold_required": "Home + Offset automatically confirms Teach HOLD for all three axes before Home. Jog requires confirmed HOLD.",
        "teach_state_not_enabled": "Selected drives are not all confirmed enabled.",
        "teach_drive_hold_accepted": "Hold request accepted; waiting for correlated DONE",
        "teach_drive_release_accepted": "Release request accepted; waiting for correlated DONE",
        "teach_drive_complete": "Drive state confirmed by correlated DONE",
        "home_config_idle": "Home config: not read (automatic)",
        "home_config_idle_tooltip": "No fresh Home Config is available. Home + Offset reads it and waits for a matching DONE before confirmation.",
        "home_config_waiting": "Home config: waiting for DONE",
        "home_config_waiting_tooltip": "Home Config read for J{axis} was accepted; waiting for the matching correlated DONE.",
        "home_config_required": "Read Home Config for this axis and wait for matching DONE before Home + Offset.",
        "home_config_budget_refused": "Home Config read refused: insufficient guarded FC04 response window; wait for service idle, then retry.",
        "home_config_done": "Home config J{axis}: valid",
        "home_config_done_tooltip": "Home Config DONE sequence {sequence} for J{axis}: HmDir {direction}; EndLimit {end_limit}; noLimit {no_limit}.",
        "home_config_invalid": "Home config J{axis}: invalid",
        "home_config_invalid_tooltip": "Home Config DONE sequence {sequence} for J{axis}, but its validity bit is clear.",
        "home_config_no_limit": "Home + Offset blocked: this axis uses noLimit homing; a physical limit switch is required.",
        "home_offset_cancelled_input": "Home + Offset canceled because its axis or motion parameters changed during Home Config read.",
        "home_offset_cancelled_safety": "Home + Offset canceled because safety telemetry or the control-enable state changed.",
        "home_config_other_axis": "Home config is for J{axis}; select J{axis}.",
        "home_config_other_axis_tooltip": "The latest fresh Home Config belongs to J{axis}, not the selected axis.",
        "direction_cw": "CW",
        "direction_ccw": "CCW",
        "config_on": "Enabled",
        "config_off": "Disabled",
        "home_offset_blocked": "Home + Offset blocked: enable controls and use fresh online-axis telemetry first.",
    },
    "th": {
        "connect": "เชื่อมต่อ · 192.168.1.100:502 · Unit 100",
        "disconnect": "ตัดการเชื่อมต่อ",
        "status_disconnected": "ตัดการเชื่อมต่อแล้ว",
        "status_connecting": "กำลังเชื่อมต่อ PSoC โดยตรง…",
        "status_disconnecting": "กำลังตัดการเชื่อมต่อ…",
        "status_connected": "เชื่อมต่อแล้ว · PSoC โดยตรง · Unit 100 · อายุเฟรม {age}",
        "status_error": "การเชื่อมต่อผิดพลาด: {message}",
        "connect_denied": "ปฏิเสธการเชื่อมต่อ: มอนิเตอร์ CODESYS ของ Studio ทำงานอยู่",
        "connect_denied_reason": "ปฏิเสธการเชื่อมต่อ: {reason}",
        "io_group": "ดิจิทัล I/O · ค่าอ่าน DI 16 ช่องและคำสั่ง DO จริง 4 ช่อง",
        "di_status_group": "ค่าอ่านอินพุตดิจิทัล · 16 ช่อง",
        "do_command_group": "คำสั่งเอาต์พุตดิจิทัล · ช่องจริง 4 ช่อง",
        "do_relay_sync": "ซิงก์การสื่อสารกับ LAN relay แล้ว (IR81.7=1); ไม่ได้อ่านสถานะหน้าสัมผัสจริง",
        "do_relay_unsynchronized": "การสื่อสารกับ LAN relay ยังไม่ซิงก์ (IR81.7=0); ไม่ทราบสถานะรีเลย์จริง และไม่ได้ยืนยันว่า OFF จึงบล็อกคำสั่ง DO",
        "do_relay_stale": "สถานะซิงก์ LAN relay เก่าหรือไม่มีข้อมูล จึงไม่ทราบสถานะรีเลย์จริงและบล็อกคำสั่ง DO",
        "analog_group": "อนาล็อก I/O · AO applied เป็นค่า DAC ไม่ใช่ค่าที่ขั้วจริง",
        "ina_group": "ค่ากระแสและบัสจาก INA226",
        "payload_estimate_group": "น้ำหนักชิ้นงานที่ประมาณได้",
        "payload_presence_unknown": "สถานะชิ้นงานเชิงตรรกะ: ไม่ทราบ · ไม่มีการยืนยันจากเซนเซอร์จริง",
        "payload_presence_present": "สถานะชิ้นงานเชิงตรรกะ: มีชิ้นงาน · ตั้งจากผลยกที่สัมพันธ์กันและจัดเป็น Good",
        "payload_presence_no_payload": "สถานะชิ้นงานเชิงตรรกะ: ไม่มีชิ้นงาน · ตั้งจากคำสั่งปล่อยที่ทำงานสำเร็จ",
        "payload_estimate_disconnected": "เชื่อมต่อคอนโทรลเลอร์เพื่อดูผลการยกล่าสุด",
        "payload_estimate_codesys": "โปรเจกต์ CODESYS หรือเฟิร์มแวร์ PSoC ที่เชื่อมต่อยังไม่รองรับการประมาณน้ำหนัก",
        "payload_estimate_unavailable": "ไม่มีข้อมูลการประมาณน้ำหนัก",
        "payload_estimate_idle": "ยังไม่มีคำขอประมาณน้ำหนัก",
        "payload_estimate_pending": "ส่งคำขอแล้ว กำลังรอการยก J3",
        "payload_estimate_collecting": "กำลังประมาณจากการยก J3…",
        "payload_estimate_waiting": "ยกเสร็จแล้ว กำลังยืนยันผล…",
        "payload_estimate_aborted": "การประเมินน้ำหนักถูกยกเลิก",
        "payload_estimate_short": "การยกจบก่อนเก็บตัวอย่างกระแสครบ",
        "payload_estimate_error": "ไม่สามารถคำนวณน้ำหนักได้",
        "payload_estimate_invalid": "ไม่มีผลประมาณน้ำหนักปัจจุบัน",
        "payload_estimate_value": "น้ำหนักที่ประมาณได้: {mass_g:.3f} g",
        "payload_estimate_last": "ผลชั่งล่าสุดที่สำเร็จ: {mass_g:.3f} g",
        "payload_offset_label": "ออฟเซ็ตน้ำหนัก CODESYS",
        "direct_payload_offset_label": "ออฟเซ็ตน้ำหนักสำหรับดีบัก",
        "payload_offset_apply": "ใช้ค่าออฟเซ็ต",
        "payload_offset_active": "ออฟเซ็ตบน PLC: {offset_g:+.3f} g",
        "payload_offset_controls": "ปิดการควบคุมใน Studio ก่อนแก้ออฟเซ็ต",
        "payload_offset_unavailable": "อ่านออฟเซ็ตจาก PLC ไม่ได้",
        "payload_offset_applied": "ยืนยันการเขียนออฟเซ็ตบน PLC แล้ว",
        "payload_offset_failed": "เขียนออฟเซ็ตไม่สำเร็จ: {reason}",
        "payload_estimate_raw": "ค่าดิบ: {mass_g:.3f} g · ออฟเซ็ต {offset_g:+.3f} g",
        "payload_estimate_offset_missing": "ค่าดิบ: {mass_g:.3f} g · อ่านออฟเซ็ตจาก PLC ไม่ได้",
        "payload_estimate_details": "รอบ {trial} · เซสชัน {session} · รุ่นโมเดล {model}",
        "payload_estimate_inference_runtime": "ระยะเวลาประมวลผลโมเดล: {duration_ms:.3f} ms",
        "payload_estimate_inference_runtime_unavailable": "ระยะเวลาประมวลผลโมเดล: ไม่มีข้อมูล",
        "payload_estimate_reason": "สาเหตุ: {value}",
        "payload_estimate_samples": "จำนวนตัวอย่าง: {value}",
        "payload_estimate_trial": "รอบ {value}",
        "payload_estimate_session": "เซสชัน {value}",
        "payload_estimate_tag": "แท็ก {value}",
        "payload_estimate_motion": "ลำดับการเคลื่อนที่ {value}",
        "payload_estimate_boot": "บูต {value}",
        "payload_estimate_model": "รุ่นโมเดล {value}",
        "axis_group": "ฟีดแบ็กไดรฟ์ · แสดงเป็น counts เท่านั้น",
        "digital_header": ("ชื่อ DO", "", "", "", "ภาพคำสั่ง DO", "ON", "OFF", "ผล", "สถานะฮาร์ดแวร์"),
        "di_header": ("ช่อง DI", "สถานะอินพุต", "ความสดข้อมูล", "อายุข้อมูลอินพุต"),
        "do_result_pending": "กำลังส่งคำสั่ง",
        "do_result_acknowledged": "ยืนยันการเขียนแล้ว",
        "do_result_error": "ผิดพลาด",
        "do_result_cancelled": "ยกเลิกโดย STOP",
        "do_result_disconnected": "ยกเลิกก่อนส่งเพราะตัดการเชื่อมต่อ",
        "do_result_unknown": "ไม่ทราบผล · หลุดการเชื่อมต่อ",
        "hardware_status": "เสียหาย",
        "hardware_status_tooltip": "ทำเครื่องหมายเสียตามรายงานของผู้ใช้ เป็นหมายเหตุเฉพาะในหน้าจอ ไม่ใช่ข้อมูลจาก PLC และปิดการควบคุม DO ไว้",
        "hardware_status_normal": "ปกติ",
        "hardware_status_normal_tooltip": "ทำเครื่องหมายปกติตามรายงานของผู้ใช้ เป็นหมายเหตุเฉพาะในหน้าจอ ไม่ใช่ข้อมูลจาก PLC",
        "hardware_status_edit_blocked": "ตัดการเชื่อมต่อก่อนแก้ไขสถานะฮาร์ดแวร์",
        "do_channel_tooltip": "ช่อง DO {channel}{name}",
        "analog_header": ("ช่อง", "AI raw", "AI engineering", "คุณภาพ AI", "อายุ AI", "คำสั่ง AO", "AO applied", "คุณภาพ AO", "อายุ AO", "ค่า AO", "ใช้ค่า"),
        "analog_details_tooltip": "ซ่อนคอลัมน์ข้อมูลดิบ AI และอายุข้อมูลเพื่อแสดงตัวควบคุม AO ในแต่ละแถว อายุ AO ไม่มีใน telemetry จึงแสดงว่าไม่มีข้อมูล",
        "ao_apply": "ใช้ค่า",
        "ao_input_tooltip": "ค่าเตรียมเขียนคำสั่ง AO{channel} หน่วย {unit} การรีเฟรชจะเปลี่ยนเฉพาะค่าอ่านกลับ ไม่เปลี่ยนค่านี้",
        "ao_apply_tooltip": "ใช้คำสั่ง AO{channel} เมื่อเปิดใช้ตัวควบคุม Direct แล้ว",
        "ina_header": ("ช่อง", "กระแส (µA)", "บัส (mV)", "กำลัง (µW)", "คุณภาพ", "Mask", "อายุ"),
        "axis_header": ("แกน", "ตำแหน่ง actual (counts)", "สถานะ Drive F1", "อายุสถานะ", "สถานะคำสั่ง Enable"),
        "axis_status_tooltip": "รหัสสถานะ Drive F1 ไม่ใช่บิต Enable ยืนยันได้เฉพาะรหัส 0x0001 ว่า Stopped; ค่าอื่นแสดงเป็นรหัสดิบ",
        "stopped_state": "หยุด",
        "drive_status_value": "สถานะไดรฟ์ 0x{value:04X}",
        "tab_digital": "ดิจิทัล I/O",
        "tab_analog": "อนาล็อก I/O",
        "tab_drives": "ไดรฟ์",
        "tab_diagnostics": "วินิจฉัย",
        "tab_trends": "กราฟแนวโน้ม",
        "tab_home_speed": "ความเร็ว Home",
        "home_speed_title": "ความเร็ว Home ของ PSoC โดยตรง",
        "home_speed_axis": "แกน",
        "home_speed_requested": "ความเร็ว Home ที่ร้องขอ (RPM)",
        "home_speed_help": "เป็นค่า RPM ที่ร้องขอเท่านั้น ค่าเริ่มต้นไม่ได้อ่านจากไดรฟ์ DONE ที่ตรงกันยืนยันการเขียนแต่ละครั้ง แต่ไม่มีข้อมูลอ่านกลับตัวเลข Home Speed",
        "home_speed_write": "เขียน HmSpeed (ไม่เคลื่อนที่)",
        "home_speed_confirm_title": "ยืนยันการเขียน Home Speed",
        "home_speed_confirm": "เขียน HmSpeed ตามลำดับ: J1 {j1} RPM, J2 {j2} RPM, J3 {j3} RPM แต่ละแกนจะอ่าน Home Config และรอ DONE ที่ตรงกันก่อน จากนั้นเขียน RPM ที่ร้องขอและรอ DONE ที่ตรงกัน การทำงานนี้ไม่ส่งคำสั่ง Home หรือคำสั่งเคลื่อนที่ ค่านี้เป็นค่าที่ร้องขอ ไม่ใช่ข้อมูลอ่านกลับตัวเลข ดำเนินการต่อหรือไม่?",
        "home_speed_unconfirmed": "ยังไม่ยืนยันค่านี้",
        "home_speed_waiting_config": "J{axis}: รอ DONE ของ Home Config ที่ตรงกัน",
        "home_speed_waiting_write": "J{axis}: รอ DONE ของ Home Speed ที่ตรงกัน",
        "home_speed_confirmed": "ยืนยันการเขียนด้วย DONE ที่ตรงกันใน session นี้ · ร้องขอ {rpm} RPM",
        "home_speed_failed": "ยังไม่ยืนยันการเขียน · {reason}",
        "home_speed_flow_complete": "ยืนยันการเขียนค่าที่ร้องขอของ J1, J2 และ J3 ด้วย DONE ที่ตรงกันแล้ว ไม่มีข้อมูลอ่านกลับตัวเลขจากไดรฟ์",
        "home_speed_flow_stopped": "หยุดลำดับ Home Speed แล้ว เฉพาะแกนที่ระบุว่ายืนยันมี DONE ที่ตรงกันใน session นี้",
        "home_speed_blocked": "บล็อกการเขียน Home Speed: เปิดใช้ Direct PSoC และใช้ข้อมูลแกนที่หยุดและเป็นปัจจุบันก่อน",
        "home_speed_cancelled": "ยกเลิกลำดับ Home Speed: {reason}",
        "home_speed_local_profile": "RPM ค้นหาลิมิตจากโปรไฟล์ในเครื่อง (ไม่ใช่ข้อมูลอ่านกลับจากไดรฟ์)",
        "ao_write_group": "คำสั่งเอาต์พุตอนาล็อก",
        "rtu_group": "วินิจฉัย RTU PSoC↔MKS · อ่านอย่างเดียว",
        "motion_readout": "สถานะ PSoC · state IR97={state} ({state_name}) · fault IR98=0x{fault}{detail}{stale}",
        "motion_states": ("ว่าง", "กำลังส่ง", "กำลังทำงาน", "เสร็จแล้ว", "Fault", "กำลังหยุด"),
        "motion_tooltip": "อ่านอย่างเดียวจาก PSoC Unit-100 FC04: IR97 motion state, IR98 motion fault",
        "motion_fault_none": " · ไม่มี motion fault",
        "motion_fault_invalid": " · คำสั่งไม่ถูกต้อง",
        "motion_fault_rtu": " · RTU error",
        "motion_fault_timeout": " · timeout",
        "motion_fault_unknown": " · บิต fault ที่ไม่รู้จัก 0x{bits:04X}",
        "motion_stale": " · ข้อมูลเก่า",
        "cached_stale_suffix": " · แคช · ข้อมูลเก่า",
        "rtu_readout": "PSoC↔MKS RS-485 · requests {requests} · สำเร็จ {success} · timeout ไม่พบคำตอบ {empty} · เฟรมไม่ถูกต้อง {invalid} · RX ล่าสุด {rx_length} B · ผลล่าสุด {result_code} ({result_name}){stale}",
        "rtu_tooltip": "วินิจฉัย RTU ระหว่าง PSoC กับ MKS แบบอ่านอย่างเดียวจาก FC04 snapshot Unit 100 ชุดเดิมที่ IR114..IR119 ไม่ใช่สถิติ TCP ระหว่าง Studio กับ PSoC counter เป็น unsigned 16 บิตและวนกลับได้ จึงแสดง 65535 เป็นค่าจริง ไม่ใช่ไม่มีข้อมูล ผลล่าสุดอาจถูกเขียนทับโดย background poll ให้เปรียบเทียบ counter ตามเวลา ไม่มีการส่ง request เพิ่ม",
        "rtu_result_names": ("ไม่มีผล", "สำเร็จ", "timeout ไม่พบคำตอบ", "เฟรมไม่ถูกต้อง", "ส่ง TX timeout"),
        "rtu_stale": " · ข้อมูลเก่า",
        "arm_fault_blocked": "เปิดใช้ตัวควบคุมไม่ได้ · PSoC มี motion fault ค้างอยู่",
        "arm_state_blocked": "เปิดใช้ตัวควบคุมไม่ได้ · สถานะ PSoC ไม่ใช่ idle/done",
        "arm_telemetry_unavailable": "เปิดใช้ตัวควบคุมไม่ได้ · ไม่มีข้อมูล motion state/fault ของ PSoC",
        "arm_ao_unavailable": "เปิดใช้ตัวควบคุมไม่ได้ · รออ่าน AO command mirror ทั้ง 4 ค่าใหม่จาก FC03 ก่อน",
        "unknown": "ไม่ทราบ",
        "unknown_quality": "ไม่ทราบ / —",
        "unavailable": "—",
        "mirror": "ค่า mirror",
        "cached": "แคช",
        "not_provided": "ไม่มีข้อมูลอายุ",
        "valid": "ใช้ได้",
        "invalid": "ใช้ไม่ได้",
        "stale": "เก่า",
        "overrange": "เกินช่วง",
        "calibrated": "คาลิเบรตแล้ว",
        "uncalibrated": "ยังไม่คาลิเบรต",
        "digital_on": "เปิด",
        "digital_off": "ปิด",
        "controls": "ตัวควบคุมทดสอบทางกายภาพ",
        "arm": "เปิดใช้ตัวควบคุม",
        "disarm": "ปิดใช้ตัวควบคุม",
        "arm_confirmation_title": "เปิดใช้ตัวควบคุมทางกายภาพหรือไม่?",
        "arm_confirmation": "ยืนยันว่าหยุด CODESYS และแหล่งส่งคำสั่งอื่นทั้งหมดแล้ว จากนั้นเปิดใช้ตัวควบคุม PSoC โดยตรงหรือไม่?",
        "arm_blocked": "เปิดใช้ตัวควบคุมไม่ได้ · ไม่มีการเชื่อมต่อหรือข้อมูล motion/AO ที่สดและปลอดภัย",
        "enable_action_failed": "เปิดใช้ตัวควบคุมไม่สำเร็จ: {message}",
        "disable_action_failed": "ปิดใช้ตัวควบคุมไม่สำเร็จ: {message}",
        "reset_fault": "รีเซ็ต Fault ของ PSoC",
        "reset_fault_confirmation_title": "รีเซ็ต motion fault ของ PSoC หรือไม่?",
        "reset_fault_confirmation": "ยืนยันว่าหยุด CODESYS และแหล่งส่งคำสั่งอื่นทั้งหมดแล้ว การรีเซ็ตนี้ล้างเฉพาะ motion-fault latch ของ PSoC โดยไม่สั่งให้หุ่นยนต์เคลื่อนที่เองและไม่ล้าง alarm ของไดรฟ์ MKS อย่างไรก็ตาม MOVE_J ครั้งถัดไปอาจ enable แกนที่เลือกอีกครั้ง (F3=1) ก่อนเริ่มเคลื่อนที่ ดำเนินการต่อหรือไม่?",
        "cached_stale": "แคช · ข้อมูลเก่า",
        "arm_status": "ปิดใช้ตัวควบคุมแล้ว",
        "armed_status": "เปิดใช้ตัวควบคุมแล้ว · ทดสอบทางกายภาพ",
        "motion": "คำสั่งไดรฟ์",
        "axis": "แกน",
        "step": "ระยะ Jog (counts)",
        "speed": "ความเร็ว (RPM)",
        "acceleration": "ความเร่ง",
        "enable": "Enable แกน",
        "disable": "Disable แกน",
        "jog_plus": "Jog +",
        "jog_minus": "Jog −",
        "jog_step_limit_error": "ระยะ Jog ต้องอยู่ที่ 1..{max} encoder counts",
        "stop": "หยุดทุกแกน",
        "do_on": "ON",
        "do_off": "OFF",
        "ao_channel": "ช่อง AO",
        "ao_value": "คำสั่ง AO",
        "write_ao": "เขียน AO",
        "state": "สถานะ Service",
        "enabled": "watchdog เปิดใช้งาน",
        "disabled": "มอนิเตอร์อย่างเดียว",
        "busy": "กำลังทำงาน",
        "idle": "ว่าง",
        "drive_enabled_short": "WDG เปิด",
        "drive_disabled_short": "มอนิเตอร์",
        "drive_busy_short": "ทำงาน",
        "drive_idle_short": "ว่าง",
        "command_status": "สถานะคำสั่ง",
        "pending": "รอดำเนินการ",
        "action_denied": "บล็อกการเขียน: ยืนยันว่าหยุดแหล่งส่งคำสั่งอื่นแล้วเปิดใช้ตัวควบคุมก่อน",
        "do_damaged_blocked": "DO{channel} มีรายงานว่าเสีย จึงบล็อกคำสั่ง",
        "stop_sent": "ส่ง STOP ทุกแกนไว้ลำดับสูงสุดแล้ว",
        "stop_outcome_pending": "STOP/การปิดใช้ตัวควบคุมกำลังรอผลหรือยังไม่ทราบผล ปุ่มนี้จะไม่ส่ง STOP ซ้ำ",
        "relay_recovery_button": "ตรวจสอบรีเลย์และทำ Direct Sequence ต่อ",
        "relay_recovery_status": (
            "{message}\nล้างคำขอเอาต์พุตรีเลย์ก่อนหน้าแล้ว ไม่มีการอ่านสถานะหน้าสัมผัส LAN relay จริง "
            "ไม่ทราบว่ามีชิ้นงาน กริปเปอร์ หรือ payload อยู่หรือไม่ โปรดตรวจสอบก่อนดำเนินการต่อ"
        ),
        "relay_recovery_pending_status": "LAN RELAY RECOVERY: ต้องให้ผู้ปฏิบัติงานตรวจสอบ",
        "relay_recovery_waiting": "กำลังรอเงื่อนไขความพร้อม: {reason}",
        "relay_recovery_confirm_title": "ยืนยันการกู้คืน LAN relay ของ Direct Sequence",
        "relay_recovery_confirm": (
            "คำสั่งนี้จะส่งคำสั่ง DO ของ Direct Sequence ที่ถูกขัดจังหวะซ้ำหนึ่งครั้งและทำให้โปรแกรมทำงานต่อ ซึ่งบล็อกถัดไปอาจสั่งให้หุ่นยนต์เคลื่อนที่ "
            "ล้างคำขอเอาต์พุตรีเลย์ก่อนหน้าแล้ว "
            "ไม่มีการอ่านสถานะหน้าสัมผัสรีเลย์จริง และไม่ทราบสถานะชิ้นงาน กริปเปอร์ และ payload "
            "โปรดตรวจสอบหน้าสัมผัสรีเลย์และสภาพเครื่อง/ชิ้นงานก่อนดำเนินการต่อ ตัว runner จะตรวจสอบเงื่อนไขความพร้อมอีกครั้ง ดำเนินการต่อหรือไม่?"
        ),
        "relay_recovery_accepted": (
            "runner รับคำขอทำ Direct Sequence ต่อหลังตรวจสอบ LAN relay แล้ว กำลังรอสถานะจาก Direct Sequence"
        ),
        "relay_recovery_rejected": (
            "ไม่รับคำขอกู้คืนรีเลย์ โปรดตรวจสอบสถานะและเงื่อนไขความพร้อมของ Direct Sequence ก่อนดำเนินการต่อ"
        ),
        "relay_recovery_no_longer_pending": (
            "ไม่มีการส่งคำขอ เพราะไม่มีการกู้คืนรีเลย์ของ Direct Sequence ที่รอดำเนินการแล้ว"
        ),
        "home_group": "Home + Offset · แกนที่เลือกหรือทุกแกน",
        "home_description": "ค้นหาลิมิต → ไปยังเป้าหมาย absolute; RPM ใช้กับ offset",
        "home_config": "อ่าน Home Config",
        "home_offset": "Home + Offset",
        "home_offset_all": "Home + Offset ALL (J1, J2, J3)",
        "home_offset_all_tooltip": "ค้นหาลิมิตของแต่ละแกน แล้วเคลื่อน J1, J2 และ J3 ไปยังเป้าหมาย absolute ที่บันทึกไว้ โดยใช้ Offset RPM ร่วมตามที่แสดง",
        "home_target": "เป้าหมาย counts",
        "home_speed": "Offset RPM (ใช้ร่วมทุกแกน)",
        "home_target_tooltip": "เป้าหมาย encoder แบบ absolute หน่วย counts ใช้หลังจากค้นหาลิมิตที่ตั้งค่าไว้",
        "home_speed_tooltip": "ความเร็วการเคลื่อนที่ offset หน่วย RPM โดย Home + Offset ALL จะใช้ค่า RPM นี้กับ J1, J2 และ J3 และไม่เปลี่ยนค่า limit-seek HmSpeed ที่บันทึกในไดรฟ์",
        "home_calibration_summary": (
            "Offsets J1 {j1} · J2 {j2} · J3 {j3} counts"
        ),
        "home_calibration_tooltip": (
            "snapshot calibration ที่ฝังไว้จากไฟล์ที่บันทึก tools/scara_kinematics.json "
            "(ไม่มีการโหลดไฟล์ภายนอกอัตโนมัติ) เป้าหมาย Home + Offset: "
            "J1 {j1}, J2 {j2}, J3 {j3} counts. RPM ค้นหาลิมิตจากโปรไฟล์ในเครื่อง "
            "(ไม่ได้อ่านจากไดรฟ์): "
            "J1 {s1}, J2 {s2}, J3 {s3}. Home + Offset ไม่เปลี่ยนค่า Home Speed ที่เก็บในไดรฟ์. "
            "ช่อง Offset RPM ใช้เฉพาะกับการเคลื่อนที่ offset. การชดเชย J2 {comp_state}: "
            "{comp_counts} counts ของ J2 ต่อ {ref_counts} counts ของ J1."
        ),
        "reference_state_unknown": "ไม่มีข้อมูลสถานะ reference/compensation",
        "reference_state_summary": "Ref J1 {j1} · J2 {j2} · J3 {j3} | J2 comp {coupling}",
        "reference_state_tooltip": "สถานะ reference: J1 {j1}, J2 {j2}, J3 {j3}; การชดเชย J2 {coupling}; อัตราส่วน {comp_counts} counts ของ J2 ต่อ {ref_counts} counts ของ J1",
        "reference_state_unknown_tooltip": "ไม่มีข้อมูลสถานะ reference/coupling; อัตราส่วนชดเชย J2 คือ {comp_counts} counts ของ J2 ต่อ {ref_counts} counts ของ J1",
        "axis_referenced": "แล้ว",
        "axis_not_referenced": "ยัง",
        "coupling_active": "ทำงาน",
        "coupling_waiting": "รอ J1+J2",
        "coupling_disabled": "ปิด",
        "calibration_enabled": "เปิดใช้",
        "calibration_disabled": "ปิดใช้",
        "home_confirm_title": "ยืนยัน Home + Offset",
        "home_confirm": "J{axis}: ค้นหาลิมิตที่ตั้งค่าไว้ แล้วเคลื่อนไปยังเป้าหมาย encoder absolute {target} counts ที่ {speed} RPM (ความเร่ง {acceleration}) ความเร็ว Home ที่บันทึกในไดรฟ์จะไม่เปลี่ยน ดำเนินการต่อหรือไม่?",
        "home_confirm_all_title": "ยืนยัน Home + Offset ALL",
        "home_confirm_all": "J1: ค้นหาลิมิตที่ตั้งค่าไว้ แล้วเคลื่อนไป {target1} counts; J2: ค้นหาลิมิตที่ตั้งค่าไว้ แล้วเคลื่อนไป {target2} counts; J3: ค้นหาลิมิตที่ตั้งค่าไว้ แล้วเคลื่อนไป {target3} counts ทุกแกนใช้ Offset RPM {speed} ร่วมกันและความเร่ง {acceleration} ความเร็ว Home ที่บันทึกในไดรฟ์จะไม่เปลี่ยน ดำเนินการทั้งสามแกนหรือไม่?",
        "enable_command_confirmed_on": "ยืนยันคำสั่ง Enable แล้ว",
        "enable_command_confirmed_off": "ยืนยันคำสั่ง Disable แล้ว",
        "enable_command_unknown": "ไม่ทราบ / ยังไม่ยืนยัน",
        "enable_command_cached_stale": "ไม่ทราบ / ยังไม่ยืนยัน · แคช {state} · ข้อมูลเก่า",
        "teach_state_mask_invalid": "เลือกอย่างน้อยหนึ่งแกนที่ถูกต้อง",
        "teach_state_disconnected": "เชื่อมต่อกับตัวควบคุม PSoC โดยตรงก่อน",
        "teach_state_unarmed": "เปิดใช้งาน Direct controls ก่อนเปลี่ยนสถานะไดรฟ์",
        "teach_state_busy": "รอให้คำสั่งควบคุมปัจจุบันเสร็จสิ้น",
        "teach_state_sequence": "ไม่สามารถควบคุมไดรฟ์ขณะลำดับงานกำลังทำงาน",
        "teach_state_feedback": "ไม่มีข้อมูลป้อนกลับใหม่สำหรับแกน {axis}",
        "teach_state_unknown": "ยังไม่ยืนยันสถานะของไดรฟ์ที่เลือก",
        "teach_state_hold_to_confirm": "ยึดแกนที่เลือกเพื่อยืนยันสถานะไดรฟ์",
        "teach_state_stopped": "ต้องยืนยันว่าไดรฟ์ที่เลือกหยุดแล้วก่อนคลาย",
        "teach_state_hold_required": "ยึดทั้งสามแกนและรอการยืนยันก่อนคลายไดรฟ์",
        "home_hold_required": "Home + Offset จะสั่ง Teach HOLD ทั้งสามแกนและรอยืนยันก่อน Home ส่วน Jog ต้องรอ HOLD ยืนยันแล้ว",
        "teach_state_not_enabled": "ยังไม่ยืนยันว่าไดรฟ์ที่เลือกเปิดใช้งานครบ",
        "teach_drive_hold_accepted": "รับคำสั่งยึดแล้ว กำลังรอ DONE ที่สัมพันธ์กัน",
        "teach_drive_release_accepted": "รับคำสั่งคลายแล้ว กำลังรอ DONE ที่สัมพันธ์กัน",
        "teach_drive_complete": "ยืนยันสถานะไดรฟ์ด้วย DONE ที่สัมพันธ์กันแล้ว",
        "home_config_idle": "Home config: ยังไม่อ่าน (อัตโนมัติ)",
        "home_config_idle_tooltip": "ยังไม่มี Home Config ชุดใหม่ Home + Offset จะอ่านและรอ DONE ที่ตรงกันก่อนแสดงหน้าต่างยืนยัน",
        "home_config_waiting": "Home config: รอ DONE",
        "home_config_waiting_tooltip": "รับคำขออ่าน Home Config ของ J{axis} แล้ว กำลังรอ DONE ที่ตรงกัน",
        "home_config_required": "อ่าน Home Config ของแกนนี้และรอ DONE ที่ตรงกันก่อนใช้ Home + Offset",
        "home_config_budget_refused": "ปฏิเสธการอ่าน Home Config: ไม่มีช่วงเวลาตอบกลับ FC04 ที่ได้รับการป้องกันเพียงพอ รอให้ Service ว่างแล้วลองอีกครั้ง",
        "home_config_done": "Home config J{axis}: ถูกต้อง",
        "home_config_done_tooltip": "Home Config DONE ลำดับ {sequence} ของ J{axis}: HmDir {direction}; EndLimit {end_limit}; noLimit {no_limit}",
        "home_config_invalid": "Home config J{axis}: ไม่ถูกต้อง",
        "home_config_invalid_tooltip": "Home Config DONE ลำดับ {sequence} ของ J{axis} แต่บิต validity ไม่ถูกตั้ง",
        "home_config_no_limit": "บล็อก Home + Offset: แกนนี้ตั้งค่า noLimit; ต้องใช้ลิมิตสวิตช์จริง",
        "home_offset_cancelled_input": "ยกเลิก Home + Offset เพราะแกนหรือค่าการเคลื่อนที่เปลี่ยนระหว่างอ่าน Home Config",
        "home_offset_cancelled_safety": "ยกเลิก Home + Offset เพราะข้อมูลความปลอดภัยหรือสถานะเปิดใช้ตัวควบคุมเปลี่ยน",
        "home_config_other_axis": "Home config เป็นของ J{axis}; เลือก J{axis}",
        "home_config_other_axis_tooltip": "Home Config ชุดใหม่เป็นของ J{axis} ไม่ใช่แกนที่เลือกอยู่",
        "direction_cw": "CW (ตามเข็มนาฬิกา)",
        "direction_ccw": "CCW (ทวนเข็มนาฬิกา)",
        "config_on": "เปิดใช้",
        "config_off": "ปิดใช้",
        "home_offset_blocked": "บล็อก Home + Offset: ต้องเปิดใช้ตัวควบคุมและใช้ข้อมูลแกนออนไลน์ที่เป็นปัจจุบัน",
    },
}


def _signed32(high: int, low: int) -> int:
    value = ((int(high) & 0xFFFF) << 16) | (int(low) & 0xFFFF)
    return value - 0x1_0000_0000 if value & 0x8000_0000 else value


def _home_config_ack_sequence(message) -> int | None:
    text = str(message).strip()
    match = re.search(r"\bsequence\s+(\d+)\b", text, re.IGNORECASE)
    candidate = match.group(1) if match else text
    try:
        sequence = int(candidate)
    except (TypeError, ValueError):
        return None
    return sequence if 0 <= sequence <= 0xFFFF else None


def _home_config_ack_message(message) -> str:
    prefix = "Home Config command accepted; waiting for matching DONE"
    sequence = _home_config_ack_sequence(message)
    return f"{prefix} (sequence {sequence})" if sequence is not None else prefix


def _home_speed_ack_message(message) -> str:
    sequence = _home_config_ack_sequence(message)
    return (
        f"Home speed command accepted; sequence {sequence}"
        if sequence is not None else
        "Home speed command accepted without a valid sequence"
    )


def _u32(high: int, low: int) -> int:
    return ((int(high) & 0xFFFF) << 16) | (int(low) & 0xFFFF)


def _quality(
    status: int, age_ms: int | None, language: str, *, max_age_ms: int = CHANNEL_SAMPLE_MAX_AGE_MS,
) -> tuple[str, bool]:
    text = _TEXT[language]
    if status == UNKNOWN_WORD or age_ms is None:
        return text["unknown"], False
    parts = [text["valid"] if status & STATUS_VALID else text["invalid"]]
    if status & STATUS_OVERRANGE:
        parts.append(text["overrange"])
    parts.append(text["calibrated"] if status & STATUS_CALIBRATED else text["uncalibrated"])
    if status & STATUS_STALE or age_ms >= max_age_ms:
        parts.append(text["stale"])
    fresh = bool(status & STATUS_VALID) and not bool(status & STATUS_STALE) and age_ms < max_age_ms
    return " / ".join(parts), fresh


def _table(headers: tuple[str, ...], row_count: int, parent: QWidget) -> QTableWidget:
    table = QTableWidget(row_count, len(headers), parent)
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setAlternatingRowColors(True)
    table.horizontalHeader().setStretchLastSection(False)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
    table.setWordWrap(False)
    table.setMinimumHeight(0)
    return table


def _set_row(
    table: QTableWidget,
    row: int,
    values: tuple[object, ...],
    *,
    right_columns: tuple[int, ...] = (),
    centered_columns: tuple[int, ...] = (),
) -> None:
    for column, value in enumerate(values):
        item = QTableWidgetItem(str(value))
        alignment = Qt.AlignmentFlag.AlignVCenter
        if column in right_columns:
            alignment |= Qt.AlignmentFlag.AlignRight
        elif column in centered_columns:
            alignment |= Qt.AlignmentFlag.AlignHCenter
        else:
            alignment |= Qt.AlignmentFlag.AlignLeft
        item.setTextAlignment(alignment)
        table.setItem(row, column, item)


def _default_client_factory():
    return DirectPsocClient(HOST, port=PORT, unit_id=UNIT_ID, timeout_s=SOCKET_TIMEOUT_S)


def _default_service_factory(client):
    return DirectPsocAsyncService(client)


def _control_frame_matches_snapshot(snapshot, frame) -> bool:
    """Validate that an immutable OPC UA control frame is this exact snapshot."""
    if snapshot is None or frame is None:
        return False
    try:
        raw_words = tuple(frame.raw_words)
        raw_time = frame.raw_received_monotonic_s
        snapshot_words = tuple(snapshot.words)
        snapshot_time = snapshot.received_monotonic_s
        receive_times = tuple(snapshot.input_word_received_monotonic_s)
    except (AttributeError, TypeError, ValueError):
        return False
    return bool(
        len(snapshot_words) == DIRECT_INPUT_WORDS
        and raw_words == snapshot_words
        and type(raw_time) in (int, float)
        and math.isfinite(raw_time)
        and type(snapshot_time) in (int, float)
        and math.isfinite(snapshot_time)
        and raw_time == snapshot_time
        and len(receive_times) == DIRECT_INPUT_WORDS
        and all(received == raw_time for received in receive_times)
    )


class _HardwareStatusComboBox(QComboBox):
    """Paint a clear dropdown affordance across native and offscreen Qt styles."""

    _ARROW_WIDTH = 22

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        center_x = self.width() - self._ARROW_WIDTH / 2
        center_y = self.height() / 2
        triangle = QPolygonF((
            QPointF(center_x - 4, center_y - 2),
            QPointF(center_x + 4, center_y - 2),
            QPointF(center_x, center_y + 2),
        ))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["secondary_text"]))
        painter.drawPolygon(triangle)
        painter.end()


class _CompactStatusLabel(QLabel):
    """Keep full status text accessible while showing an elided compact line."""

    def __init__(self, parent: QWidget | None = None) -> None:
        self._full_text = ""
        self._compact_text = ""
        self._compact_display = False
        super().__init__(parent)
        self._expanded_font = QFont(self.font())
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def text(self) -> str:
        # Callers and diagnostics should get the complete status, even when the
        # visible embedded row has to elide it to fit.
        return self._full_text

    def setText(self, text: str) -> None:
        self._full_text = str(text)
        self._compact_text = self._full_text
        self.setToolTip(self._full_text)
        self.setAccessibleDescription(self._full_text)
        self._refresh_visible_text()

    def set_compact_text(self, text: str) -> None:
        self._compact_text = str(text)
        self._refresh_visible_text()

    def set_compact_display(self, enabled: bool) -> None:
        self._compact_display = bool(enabled)
        self.setWordWrap(not self._compact_display)
        if self._compact_display:
            font = QFont(self._expanded_font)
            font.setPointSize(9)
            self.setFont(font)
        else:
            self.setFont(self._expanded_font)
        self._refresh_visible_text()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh_visible_text()

    def _refresh_visible_text(self) -> None:
        visible_text = self._full_text
        if self._compact_display:
            available_width = max(0, self.contentsRect().width() - 6)
            visible_text = self.fontMetrics().elidedText(
                self._compact_text,
                Qt.TextElideMode.ElideRight,
                available_width,
            )
        QLabel.setText(self, visible_text)


class _DirectPsocEventLoop(QObject):
    """Worker-thread Qt bridge for readiness-driven direct Modbus service."""

    def __init__(self, worker, client, service):
        super().__init__()
        self.worker = worker
        self.client = client
        self.service = service
        self.loop = QEventLoop(self)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._on_timer)
        self._notifiers: dict[str, QSocketNotifier] = {}
        self._last_snapshot = None
        self._last_snapshot_emit_s = 0.0
        self._snapshot_timer = QTimer(self)
        self._snapshot_timer.setSingleShot(True)
        self._snapshot_timer.timeout.connect(self._emit_latest_snapshot)
        self._last_drive_state = None
        self._last_enable_state = None
        self._last_home_config_state = object()
        self._last_home_config_cache_state = object()
        self._last_reference_mask = _MISSING
        self._may_have_issued = False
        self._shutdown_stage = ""
        self._closed = False
        self._progress_active = False
        worker._action_wakeup.connect(self._on_wake, Qt.ConnectionType.QueuedConnection)
        worker._disconnect_wakeup.connect(self._on_disconnect, Qt.ConnectionType.QueuedConnection)

    def run(self) -> None:
        QTimer.singleShot(0, self._progress)
        self.loop.exec()

    def _on_wake(self) -> None:
        self._progress()

    def _on_timer(self) -> None:
        self._progress()

    def _on_socket_ready(self, *_args) -> None:
        self._progress(io_ready=True)

    def _on_disconnect(self) -> None:
        self._progress()

    def _start_shutdown(self) -> None:
        if self._shutdown_stage or self._closed:
            return
        self._shutdown_stage = "stop"
        should_stop = bool(
            self._known_map6()
            and (self.service.enabled or self.service.busy or self._may_have_issued)
        )
        if should_stop and self.service.client.connected:
            if self.service.queue_action("stop", token="__disconnect_stop__"):
                return
        self._queue_shutdown_disarm_or_close()

    def _queue_shutdown_disarm_or_close(self) -> None:
        if self.service.client.connected and (
            self.service.enabled or getattr(self.service, "_keepalive_mode", "") == "fc04"
        ):
            self._shutdown_stage = "disarm"
            if self.service.queue_action("disarm", token="__disconnect_disarm__"):
                return
        self._finish()

    def _known_map6(self) -> bool:
        return bool(self.service.snapshot is not None and self.service.snapshot.map_supported)

    def _drain_actions(self) -> None:
        while True:
            action = self.worker._take_action()
            if action is None:
                return
            kind, args, token = action
            if kind in {"arm", "submit", "move_counts", "write_do", "write_do_group", "write_ao", "reset_fault", "home_offset_all", "stop", "disarm", "teach_drive_state"}:
                self._may_have_issued = True
            if kind == "teach_drive_state":
                enabled, axis_mask = args
                command = "enable" if enabled else "disable"
                accepted = self.service.queue_action(
                    "submit", command, axis_mask=axis_mask, token=token
                )
            else:
                accepted = self.service.queue_action(kind, *args, token=token)
            if not accepted:
                self.worker.action_finished.emit(token, False, "Direct service is disconnected or action queue is full")

    def _progress(self, *, io_ready: bool = False) -> None:
        if self._closed or self._progress_active:
            return
        self._progress_active = True
        try:
            if self.worker._disconnected() and not self._shutdown_stage:
                self._start_shutdown()
            self._drain_actions()
            self.service.advance(now=time.monotonic(), io_ready=io_ready)
            self._process_events()
            if not self.client.connected:
                self._finish()
                return
            self._update_notifiers()
            self._schedule_timer()
        except Exception as exc:
            try:
                self.worker.status_changed.emit(f"Direct service failed: {exc}")
            finally:
                self._finish()
        finally:
            self._progress_active = False

    def _update_notifiers(self) -> None:
        fd = self.service.fileno
        if fd < 0:
            for notifier in self._notifiers.values():
                notifier.setEnabled(False)
                notifier.deleteLater()
            self._notifiers.clear()
            return
        interest = self.service.pending_io_interest
        for direction, kind in (("read", QSocketNotifier.Type.Read), ("write", QSocketNotifier.Type.Write)):
            notifier = self._notifiers.get(direction)
            if direction not in interest:
                if notifier is not None:
                    notifier.setEnabled(False)
                    notifier.deleteLater()
                    del self._notifiers[direction]
                continue
            if notifier is None:
                notifier = QSocketNotifier(fd, kind, self)
                notifier.activated.connect(self._on_socket_ready)
                self._notifiers[direction] = notifier
            notifier.setEnabled(True)

    def _schedule_timer(self) -> None:
        deadline = self.service.next_deadline_s
        if deadline is None:
            self.timer.stop()
            return
        delay_ms = max(0, math.ceil((deadline - time.monotonic()) * 1000.0))
        self.timer.start(delay_ms)

    def _process_events(self) -> None:
        for name, payload in self.service.drain_events():
            if name == "snapshot":
                self._last_snapshot = payload
                now = time.monotonic()
                remaining_ms = max(0, math.ceil((0.100 - (now - self._last_snapshot_emit_s)) * 1000.0))
                if remaining_ms == 0:
                    self._emit_latest_snapshot()
                elif not self._snapshot_timer.isActive():
                    self._snapshot_timer.start(remaining_ms)
            elif name == "error":
                self.worker.status_changed.emit(str(payload))
            elif name == "diagnostic":
                self.worker.status_changed.emit(str(payload))
            elif name == "action_finished":
                token, ok, message, kind = payload
                if token:
                    action = self._action_by_token.get(token)
                    if action is not None:
                        message = self._action_message(action, bool(ok), str(message))
                    self.worker.action_finished.emit(token, bool(ok), str(message))
                    self.worker._action_by_token.pop(token, None)
                    if ok and kind in {"arm", "disarm"}:
                        self.worker.status_changed.emit(str(message))
                if token == "__disconnect_stop__":
                    self._queue_shutdown_disarm_or_close()
                elif token == "__disconnect_disarm__":
                    self._finish()
                if not ok and token and not token.startswith("__disconnect_"):
                    label = f"{kind} {action[1][0]}" if kind == "submit" and action and action[1] else kind
                    self.worker.status_changed.emit(f"Action {label} failed: {message}")
            elif name == "home_config":
                self.worker.home_config_state_changed.emit(payload)
        self._update_service_state()

    @property
    def _action_by_token(self):
        return self.worker._action_by_token

    @staticmethod
    def _action_message(action, ok: bool, message: str) -> str:
        kind, args, _token = action
        if not ok:
            return message
        if kind == "arm":
            return message
        if kind == "disarm":
            return message
        if kind == "submit":
            command = str(args[0]) if args else "command"
            if command == "read_home_config":
                return _home_config_ack_message(message)
            if command == "set_home_speed":
                return _home_speed_ack_message(message)
            if command == "home_offset":
                return "Home + Offset command accepted; waiting for matching DONE"
            return command if command != "stop" else "STOP ALL"
        if kind == "write_do":
            return "DO written"
        if kind == "write_do_group":
            return "DO group written"
        if kind == "move_counts":
            return "Count move accepted; waiting for matching DONE"
        if kind == "write_ao":
            return "AO written"
        if kind == "reset_fault":
            return "Reset fault command accepted; waiting for matching DONE"
        if kind == "stop":
            return "STOP ALL"
        return message

    def _emit_latest_snapshot(self) -> None:
        if self._last_snapshot is None or self._closed:
            return
        self._last_snapshot_emit_s = time.monotonic()
        self.worker.sfc_source_ready.emit(
            self.worker._sfc_source_pair(self.service, self._last_snapshot)
        )
        self.worker.snapshot_ready.emit(self._last_snapshot)

    def _update_service_state(self) -> None:
        enabled = bool(self.service.enabled)
        busy = bool(self.service.busy)
        status = str(self.service.command_status)
        self.worker._armed = enabled
        self.worker._action_pending = busy
        self.worker._known_map6 = self._known_map6()
        drive_state = (enabled, busy, status)
        if drive_state != self._last_drive_state:
            self._last_drive_state = drive_state
            self.worker._emit_drive_state(self.service, drive_state)
        enable_state = self.worker._service_enable_state(self.service)
        if enable_state != self._last_enable_state:
            self._last_enable_state = enable_state
            self.worker.drive_enable_state_changed.emit(*enable_state)
        home_config = self.worker._service_home_config_state(self.service)
        if home_config != self._last_home_config_state:
            self._last_home_config_state = home_config
            self.worker.home_config_state_changed.emit(home_config)
        home_config_cache = self.worker._service_home_config_cache_state(self.service)
        if home_config_cache != self._last_home_config_cache_state:
            self._last_home_config_cache_state = home_config_cache
            self.worker.home_config_cache_state_changed.emit(home_config_cache)
        self._last_reference_mask = self.worker._publish_reference_state(
            self.service, self._last_reference_mask
        )
        self.worker._publish_teach_hold_required(self.service)

    def _finish(self) -> None:
        if self._closed:
            return
        self._closed = True
        for timer in (self.timer, self._snapshot_timer):
            try:
                timer.stop()
            except Exception as exc:
                try:
                    self.worker.status_changed.emit(f"Direct event loop timer cleanup failed: {exc}")
                except Exception:
                    pass
        for notifier in self._notifiers.values():
            try:
                notifier.setEnabled(False)
                notifier.deleteLater()
            except Exception as exc:
                try:
                    self.worker.status_changed.emit(f"Direct socket notifier cleanup failed: {exc}")
                except Exception:
                    pass
        self._notifiers.clear()
        try:
            self.client.close()
        except Exception as exc:
            try:
                self.worker.status_changed.emit(f"Socket close failed: {exc}")
            except Exception:
                pass
        finally:
            try:
                self.loop.quit()
            except Exception:
                pass


class _DirectPsocWorker(QThread):
    snapshot_ready = Signal(object)
    sfc_source_ready = Signal(object)
    status_changed = Signal(str)
    connection_changed = Signal(bool)
    action_finished = Signal(str, bool, str)
    drive_state_changed = Signal(bool, bool, str, object, object)
    drive_enable_state_changed = Signal(int, int)
    teach_hold_required_changed = Signal(bool)
    home_config_state_changed = Signal(object)
    home_config_cache_state_changed = Signal(object)
    reference_state_changed = Signal(object)
    _action_wakeup = Signal()
    _disconnect_wakeup = Signal()

    def __init__(self, client_factory: Callable, service_factory: Callable, parent=None,
                 *, damaged_do_channels: Iterable[int] | None = None,
                 teach_hold_required: bool = False,
                 connection_description: str | None = None):
        super().__init__(parent)
        self._client_factory = client_factory
        self._service_factory = service_factory
        self._damaged_do_channels = normalize_damaged_do_channels(
            DEFAULT_DAMAGED_DO_CHANNELS
            if damaged_do_channels is None else damaged_do_channels
        )
        self._teach_hold_required = bool(teach_hold_required)
        self._connection_description = connection_description
        self._condition = threading.Condition()
        self._actions: deque[tuple[str, tuple, str]] = deque()
        self._disconnect_requested = False
        self._force_stop = False
        self._service = None
        self._armed = False
        self._action_pending = False
        self._inflight_action_request: tuple[str, int, int] | None = None
        self._known_map6 = False
        self._action_by_token: dict[str, tuple[str, tuple, str]] = {}
        self._event_loop = None
        self._client_session = None
        self._wait_frame_observer_failed = False

    def queue_action(self, kind: str, *args, token: str = "") -> bool:
        cancelled_actions = ()
        with self._condition:
            if self._disconnect_requested or not self.isRunning():
                return False
            if kind == "stop":
                cancelled_actions = tuple(self._actions)
                self._actions.clear()
                self._actions.appendleft((kind, args, token))
            else:
                if len(self._actions) >= 8:
                    return False
                self._actions.append((kind, args, token))
            if token:
                self._action_by_token[token] = (kind, args, token)
            self._condition.notify_all()
        self._action_wakeup.emit()
        for _cancelled_kind, _cancelled_args, cancelled_token in cancelled_actions:
            if cancelled_token:
                self.action_finished.emit(cancelled_token, False, "Canceled by STOP")
                self._action_by_token.pop(cancelled_token, None)
        return True

    def _emit_drive_state(self, service, state: tuple[bool, bool, str]) -> None:
        """Publish state with the motion identity/session captured at its source."""
        identity = getattr(service, "active_motion_identity", None)
        session_id = self._client_session
        service_session = (id(self), session_id) if session_id is not None else None
        self.drive_state_changed.emit(*state, identity, service_session)

    @staticmethod
    def _sfc_source_pair(service, snapshot, source_frame=None):
        """Capture only an immutable source frame matching this UI snapshot."""
        if source_frame is None:
            try:
                frame = getattr(service, "control_frame", None)
            except Exception:
                frame = None
        else:
            frame = source_frame
        if not _control_frame_matches_snapshot(snapshot, frame):
            frame = None
        return (snapshot, frame)

    def _publish_wait_snapshot(self, service, snapshot, frame) -> None:
        """Forward a wait-owned immutable frame through the normal UI signals."""
        if self._wait_frame_observer_failed:
            return
        try:
            self.sfc_source_ready.emit(
                self._sfc_source_pair(service, snapshot, source_frame=frame)
            )
            self.snapshot_ready.emit(snapshot)
        except Exception as exc:
            # The UI must not continue a control wait after losing its fresh
            # feedback stream. A queued STOP interrupts the service wait.
            self._wait_frame_observer_failed = True
            try:
                self.status_changed.emit(
                    f"Fresh OPC UA wait telemetry could not be published: {exc}"
                )
            except Exception:
                pass
            if not self.queue_action("stop", token="wait-frame-publish-failure"):
                self.request_disconnect()

    def request_disconnect(self) -> None:
        cancelled_actions = ()
        with self._condition:
            if not self._disconnect_requested:
                self._disconnect_requested = True
                cancelled_actions = tuple(self._actions)
                self._actions.clear()  # Commands not yet sent are never replayed.
                self._condition.notify_all()
        self._disconnect_wakeup.emit()
        for _cancelled_kind, _cancelled_args, cancelled_token in cancelled_actions:
            if cancelled_token:
                self.action_finished.emit(cancelled_token, False, "Canceled by disconnect")
                self._action_by_token.pop(cancelled_token, None)

    def _take_action(self):
        with self._condition:
            if self._actions:
                return self._actions.popleft()
            return None

    def _wait_until(self, deadline: float) -> None:
        with self._condition:
            remaining = deadline - time.monotonic()
            if remaining > 0 and not self._actions and not self._disconnect_requested:
                self._condition.wait(remaining)

    def _disconnected(self) -> bool:
        with self._condition:
            return self._disconnect_requested

    def _service_interrupt_requested(self) -> bool:
        """Let synchronous OPC UA waits observe disconnect or queued priority STOP."""
        with self._condition:
            return self._disconnect_requested or any(
                kind == "stop" for kind, _args, _token in self._actions
            )

    @staticmethod
    def _is_service_interrupt(exc: Exception) -> bool:
        # Keep the Direct service independent from the OPC UA module while
        # recognizing its explicit, nonterminal wait interruption.
        return exc.__class__.__name__ == "OpcUaControlInterruptedError"

    def _handle_action(self, service, action) -> tuple[str, bool, str, str]:
        kind, args, token = action
        result = kind
        try:
            if kind == "arm":
                service.arm()
                self._armed = True
                result = "armed"
            elif kind == "disarm":
                # The service sends one correlated STOP if its command is active.
                service.disarm()
                self._armed = False
                result = "disarmed"
            elif kind == "submit":
                if not self._armed and args[0] != "stop":
                    raise RuntimeError("Physical controls are disabled")
                command = args[0]
                submit_result = service.submit(*args)
                self._action_pending = True
                if command == "read_home_config":
                    result = _home_config_ack_message(submit_result)
                elif command == "set_home_speed":
                    result = _home_speed_ack_message(submit_result)
                elif command == "home_offset":
                    result = "Home + Offset command accepted; waiting for matching DONE"
                else:
                    result = command
            elif kind == "teach_drive_state":
                if not self._armed:
                    raise RuntimeError("Physical controls are disabled")
                enabled, axis_mask = args
                if type(enabled) is not bool or type(axis_mask) is not int or not 1 <= axis_mask <= 0x0007:
                    raise ValueError("Teach drive state requires a Boolean state and axis mask 1..7")
                command = "enable" if enabled else "disable"
                service.submit(command, axis_mask=axis_mask)
                self._action_pending = True
                result = (
                    "Enable command accepted; awaiting correlated DONE"
                    if enabled else
                    "Disable command accepted; awaiting correlated DONE"
                )
            elif kind == "home_offset_all":
                if not self._armed:
                    raise RuntimeError("Physical controls are disabled")
                targets, rpm, accel, timeout_ms = args
                sequence = service.home_offset_all(
                    targets, rpm, accel, timeout_ms=timeout_ms
                )
                self._action_pending = True
                result = (
                    f"Home + Offset ALL sequence {sequence} accepted; "
                    "waiting for correlated DONE"
                )
            elif kind == "home_offset_cycle":
                if not self._armed:
                    raise RuntimeError("Physical controls are disabled")
                axis_mask, targets, rpm, accel, timeout_ms = args
                sequence = service.home_offset_cycle(
                    axis_mask, targets, rpm, accel, timeout_ms=timeout_ms,
                )
                self._action_pending = True
                result = f"Home + Offset Cycle sequence {sequence} DONE"
            elif kind == "write_do":
                if not self._armed:
                    raise RuntimeError("Physical controls are disabled")
                service.write_do(*args)
                result = "DO written"
            elif kind == "write_do_group":
                if not self._armed:
                    raise RuntimeError("Physical controls are disabled")
                service.write_do_group(*args)
                result = "DO group written"
            elif kind == "move_counts":
                if not self._armed:
                    raise RuntimeError("Physical controls are disabled")
                service.move_counts(*args)
                self._action_pending = True
                result = "Count move accepted; waiting for matching DONE"
            elif kind == "write_ao":
                if not self._armed:
                    raise RuntimeError("Physical controls are disabled")
                service.write_ao(*args)
                result = "AO written"
            elif kind == "write_payload_offset":
                service.write_payload_offset(*args)
            elif kind == "write_payload_tag":
                if isinstance(service, DirectPsocService):
                    raise DirectPsocSafetyError(
                        "Payload tags must be dispatched through the serialized Direct PSoC service queue"
                    )
                revision = service.write_payload_tag(*args)
                result = f"Payload tag confirmed; revision={revision};"
            elif kind == "reset_fault":
                service.reset_fault()
                result = "Reset fault command accepted; waiting for matching DONE"
            elif kind == "stop":
                service.submit("stop", 0)
                self._action_pending = True
                result = "STOP ALL"
        except Exception as exc:  # The worker reports failures; the GUI stays responsive.
            return token, False, str(exc), kind
        return token, True, result, kind

    @staticmethod
    def _is_recoverable_terminal_rejection(service, client, exc) -> bool:
        if not isinstance(exc, OpcUaControlRejectedError):
            return False
        if (
            not hasattr(service, "_pending")
            or service._pending is not None
            or getattr(service, "busy", True) is not False
            or str(getattr(service, "command_status", "")).strip().lower()
            not in {"rejected", "fault"}
        ):
            return False
        service_client = getattr(service, "client", None)
        clients = (client, service_client) if service_client is not client else (client,)
        return all(
            candidate is not None
            and getattr(candidate, "connected", None) is True
            and getattr(candidate, "uncertain", None) is False
            for candidate in clients
        )

    @staticmethod
    def _action_failure_is_terminal(service, client) -> bool:
        status = str(getattr(service, "command_status", "")).strip().lower()
        if status in {"uncertain", "disconnected"}:
            return True
        service_client = getattr(service, "client", None)
        return any(
            getattr(candidate, "connected", None) is False
            for candidate in (client, service_client)
            if candidate is not None
        )

    @staticmethod
    def _scheduled_poll_lateness_ms(scheduled_deadline_s: float, actual_wake_s: float) -> float:
        return max(0.0, (actual_wake_s - scheduled_deadline_s) * 1000.0)

    def _safe_shutdown(self, service, client) -> None:
        if service is not None:
            clear_interrupt_check = getattr(service, "set_interrupt_check", None)
            if callable(clear_interrupt_check):
                try:
                    clear_interrupt_check(None)
                except Exception as exc:
                    self.status_changed.emit(f"Could not clear control wait interrupt: {exc}")
            service_close = getattr(service, "close", None)
            if callable(service_close):
                # The CODESYS service owns correlated STOP / lease release and
                # closes its client exactly once after cleanup.
                try:
                    service_close()
                except Exception as exc:
                    self.status_changed.emit(f"CODESYS control cleanup failed: {exc}")
                    if getattr(client, "connected", None) is True:
                        try:
                            client.close()
                        except Exception as close_exc:
                            self.status_changed.emit(f"OPC UA close failed: {close_exc}")
                return
        if service is not None:
            should_stop = (self._armed or self._action_pending) and self._known_map6
            # A read-only session never stops based on observed drive state.
            # Only stop work that this explicitly armed panel may have issued.
            if should_stop:
                try:
                    service.submit("stop", 0)  # Service maps this to STOP ALL (mask 7).
                except Exception as exc:
                    self.status_changed.emit(f"Best-effort STOP failed: {exc}")
            if self._armed:
                try:
                    service.disarm()
                except Exception as exc:
                    self.status_changed.emit(f"Best-effort disable failed: {exc}")
        if client is not None:
            try:
                client.close()
            except Exception as exc:
                self.status_changed.emit(f"Socket close failed: {exc}")

    def run(self) -> None:
        client = None
        service = None
        connected = False
        async_service = False
        try:
            if self._disconnected():
                return
            client = self._client_factory()
            if self._disconnected():
                return
            client.connect()
            self._client_session = getattr(client, "connection_generation", None)
            service = self._service_factory(client)
            set_wait_frame_observer = getattr(service, "set_wait_frame_observer", None)
            if callable(set_wait_frame_observer):
                set_wait_frame_observer(
                    lambda snapshot, frame: self._publish_wait_snapshot(
                        service, snapshot, frame,
                    )
                )
            set_interrupt_check = getattr(service, "set_interrupt_check", None)
            if callable(set_interrupt_check):
                set_interrupt_check(self._service_interrupt_requested)
            restore_teach_hold = getattr(service, "restore_teach_hold_required", None)
            if callable(restore_teach_hold):
                restore_teach_hold(self._teach_hold_required)
            configure_damaged_channels = getattr(service, "set_damaged_do_channels", None)
            if callable(configure_damaged_channels):
                configure_damaged_channels(self._damaged_do_channels)
            elif self._damaged_do_channels != DEFAULT_DAMAGED_DO_CHANNELS:
                raise RuntimeError(
                    "Service does not support per-instance set_damaged_do_channels policy"
                )
            self._service = service
            connected = True
            self.connection_changed.emit(True)
            target = self._connection_description or f"{HOST}:{PORT}, Unit {UNIT_ID}"
            if self._connection_description is None:
                endpoint = getattr(client, "endpoint", None)
                if isinstance(endpoint, str) and endpoint.strip():
                    target = f"CODESYS OPC UA control · {endpoint.strip()}"
            self.status_changed.emit(f"Connected to {target}")
            async_service = isinstance(service, DirectPsocAsyncService)
            if async_service:
                self._event_loop = _DirectPsocEventLoop(self, client, service)
                self._event_loop.run()
                self._event_loop = None
                return

            next_poll = time.monotonic()
            last_drive_state = None
            last_enable_state = None
            last_home_config_state = object()
            last_home_config_cache_state = object()
            last_reference_mask = _MISSING
            while not self._disconnected():
                action = self._take_action()
                if action is not None:
                    action_result = self._handle_action(service, action)
                    enabled = bool(getattr(service, "enabled", False))
                    busy = bool(getattr(service, "busy", False))
                    command_status = str(getattr(service, "command_status", ""))
                    if action_result is not None and action_result[1] and busy:
                        pending = getattr(service, "_pending", None)
                        session_id = getattr(pending, "session_id", None)
                        request_id = getattr(pending, "request_id", None)
                        if (
                            action_result[0]
                            and type(session_id) is int
                            and type(request_id) is int
                        ):
                            self._inflight_action_request = (
                                action_result[0], session_id, request_id,
                            )
                    state = (enabled, busy, command_status)
                    self._armed = enabled
                    enable_state = self._service_enable_state(service)
                    terminal_home_cycle = bool(
                        action_result is not None
                        and action_result[1]
                        and action_result[3] == "home_offset_cycle"
                    )
                    terminal_teach = bool(
                        action_result is not None
                        and action_result[1]
                        and action_result[3] == "teach_drive_state"
                        and not busy
                        and command_status.strip().lower() == "done"
                    )
                    if enable_state != last_enable_state or terminal_home_cycle or terminal_teach:
                        last_enable_state = enable_state
                        # OP17 returns only after correlated final OP_ENABLE DONE.
                        # Publish that terminal cache even when its masks equal
                        # the previous values, so the panel can observe completion.
                        self.drive_enable_state_changed.emit(*enable_state)
                    home_config_state = self._service_home_config_state(service)
                    if home_config_state != last_home_config_state:
                        last_home_config_state = home_config_state
                        self.home_config_state_changed.emit(home_config_state)
                    home_config_cache_state = self._service_home_config_cache_state(service)
                    if home_config_cache_state != last_home_config_cache_state:
                        last_home_config_cache_state = home_config_cache_state
                        self.home_config_cache_state_changed.emit(home_config_cache_state)
                    last_reference_mask = self._publish_reference_state(
                        service, last_reference_mask
                    )
                    self._publish_teach_hold_required(service)
                    if action_result is not None and not action_result[1]:
                        self._action_pending = busy
                    if state != last_drive_state or action_result is not None:
                        last_drive_state = state
                        self._emit_drive_state(service, state)
                    if action_result is not None:
                        token, ok, message, kind = action_result
                        self.action_finished.emit(token, ok, message)
                        if not ok:
                            action_name = (
                                f"{kind} {action[1][0]}"
                                if kind == "submit" and action[1]
                                else kind
                            )
                            self.status_changed.emit(
                                f"Action {action_name} failed: {message} "
                                "(scheduled poll timing unavailable)"
                            )
                            if self._action_failure_is_terminal(service, client):
                                return
                if self._service_interrupt_requested():
                    # Do not poll again after a wait noticed a queued STOP. The
                    # next turn must dequeue and execute that highest-priority
                    # action. Disconnect instead falls through the loop guard.
                    continue
                now = time.monotonic()
                if now >= next_poll and not self._disconnected():
                    poll_lateness_ms = self._scheduled_poll_lateness_ms(next_poll, now)
                    try:
                        snapshot = service.poll()
                        self._known_map6 = bool(getattr(snapshot, "map_supported", False))
                        self.sfc_source_ready.emit(self._sfc_source_pair(service, snapshot))
                        self.snapshot_ready.emit(snapshot)
                    except Exception as exc:
                        if self._is_service_interrupt(exc):
                            continue
                        recover_terminal_rejection = (
                            self._is_recoverable_terminal_rejection(service, client, exc)
                        )
                        if recover_terminal_rejection:
                            inflight = self._inflight_action_request
                            if (
                                inflight is not None
                                and inflight[1] == exc.session_id
                                and inflight[2] == exc.request_id
                            ):
                                self.action_finished.emit(inflight[0], False, str(exc))
                                self._action_by_token.pop(inflight[0], None)
                                self._inflight_action_request = None
                        enabled = bool(getattr(service, "enabled", False))
                        busy = bool(getattr(service, "busy", False))
                        command_status = str(getattr(service, "command_status", ""))
                        self._armed = enabled
                        self._action_pending = busy
                        state = (enabled, busy, command_status)
                        enable_state = self._service_enable_state(service)
                        if enable_state != last_enable_state:
                            last_enable_state = enable_state
                            self.drive_enable_state_changed.emit(*enable_state)
                        home_config_state = self._service_home_config_state(service)
                        if home_config_state != last_home_config_state:
                            last_home_config_state = home_config_state
                            self.home_config_state_changed.emit(home_config_state)
                        home_config_cache_state = self._service_home_config_cache_state(service)
                        if home_config_cache_state != last_home_config_cache_state:
                            last_home_config_cache_state = home_config_cache_state
                            self.home_config_cache_state_changed.emit(home_config_cache_state)
                        last_reference_mask = self._publish_reference_state(
                            service, last_reference_mask
                        )
                        self._publish_teach_hold_required(service)
                        if state != last_drive_state:
                            last_drive_state = state
                            self._emit_drive_state(service, state)
                        if recover_terminal_rejection:
                            self.status_changed.emit(f"PLC command rejected: {exc}")
                            next_poll = max(next_poll + POLL_INTERVAL_S, time.monotonic())
                            continue
                        self.status_changed.emit(
                            f"Poll failed: {exc} "
                            f"(scheduled poll deadline lateness {poll_lateness_ms:.1f} ms)"
                        )
                        raise
                    enabled = bool(getattr(service, "enabled", False))
                    busy = bool(getattr(service, "busy", False))
                    command_status = str(getattr(service, "command_status", ""))
                    self._armed = enabled
                    state = (enabled, busy, command_status)
                    enable_state = self._service_enable_state(service)
                    inflight = self._inflight_action_request
                    inflight_action = self._action_by_token.get(inflight[0]) if inflight else None
                    terminal_teach = bool(
                        inflight_action is not None
                        and inflight_action[0] == "teach_drive_state"
                        and not busy
                        and command_status.strip().lower() == "done"
                    )
                    # A repeated HOLD can finish with unchanged masks. Publish
                    # the service's correlated DONE cache for this new request.
                    if enable_state != last_enable_state or terminal_teach:
                        last_enable_state = enable_state
                        self.drive_enable_state_changed.emit(*enable_state)
                    home_config_state = self._service_home_config_state(service)
                    if home_config_state != last_home_config_state:
                        last_home_config_state = home_config_state
                        self.home_config_state_changed.emit(home_config_state)
                    home_config_cache_state = self._service_home_config_cache_state(service)
                    if home_config_cache_state != last_home_config_cache_state:
                        last_home_config_cache_state = home_config_cache_state
                        self.home_config_cache_state_changed.emit(home_config_cache_state)
                    last_reference_mask = self._publish_reference_state(
                        service, last_reference_mask
                    )
                    self._publish_teach_hold_required(service)
                    if state != last_drive_state:
                        last_drive_state = state
                        self._emit_drive_state(service, state)
                    if not busy:
                        self._action_pending = False
                        if command_status.strip().lower() in {"done", "rejected", "fault"}:
                            self._inflight_action_request = None
                    next_poll = max(next_poll + POLL_INTERVAL_S, time.monotonic())
                self._wait_until(next_poll)
        except Exception as exc:
            self.status_changed.emit(f"Connection error: {exc}")
        finally:
            if service is not None:
                clear_wait_frame_observer = getattr(
                    service, "set_wait_frame_observer", None,
                )
                if callable(clear_wait_frame_observer):
                    try:
                        clear_wait_frame_observer(None)
                    except Exception as exc:
                        self.status_changed.emit(
                            f"Could not clear OPC UA wait snapshot observer: {exc}"
                        )
            if async_service:
                if client is not None and client.connected:
                    try:
                        client.close()
                    except Exception as exc:
                        self.status_changed.emit(f"Socket close failed: {exc}")
            else:
                self._safe_shutdown(service, client)
            self._service = None
            self.connection_changed.emit(False)
            if connected:
                self.status_changed.emit("Disconnected")

    @staticmethod
    def _service_enable_state(service) -> tuple[int, int]:
        """Read command-confirmed axis state, separate from the watchdog arm."""
        enabled_mask = int(getattr(service, "enabled_mask", 0)) & 0x0007
        known_mask = int(getattr(service, "enable_known_mask", 0)) & 0x0007
        return enabled_mask, known_mask

    def _service_teach_hold_required(self, service) -> bool:
        value = getattr(service, "teach_hold_required", self._teach_hold_required)
        return value if type(value) is bool else True

    def _publish_teach_hold_required(self, service) -> None:
        required = self._service_teach_hold_required(service)
        if required != self._teach_hold_required:
            self._teach_hold_required = required
            self.teach_hold_required_changed.emit(required)

    @staticmethod
    def _service_referenced_axis_mask(service) -> int | None:
        value = getattr(service, "referenced_axis_mask", None)
        if type(value) is not int or not 0 <= value <= 0x0007:
            return None
        return value

    def _publish_reference_state(self, service, previous):
        current = self._service_referenced_axis_mask(service)
        if current != previous:
            self.reference_state_changed.emit(current)
        return current

    @staticmethod
    def _service_home_config_state(
        service,
    ) -> tuple[tuple[int, int, int, int] | None, int, int, int | None]:
        """Expose only service-verified FC04 config, never unrelated words."""
        raw_masks = getattr(service, "home_config_masks", None)
        masks = None
        if raw_masks is not None:
            try:
                values = tuple(int(value) & 0xFFFF for value in raw_masks)
            except (TypeError, ValueError):
                values = ()
            if len(values) == 4:
                masks = values
        try:
            axis = int(getattr(service, "home_config_axis", -1))
        except (TypeError, ValueError):
            axis = -1
        try:
            sequence = int(getattr(service, "home_config_sequence", -1))
        except (TypeError, ValueError):
            sequence = -1
        session = getattr(service, "home_config_session", None)
        try:
            session = None if session is None else int(session)
        except (TypeError, ValueError):
            session = None
        return masks, axis, sequence, session

    @staticmethod
    def _service_home_config_cache_state(service) -> tuple[object | None, ...]:
        """Read fresh per-axis cache entries from the service on its worker thread."""
        accessor = getattr(service, "home_config_for_axis", None)
        if not callable(accessor):
            return (None, None, None)
        states = []
        for requested_axis in range(3):
            try:
                raw = accessor(requested_axis)
                values = tuple(raw) if raw is not None else ()
                if len(values) != 4:
                    states.append(None)
                    continue
                raw_masks, raw_axis, raw_sequence, raw_session = values
                masks = tuple(int(value) for value in raw_masks)
                axis = int(raw_axis)
                sequence = int(raw_sequence)
                session = int(raw_session)
                if (
                    len(masks) != 4
                    or any(not 0 <= value <= 0xFFFF for value in masks)
                    or axis != requested_axis
                    or sequence < 0
                ):
                    states.append(None)
                    continue
                states.append((masks, axis, sequence, session))
            except (TypeError, ValueError, OverflowError):
                states.append(None)
        return tuple(states)


class _DirectPsocWorkerRelay(QObject):
    """Deliver worker events on the panel's thread with their source identity."""

    delivered = Signal(object, int, str, object)

    def __init__(self, worker, generation: int, parent=None):
        super().__init__(parent)
        self.worker = worker
        self.generation = generation

    def _deliver(self, event: str, payload=None) -> None:
        self.delivered.emit(self.worker, self.generation, event, payload)

    @Slot(object)
    def snapshot_ready(self, payload) -> None:
        self._deliver("snapshot", payload)

    @Slot(object)
    def sfc_source_ready(self, payload) -> None:
        self._deliver("sfc_source", payload)

    @Slot(str)
    def status_changed(self, payload: str) -> None:
        self._deliver("status", payload)

    @Slot(bool)
    def connection_changed(self, payload: bool) -> None:
        self._deliver("connection", payload)

    @Slot(str, bool, str)
    def action_finished(self, token: str, ok: bool, message: str) -> None:
        self._deliver("action_finished", (token, ok, message))

    @Slot(bool, bool, str, object, object)
    def drive_state_changed(self, enabled: bool, busy: bool, status: str, identity, session) -> None:
        self._deliver("drive_state", (enabled, busy, status, identity, session))

    @Slot(int, int)
    def drive_enable_state_changed(self, enabled_mask: int, known_mask: int) -> None:
        self._deliver("drive_enable_state", (enabled_mask, known_mask))

    @Slot(bool)
    def teach_hold_required_changed(self, required: bool) -> None:
        self._deliver("teach_hold_required", required)

    @Slot(object)
    def home_config_state_changed(self, payload) -> None:
        self._deliver("home_config", payload)

    @Slot(object)
    def home_config_cache_state_changed(self, payload) -> None:
        self._deliver("home_config_cache", payload)

    @Slot(object)
    def reference_state_changed(self, payload) -> None:
        self._deliver("reference_state", payload)

    @Slot()
    def worker_finished(self) -> None:
        self._deliver("finished")


class DirectPsocPanel(QWidget):
    """Direct Unit-100 monitor with manually enabled physical-test controls."""

    supports_sfc_draft_supplier = True

    status_changed = Signal(str)
    connection_changed = Signal(bool)
    backend_mode_changed = Signal(str)
    sequence_status_changed = Signal(object)
    relay_recovery_state_changed = Signal(bool, bool, str)
    sfc_status_changed = Signal(object)
    payload_estimate_display_changed = Signal(str, str)
    payload_presence_display_changed = Signal(str)
    payload_decision_changed = Signal(dict, bool)
    emergency_changed = Signal(object)
    damaged_do_channels_changed = Signal(object)
    teach_drive_state_changed = Signal()

    def __init__(self, parent=None, can_connect: Callable | None = None, *,
                 client_factory: Callable | None = None, service_factory: Callable | None = None,
                 settings: QSettings | None = None):
        super().__init__(parent)
        self.can_connect = can_connect or (lambda: True)
        self._client_factory = client_factory or _default_client_factory
        self._service_factory = service_factory or _default_service_factory
        self._settings = settings
        self._backend_mode = "direct_psoc"
        self._backend_label = "Direct PSoC"
        self._backend_endpoint = ""
        self._worker: _DirectPsocWorker | None = None
        self._worker_relay: _DirectPsocWorkerRelay | None = None
        self._worker_generation = 0
        self._language = "en"
        self._di_status = DIStatusPresenter()
        self._do_channel_names: dict[int, str] = {}
        self._default_direct_calibration = DEFAULT_DIRECT_CALIBRATION
        self._home_target_by_axis = {
            axis: int(value)
            for axis, value in enumerate(DEFAULT_DIRECT_CALIBRATION.home_offsets)
        }
        if set(self._home_target_by_axis) != {0, 1, 2}:
            raise ValueError("Direct calibration must provide three Home + Offset targets")
        self._home_offset_speed_by_axis = dict.fromkeys(range(3), DEFAULT_MOTION_SPEED_RPM)
        self._home_inputs_axis = 0
        self._referenced_axis_mask: int | None = None
        self._last_snapshot = None
        self._payload_estimate_pending = False
        self._last_valid_payload_mass_g: float | None = None
        self._payload_offset_observed_mg: int | None = None
        self._payload_offset_pending = False
        self._payload_estimate_superseded_identity: tuple[int, int, int, int] | None = None
        self._payload_presence = "unknown"
        self._latest_sfc_source_pair = None
        self._hosted_sfc: StudioHostedSfcAdapter | None = None
        self._hosted_sfc_control_owner_id: int | None = None
        self._pending_hosted_sfc_start: _PendingHostedSfcStart | None = None
        self._routing_hosted_child_status = False
        self._pending_hosted_child_statuses: deque[DirectSequenceStatus] = deque()
        self._trend_pending_actions: dict[
            str, tuple[str, tuple, tuple[int, int, int] | None]
        ] = {}
        self._telemetry_snapshot_reported = False
        self._last_display_values: dict[tuple[int, int, int], str] = {}
        self._last_motion_values: tuple[int, int] | None = None
        self._last_rtu_values: dict[int, int] = {}
        self._connected = False
        self._connection_starting = False
        self._closing = False
        self._damaged_do_channels = frozenset(
            channel - 1 for channel in DEFAULT_DAMAGED_DO_CHANNELS
        )
        self._enabled = False
        self._busy = False
        self._armed = False
        self._enabled_axis_mask = 0
        self._enable_known_mask = 0
        self._enable_state_received = False
        self._teach_hold_required = False
        self._teach_drive_request_sequence = 0
        self._enable_state_generation = 0
        self._pending_teach_drive_state: tuple[str, bool, int, bool, int] | None = None
        self._home_hold_timer = QTimer(self)
        self._home_hold_timer.setInterval(50)
        self._home_hold_timer.timeout.connect(self._check_home_auto_hold_safety)
        self._worker_reap_timer = QTimer(self)
        self._worker_reap_timer.setInterval(50)
        self._worker_reap_timer.timeout.connect(self._reap_finished_worker)
        self._home_speed_timer = QTimer(self)
        self._home_speed_timer.setInterval(50)
        self._home_speed_timer.timeout.connect(self._check_home_speed_flow)
        self._last_enable_command_states: list[bool | None] = [None, None, None]
        self._home_config_state: tuple[
            tuple[int, int, int, int] | None, int, int, int | None
        ] | None = None
        self._home_config_cache_state: tuple[object | None, object | None, object | None] = (
            None, None, None
        )
        self._home_config_pending_axis: int | None = None
        self._home_offset_flow: dict[str, object] | None = None
        self._home_offset_request_sequence = 0
        self._home_speed_flow: dict[str, object] | None = None
        self._home_speed_request_sequence = 0
        self._home_speed_confirmed_by_axis: list[int | None] = [None, None, None]
        self._home_speed_axis_phase = ["idle", "idle", "idle"]
        self._home_speed_axis_error: list[str | None] = [None, None, None]
        self._action_waiting = False
        self._active_action_token: str | None = None
        self._relay_recovery_status_message = ""
        self._relay_recovery_resume_requested = False
        self._last_relay_recovery_ui_state: tuple[bool, bool, str] | None = None
        self._do_request_sequence = 0
        self._pending_do_tokens: dict[int, str] = {}
        self._fault_reset_pending = False
        self._fault_reset_requested_at: float | None = None
        self._drive_command_status = ""
        self._drive_state_received_monotonic_s: float | None = None
        self._drive_service_session = None
        self._drive_motion_identity = None
        self._drive_state_generation = 0
        self._embedded_controls = False
        self._sequence_timer = QTimer(self)
        self._sequence_timer.setInterval(50)
        self._sequence_timer.timeout.connect(self._tick_sequence)
        self._sequence_runner = DirectPsocSequenceRunner(
            queue_action=self._queue_sequence_action,
            snapshot_supplier=lambda: self._last_snapshot,
            precondition=self._direct_sequence_precondition,
            stop_allowed=self._direct_sequence_stop_allowed,
            disarm_allowed=self._direct_sequence_disarm_allowed,
            session_supplier=self._direct_sequence_session,
            connection_session_supplier=self._direct_sequence_transport_session,
            motion_identity_supplier=self._direct_sequence_motion_identity,
            armed_supplier=lambda: bool(
                self._armed and getattr(self._worker, "_armed", False)
            ),
            status_changed=self._on_sequence_status,
            payload_estimate_is_good=self._payload_estimate_is_good,
            payload_presence_changed=self._on_payload_presence_changed,
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(0)
        self._connection_actions_row = QWidget(self)
        top = QHBoxLayout(self._connection_actions_row)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        self.connect_button = QPushButton(self._connection_actions_row)
        self.disconnect_button = QPushButton(self._connection_actions_row)
        top.addWidget(self.connect_button)
        top.addWidget(self.disconnect_button)
        top.addStretch(1)
        layout.addWidget(self._connection_actions_row)

        self.controls_group = QWidget(self)
        controls_layout = QVBoxLayout(self.controls_group)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(3)
        self._safety_actions_row = QWidget(self.controls_group)
        safety_row = QHBoxLayout(self._safety_actions_row)
        safety_row.setContentsMargins(0, 0, 0, 0)
        safety_row.setSpacing(4)
        self.arm_button = QPushButton(self._safety_actions_row)
        self.arm_button.setObjectName("directPsocArmButton")
        self.disarm_button = QPushButton(self._safety_actions_row)
        self.disarm_button.setObjectName("directPsocDisarmButton")
        self.reset_fault_button = QPushButton(self._safety_actions_row)
        self.reset_fault_button.setObjectName("directPsocResetFaultButton")
        for button in (self.arm_button, self.disarm_button, self.reset_fault_button):
            button.setMinimumHeight(32)
        self.reset_fault_button.setEnabled(False)
        self.stop_button = QPushButton(self._safety_actions_row)
        self.stop_button.setObjectName("directPsocStopAllButton")
        self.stop_button.setEnabled(False)
        self.stop_button.setMinimumHeight(36)
        self.stop_button.setStyleSheet("font-weight: bold;")
        safety_row.addWidget(self.arm_button)
        safety_row.addWidget(self.disarm_button)
        safety_row.addWidget(self.reset_fault_button)
        safety_row.addWidget(self.stop_button)
        safety_row.addStretch(1)
        controls_layout.addWidget(self._safety_actions_row)

        self._status_detail_row = QWidget(self.controls_group)
        status_detail_layout = QHBoxLayout(self._status_detail_row)
        status_detail_layout.setContentsMargins(0, 0, 0, 0)
        status_detail_layout.setSpacing(6)
        self.motion_readout_label = _CompactStatusLabel(self.controls_group)
        self.motion_readout_label.setObjectName("directMotionFaultSummary")
        self.motion_readout_label.setWordWrap(True)
        self.motion_readout_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.motion_readout_label.setToolTip(_TEXT["en"]["motion_tooltip"])
        self.drive_state_label = _CompactStatusLabel(self.controls_group)
        self.drive_state_label.setObjectName("directWatchdogStatus")
        self.drive_state_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.command_status_label = _CompactStatusLabel(self.controls_group)
        self.command_status_label.setObjectName("directCommandStatus")
        self.command_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status_detail_layout.addWidget(self.motion_readout_label, 2)
        status_detail_layout.addWidget(self.drive_state_label, 2)
        status_detail_layout.addWidget(self.command_status_label, 5)
        controls_layout.addWidget(self._status_detail_row)
        self._relay_recovery_row = QWidget(self.controls_group)
        relay_recovery_layout = QHBoxLayout(self._relay_recovery_row)
        relay_recovery_layout.setContentsMargins(0, 0, 0, 0)
        relay_recovery_layout.setSpacing(6)
        self.relay_recovery_status_label = QLabel(self._relay_recovery_row)
        self.relay_recovery_status_label.setObjectName("directRelayRecoveryStatus")
        self.relay_recovery_status_label.setWordWrap(True)
        self.relay_recovery_status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.relay_recovery_button = QPushButton(self._relay_recovery_row)
        self.relay_recovery_button.setObjectName("directRelayRecoveryButton")
        self.relay_recovery_button.setMinimumHeight(32)
        self.relay_recovery_button.clicked.connect(self._resume_relay_recovery)
        relay_recovery_layout.addWidget(self.relay_recovery_status_label, 1)
        relay_recovery_layout.addWidget(self.relay_recovery_button)
        controls_layout.addWidget(self._relay_recovery_row)
        self._relay_recovery_row.hide()
        self._connection_arm_status_row = QWidget(self.controls_group)
        connection_arm_layout = QHBoxLayout(self._connection_arm_status_row)
        connection_arm_layout.setContentsMargins(0, 0, 0, 0)
        connection_arm_layout.setSpacing(12)
        self.connection_label = QLabel(self.controls_group)
        self.connection_label.setObjectName("directConnectionStatus")
        self.arm_status_label = QLabel(self.controls_group)
        self.arm_status_label.setObjectName("directControlsStatus")
        for label in (self.connection_label, self.arm_status_label):
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            connection_arm_layout.addWidget(label, 1)
        controls_layout.addWidget(self._connection_arm_status_row)
        layout.addWidget(self.controls_group)

        self.tabs = QTabWidget(self)
        self.digital_page = QWidget(self.tabs)
        digital_page_layout = QVBoxLayout(self.digital_page)
        digital_page_layout.setContentsMargins(0, 0, 0, 0)
        digital_page_layout.setSpacing(0)
        self.digital_group = QGroupBox(self.digital_page)
        self.digital_group.setObjectName("directDigitalIoGroup")
        self.digital_group.setStyleSheet(
            "QGroupBox#directDigitalIoGroup { padding: 0; }"
        )
        digital_layout = QVBoxLayout(self.digital_group)
        digital_layout.setContentsMargins(8, 16, 8, 8)
        digital_layout.setSpacing(8)
        digital_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.di_status_group = QGroupBox(self.digital_group)
        di_status_layout = QVBoxLayout(self.di_status_group)
        di_status_layout.setContentsMargins(8, 8, 8, 8)
        di_status_layout.setSpacing(4)
        di_status_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.di_status_table = _table(_TEXT["en"]["di_header"], 16, self.di_status_group)
        di_header = self.di_status_table.horizontalHeader()
        di_header.setStretchLastSection(True)
        configure_table(self.di_status_table)
        for column, width in enumerate((100, 100, 110)):
            di_header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            di_header.resizeSection(column, width)
        self.di_status_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.di_status_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.di_status_table.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        di_status_layout.addWidget(
            self.di_status_table, 0, Qt.AlignmentFlag.AlignTop
        )
        for channel in range(16):
            _set_row(self.di_status_table, channel, (
                f"DI{channel + 1}", self._t("unavailable"),
                self._t("unknown_quality"), self._t("unavailable"),
            ), right_columns=(3,), centered_columns=(0, 1, 2))
        digital_layout.addWidget(
            self.di_status_group, 0, Qt.AlignmentFlag.AlignTop
        )

        self.do_command_group = QGroupBox(self.digital_group)
        do_command_layout = QVBoxLayout(self.do_command_group)
        do_command_layout.setContentsMargins(8, 8, 8, 8)
        do_command_layout.setSpacing(4)
        do_command_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.hardware_status_edit_reason = QLabel(self.do_command_group)
        self.hardware_status_edit_reason.setObjectName("doHardwareStatusEditReason")
        self.hardware_status_edit_reason.setWordWrap(True)
        self.hardware_status_edit_reason.setVisible(False)
        do_command_layout.addWidget(self.hardware_status_edit_reason)
        self.do_relay_status_label = QLabel(self.do_command_group)
        self.do_relay_status_label.setObjectName("doRelaySyncStatus")
        self.do_relay_status_label.setWordWrap(True)
        do_command_layout.addWidget(self.do_relay_status_label)
        self.digital_table = _table(
            _TEXT["en"]["digital_header"], PHYSICAL_DO_CHANNEL_COUNT, self.do_command_group
        )
        digital_header = self.digital_table.horizontalHeader()
        digital_header.setStretchLastSection(False)
        configure_table(self.digital_table, command_rows=True)
        for column, width in enumerate((120, 74, 82, 60, 160, 44, 44, 86, 130)):
            digital_header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            digital_header.resizeSection(column, width)
        for column in (1, 2, 3):
            self.digital_table.setColumnHidden(column, True)
        self.digital_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.digital_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.digital_table.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        do_command_layout.addWidget(
            self.digital_table, 0, Qt.AlignmentFlag.AlignTop
        )
        self.do_on_buttons: list[QPushButton] = []
        self.do_off_buttons: list[QPushButton] = []
        self.hardware_status_combos: dict[int, QComboBox] = {}
        for channel in range(PHYSICAL_DO_CHANNEL_COUNT):
            _set_row(self.digital_table, channel, (
                self._do_channel_label(channel), "", "", "", self._t("unavailable"),
            ), right_columns=(4,), centered_columns=(0, 4))
            self._render_do_channel_name(channel)
            result_item = QTableWidgetItem("—")
            result_item.setTextAlignment(
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
            )
            self.digital_table.setItem(channel, 7, result_item)
            status_item = QTableWidgetItem()
            status_item.setTextAlignment(
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter
            )
            self.digital_table.setItem(channel, 8, status_item)
            status_combo = _HardwareStatusComboBox(self.digital_table)
            status_combo.addItem(self._t("hardware_status_normal"), 0)
            status_combo.addItem(self._t("hardware_status"), 1)
            status_combo.setAccessibleName(f"DO{channel + 1} hardware status")
            status_combo.currentIndexChanged.connect(
                lambda _index, row=channel: self._on_do_hardware_status_changed(row)
            )
            self.digital_table.setCellWidget(channel, 8, status_combo)
            self.hardware_status_combos[channel] = status_combo
            self._render_do_hardware_status(channel)
            on_button = QPushButton(self.digital_table)
            off_button = QPushButton(self.digital_table)
            for button in (on_button, off_button):
                apply_role(button, "secondary")
                button.setFixedWidth(44)
                button.setEnabled(False)
            on_button.clicked.connect(
                lambda _checked=False, row=channel: self._write_do(1, row)
            )
            off_button.clicked.connect(
                lambda _checked=False, row=channel: self._write_do(0, row)
            )
            self.digital_table.setCellWidget(channel, 5, on_button)
            self.digital_table.setCellWidget(channel, 6, off_button)
            on_button.setAccessibleName(f"DO{channel + 1} ON")
            off_button.setAccessibleName(f"DO{channel + 1} OFF")
            self.do_on_buttons.append(on_button)
            self.do_off_buttons.append(off_button)
        digital_layout.addWidget(
            self.do_command_group, 0, Qt.AlignmentFlag.AlignTop
        )
        digital_page_layout.addWidget(self.digital_group, 1)
        self._digital_table_layout_timer = QTimer(self)
        self._digital_table_layout_timer.setSingleShot(True)
        self._digital_table_layout_timer.timeout.connect(
            self._fit_digital_io_table_heights
        )
        for table in (self.di_status_table, self.digital_table):
            table.installEventFilter(self)
        self._fit_digital_io_table_heights()
        self._digital_table_layout_timer.start(0)
        self.tabs.addTab(self.digital_page, _TEXT["en"]["tab_digital"])

        self.analog_page = QWidget(self.tabs)
        analog_page_layout = QVBoxLayout(self.analog_page)
        analog_page_layout.setContentsMargins(0, 0, 0, 0)
        analog_page_layout.setSpacing(4)
        self.analog_group = QGroupBox(self.analog_page)
        analog_layout = QVBoxLayout(self.analog_group)
        analog_layout.setContentsMargins(4, 4, 4, 4)
        analog_layout.setSpacing(2)
        self.analog_table = _table(_TEXT["en"]["analog_header"], 4, self.analog_group)
        configure_table(self.analog_table, command_rows=True)
        analog_widths = (68, 58, 96, 96, 56, 84, 86, 96, 56, 120, 58)
        for column, width in enumerate(analog_widths):
            self.analog_table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.Fixed
            )
            self.analog_table.setColumnWidth(column, width)
        for column in (1, 4, 8):
            self.analog_table.setColumnHidden(column, True)
        self.analog_table.setToolTip(self._t("analog_details_tooltip"))
        self.analog_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.ao_input_spins: list[QSpinBox] = []
        self.ao_apply_buttons: list[QPushButton] = []
        for channel in range(4):
            _set_row(
                self.analog_table, channel,
                (f"AI{channel + 1}/AO{channel + 1}", self._t("unavailable"),
                 self._t("unavailable"), self._t("unknown_quality"),
                 self._t("unavailable"), self._t("unavailable"),
                 self._t("unavailable"), self._t("unknown_quality"),
                 self._t("unavailable")),
                right_columns=(1, 2, 4, 5, 6, 8), centered_columns=(0,),
            )
            unit = "mV" if channel < 2 else "µA"
            minimum, maximum = (0, 10000) if channel < 2 else (4000, 20000)
            ao_input = QSpinBox(self.analog_table)
            ao_input.setObjectName(f"directAoCommandInput{channel + 1}")
            ao_input.setRange(minimum, maximum)
            ao_input.setValue(minimum)
            ao_input.setSuffix(f" {unit}")
            ao_input.setMinimumWidth(0)
            ao_input.setMinimumHeight(28)
            ao_input.setToolTip(
                self._t("ao_input_tooltip").format(channel=channel + 1, unit=unit)
            )
            ao_input.setAccessibleName(f"AO{channel + 1} command value in {unit}")
            apply_button = QPushButton(self.analog_table)
            apply_button.setObjectName(f"directAoApply{channel + 1}")
            apply_button.setFixedWidth(58)
            apply_button.setText(self._t("ao_apply"))
            apply_button.setToolTip(
                self._t("ao_apply_tooltip").format(channel=channel + 1)
            )
            apply_button.setAccessibleName(f"AO{channel + 1} Apply")
            apply_role(apply_button, "secondary")
            apply_button.clicked.connect(
                lambda _checked=False, row=channel: self._write_ao(
                    channel=row, value=self.ao_input_spins[row].value()
                )
            )
            self.analog_table.setCellWidget(channel, 9, ao_input)
            self.analog_table.setCellWidget(channel, 10, apply_button)
            self.ao_input_spins.append(ao_input)
            self.ao_apply_buttons.append(apply_button)
        analog_layout.addWidget(self.analog_table)
        analog_page_layout.addWidget(self.analog_group, 1)
        self.io_write_group = QGroupBox(self.analog_page)
        io_form = QFormLayout(self.io_write_group)
        self.ao_channel_combo = QComboBox(self.io_write_group)
        for channel in range(1, 5):
            unit = "mV" if channel <= 2 else "µA"
            self.ao_channel_combo.addItem(f"AO{channel} ({unit})", channel - 1)
        self.ao_value_spin = QSpinBox(self.io_write_group)
        self.ao_value_spin.setRange(0, 10000)
        self.ao_value_spin.setValue(0)
        self.write_ao_button = QPushButton(self.io_write_group)
        self.write_ao_button.setMinimumHeight(32)
        self._ao_label = QLabel(self.io_write_group)
        self._ao_value_label = QLabel(self.io_write_group)
        io_form.addRow(self._ao_label, self.ao_channel_combo)
        io_form.addRow(self._ao_value_label, self.ao_value_spin)
        io_form.addRow(self.write_ao_button)
        analog_page_layout.addWidget(self.io_write_group)
        self.io_write_group.hide()
        self.tabs.addTab(self.analog_page, _TEXT["en"]["tab_analog"])

        self.drives_page = QWidget(self.tabs)
        drives_page_layout = QVBoxLayout(self.drives_page)
        drives_page_layout.setContentsMargins(0, 0, 0, 0)
        drives_page_layout.setSpacing(4)
        self.drives_page_contents = self.drives_page
        self.axis_group = QGroupBox(self.drives_page_contents)
        axis_layout = QVBoxLayout(self.axis_group)
        axis_layout.setContentsMargins(4, 4, 4, 4)
        axis_layout.setSpacing(2)
        self.axis_table = _table(_TEXT["en"]["axis_header"], 3, self.axis_group)
        configure_table(self.axis_table)
        for column, width in enumerate((56, 130, 150, 90, 220)):
            self.axis_table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.Fixed
            )
            self.axis_table.setColumnWidth(column, width)
        self.axis_table.setToolTip(_TEXT["en"]["axis_status_tooltip"])
        self.axis_table.verticalHeader().setDefaultSectionSize(28)
        self._fit_axis_table_height()
        self._render_empty_axis_rows()
        axis_layout.addWidget(self.axis_table)
        drives_page_layout.addWidget(self.axis_group)

        self.drives_scroll_area = QScrollArea(self.drives_page)
        self.drives_scroll_area.setWidgetResizable(True)
        self.drives_scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.drives_scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.drives_form_contents = QWidget()
        self.drives_scroll_area.setWidget(self.drives_form_contents)
        drives_page_layout.addWidget(self.drives_scroll_area, 1)

        motion_home_row = QBoxLayout(
            QBoxLayout.Direction.LeftToRight, self.drives_form_contents
        )
        self._drives_form_layout = motion_home_row
        motion_home_row.setContentsMargins(0, 0, 0, 0)
        motion_home_row.setSpacing(4)
        self.motion_group = QGroupBox(self.drives_form_contents)
        motion_grid = QGridLayout(self.motion_group)
        motion_grid.setContentsMargins(6, 4, 6, 4)
        motion_grid.setHorizontalSpacing(4)
        motion_grid.setVerticalSpacing(3)
        self.axis_combo = QComboBox(self.motion_group)
        for axis in range(1, 4):
            self.axis_combo.addItem(f"J{axis}", axis - 1)
        self.step_spin = QSpinBox(self.motion_group)
        self.step_spin.setRange(1, MAX_UNREFERENCED_JOG_STEP_COUNTS)
        self.step_spin.setValue(100)
        self.speed_spin = QSpinBox(self.motion_group)
        self.speed_spin.setRange(1, 3000)
        self.speed_spin.setValue(DEFAULT_MOTION_SPEED_RPM)
        self.acceleration_spin = QSpinBox(self.motion_group)
        self.acceleration_spin.setRange(0, 255)
        self.acceleration_spin.setValue(10)
        self.enable_button = QPushButton(self.motion_group)
        self.disable_button = QPushButton(self.motion_group)
        self.jog_plus_button = QPushButton(self.motion_group)
        self.jog_minus_button = QPushButton(self.motion_group)
        for button in (self.enable_button, self.disable_button, self.jog_plus_button, self.jog_minus_button):
            button.setMinimumHeight(28)
        fields = (("axis", self.axis_combo), ("step", self.step_spin),
                  ("speed", self.speed_spin), ("acceleration", self.acceleration_spin))
        for index, (key, widget) in enumerate(fields):
            self._field_labels = getattr(self, "_field_labels", {})
            label = QLabel(self.motion_group)
            label.setWordWrap(False)
            self._field_labels[key] = label
            row, column = divmod(index, 2)
            motion_grid.addWidget(label, row, column * 2)
            motion_grid.addWidget(widget, row, column * 2 + 1)
        motion_grid.addWidget(self.enable_button, 2, 0, 1, 2)
        motion_grid.addWidget(self.disable_button, 2, 2, 1, 2)
        motion_grid.addWidget(self.jog_plus_button, 3, 0, 1, 2)
        motion_grid.addWidget(self.jog_minus_button, 3, 2, 1, 2)
        motion_home_row.addWidget(
            self.motion_group, 0, Qt.AlignmentFlag.AlignTop
        )

        self.home_group = QGroupBox(self.drives_form_contents)
        home_layout = QVBoxLayout(self.home_group)
        home_layout.setContentsMargins(6, 4, 6, 4)
        home_layout.setSpacing(3)
        self.home_description_label = QLabel(self.home_group)
        self.home_description_label.setWordWrap(False)
        self.home_description_label.setVisible(False)
        self.home_form_container = QWidget(self.home_group)
        home_form = QFormLayout(self.home_form_container)
        home_form.setContentsMargins(0, 0, 0, 0)
        home_form.setHorizontalSpacing(8)
        home_form.setVerticalSpacing(2)
        self.home_target_spin = QSpinBox(self.home_group)
        self.home_target_spin.setObjectName("directHomeOffsetTargetCounts")
        self.home_target_spin.setRange(-2_147_483_648, 2_147_483_647)
        self.home_target_spin.setValue(self._home_target_by_axis[self._home_inputs_axis])
        self.home_target_spin.setMinimumHeight(28)
        self.home_target_spin.setMinimumWidth(130)
        self.home_target_spin.setToolTip(_TEXT["en"]["home_target_tooltip"])
        home_target_row = QWidget(self.home_group)
        home_target_layout = QHBoxLayout(home_target_row)
        home_target_layout.setContentsMargins(0, 0, 0, 0)
        home_target_layout.setSpacing(4)
        home_target_layout.addWidget(self.home_target_spin)
        self._home_target_label = QLabel(self.home_group)
        self._home_target_label.setWordWrap(False)
        self._home_target_label.setMinimumHeight(28)
        self._home_target_label.setToolTip(_TEXT["en"]["home_target_tooltip"])
        home_form.addRow(self._home_target_label, home_target_row)
        self.home_speed_spin = QSpinBox(self.home_group)
        self.home_speed_spin.setObjectName("directHomeOffsetSpeedRpm")
        self.home_speed_spin.setRange(1, 3000)
        self.home_speed_spin.setValue(DEFAULT_MOTION_SPEED_RPM)
        self.home_speed_spin.setMinimumHeight(28)
        self.home_speed_spin.setMinimumWidth(130)
        self.home_speed_spin.setToolTip(_TEXT["en"]["home_speed_tooltip"])
        self._home_speed_label = QLabel(self.home_group)
        self._home_speed_label.setWordWrap(False)
        self._home_speed_label.setMinimumHeight(28)
        self._home_speed_label.setToolTip(_TEXT["en"]["home_speed_tooltip"])
        home_form.addRow(self._home_speed_label, self.home_speed_spin)
        home_layout.addWidget(self.home_form_container)
        home_buttons = QHBoxLayout()
        self.read_home_config_button = QPushButton(self.home_group)
        self.read_home_config_button.setObjectName("directReadHomeConfigButton")
        self.home_offset_button = QPushButton(self.home_group)
        self.home_offset_button.setObjectName("directHomeOffsetButton")
        self.home_offset_all_button = QPushButton(self.home_group)
        self.home_offset_all_button.setObjectName("directHomeOffsetAllButton")
        self.home_offset_all_button.setToolTip(_TEXT["en"]["home_offset_all_tooltip"])
        for button in (
            self.read_home_config_button, self.home_offset_button,
            self.home_offset_all_button,
        ):
            button.setMinimumHeight(32)
        home_buttons.addWidget(self.read_home_config_button)
        home_buttons.addWidget(self.home_offset_button)
        home_buttons.addWidget(self.home_offset_all_button)
        home_layout.addLayout(home_buttons)
        self.home_config_status_label = QLabel(self.home_group)
        self.home_config_status_label.setWordWrap(False)
        self.home_config_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        home_layout.addWidget(self.home_config_status_label)
        self.home_calibration_summary_label = QLabel(self.home_group)
        self.home_calibration_summary_label.setWordWrap(True)
        self.home_calibration_summary_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        home_layout.addWidget(self.home_calibration_summary_label)
        self.home_reference_status_label = QLabel(self.home_group)
        self.home_reference_status_label.setWordWrap(True)
        self.home_reference_status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        home_layout.addWidget(self.home_reference_status_label)
        motion_home_row.addWidget(
            self.home_group, 0, Qt.AlignmentFlag.AlignTop
        )
        motion_home_row.addItem(
            QSpacerItem(
                0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding
            )
        )
        self.drives_form_contents.setMinimumWidth(0)
        self._drives_viewport = self.drives_scroll_area.viewport()
        self._drives_viewport.installEventFilter(self)
        self._update_drives_form_direction()
        self.tabs.addTab(self.drives_page, _TEXT["en"]["tab_drives"])

        self.diagnostics_page = QWidget(self.tabs)
        diagnostics_page_layout = QVBoxLayout(self.diagnostics_page)
        diagnostics_page_layout.setContentsMargins(0, 0, 0, 0)
        diagnostics_page_layout.setSpacing(4)
        self.ina_group = QGroupBox(self.diagnostics_page)
        ina_layout = QVBoxLayout(self.ina_group)
        ina_layout.setContentsMargins(4, 4, 4, 4)
        ina_layout.setSpacing(2)
        self.ina_table = _table(_TEXT["en"]["ina_header"], 3, self.ina_group)
        configure_table(self.ina_table)
        for column, width in enumerate((82, 96, 92, 96, 135, 62, 60)):
            self.ina_table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.Fixed
            )
            self.ina_table.setColumnWidth(column, width)
        for channel in range(3):
            _set_row(
                self.ina_table, channel,
                (f"INA{channel + 1}", self._t("unavailable"),
                 self._t("unavailable"), self._t("unavailable"),
                 self._t("unknown_quality"), self._t("unavailable"),
                 self._t("unavailable")),
                right_columns=(1, 2, 3, 5, 6), centered_columns=(0,),
            )
        ina_layout.addWidget(self.ina_table)
        diagnostics_page_layout.addWidget(self.ina_group)
        self.payload_estimate_group = QGroupBox(self.diagnostics_page)
        self.payload_estimate_group.setObjectName("directPayloadEstimateGroup")
        payload_estimate_layout = QVBoxLayout(self.payload_estimate_group)
        payload_estimate_layout.setContentsMargins(6, 4, 6, 4)
        payload_estimate_layout.setSpacing(2)
        self.payload_estimate_label = QLabel(self.payload_estimate_group)
        self._emergency_active = None
        self.emergency_label = QLabel("Emergency · Unknown", self.diagnostics_page)
        diagnostics_page_layout.addWidget(self.emergency_label)
        self.payload_estimate_label.setObjectName("directPayloadEstimateStatus")
        self.payload_estimate_label.setWordWrap(True)
        self.payload_estimate_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.payload_estimate_details_label = QLabel(self.payload_estimate_group)
        self.payload_estimate_details_label.setObjectName("directPayloadEstimateDetails")
        self.payload_estimate_details_label.setProperty("uiRole", "secondary-text")
        self.payload_estimate_details_label.setWordWrap(True)
        self.payload_estimate_details_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.payload_presence_label = QLabel(self.payload_estimate_group)
        self.payload_presence_label.setObjectName("directPayloadPresenceStatus")
        self.payload_presence_label.setWordWrap(True)
        self.payload_presence_label.setToolTip(
            "Logical state only. Studio does not read a physical payload-presence sensor."
        )
        self.payload_presence_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        payload_estimate_layout.addWidget(self.payload_estimate_label)
        payload_estimate_layout.addWidget(self.payload_estimate_details_label)
        payload_estimate_layout.addWidget(self.payload_presence_label)
        offset_row = QHBoxLayout()
        self.payload_offset_label = QLabel(self.payload_estimate_group)
        self.payload_offset_g = QDoubleSpinBox(self.payload_estimate_group)
        self.direct_payload_offset_enabled = QCheckBox(self.payload_estimate_group)
        self.direct_payload_offset_g = QDoubleSpinBox(self.payload_estimate_group)
        for field in (self.payload_offset_g, self.direct_payload_offset_g):
            field.setDecimals(3)
            field.setRange(PAYLOAD_OFFSET_MIN_MG / 1000, PAYLOAD_OFFSET_MAX_MG / 1000)
            field.setSuffix(" g")
            field.setValue(PAYLOAD_OFFSET_DEFAULT_MG / 1000)
        self.direct_payload_offset_enabled.toggled.connect(self._refresh_direct_payload_offset)
        self.direct_payload_offset_g.valueChanged.connect(self._refresh_direct_payload_offset)
        self.payload_offset_label.setBuddy(self.payload_offset_g)
        self.payload_offset_apply = QPushButton(self.payload_estimate_group)
        self.payload_offset_apply.clicked.connect(self._apply_payload_offset)
        self.payload_offset_status = QLabel(self.payload_estimate_group)
        self.payload_offset_status.setWordWrap(True)
        self.payload_offset_message = QLabel(self.payload_estimate_group)
        self.payload_offset_message.setWordWrap(True)
        for widget in (
            self.payload_offset_label, self.payload_offset_g, self.payload_offset_apply,
            self.direct_payload_offset_enabled, self.direct_payload_offset_g,
        ):
            offset_row.addWidget(widget)
        offset_row.addStretch()
        payload_estimate_layout.addLayout(offset_row)
        payload_estimate_layout.addWidget(self.payload_offset_status)
        payload_estimate_layout.addWidget(self.payload_offset_message)
        limits_layout = QHBoxLayout()
        self.payload_range_enabled = QCheckBox("Classify payload", self.payload_estimate_group)
        limits_layout.addWidget(self.payload_range_enabled)
        self.payload_target_g = QDoubleSpinBox(self.payload_estimate_group)
        self.payload_tolerance_g = QDoubleSpinBox(self.payload_estimate_group)
        self.payload_overload_g = QDoubleSpinBox(self.payload_estimate_group)
        self.payload_range_enabled.setChecked(True)
        for label, field in (
            ("Target weight", self.payload_target_g),
            ("Tolerance ±", self.payload_tolerance_g),
            ("Overload ≥", self.payload_overload_g),
        ):
            field.setRange(0, 1_000_000)
            field.setDecimals(3)
            field.setSuffix(" g")
            field.setAccessibleName(label)
            limits_layout.addWidget(QLabel(label, self.payload_estimate_group))
            limits_layout.addWidget(field)
        self.payload_target_g.setValue(self._saved_payload_setting("payload/target_g", 132.0))
        self.payload_tolerance_g.setValue(
            self._saved_payload_setting("payload/tolerance_g", 65.0)
        )
        self.payload_overload_g.setValue(
            self._saved_payload_setting("payload/overload_g", 400.0)
        )
        self.payload_target_g.valueChanged.connect(self._refresh_payload_range)
        self.payload_tolerance_g.valueChanged.connect(self._refresh_payload_range)
        self.payload_overload_g.valueChanged.connect(self._refresh_payload_range)
        self.payload_target_g.valueChanged.connect(self._save_payload_settings)
        self.payload_tolerance_g.valueChanged.connect(self._save_payload_settings)
        self.payload_overload_g.valueChanged.connect(self._save_payload_settings)
        self.payload_good_range_label = QLabel(self.payload_estimate_group)
        limits_layout.addStretch()
        payload_estimate_layout.addLayout(limits_layout)
        payload_estimate_layout.addWidget(self.payload_good_range_label)
        self.payload_range_enabled.toggled.connect(self._refresh_payload_range)
        self._refresh_payload_range()
        self._on_payload_presence_changed(self._sequence_runner.payload_presence)
        diagnostics_page_layout.addWidget(self.payload_estimate_group)
        self.rtu_group = QGroupBox(self.diagnostics_page)
        rtu_layout = QVBoxLayout(self.rtu_group)
        rtu_layout.setContentsMargins(6, 4, 6, 4)
        rtu_layout.setSpacing(2)
        self.rtu_readout_label = QLabel(self.rtu_group)
        self.rtu_readout_label.setWordWrap(True)
        self.rtu_readout_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.rtu_readout_label.setToolTip(_TEXT["en"]["rtu_tooltip"])
        rtu_layout.addWidget(self.rtu_readout_label)
        diagnostics_page_layout.addWidget(self.rtu_group)
        diagnostics_page_layout.addStretch(1)
        self.tabs.addTab(self.diagnostics_page, _TEXT["en"]["tab_diagnostics"])

        self.axis_trends_page = AxisTrendPlot(self.tabs, language=self._language)
        self.axis_trends_page.setObjectName("directAxisTrends")
        self.tabs.addTab(self.axis_trends_page, _TEXT["en"]["tab_trends"])

        self.home_speed_page = QWidget(self.tabs)
        self.home_speed_page.setObjectName("directHomeSpeedPage")
        home_speed_layout = QVBoxLayout(self.home_speed_page)
        home_speed_layout.setContentsMargins(6, 6, 6, 6)
        home_speed_layout.setSpacing(8)
        self.home_speed_group = QGroupBox(self.home_speed_page)
        self.home_speed_group.setObjectName("directHomeSpeedGroup")
        home_speed_group_layout = QVBoxLayout(self.home_speed_group)
        home_speed_group_layout.setContentsMargins(8, 8, 8, 8)
        home_speed_group_layout.setSpacing(8)
        self.home_speed_help_label = QLabel(self.home_speed_group)
        self.home_speed_help_label.setObjectName("directHomeSpeedHelp")
        self.home_speed_help_label.setWordWrap(True)
        home_speed_group_layout.addWidget(self.home_speed_help_label)

        home_speed_grid = QGridLayout()
        home_speed_grid.setHorizontalSpacing(12)
        home_speed_grid.setVerticalSpacing(6)
        self.home_speed_axis_header = QLabel(self.home_speed_group)
        self.home_speed_rpm_header = QLabel(self.home_speed_group)
        home_speed_grid.addWidget(self.home_speed_axis_header, 0, 0)
        home_speed_grid.addWidget(self.home_speed_rpm_header, 0, 1)
        self.home_speed_spins: list[QSpinBox] = []
        self.home_speed_status_labels: list[QLabel] = []
        for axis, default_rpm in enumerate((60, 60, 180)):
            axis_label = QLabel(f"J{axis + 1}", self.home_speed_group)
            axis_label.setObjectName(f"directHomeSpeedAxis{axis + 1}")
            rpm_spin = QSpinBox(self.home_speed_group)
            rpm_spin.setObjectName(f"directHomeSpeedRpm{axis + 1}")
            rpm_spin.setRange(1, 3000)
            rpm_spin.setValue(default_rpm)
            rpm_spin.setSuffix(" RPM")
            rpm_spin.setMinimumHeight(30)
            rpm_spin.setToolTip(self._t("home_speed_help"))
            state_label = QLabel(self.home_speed_group)
            state_label.setObjectName(f"directHomeSpeedStatus{axis + 1}")
            state_label.setWordWrap(True)
            state_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            home_speed_grid.addWidget(axis_label, axis + 1, 0)
            home_speed_grid.addWidget(rpm_spin, axis + 1, 1)
            home_speed_grid.addWidget(state_label, axis + 1, 2)
            self.home_speed_spins.append(rpm_spin)
            self.home_speed_status_labels.append(state_label)
        home_speed_group_layout.addLayout(home_speed_grid)
        self.home_speed_write_button = QPushButton(self.home_speed_group)
        self.home_speed_write_button.setObjectName("directHomeSpeedWriteButton")
        self.home_speed_write_button.setMinimumHeight(34)
        home_speed_group_layout.addWidget(self.home_speed_write_button)
        self.home_speed_summary_label = QLabel(self.home_speed_group)
        self.home_speed_summary_label.setObjectName("directHomeSpeedSummary")
        self.home_speed_summary_label.setWordWrap(True)
        self.home_speed_summary_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        home_speed_group_layout.addWidget(self.home_speed_summary_label)
        home_speed_layout.addWidget(self.home_speed_group, 0, Qt.AlignmentFlag.AlignTop)
        home_speed_layout.addStretch(1)
        self.home_speed_tab = self.home_speed_page
        self.tabs.addTab(self.home_speed_page, _TEXT["en"]["tab_home_speed"])
        layout.addWidget(self.tabs, 1)
        self._update_do_hardware_editing()

        self.connect_button.clicked.connect(self.connect_direct)
        self.disconnect_button.clicked.connect(self.disconnect)
        self.arm_button.clicked.connect(self._arm_controls)
        self.disarm_button.clicked.connect(self._disarm_controls)
        self.reset_fault_button.clicked.connect(self._reset_psoc_fault)
        self.stop_button.clicked.connect(self._send_stop)
        self.enable_button.clicked.connect(lambda: self._submit("enable"))
        self.disable_button.clicked.connect(lambda: self._submit("disable"))
        self.jog_plus_button.clicked.connect(lambda: self._submit("jog_plus"))
        self.jog_minus_button.clicked.connect(lambda: self._submit("jog_minus"))
        self.read_home_config_button.clicked.connect(self._read_home_config)
        self.home_offset_button.clicked.connect(self._home_offset)
        self.home_offset_all_button.clicked.connect(self._home_offset_all)
        self.home_speed_write_button.clicked.connect(self._write_home_speed)
        for spin in self.home_speed_spins:
            spin.valueChanged.connect(self._on_home_speed_inputs_changed)
        self.axis_combo.currentIndexChanged.connect(self._on_home_inputs_changed)
        for spin in (self.home_target_spin, self.home_speed_spin, self.acceleration_spin):
            spin.valueChanged.connect(self._on_home_inputs_changed)
        self.write_ao_button.clicked.connect(lambda _checked=False: self._write_ao())
        self.ao_channel_combo.currentIndexChanged.connect(self._update_ao_range)

        self._freshness_timer = QTimer(self)
        self._freshness_timer.setInterval(100)
        self._freshness_timer.timeout.connect(self._refresh_frame_age)
        for button, role in (
            (self.connect_button, "primary"),
            (self.disconnect_button, "secondary"),
            (self.arm_button, "primary"),
            (self.disarm_button, "secondary"),
            (self.reset_fault_button, "secondary"),
            (self.stop_button, "stop"),
            (self.relay_recovery_button, "secondary"),
            (self.enable_button, "primary"),
            (self.disable_button, "secondary"),
            (self.write_ao_button, "primary"),
            (self.home_offset_button, "primary"),
            (self.home_offset_all_button, "primary"),
            (self.home_speed_write_button, "primary"),
        ):
            apply_role(button, role)
        self._render_text()
        self._set_connected_ui(False)

    @property
    def is_connected(self) -> bool:
        return self._worker is not None or self._connecting

    @property
    def backend_mode(self) -> str:
        """Return the selected command transport, not the editor's project mode."""
        return self._backend_mode

    @property
    def backend_label(self) -> str:
        return self._backend_label

    @property
    def backend_endpoint(self) -> str:
        return self._backend_endpoint

    def configure_backend(
        self,
        backend_mode: str,
        *,
        client_factory: Callable | None = None,
        service_factory: Callable | None = None,
        endpoint: str = "",
    ) -> None:
        """Select one explicit panel backend while disconnected.

        Direct mode retains its fixed Unit-100 client. CODESYS requires both
        injected OPC UA factories and the caller-provided validated endpoint;
        it never falls back to the Direct PSoC network client.
        """
        if self.is_connected or self.sequence_active:
            raise RuntimeError("Disconnect and finish the active sequence before changing the control backend")
        if backend_mode == "direct_psoc":
            if client_factory is None:
                client_factory = _default_client_factory
            if service_factory is None:
                service_factory = _default_service_factory
            label = "Direct PSoC"
            target = ""
        elif backend_mode == "codesys":
            if not callable(client_factory) or not callable(service_factory):
                raise ValueError("CODESYS OPC UA requires explicit client and service factories")
            if not isinstance(endpoint, str) or not endpoint.strip():
                raise ValueError("CODESYS OPC UA requires a validated endpoint")
            label = "CODESYS OPC UA control"
            target = endpoint.strip()
        else:
            raise ValueError("Unsupported control backend")
        self._client_factory = client_factory
        self._service_factory = service_factory
        self._backend_mode = backend_mode
        self._backend_label = label
        self._backend_endpoint = target
        self._sequence_runner.set_backend_mode(backend_mode)
        self._update_jog_step_range()
        self.backend_mode_changed.emit(backend_mode)
        self._render_text()
        self._render_connection_status()

    def teach_drive_control_state(self, mask: int) -> dict[str, object]:
        """Return current Teach readiness from fresh feedback and confirmed drive masks."""
        axis_states: list[str] = []
        snapshot = self._last_snapshot
        words = self._snapshot_words(snapshot) if snapshot is not None else None
        for axis in range(3):
            bit = 1 << axis
            if words is None or not self._axis_manual_data_fresh(axis):
                axis_states.append(self._t("unknown"))
                continue
            status = words[106 + axis]
            drive_status = (
                self._t("stopped_state")
                if status == 0x0001
                else self._t("drive_status_value").format(value=status)
            )
            if self._enable_state_received and self._enable_known_mask & bit:
                command_state = self._t(
                    "enable_command_confirmed_on"
                    if self._enabled_axis_mask & bit
                    else "enable_command_confirmed_off"
                )
            else:
                command_state = self._t("enable_command_unknown")
            axis_states.append(f"{drive_status} · {command_state}")

        blocked_reason = None
        if type(mask) is not int or not 1 <= mask <= 0x0007:
            blocked_reason = self._t("teach_state_mask_invalid")
        elif not self._connected or not self.is_connected or self._closing:
            blocked_reason = self._t("teach_state_disconnected")
        elif not self._armed:
            blocked_reason = self._t("teach_state_unarmed")
        elif (
            self._busy or self._action_waiting
            or self._home_offset_flow is not None
            or self._home_speed_flow is not None
        ):
            blocked_reason = self._t("teach_state_busy")
        elif self.sequence_active:
            blocked_reason = self._t("teach_state_sequence")
        elif not self._snapshot_controls_fresh():
            blocked_reason = self._t("teach_state_feedback").format(axis="J1/J2/J3")

        selected_axes = tuple(axis for axis in range(3) if mask & (1 << axis)) \
            if type(mask) is int and 1 <= mask <= 0x0007 else ()
        if blocked_reason is None:
            for axis in selected_axes:
                if not self._axis_manual_data_fresh(axis):
                    blocked_reason = self._t("teach_state_feedback").format(axis=f"J{axis + 1}")
                    break
        known = bool(
            selected_axes
            and self._enable_state_received
            and (self._enable_known_mask & mask) == mask
        )
        enabled = bool(known and (self._enabled_axis_mask & mask) == mask)
        selected_stopped = bool(
            words is not None
            and selected_axes
            and all(words[106 + axis] == 0x0001 for axis in selected_axes)
        )
        # An explicit Hold request is also the recovery action when the
        # enable mask is unknown (for example after reconnect), or when the
        # service latch requires a fresh all-axis confirmation.
        can_hold = bool(
            blocked_reason is None
            and (not known or not enabled or self._teach_hold_required)
        )
        can_release = bool(
            blocked_reason is None
            and known
            and enabled
            and selected_stopped
            and not self._teach_hold_required
        )
        reason = blocked_reason or ""
        if not reason and self._teach_hold_required:
            reason = self._t("teach_state_hold_required")
        elif not reason and not known:
            reason = self._t("teach_state_hold_to_confirm")
        elif not reason and not selected_stopped:
            reason = self._t("teach_state_stopped")
        elif not reason and not enabled and not can_hold:
            reason = self._t("teach_state_not_enabled")
        elif not reason and enabled and not can_hold and not can_release:
            reason = self._t("teach_state_not_enabled")
        return {
            "can_release": can_release,
            "can_hold": can_hold,
            "reason": reason,
            "axis_states": tuple(axis_states),
        }

    def request_teach_drive_state(self, enabled: bool, axis_mask: int) -> bool:
        """Queue a masked drive hold/release request through the existing worker."""
        if type(enabled) is not bool or type(axis_mask) is not int or not 1 <= axis_mask <= 0x0007:
            return False
        state = self.teach_drive_control_state(axis_mask)
        if not state["can_hold" if enabled else "can_release"]:
            if state["reason"]:
                self.command_status_label.setText(
                    f"{self._t('command_status')}: {state['reason']}"
                )
            self.teach_drive_state_changed.emit()
            return False
        self._teach_drive_request_sequence += 1
        token = f"teach-drive:{self._teach_drive_request_sequence}"
        accepted = self._request_action(
            "teach_drive_state", enabled, axis_mask, token=token
        )
        if accepted:
            self._pending_teach_drive_state = (
                token, enabled, axis_mask, False, self._enable_state_generation
            )
        self.teach_drive_state_changed.emit()
        return accepted

    @property
    def sequence_active(self) -> bool:
        """Whether a legacy sequence or hosted SFC owns the command lease."""
        return self._sequence_runner.active or self.sfc_active

    @property
    def sfc_active(self) -> bool:
        """Whether the hosted chart still owns the existing runner lease."""
        host = getattr(self, "_hosted_sfc", None)
        return bool(
            getattr(self, "_pending_hosted_sfc_start", None) is not None
            or (host is not None and host.active)
        )

    @property
    def sequence_recovery_pending(self) -> bool:
        """Whether the sequence can reconnect for observation only."""
        return self._sequence_runner.state == "unresolved"

    @property
    def sfc_recovery_pending(self) -> bool:
        """Whether a lost transport left the hosted SFC lease unresolved."""
        host = getattr(self, "_hosted_sfc", None)
        return bool(host is not None and host.state is HostedSfcState.UNRESOLVED)

    def start_sfc(
        self,
        chart,
        *,
        confirmed_exclusive_control: bool,
        physical_dispatch_authorized: bool = False,
        authorized_backend: str | None = None,
        draft_chart_supplier: Callable[[], object] | None = None,
    ) -> bool:
        """Start a validated Studio-hosted SFC over the panel's existing runner."""
        if confirmed_exclusive_control is not True:
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: exclusive control was not confirmed."
            )
            return False
        if type(physical_dispatch_authorized) is not bool:
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: physical dispatch authorization must be explicit."
            )
            return False
        if authorized_backend is not None and (
            type(authorized_backend) is not str
            or authorized_backend not in {"direct_psoc", "codesys"}
        ):
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: authorized backend is invalid."
            )
            return False
        if authorized_backend is not None and self._backend_mode != authorized_backend:
            self.status_changed.emit(
                f"Studio-hosted SFC start blocked: this build authorizes {authorized_backend} only."
            )
            return False
        if draft_chart_supplier is not None and not callable(draft_chart_supplier):
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: draft chart supplier is invalid."
            )
            return False
        if self.sequence_active:
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: another sequence lease is active."
            )
            return False
        if self._emergency_active is True:
            self.status_changed.emit("SFC start blocked · Emergency active.")
            return False
        if (
            self._home_offset_flow is not None
            or self._home_speed_flow is not None
            or self._pending_teach_drive_state is not None
        ):
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: a Home or Teach flow is active."
            )
            return False
        if draft_chart_supplier is not None:
            try:
                if draft_chart_supplier() != chart:
                    self.status_changed.emit(
                        "Studio-hosted SFC start blocked: the chart changed during confirmation."
                    )
                    return False
            except Exception as exc:
                self.status_changed.emit(
                    f"Studio-hosted SFC start blocked: the current chart could not be checked ({exc})."
                )
                return False
        reason = self._direct_sequence_precondition(for_pending=False)
        words = self._snapshot_words(self._last_snapshot)
        freshness_pending = bool(
            self._backend_mode == "codesys"
            and reason in (None, _SFC_FRESHNESS_PRECONDITION)
            and (words is None or words[80] == DIRECT_DI_MAP_VERSION)
        )
        if reason and not freshness_pending:
            self.status_changed.emit(f"Studio-hosted SFC start blocked: {reason}.")
            return False
        if words is not None and words[80] != DIRECT_DI_MAP_VERSION:
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: fresh map-v8 DI evidence is unavailable."
            )
            return False
        if words is None and not freshness_pending:
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: fresh map-v8 DI evidence is unavailable."
            )
            return False
        has_payload_estimate = any(
            getattr(action, "payload_estimate", False) is True
            for step in chart.steps
            for action in step.entry_actions
        )
        payload_limits = None
        if self.payload_range_enabled.isChecked():
            payload_config_error = self._payload_configuration_error()
            if has_payload_estimate and payload_config_error is not None:
                self.status_changed.emit(
                    "Studio-hosted SFC start blocked: "
                    f"{payload_config_error} No chart action was queued."
                )
                return False
            if payload_config_error is None:
                payload_limits = self._payload_range_values()

        try:
            host = StudioHostedSfcAdapter(
                chart,
                runner=self._sequence_runner,
                session_supplier=self._direct_sequence_session,
                connection_session_supplier=self._direct_sequence_transport_session,
                runtime_session_id_supplier=self._sfc_runtime_session_id,
                observation_supplier=self._sfc_di_observation,
                status_changed=self._on_hosted_sfc_status,
                backend_mode=self._backend_mode,
                clock_ms=self._monotonic_ms,
                physical_dispatch_authorized=physical_dispatch_authorized,
                authorized_backend=authorized_backend,
                payload_limits=payload_limits,
                payload_mass_supplier=self._adjusted_payload_result_mass,
            )
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            self.status_changed.emit(f"Studio-hosted SFC start blocked: {exc}")
            return False

        if (
            self._backend_mode == "codesys"
            and has_payload_estimate
            and not getattr(self._last_snapshot, "payload_inference_supported", False)
        ):
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: the connected PLC/PSoC does not expose "
                "payload estimation. No chart action was queued."
            )
            return False

        if self._backend_mode == "codesys" and not self._sfc_chart_motion_axes_confirmed(chart):
            self.status_changed.emit(
                "Studio-hosted SFC start blocked: all chart motion axes require "
                "confirmed Teach HOLD / Enable DONE in this connection. "
                "No chart action was queued."
            )
            return False
        self._hosted_sfc = host
        self._hosted_sfc_control_owner_id = None
        self._pending_hosted_child_statuses.clear()
        if freshness_pending:
            control_session = self._direct_sequence_session()
            transport_session = self._direct_sequence_transport_session()
            control_owner_session_id = self._direct_sequence_control_owner_identity()
            runtime_session_id = self._sfc_runtime_session_id()
            if (
                control_session is None
                or transport_session is None
                or control_owner_session_id is None
                or runtime_session_id is None
            ):
                self._hosted_sfc = None
                self.status_changed.emit(
                    "Studio-hosted SFC start blocked: CODESYS control/transport identity is unavailable."
                )
                return False
            self._pending_hosted_sfc_start = _PendingHostedSfcStart(
                chart=chart,
                host=host,
                backend=self._backend_mode,
                control_session=control_session,
                transport_session=transport_session,
                control_owner_session_id=control_owner_session_id,
                runtime_session_id=runtime_session_id,
                baseline_control_generation=self._current_sfc_control_generation(),
                deadline_ms=self._monotonic_ms() + SFC_FRESH_START_TIMEOUT_MS,
                draft_chart_supplier=draft_chart_supplier,
                freshness_diagnostic=self._sfc_freshness_diagnostic(
                    self._last_snapshot,
                    self._latest_sfc_source_pair[1]
                    if isinstance(self._latest_sfc_source_pair, tuple)
                    and len(self._latest_sfc_source_pair) == 2
                    else None,
                ),
            )
            self._on_hosted_sfc_status(
                HostedSfcStatus(
                    HostedSfcState.IDLE,
                    None,
                    None,
                    "Waiting up to 1 second for a distinct CODESYS map-v8 control frame "
                    "that passes the existing freshness gate; "
                    + self._pending_hosted_sfc_start.freshness_diagnostic,
                )
            )
            self._set_controls_enabled(self._armed)
            self._update_safety_buttons()
            return True

        started = host.start(self._monotonic_ms())
        if started and host.active and self._backend_mode == "codesys":
            self._hosted_sfc_control_owner_id = self._direct_sequence_control_owner_identity()
        if not host.active:
            self._sequence_timer.stop()
        self._set_controls_enabled(self._armed)
        self._update_safety_buttons()
        return started

    def _sfc_chart_motion_axes_confirmed(self, chart) -> bool:
        mask = 0
        for step in chart.to_mapping()["steps"]:
            mask |= self._sequence_motion_mask({"blocks": step["entry_actions"]})
        confirmed = self._enable_known_mask & self._enabled_axis_mask
        return not mask or (
            self._enable_state_received and confirmed & mask == mask
        )

    def _current_sfc_control_generation(self) -> int | None:
        pair = self._latest_sfc_source_pair
        if not isinstance(pair, tuple) or len(pair) != 2:
            return None
        generation = getattr(pair[1], "generation", None)
        return generation if type(generation) is int else None

    def _direct_sequence_control_owner_identity(self) -> int | None:
        """Read only the service's public exact OPC UA owner-session identity."""
        if self._backend_mode != "codesys":
            return None
        try:
            service = getattr(self._worker, "_service", None)
            if getattr(service, "owns_control_session", False) is not True:
                return None
            owner_id = getattr(service, "owned_control_session_id", None)
        except Exception:
            return None
        return (
            owner_id
            if type(owner_id) is int and 1 <= owner_id <= 0xFFFF_FFFF
            else None
        )

    def _sfc_freshness_diagnostic(self, snapshot, frame) -> str:
        """Describe current stale evidence without changing the command gate."""
        try:
            now = time.monotonic()
            words = self._snapshot_words(snapshot) if snapshot is not None else None
            version = words[80] if words is not None else "unavailable"
            generation = getattr(frame, "generation", "unavailable")
            gateway_age = getattr(frame, "gateway_age_ms", "unavailable")
            changed_at = getattr(frame, "changed_at_monotonic_s", None)
            try:
                frame_age = (
                    "unknown" if changed_at is None
                    else f"{(now - float(changed_at)) * 1000:.0f}ms"
                )
            except (TypeError, ValueError, OverflowError):
                frame_age = "unknown"
            timestamps = getattr(snapshot, "input_word_received_monotonic_s", ())
            stale = []
            ages = []
            for offset in _REQUIRED_MOTION_OFFSETS:
                try:
                    received = timestamps[offset]
                    age = (now - float(received)) * 1000
                    ages.append(age)
                    fresh = math.isfinite(age) and 0 <= age < STALE_AFTER_MS
                    if not fresh:
                        stale.append(f"IR{offset}={age:.0f}ms")
                except (IndexError, TypeError, ValueError, OverflowError):
                    stale.append(f"IR{offset}=unavailable")
            freshness = ", ".join(stale[:8])
            if not stale:
                freshness = (
                    f"none (max_age={max(ages):.0f}ms)"
                    if len(ages) == len(_REQUIRED_MOTION_OFFSETS)
                    else "required word ages unavailable"
                )
            if len(stale) > 8:
                freshness += f" (+{len(stale) - 8} more)"
            return (
                f"map={version}, control_generation={generation}, gateway_age_ms={gateway_age}, "
                f"control_frame_age={frame_age}, stale_required_words=[{freshness}], "
                f"gate=<{STALE_AFTER_MS}ms"
            )
        except Exception:
            return (
                f"fresh supported map/motion feedback is unavailable; "
                f"required receive-age gate is <{STALE_AFTER_MS}ms"
            )

    def _cancel_pending_hosted_sfc_start(self, reason: str) -> bool:
        pending = self._pending_hosted_sfc_start
        if pending is None:
            return False
        self._pending_hosted_sfc_start = None
        if self._hosted_sfc is pending.host:
            self._hosted_sfc = None
        message = f"Pending CODESYS SFC start cancelled: {reason}"
        self._on_hosted_sfc_status(
            HostedSfcStatus(HostedSfcState.IDLE, None, None, message)
        )
        self.status_changed.emit(message)
        return True

    def _check_pending_hosted_sfc_start(self, frame=None) -> bool:
        """Cancel expired or changed starts; admit only a new, fully fresh frame."""
        pending = self._pending_hosted_sfc_start
        if pending is None:
            return False
        now_ms = self._monotonic_ms()
        if now_ms >= pending.deadline_ms:
            self._cancel_pending_hosted_sfc_start(
                "the 1 second fresh-frame wait expired; "
                + pending.freshness_diagnostic
            )
            return False
        if self._backend_mode != pending.backend:
            self._cancel_pending_hosted_sfc_start("the selected backend changed")
            return False
        if frame is None:
            return False

        generation = getattr(frame, "generation", None)
        if type(generation) is not int or generation == pending.baseline_control_generation:
            return False
        if generation <= 0 or generation & 1:
            self._cancel_pending_hosted_sfc_start(
                "the CODESYS control-frame generation is invalid"
            )
            return False

        current_owner_id = self._direct_sequence_control_owner_identity()
        if (
            current_owner_id != pending.control_owner_session_id
            or getattr(frame, "owner_session", None) != pending.control_owner_session_id
        ):
            self._cancel_pending_hosted_sfc_start(
                "the exact PLC control owner changed or the frame belongs to another owner"
            )
            return False

        try:
            if (
                self._direct_sequence_session() != pending.control_session
                or self._direct_sequence_transport_session() != pending.transport_session
                or self._sfc_runtime_session_id() != pending.runtime_session_id
            ):
                self._cancel_pending_hosted_sfc_start(
                    "the captured CODESYS control or transport identity changed"
                )
                return False
        except Exception:
            self._cancel_pending_hosted_sfc_start(
                "the captured CODESYS control or transport identity is unavailable"
            )
            return False

        if pending.draft_chart_supplier is not None:
            try:
                if pending.draft_chart_supplier() != pending.chart:
                    self._cancel_pending_hosted_sfc_start(
                        "the chart draft changed while waiting for fresh feedback"
                    )
                    return False
            except Exception:
                self._cancel_pending_hosted_sfc_start(
                    "the current chart draft could not be verified"
                )
                return False

        snapshot = self._last_snapshot
        words = self._snapshot_words(snapshot) if snapshot is not None else None
        if words is None or words[80] != DIRECT_DI_MAP_VERSION:
            self._cancel_pending_hosted_sfc_start(
                "the newer frame does not carry supported map-v8 feedback"
            )
            return False
        reason = self._direct_sequence_precondition(for_pending=False)
        if reason == _SFC_FRESHNESS_PRECONDITION or not self._snapshot_controls_fresh():
            pending.baseline_control_generation = generation
            pending.freshness_diagnostic = self._sfc_freshness_diagnostic(
                snapshot, frame
            )
            return False
        if reason:
            self._cancel_pending_hosted_sfc_start(
                f"the fresh frame failed the existing SFC precondition: {reason}"
            )
            return False
        if not self._sfc_chart_motion_axes_confirmed(pending.chart):
            self._cancel_pending_hosted_sfc_start(
                "chart motion axes no longer have confirmed Teach HOLD / Enable DONE"
            )
            return False

        # Recheck the immutable accepted chart and runner validation contract
        # immediately before start. No physical child can be queued before this.
        host = pending.host
        self._pending_hosted_sfc_start = None
        started = host.start(
            now_ms,
            expected_session=pending.control_session,
            expected_connection_session=pending.transport_session,
            expected_runtime_session_id=pending.runtime_session_id,
        )
        if not started or not host.active:
            if self._hosted_sfc is host:
                self._hosted_sfc = None
            self._on_hosted_sfc_status(host.status)
            self._set_controls_enabled(self._armed)
            self._update_safety_buttons()
            return False
        self._hosted_sfc_control_owner_id = pending.control_owner_session_id
        return True

    def stop_sfc(self, reason: str = "operator_stop") -> bool:
        """Stop the active chart through its captured, correlated runner lease."""
        if self._pending_hosted_sfc_start is not None:
            return self._cancel_pending_hosted_sfc_start(
                "operator STOP cancelled the start before any runner action was issued"
            )
        host = self._hosted_sfc
        if host is None or not host.active:
            return False
        if host.state in {HostedSfcState.STOPPING, HostedSfcState.UNRESOLVED}:
            return False
        try:
            return host.stop(self._monotonic_ms(), reason)
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _monotonic_ms() -> int:
        return int(time.monotonic() * 1000)

    def _sfc_runtime_session_id(self) -> str | None:
        """Name the existing backend/control/transport lease, never a source boot."""
        control_session = self._direct_sequence_session()
        transport_session = self._direct_sequence_transport_session()
        if control_session is None or transport_session is None:
            return None
        owner_session_id = (
            self._direct_sequence_control_owner_identity()
            if self._backend_mode == "codesys"
            else None
        )
        if self._backend_mode == "codesys" and owner_session_id is None:
            return None
        return repr(
            (self._backend_mode, control_session, transport_session, owner_session_id)
        )

    def _sfc_di_observation(self):
        pair = self._latest_sfc_source_pair
        if not isinstance(pair, tuple) or len(pair) != 2:
            return None
        snapshot, frame = pair
        session_id = self._sfc_runtime_session_id()
        if session_id is None:
            return None
        try:
            if self._backend_mode == "codesys":
                owner_session_id = self._direct_sequence_control_owner_identity()
                if (
                    owner_session_id is None
                    or not _control_frame_matches_snapshot(snapshot, frame)
                    or frame.owner_session != owner_session_id
                ):
                    return None
                return adapt_codesys_di_observation(
                    frame,
                    session_id=session_id,
                    received_at_ms=self._monotonic_ms(),
                    expected_owner_session_id=owner_session_id,
                )

            if frame is not None:
                return None
            received_times = tuple(snapshot.input_word_received_monotonic_s)
            if (
                len(snapshot.words) != DIRECT_INPUT_WORDS
                or len(received_times) != DIRECT_INPUT_WORDS
            ):
                return None
            received_s = received_times[4]
            rtt_ms = snapshot.fc04_elapsed_ms
            if (
                type(received_s) not in (int, float)
                or not math.isfinite(received_s)
                or type(rtt_ms) not in (int, float)
                or not math.isfinite(rtt_ms)
                or rtt_ms <= 0
            ):
                return None
            return adapt_direct_di_observation(
                snapshot,
                session_id=session_id,
                received_at_ms=math.ceil(received_s * 1000),
                transport_age_bound_ms=math.ceil(rtt_ms) + 1,
            )
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None

    def _on_hosted_sfc_status(self, status: HostedSfcStatus) -> None:
        if not isinstance(status, HostedSfcStatus):
            return
        if isinstance(status.message, str) and status.message.startswith("SFC TRACE "):
            self.status_changed.emit(status.message)
        self.sfc_status_changed.emit(status)
        host_state = status.state.value
        ui_state = {
            "idle": "idle",
            "running": "running",
            "stopping": "stopping",
            "unresolved": "unresolved",
            "completed": "completed",
            "stopped": "stopped",
            "failed": "failed",
        }.get(host_state, "unresolved")
        snapshot = status.runtime_snapshot
        current_id = None
        if snapshot is not None:
            current_id = snapshot.active_action_id or snapshot.active_step_id
        self.sequence_status_changed.emit(
            DirectSequenceStatus(
                state=ui_state,
                mode=self._backend_mode,
                current_block_id=current_id,
                completed_blocks=0,
                total_blocks=0,
                message=f"Studio-hosted SFC: {status.message}",
            )
        )
        if self.sfc_active or self._sequence_runner.active:
            if not self._sequence_timer.isActive():
                self._sequence_timer.start()
        else:
            self._sequence_timer.stop()
        self._set_controls_enabled(self._armed)
        self._update_safety_buttons()

    def _advance_sfc_and_runner(self) -> None:
        """Tick hosted input first; never double-tick a just-started child."""
        host = self._hosted_sfc
        if self._emergency_active is True:
            if self._pending_hosted_sfc_start is not None or (
                host is not None and host.active
                and host.state not in {HostedSfcState.STOPPING, HostedSfcState.UNRESOLVED}
            ):
                self.stop_sfc("emergency_input")
                return
            if not self.sfc_active and self._sequence_runner.state == "running":
                self.stop_sequence()
                return
        if self._pending_hosted_sfc_start is not None:
            self._check_pending_hosted_sfc_start()
        host = self._hosted_sfc
        runner_was_active = self._sequence_runner.active
        if host is not None and host.active:
            host.tick(self._monotonic_ms())
            if runner_was_active and self._sequence_runner.state in {"running", "stopping"}:
                self._sequence_runner.tick()
        elif self._sequence_runner.active:
            self._sequence_runner.tick()

    def start_sequence(
        self, document, *, confirmed_exclusive_control: bool
    ) -> bool:
        """Start a copied, validated Direct PSoC document after explicit confirmation."""
        if self._emergency_active is True:
            self.status_changed.emit("Sequence start blocked · Emergency active.")
            return False
        if self.sfc_active:
            self.status_changed.emit(
                "Sequence start blocked · Studio-hosted SFC owns the command lease."
            )
            return False
        if self._backend_mode == "codesys":
            mask = self._sequence_motion_mask(document)
            confirmed = self._enable_known_mask & self._enabled_axis_mask
            if mask and (not self._enable_state_received or confirmed & mask != mask):
                axes = ", ".join(f"J{axis + 1}" for axis in range(3) if mask & (1 << axis))
                self.status_changed.emit(
                    f"Sequence start blocked · CODESYS OPC UA · {axes} require confirmed "
                    "Enable DONE in this connection. Use Teach HOLD for these axes, wait for "
                    "confirmation, then run again. The toolbar Enable acquires the control "
                    "lease; it does not enable the drives. No sequence command was queued."
                )
                return False
        return self._sequence_runner.start(
            document,
            confirmed_exclusive_control=confirmed_exclusive_control,
        )

    @staticmethod
    def _sequence_motion_mask(document) -> int:
        """Preflight count moves, including nested repeats; runner owns validation."""
        def visit(blocks) -> int:
            mask = 0
            if not isinstance(blocks, (list, tuple)):
                return mask
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                if kind == "move_xy_counts":
                    mask |= 0x03
                elif kind == "move_z_counts":
                    mask |= 0x04
                elif kind == "move_xyz_counts":
                    mask |= 0x07
                elif kind == "repeat":
                    mask |= visit(block.get("children"))
            return mask
        return visit(document.get("blocks")) if isinstance(document, dict) else 0

    def stop_sequence(self) -> bool:
        """Stop an active sequence through one prioritized service STOP request."""
        if self.sfc_active:
            return self.stop_sfc("operator_stop")
        if not self._sequence_runner.active:
            return False
        return self._sequence_runner.request_stop()

    def set_embedded_controls(self, embedded: bool) -> None:
        """Hide duplicate connection/arm status and elide details in the shell."""
        self._embedded_controls = bool(embedded)
        self._connection_actions_row.setVisible(not self._embedded_controls)
        self._safety_actions_row.setVisible(not self._embedded_controls)
        self._connection_arm_status_row.setVisible(not self._embedded_controls)
        for label in (
            self.motion_readout_label,
            self.drive_state_label,
            self.command_status_label,
        ):
            label.set_compact_display(self._embedded_controls)
        self._update_drive_state_label()

    def set_do_channel_names(self, names: Mapping[int, str]) -> None:
        """Show project DO aliases without changing telemetry or command routing.

        Keys are zero-based channel indexes. Unknown or blank names are ignored.
        """
        normalized: dict[int, str] = {}
        if isinstance(names, Mapping):
            for channel, name in names.items():
                if type(channel) is int and 0 <= channel < self.digital_table.rowCount():
                    if isinstance(name, str) and name.strip():
                        normalized[channel] = name.strip()
        self._do_channel_names = normalized
        for channel in range(self.digital_table.rowCount()):
            self._render_do_channel_name(channel)

    @property
    def damaged_do_channels(self) -> frozenset[int]:
        """Return the configured damaged DO channels as one-based channel numbers."""
        return frozenset(channel + 1 for channel in self._damaged_do_channels)

    def set_damaged_do_channels(self, channels: Iterable[int]) -> bool:
        """Configure the local DO health annotation while fully disconnected."""
        normalized = normalize_damaged_do_channels(channels)
        if self._hardware_status_edit_blocked():
            self._update_do_hardware_editing()
            return False
        runner_setter = getattr(self._sequence_runner, "set_damaged_do_channels", None)
        if callable(runner_setter):
            runner_setter(normalized)
        elif normalized != self.damaged_do_channels:
            raise RuntimeError("Direct sequence runner lacks set_damaged_do_channels policy")
        if normalized == self.damaged_do_channels:
            self._update_do_hardware_editing()
            return True
        self._damaged_do_channels = frozenset(channel - 1 for channel in normalized)
        for channel in range(self.digital_table.rowCount()):
            self._render_do_hardware_status(channel)
        self._set_controls_enabled(self._armed)
        self._update_do_hardware_editing()
        self.damaged_do_channels_changed.emit(self.damaged_do_channels)
        return True

    def _hardware_status_edit_blocked(self) -> bool:
        worker = self._worker
        return bool(
            self._connected
            or self.is_connected
            or self._connection_starting
            or self._closing
            or self._armed
            or self._busy
            or self._action_waiting
            or self._pending_do_tokens
            or self.sequence_active
            or getattr(worker, "_actions", ())
        )

    def _update_do_hardware_editing(self) -> None:
        blocked = self._hardware_status_edit_blocked()
        reason = self._t("hardware_status_edit_blocked") if blocked else ""
        self.hardware_status_edit_reason.setText(reason)
        self.hardware_status_edit_reason.setVisible(blocked)
        for combo in self.hardware_status_combos.values():
            combo.setEnabled(not blocked)
            annotation = combo.property("statusAnnotationTooltip") or ""
            combo.setToolTip("\n".join(value for value in (reason, annotation) if value))

    def _on_do_hardware_status_changed(self, channel: int) -> None:
        combo = self.hardware_status_combos[channel]
        if self._hardware_status_edit_blocked():
            self._render_do_hardware_status(channel)
            self._update_do_hardware_editing()
            return
        damaged = self.damaged_do_channels
        one_based_channel = channel + 1
        if combo.currentData() == 1:
            updated = damaged | {one_based_channel}
        else:
            updated = damaged - {one_based_channel}
        self.set_damaged_do_channels(updated)

    def _do_channel_label(self, channel: int) -> str:
        base = f"DO{channel + 1}"
        name = self._do_channel_names.get(channel)
        return f"{base} · {name}" if name else base

    def _render_do_channel_name(self, channel: int) -> None:
        item = self.digital_table.item(channel, 0)
        if item is None:
            item = QTableWidgetItem()
            item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter)
            self.digital_table.setItem(channel, 0, item)
        label = self._do_channel_label(channel)
        item.setText(label)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, label)
        name = self._do_channel_names.get(channel)
        detail = f" · {name}" if name else ""
        item.setToolTip(self._t("do_channel_tooltip").format(channel=channel + 1, name=detail))
        font = QFont(self.digital_table.font())
        available_width = max(1, self.digital_table.columnWidth(0) - 10)
        while font.pointSizeF() > 8.0 and QFontMetricsF(font).horizontalAdvance(label) > available_width:
            font.setPointSizeF(max(8.0, font.pointSizeF() - 0.5))
        item.setFont(font)

    def _compact_quality(self, quality: str) -> str:
        """Keep the live table scan-friendly; the tooltip retains every flag."""
        parts = [part.strip() for part in quality.split(" / ")]
        visible = [parts[0]] if parts and parts[0] else [self._t("unknown")]
        for marker in (self._t("overrange"), self._t("stale")):
            if marker in parts:
                visible.append(marker)
        return " · ".join(visible)

    def _set_do_result(self, channel: int, text: str) -> None:
        item = self.digital_table.item(channel, 7)
        if item is None:
            return
        item.setText(text)
        item.setToolTip(text if text != "—" else "")
        item.setData(Qt.ItemDataRole.AccessibleTextRole, text)

    def embedded_action_buttons(self) -> dict[str, QPushButton]:
        """Return the existing action widgets for shell-level toolbar proxies."""
        return {
            "connect": self.connect_button,
            "disconnect": self.disconnect_button,
            "enable": self.arm_button,
            "disable": self.disarm_button,
            "reset_fault": self.reset_fault_button,
            "stop": self.stop_button,
        }

    def _direct_sequence_session(self):
        session = self._direct_sequence_transport_session()
        if session is None:
            return None
        if self._backend_mode == "codesys":
            owner_id = self._direct_sequence_control_owner_identity()
            if owner_id is None:
                return None
            return session, owner_id
        return session

    def _direct_sequence_transport_session(self):
        worker = self._worker
        if (
            worker is None
            or not self._connected
            or not self.is_connected
            or self._closing
            or not self._worker_transport_connected(worker)
        ):
            return None
        session = getattr(worker, "_client_session", None)
        if session is None:
            return None
        return id(worker), session

    @staticmethod
    def _worker_transport_connected(worker) -> bool:
        service = getattr(worker, "_service", None)
        client = getattr(service, "client", None)
        return getattr(client, "connected", True) is not False

    def _direct_sequence_motion_identity(self):
        service = getattr(self._worker, "_service", None)
        return getattr(service, "active_motion_identity", None)

    def _direct_sequence_precondition(self, *, for_pending: bool = False) -> str | None:
        worker = self._worker
        if (
            worker is None
            or not self._connected
            or not self.is_connected
            or self._closing
        ):
            return "Direct PSoC connection is unavailable"
        if not self._armed or not bool(getattr(worker, "_armed", False)):
            return "Direct PSoC controls are not enabled and confirmed"
        status = str(self._drive_command_status).strip().lower()
        if status in {
            "fault", "rejected", "timeout", "timeout_stopping", "uncertain", "disconnected",
        }:
            return f"Direct service reports {status}"
        if self._busy and not for_pending:
            return "Direct PSoC motion service is busy"
        if self._action_waiting and not for_pending:
            return "Another Direct PSoC action is still pending"
        if self._home_offset_flow is not None:
            return "A Direct PSoC home/config flow is active"
        if self._home_speed_flow is not None:
            return "A Direct PSoC Home Speed write sequence is active"
        if self._pending_teach_drive_state is not None:
            return "A Direct PSoC Teach drive-state request is pending"
        snapshot = self._last_snapshot
        if snapshot is None or not self._snapshot_controls_fresh():
            return _SFC_FRESHNESS_PRECONDITION
        reason = self._snapshot_motion_block_reason(
            snapshot, time.monotonic(), require_fresh_ao=False,
            allow_active_motion=for_pending,
        )
        if reason is not None:
            return f"current Direct PSoC snapshot is not safe: {reason}"
        return None

    def _direct_sequence_stop_allowed(self) -> bool:
        worker = self._worker
        connected = bool(
            worker is not None
            and self._connected
            and self.is_connected
            and not self._closing
            and self._worker_transport_connected(worker)
        )
        if not connected:
            return False
        if self._backend_mode == "codesys":
            service = getattr(worker, "_service", None)
            return getattr(service, "owns_control_session", False) is True
        return bool(self._armed and getattr(worker, "_armed", False))

    def _direct_sequence_disarm_allowed(self) -> bool:
        return self._direct_sequence_session() is not None

    def _queue_sequence_action(self, kind: str, *args, token: str) -> bool:
        worker = self._worker
        if (
            worker is None
            or not self.is_connected
            or not self._worker_transport_connected(worker)
        ):
            return False
        accepted = bool(worker.queue_action(kind, *args, token=token))
        if accepted:
            self._remember_axis_trend_action(token, kind, args)
            if self._is_payload_inference_tag(kind, args):
                previous = getattr(self._last_snapshot, "payload_inference", None)
                self._payload_estimate_superseded_identity = self._payload_estimate_identity(previous)
                self._payload_estimate_pending = True
                self._render_payload_estimate(self._last_snapshot)
        return accepted

    @staticmethod
    def _is_payload_inference_tag(kind: str, args: tuple) -> bool:
        if kind != "write_payload_tag" or not args:
            return False
        words = args[0]
        try:
            return (
                len(words) > 7
                and type(words[7]) is int
                and bool(words[7] & PAYLOAD_TAG_INFERENCE_FLAG)
            )
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _payload_estimate_identity(result) -> tuple[int, int, int, int] | None:
        if result is None:
            return None
        values = tuple(
            getattr(result, field, None)
            for field in ("producer_boot", "session_id", "trial_id", "tag_revision")
        )
        if any(type(value) is not int for value in values):
            return None
        return values

    def _remember_axis_trend_action(self, token: str, kind: str, args: tuple) -> None:
        """Keep only motion request details needed for later accepted-command plots."""
        actual = None
        if kind == "move_counts" and len(args) >= 4 and type(args[0]) is int:
            snapshot = self._last_snapshot
            now = time.monotonic()
            if snapshot is not None and all(
                not args[0] & (1 << axis) or snapshot.motion_fresh(axis, now)
                for axis in range(3)
            ):
                actual = tuple(snapshot.actual_counts)
        if kind in {"move_counts", "home_offset_all", "stop"}:
            self._trend_pending_actions[token] = (kind, tuple(args), actual)
        elif kind == "submit" and args and args[0] in {
            "jog_plus", "jog_minus", "home_offset", "stop", "disable",
        }:
            self._trend_pending_actions[token] = (kind, tuple(args), actual)

    @staticmethod
    def _trend_targets(values) -> tuple[int | None, int | None, int | None] | None:
        if not isinstance(values, (tuple, list)) or len(values) != 3:
            return None
        if any(type(value) is not int for value in values):
            return None
        return values[0], values[1], values[2]

    def _complete_axis_trend_action(self, token: str, ok: bool) -> None:
        pending = self._trend_pending_actions.pop(token, None)
        if not ok or pending is None:
            return
        kind, args, actual = pending
        identity = self._direct_sequence_motion_identity()
        reference = {
            "sequence": getattr(identity, "sequence", None),
            "command_code": getattr(identity, "command_code", None),
        }
        try:
            if kind == "stop":
                self.axis_trends_page.clear_motion_command()
                return
            if kind == "move_counts":
                axis_mask, targets, speed_rpm = args[:3]
                parsed = self._trend_targets(targets)
                if type(axis_mask) is int and type(speed_rpm) is int:
                    axis_rpm: int | tuple[int | None, int | None, int | None] = speed_rpm
                    if parsed is not None and axis_mask.bit_count() > 1:
                        if self._backend_mode == "codesys" and not self._calibration_compatible():
                            axis_rpm = (None, None, None)
                        elif actual is None:
                            axis_rpm = (None, None, None)
                        else:
                            try:
                                axis_rpm = plan_coordinated_speeds(
                                    actual, parsed, axis_mask, speed_rpm,
                                    DEFAULT_DIRECT_CALIBRATION.motor_counts_rev,
                                )[0]
                            except (TypeError, ValueError):
                                axis_rpm = (None, None, None)
                    self.axis_trends_page.accept_motion_command(axis_mask, axis_rpm, parsed, **reference)
                return
            if kind == "home_offset_all":
                targets, speed_rpm = args[:2]
                parsed = self._trend_targets(targets)
                if parsed is not None and type(speed_rpm) is int:
                    self.axis_trends_page.accept_motion_command(0x07, speed_rpm, parsed, **reference)
                return
            command = args[0]
            if command == "stop":
                self.axis_trends_page.clear_motion_command()
            elif command == "disable":
                axis_mask = 1 << int(args[1])
                self.axis_trends_page.clear_motion_command(axis_mask)
            elif command in {"jog_plus", "jog_minus"}:
                axis = int(args[1])
                speed_rpm = int(args[3])
                # Jog target generation can include a J1/J2 coupling correction
                # in the controller; leave position error unavailable instead
                # of estimating a target in the presentation layer.
                self.axis_trends_page.accept_motion_command(1 << axis, speed_rpm, None, **reference)
            elif command == "home_offset":
                axis, target, speed_rpm = int(args[1]), int(args[2]), int(args[3])
                targets = [None, None, None]
                targets[axis] = target
                self.axis_trends_page.accept_motion_command(
                    1 << axis, speed_rpm, tuple(targets), **reference
                )
        except (IndexError, TypeError, ValueError):
            # Plot references are optional diagnostics; never affect control flow.
            return

    def _on_sequence_status(self, status: DirectSequenceStatus) -> None:
        self._update_relay_recovery_controls(status)
        host = self._hosted_sfc
        if host is not None and (host.active or self._routing_hosted_child_status):
            self._pending_hosted_child_statuses.append(status)
            if self._routing_hosted_child_status:
                return
            self._routing_hosted_child_status = True
            try:
                while self._pending_hosted_child_statuses:
                    child_status = self._pending_hosted_child_statuses.popleft()
                    current_host = self._hosted_sfc
                    if current_host is None:
                        break
                    current_host.on_child_status(child_status)
            finally:
                self._routing_hosted_child_status = False
                self._pending_hosted_child_statuses.clear()
            # The host projection owns document locking and highlighting. A
            # child completion can complete one action while the chart still
            # waits for a new DI observation.
            return
        if status.state in {"running", "stopping"}:
            if not self._sequence_timer.isActive():
                self._sequence_timer.start()
        else:
            self._sequence_timer.stop()
        self.sequence_status_changed.emit(status)
        # Reapply handler-level availability whenever the runner enters or
        # leaves its active window. The one-shot STOP control closes while a
        # STOP/disarm outcome is pending or unresolved.
        self._set_controls_enabled(self._armed)
        self._update_safety_buttons()

    def _update_relay_recovery_controls(
        self, status: DirectSequenceStatus | None = None,
    ) -> None:
        runner = self._sequence_runner
        pending = getattr(runner, "relay_recovery_pending", False) is True
        message = str(getattr(status, "message", "")).strip()
        if pending and "LAN RELAY RECOVERY:" in message:
            self._relay_recovery_status_message = message
        elif not pending:
            self._relay_recovery_status_message = ""
            self._relay_recovery_resume_requested = False

        direct_sequence_recovery = bool(
            self._backend_mode == "direct_psoc"
            and not self.sfc_active
            and runner.state == "running"
            and pending
            and self._connected
            and self.is_connected
        )
        ready = False
        readiness_reason = None
        if direct_sequence_recovery:
            reason_check = getattr(runner, "readiness_reason", None)
            if callable(reason_check):
                try:
                    readiness_reason = reason_check(for_pending=False)
                except Exception as exc:
                    readiness_reason = f"Sequence readiness could not be checked: {exc}"
            ready = readiness_reason is None and self._do_relay_sync_ready()
            if readiness_reason is None and not ready:
                readiness_reason = (
                    self.do_relay_status_label.text() or self._t("do_relay_stale")
                )
            status_message = self._relay_recovery_status_message or self._t(
                "relay_recovery_pending_status"
            )
            if readiness_reason:
                status_message = (
                    f"{status_message}\n"
                    f"{self._t('relay_recovery_waiting').format(reason=readiness_reason)}"
                )
            self.relay_recovery_status_label.setText(
                self._t("relay_recovery_status").format(message=status_message)
            )
        self._relay_recovery_row.setVisible(direct_sequence_recovery)
        self.relay_recovery_button.setText(self._t("relay_recovery_button"))
        self.relay_recovery_button.setAccessibleName(self._t("relay_recovery_button"))
        self.relay_recovery_button.setEnabled(
            direct_sequence_recovery
            and ready
            and not self._relay_recovery_resume_requested
            and callable(getattr(runner, "resume_relay_recovery", None))
        )
        display_message = self.relay_recovery_status_label.text() if direct_sequence_recovery else ""
        ui_state = (direct_sequence_recovery, self.relay_recovery_button.isEnabled(), display_message)
        if ui_state != self._last_relay_recovery_ui_state:
            self._last_relay_recovery_ui_state = ui_state
            self.relay_recovery_state_changed.emit(*ui_state)

    def _resume_relay_recovery(self) -> None:
        self._update_relay_recovery_controls()
        if not self.relay_recovery_button.isEnabled():
            return
        if not self._confirm(
            "relay_recovery_confirm_title", "relay_recovery_confirm",
        ):
            return

        # Recheck run identity after the modal dialog; runner readiness and
        # relay resynchronization are checked again by the runner itself.
        self._update_relay_recovery_controls()
        if not self.relay_recovery_button.isEnabled():
            self.command_status_label.setText(
                f"{self._t('command_status')}: "
                f"{self._t('relay_recovery_no_longer_pending')}"
            )
            return
        try:
            accepted = self._sequence_runner.resume_relay_recovery()
        except Exception as exc:
            accepted = False
            detail = f"{self._t('relay_recovery_rejected')} · {exc}"
        else:
            detail = self._t(
                "relay_recovery_accepted" if accepted is True
                else "relay_recovery_rejected"
            )
        if accepted is True:
            self._relay_recovery_resume_requested = True
        self.command_status_label.setText(
            f"{self._t('command_status')}: {detail}"
        )
        self._update_relay_recovery_controls()

    def _tick_sequence(self) -> None:
        self._advance_sfc_and_runner()
        if not self.sequence_active:
            self._sequence_timer.stop()

    def _update_drives_form_direction(self) -> None:
        if not hasattr(self, "_drives_form_layout"):
            return
        viewport = getattr(self, "_drives_viewport", None)
        if viewport is None:
            return
        preferred_side_by_side = (
            self.motion_group.minimumSizeHint().width()
            + self.home_group.minimumSizeHint().width()
            + self._drives_form_layout.spacing()
        )
        direction = (
            QBoxLayout.Direction.TopToBottom
            if viewport.width() < preferred_side_by_side
            else QBoxLayout.Direction.LeftToRight
        )
        if self._drives_form_layout.direction() != direction:
            self._drives_form_layout.setDirection(direction)
            self.drives_form_contents.updateGeometry()

    @property
    def _connecting(self) -> bool:
        return bool(getattr(self, "_connection_starting", False))

    def set_language(self, language: str) -> None:
        self._language = "th" if str(language).lower().startswith("th") else "en"
        self._render_text()
        if self._last_snapshot is not None:
            self._render_snapshot(self._last_snapshot)
        else:
            self._render_empty_axis_rows()
            self._render_di_status()
        self._render_connection_status()
        self._on_payload_presence_changed(self._payload_presence)

    def _t(self, key: str) -> str:
        if self._backend_mode == "codesys":
            overrides = {
                "arm_status": (
                    "PLC owner lease not active"
                    if self._language == "en" else "ยังไม่มี PLC owner lease"
                ),
                "armed_status": (
                    "PLC owner lease active · expires after 1,000 ms"
                    if self._language == "en" else
                    "PLC owner lease ทำงาน · หมดอายุหลัง 1,000 ms"
                ),
                "arm_confirmation_title": (
                    "Enable CODESYS manual controls?"
                    if self._language == "en" else "เปิดใช้ตัวควบคุม CODESYS หรือไม่?"
                ),
                "arm_confirmation": (
                    "Confirm that every other command producer is stopped. This control session acquires the PLC owner lease and renews it every 100 ms; the lease expires after 1,000 ms without renewal. Continue?"
                    if self._language == "en" else
                    "ยืนยันว่าหยุดแหล่งส่งคำสั่งอื่นทั้งหมดแล้ว เซสชันนี้จะขอ PLC owner lease และต่ออายุทุก 100 ms โดย lease หมดอายุหลัง 1,000 ms หากไม่มีการต่ออายุ ดำเนินการต่อหรือไม่?"
                ),
                "arm_blocked": (
                    "Enable blocked · fresh OPC UA frame or safe PLC motion state unavailable."
                    if self._language == "en" else
                    "เปิดใช้ไม่ได้ · ไม่มี OPC UA frame ใหม่หรือสถานะการเคลื่อนที่ปลอดภัยจาก PLC"
                ),
                "arm_telemetry_unavailable": (
                    "Enable blocked · required PLC motion telemetry is unavailable or stale."
                    if self._language == "en" else
                    "เปิดใช้ไม่ได้ · telemetry การเคลื่อนที่ที่จำเป็นจาก PLC ไม่มีข้อมูลหรือเก่าเกินไป"
                ),
                "arm_ao_unavailable": (
                    "Enable blocked · waiting for a fresh OPC UA frame with valid AO command mirrors."
                    if self._language == "en" else
                    "เปิดใช้ไม่ได้ · รอ OPC UA frame ใหม่ที่มีค่า AO command mirror ใช้ได้"
                ),
                "arm_fault_blocked": (
                    "Enable blocked · PLC reports an active motion fault."
                    if self._language == "en" else "เปิดใช้ไม่ได้ · PLC รายงาน motion fault"
                ),
                "arm_state_blocked": (
                    "Enable blocked · PLC motion state is not idle or done."
                    if self._language == "en" else "เปิดใช้ไม่ได้ · สถานะการเคลื่อนที่ของ PLC ไม่ใช่ idle หรือ done"
                ),
                "action_denied": (
                    "PLC write blocked: confirm all other command producers are stopped and acquire the owner lease first."
                    if self._language == "en" else
                    "บล็อกการเขียน PLC: ยืนยันว่าหยุดแหล่งส่งคำสั่งอื่นทั้งหมด แล้วขอ owner lease ก่อน"
                ),
                "reset_fault": (
                    "Reset PLC Fault" if self._language == "en" else "รีเซ็ต PLC Fault"
                ),
                "reset_fault_confirmation_title": (
                    "Reset PLC motion fault?"
                    if self._language == "en" else "รีเซ็ต motion fault ของ PLC หรือไม่?"
                ),
                "reset_fault_confirmation": (
                    "Confirm all other command producers are stopped. This clears the PLC motion-fault latch only; it does not move the robot or clear a drive alarm. Continue?"
                    if self._language == "en" else
                    "ยืนยันว่าหยุดแหล่งส่งคำสั่งอื่นทั้งหมดแล้ว การดำเนินการนี้ล้างเฉพาะ motion-fault latch ของ PLC ไม่สั่งให้หุ่นยนต์เคลื่อนที่และไม่ล้าง alarm ของไดรฟ์ ดำเนินการต่อหรือไม่?"
                ),
                "home_confirm_title": (
                    "Confirm CODESYS Home + Offset"
                    if self._language == "en" else "ยืนยัน CODESYS Home + Offset"
                ),
                "home_confirm": (
                    "J{axis}: seek the configured limit, then move to the exact local encoder-count target {target} at {speed} RPM (acceleration {acceleration}). The PLC frame has no installation-calibration fingerprint; verify this target before continuing."
                    if self._language == "en" else
                    "J{axis}: ค้นหาลิมิตที่ตั้งค่าไว้ แล้วเคลื่อนไปยังเป้าหมาย encoder count ในเครื่อง {target} ที่ {speed} RPM (ความเร่ง {acceleration}) PLC frame ไม่มี fingerprint ของ calibration โปรดตรวจสอบเป้าหมายก่อนดำเนินการ"
                ),
                "home_confirm_all_title": (
                    "Confirm CODESYS Home + Offset ALL"
                    if self._language == "en" else "ยืนยัน CODESYS Home + Offset ALL"
                ),
                "home_confirm_all": (
                    "J1: seek the configured limit, then move to {target1}; J2: seek the configured limit, then move to {target2}; J3: seek the configured limit, then move to {target3} encoder counts. Offset speed is {speed} RPM and acceleration is {acceleration}. The PLC frame has no installation-calibration fingerprint; verify all three exact targets before continuing."
                    if self._language == "en" else
                    "J1: ค้นหาลิมิต แล้วไปยัง {target1}; J2: ค้นหาลิมิต แล้วไปยัง {target2}; J3: ค้นหาลิมิต แล้วไปยัง {target3} encoder counts ความเร็ว offset {speed} RPM ความเร่ง {acceleration} PLC frame ไม่มี fingerprint ของ calibration โปรดตรวจสอบเป้าหมายทั้งสามก่อนดำเนินการ"
                ),
                "motion_tooltip": (
                    "CODESYS OPC UA control telemetry: PLC motion state and fault."
                    if self._language == "en" else
                    "telemetry ควบคุม CODESYS OPC UA: สถานะการเคลื่อนที่และ fault ของ PLC"
                ),
            }
            if key in overrides:
                return overrides[key]
        return _TEXT[self._language][key]

    def _control_lease_status(self, active: bool) -> str:
        if self._backend_mode == "codesys":
            active = self._codesys_owner_lease_active()
        return self._t("armed_status") if active else self._t("arm_status")

    def _codesys_owner_lease_active(self) -> bool:
        if self._backend_mode != "codesys" or not self._connected:
            return False
        worker = self._worker
        if worker is None or not self._worker_transport_connected(worker):
            return False
        service = getattr(worker, "_service", None)
        try:
            return getattr(service, "owns_control_session", False) is True
        except Exception:
            return False

    def _display_action_message(self, message: str) -> str:
        normalized = str(message).strip().lower()
        if normalized == "telemetry_unavailable":
            return "OPC UA connected; PSoC telemetry unavailable; controls blocked"
        if normalized == "telemetry_stale":
            return "OPC UA connected; PSoC telemetry stale; waiting for fresh data"
        if normalized.startswith("armed") or normalized.startswith("disarmed"):
            enabled = normalized.startswith("armed")
            key = "armed_status" if enabled else "arm_status"
            detail = str(message).partition("·")[2].strip()
            label = self._t(key)
            return f"{label} · {detail}" if detail else label
        if normalized.startswith("cannot arm:"):
            return "Cannot enable controls:" + str(message).partition(":")[2]
        return str(message)

    def _render_text(self) -> None:
        self.connect_button.setText(self._t("connect"))
        if self._backend_mode == "codesys":
            self.connect_button.setText(f"Connect · CODESYS OPC UA · {self._backend_endpoint}")
        self.disconnect_button.setText(self._t("disconnect"))
        self.digital_group.setTitle(self._t("io_group"))
        self.di_status_group.setTitle(self._t("di_status_group"))
        self.do_command_group.setTitle(self._t("do_command_group"))
        self.analog_group.setTitle(self._t("analog_group"))
        self.ina_group.setTitle(self._t("ina_group"))
        self.payload_estimate_group.setTitle(self._t("payload_estimate_group"))
        self.payload_offset_label.setText(self._t("payload_offset_label"))
        self.direct_payload_offset_enabled.setText(self._t("direct_payload_offset_label"))
        self.direct_payload_offset_g.setAccessibleName(self._t("direct_payload_offset_label"))
        self.payload_offset_apply.setText(self._t("payload_offset_apply"))
        self.axis_group.setTitle(self._t("axis_group"))
        self.tabs.setTabText(0, self._t("tab_digital"))
        self.tabs.setTabText(1, self._t("tab_analog"))
        self.tabs.setTabText(2, self._t("tab_drives"))
        self.tabs.setTabText(3, self._t("tab_diagnostics"))
        self.tabs.setTabText(4, self._t("tab_trends"))
        self.tabs.setTabText(5, self._t("tab_home_speed"))
        self.tabs.setTabVisible(5, self._backend_mode == "direct_psoc")
        self.axis_trends_page.set_language(self._language)
        self.io_write_group.setTitle(self._t("ao_write_group"))
        self.rtu_group.setTitle(self._t("rtu_group"))
        self.digital_table.setHorizontalHeaderLabels(self._t("digital_header"))
        self.di_status_table.setHorizontalHeaderLabels(self._t("di_header"))
        self._fit_do_image_column_width()
        self.do_relay_status_label.setText(self._t("do_relay_stale"))
        for row in range(self.digital_table.rowCount()):
            self._render_do_channel_name(row)
            self._render_do_hardware_status(row)
        self.analog_table.setHorizontalHeaderLabels(self._t("analog_header"))
        self.analog_table.setToolTip(self._t("analog_details_tooltip"))
        for column in (1, 4, 8):
            header_item = self.analog_table.horizontalHeaderItem(column)
            if header_item is not None:
                header_item.setToolTip(self._t("analog_details_tooltip"))
        self.ina_table.setHorizontalHeaderLabels(self._t("ina_header"))
        self.axis_table.setHorizontalHeaderLabels(self._t("axis_header"))
        self.axis_table.setToolTip(self._t("axis_status_tooltip"))
        self._fit_axis_table_height()
        self._safety_actions_row.setAccessibleName(self._t("controls"))
        self.arm_button.setText(self._t("arm"))
        self.arm_button.setAccessibleName(self._t("arm"))
        self.disarm_button.setText(self._t("disarm"))
        self.disarm_button.setAccessibleName(self._t("disarm"))
        self.reset_fault_button.setText(
            "Reset PLC Fault" if self._backend_mode == "codesys" else self._t("reset_fault")
        )
        self.motion_readout_label.setToolTip(self._t("motion_tooltip"))
        self.rtu_readout_label.setToolTip(self._t("rtu_tooltip"))
        self.motion_group.setTitle(self._t("motion"))
        self.home_group.setTitle(self._t("home_group"))
        self.home_description_label.setText(self._t("home_description"))
        self.home_group.setToolTip(self._t("home_description"))
        self._home_target_label.setText(self._t("home_target"))
        self._home_speed_label.setText(self._t("home_speed"))
        self.home_target_spin.setToolTip(self._t("home_target_tooltip"))
        self._home_target_label.setToolTip(self._t("home_target_tooltip"))
        self.home_speed_spin.setToolTip(self._t("home_speed_tooltip"))
        self._home_speed_label.setToolTip(self._t("home_speed_tooltip"))
        self._render_home_calibration_summary()
        self._render_home_reference_state()
        self.read_home_config_button.setText(self._t("home_config"))
        self.home_offset_button.setText(self._t("home_offset"))
        self.home_offset_all_button.setText(self._t("home_offset_all"))
        self.home_offset_all_button.setAccessibleName(self._t("home_offset_all"))
        self.home_offset_all_button.setToolTip(self._t("home_offset_all_tooltip"))
        self.home_speed_group.setTitle(self._t("home_speed_title"))
        self.home_speed_axis_header.setText(self._t("home_speed_axis"))
        self.home_speed_rpm_header.setText(self._t("home_speed_requested"))
        self.home_speed_help_label.setText(self._t("home_speed_help"))
        self.home_speed_write_button.setText(self._t("home_speed_write"))
        self.home_speed_write_button.setAccessibleName(self._t("home_speed_write"))
        for axis, spin in enumerate(self.home_speed_spins):
            spin.setToolTip(self._t("home_speed_help"))
            self._render_home_speed_axis_status(axis)
        self._update_home_speed_controls()
        if not self.home_config_status_label.text():
            self.home_config_status_label.setText(self._t("enable_command_unknown"))
        for key, label in self._field_labels.items():
            label.setText(self._t(key))
        self.enable_button.setText(self._t("enable"))
        self.disable_button.setText(self._t("disable"))
        self.jog_plus_button.setText(self._t("jog_plus"))
        self.jog_minus_button.setText(self._t("jog_minus"))
        self.stop_button.setText(self._t("stop"))
        self._ao_label.setText(self._t("ao_channel"))
        self._ao_value_label.setText(self._t("ao_value"))
        for button in self.do_on_buttons:
            button.setText(self._t("do_on"))
        for button in self.do_off_buttons:
            button.setText(self._t("do_off"))
        self.write_ao_button.setText(self._t("write_ao"))
        for channel, (ao_input, apply_button) in enumerate(
            zip(self.ao_input_spins, self.ao_apply_buttons)
        ):
            unit = "mV" if channel < 2 else "µA"
            ao_input.setToolTip(
                self._t("ao_input_tooltip").format(channel=channel + 1, unit=unit)
            )
            apply_button.setText(self._t("ao_apply"))
            apply_button.setToolTip(
                self._t("ao_apply_tooltip").format(channel=channel + 1)
            )
        self.arm_status_label.setText(self._t("armed_status") if self._armed else self._t("arm_status"))
        if self._backend_mode == "codesys":
            self.arm_button.setText("Enable PLC control")
            self.disarm_button.setText("Release PLC lease")
            self.arm_status_label.setText(self._control_lease_status(self._armed))
        self._update_drive_state_label()
        self._render_home_config()
        self._update_ao_range()
        self._update_safety_buttons()
        self._update_relay_recovery_controls()
        self._update_drives_form_direction()
        self._render_payload_estimate(self._last_snapshot)

    def _render_do_hardware_status(self, channel: int) -> None:
        item = self.digital_table.item(channel, 8)
        if item is None:
            return
        damaged = channel in self._damaged_do_channels
        combo = self.hardware_status_combos.get(channel)
        if combo is not None:
            prior_block = combo.blockSignals(True)
            combo.setItemText(0, self._t("hardware_status_normal"))
            combo.setItemText(1, self._t("hardware_status"))
            combo.setCurrentIndex(1 if damaged else 0)
            annotation = self._t(
                "hardware_status_tooltip" if damaged else "hardware_status_normal_tooltip"
            )
            combo.setProperty("statusAnnotationTooltip", annotation)
            combo.setToolTip(annotation)
            combo.setStyleSheet(
                (
                    "QComboBox { color: #8A3500; background: #FFF1D6; }"
                    if damaged else ""
                )
                + f"""
                    QComboBox::drop-down {{
                        subcontrol-origin: padding;
                        subcontrol-position: top right;
                        width: 22px;
                        border-left: 1px solid {COLORS['border']};
                    }}
                    QComboBox::down-arrow {{ image: none; }}
                """
            )
            combo.blockSignals(prior_block)
        item.setText(self._t("hardware_status") if damaged else "—")
        item.setIcon(icon("warning") if damaged else QIcon())
        item.setToolTip(self._t("hardware_status_tooltip") if damaged else "")
        item.setData(
            Qt.ItemDataRole.AccessibleTextRole,
            self._t("hardware_status_tooltip") if damaged else self._t("unavailable"),
        )
        if damaged:
            item.setForeground(QColor("#8A3500"))
            item.setBackground(QColor("#FFF1D6"))
        else:
            item.setForeground(QBrush())
            item.setBackground(QBrush())

    def _direct_calibration_for_display(self):
        service = getattr(self._worker, "_service", None)
        calibration = getattr(service, "calibration", None)
        return calibration if calibration is not None else self._default_direct_calibration

    def _calibration_compatible(self) -> bool:
        if self._backend_mode != "codesys":
            return True
        service = getattr(self._worker, "_service", None)
        return getattr(service, "calibration_compatible", False) is True

    def _home_target_confirmation_required(self) -> bool:
        return self._backend_mode == "codesys" and not self._calibration_compatible()

    def _render_home_calibration_summary(self) -> None:
        if self._home_target_confirmation_required():
            if self._language == "th":
                self.home_calibration_summary_label.setText(
                    "PLC ไม่ส่ง calibration/fingerprint · ค่า Home เป้าหมายต้องตรวจสอบในเครื่อง"
                )
                self.home_calibration_summary_label.setToolTip(
                    "ไม่มีข้อมูล installation calibration จาก CODESYS ค่าเริ่มต้นในช่อง Target counts "
                    "เป็นค่าในเครื่อง ไม่ใช่ค่าที่ PLC ยืนยัน กรุณาตรวจสอบค่าที่แสดงในกล่องยืนยันก่อน Home + Offset"
                )
            else:
                self.home_calibration_summary_label.setText(
                    "PLC calibration/fingerprint unavailable · verify local Home targets"
                )
                self.home_calibration_summary_label.setToolTip(
                    "The CODESYS frame does not publish installation calibration or a fingerprint. "
                    "Values shown in Target counts are local defaults, not PLC-confirmed targets. "
                    "Verify the exact target shown by the Home + Offset confirmation dialog before continuing."
                )
            return
        calibration = self._direct_calibration_for_display()
        offsets = tuple(calibration.home_offsets)
        speeds = tuple(calibration.home_speeds)
        if len(offsets) != 3 or len(speeds) != 3:
            self.home_calibration_summary_label.setText(self._t("reference_state_unknown"))
            self.home_calibration_summary_label.setToolTip("")
            return
        comp_enabled = bool(calibration.j2_comp_enable)
        values = {
            "j1": f"{int(offsets[0]):,}",
            "j2": f"{int(offsets[1]):,}",
            "j3": f"{int(offsets[2]):,}",
            "s1": int(speeds[0]),
            "s2": int(speeds[1]),
            "s3": int(speeds[2]),
            "comp_state": self._t(
                "calibration_enabled" if comp_enabled else "calibration_disabled"
            ),
            "comp_counts": f"{int(calibration.j2_comp_counts):,}",
            "ref_counts": f"{int(calibration.j2_comp_j1_ref_counts):,}",
        }
        self.home_calibration_summary_label.setText(
            self._t("home_calibration_summary").format(**values)
        )
        self.home_calibration_summary_label.setToolTip(
            self._t("home_calibration_tooltip").format(**values)
        )

    def _render_home_reference_state(self) -> None:
        mask = self._referenced_axis_mask
        if self._home_target_confirmation_required():
            if type(mask) is not int or not 0 <= mask <= 0x0007:
                self.home_reference_status_label.setText(self._t("reference_state_unknown"))
            else:
                yes = self._t("axis_referenced")
                no = self._t("axis_not_referenced")
                self.home_reference_status_label.setText(
                    f"Ref J1 {yes if mask & 1 else no} · J2 {yes if mask & 2 else no} · "
                    f"J3 {yes if mask & 4 else no}"
                )
            self.home_reference_status_label.setToolTip(
                "Reference state is reported for this OPC UA control session. Calibration and J2 coupling values are not PLC-published."
            )
            return
        calibration = self._direct_calibration_for_display()
        comp_counts = f"{int(calibration.j2_comp_counts):,}"
        ref_counts = f"{int(calibration.j2_comp_j1_ref_counts):,}"
        if type(mask) is not int or not 0 <= mask <= 0x0007:
            self.home_reference_status_label.setText(self._t("reference_state_unknown"))
            self.home_reference_status_label.setToolTip(
                self._t("reference_state_unknown_tooltip").format(
                    comp_counts=comp_counts, ref_counts=ref_counts
                )
            )
            return
        referenced = self._t("axis_referenced")
        not_referenced = self._t("axis_not_referenced")
        j1 = referenced if mask & 0x001 else not_referenced
        j2 = referenced if mask & 0x002 else not_referenced
        j3 = referenced if mask & 0x004 else not_referenced
        coupling = (
            self._t("coupling_disabled")
            if not bool(calibration.j2_comp_enable)
            else self._t("coupling_active")
            if mask & 0x003 == 0x003
            else self._t("coupling_waiting")
        )
        reference_text = self._t("reference_state_summary").format(
            j1=j1,
            j2=j2,
            j3=j3,
            coupling=coupling,
        )
        self.home_reference_status_label.setText(reference_text)
        self.home_reference_status_label.setToolTip(
            self._t("reference_state_tooltip").format(
                j1=j1,
                j2=j2,
                j3=j3,
                coupling=coupling,
                comp_counts=comp_counts,
                ref_counts=ref_counts,
            )
        )

    def _on_reference_state_changed(self, mask) -> None:
        self._referenced_axis_mask = (
            mask if type(mask) is int and 0 <= mask <= 0x0007 else None
        )
        self._render_home_calibration_summary()
        self._render_home_reference_state()
        self._update_jog_step_range()

    def _update_jog_step_range(self) -> None:
        """Show the largest range allowed for this axis and reference state."""
        try:
            axis = int(self.axis_combo.currentData())
        except (AttributeError, TypeError, ValueError, OverflowError):
            axis = -1
        self.step_spin.setMaximum(self._jog_step_limit(axis, "jog_plus"))

    def _jog_step_limit(self, axis: int, command: str) -> int:
        reference_mask = self._referenced_axis_mask
        if not 0 <= axis < 3 or reference_mask is None:
            return MAX_UNREFERENCED_JOG_STEP_COUNTS
        if self._backend_mode == "direct_psoc":
            return max_jog_step_counts(axis, command, reference_mask)
        if reference_mask & (1 << axis):
            return MAX_JOG_STEP_COUNTS
        return MAX_UNREFERENCED_JOG_STEP_COUNTS

    def _render_connection_status(self) -> None:
        if self._backend_mode == "codesys":
            endpoint = f" · {self._backend_endpoint}" if self._backend_endpoint else ""
            if self._connection_starting:
                value = f"Connecting · CODESYS OPC UA{endpoint}"
            elif (
                self._worker is not None
                and self._worker.isRunning()
                and not self._connected
                and not self.connection_label.text().startswith(
                    ("Connection error", "การเชื่อมต่อผิดพลาด")
                )
            ):
                value = f"{'Disconnecting' if self._closing else 'Connecting'} · CODESYS OPC UA{endpoint}"
            elif self._connected:
                value = f"Connected · CODESYS OPC UA control{endpoint} · frame age {self._current_frame_age_text()}"
            elif self.connection_label.text().startswith(("Connection error", "การเชื่อมต่อผิดพลาด")):
                return
            else:
                value = f"Disconnected · CODESYS OPC UA control{endpoint}"
            self.connection_label.setText(value)
            return
        if self._connection_starting:
            value = self._t("status_connecting")
        elif (
            self._worker is not None
            and self._worker.isRunning()
            and not self._connected
            and not self.connection_label.text().startswith(
                ("Connection error", "การเชื่อมต่อผิดพลาด")
            )
        ):
            value = self._t("status_disconnecting") if self._closing else self._t("status_connecting")
        elif self._connected:
            age = self._current_frame_age_text()
            value = self._t("status_connected").format(age=age)
        elif self.connection_label.text().startswith(("Connection error", "การเชื่อมต่อผิดพลาด")):
            return
        else:
            value = self._t("status_disconnected")
        self.connection_label.setText(value)

    def _set_connected_ui(self, connected: bool) -> None:
        self._connected = connected
        if not connected:
            self._payload_estimate_pending = False
            self._last_valid_payload_mass_g = None
            self._payload_estimate_superseded_identity = None
            self._render_payload_estimate(self._last_snapshot)
        self.connect_button.setEnabled(not self.is_connected)
        self.disconnect_button.setEnabled(self.is_connected)
        self._update_stop_button()
        if not connected:
            self._latest_sfc_source_pair = None
            self._on_reference_state_changed(None)
            self._cancel_home_offset_flow("connection_lost", clear_pending=True)
            self._cancel_home_speed_flow("connection lost")
            self._clear_home_speed_confirmations()
            for channel_index, token in tuple(self._pending_do_tokens.items()):
                self._pending_do_tokens.pop(channel_index, None)
                result = self.digital_table.item(channel_index, 7)
                if result is not None:
                    self._set_do_result(channel_index, self._t("do_result_unknown"))
            self._armed = False
            self._action_waiting = False
            self._active_action_token = None
            self._fault_reset_pending = False
            self._fault_reset_requested_at = None
            self._enable_state_received = False
            self._enabled_axis_mask = 0
            self._enable_known_mask = 0
            self._home_config_state = None
            self._home_config_cache_state = (None, None, None)
            self._home_config_pending_axis = None
            self._render_home_config()
            self._clear_drive_state()
            self._set_controls_enabled(False)
            self.arm_status_label.setText(self._t("arm_status"))
            if self._last_snapshot is not None:
                self._render_snapshot(self._last_snapshot)
            else:
                self._render_di_status()
        self._update_safety_buttons()
        self._render_connection_status()
        self.connection_changed.emit(self.is_connected)

    def connect_direct(self) -> None:
        self._reap_finished_worker()
        if self.is_connected:
            return
        if self.sfc_active and not self.sfc_recovery_pending:
            self.status_changed.emit(
                "Connection blocked · the previous Studio-hosted SFC lease is still active."
            )
            return
        try:
            result = self.can_connect()
        except Exception as exc:
            result = (False, str(exc))
        allowed = True
        reason = None
        if isinstance(result, tuple) and result:
            allowed = bool(result[0])
            reason = result[1] if len(result) > 1 else None
        elif isinstance(result, str):
            allowed = False
            reason = result
        else:
            allowed = bool(result)
        if not allowed:
            msg = self._t("connect_denied_reason").format(reason=reason) if reason else self._t("connect_denied")
            self.connection_label.setText(msg)
            self.status_changed.emit(msg)
            return
        self._connection_starting = True
        self._closing = False
        self._last_snapshot = None
        self._payload_estimate_pending = False
        self._last_valid_payload_mass_g = None
        self._payload_estimate_superseded_identity = None
        self._render_payload_estimate(None)
        self._latest_sfc_source_pair = None
        self._trend_pending_actions.clear()
        self.axis_trends_page.begin_session()
        self._telemetry_snapshot_reported = False
        self._on_reference_state_changed(None)
        self._cancel_home_speed_flow("new connection session")
        self._clear_home_speed_confirmations()
        self._enable_state_received = False
        self._enabled_axis_mask = 0
        self._enable_known_mask = 0
        self._home_config_state = None
        self._home_config_cache_state = (None, None, None)
        self._home_config_pending_axis = None
        self._render_connection_status()
        self.connect_button.setEnabled(False)
        self.disconnect_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self._armed = False
        self._action_waiting = False
        self._fault_reset_pending = False
        self._fault_reset_requested_at = None
        self._set_controls_enabled(False)
        self._update_safety_buttons()
        try:
            worker = _DirectPsocWorker(
                self._client_factory,
                self._service_factory,
                self,
                damaged_do_channels=self.damaged_do_channels,
                teach_hold_required=self._teach_hold_required,
                connection_description=(
                    f"CODESYS OPC UA control · {self._backend_endpoint}"
                    if self._backend_mode == "codesys" else None
                ),
            )
        except Exception as exc:
            self._recover_worker_start_failure(None, None, exc)
            return
        self._worker_generation += 1
        generation = self._worker_generation
        self._worker = worker
        try:
            relay = _DirectPsocWorkerRelay(worker, generation, self)
            self._worker_relay = relay
            relay.delivered.connect(self._dispatch_worker_event)
            queued = Qt.ConnectionType.QueuedConnection
            worker.sfc_source_ready.connect(relay.sfc_source_ready, queued)
            worker.snapshot_ready.connect(relay.snapshot_ready, queued)
            worker.status_changed.connect(relay.status_changed, queued)
            worker.connection_changed.connect(relay.connection_changed, queued)
            worker.action_finished.connect(relay.action_finished, queued)
            worker.drive_state_changed.connect(relay.drive_state_changed, queued)
            worker.drive_enable_state_changed.connect(relay.drive_enable_state_changed, queued)
            worker.teach_hold_required_changed.connect(relay.teach_hold_required_changed, queued)
            worker.home_config_state_changed.connect(relay.home_config_state_changed, queued)
            worker.home_config_cache_state_changed.connect(relay.home_config_cache_state_changed, queued)
            worker.reference_state_changed.connect(relay.reference_state_changed, queued)
            worker.finished.connect(relay.worker_finished, queued)
            worker.start()
        except Exception as exc:
            self._recover_worker_start_failure(worker, generation, exc)
            return
        self.status_changed.emit(self.connection_label.text())
        self.connection_changed.emit(True)

    def _recover_worker_start_failure(self, worker, generation, error: Exception) -> None:
        self._connection_starting = False
        self._closing = False
        try:
            running = bool(worker is not None and worker.isRunning())
        except Exception:
            # If the thread state cannot be read, keep ownership and request a
            # safe stop instead of making room for a concurrent command worker.
            running = worker is not None

        if running:
            self._closing = True
            self._worker_reap_timer.start()
            try:
                worker.request_disconnect()
            except Exception:
                pass
            self._set_controls_enabled(False)
            self._update_safety_buttons()
        elif worker is None:
            self._set_connected_ui(False)
        else:
            self._on_worker_finished(worker, generation)

        detail = str(error)
        message = (
            f"Connection error · CODESYS OPC UA · {self._backend_endpoint}: {detail}"
            if self._backend_mode == "codesys" else
            self._t("status_error").format(message=detail)
        )
        self.connection_label.setText(message)
        self.status_changed.emit(message)
        self.connection_changed.emit(self.is_connected)

    def disconnect(self) -> None:
        worker = self._worker
        self._cancel_pending_hosted_sfc_start(
            "disconnect was requested before a fresh frame admitted the chart"
        )
        if worker is None:
            self._set_connected_ui(False)
            return
        if not worker.isRunning() and not self._connection_starting:
            self._on_worker_finished(worker, self._worker_generation)
            return
        self._closing = True
        if self._hosted_sfc is not None and self._hosted_sfc.active:
            self._hosted_sfc.on_transport_ending()
        self._sequence_runner.on_transport_ending(
            "Disconnect requested; the Direct service owns its existing shutdown path"
        )
        self._cancel_home_offset_flow("disconnect_requested", clear_pending=True)
        self._render_connection_status()
        self._armed = False
        self._action_waiting = False
        self._fault_reset_pending = False
        self._fault_reset_requested_at = None
        self._set_controls_enabled(False)
        self._update_safety_buttons()
        self._worker_reap_timer.start()
        worker.request_disconnect()
        msg = self.connection_label.text()
        self.status_changed.emit(msg)
        # Keep is_connected true until the QThread actually exits.

    def shutdown(self) -> bool:
        """Request safe worker shutdown and wait at most 2.5 seconds."""
        worker = self._worker
        if worker is None:
            return True
        if not worker.isRunning() and not self._connection_starting:
            self._on_worker_finished(worker, self._worker_generation)
            return True
        self.disconnect()
        stopped = worker.wait(2500)
        if stopped and self._worker is worker:
            self._on_worker_finished(worker, self._worker_generation)
        return stopped

    def _on_worker_connection(self, connected: bool) -> None:
        was_connected = self._connected
        self._connection_starting = False
        if connected:
            self._freshness_timer.start()
        else:
            self._cancel_pending_hosted_sfc_start(
                "the CODESYS connection ended before a fresh frame arrived"
            )
            if self._hosted_sfc is not None and self._hosted_sfc.active:
                self._hosted_sfc.on_disconnected()
            self._closing = self._closing or was_connected
            self._freshness_timer.stop()
            self._on_reference_state_changed(None)
            self._cancel_home_offset_flow("disconnected", clear_pending=True)
            self._cancel_home_speed_flow("disconnected")
            self._clear_home_speed_confirmations()
        self._connected = connected
        self._render_connection_status()
        if connected:
            self.status_changed.emit(self.connection_label.text())
        self.axis_trends_page.set_connected(connected)
        if not connected:
            self._trend_pending_actions.clear()
            self._latest_sfc_source_pair = None
            self._sequence_runner.on_transport_ending("Direct PSoC connection was lost")
            self._pending_teach_drive_state = None
        self.connect_button.setEnabled(not self.is_connected)
        self.disconnect_button.setEnabled(self.is_connected)
        self.stop_button.setEnabled(connected and self._snapshot_map_supported())
        if not connected and not self.is_connected:
            self._set_connected_ui(False)
        elif not connected:
            # The worker is still closing, but its last frame is already stale
            # and must not remain displayed as a current measurement.
            self._set_controls_enabled(False)
            self._on_reference_state_changed(None)
            self._cancel_home_speed_flow("disconnected")
            self._clear_home_speed_confirmations()
            self._armed = False
            self._clear_drive_state()
            self._action_waiting = False
            self._fault_reset_pending = False
            self._fault_reset_requested_at = None
            self._enable_state_received = False
            self._enabled_axis_mask = 0
            self._enable_known_mask = 0
            self._home_config_state = None
            self._home_config_cache_state = (None, None, None)
            self._home_config_pending_axis = None
            self._render_home_config()
            self.stop_button.setEnabled(False)
            self.arm_status_label.setText(self._t("arm_status"))
            if self._last_snapshot is not None:
                self._render_snapshot(self._last_snapshot)
        self._update_safety_buttons()
        self.connection_changed.emit(self.is_connected)
        self.teach_drive_state_changed.emit()
        if not connected and self._worker is not None:
            self._worker_reap_timer.start()

    @Slot(object, int, str, object)
    def _dispatch_worker_event(self, worker, generation: int, event: str, payload) -> None:
        if self._worker is not worker or self._worker_generation != generation:
            return
        if event == "sfc_source":
            self._on_sfc_source_ready(payload)
        elif event == "snapshot":
            self._on_snapshot(payload)
        elif event == "status":
            self._on_worker_status(payload)
        elif event == "connection":
            self._on_worker_connection(payload)
        elif event == "action_finished":
            self._on_action_finished(*payload)
        elif event == "drive_state":
            self._on_drive_state(*payload)
        elif event == "drive_enable_state":
            self._on_drive_enable_state(*payload)
        elif event == "teach_hold_required":
            self._on_teach_hold_required_changed(payload)
        elif event == "home_config":
            self._on_home_config_state(payload)
        elif event == "home_config_cache":
            self._on_home_config_cache_state(payload)
        elif event == "reference_state":
            self._on_reference_state_changed(payload)
        elif event == "finished":
            self._on_worker_finished(worker, generation)

    def _on_worker_finished(self, worker=None, generation: int | None = None) -> None:
        if worker is not None and (
            self._worker is not worker or self._worker_generation != generation
        ):
            return
        self._cancel_pending_hosted_sfc_start(
            "the CODESYS worker ended before a fresh frame arrived"
        )
        if self._hosted_sfc is not None and self._hosted_sfc.active:
            self._hosted_sfc.on_transport_ending()
        self._sequence_runner.on_transport_ending("Direct PSoC worker stopped")
        self._worker_reap_timer.stop()
        self._connection_starting = False
        self._closing = False
        self._latest_sfc_source_pair = None
        self._worker = None
        relay = self._worker_relay
        if relay is not None and (worker is None or relay.worker is worker):
            self._worker_relay = None
            relay.deleteLater()
        self._set_connected_ui(False)
        self._update_emergency(None)
        self.status_changed.emit(self.connection_label.text())
        self._pending_teach_drive_state = None
        self.teach_drive_state_changed.emit()
        if worker is not None:
            worker.deleteLater()

    @Slot()
    def _reap_finished_worker(self) -> None:
        """Release only an exited worker; its finished signal remains the primary path."""
        worker = self._worker
        if worker is None:
            self._worker_reap_timer.stop()
            return
        if self._connection_starting:
            return
        try:
            if worker.isRunning():
                return
        except RuntimeError:
            # Keep ownership if the QThread state cannot be read safely.
            return
        self._on_worker_finished(worker, self._worker_generation)

    def _on_worker_status(self, message: str) -> None:
        if self._sequence_runner.state == "running" and message.startswith((
            "Direct service failed:", "Connection error:", "Poll failed:",
            "PLC command rejected:",
        )):
            self._sequence_runner.on_service_fault(message)
        if message.startswith("Connection error:"):
            detail = message.partition(":")[2].strip()
            error_text = (
                f"Connection error · CODESYS OPC UA · {self._backend_endpoint}: {detail}"
                if self._backend_mode == "codesys" else
                self._t("status_error").format(message=detail)
            )
            self.connection_label.setText(error_text)
            self.status_changed.emit(self.connection_label.text())
        elif message == "Disconnected":
            self._render_connection_status()
        elif message.strip().lower().startswith(("armed", "disarmed")):
            self.status_changed.emit(self._display_action_message(message))
        elif message.startswith("Action arm failed:"):
            detail = self._display_action_message(message.partition(":")[2].strip())
            self.status_changed.emit(self._t("enable_action_failed").format(message=detail))
        elif message.startswith("Action disarm failed:"):
            detail = self._display_action_message(message.partition(":")[2].strip())
            self.status_changed.emit(self._t("disable_action_failed").format(message=detail))
        else:
            self.status_changed.emit(message)

    def _on_snapshot(self, snapshot) -> None:
        self._last_snapshot = snapshot
        self._update_emergency(snapshot)
        self.axis_trends_page.add_snapshot(snapshot)
        if not self._telemetry_snapshot_reported:
            self._telemetry_snapshot_reported = True
            words = self._snapshot_words(snapshot)
            map_version = words[80] if words is not None else "unavailable"
            raw_words = getattr(snapshot, "words", ()) or ()
            word_count = len(words) if words is not None else len(raw_words)
            source = "CODESYS OPC UA" if self._backend_mode == "codesys" else "Direct"
            upstream = (
                "; upstream PSoC telemetry unavailable; check PLC telemetry connection"
                if self._backend_mode == "codesys" and not self._snapshot_map_supported()
                else ""
            )
            self.status_changed.emit(
                f"{source} telemetry snapshot reached UI: "
                f"{word_count}/{DIRECT_INPUT_WORDS} registers; map version={map_version}{upstream}"
            )
        if self._fault_reset_pending and self._fault_reset_requested_at is not None:
            try:
                received_at = float(snapshot.received_monotonic_s)
            except (AttributeError, TypeError, ValueError):
                received_at = None
            if received_at is not None and received_at > self._fault_reset_requested_at:
                self._fault_reset_pending = False
                self._fault_reset_requested_at = None
        self._render_snapshot(snapshot)
        self._render_connection_status()
        self.stop_button.setEnabled(self._connected and self._snapshot_map_supported())
        self._check_home_offset_snapshot()
        if getattr(self, "_home_speed_flow", None) is not None:
            self._check_home_speed_flow()
        self._advance_sfc_and_runner()
        self._set_controls_enabled(self._armed)
        self._update_safety_buttons()
        self._update_relay_recovery_controls()
        self._finish_teach_drive_request_if_confirmed()
        self.teach_drive_state_changed.emit()

    def _on_sfc_source_ready(self, payload) -> None:
        """Cache the worker-owned source frame only under its worker generation."""
        if not isinstance(payload, tuple) or len(payload) != 2:
            self._latest_sfc_source_pair = None
            return
        snapshot, frame = payload
        if self._backend_mode == "codesys":
            if not _control_frame_matches_snapshot(snapshot, frame):
                self._latest_sfc_source_pair = None
                return
            current_owner_id = self._direct_sequence_control_owner_identity()
            if (
                current_owner_id is None
                or frame.owner_session != current_owner_id
            ):
                self._latest_sfc_source_pair = None
                if self._pending_hosted_sfc_start is not None:
                    self._cancel_pending_hosted_sfc_start(
                        "the exact PLC owner is unavailable or the frame belongs to another owner"
                    )
                elif (
                    self._hosted_sfc is not None
                    and self._hosted_sfc.active
                    and current_owner_id != self._hosted_sfc_control_owner_id
                ):
                    # Let the existing adapter latch identity loss. Its only
                    # exception is a same-transport correlated STOP in flight.
                    self._hosted_sfc.tick(self._monotonic_ms())
                return
            if (
                self._hosted_sfc is not None
                and self._hosted_sfc.active
                and current_owner_id != self._hosted_sfc_control_owner_id
            ):
                self._latest_sfc_source_pair = None
                # This can be owner B's valid frame on the old transport. It
                # cannot continue owner A's chart lease or dispatch its next step.
                self._hosted_sfc.tick(self._monotonic_ms())
                return
        elif frame is not None:
            self._latest_sfc_source_pair = None
            return
        self._latest_sfc_source_pair = (snapshot, frame)
        # Keep the runner's motion preconditions on the same source image as
        # the DI observation, even if a timer event is queued between the two
        # worker signals. snapshot_ready immediately follows this event.
        self._last_snapshot = snapshot
        self._update_emergency(snapshot)
        if self._pending_hosted_sfc_start is not None:
            self._check_pending_hosted_sfc_start(frame)

    def _update_emergency(self, snapshot) -> None:
        active = None
        words = self._snapshot_words(snapshot) if snapshot is not None and self._connected else None
        now = time.monotonic()
        if words is not None and self._input_word_fresh(snapshot, 4, now):
            _, fresh, _ = self._source_quality(snapshot, words, 71, 90, now, max_age_ms=STALE_AFTER_MS)
            if fresh:
                # Firmware commissioning profile: NC software stop on DI3.
                active = not bool(words[4] & (1 << 2))
        previous = self._emergency_active
        self._emergency_active = active
        self.emergency_changed.emit(active)
        if active == previous:
            return
        self.emergency_label.setText(
            "Emergency · Active" if active is True else
            "Emergency · Released" if active is False else "Emergency · Unknown"
        )
        if active is True:
            self.status_changed.emit("Emergency input DI3 active · stopping work.")
            if self.sfc_active:
                self.stop_sfc("emergency_input")
            elif self._sequence_runner.active:
                self.stop_sequence()
            elif self._armed:
                self._send_stop()

    def _snapshot_map_supported(self) -> bool:
        snapshot = self._last_snapshot
        words = self._snapshot_words(snapshot) if snapshot is not None else None
        if words is None:
            return False
        return bool(
            words[80] in DIRECT_SUPPORTED_MAP_VERSIONS
            and getattr(snapshot, "map_supported", words[80] in DIRECT_SUPPORTED_MAP_VERSIONS)
        )

    def _snapshot_can_arm(self) -> bool:
        snapshot = self._last_snapshot
        now = time.monotonic()
        return bool(
            self._snapshot_map_supported()
            and snapshot is not None
            and self._input_words_fresh(snapshot, _REQUIRED_MOTION_OFFSETS, now)
            and self._snapshot_motion_block_reason(snapshot, now) is None
        )

    def _snapshot_keepalive_capable(self) -> bool:
        snapshot = self._last_snapshot
        words = self._snapshot_words(snapshot) if snapshot is not None else None
        now = time.monotonic()
        return bool(
            self._snapshot_map_supported()
            and words is not None
            and self._input_words_fresh(snapshot, (80, 81), now)
            and words[81] & PLC_WATCHDOG_KEEPALIVE_CAPABILITY
        )

    def _snapshot_can_reset_fault(self) -> bool:
        snapshot = self._last_snapshot
        words = self._snapshot_words(snapshot) if snapshot is not None else None
        now = time.monotonic()
        return bool(
            self.is_connected
            and self._snapshot_map_supported()
            and words is not None
            and self._input_words_fresh(snapshot, _REQUIRED_MOTION_OFFSETS, now)
            and words[97] == MOTION_FAULT
            and words[98] not in (0, UNKNOWN_WORD)
        )

    def _snapshot_controls_fresh(self) -> bool:
        """Match the service's armed-command gate for visible controls.

        FC03 AO freshness is an Arm prerequisite. Once armed, the service
        intentionally caches FC03 while polling; manual commands depend on the
        fresh FC04 map/motion block, so an old AO mirror must not disable Jog.
        """
        snapshot = self._last_snapshot
        now = time.monotonic()
        return bool(
            self._snapshot_map_supported()
            and snapshot is not None
            and self._input_words_fresh(snapshot, _REQUIRED_MOTION_OFFSETS, now)
        )

    def _snapshot_motion_block_reason(
        self,
        snapshot,
        now_monotonic_s: float | None = None,
        *,
        require_fresh_ao: bool = True,
        allow_active_motion: bool = False,
    ) -> str | None:
        words = self._snapshot_words(snapshot)
        now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
        if (
            words is None
            or words[80] not in DIRECT_SUPPORTED_MAP_VERSIONS
            or not bool(getattr(snapshot, "map_supported", words[80] in DIRECT_SUPPORTED_MAP_VERSIONS))
            or not self._input_words_fresh(snapshot, _REQUIRED_MOTION_OFFSETS, now)
        ):
            return self._t("arm_telemetry_unavailable")
        motion_state, motion_fault = words[97], words[98]
        # FC03 freshness gates Arm; armed Home actions rely on current FC04 data.
        if require_fresh_ao:
            ao_fresh_helper = getattr(snapshot, "ao_commands_fresh_at", None)
            try:
                ao_fresh = callable(ao_fresh_helper) and bool(ao_fresh_helper(now))
            except (TypeError, ValueError):
                ao_fresh = False
            ao_commands = getattr(snapshot, "ao_commands", ())
            if (
                getattr(snapshot, "ao_commands_fresh", False) is not True
                or not ao_fresh
                or not isinstance(ao_commands, tuple)
                or len(ao_commands) != 4
                or any(value == UNKNOWN_WORD for value in ao_commands)
            ):
                return self._t("arm_ao_unavailable")
        if motion_state == UNKNOWN_WORD or motion_fault == UNKNOWN_WORD:
            return self._t("arm_telemetry_unavailable")
        if motion_fault != 0 or motion_state == MOTION_FAULT:
            return self._t("arm_fault_blocked")
        allowed_states = (MOTION_IDLE, MOTION_DONE)
        if allow_active_motion:
            allowed_states += (MOTION_DISPATCHING, MOTION_EXECUTING)
        if motion_state not in allowed_states:
            return self._t("arm_state_blocked")
        return None

    def _snapshot_words(self, snapshot) -> tuple[int, ...] | None:
        words = getattr(snapshot, "words", None)
        if words is None or len(words) < 125:
            return None
        try:
            normalized = tuple(int(word) & 0xFFFF for word in words[:125])
        except (TypeError, ValueError):
            return None
        return normalized

    def _frame_fresh(self, snapshot) -> bool:
        """Compatibility freshness check for snapshots without phased timestamps."""
        if not self._connected:
            return False
        try:
            received = float(snapshot.received_monotonic_s)
            age = time.monotonic() - received
            return math.isfinite(age) and 0 <= age < STALE_AFTER_MS / 1000.0
        except (AttributeError, TypeError, ValueError):
            return False

    def _input_word_fresh(self, snapshot, offset: int, now_monotonic_s: float | None = None) -> bool:
        """Check the receive time for one FC04 word, with legacy snapshot fallback."""
        if not self._connected:
            return False
        now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
        checker = getattr(snapshot, "input_word_fresh", None)
        if callable(checker):
            try:
                return bool(checker(offset, now))
            except (IndexError, TypeError, ValueError, OverflowError):
                return False

        timestamps = getattr(snapshot, "input_word_received_monotonic_s", _MISSING)
        if timestamps is not _MISSING:
            try:
                received = timestamps[offset]
                if received is None:
                    return False
                age = now - float(received)
                return math.isfinite(age) and 0 <= age < STALE_AFTER_MS / 1000.0
            except (IndexError, TypeError, ValueError, OverflowError):
                return False

        # Older unit-test doubles and clients expose only one frame timestamp.
        return self._frame_fresh(snapshot)

    def _do_relay_sync_ready(
        self, snapshot=None, now_monotonic_s: float | None = None
    ) -> bool:
        current_snapshot = self._last_snapshot if snapshot is None else snapshot
        words = self._snapshot_words(current_snapshot) if current_snapshot is not None else None
        now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
        return bool(
            self.is_connected
            and words is not None
            and self._input_word_fresh(current_snapshot, 81, now)
            and words[81] & DO_RELAY_SYNC_READY
        )

    def _input_words_fresh(
        self, snapshot, offsets: tuple[int, ...], now_monotonic_s: float | None = None
    ) -> bool:
        now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
        return all(self._input_word_fresh(snapshot, offset, now) for offset in offsets)

    def _current_source_age(
        self,
        snapshot,
        source_age_ms: int,
        age_word_offset: int | None = None,
        now_monotonic_s: float | None = None,
    ) -> int | None:
        """Age a controller sample from the receive time of its age word."""
        if source_age_ms == UNKNOWN_WORD or age_word_offset is None:
            return None
        now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
        if not self._input_word_fresh(snapshot, age_word_offset, now):
            return None
        age_helper = getattr(snapshot, "effective_source_age_ms", None)
        if callable(age_helper):
            try:
                age = age_helper(age_word_offset, now)
                if age is None:
                    return None
                effective_age = int(age)
                return effective_age if effective_age >= 0 else None
            except (IndexError, TypeError, ValueError, OverflowError):
                return None
        try:
            timestamps = getattr(snapshot, "input_word_received_monotonic_s", _MISSING)
            if timestamps is not _MISSING:
                received = timestamps[age_word_offset]
                if received is None:
                    return None
            else:
                received = snapshot.received_monotonic_s
            elapsed_ms = (now - float(received)) * 1000.0
            if not math.isfinite(elapsed_ms) or elapsed_ms < 0:
                return None
            return int(source_age_ms) + int(elapsed_ms)
        except (AttributeError, TypeError, ValueError):
            return None

    def _source_quality(
        self,
        snapshot,
        words: tuple[int, ...],
        status_offset: int,
        age_offset: int,
        now_monotonic_s: float,
        *,
        max_age_ms: int = CHANNEL_SAMPLE_MAX_AGE_MS,
    ) -> tuple[str, bool, int | None]:
        status_fresh = self._input_word_fresh(snapshot, status_offset, now_monotonic_s)
        age_word_fresh = self._input_word_fresh(snapshot, age_offset, now_monotonic_s)
        age = (
            self._current_source_age(snapshot, words[age_offset], age_offset, now_monotonic_s)
            if age_word_fresh else None
        )
        status = words[status_offset] if status_fresh else UNKNOWN_WORD
        quality, fresh = _quality(status, age, self._language, max_age_ms=max_age_ms)
        if not status_fresh or not age_word_fresh:
            fresh = False
            source_value_unknown = (
                words[status_offset] == UNKNOWN_WORD
                or words[age_offset] == UNKNOWN_WORD
            )
            if not source_value_unknown and self._t("stale") not in quality:
                quality = f"{quality} / {self._t('stale')}"
        return quality, fresh, age

    def _set_payload_failure_details(self, result) -> None:
        """Show the terminal inference reason and only metadata present in the result."""
        details: list[str] = []
        reason = getattr(result, "reason_label", None)
        if isinstance(reason, str) and reason.strip():
            details.append(self._t("payload_estimate_reason").format(value=reason.strip()))

        sample_count = getattr(result, "sample_count", None)
        if type(sample_count) is int and sample_count >= 0:
            details.append(self._t("payload_estimate_samples").format(value=sample_count))

        for field, label in (
            ("trial_id", "payload_estimate_trial"),
            ("session_id", "payload_estimate_session"),
            ("tag_revision", "payload_estimate_tag"),
            ("motion_sequence", "payload_estimate_motion"),
            ("producer_boot", "payload_estimate_boot"),
            ("model_version", "payload_estimate_model"),
        ):
            value = getattr(result, field, None)
            if type(value) is int:
                details.append(self._t(label).format(value=value))
        self.payload_estimate_details_label.setText(" · ".join(details))

    def _saved_payload_setting(self, key: str, default: float) -> float:
        if self._settings is None:
            return default
        try:
            value = float(self._settings.value(key, default))
        except (TypeError, ValueError, OverflowError):
            return default
        if not math.isfinite(value) or not 0 <= value <= 1_000_000:
            return default
        return value

    def _save_payload_settings(self) -> None:
        if self._settings is None:
            return
        self._settings.setValue("payload/target_g", self.payload_target_g.value())
        self._settings.setValue("payload/tolerance_g", self.payload_tolerance_g.value())
        self._settings.setValue("payload/overload_g", self.payload_overload_g.value())

    def _payload_configuration_error(self) -> str | None:
        target_g = self.payload_target_g.value()
        tolerance_g = self.payload_tolerance_g.value()
        overload_g = self.payload_overload_g.value()
        if classify_payload(target_g, target_g, tolerance_g, overload_g) is not PayloadRange.GOOD:
            upper_good_g = target_g + tolerance_g
            return (
                "Invalid payload limits: the Overload threshold must be greater than "
                f"the Good upper bound ({upper_good_g:.3f} g)."
            )
        return None

    def _payload_range_values(self) -> tuple[float, float, float]:
        return (
            self.payload_target_g.value(),
            self.payload_tolerance_g.value(),
            self.payload_overload_g.value(),
        )

    def _payload_estimate_is_good(self, result) -> bool:
        """Match the operator's enabled Good range for a validated estimate."""
        if not self.payload_range_enabled.isChecked():
            return False
        mass_g = self._adjusted_payload_result_mass(result)
        return mass_g is not None and classify_payload(mass_g, *self._payload_range_values()) is PayloadRange.GOOD

    def _payload_offset_in_grams(self, snapshot) -> float | None:
        if self._backend_mode == "direct_psoc":
            return self.direct_payload_offset_g.value() if self.direct_payload_offset_enabled.isChecked() else 0.0
        offset_mg = getattr(snapshot, "payload_offset_mg", None)
        if offset_mg is not None:
            return offset_mg / 1000
        return None if getattr(snapshot, "payload_offset_expected", False) else 0.0

    @staticmethod
    def _adjust_payload_mass(raw_mass_g: float, offset_g: float | None) -> float | None:
        return None if offset_g is None else round(raw_mass_g + offset_g, 3)

    def _adjusted_payload_result_mass(self, result) -> float | None:
        raw_mass_g = getattr(result, "mass_g", None)
        if type(raw_mass_g) not in (int, float) or not math.isfinite(raw_mass_g):
            return None
        return self._adjust_payload_mass(raw_mass_g, self._payload_offset_in_grams(self._last_snapshot))

    def _on_payload_presence_changed(self, state: str) -> None:
        if state not in {"unknown", "present", "no_payload"}:
            raise ValueError("payload presence state is invalid")
        self._payload_presence = state
        text = self._t(f"payload_presence_{state}")
        if hasattr(self, "payload_presence_label"):
            self.payload_presence_label.setText(text)
            self.payload_presence_label.setAccessibleName(text)
            self.payload_presence_label.setAccessibleDescription(
                "Logical payload state inferred by Studio; no physical payload sensor is read."
            )
        self.payload_presence_display_changed.emit(text)

    def _refresh_payload_range(self) -> None:
        self._render_payload_estimate(self._last_snapshot)

    def _refresh_direct_payload_offset(self) -> None:
        self._render_payload_estimate(self._last_snapshot, publish_decision=False)

    def _can_apply_payload_offset(self) -> bool:
        return (
            self._backend_mode == "codesys" and self._connected and not self._closing
            and self._worker is not None and self._payload_offset_observed_mg is not None
            and not (self._armed or self._busy or self._action_waiting or self._payload_offset_pending)
        )

    def _apply_payload_offset(self) -> None:
        if not self._can_apply_payload_offset():
            return
        offset_mg = round(self.payload_offset_g.value() * 1000)
        if self._worker.queue_action("write_payload_offset", offset_mg, token="payload-offset"):
            self._payload_offset_pending = True
            self.payload_offset_message.clear()
            self.payload_offset_apply.setEnabled(False)
            self.payload_offset_g.setEnabled(False)
        else:
            self.payload_offset_message.setText(self._t("payload_offset_failed").format(
                reason=self._t("payload_offset_unavailable")
            ))

    def _render_payload_offset(self, snapshot) -> None:
        codesys = self._backend_mode == "codesys"
        self.direct_payload_offset_enabled.setVisible(not codesys)
        self.direct_payload_offset_g.setVisible(not codesys)
        self.direct_payload_offset_g.setEnabled(self.direct_payload_offset_enabled.isChecked())
        offset_mg = getattr(snapshot, "payload_offset_mg", None) if codesys and self._connected else None
        previous = self._payload_offset_observed_mg
        self._payload_offset_observed_mg = offset_mg
        if offset_mg is not None and (previous is None or self.payload_offset_g.value() == previous / 1000):
            self.payload_offset_g.setValue(offset_mg / 1000)
        if not self._connected:
            self._payload_offset_pending = False
            self.payload_offset_message.clear()
        for widget in (
            self.payload_offset_label, self.payload_offset_g, self.payload_offset_apply,
            self.payload_offset_status, self.payload_offset_message,
        ):
            widget.setVisible(codesys)
        editable = self._can_apply_payload_offset()
        self.payload_offset_g.setEnabled(editable)
        self.payload_offset_apply.setEnabled(editable)
        status = (
            self._t("payload_offset_unavailable") if offset_mg is None
            else self._t("payload_offset_active").format(offset_g=offset_mg / 1000)
        )
        if offset_mg is not None and self._armed:
            status += " · " + self._t("payload_offset_controls")
        self.payload_offset_status.setText(status)

    def _format_payload_estimate(
        self, key: str, raw_mass_g: float, offset_g: float | None
    ) -> tuple[str, float | None, PayloadRange]:
        adjusted_g = self._adjust_payload_mass(raw_mass_g, offset_g)
        if adjusted_g is None:
            text = self._t("payload_estimate_offset_missing").format(mass_g=raw_mass_g)
            return text, None, PayloadRange.UNAVAILABLE
        text = self._t(key).format(mass_g=adjusted_g)
        if offset_g:
            text += " · " + self._t("payload_estimate_raw").format(mass_g=raw_mass_g, offset_g=offset_g)
        classification = PayloadRange.UNAVAILABLE
        if self.payload_range_enabled.isChecked():
            classification = classify_payload(adjusted_g, *self._payload_range_values())
            if classification is not PayloadRange.UNAVAILABLE:
                text += f" · {classification.name.title()}"
        return text, adjusted_g, classification

    def _publish_payload_estimate_text(
        self, text: str, *, offset_g: float | None, current_valid: bool = False,
        decision=None, publish_decision: bool = True,
    ) -> None:
        if self._connected and not current_valid and self._last_valid_payload_mass_g is not None:
            previous, _, _ = self._format_payload_estimate(
                "payload_estimate_last", self._last_valid_payload_mass_g, offset_g
            )
            text = f"{previous}\n{text}"
        self.payload_estimate_label.setText(text)
        self.payload_estimate_label.setAccessibleDescription(text)
        self.payload_estimate_display_changed.emit(text, self.payload_estimate_details_label.text())
        if publish_decision:
            self.payload_decision_changed.emit(decision or {}, self._connected)

    def _render_payload_estimate(self, snapshot, *, publish_decision: bool = True) -> None:
        """Render current telemetry and label the previous valid estimate separately."""
        self._render_payload_offset(snapshot)
        offset_g = self._payload_offset_in_grams(snapshot)
        self.payload_estimate_details_label.clear()
        current_valid = False
        decision = None
        target_g = self.payload_target_g.value()
        tolerance_g = self.payload_tolerance_g.value()
        overload_g = self.payload_overload_g.value()
        classify_enabled = self.payload_range_enabled.isChecked()
        if not classify_enabled:
            range_text = ""
        elif self._payload_configuration_error() is not None:
            range_text = self._payload_configuration_error()
        else:
            range_text = (
                f"Good range  {target_g - tolerance_g:.3f} to "
                f"{target_g + tolerance_g:.3f} g · Overload ≥ {overload_g:.3f} g"
            )
        self.payload_good_range_label.setText(range_text)
        if not self._connected:
            text = self._t("payload_estimate_disconnected")
        elif snapshot is None:
            text = self._t("payload_estimate_unavailable")
        elif self._backend_mode == "codesys" and not getattr(snapshot, "payload_inference_supported", False):
            text = self._t("payload_estimate_codesys")
        else:
            result = getattr(snapshot, "payload_inference", None)
            if result is None:
                text = self._t(
                    "payload_estimate_pending"
                    if self._payload_estimate_pending else "payload_estimate_unavailable"
                )
            else:
                identity = self._payload_estimate_identity(result)
                if identity == self._payload_estimate_superseded_identity and identity is not None:
                    text = self._t(
                        "payload_estimate_pending"
                        if self._payload_estimate_pending else "payload_estimate_unavailable"
                    )
                    self._publish_payload_estimate_text(
                        text, offset_g=offset_g, publish_decision=publish_decision
                    )
                    return
                if identity is not None:
                    self._payload_estimate_superseded_identity = None
                state = getattr(result, "state", None)
                if type(state) is not int:
                    text = self._t("payload_estimate_unavailable")
                elif state == 0:
                    text = self._t(
                        "payload_estimate_pending"
                        if self._payload_estimate_pending else "payload_estimate_idle"
                    )
                elif state == 1:
                    self._payload_estimate_pending = True
                    text = self._t("payload_estimate_collecting")
                elif state == 2:
                    self._payload_estimate_pending = True
                    text = self._t("payload_estimate_waiting")
                elif state == 4:
                    self._payload_estimate_pending = False
                    text = self._t(
                        "payload_estimate_short"
                        if getattr(result, "reason", None) == PAYLOAD_INFERENCE_REASON_SHORT
                        else "payload_estimate_aborted"
                    )
                    self._set_payload_failure_details(result)
                elif state == 5:
                    self._payload_estimate_pending = False
                    text = self._t("payload_estimate_error")
                    self._set_payload_failure_details(result)
                elif state == 3:
                    mass_g = getattr(result, "mass_g", None)
                    if (
                        getattr(result, "valid", False) is not True
                        or type(mass_g) not in (int, float)
                        or not math.isfinite(float(mass_g))
                    ):
                        self._payload_estimate_pending = False
                        text = self._t("payload_estimate_invalid")
                    else:
                        self._payload_estimate_pending = False
                        current_valid = True
                        self._last_valid_payload_mass_g = float(mass_g)
                        text, adjusted_g, classification = self._format_payload_estimate(
                            "payload_estimate_value", float(mass_g), offset_g
                        )
                        motion_sequence = getattr(result, "motion_sequence", None)
                        if identity is not None and type(motion_sequence) is int and motion_sequence > 0:
                            decision = {
                                "mass_g": adjusted_g,
                                "raw_mass_g": float(mass_g),
                                "offset_g": offset_g,
                                "status_code": int(classification),
                                "lift_id": [*identity, motion_sequence],
                            }
                        duration_us = getattr(result, "duration_us", None)
                        if type(duration_us) is int and 0 < duration_us <= 0xFFFF_FFFF:
                            inference_runtime = self._t(
                                "payload_estimate_inference_runtime"
                            ).format(duration_ms=duration_us / 1000.0)
                        else:
                            inference_runtime = self._t(
                                "payload_estimate_inference_runtime_unavailable"
                            )
                        self.payload_estimate_details_label.setText(
                            self._t("payload_estimate_details").format(
                                trial=getattr(result, "trial_id", "—"),
                                session=getattr(result, "session_id", "—"),
                                model=getattr(result, "model_version", "—"),
                            )
                            + " · "
                            + inference_runtime
                        )
                else:
                    text = self._t("payload_estimate_unavailable")
        self._publish_payload_estimate_text(
            text, offset_g=offset_g, current_valid=current_valid,
            decision=decision, publish_decision=publish_decision,
        )

    def _render_snapshot(self, snapshot) -> None:
        self._render_payload_estimate(snapshot)
        words = self._snapshot_words(snapshot)
        now = time.monotonic()
        none = self._t("unavailable")
        if words is None:
            self._clear_tables()
            self.motion_readout_label.setText(self._t("arm_telemetry_unavailable"))
            self.rtu_readout_label.setText(self._t("unavailable"))
            self._update_arm_status_from_snapshot(snapshot)
            return
        if (
            words[80] not in DIRECT_SUPPORTED_MAP_VERSIONS
            or getattr(snapshot, "map_supported", words[80] in DIRECT_SUPPORTED_MAP_VERSIONS) is False
        ):
            self._clear_tables()
            self.motion_readout_label.setText(self._t("arm_telemetry_unavailable"))
            self.rtu_readout_label.setText(self._t("unavailable"))
            self._update_arm_status_from_snapshot(snapshot)
            return

        self._render_motion_readout(words, snapshot, now)
        self._render_rtu_readout(words, snapshot, now)
        self._update_arm_status_from_snapshot(snapshot)

        di = words[4]
        do = words[5]
        if not self._input_word_fresh(snapshot, 81, now):
            self.do_relay_status_label.setText(self._t("do_relay_stale"))
        elif words[81] & DO_RELAY_SYNC_READY:
            self.do_relay_status_label.setText(self._t("do_relay_sync"))
        else:
            self.do_relay_status_label.setText(self._t("do_relay_unsynchronized"))
        di_quality, di_quality_fresh, di_age = self._source_quality(
            snapshot, words, 71, 90, now, max_age_ms=STALE_AFTER_MS,
        )
        di_fresh = bool(
            di_quality_fresh
            and self._input_word_fresh(snapshot, 4, now)
        )
        if not self._input_word_fresh(snapshot, 4, now) and self._t("stale") not in di_quality:
            di_quality = f"{di_quality} / {self._t('stale')}"
        do_fresh = do != UNKNOWN_WORD and self._input_word_fresh(snapshot, 5, now)
        for channel in range(PHYSICAL_DO_CHANNEL_COUNT):
            do_value = (self._t("digital_on") if do & (1 << channel) else self._t("digital_off")) if do_fresh else None
            do_text = self._retained_table_value(self.digital_table, channel, 4, do_value, do_fresh)
            _set_row(self.digital_table, channel, (
                self._do_channel_label(channel), "", "", "", do_text,
            ), right_columns=(4,), centered_columns=(0, 4))
            self._render_do_channel_name(channel)
        self._render_di_status(di, di_fresh, di_age, now, di_quality)

        ao_commands = tuple(getattr(snapshot, "ao_commands", ()))
        if len(ao_commands) != 4:
            ao_commands = (None, None, None, None)
        ao_fresh_helper = getattr(snapshot, "ao_commands_fresh_at", None)
        ao_command_freshness_available = callable(ao_fresh_helper) or hasattr(
            snapshot, "ao_commands_received_monotonic_s"
        )
        if callable(ao_fresh_helper):
            try:
                ao_commands_fresh = self._connected and bool(ao_fresh_helper(now))
            except (TypeError, ValueError, OverflowError):
                ao_commands_fresh = False
        elif hasattr(snapshot, "ao_commands_received_monotonic_s"):
            received = getattr(snapshot, "ao_commands_received_monotonic_s")
            try:
                age = now - float(received) if received is not None else math.inf
                ao_commands_fresh = (
                    self._connected and math.isfinite(age)
                    and 0 <= age < AO_COMMAND_MAX_AGE_MS / 1000.0
                )
            except (TypeError, ValueError, OverflowError):
                ao_commands_fresh = False
        else:
            ao_commands_fresh = self._frame_fresh(snapshot)
            ao_command_cached = not bool(getattr(snapshot, "ao_commands_fresh", True))
        if ao_command_freshness_available:
            ao_command_cached = not bool(getattr(snapshot, "ao_commands_fresh", True))
            ao_command_available = ao_commands_fresh
        else:
            # Preserve the older snapshot-double display contract: an older
            # FC03 command image may be shown as cached within its fresh frame.
            ao_command_available = ao_commands_fresh
        for channel in range(4):
            status_offset = 64 + channel
            age_offset = 83 + channel
            quality, quality_fresh, age = self._source_quality(snapshot, words, status_offset, age_offset, now)
            raw_received_fresh = self._input_word_fresh(snapshot, channel, now)
            raw_word_fresh = raw_received_fresh and words[channel] != UNKNOWN_WORD
            engineering_offsets = (16 + channel * 2, 17 + channel * 2)
            engineering_words = (words[engineering_offsets[0]], words[engineering_offsets[1]])
            engineering_received_fresh = self._input_words_fresh(snapshot, engineering_offsets, now)
            engineering_fresh = bool(
                quality_fresh
                and all(word != UNKNOWN_WORD for word in engineering_words)
                and engineering_received_fresh
            )
            measurement_fresh = quality_fresh and raw_word_fresh and engineering_fresh
            if (not raw_received_fresh or not engineering_received_fresh) and self._t("stale") not in quality:
                quality = f"{quality} / {self._t('stale')}"
            raw = words[channel] if measurement_fresh else None
            value = _u32(*engineering_words) if measurement_fresh else None
            unit = "mV" if channel < 2 else "µA"
            if value is not None and channel >= 2 and value & 0x80000000:
                value -= 0x1_0000_0000
            raw_text = self._retained_table_value(
                self.analog_table, channel, 1,
                None if raw is None else str(raw), measurement_fresh,
            )
            ai_value = self._retained_table_value(
                self.analog_table, channel, 2,
                None if value is None else f"{value} {unit}", measurement_fresh,
            )
            ao_status = words[72 + channel]
            ao_status_fresh = self._input_word_fresh(snapshot, 72 + channel, now)
            ao_quality = self._status_quality_only(ao_status if ao_status_fresh else UNKNOWN_WORD)
            if not ao_status_fresh:
                ao_quality = f"{ao_quality} / {self._t('stale')}"
            applied_offsets = (48 + channel * 2, 49 + channel * 2)
            applied_words = (words[applied_offsets[0]], words[applied_offsets[1]])
            ao_applied_valid = (
                ao_status_fresh and ao_status != UNKNOWN_WORD
                and bool(ao_status & STATUS_VALID) and not bool(ao_status & STATUS_STALE)
            )
            applied_received_fresh = self._input_words_fresh(snapshot, applied_offsets, now)
            applied = (
                _u32(*applied_words)
                if ao_applied_valid and all(word != UNKNOWN_WORD for word in applied_words)
                and applied_received_fresh else None
            )
            if not ao_status_fresh or not applied_received_fresh:
                if self._t("stale") not in ao_quality:
                    ao_quality = f"{ao_quality} / {self._t('stale')}"
            ao_command = ao_commands[channel]
            ao_unit = "mV" if channel < 2 else "µA"
            ao_command_known = bool(
                ao_command_available and ao_command is not None and ao_command != UNKNOWN_WORD
            )
            ao_command_base = f"{ao_command} {ao_unit}" if ao_command_known else None
            ao_command_value = (
                f"{ao_command_base} ({self._t('cached')})"
                if ao_command_base is not None and ao_command_cached
                else ao_command_base
            )
            ao_command_text = self._retained_table_value(
                self.analog_table, channel, 5, ao_command_value, ao_command_known,
                cache_value=ao_command_base,
            )
            applied_text = self._retained_table_value(
                self.analog_table, channel, 6,
                None if applied is None else f"{applied} {ao_unit}", applied is not None,
            )
            _set_row(self.analog_table, channel, (
                f"AI{channel + 1}/AO{channel + 1}", raw_text, ai_value, quality,
                none if age is None else f"{age} ms",
                ao_command_text,
                applied_text,
                ao_quality, self._t("not_provided"),
            ), right_columns=(1, 2, 4, 5, 6, 8), centered_columns=(0,))
            headers = self._t("analog_header")
            source_details = "\n".join((
                f"{headers[1]}: {raw_text}",
                f"{headers[4]}: {none if age is None else f'{age} ms'}",
                f"{headers[8]}: {self._t('not_provided')}",
            ))
            for column, detail in (
                (2, ai_value), (3, quality), (5, ao_command_text),
                (6, applied_text), (7, ao_quality),
            ):
                item = self.analog_table.item(channel, column)
                if item is not None:
                    item.setToolTip(f"{detail}\n{source_details}")

        for channel in range(3):
            quality, quality_fresh, age = self._source_quality(snapshot, words, 68 + channel, 87 + channel, now)
            current_offsets = (32 + 2 * channel, 33 + 2 * channel)
            current_words = (words[current_offsets[0]], words[current_offsets[1]])
            current_received_fresh = self._input_words_fresh(snapshot, current_offsets, now)
            # Every 16-bit pattern is legal inside the signed 32-bit current
            # payload (negative values commonly have a 0xFFFF high word).
            # Availability comes from quality/age and both receive timestamps.
            current_fresh = (
                quality_fresh and current_received_fresh
            )
            bus_offset = 38 + channel
            bus_received_fresh = self._input_word_fresh(snapshot, bus_offset, now)
            bus_fresh = quality_fresh and words[bus_offset] != UNKNOWN_WORD and bus_received_fresh
            power_offsets = (41 + 2 * channel, 42 + 2 * channel)
            power_words = (words[power_offsets[0]], words[power_offsets[1]])
            power_received_fresh = self._input_words_fresh(snapshot, power_offsets, now)
            power_fresh = (
                quality_fresh and power_received_fresh
            )
            channel_fresh = current_fresh and bus_fresh and power_fresh
            if (
                not current_received_fresh or not bus_received_fresh or not power_received_fresh
            ) and self._t("stale") not in quality:
                quality = f"{quality} / {self._t('stale')}"
            current = _signed32(*current_words) if channel_fresh else None
            bus = words[bus_offset] if channel_fresh else None
            power = _u32(*power_words) if channel_fresh else None
            mask = words[76 + channel]
            mask_fresh = mask != UNKNOWN_WORD and self._input_word_fresh(snapshot, 76 + channel, now)
            current_text = self._retained_table_value(
                self.ina_table, channel, 1, current, current is not None,
            )
            bus_text = self._retained_table_value(
                self.ina_table, channel, 2, bus, bus is not None,
            )
            power_text = self._retained_table_value(
                self.ina_table, channel, 3, power, power is not None,
            )
            mask_value = f"0x{mask:04X}" if mask_fresh else None
            mask_text = self._retained_table_value(
                self.ina_table, channel, 5, mask_value, mask_fresh,
            )
            _set_row(self.ina_table, channel, (
                f"INA{channel + 1}", current_text,
                bus_text, power_text,
                quality, mask_text,
                none if age is None else f"{age} ms",
            ), right_columns=(1, 2, 3, 5, 6), centered_columns=(0,))

        for axis in range(3):
            status_age_offset = 91 + axis
            status_age_word_fresh = self._input_word_fresh(snapshot, status_age_offset, now)
            status_age = (
                self._current_source_age(snapshot, words[status_age_offset], status_age_offset, now)
                if status_age_word_fresh else None
            )
            axis_status_fresh = self._input_word_fresh(snapshot, 106 + axis, now)
            axis_status = words[106 + axis] if axis_status_fresh else UNKNOWN_WORD
            status_stale = bool(
                not status_age_word_fresh or not axis_status_fresh
                or (status_age is not None and status_age >= STALE_AFTER_MS)
            )
            status_base = (
                self._axis_status(axis_status)
                if axis_status_fresh and axis_status != UNKNOWN_WORD else None
            )
            status_value = (
                f"{status_base} / {self._t('stale')}" if status_base is not None and status_stale
                else status_base
            )
            status_text = self._retained_table_value(
                self.axis_table, axis, 2, status_value, status_base is not None,
                cache_value=status_base,
            )
            position_age = self._current_source_age(snapshot, words[120], 120, now)
            online_fresh = self._input_word_fresh(snapshot, 99, now) and words[99] != UNKNOWN_WORD
            online = online_fresh and bool(words[99] & (1 << axis))
            position_offsets = (100 + 2 * axis, 101 + 2 * axis)
            position_words = (words[position_offsets[0]], words[position_offsets[1]])
            # Either 16-bit half may be 0xFFFF in a valid signed 32-bit count;
            # the source-age, current-input, status, and online gates decide validity.
            position = _signed32(*position_words) if (
                online and axis_status_fresh and axis_status != UNKNOWN_WORD
                and self._input_words_fresh(snapshot, position_offsets, now)
                and self._input_word_fresh(snapshot, 120, now)
                and status_age is not None and status_age < STALE_AFTER_MS
                and position_age is not None and position_age < STALE_AFTER_MS
            ) else None
            position_text = self._retained_table_value(
                self.axis_table, axis, 1, position, position is not None,
            )
            enable_command_state = self._axis_enable_command_label(
                axis, snapshot, words, now,
            )
            _set_row(self.axis_table, axis, (
                f"J{axis + 1}", position_text,
                status_text, none if status_age is None else f"{status_age} ms",
                enable_command_state,
            ), right_columns=(1, 3), centered_columns=(0, 2, 4))

    def _render_motion_readout(self, words: tuple[int, ...], snapshot, now_monotonic_s: float) -> None:
        diagnostic_received_fresh = self._input_words_fresh(snapshot, (97, 98), now_monotonic_s)
        diagnostic_fresh = diagnostic_received_fresh and words[97] != UNKNOWN_WORD and words[98] != UNKNOWN_WORD
        if diagnostic_fresh:
            self._last_motion_values = (words[97], words[98])
        cached = not diagnostic_fresh and self._last_motion_values is not None
        if diagnostic_fresh:
            motion_state, motion_fault = words[97], words[98]
        elif cached:
            motion_state, motion_fault = self._last_motion_values
        else:
            motion_state = motion_fault = UNKNOWN_WORD
        state_fresh = motion_state != UNKNOWN_WORD
        fault_fresh = motion_fault != UNKNOWN_WORD
        state_labels = self._t("motion_states")
        state_name = (
            state_labels[motion_state]
            if state_fresh and 0 <= motion_state < len(state_labels) else self._t("unknown")
        )
        detail = ""
        if fault_fresh and motion_fault == 0:
            detail = self._t("motion_fault_none")
        elif fault_fresh:
            if motion_fault & 0x0001:
                detail += self._t("motion_fault_invalid")
            if motion_fault & 0x0002:
                detail += self._t("motion_fault_rtu")
            if motion_fault & 0x0004:
                detail += self._t("motion_fault_timeout")
            unknown_bits = motion_fault & ~0x0007
            if unknown_bits:
                detail += self._t("motion_fault_unknown").format(bits=unknown_bits)
        stale_suffix = (
            self._t("cached_stale_suffix") if cached
            else "" if diagnostic_received_fresh else self._t("motion_stale")
        )
        full_text = self._t("motion_readout").format(
            state=motion_state if motion_state != UNKNOWN_WORD else "—",
            state_name=state_name,
            fault=f"{motion_fault:04X}" if motion_fault != UNKNOWN_WORD else "—",
            detail=detail,
            stale=stale_suffix,
        )
        self.motion_readout_label.setText(full_text)
        if fault_fresh:
            compact_fault = (
                self._t("motion_fault_none").removeprefix(" · ")
                if motion_fault == 0
                else f"0x{motion_fault:04X} {detail.removeprefix(' · ')}".strip()
            )
        else:
            compact_fault = self._t("unavailable")
        self.motion_readout_label.set_compact_text(
            f"{state_name} · {compact_fault}{stale_suffix}"
        )

    def _render_rtu_readout(self, words: tuple[int, ...], snapshot, now_monotonic_s: float) -> None:
        offsets = tuple(range(114, 120))
        requests, success, empty, invalid, rx_length, result_code = words[114:120]
        result_names = self._t("rtu_result_names")
        values = (requests, success, empty, invalid, rx_length, result_code)
        fresh_values = []
        any_stale = False
        for offset, value in zip(offsets, values):
            if self._input_word_fresh(snapshot, offset, now_monotonic_s):
                self._last_rtu_values[offset] = value
                fresh_values.append(value)
            else:
                any_stale = True
                fresh_values.append(self._last_rtu_values.get(offset, self._t("unavailable")))
        displayed_result = fresh_values[-1]
        result_name = (
            result_names[displayed_result]
            if isinstance(displayed_result, int)
            and displayed_result != UNKNOWN_WORD
            and displayed_result < len(result_names)
            else self._t("unknown")
        )
        # RTU counters are explicitly allowed to wrap through 0xFFFF; receipt
        # timestamps distinguish a fresh counter value from an unread slot.
        self.rtu_readout_label.setText(
            self._t("rtu_readout").format(
                requests=fresh_values[0],
                success=fresh_values[1],
                empty=fresh_values[2],
                invalid=fresh_values[3],
                rx_length=fresh_values[4],
                result_code=fresh_values[5],
                result_name=result_name,
                stale=self._t("rtu_stale") if any_stale else "",
            )
        )

    def _update_arm_status_from_snapshot(self, snapshot) -> None:
        if self._backend_mode == "codesys" and self._codesys_owner_lease_active():
            self.arm_status_label.setText(self._control_lease_status(self._armed))
            return
        if self._armed:
            self.arm_status_label.setText(self._t("armed_status"))
            return
        blocked = self._snapshot_motion_block_reason(snapshot)
        self.arm_status_label.setText(blocked or self._t("arm_status"))

    def _status_quality_only(self, status: int) -> str:
        if status == UNKNOWN_WORD:
            return self._t("unknown")
        parts = [self._t("valid") if status & STATUS_VALID else self._t("invalid")]
        if status & STATUS_OVERRANGE:
            parts.append(self._t("overrange"))
        parts.append(self._t("calibrated") if status & STATUS_CALIBRATED else self._t("uncalibrated"))
        if status & STATUS_STALE:
            parts.append(self._t("stale"))
        return " / ".join(parts)

    def _axis_status(self, value: int) -> str:
        if value == UNKNOWN_WORD:
            return self._t("unknown")
        if value == 0x0001:
            return f"{self._t('stopped_state')} (0x0001)"
        return self._t("drive_status_value").format(value=value)

    def _axis_enable_command_label(self, axis: int, snapshot, words, now: float) -> str:
        unknown = self._t("enable_command_unknown")
        if not self._axis_command_telemetry_fresh(axis, snapshot, words, now):
            cached = self._last_enable_command_states[axis]
            if cached is not None:
                cached_label = self._t(
                    "enable_command_confirmed_on" if cached else "enable_command_confirmed_off"
                )
                return self._t("enable_command_cached_stale").format(state=cached_label)
            return unknown
        bit = 1 << axis
        if not self._enable_state_received or not (self._enable_known_mask & bit):
            return self._stale_enable_command_label(axis)
        enabled = bool(self._enabled_axis_mask & bit)
        confirmed = self._t(
            "enable_command_confirmed_on"
            if enabled
            else "enable_command_confirmed_off"
        )
        self._last_enable_command_states[axis] = enabled
        return confirmed

    def _axis_command_telemetry_fresh(self, axis: int, snapshot, words, now: float) -> bool:
        if (
            not 0 <= axis < 3
            or not self._connected
            or self._closing
            or words is None
            or words[80] not in DIRECT_SUPPORTED_MAP_VERSIONS
            or not getattr(snapshot, "map_supported", words[80] in DIRECT_SUPPORTED_MAP_VERSIONS)
            or not self._input_words_fresh(
                snapshot, (80, 97, 98, 99, 106 + axis, 91 + axis,
                           100 + axis * 2, 101 + axis * 2, 120), now,
            )
        ):
            return False
        bit = 1 << axis
        status_age = self._current_source_age(snapshot, words[91 + axis], 91 + axis, now)
        position_age = self._current_source_age(snapshot, words[120], 120, now)
        return bool(
            words[97] != UNKNOWN_WORD
            and words[97] != MOTION_FAULT
            and words[98] == 0
            and words[99] != UNKNOWN_WORD
            and words[99] & bit
            and words[106 + axis] != UNKNOWN_WORD
            and status_age is not None
            and status_age < STALE_AFTER_MS
            and position_age is not None
            and position_age < STALE_AFTER_MS
        )

    def _stale_enable_command_label(self, axis: int) -> str:
        cached = self._last_enable_command_states[axis]
        if cached is None:
            return self._t("enable_command_unknown")
        cached_label = self._t(
            "enable_command_confirmed_on" if cached else "enable_command_confirmed_off"
        )
        return self._t("enable_command_cached_stale").format(state=cached_label)

    def _render_di_status(self, mask=None, fresh=False, source_age_ms=None,
                          now=None, quality=None) -> None:
        """Display measured DI values; never enqueue controller actions."""
        rows = self._di_status.update(
            mask, bool(fresh), source_age_ms,
            time.monotonic() if now is None else now,
            bool(self._connected), self._language,
        )
        for row in rows:
            color = COLORS[
                "good" if row.state == "fresh" else
                "warning" if row.state == "stale" else "secondary_text"
            ]
            detail = row.tooltip + (f"\n{quality}" if quality else "")
            value_text = (
                self._t("digital_on") if row.value_text == "ON"
                else self._t("digital_off") if row.value_text == "OFF"
                else row.value_text
            )
            values = (f"DI{row.channel}", value_text, row.freshness_text, row.age_text)
            for column, value in enumerate(values):
                item = self.di_status_table.item(row.channel - 1, column)
                if item is None:
                    item = QTableWidgetItem()
                    self.di_status_table.setItem(row.channel - 1, column, item)
                item.setText(value)
                item.setToolTip(detail)
                item.setData(Qt.ItemDataRole.AccessibleTextRole, detail)
                item.setForeground(QBrush(QColor(color)))
                item.setBackground(QBrush())
                item.setTextAlignment(
                    Qt.AlignmentFlag.AlignVCenter |
                    (
                        Qt.AlignmentFlag.AlignRight
                        if column == 3 else Qt.AlignmentFlag.AlignHCenter
                    )
                )

    def _clear_tables(self) -> None:
        self._pending_do_tokens.clear()
        for table in (self.digital_table, self.di_status_table, self.analog_table, self.ina_table):
            for row in range(table.rowCount()):
                for column in range(table.columnCount()):
                    if table is self.analog_table and column >= 9:
                        continue
                    if table is self.digital_table and column in (1, 2, 3):
                        value = ""
                    elif table is self.di_status_table and column == 0:
                        value = f"DI{row + 1}"
                    else:
                        value = (
                            self._do_channel_label(row)
                            if table is self.digital_table and column == 0
                            else f"AI{row + 1}/AO{row + 1}"
                            if table is self.analog_table and column == 0
                            else f"INA{row + 1}"
                            if table is self.ina_table and column == 0
                            else self._t("unavailable")
                        )
                    table.setItem(row, column, QTableWidgetItem(value))
        self._render_empty_axis_rows()
        for row in range(self.digital_table.rowCount()):
            self._render_do_channel_name(row)
            result = self.digital_table.item(row, 7)
            if result is not None:
                self._set_do_result(row, "—")
            self._render_do_hardware_status(row)
        self._render_di_status()

    def _render_empty_axis_rows(self) -> None:
        for axis in range(3):
            _set_row(self.axis_table, axis, (
                f"J{axis + 1}", self._t("unavailable"), self._t("unknown"),
                self._t("unavailable"), self._stale_enable_command_label(axis),
            ), right_columns=(1, 3), centered_columns=(0, 2, 4))

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is getattr(self, "_drives_viewport", None)
            and event.type() == QEvent.Type.Resize
        ):
            self._update_drives_form_direction()
        if watched in (self.di_status_table, self.digital_table) and event.type() in (
            QEvent.Type.StyleChange,
            QEvent.Type.FontChange,
        ):
            self._digital_table_layout_timer.start(0)
        return super().eventFilter(watched, event)

    def _fit_digital_io_table_heights(self) -> None:
        """Recompute bounded table heights after the active font/theme is applied."""
        self._fit_do_image_column_width()

        def fitted_height(table, row_count: int) -> int:
            header = table.horizontalHeader()
            header_height = max(header.height(), header.sizeHint().height())
            rows_height = sum(table.rowHeight(row) for row in range(row_count))
            chrome = 2 * table.frameWidth() + 4
            return header_height + rows_height + chrome

        self.di_status_table.setMinimumHeight(
            fitted_height(self.di_status_table, 4)
        )
        self.di_status_table.setMaximumHeight(
            fitted_height(self.di_status_table, 6)
        )
        do_height = fitted_height(self.digital_table, self.digital_table.rowCount())
        self.digital_table.setMinimumHeight(do_height)
        self.digital_table.setMaximumHeight(do_height)

    def _fit_do_image_column_width(self) -> None:
        header = self.digital_table.horizontalHeader()
        item = self.digital_table.horizontalHeaderItem(4)
        text = item.text() if item is not None else self._t("digital_header")[4]
        text_width = header.fontMetrics().horizontalAdvance(text)
        header.resizeSection(4, max(160, text_width + 24))

    def _fit_axis_table_height(self) -> None:
        header = self.axis_table.horizontalHeader()
        margins = self.axis_table.contentsMargins()
        header_height = max(header.height(), header.sizeHint().height())
        rows_height = sum(self.axis_table.rowHeight(row) for row in range(self.axis_table.rowCount()))
        required_height = (
            header_height + rows_height + 2 * self.axis_table.frameWidth()
            + margins.top() + margins.bottom() + 4
        )
        self.axis_table.setMinimumHeight(max(self.axis_table.minimumHeight(), required_height))
        self.axis_table.setMaximumHeight(required_height)

    def _current_frame_age_text(self) -> str:
        if self._last_snapshot is None:
            return self._t("unavailable")
        try:
            age = (time.monotonic() - float(self._last_snapshot.received_monotonic_s)) * 1000
            if not math.isfinite(age) or age < 0:
                return self._t("unavailable")
            return f"{age:.0f} ms" + (" · stale" if age >= STALE_AFTER_MS else "")
        except (AttributeError, TypeError, ValueError):
            return self._t("unavailable")

    def _refresh_frame_age(self) -> None:
        if self._last_snapshot is not None:
            self._render_connection_status()
            # Update displayed per-source ages between polls; stale or
            # disconnected measurements are suppressed by _frame_fresh.
            self._render_snapshot(self._last_snapshot)
            self._check_home_offset_snapshot()
            self._set_controls_enabled(self._armed)
            self._update_safety_buttons()

    def _check_home_offset_snapshot(self) -> None:
        flow = self._home_offset_flow
        if flow is None:
            return
        if flow.get("stage") == "waiting_cycle_done":
            self._check_codesys_home_offset_cycle_done(flow)
            return
        if flow.get("stage") == "waiting_hold":
            self._check_home_auto_hold_safety()
            return
        if flow.get("is_all"):
            self._advance_home_offset_all_flow(flow)
            return
        stage = flow.get("stage")
        waiting_fresh_feedback = stage == "waiting_fresh_feedback"
        during_config_read = stage == "waiting_config_done" and self._busy
        reason = self._home_offset_safety_reason(
            flow, require_axis_feedback=not during_config_read,
        )
        if reason is not None:
            if waiting_fresh_feedback and "status or encoder feedback is stale" in reason:
                self._advance_home_offset_flow(flow)
            else:
                self._cancel_home_offset_flow(reason, clear_pending=True)
        elif waiting_fresh_feedback:
            self._advance_home_offset_flow(flow)

    def _update_safety_buttons(self) -> None:
        connected = self._connected and self.is_connected
        available = connected and not self._closing and not self._action_waiting
        sequence_active = self.sequence_active
        self.arm_button.setEnabled(
            available and not sequence_active and not self._armed and self._snapshot_can_arm()
        )
        self.disarm_button.setEnabled(
            connected and not self._closing
            and not self.sfc_recovery_pending
            and (sequence_active or self._armed or self._snapshot_keepalive_capable())
        )
        self.reset_fault_button.setEnabled(
            available and not sequence_active
            and not self._fault_reset_pending and self._snapshot_can_reset_fault()
        )
        self._update_stop_button()
        self._update_do_hardware_editing()

    def _update_stop_button(self) -> None:
        state = self._sequence_runner.state
        hosted_state = self._hosted_sfc.state if self.sfc_active else None
        outcome_pending = state in {"stopping", "unresolved"} or hosted_state in {
            HostedSfcState.STOPPING,
            HostedSfcState.UNRESOLVED,
        }
        self.stop_button.setEnabled(
            self._connected
            and (self.sfc_active or self._snapshot_map_supported())
            and not self._closing
            and not outcome_pending
        )
        self.stop_button.setToolTip(
            self._t("stop_outcome_pending") if outcome_pending else ""
        )

    def _retained_value(self, key: tuple[int, int, int], value, fresh: bool, *, cache_value=None) -> str:
        none = self._t("unavailable")
        if fresh and value is not None and str(value) != none:
            remembered = value if cache_value is None else cache_value
            if remembered is not None and str(remembered) != none:
                self._last_display_values[key] = str(remembered)
            return str(value)
        previous = self._last_display_values.get(key)
        if previous is None:
            return none
        return f"{previous} ({self._t('cached_stale')})"

    def _retained_table_value(self, table, row: int, column: int, value, fresh: bool, *, cache_value=None) -> str:
        return self._retained_value(
            (id(table), row, column), value, fresh, cache_value=cache_value
        )

    def _confirm(self, title_key: str, body_key: str, **format_values) -> bool:
        answer = QMessageBox.question(
            self,
            self._t(title_key),
            self._t(body_key).format(**format_values),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _read_home_config(self) -> None:
        if not self._require_armed():
            return
        if (
            self._home_offset_flow is not None
            or self._home_speed_flow is not None
            or self._action_waiting or self._busy
        ):
            return
        axis = int(self.axis_combo.currentData())
        if not self._axis_manual_data_fresh(axis):
            self.command_status_label.setText(
                f"{self._t('command_status')}: {self._t('home_offset_blocked')}"
            )
            return
        if self._request_action(
            "submit", "read_home_config", axis, 0,
            self.home_speed_spin.value(), self.acceleration_spin.value(),
        ):
            self._home_config_pending_axis = axis
            self._render_home_config()

    def _home_speed_values(self) -> tuple[int, int, int]:
        return tuple(int(spin.value()) for spin in self.home_speed_spins)

    def _render_home_speed_axis_status(self, axis: int) -> None:
        if not 0 <= axis < len(self.home_speed_status_labels):
            return
        requested = self.home_speed_spins[axis].value()
        phase = self._home_speed_axis_phase[axis]
        if phase == "waiting_config":
            text = self._t("home_speed_waiting_config").format(axis=axis + 1)
        elif phase == "waiting_write":
            text = self._t("home_speed_waiting_write").format(axis=axis + 1)
        elif self._home_speed_confirmed_by_axis[axis] == requested:
            text = self._t("home_speed_confirmed").format(rpm=requested)
        elif phase == "failed" and self._home_speed_axis_error[axis]:
            text = self._t("home_speed_failed").format(
                reason=self._home_speed_axis_error[axis]
            )
        else:
            text = self._t("home_speed_unconfirmed")
        self.home_speed_status_labels[axis].setText(text)
        self.home_speed_status_labels[axis].setToolTip(self._t("home_speed_help"))

    def _clear_home_speed_confirmations(self) -> None:
        self._home_speed_confirmed_by_axis = [None, None, None]
        self._home_speed_axis_phase = ["idle", "idle", "idle"]
        self._home_speed_axis_error = [None, None, None]
        if hasattr(self, "home_speed_status_labels"):
            for axis in range(3):
                self._render_home_speed_axis_status(axis)
            self.home_speed_summary_label.setText("")
        if hasattr(self, "home_speed_write_button"):
            self._update_home_speed_controls()

    def _home_speed_readiness_reason(self) -> str | None:
        worker = self._worker
        if self._backend_mode != "direct_psoc":
            return "Direct PSoC is not the selected control backend"
        if (
            worker is None or not self._connected or not self.is_connected
            or self._closing or not self._worker_transport_connected(worker)
        ):
            return "Direct PSoC connection is unavailable"
        if not self._armed or not bool(getattr(worker, "_armed", False)):
            return "Direct PSoC controls are not enabled"
        if self._home_offset_flow is not None or self.sequence_active:
            return "another Home or sequence flow is active"
        if self._pending_teach_drive_state is not None:
            return "a Teach drive-state request is pending"
        if self._action_waiting or self._busy:
            return "another controller action is pending or busy"
        if not self._snapshot_controls_fresh():
            return "motion telemetry is stale or unavailable"
        snapshot = self._last_snapshot
        words = self._snapshot_words(snapshot)
        if words is None:
            return "motion telemetry is unavailable"
        reason = self._snapshot_motion_block_reason(
            snapshot, time.monotonic(), require_fresh_ao=False
        )
        if reason is not None:
            return reason
        if words[97] not in (MOTION_IDLE, MOTION_DONE) or words[98] != 0:
            return "the controller is not idle and fault-free"
        for axis in range(3):
            offset = 106 + axis
            if not self._input_word_fresh(snapshot, offset):
                return f"J{axis + 1} status is stale"
            if words[offset] != 0x0001:
                return f"J{axis + 1} is not confirmed stopped"
        service_session = (id(worker), getattr(worker, "_client_session", None))
        status = self._drive_command_status.strip().lower()
        received_at = self._drive_state_received_monotonic_s
        if (
            self._drive_service_session != service_session
            or received_at is None
        ):
            return "Direct service state is unavailable or belongs to another session"
        if status not in {"idle", "done"}:
            return f"Direct service is {status or 'unavailable'}"
        return None

    def _update_home_speed_controls(self) -> None:
        if not hasattr(self, "home_speed_write_button"):
            return
        enabled = (
            self._home_speed_flow is None
            and self._home_speed_readiness_reason() is None
        )
        self.home_speed_write_button.setEnabled(enabled)
        for spin in self.home_speed_spins:
            spin.setEnabled(self._home_speed_flow is None and not self._action_waiting)

    def _on_home_speed_inputs_changed(self, *_args) -> None:
        flow = self._home_speed_flow
        if flow is not None and self._home_speed_values() != flow.get("values"):
            self._cancel_home_speed_flow("requested RPM input changed")
        for axis in range(3):
            if (
                self._home_speed_axis_phase[axis] == "failed"
                and self._home_speed_confirmed_by_axis[axis]
                == self.home_speed_spins[axis].value()
            ):
                self._home_speed_axis_phase[axis] = "idle"
                self._home_speed_axis_error[axis] = None
            self._render_home_speed_axis_status(axis)
        self._update_home_speed_controls()

    def _write_home_speed(self) -> None:
        values = self._home_speed_values()
        worker = self._worker
        session = getattr(worker, "_client_session", None)
        reason = self._home_speed_readiness_reason()
        if reason is not None:
            self.home_speed_summary_label.setText(
                f"{self._t('home_speed_blocked')} {reason}"
            )
            return
        if not self._confirm(
            "home_speed_confirm_title", "home_speed_confirm",
            j1=values[0], j2=values[1], j3=values[2],
        ):
            return
        if (
            values != self._home_speed_values()
            or worker is not self._worker
            or worker is None
            or getattr(worker, "_client_session", None) != session
            or self._home_speed_readiness_reason() is not None
        ):
            self.home_speed_summary_label.setText(self._t("home_speed_blocked"))
            return
        self._home_speed_request_sequence += 1
        session = getattr(worker, "_client_session", None)
        self._home_speed_flow = {
            "id": self._home_speed_request_sequence,
            "worker": worker,
            "session": session,
            "service_session": (id(worker), session),
            "values": values,
            "axis": 0,
            "stage": "reading_config",
            "sequence": None,
            "command": HOME_SPEED_READ_COMMAND,
            "token": None,
            "deadline_s": time.monotonic() + HOME_SPEED_FLOW_TIMEOUT_S,
            "dispatch_s": None,
        }
        for axis in range(3):
            self._home_speed_axis_phase[axis] = "idle"
            self._home_speed_axis_error[axis] = None
            self._render_home_speed_axis_status(axis)
        if not self._dispatch_home_speed_command(self._home_speed_flow):
            self._cancel_home_speed_flow("Home Config command could not be queued")
            return
        self._home_speed_timer.start()

    def _dispatch_home_speed_command(self, flow: dict[str, object]) -> bool:
        if self._home_speed_flow is not flow:
            return False
        axis = int(flow["axis"])
        command = int(flow["command"])
        self._home_speed_request_sequence += 1
        phase = "config" if command == HOME_SPEED_READ_COMMAND else "write"
        token = f"home-speed:{flow['id']}:{axis}:{phase}:{self._home_speed_request_sequence}"
        flow["token"] = token
        flow["sequence"] = None
        flow["dispatch_s"] = time.monotonic()
        self._log_home_speed_event("request", flow)
        if command == HOME_SPEED_READ_COMMAND:
            self.home_speed_summary_label.setText(
                self._t("home_speed_waiting_config").format(axis=axis + 1)
            )
            flow["stage"] = "reading_config"
            self._home_config_pending_axis = axis
            self._home_speed_axis_phase[axis] = "waiting_config"
            self._home_speed_axis_error[axis] = None
            self._render_home_config()
            self._render_home_speed_axis_status(axis)
            return self._request_action(
                "submit", "read_home_config", axis, 0, 1, 0, token=token
            )
        flow["stage"] = "writing_speed"
        self.home_speed_summary_label.setText(
            self._t("home_speed_waiting_write").format(axis=axis + 1)
        )
        self._home_speed_axis_phase[axis] = "waiting_write"
        self._home_speed_axis_error[axis] = None
        self._render_home_speed_axis_status(axis)
        return self._request_action(
            "submit", "set_home_speed", axis, 0,
            int(flow["values"][axis]), 0, token=token,
        )

    def _home_speed_safety_reason(self, flow: dict[str, object]) -> str | None:
        if self._home_speed_flow is not flow:
            return "sequence was canceled"
        now = time.monotonic()
        if now >= float(flow["deadline_s"]):
            return "whole-sequence timeout"
        worker = flow.get("worker")
        if worker is not self._worker:
            return "Direct worker changed"
        if (
            not self._connected or not self.is_connected or self._closing
            or not self._worker_transport_connected(worker)
        ):
            return "connection lost"
        if getattr(worker, "_client_session", None) != flow.get("session"):
            return "connection session changed"
        if self._drive_service_session != flow.get("service_session"):
            return "service session changed"
        if not self._armed or not bool(getattr(worker, "_armed", False)):
            status = self._drive_command_status.strip().lower()
            return f"Direct controls were disarmed (service status={status})"
        if self._home_offset_flow is not None or self.sequence_active:
            return "another motion or sequence flow started"
        if self._pending_teach_drive_state is not None:
            return "a Teach drive-state request started"
        if self._home_speed_values() != flow.get("values"):
            return "requested RPM input changed"
        status = self._drive_command_status.strip().lower()
        if status in {
            "fault", "rejected", "timeout", "timeout_stopping", "uncertain", "disconnected",
            "home_config_invalid", "home_config_stale",
        }:
            return f"Direct service reported {status}"
        # Worker state signals are emitted on change; telemetry below owns freshness.
        if self._drive_state_received_monotonic_s is None:
            return "Direct service state is unavailable"
        snapshot = self._last_snapshot
        if snapshot is None or not self._snapshot_controls_fresh():
            return "motion telemetry became stale or unavailable"
        words = self._snapshot_words(snapshot)
        if words is None:
            return "motion telemetry became unavailable"
        if words[98] != 0 or words[97] == MOTION_FAULT:
            return "controller fault is active"
        for axis in range(3):
            offset = 106 + axis
            if not self._input_word_fresh(snapshot, offset, now):
                return f"J{axis + 1} status became stale"
            if words[offset] != 0x0001:
                return f"J{axis + 1} is no longer confirmed stopped"
        if words[97] not in {
            MOTION_IDLE, MOTION_DONE, MOTION_DISPATCHING, MOTION_EXECUTING,
        }:
            return "controller motion state became unavailable"
        expected_sequence = flow.get("sequence")
        expected_command = int(flow.get("command", 0))
        if (
            words[97] in (MOTION_DISPATCHING, MOTION_EXECUTING)
            and expected_sequence is not None
            and words[96] == expected_sequence
            and words[113] != expected_command
        ):
            return "active command does not match this Home Speed step"
        return None

    def _advance_home_speed_flow(self, flow: dict[str, object]) -> None:
        if self._home_speed_flow is not flow:
            return
        safety_reason = self._home_speed_safety_reason(flow)
        if safety_reason is not None:
            self._cancel_home_speed_flow(safety_reason)
            return
        if flow.get("stage") not in {"waiting_config_done", "waiting_speed_done"}:
            return
        if self._action_waiting or self._busy:
            return
        if self._drive_command_status.strip().lower() != "done":
            return
        dispatch_s = flow.get("dispatch_s")
        if (
            dispatch_s is None
            or self._drive_state_received_monotonic_s is None
            or self._drive_state_received_monotonic_s < float(dispatch_s)
        ):
            return
        snapshot = self._last_snapshot
        words = self._snapshot_words(snapshot) if snapshot is not None else None
        if words is None:
            return
        try:
            received_at = float(snapshot.received_monotonic_s)
        except (AttributeError, TypeError, ValueError, OverflowError):
            return
        dispatch_s = flow.get("dispatch_s")
        if dispatch_s is None or received_at < float(dispatch_s):
            return
        if not self._input_words_fresh(
            snapshot, (96, 97, 98, 113, 106, 107, 108), time.monotonic()
        ):
            return
        sequence = flow.get("sequence")
        command = int(flow["command"])
        if sequence is None or words[96] != sequence:
            return
        if words[97] == MOTION_DONE and words[113] != command:
            self._cancel_home_speed_flow(
                "matching DONE reported a different active command"
            )
            return
        if words[97] != MOTION_DONE or words[113] != command:
            return
        axis = int(flow["axis"])
        if command == HOME_SPEED_READ_COMMAND:
            state = self._home_config_state
            if (
                state is None or state[2] != sequence
                or state[1] != axis or state[3] != flow.get("session")
            ):
                return
            masks = state[0]
            if masks is None or not masks[1] & (1 << axis):
                self._cancel_home_speed_flow(
                    f"Home Config for J{axis + 1} was invalid or mismatched"
                )
                return
            if flow["stage"] != "waiting_config_done":
                return
            self._log_home_speed_event("config_done", flow)
            self._home_config_pending_axis = None
            self._render_home_config()
            flow["command"] = HOME_SPEED_WRITE_COMMAND
            flow["stage"] = "writing_speed"
            if not self._dispatch_home_speed_command(flow):
                self._cancel_home_speed_flow(
                    f"Home Speed write for J{axis + 1} could not be queued"
                )
            return
        if flow["stage"] != "waiting_speed_done":
            return
        self._home_speed_confirmed_by_axis[axis] = int(flow["values"][axis])
        self._log_home_speed_event("write_done", flow)
        self._home_speed_axis_phase[axis] = "confirmed"
        self._home_speed_axis_error[axis] = None
        self._render_home_speed_axis_status(axis)
        if axis < 2:
            flow["axis"] = axis + 1
            flow["command"] = HOME_SPEED_READ_COMMAND
            flow["stage"] = "reading_config"
            if not self._dispatch_home_speed_command(flow):
                self._cancel_home_speed_flow(
                    f"Home Config read for J{axis + 2} could not be queued"
                )
            return
        self._home_speed_flow = None
        self._home_speed_timer.stop()
        self.home_speed_summary_label.setText(self._t("home_speed_flow_complete"))
        self._set_controls_enabled(self._armed)
        self._update_home_speed_controls()

    def _check_home_speed_flow(self) -> None:
        flow = self._home_speed_flow
        if flow is None:
            self._update_home_speed_controls()
            return
        reason = self._home_speed_safety_reason(flow)
        if reason is not None:
            self._cancel_home_speed_flow(reason)
            return
        self._advance_home_speed_flow(flow)

    def _log_home_speed_event(
        self, stage: str, flow: dict[str, object], *, reason: str | None = None,
    ) -> None:
        axis = int(flow["axis"])
        parts = [
            f"Home Speed stage={stage}", f"phase={flow.get('stage')}",
            f"axis=J{axis + 1}", f"session={flow.get('session')}",
            f"command={flow.get('command')}", f"sequence={flow.get('sequence')}",
            f"requested_rpm={flow['values'][axis]}",
        ]
        if reason is not None:
            parts.append(f"reason={reason}")
        self.status_changed.emit("; ".join(parts))

    def _cancel_home_speed_flow(self, reason: str) -> None:
        flow = self._home_speed_flow
        if flow is None:
            return
        self._log_home_speed_event("cancel", flow, reason=reason)
        self._home_speed_flow = None
        self._home_speed_timer.stop()
        axis = int(flow.get("axis", 0))
        if self._home_config_pending_axis == axis:
            self._home_config_pending_axis = None
            self._render_home_config()
        if (
            0 <= axis < 3
            and self._home_speed_confirmed_by_axis[axis] != int(flow["values"][axis])
        ):
            self._home_speed_axis_phase[axis] = "failed"
            phase = "Home Config read" if flow.get("command") == HOME_SPEED_READ_COMMAND else "Home Speed write"
            self._home_speed_axis_error[axis] = f"{phase}: {reason}"
            self._render_home_speed_axis_status(axis)
        if "session changed" in reason or reason in {"disconnected", "connection lost", "worker stopped"}:
            self._clear_home_speed_confirmations()
        self.home_speed_summary_label.setText(self._t("home_speed_flow_stopped"))
        self.command_status_label.setText(
            f"{self._t('command_status')}: "
            f"{self._t('home_speed_cancelled').format(reason=reason)}"
        )
        self._set_controls_enabled(self._armed)
        self._update_home_speed_controls()

    def _home_offset(self) -> None:
        axis = int(self.axis_combo.currentData() or 0)
        worker = self._worker
        self._log_home_offset_event(
            "click",
            axis=axis,
            session=getattr(worker, "_client_session", None),
        )
        if not self._require_armed():
            self._log_home_offset_event(
                "blocked", axis=axis,
                session=getattr(worker, "_client_session", None),
                reason="service is not enabled or connected",
            )
            return
        if (
            self._home_offset_flow is not None
            or self._home_speed_flow is not None
            or self._action_waiting or self._busy
        ):
            self._log_home_offset_event(
                "blocked", axis=axis,
                session=getattr(worker, "_client_session", None),
                reason=(
                    "another Home + Offset flow is active"
                    if self._home_offset_flow is not None else
                    "a Direct Home Speed sequence is active"
                    if self._home_speed_flow is not None else
                    "another action is awaiting its result"
                    if self._action_waiting else
                    "Direct service is busy"
                ),
            )
            return
        target = int(self.home_target_spin.value())
        speed = int(self.home_speed_spin.value())
        acceleration = int(self.acceleration_spin.value())
        if self._backend_mode == "codesys":
            if worker is None:
                self._log_home_offset_event(
                    "blocked", axis=axis, reason="CODESYS service worker is unavailable",
                )
                return
            targets = [0, 0, 0]
            targets[axis] = target
            self._dispatch_codesys_home_offset_cycle(
                axis, 1 << axis, tuple(targets), speed, acceleration, is_all=False,
            )
            return
        if not self._axis_manual_data_fresh(axis):
            self._log_home_offset_event(
                "blocked", axis=axis,
                session=getattr(worker, "_client_session", None),
                reason="axis status or encoder feedback is stale/unavailable",
            )
            self.command_status_label.setText(
                f"{self._t('command_status')}: {self._t('home_offset_blocked')}"
            )
            return
        config_state = self._home_config_state_for_axis(axis)
        if config_state is not None and config_state[0] is not None:
            masks = config_state[0]
            bit = 1 << axis
            if not masks[1] & bit:
                self._log_home_offset_event(
                    "blocked", axis=axis,
                    session=config_state[3], sequence=config_state[2],
                    reason="stored Home Config marks this axis invalid",
                )
                self.command_status_label.setText(
                    f"{self._t('command_status')}: "
                    f"{self._t('home_config_invalid').format(sequence=config_state[2], axis=axis + 1)}"
                )
                return
            if masks[3] & bit:
                self._log_home_offset_event(
                    "blocked", axis=axis,
                    session=config_state[3], sequence=config_state[2],
                    reason="stored Home Config uses noLimit mode",
                )
                self.command_status_label.setText(
                    f"{self._t('command_status')}: {self._t('home_config_no_limit')}"
                )
                return
            flow = self._new_home_offset_flow(
                axis, target, speed, acceleration,
                config_sequence=config_state[2], config_session=config_state[3],
                stage="confirming",
            )
            self._home_offset_flow = flow
            self._log_home_offset_event("config_done", flow)
            if self._begin_home_auto_hold(flow):
                return
            self._confirm_and_dispatch_home_offset(flow)
            return

        if worker is None:
            self._log_home_offset_event(
                "blocked", axis=axis, reason="Direct worker is unavailable"
            )
            return
        self._home_offset_request_sequence += 1
        config_token = f"home-config-for-offset:{self._home_offset_request_sequence}"
        flow = self._new_home_offset_flow(
            axis, target, speed, acceleration,
            config_token=config_token, stage="reading_config",
        )
        self._home_offset_flow = flow
        if self._begin_home_auto_hold(flow):
            return
        if self._request_action(
            "submit", "read_home_config", axis, 0, speed, acceleration,
            token=config_token,
        ):
            self._home_config_pending_axis = axis
            self._render_home_config()
            self._log_home_offset_event("config_request", flow)
            return
        self._home_offset_flow = None
        self._log_home_offset_event(
            "cancel", flow, reason="Home Config request was rejected by the action queue"
        )
        self.command_status_label.setText(
            f"{self._t('command_status')}: {self._t('home_offset_blocked')}"
        )

    def _home_offset_all(self) -> None:
        axis = int(self.axis_combo.currentData() or 0)
        worker = self._worker
        if not self._require_armed():
            self._log_home_offset_event(
                "blocked", axis=axis,
                session=getattr(worker, "_client_session", None),
                reason="service is not enabled or connected",
            )
            return
        if (
            self._home_offset_flow is not None
            or self._home_speed_flow is not None
            or self._action_waiting or self._busy
        ):
            self._log_home_offset_event(
                "blocked", axis=axis,
                session=getattr(worker, "_client_session", None),
                reason=(
                    "another Home + Offset flow is active"
                    if self._home_offset_flow is not None else
                    "a Direct Home Speed sequence is active"
                    if self._home_speed_flow is not None else
                    "another action is awaiting its result"
                    if self._action_waiting else
                    "Direct service is busy"
                ),
            )
            return
        targets = dict(self._home_target_by_axis)
        targets[axis] = int(self.home_target_spin.value())
        target_tuple = tuple(targets[index] for index in range(3))
        rpm = int(self.home_speed_spin.value())
        acceleration = int(self.acceleration_spin.value())
        if self._backend_mode == "codesys":
            if worker is None:
                self._log_home_offset_event(
                    "blocked", axis=axis, reason="CODESYS service worker is unavailable",
                )
                return
            self._dispatch_codesys_home_offset_cycle(
                axis, 0x0007, target_tuple, rpm, acceleration, is_all=True,
            )
            return
        for feedback_axis in range(3):
            if not self._axis_manual_data_fresh(feedback_axis):
                reason = (
                    f"J{feedback_axis + 1} status or encoder feedback is "
                    "stale/unavailable"
                )
                self._log_home_offset_event(
                    "blocked", axis=axis,
                    session=getattr(worker, "_client_session", None),
                    reason=reason,
                )
                self.command_status_label.setText(
                    f"{self._t('command_status')}: {self._t('home_offset_blocked')} "
                    f"({reason})"
                )
                return
        if worker is None:
            self._log_home_offset_event(
                "blocked", axis=axis, reason="Direct worker is unavailable"
            )
            return
        flow = self._new_home_offset_flow(
            axis, target_tuple[axis], rpm, acceleration, stage="preparing_configs",
        )
        flow.update({
            "is_all": True,
            "axes": (0, 1, 2),
            "selected_axis": axis,
            "targets": target_tuple,
            "speed_inputs": tuple(
                int(self._home_offset_speed_by_axis[index])
                for index in range(3)
            ),
            "config_states": {},
            "current_config_axis": None,
        })
        self._home_offset_flow = flow
        self._log_home_offset_event("click", flow)
        if self._begin_home_auto_hold(flow):
            return
        self._advance_home_offset_all_flow(flow)

    def _dispatch_codesys_home_offset_cycle(
        self,
        axis: int,
        axis_mask: int,
        targets: tuple[int, int, int],
        rpm: int,
        acceleration: int,
        *,
        is_all: bool,
    ) -> None:
        """Confirm and queue one PLC-owned Home + Offset Cycle request."""
        flow = self._new_home_offset_flow(
            axis, targets[axis], rpm, acceleration, stage="confirming_cycle",
        )
        flow.update({
            "is_all": is_all,
            "selected_axis": axis,
            "targets": targets,
            "cycle_mask": axis_mask,
            "speed_inputs": tuple(
                int(self._home_offset_speed_by_axis[index])
                for index in range(3)
            ),
        })
        if is_all:
            flow.update({"axes": (0, 1, 2)})
        self._home_offset_flow = flow
        self._log_home_offset_event("click", flow)
        if not self._codesys_home_cycle_context_current(flow):
            self._cancel_home_offset_flow(
                "CODESYS Home + Offset Cycle safety or input state changed before confirmation",
                clear_pending=True,
            )
            return
        self._log_home_offset_event("confirmation_prompt", flow)
        if is_all:
            confirmed = self._confirm(
                "home_confirm_all_title", "home_confirm_all",
                target1=targets[0], target2=targets[1], target3=targets[2],
                speed=rpm, acceleration=acceleration,
            )
        else:
            confirmed = self._confirm(
                "home_confirm_title", "home_confirm", axis=axis + 1,
                target=targets[axis], speed=rpm, acceleration=acceleration,
            )
        if not confirmed:
            self._cancel_home_offset_flow("confirmation_declined")
            return
        if (
            self._home_offset_flow is not flow
            or not self._codesys_home_cycle_context_current(flow)
        ):
            self._cancel_home_offset_flow(
                "CODESYS Home + Offset Cycle safety or input state changed after confirmation",
                clear_pending=True,
            )
            return
        self._home_offset_request_sequence += 1
        token = f"home-cycle:{self._home_offset_request_sequence}"
        flow.update({
            "stage": "waiting_cycle_done",
            "cycle_token": token,
            "cycle_generation_at_dispatch": self._drive_state_generation,
            "cycle_enable_generation_at_dispatch": self._enable_state_generation,
            "cycle_identity_before": self._drive_motion_identity,
            "cycle_service_session": (id(flow["worker"]), flow["session"]),
            "cycle_action_finished": False,
        })
        self._log_home_offset_event("cycle_request", flow)
        if not self._request_action(
            "home_offset_cycle", axis_mask, targets, rpm, acceleration, 60_000,
            token=token,
        ):
            self._cancel_home_offset_flow(
                "CODESYS Home + Offset Cycle was rejected by the action queue",
                clear_pending=True,
            )
            return
        self.command_status_label.setText(
            f"{self._t('command_status')}: Home + Offset Cycle submitted; waiting for PLC DONE"
        )

    def _codesys_home_cycle_context_current(self, flow: dict[str, object]) -> bool:
        worker = flow.get("worker")
        return bool(
            self._backend_mode == "codesys"
            and self._home_offset_flow is flow
            and worker is not None
            and worker is self._worker
            and not self._closing
            and self._connected
            and self.is_connected
            and self._armed
            and flow.get("session") is not None
            and getattr(worker, "_client_session", None) == flow.get("session")
            and not self._busy
            and not self._action_waiting
            and self._home_offset_inputs_match(flow)
        )

    def _check_codesys_home_offset_cycle_done(self, flow: dict[str, object]) -> None:
        if (
            self._backend_mode != "codesys"
            or self._home_offset_flow is not flow
            or flow.get("stage") != "waiting_cycle_done"
        ):
            return
        worker = flow.get("worker")
        if (
            self._closing
            or not self._connected
            or not self.is_connected
            or worker is not self._worker
            or getattr(worker, "_client_session", None) != flow.get("session")
        ):
            self._cancel_home_offset_flow(
                "CODESYS Home + Offset Cycle connection/session changed",
                clear_pending=True,
            )
            return
        service_session = self._drive_service_session
        expected_session = flow.get("cycle_service_session")
        if service_session != expected_session:
            if service_session is None:
                return
            self._cancel_home_offset_flow(
                "CODESYS service session changed during Home + Offset Cycle",
                clear_pending=True,
            )
            return
        status = self._drive_command_status.strip().lower()
        if status in {"fault", "rejected", "timeout", "timeout_stopping", "uncertain", "disconnected"}:
            self._cancel_home_offset_flow(
                f"CODESYS Home + Offset Cycle entered {status}", clear_pending=True,
            )
            return
        mask = int(flow["cycle_mask"])
        if not (
            flow.get("cycle_action_finished")
            and self._drive_state_generation > int(flow["cycle_generation_at_dispatch"])
            and not self._busy
            and status == "done"
            and self._enable_state_received
            and self._enable_state_generation > int(flow["cycle_enable_generation_at_dispatch"])
            and self._enable_known_mask & mask == mask
            and self._enabled_axis_mask & mask == mask
            and self._new_correlated_motion_identity(
                self._drive_motion_identity,
                command=CMD_ENABLE,
                mask=mask,
                previous=flow.get("cycle_identity_before"),
            )
        ):
            return
        self._log_home_offset_event("cycle_done", flow)
        self.command_status_label.setText(
            f"{self._t('command_status')}: {self._display_action_message('done')} · Home + Offset Cycle complete"
        )
        self._home_offset_flow = None
        self._render_home_config()
        self._set_controls_enabled(self._armed)
        self._update_safety_buttons()

    def _begin_home_auto_hold(self, flow: dict[str, object]) -> bool:
        selected_mask = 0x0007
        if (
            not self._teach_hold_required
            and self._enable_state_received
            and self._enable_known_mask & selected_mask == selected_mask
            and self._enabled_axis_mask & selected_mask == selected_mask
        ):
            return False
        # HOLD has its own correlated service command; Home remains pending.
        if not self._snapshot_controls_fresh() or not all(
            self._axis_manual_data_fresh(axis) for axis in range(3)
        ):
            self._cancel_home_offset_flow("Auto HOLD requires fresh feedback for all axes")
            return True
        self._teach_drive_request_sequence += 1
        token = f"home-auto-hold:{self._teach_drive_request_sequence}"
        flow.update({
            "resume_stage": flow["stage"], "stage": "waiting_hold",
            "hold_token": token, "hold_ack": False,
            "hold_generation": self._enable_state_generation,
            "hold_deadline": time.monotonic() + HOME_OFFSET_TEACH_HOLD_TIMEOUT_S,
        })
        if not self._request_action("teach_drive_state", True, 0x0007, token=token):
            self._cancel_home_offset_flow("Auto HOLD could not be queued", clear_pending=True)
            return True
        self._log_home_offset_event("auto_hold_request", flow)
        self._home_hold_timer.start()
        return True

    def _check_home_auto_hold_safety(self) -> None:
        flow = self._home_offset_flow
        if flow is None:
            return
        if flow.get("stage") in {"waiting_home_ack", "waiting_home_done"}:
            self._check_codesys_home_offset_done(flow)
            return
        if flow.get("stage") != "waiting_hold":
            return
        if flow.get("post_home_hold"):
            self._check_codesys_post_home_hold(flow)
            return
        reason = None
        if (
            not self._connected or not self._armed or self._closing
            or self._worker is not flow["worker"]
            or getattr(self._worker, "_client_session", None) != flow["session"]
        ):
            reason = "Auto HOLD connection/session changed or controls disabled"
        elif not self._home_offset_inputs_match(flow):
            reason = "input_changed"
        elif time.monotonic() >= float(flow["hold_deadline"]):
            reason = "Auto HOLD timed out; Home was not started"
        elif self._drive_command_status.strip().lower() in {
            "fault", "rejected", "timeout", "timeout_stopping", "uncertain", "disconnected",
        }:
            reason = "Auto HOLD service entered " + self._drive_command_status
        elif not self._snapshot_controls_fresh() or not all(
            self._axis_manual_data_fresh(axis) for axis in range(3)
        ):
            reason = "Auto HOLD feedback became stale or unavailable"
        if reason:
            self._cancel_home_offset_flow(reason, clear_pending=True)
            return
        if not (
            flow["hold_ack"] and not self._busy
            and self._drive_command_status.strip().lower() == "done"
            and self._enable_state_generation > int(flow["hold_generation"])
            and self._enable_state_received
            and self._enabled_axis_mask & 0x0007 == 0x0007
            and self._enable_known_mask & 0x0007 == 0x0007
            and not self._teach_hold_required
        ):
            return
        self._action_waiting = False
        self._active_action_token = None
        self._home_hold_timer.stop()
        flow["stage"] = flow["resume_stage"]
        self._log_home_offset_event("auto_hold_done", flow)
        if flow.get("is_all"):
            self._advance_home_offset_all_flow(flow)
        elif flow["stage"] == "confirming":
            self._confirm_and_dispatch_home_offset(flow)
        elif self._request_action(
            "submit", "read_home_config", int(flow["axis"]), 0,
            int(flow["speed"]), int(flow["acceleration"]), token=str(flow["config_token"]),
        ):
            self._home_config_pending_axis = int(flow["axis"])
            self._render_home_config()
            self._log_home_offset_event("config_request", flow)
        else:
            self._cancel_home_offset_flow("Home Config could not be queued", clear_pending=True)

    def _home_offset_all_inputs_match(self, flow: dict[str, object]) -> bool:
        current_targets = tuple(
            int(self._home_target_by_axis.get(axis, UNKNOWN_WORD)) for axis in range(3)
        )
        selected_axis = int(self.axis_combo.currentData() or 0)
        current_targets = list(current_targets)
        current_targets[selected_axis] = int(self.home_target_spin.value())
        return bool(
            tuple(current_targets) == flow.get("targets")
            and tuple(
                int(self._home_offset_speed_by_axis[axis])
                for axis in range(3)
            ) == flow.get("speed_inputs")
            and int(self.acceleration_spin.value()) == flow["acceleration"]
        )

    def _home_offset_all_safety_reason(
        self, flow: dict[str, object], *, require_axis_feedback: bool = True,
    ) -> str | None:
        worker = flow["worker"]
        if worker is None or worker is not self._worker:
            return "Direct service worker changed during Home + Offset ALL"
        if self._closing or not self._connected or not self.is_connected:
            return "Direct PSoC connection was lost during Home + Offset ALL"
        if not self._armed:
            return "Direct PSoC controls were disabled during Home + Offset ALL"
        current_session = getattr(worker, "_client_session", None)
        if flow["session"] is None or current_session != flow["session"]:
            return (
                "Direct PSoC connection session changed during Home + Offset ALL "
                f"(expected={flow['session']}, current={current_session})"
            )
        if not self._home_offset_all_inputs_match(flow):
            return "Home + Offset ALL targets or acceleration changed"
        snapshot = self._last_snapshot
        words = self._snapshot_words(snapshot) if snapshot is not None else None
        now = time.monotonic()
        if words is not None:
            if (
                self._input_word_fresh(snapshot, 98, now)
                and words[98] != UNKNOWN_WORD and words[98] != 0
            ):
                return f"PSoC motion fault is active (IR98=0x{words[98]:04X})"
            if (
                self._input_word_fresh(snapshot, 97, now)
                and words[97] == MOTION_FAULT
            ):
                return "PSoC motion state reports Fault (IR97)"
            if self._input_word_fresh(snapshot, 99, now):
                online_mask = words[99]
                if online_mask != UNKNOWN_WORD:
                    for axis in range(3):
                        if not online_mask & (1 << axis):
                            return (
                                f"J{axis + 1} drive reports offline in fresh "
                                "telemetry (IR99)"
                            )
        if require_axis_feedback:
            for axis in range(3):
                if not self._axis_manual_data_fresh(axis):
                    return f"J{axis + 1} status or encoder feedback is stale or unavailable"
        return None

    def _home_config_cache_entry(self, axis: int, session: object):
        if not 0 <= axis < 3:
            return None
        cache = self._home_config_cache_state
        if not isinstance(cache, tuple) or len(cache) != 3:
            return None
        state = cache[axis]
        if (
            not isinstance(state, tuple)
            or len(state) != 4
            or state[0] is None
            or state[1] != axis
            or state[3] != session
        ):
            return None
        return state

    def _home_offset_all_cache_reason(
        self, flow: dict[str, object], axis: int, state,
    ) -> str | None:
        masks = state[0]
        bit = 1 << axis
        if not masks[1] & bit:
            return f"Home Config marks J{axis + 1} invalid"
        if masks[3] & bit:
            return f"Home Config uses noLimit mode for J{axis + 1}"
        return None

    def _request_home_config_for_all(
        self, flow: dict[str, object], axis: int,
    ) -> None:
        self._home_offset_request_sequence += 1
        token = f"home-config-all:{self._home_offset_request_sequence}:{axis}"
        flow["config_token"] = token
        flow["config_sequence"] = None
        flow["current_config_axis"] = axis
        flow["config_done_logged"] = False
        flow["idle_deferred_logged"] = False
        flow["stage"] = "reading_config"
        if self._request_action(
            "submit", "read_home_config", axis, 0,
            int(flow["speed"]), int(flow["acceleration"]), token=token,
        ):
            self._home_config_pending_axis = axis
            self._render_home_config()
            self._log_home_offset_event("config_request", flow, axis=axis)
            return
        self._cancel_home_offset_flow(
            f"Home Config request for J{axis + 1} was rejected by the action queue",
            clear_pending=True,
        )

    def _advance_home_offset_all_flow(self, flow: dict[str, object]) -> None:
        if self._home_offset_flow is not flow or not flow.get("is_all"):
            return
        if flow.get("stage") == "waiting_hold":
            self._check_home_auto_hold_safety()
            return
        stage = str(flow.get("stage"))
        if stage not in {
            "preparing_configs", "reading_config", "waiting_config_done",
            "waiting_config_cache", "checking_feedback", "waiting_fresh_feedback",
        }:
            return
        safety_reason = self._home_offset_all_safety_reason(
            flow, require_axis_feedback=stage in {"checking_feedback", "waiting_fresh_feedback"},
        )
        if safety_reason is not None and "status or encoder feedback is stale" not in safety_reason:
            self._cancel_home_offset_flow(safety_reason, clear_pending=True)
            return

        if stage == "preparing_configs":
            config_states = flow["config_states"]
            for axis in range(3):
                existing = config_states.get(axis)
                cached = self._home_config_cache_entry(axis, flow["session"])
                if existing is not None and cached != existing:
                    config_states.pop(axis, None)
                    existing = None
                state = existing or cached
                if state is None:
                    self._request_home_config_for_all(flow, axis)
                    return
                reason = self._home_offset_all_cache_reason(flow, axis, state)
                if reason is not None:
                    self._cancel_home_offset_flow(reason, clear_pending=True)
                    return
                config_states[axis] = state
            flow["stage"] = "checking_feedback"
            stage = "checking_feedback"

        if stage in {"reading_config", "waiting_config_done", "waiting_config_cache"}:
            if stage == "reading_config":
                return
            axis = int(flow["current_config_axis"])
            state = self._home_config_state
            sequence = flow.get("config_sequence")
            if sequence is None or state is None or state[2] != sequence:
                return
            if state[1] != axis or state[3] != flow.get("session"):
                self._cancel_home_offset_flow(
                    "Home Config identity mismatch: "
                    f"received_axis={state[1] + 1 if type(state[1]) is int and 0 <= state[1] < 3 else 'unknown'}, "
                    f"received_session={state[3]}", clear_pending=True,
                )
                return
            if state[0] is None:
                self._cancel_home_offset_flow(
                    f"matching Home Config sequence has no valid data for J{axis + 1}",
                    clear_pending=True,
                )
                return
            reason = self._home_offset_all_cache_reason(flow, axis, state)
            if reason is not None:
                self._cancel_home_offset_flow(reason, clear_pending=True)
                return
            if not flow.get("config_done_logged"):
                self._log_home_offset_event("config_done", flow, axis=axis)
                flow["config_done_logged"] = True
            if self._action_waiting or self._busy:
                if not flow.get("idle_deferred_logged"):
                    self._log_home_offset_event(
                        "deferred_until_idle", flow, axis=axis,
                        reason=("action result is still pending" if self._action_waiting else
                                "Direct service still reports busy"),
                    )
                    flow["idle_deferred_logged"] = True
                return
            cached = self._home_config_cache_entry(axis, flow["session"])
            if cached != (state[0], state[1], state[2], state[3]):
                if stage != "waiting_config_cache":
                    flow["stage"] = "waiting_config_cache"
                    flow["config_cache_deadline_s"] = (
                        time.monotonic() + HOME_OFFSET_FRESH_FEEDBACK_TIMEOUT_S
                    )
                    self._log_home_offset_event(
                        "waiting_config_cache", flow, axis=axis,
                        reason="waiting for worker-published fresh per-axis Home Config cache",
                    )
                    return
                if time.monotonic() < float(flow["config_cache_deadline_s"]):
                    return
                self._cancel_home_offset_flow(
                    f"fresh Home Config cache for J{axis + 1} was unavailable "
                    "after matching DONE and idle", clear_pending=True,
                )
                return
            flow["config_states"][axis] = cached
            self._home_config_pending_axis = None
            self._render_home_config()
            flow["stage"] = "preparing_configs"
            self._advance_home_offset_all_flow(flow)
            return

        if stage in {"checking_feedback", "waiting_fresh_feedback"}:
            for axis in range(3):
                cached = self._home_config_cache_entry(axis, flow["session"])
                if cached != flow["config_states"].get(axis):
                    flow["config_states"].pop(axis, None)
                    flow["stage"] = "preparing_configs"
                    self._advance_home_offset_all_flow(flow)
                    return
            safety_reason = self._home_offset_all_safety_reason(flow)
            if safety_reason is not None:
                if "status or encoder feedback is stale" not in safety_reason:
                    self._cancel_home_offset_flow(safety_reason, clear_pending=True)
                    return
                deadline = flow.get("fresh_feedback_deadline_s")
                now = time.monotonic()
                if deadline is None:
                    flow["fresh_feedback_deadline_s"] = (
                        now + HOME_OFFSET_FRESH_FEEDBACK_TIMEOUT_S
                    )
                    flow["stage"] = "waiting_fresh_feedback"
                    self._log_home_offset_event(
                        "waiting_fresh_feedback", flow, reason=(
                            f"{safety_reason}; waiting up to "
                            f"{HOME_OFFSET_FRESH_FEEDBACK_TIMEOUT_S:.1f}s "
                            "after all matching Home Config DONE events and idle"
                        ),
                    )
                    return
                if now < float(deadline):
                    return
                self._cancel_home_offset_flow(
                    f"{safety_reason}; still unavailable "
                    f"{HOME_OFFSET_FRESH_FEEDBACK_TIMEOUT_S:.1f}s after all matching "
                    "Home Config DONE events and idle", clear_pending=True,
                )
                return
            flow.pop("fresh_feedback_deadline_s", None)
            flow["stage"] = "confirming"
            self._confirm_and_dispatch_home_offset_all(flow)

    def _home_offset_all_context_current(self, flow: dict[str, object]) -> bool:
        if self._home_offset_all_safety_reason(flow) is not None:
            return False
        if self._action_waiting or self._busy:
            return False
        return all(
            self._home_config_cache_entry(axis, flow["session"])
            == flow["config_states"].get(axis)
            for axis in range(3)
        )

    def _confirm_and_dispatch_home_offset_all(self, flow: dict[str, object]) -> None:
        if (
            self._home_offset_flow is not flow
            or flow.get("stage") != "confirming"
        ):
            return
        if not self._home_offset_all_context_current(flow):
            self._cancel_home_offset_flow(
                "safety precondition or fresh Home Config cache changed before confirmation",
                clear_pending=True,
            )
            return
        targets = tuple(int(value) for value in flow["targets"])
        self._log_home_offset_event("confirmation_prompt", flow)
        if not self._confirm(
            "home_confirm_all_title", "home_confirm_all",
            target1=targets[0], target2=targets[1], target3=targets[2],
            speed=int(flow["speed"]), acceleration=int(flow["acceleration"]),
        ):
            self._cancel_home_offset_flow("confirmation_declined")
            return
        if (
            self._home_offset_flow is not flow
            or not self._home_offset_all_context_current(flow)
        ):
            self._cancel_home_offset_flow(
                "safety precondition or fresh Home Config cache changed after confirmation",
                clear_pending=True,
            )
            return
        self._home_offset_request_sequence += 1
        home_token = f"home-offset-all:{self._home_offset_request_sequence}"
        flow["stage"] = "dispatching"
        flow["home_token"] = home_token
        if self._backend_mode == "codesys":
            self._prepare_codesys_home_offset_wait(flow)
        self._log_home_offset_event("dispatch", flow)
        accepted = self._request_action(
            "home_offset_all", targets, int(flow["speed"]),
            int(flow["acceleration"]), 60_000, token=home_token,
        )
        if self._backend_mode != "codesys" or not accepted:
            self._home_offset_flow = None
        else:
            self._home_hold_timer.start()
        self._render_home_config()
        if not accepted:
            self._log_home_offset_event(
                "dispatch_rejected", flow, reason="action queue rejected or unavailable"
            )
            self.command_status_label.setText(
                f"{self._t('command_status')}: {self._t('home_offset_blocked')}"
            )

    def _new_home_offset_flow(
        self, axis: int, target: int, speed: int, acceleration: int,
        *, config_token: str | None = None, config_sequence: int | None = None,
        config_session: int | None = None, stage: str,
    ) -> dict[str, object]:
        worker = self._worker
        return {
            "worker": worker,
            "session": getattr(worker, "_client_session", None),
            "axis": axis,
            "target": target,
            "speed": speed,
            "acceleration": acceleration,
            "config_token": config_token,
            "config_sequence": config_sequence,
            "config_session": config_session,
            "stage": stage,
            "config_done_logged": False,
            "idle_deferred_logged": False,
        }

    def _home_offset_inputs_match(self, flow: dict[str, object]) -> bool:
        if flow.get("is_all"):
            return self._home_offset_all_inputs_match(flow)
        return bool(
            int(self.axis_combo.currentData() or 0) == flow["axis"]
            and int(self.home_target_spin.value()) == flow["target"]
            and int(self.home_speed_spin.value()) == flow["speed"]
            and int(self.acceleration_spin.value()) == flow["acceleration"]
        )

    def _log_home_offset_event(
        self,
        stage: str,
        flow: dict[str, object] | None = None,
        *,
        axis: int | None = None,
        session: object | None = None,
        sequence: object | None = None,
        reason: str | None = None,
    ) -> None:
        if flow is not None:
            axis = int(flow.get("selected_axis", flow["axis"]))
            session = flow.get("session")
            sequence = flow.get("config_sequence")
            target = flow.get("targets") if flow.get("is_all") else flow.get("target")
        else:
            target = None
        axis_text = (
            "J1,J2,J3" if flow is not None and flow.get("is_all") else
            str(axis + 1) if type(axis) is int and 0 <= axis < 3 else "unknown"
        )
        parts = [
            f"Home + Offset stage={stage}",
            f"axis={axis_text}",
            f"session={session if session is not None else 'unknown'}",
            f"config_sequence={sequence if sequence is not None else 'pending'}",
        ]
        if target is not None:
            if flow is not None and flow.get("is_all"):
                parts.append(
                    "targets=" + ",".join(
                        f"J{index + 1}:{value}" for index, value in enumerate(target)
                    ) + " counts"
                )
                parts.append(f"shared_rpm={flow.get('speed')}")
                config_axis = flow.get("current_config_axis")
                if type(config_axis) is int and 0 <= config_axis < 3:
                    parts.append(f"config_axis=J{config_axis + 1}")
            else:
                parts.append(f"target={target} counts")
        if reason:
            parts.append(f"reason={reason}")
        self.status_changed.emit("; ".join(parts))

    def _home_offset_context_current(
        self, flow: dict[str, object], *, require_config: bool,
    ) -> bool:
        if flow.get("is_all"):
            return self._home_offset_all_context_current(flow)
        if not self._home_offset_safety_current(flow):
            return False
        if self._action_waiting or self._busy:
            return False
        if not require_config:
            return True
        state = self._home_config_state_for_axis(int(flow["axis"]))
        return bool(
            state is not None
            and state[2] == flow["config_sequence"]
            and state[3] == flow["config_session"]
            and self._has_fresh_home_config(int(flow["axis"]))
        )

    def _home_offset_safety_current(self, flow: dict[str, object]) -> bool:
        return self._home_offset_safety_reason(flow) is None

    def _home_offset_safety_reason(
        self, flow: dict[str, object], *, require_axis_feedback: bool = True,
    ) -> str | None:
        if flow.get("is_all"):
            config_read_active = flow.get("stage") in {
                "preparing_configs", "reading_config", "waiting_config_done",
                "waiting_config_cache",
            }
            return self._home_offset_all_safety_reason(
                flow,
                require_axis_feedback=require_axis_feedback and not config_read_active,
            )
        worker = flow["worker"]
        if worker is None or worker is not self._worker:
            return "Direct service worker changed during Home + Offset"
        if self._closing or not self._connected or not self.is_connected:
            return "Direct PSoC connection was lost during Home + Offset"
        if not self._armed:
            return "Direct PSoC controls were disabled during Home + Offset"
        current_session = getattr(worker, "_client_session", None)
        if flow["session"] is None or current_session != flow["session"]:
            return (
                "Direct PSoC connection session changed during Home + Offset "
                f"(expected={flow['session']}, current={current_session})"
            )
        if not self._home_offset_inputs_match(flow):
            return "Home + Offset axis, target, speed, or acceleration changed"
        axis = int(flow["axis"])
        snapshot = self._last_snapshot
        words = self._snapshot_words(snapshot) if snapshot is not None else None
        now = time.monotonic()
        if words is not None:
            if (
                self._input_word_fresh(snapshot, 98, now)
                and words[98] != UNKNOWN_WORD and words[98] != 0
            ):
                return f"PSoC motion fault is active (IR98=0x{words[98]:04X})"
            if (
                self._input_word_fresh(snapshot, 97, now)
                and words[97] == MOTION_FAULT
            ):
                return "PSoC motion state reports Fault (IR97)"
            if (
                self._input_word_fresh(snapshot, 99, now)
                and words[99] != UNKNOWN_WORD
                and not words[99] & (1 << axis)
            ):
                return f"J{axis + 1} drive reports offline in fresh telemetry (IR99)"
        if (
            require_axis_feedback
            and not self._axis_manual_data_fresh(axis)
        ):
            return (
                f"J{axis + 1} status or encoder feedback is stale or unavailable"
            )
        return None

    def _confirm_and_dispatch_home_offset(self, flow: dict[str, object]) -> None:
        if flow.get("is_all"):
            self._confirm_and_dispatch_home_offset_all(flow)
            return
        if (
            self._home_offset_flow is not flow
            or flow.get("stage") != "confirming"
        ):
            return
        if not self._home_offset_context_current(flow, require_config=True):
            self._cancel_home_offset_flow("safety_precondition_lost_before_confirmation")
            return
        self._log_home_offset_event("confirmation_prompt", flow)
        if not self._confirm(
            "home_confirm_title", "home_confirm",
            axis=int(flow["axis"]) + 1,
            target=int(flow["target"]),
            speed=int(flow["speed"]),
            acceleration=int(flow["acceleration"]),
        ):
            self._cancel_home_offset_flow("confirmation_declined")
            return
        if (
            self._home_offset_flow is not flow
            or not self._home_offset_context_current(flow, require_config=True)
        ):
            self._cancel_home_offset_flow("safety_precondition_lost_after_confirmation")
            return
        self._home_config_pending_axis = None
        self._home_offset_request_sequence += 1
        home_token = f"home-offset:{self._home_offset_request_sequence}"
        flow["stage"] = "dispatching"
        flow["home_token"] = home_token
        if self._backend_mode == "codesys":
            self._prepare_codesys_home_offset_wait(flow)
        self._log_home_offset_event("dispatch", flow)
        accepted = self._request_action(
            "submit", "home_offset", int(flow["axis"]), int(flow["target"]),
            int(flow["speed"]), int(flow["acceleration"]), 60_000,
            token=home_token,
        )
        if self._backend_mode != "codesys" or not accepted:
            self._home_offset_flow = None
        else:
            self._home_hold_timer.start()
        self._render_home_config()
        if not accepted:
            self._log_home_offset_event(
                "dispatch_rejected", flow, reason="action queue rejected or unavailable"
            )
            self.command_status_label.setText(
                f"{self._t('command_status')}: {self._t('home_offset_blocked')}"
            )

    def _cancel_home_offset_flow(
        self, reason: str | None = None, *, clear_pending: bool = False,
    ) -> None:
        flow = self._home_offset_flow
        if flow is None:
            return
        self._home_offset_flow = None
        self._home_hold_timer.stop()
        if flow.get("stage") == "waiting_hold" and self._active_action_token == flow.get("hold_token"):
            self._action_waiting = False
            self._active_action_token = None
        pending_in_flow = (
            self._home_config_pending_axis in flow.get("axes", ())
            if flow.get("is_all") else
            self._home_config_pending_axis == flow["axis"]
        )
        if clear_pending and pending_in_flow:
            self._home_config_pending_axis = None
            self._render_home_config()
        self._log_home_offset_event("cancel", flow, reason=reason or "unspecified")
        if reason is not None:
            if reason == "Home Config read refused: insufficient guarded FC04 response window":
                key = "home_config_budget_refused"
            else:
                key = (
                    "home_offset_cancelled_input"
                    if reason == "input_changed" else "home_offset_cancelled_safety"
                )
            message = (
                f"Home + Offset Cycle canceled: {reason}"
                if flow.get("cycle_token") is not None else
                f"Home + Offset ALL canceled: {reason}"
                if flow.get("is_all") and reason not in {
                    "input_changed", "confirmation_declined",
                    "Home Config read refused: insufficient guarded FC04 response window",
                }
                else self._t(key)
            )
            self.command_status_label.setText(f"{self._t('command_status')}: {message}")
        self._set_controls_enabled(self._armed)

    def _prepare_codesys_home_offset_wait(self, flow: dict[str, object]) -> None:
        """Retain a CODESYS Home flow until its exact terminal and post-HOLD."""
        flow.update({
            "stage": "waiting_home_ack",
            "home_ack": False,
            "home_identity_before": self._drive_motion_identity,
            "home_drive_generation": self._drive_state_generation,
            "home_service_session": (id(flow["worker"]), flow["session"]),
            "home_deadline_s": (
                time.monotonic() + HOME_OFFSET_CORRELATED_DONE_TIMEOUT_S
            ),
        })

    @staticmethod
    def _new_correlated_motion_identity(
        identity, *, command: int, mask: int, previous,
    ) -> bool:
        if identity is None:
            return False
        sequence = getattr(identity, "sequence", None)
        command_code = getattr(identity, "command_code", None)
        axis_mask = getattr(identity, "axis_mask", None)
        generation = getattr(identity, "session_generation", None)
        if (
            type(sequence) is not int or sequence <= 0
            or command_code != command or axis_mask != mask
            or type(generation) is not int
        ):
            return False
        if previous is None:
            return True
        previous_sequence = getattr(previous, "sequence", None)
        previous_generation = getattr(previous, "session_generation", None)
        if type(previous_sequence) is int and sequence == previous_sequence:
            return False
        if type(previous_generation) is int and generation != previous_generation:
            return False
        return True

    def _codesys_home_expected_mask(self, flow: dict[str, object]) -> int:
        return 0x0007 if flow.get("is_all") else 1 << int(flow["axis"])

    def _check_codesys_home_offset_done(self, flow: dict[str, object]) -> None:
        if (
            self._backend_mode != "codesys"
            or self._home_offset_flow is not flow
            or flow.get("stage") not in {"waiting_home_ack", "waiting_home_done"}
        ):
            return
        if (
            self._closing or not self._connected or not self.is_connected
            or flow.get("worker") is not self._worker
            or getattr(self._worker, "_client_session", None) != flow.get("session")
        ):
            self._cancel_home_offset_flow(
                "CODESYS connection/session changed during Home + Offset",
                clear_pending=True,
            )
            return
        if self._drive_service_session != flow.get("home_service_session"):
            # No state callback for the command's transport session has arrived yet.
            if self._drive_service_session is None:
                return
            self._cancel_home_offset_flow(
                "CODESYS service session changed during Home + Offset",
                clear_pending=True,
            )
            return
        reason = self._home_offset_safety_reason(flow)
        if reason is not None:
            if "status or encoder feedback is stale" in reason:
                identity = self._codesys_home_offset_done_identity(flow)
                if identity is None:
                    self._stop_codesys_home_offset_for_stale_feedback(flow, reason)
                    return
            self._cancel_home_offset_flow(reason, clear_pending=True)
            return
        if time.monotonic() >= float(flow["home_deadline_s"]):
            self._cancel_home_offset_flow(
                "Timed out waiting for correlated Home + Offset DONE; no post-HOLD was sent",
                clear_pending=True,
            )
            return
        status = self._drive_command_status.strip().lower()
        if status in {"fault", "rejected", "timeout", "timeout_stopping", "uncertain", "disconnected"}:
            self._cancel_home_offset_flow(
                f"CODESYS Home + Offset entered {status}", clear_pending=True,
            )
            return
        identity = self._codesys_home_offset_done_identity(flow)
        if identity is None:
            # Drive-state changes can arrive after dispatch while an older
            # idle frame is still being delivered. Keep waiting, bounded by the
            # original command deadline, for the source-captured exact ticket.
            return

        self._begin_codesys_post_home_hold(flow, identity)

    def _codesys_home_offset_done_identity(self, flow: dict[str, object]):
        """Return only the exact Home ticket's terminal drive identity."""
        if (
            not flow.get("home_ack")
            or self._drive_state_generation <= int(flow["home_drive_generation"])
            or self._busy
            or self._action_waiting
            or self._drive_command_status.strip().lower() != "done"
        ):
            return None
        identity = self._drive_motion_identity
        if not self._new_correlated_motion_identity(
            identity,
            command=CMD_HOME_OFFSET,
            mask=self._codesys_home_expected_mask(flow),
            previous=flow.get("home_identity_before"),
        ):
            return None
        return identity

    def _stop_codesys_home_offset_for_stale_feedback(
        self, flow: dict[str, object], reason: str,
    ) -> None:
        self._log_home_offset_event(
            "stale_feedback_stop_requested", flow, reason=reason,
        )
        # The shared STOP path uses the worker's priority queue and clears the
        # Home flow before any late mailbox ACK can be handled.
        self._send_stop()
        if self._home_offset_flow is flow:
            self._cancel_home_offset_flow(reason, clear_pending=True)

        stop_queued = (
            self._action_waiting and self._active_action_token == "stop"
        )
        if not stop_queued:
            # Keep the panel closed while the Home outcome is uncertain, even
            # when the priority STOP could not be queued.
            self._action_waiting = True
            self._active_action_token = "stop"
            self._set_controls_enabled(False)
            self._update_safety_buttons()
            self._log_home_offset_event(
                "stale_feedback_stop_queue_failed", flow, reason=reason,
            )
        message = "Home interrupted; STOP requested, outcome pending"
        if not stop_queued:
            message += "; STOP could not be queued"
        self.command_status_label.setText(
            f"{self._t('command_status')}: {message}"
        )

    def _begin_codesys_post_home_hold(
        self, flow: dict[str, object], home_identity,
    ) -> None:
        mask = self._codesys_home_expected_mask(flow)
        reason = self._home_offset_safety_reason(flow)
        if reason is not None or self._action_waiting or self._busy:
            self._cancel_home_offset_flow(
                reason or "CODESYS service was not idle after Home + Offset DONE",
                clear_pending=True,
            )
            return
        self._teach_drive_request_sequence += 1
        token = f"home-post-hold:{self._teach_drive_request_sequence}"
        flow.update({
            "stage": "waiting_hold",
            "resume_stage": "post_home_hold_done",
            "post_home_hold": True,
            "hold_token": token,
            "hold_ack": False,
            "hold_mask": mask,
            "hold_generation": self._enable_state_generation,
            "hold_identity_before": home_identity,
            "hold_drive_generation": self._drive_state_generation,
            "hold_required_before": self._teach_hold_required,
            "hold_deadline": time.monotonic() + HOME_OFFSET_TEACH_HOLD_TIMEOUT_S,
        })
        if not self._request_action("teach_drive_state", True, mask, token=token):
            self._cancel_home_offset_flow(
                "Post-home Teach HOLD could not be queued", clear_pending=True,
            )
            return
        self._log_home_offset_event("post_home_hold_request", flow)

    def _check_codesys_post_home_hold(self, flow: dict[str, object]) -> None:
        if self._home_offset_flow is not flow or flow.get("stage") != "waiting_hold":
            return
        reason = self._home_offset_safety_reason(flow)
        if reason is not None:
            self._cancel_home_offset_flow(reason, clear_pending=True)
            return
        if time.monotonic() >= float(flow["hold_deadline"]):
            self._cancel_home_offset_flow(
                "Post-home Teach HOLD timed out; no retry was sent", clear_pending=True,
            )
            return
        status = self._drive_command_status.strip().lower()
        if status in {"fault", "rejected", "timeout", "timeout_stopping", "uncertain", "disconnected"}:
            self._cancel_home_offset_flow(
                f"Post-home Teach HOLD entered {status}", clear_pending=True,
            )
            return
        mask = int(flow["hold_mask"])
        if not (
            flow.get("hold_ack")
            and not self._busy
            and status == "done"
            and self._drive_service_session == flow.get("home_service_session")
            and self._drive_state_generation > int(flow["hold_drive_generation"])
            and self._enable_state_generation > int(flow["hold_generation"])
            and self._enable_state_received
            and self._enable_known_mask & mask == mask
            and self._enabled_axis_mask & mask == mask
            and self._new_correlated_motion_identity(
                self._drive_motion_identity,
                command=CMD_ENABLE,
                mask=mask,
                previous=flow.get("hold_identity_before"),
            )
        ):
            return
        if mask == 0x0007 and self._teach_hold_required:
            return
        if mask != 0x0007 and not flow.get("hold_required_before") and self._teach_hold_required:
            return

        self._action_waiting = False
        if self._active_action_token == flow.get("hold_token"):
            self._active_action_token = None
        self._home_hold_timer.stop()
        self._log_home_offset_event("post_home_hold_done", flow)
        self.command_status_label.setText(
            f"{self._t('command_status')}: {self._t('teach_drive_complete')}"
        )
        self._home_offset_flow = None
        self._render_home_config()
        self._set_controls_enabled(self._armed)
        self._update_safety_buttons()

    def _on_home_inputs_changed(self, *_args) -> None:
        axis = int(self.axis_combo.currentData() or 0)
        self._update_jog_step_range()
        previous_axis = self._home_inputs_axis
        if axis != previous_axis:
            self._home_target_by_axis[previous_axis] = self.home_target_spin.value()
            self._home_offset_speed_by_axis[previous_axis] = self.home_speed_spin.value()
            target_blocked = self.home_target_spin.blockSignals(True)
            speed_blocked = self.home_speed_spin.blockSignals(True)
            try:
                self.home_target_spin.setValue(self._home_target_by_axis[axis])
                self.home_speed_spin.setValue(self._home_offset_speed_by_axis[axis])
            finally:
                self.home_target_spin.blockSignals(target_blocked)
                self.home_speed_spin.blockSignals(speed_blocked)
            self._home_inputs_axis = axis
        else:
            self._home_target_by_axis[axis] = self.home_target_spin.value()
            self._home_offset_speed_by_axis[axis] = self.home_speed_spin.value()
        flow = self._home_offset_flow
        if flow is not None and not self._home_offset_inputs_match(flow):
            self._cancel_home_offset_flow("input_changed", clear_pending=True)
        self._render_home_config()
        self._set_controls_enabled(self._armed)

    def _home_config_state_for_axis(self, axis: int):
        state = self._home_config_state
        if state is None or state[0] is None or state[1] != axis:
            return None
        worker_session = getattr(self._worker, "_client_session", None)
        if state[3] is None or worker_session is None or state[3] != worker_session:
            return None
        return state

    def _axis_enable_command_confirmed(self, axis: int) -> bool:
        if not 0 <= axis < 3 or not self._enable_state_received:
            return False
        bit = 1 << axis
        return bool(self._enable_known_mask & bit and self._enabled_axis_mask & bit)

    def _has_fresh_home_config(self, axis: int) -> bool:
        state = self._home_config_state_for_axis(axis)
        if state is None or state[0] is None:
            return False
        _direction, valid, _end_limit, no_limit = state[0]
        bit = 1 << axis
        return bool(valid & bit) and not bool(no_limit & bit)

    def _axis_manual_data_fresh(self, axis: int) -> bool:
        snapshot = self._last_snapshot
        now = time.monotonic()
        if (
            not 0 <= axis < 3
            or snapshot is None
            or not self._connected
            or self._closing
            or not self._snapshot_controls_fresh()
            or self._snapshot_motion_block_reason(
                snapshot, now, require_fresh_ao=not self._armed
            ) is not None
        ):
            return False
        words = self._snapshot_words(snapshot)
        if words is None or not self._input_word_fresh(snapshot, 99, now):
            return False
        if words[99] == UNKNOWN_WORD or not (words[99] & (1 << axis)):
            return False
        status_age = self._current_source_age(snapshot, words[91 + axis], 91 + axis, now)
        position_age = self._current_source_age(snapshot, words[120], 120, now)
        return bool(
            self._input_word_fresh(snapshot, 106 + axis, now)
            and words[106 + axis] != UNKNOWN_WORD
            and self._input_word_fresh(snapshot, 91 + axis, now)
            and status_age is not None
            and status_age < STALE_AFTER_MS
            and self._input_words_fresh(snapshot, (100 + 2 * axis, 101 + 2 * axis), now)
            and self._input_word_fresh(snapshot, 120, now)
            and position_age is not None
            and position_age < STALE_AFTER_MS
        )

    def _arm_controls(self) -> None:
        if self.sequence_active:
            self._update_safety_buttons()
            return
        if self._armed or not self._connected or not self._snapshot_can_arm():
            self._update_safety_buttons()
            self.arm_status_label.setText(self._t("arm_blocked"))
            return
        if not self._confirm("arm_confirmation_title", "arm_confirmation"):
            return
        # The modal loop may have allowed telemetry to age while the operator
        # was reading the prompt, so validate the safety gates again on return.
        if not self._connected or not self._snapshot_can_arm():
            self._update_safety_buttons()
            self.arm_status_label.setText(self._t("arm_blocked"))
            return
        self._request_action("arm", token="arm-state")

    def _disarm_controls(self) -> None:
        if self.sfc_active:
            self.stop_sfc("operator_disarm")
            return
        if self._sequence_runner.active:
            self.stop_sequence()
            return
        self._cancel_home_offset_flow("disarm_requested", clear_pending=True)
        self._cancel_home_speed_flow("disarm requested")
        if self._connected and (self._armed or self._snapshot_keepalive_capable()):
            self._request_action("disarm", token="arm-state")

    def _reset_psoc_fault(self) -> None:
        if self.sequence_active:
            self._update_safety_buttons()
            return
        if not self._snapshot_can_reset_fault():
            self._update_safety_buttons()
            return
        if not self._confirm("reset_fault_confirmation_title", "reset_fault_confirmation"):
            return
        # Require a fresh qualifying snapshot after the dialog as well; the
        # previous fault evidence may have aged or cleared while it was open.
        if not self._snapshot_can_reset_fault():
            self._update_safety_buttons()
            return
        self._request_action("reset_fault")

    def _set_controls_enabled(self, enabled: bool) -> None:
        enabled = bool(
            enabled
            and self.is_connected
            and not self._busy
            and not self._action_waiting
            and self._snapshot_controls_fresh()
            and self._home_offset_flow is None
            and self._home_speed_flow is None
            and not self.sequence_active
        )
        for widget in (
            self.enable_button, self.disable_button,
            self.write_ao_button, self.axis_combo, self.step_spin,
            self.speed_spin, self.acceleration_spin, self.ao_channel_combo,
            self.ao_value_spin, self.home_target_spin,
            self.home_speed_spin,
        ):
            widget.setEnabled(enabled)
        for widget in (*self.ao_input_spins, *self.ao_apply_buttons):
            widget.setEnabled(enabled)
        axis = int(self.axis_combo.currentData() or 0)
        home_axis_ready = bool(enabled and self._axis_manual_data_fresh(axis))
        self.read_home_config_button.setEnabled(home_axis_ready)
        home_hold_ready = not self._teach_hold_required
        home_hold_reason = "" if home_hold_ready else self._t("home_hold_required")
        self.home_offset_button.setEnabled(home_axis_ready)
        self.home_offset_button.setToolTip(home_hold_reason)
        self.home_offset_all_button.setToolTip(home_hold_reason)
        self.home_offset_all_button.setEnabled(
            bool(enabled and all(self._axis_manual_data_fresh(axis) for axis in range(3)))
        )
        jog_enabled = bool(
            home_axis_ready and home_hold_ready and self._axis_enable_command_confirmed(axis)
        )
        self.jog_plus_button.setEnabled(jog_enabled)
        self.jog_minus_button.setEnabled(jog_enabled)
        relay_ready = self._do_relay_sync_ready()
        for channel, buttons in enumerate(zip(self.do_on_buttons, self.do_off_buttons)):
            for button in buttons:
                button.setEnabled(
                    enabled and relay_ready and channel not in self._damaged_do_channels
                )
        # Other panel state updates (for example the drive enable feedback)
        # pass through this method. Keep the STOP widget's pending/unresolved
        # gate centralized so one of those updates cannot re-enable it.
        self._update_stop_button()
        self._update_do_hardware_editing()
        self._update_home_speed_controls()

    def _request_action(self, kind: str, *args, token: str | None = None) -> bool:
        worker = self._worker
        if worker is None or not self.is_connected:
            return False
        if self.sfc_active:
            if kind == "stop":
                return self.stop_sfc("operator_stop")
            if kind == "disarm":
                return self.stop_sfc("operator_disarm")
            return False
        # The runner queues its own tokenized actions directly through the
        # worker. All panel-originated commands are rejected while it owns the
        # service, except STOP and disarm (which both preempt into its one-shot
        # STOP path).
        if self.sequence_active and kind not in {"stop", "disarm"}:
            return False
        if self._action_waiting and kind not in {"stop", "disarm"}:
            return False
        flow = self._home_offset_flow
        if flow is not None and kind not in {"stop", "disarm"}:
            flow_tokens = {
                value for value in (
                    flow.get("config_token"), flow.get("home_token"),
                    flow.get("hold_token"), flow.get("cycle_token"),
                )
                if value is not None
            }
            is_flow_action = token is not None and token in flow_tokens
            if not is_flow_action:
                return False
        speed_flow = self._home_speed_flow
        if speed_flow is not None and kind not in {"stop", "disarm"}:
            if token is None or token != speed_flow.get("token"):
                return False
        if kind == "arm" and (not self._connected or not self._snapshot_can_arm()):
            self._update_safety_buttons()
            return False
        if kind == "disarm" and (
            not self._connected
            or not (self._armed or self._snapshot_keepalive_capable())
        ):
            return False
        if kind == "reset_fault" and not self._snapshot_can_reset_fault():
            self._update_safety_buttons()
            return False
        resolved_token = token or kind
        self._action_waiting = True
        self._active_action_token = resolved_token
        self._set_controls_enabled(False)
        if kind == "reset_fault":
            self._fault_reset_pending = True
            self._fault_reset_requested_at = time.monotonic()
        if kind == "reset_fault":
            accepted = worker.queue_action("reset_fault", token=resolved_token)
        else:
            accepted = worker.queue_action(kind, *args, token=resolved_token)
        if not accepted:
            self._action_waiting = False
            self._active_action_token = None
            if kind == "reset_fault":
                self._fault_reset_pending = False
                self._fault_reset_requested_at = None
            self._set_controls_enabled(self._armed)
            self._update_safety_buttons()
            return False
        self._remember_axis_trend_action(resolved_token, kind, args)
        self._update_safety_buttons()
        self.command_status_label.setText(f"{self._t('command_status')}: {self._t('pending')}")
        return True

    def _submit(self, command: str) -> None:
        if not self._require_armed():
            return
        axis = int(self.axis_combo.currentData())
        if command in {"jog_plus", "jog_minus"}:
            max_step = self._jog_step_limit(axis, command)
            if self.step_spin.value() > max_step:
                self.command_status_label.setText(
                    f"{self._t('command_status')}: "
                    f"{self._t('jog_step_limit_error').format(max=max_step)}"
                )
                return
        self._request_action(
            "submit", command, axis,
            self.step_spin.value(), self.speed_spin.value(), self.acceleration_spin.value(),
        )

    def _set_home_config_status(self, text: str, tooltip: str) -> None:
        self.home_config_status_label.setText(text)
        self.home_config_status_label.setToolTip(tooltip)

    def _render_home_config(self, *_args) -> None:
        axis = int(self.axis_combo.currentData() or 0)
        if self._home_config_pending_axis is not None:
            pending_axis = self._home_config_pending_axis
            key = "home_config_waiting" if pending_axis == axis else "home_config_other_axis"
            tooltip_key = (
                "home_config_waiting_tooltip"
                if pending_axis == axis
                else "home_config_other_axis_tooltip"
            )
            self._set_home_config_status(
                self._t(key).format(axis=pending_axis + 1),
                self._t(tooltip_key).format(axis=pending_axis + 1),
            )
            return
        state = self._home_config_state
        if state is None or state[0] is None or state[3] is None:
            self._set_home_config_status(
                self._t("home_config_idle"),
                self._t("home_config_idle_tooltip"),
            )
            return
        worker_session = getattr(self._worker, "_client_session", None)
        if worker_session is None or state[3] != worker_session:
            self._set_home_config_status(
                self._t("home_config_idle"),
                self._t("home_config_idle_tooltip"),
            )
            return
        masks, config_axis, sequence, _session = state
        if config_axis != axis:
            self._set_home_config_status(
                self._t("home_config_other_axis").format(axis=config_axis + 1),
                self._t("home_config_other_axis_tooltip").format(axis=config_axis + 1),
            )
            return
        bit = 1 << axis
        direction_mask, valid_mask, end_limit_mask, no_limit_mask = masks
        if not valid_mask & bit:
            self._set_home_config_status(
                self._t("home_config_invalid").format(sequence=sequence, axis=axis + 1),
                self._t("home_config_invalid_tooltip").format(
                    sequence=sequence, axis=axis + 1
                ),
            )
            return
        direction = self._t("direction_ccw") if direction_mask & bit else self._t("direction_cw")
        end_limit = self._t("config_on") if end_limit_mask & bit else self._t("config_off")
        no_limit = self._t("config_on") if no_limit_mask & bit else self._t("config_off")
        self._set_home_config_status(
            self._t("home_config_done").format(axis=axis + 1),
            self._t("home_config_done_tooltip").format(
                sequence=sequence, axis=axis + 1, direction=direction,
                end_limit=end_limit, no_limit=no_limit,
            )
        )

    def _on_home_config_state(self, state) -> None:
        try:
            values = tuple(state)
            if len(values) == 3:
                masks, axis, sequence = values
                session = None
            elif len(values) == 4:
                masks, axis, sequence, session = values
            else:
                raise ValueError("invalid Home Config state")
            if masks is not None:
                masks = tuple(int(value) & 0xFFFF for value in masks)
                if len(masks) != 4 or not 0 <= int(axis) < 3:
                    masks = None
            session = None if session is None else int(session)
            self._home_config_state = (masks, int(axis), int(sequence), session)
        except (TypeError, ValueError):
            self._home_config_state = None
        if self._home_config_state and self._home_config_state[0] is not None:
            if self._home_config_pending_axis == self._home_config_state[1]:
                self._home_config_pending_axis = None
        self._render_home_config()

        flow = self._home_offset_flow
        if flow is not None and flow.get("is_all"):
            self._advance_home_offset_all_flow(flow)
        elif flow is not None and flow.get("stage") in (
            "waiting_config_done", "waiting_fresh_feedback",
        ):
            self._advance_home_offset_flow(flow)
        if getattr(self, "_home_speed_flow", None) is not None:
            self._check_home_speed_flow()

    def _on_home_config_cache_state(self, state) -> None:
        parsed = [None, None, None]
        try:
            entries = tuple(state)
            if len(entries) != 3:
                raise ValueError("invalid per-axis Home Config cache state")
            for axis, entry in enumerate(entries):
                if entry is None:
                    continue
                values = tuple(entry)
                if len(values) != 4 or values[0] is None:
                    continue
                masks = tuple(int(value) for value in values[0])
                config_axis = int(values[1])
                sequence = int(values[2])
                session = int(values[3])
                if (
                    len(masks) != 4
                    or any(not 0 <= value <= 0xFFFF for value in masks)
                    or config_axis != axis
                    or sequence < 0
                ):
                    continue
                parsed[axis] = (masks, config_axis, sequence, session)
        except (TypeError, ValueError, OverflowError):
            parsed = [None, None, None]
        self._home_config_cache_state = tuple(parsed)
        flow = self._home_offset_flow
        if flow is not None and flow.get("is_all"):
            self._advance_home_offset_all_flow(flow)
        if getattr(self, "_home_speed_flow", None) is not None:
            self._check_home_speed_flow()

    def _advance_home_offset_flow(self, flow: dict[str, object]) -> None:
        if flow.get("stage") == "waiting_hold":
            self._check_home_auto_hold_safety()
            return
        if flow.get("is_all"):
            self._advance_home_offset_all_flow(flow)
            return
        if (
            self._home_offset_flow is not flow
            or flow.get("stage") not in {
                "waiting_config_done", "waiting_fresh_feedback",
            }
        ):
            return
        state = self._home_config_state
        if state is None:
            return
        if state[2] != flow.get("config_sequence"):
            return
        if state[1] != flow["axis"] or state[3] != flow.get("session"):
            self._cancel_home_offset_flow(
                "Home Config identity mismatch: "
                f"received_axis={state[1] + 1 if type(state[1]) is int and 0 <= state[1] < 3 else 'unknown'}, "
                f"received_session={state[3]}",
                clear_pending=True,
            )
            return
        if state[0] is None:
            self._cancel_home_offset_flow(
                "matching Home Config sequence has no valid data",
                clear_pending=True,
            )
            return
        flow["config_session"] = state[3]
        bit = 1 << int(flow["axis"])
        if not state[0][1] & bit:
            self._log_home_offset_event(
                "blocked", flow, reason="Home Config marks the selected axis invalid"
            )
            self._cancel_home_offset_flow(
                "Home Config marks the selected axis invalid", clear_pending=True
            )
            self.command_status_label.setText(
                f"{self._t('command_status')}: "
                f"{self._t('home_config_invalid').format(sequence=state[2], axis=int(flow['axis']) + 1)}"
            )
            return
        if state[0][3] & bit:
            self._log_home_offset_event(
                "blocked", flow, reason="Home Config uses noLimit mode"
            )
            self._cancel_home_offset_flow(
                "Home Config uses noLimit mode", clear_pending=True
            )
            self.command_status_label.setText(
                f"{self._t('command_status')}: {self._t('home_config_no_limit')}"
            )
            return
        if not flow.get("config_done_logged"):
            self._log_home_offset_event("config_done", flow)
            flow["config_done_logged"] = True
        if self._action_waiting or self._busy:
            if not flow.get("idle_deferred_logged"):
                self._log_home_offset_event(
                    "deferred_until_idle", flow,
                    reason=(
                        "action result is still pending"
                        if self._action_waiting else
                        "Direct service still reports busy"
                    ),
                )
                flow["idle_deferred_logged"] = True
            return
        flow["idle_deferred_logged"] = False
        safety_reason = self._home_offset_safety_reason(flow)
        if safety_reason is not None:
            if "status or encoder feedback is stale" in safety_reason:
                deadline = flow.get("fresh_feedback_deadline_s")
                now = time.monotonic()
                if deadline is None:
                    flow["fresh_feedback_deadline_s"] = (
                        now + HOME_OFFSET_FRESH_FEEDBACK_TIMEOUT_S
                    )
                    flow["stage"] = "waiting_fresh_feedback"
                    self._log_home_offset_event(
                        "waiting_fresh_feedback", flow,
                        reason=(
                            f"{safety_reason}; waiting up to "
                            f"{HOME_OFFSET_FRESH_FEEDBACK_TIMEOUT_S:.1f}s "
                            "after matching Home Config DONE and idle"
                        ),
                    )
                    return
                if now < float(deadline):
                    return
                self._cancel_home_offset_flow(
                    f"{safety_reason}; still unavailable "
                    f"{HOME_OFFSET_FRESH_FEEDBACK_TIMEOUT_S:.1f}s after matching "
                    "Home Config DONE and idle",
                    clear_pending=True,
                )
                return
            self._cancel_home_offset_flow(safety_reason, clear_pending=True)
            return
        flow.pop("fresh_feedback_deadline_s", None)
        # QMessageBox opens a nested Qt event loop. Mark the one-shot stage
        # before entering it so duplicate DONE/idle/ACK callbacks cannot open
        # another confirmation dialog or reset this flow to waiting.
        flow["stage"] = "confirming"
        self._confirm_and_dispatch_home_offset(flow)

    def _on_drive_enable_state(self, enabled_mask: int, known_mask: int) -> None:
        self._enable_state_generation += 1
        self._enabled_axis_mask = int(enabled_mask) & 0x0007
        self._enable_known_mask = int(known_mask) & 0x0007
        self._enable_state_received = True
        if self._last_snapshot is not None:
            self._render_snapshot(self._last_snapshot)
        self._finish_teach_drive_request_if_confirmed()
        flow = self._home_offset_flow
        if (
            flow is not None and flow.get("stage") == "waiting_hold"
            and flow.get("post_home_hold")
        ):
            self._check_home_auto_hold_safety()
        self._set_controls_enabled(self._armed)
        self.teach_drive_state_changed.emit()

    def _on_teach_hold_required_changed(self, required: bool) -> None:
        self._teach_hold_required = bool(required)
        self._finish_teach_drive_request_if_confirmed()
        flow = self._home_offset_flow
        if (
            flow is not None and flow.get("stage") == "waiting_hold"
            and flow.get("post_home_hold")
        ):
            self._check_home_auto_hold_safety()
        self._set_controls_enabled(self._armed)
        self.teach_drive_state_changed.emit()

    def _finish_teach_drive_request_if_confirmed(self) -> None:
        pending = self._pending_teach_drive_state
        if pending is None or not pending[3] or self._busy:
            return
        token, enabled, mask, _acknowledged, generation_at_dispatch = pending
        if self._enable_state_generation <= generation_at_dispatch:
            return
        if not self._enable_state_received or (self._enable_known_mask & mask) != mask:
            return
        confirmed_enabled = (self._enabled_axis_mask & mask) == mask
        confirmed_disabled = (self._enabled_axis_mask & mask) == 0
        if (enabled and not confirmed_enabled) or (not enabled and not confirmed_disabled):
            return
        if enabled and mask == 0x0007 and self._teach_hold_required:
            return
        self._pending_teach_drive_state = None
        if self._active_action_token == token:
            self._active_action_token = None
            self._action_waiting = False
        self.command_status_label.setText(
            f"{self._t('command_status')}: {self._t('teach_drive_complete')}"
        )
        self._set_controls_enabled(self._armed)
        self._update_safety_buttons()
        self.teach_drive_state_changed.emit()

    def _write_do(self, value: int, channel: int | None = None) -> None:
        try:
            channel_index = 0 if channel is None else int(channel)
        except (TypeError, ValueError):
            return
        if not 0 <= channel_index < PHYSICAL_DO_CHANNEL_COUNT:
            return
        if not self._do_relay_sync_ready():
            reason = self.do_relay_status_label.text() or self._t("do_relay_stale")
            self.command_status_label.setText(f"{self._t('command_status')}: {reason}")
            return
        if channel_index in self._damaged_do_channels:
            reason = self._t("do_damaged_blocked").format(channel=channel_index + 1)
            self.command_status_label.setText(f"{self._t('command_status')}: {reason}")
            return
        if not self._require_armed():
            return
        self._do_request_sequence += 1
        token = f"do:{channel_index}:{self._do_request_sequence}"
        accepted = self._request_action("write_do", channel_index, int(value), token=token)
        if accepted:
            self._pending_do_tokens[channel_index] = token
            result = self.digital_table.item(channel_index, 7)
            if result is not None:
                self._set_do_result(channel_index, self._t("do_result_pending"))

    def _write_ao(self, *, channel: int | None = None, value: int | None = None) -> None:
        if not self._require_armed():
            return
        if not self._snapshot_controls_fresh():
            self.command_status_label.setText(
                f"{self._t('command_status')}: {self._t('arm_telemetry_unavailable')}"
            )
            return
        if channel is None and value is None:
            channel = int(self.ao_channel_combo.currentData())
            value = self.ao_value_spin.value()
        elif channel is None or value is None:
            return
        try:
            channel = int(channel)
            value = int(value)
        except (TypeError, ValueError, OverflowError):
            return
        if not 0 <= channel < len(self.ao_input_spins):
            return
        minimum, maximum = (0, 10000) if channel < 2 else (4000, 20000)
        if not minimum <= value <= maximum:
            return
        self._request_action("write_ao", channel, value)

    def _require_armed(self) -> bool:
        if self.is_connected and self._connected and self._armed:
            return True
        self.command_status_label.setText(self._t("action_denied"))
        return False

    def _send_stop(self) -> None:
        if self.sfc_active:
            self.stop_sfc("operator_stop")
            return
        if self._sequence_runner.active:
            self.stop_sequence()
            return
        if not self._connected or not self._snapshot_map_supported():
            return
        self._cancel_home_offset_flow("stop_requested", clear_pending=True)
        self._cancel_home_speed_flow("STOP requested")
        worker = self._worker
        if worker is not None and worker.queue_action("stop", token="stop"):
            self._remember_axis_trend_action("stop", "stop", ())
            self.command_status_label.setText(self._t("stop_sent"))
            # Keep other controls closed until the prioritized STOP returns.
            # A queued DO may have been discarded by the worker; an in-flight
            # callback must not overwrite this canceled result or a later write.
            self._action_waiting = True
            self._active_action_token = "stop"
            self._set_controls_enabled(False)
            self._update_safety_buttons()

    def _on_action_finished(self, token: str, ok: bool, message: str) -> None:
        if token == "payload-offset":
            self._payload_offset_pending = False
            self.payload_offset_message.setText(
                self._t("payload_offset_applied") if ok
                else self._t("payload_offset_failed").format(reason=message)
            )
            self._render_payload_offset(self._last_snapshot)
            return
        self._complete_axis_trend_action(token, ok)
        flow = self._home_offset_flow
        if (
            flow is not None
            and token == flow.get("home_token")
            and flow.get("stage") == "waiting_home_ack"
        ):
            if not ok:
                self._cancel_home_offset_flow(
                    f"CODESYS Home + Offset action failed: {message}",
                    clear_pending=True,
                )
            else:
                flow["home_ack"] = True
                flow["stage"] = "waiting_home_done"
                self._log_home_offset_event("home_command_accepted", flow)
        if (
            flow is not None
            and token == flow.get("cycle_token")
            and flow.get("stage") == "waiting_cycle_done"
        ):
            if not ok:
                self._cancel_home_offset_flow(
                    f"CODESYS Home + Offset Cycle failed: {message}",
                    clear_pending=True,
                )
            else:
                flow["cycle_action_finished"] = True
                flow["cycle_result_message"] = message
                self._log_home_offset_event("cycle_action_result", flow)
        if flow is not None and token == flow.get("hold_token") and flow.get("stage") == "waiting_hold":
            if not ok:
                self._cancel_home_offset_flow(f"Auto HOLD failed: {message}", clear_pending=True)
            else:
                flow["hold_ack"] = True
                self._log_home_offset_event("auto_hold_accepted", flow)
                self._check_home_auto_hold_safety()
            return
        if self._sequence_runner.owns_token(token):
            self._sequence_runner.on_action_finished(token, ok, message)
            self._set_controls_enabled(self._armed)
            self._update_safety_buttons()
            return
        pending_teach = self._pending_teach_drive_state
        if pending_teach is not None and token == pending_teach[0]:
            if not ok:
                self._pending_teach_drive_state = None
            else:
                _token, enabled, mask, _acknowledged, generation_at_dispatch = pending_teach
                self._pending_teach_drive_state = (
                    token, enabled, mask, True, generation_at_dispatch
                )
                self.command_status_label.setText(
                    f"{self._t('command_status')}: "
                    f"{self._t('teach_drive_hold_accepted' if enabled else 'teach_drive_release_accepted')}"
                )
                self._finish_teach_drive_request_if_confirmed()
                self.teach_drive_state_changed.emit()
                return
        flow = self._home_offset_flow
        evaluate_home_config = False
        if (
            flow is not None
            and token == flow.get("config_token")
            and flow.get("stage") == "reading_config"
        ):
            if not ok:
                self._cancel_home_offset_flow(
                    f"Home Config action failed: {message}", clear_pending=True
                )
            else:
                sequence = _home_config_ack_sequence(message)
                if sequence is None:
                    self._cancel_home_offset_flow(
                        "Home Config acknowledgement did not include a sequence",
                        clear_pending=True,
                    )
                else:
                    flow["config_sequence"] = sequence
                    flow["stage"] = "waiting_config_done"
                    evaluate_home_config = True
                    self._log_home_offset_event("config_command_accepted", flow)
        speed_flow = self._home_speed_flow
        evaluate_home_speed = False
        if (
            speed_flow is not None
            and token == speed_flow.get("token")
            and speed_flow.get("stage") in {"reading_config", "writing_speed"}
        ):
            if not ok:
                self._cancel_home_speed_flow(
                    f"{speed_flow['stage']} action failed: {message}"
                )
            else:
                sequence = _home_config_ack_sequence(message)
                if sequence in (None, 0):
                    self._cancel_home_speed_flow(
                        "command acknowledgement did not include a valid sequence"
                    )
                else:
                    speed_flow["sequence"] = sequence
                    speed_flow["stage"] = (
                        "waiting_config_done"
                        if speed_flow.get("command") == HOME_SPEED_READ_COMMAND
                        else "waiting_speed_done"
                    )
                    self._log_home_speed_event("mailbox_ack", speed_flow)
                    evaluate_home_speed = True
        is_current_action = token == self._active_action_token or self._active_action_token is None
        if token.startswith("do:"):
            try:
                _, channel_text, _sequence = token.split(":", 2)
                channel_index = int(channel_text)
            except ValueError:
                channel_index = -1
            if 0 <= channel_index < self.digital_table.rowCount() and self._pending_do_tokens.get(channel_index) == token:
                self._pending_do_tokens.pop(channel_index, None)
                result = self.digital_table.item(channel_index, 7)
                if result is not None:
                    if ok:
                        self._set_do_result(channel_index, self._t("do_result_acknowledged"))
                    elif message == "Canceled by STOP":
                        self._set_do_result(channel_index, self._t("do_result_cancelled"))
                    elif message == "Canceled by disconnect":
                        self._set_do_result(channel_index, self._t("do_result_disconnected"))
                    else:
                        self._set_do_result(channel_index, f"{self._t('do_result_error')}: {message}")
        if not is_current_action:
            return
        if token == "submit" and not ok and self._home_config_pending_axis is not None:
            self._home_config_pending_axis = None
            self._render_home_config()
        self._action_waiting = False
        self._active_action_token = None
        if token == "arm-state":
            if ok:
                self._armed = message.lower().startswith("armed")
                self.arm_status_label.setText(self._control_lease_status(self._armed))
            else:
                self._armed = False if message == "armed" else self._armed
                lease_status = self._control_lease_status(self._armed)
                self.arm_status_label.setText(
                    f"{lease_status}: {self._display_action_message(message)}"
                )
        display_message = message
        if token == "arm-state" and ok:
            display_message = self._display_action_message(message)
        elif token == "arm-state":
            display_message = self._display_action_message(message)
        self.command_status_label.setText(
            f"{self._t('command_status')}: {display_message if ok else 'Error: ' + display_message}"
        )
        if evaluate_home_config and self._home_offset_flow is flow:
            self._advance_home_offset_flow(flow)
        if evaluate_home_speed and self._home_speed_flow is speed_flow:
            self._advance_home_speed_flow(speed_flow)
        self._set_controls_enabled(self._armed)
        self._update_safety_buttons()
        flow = self._home_offset_flow
        if flow is not None and flow.get("stage") == "waiting_cycle_done":
            self._check_codesys_home_offset_cycle_done(flow)
        elif flow is not None and flow.get("stage") in {"waiting_home_ack", "waiting_home_done"}:
            self._check_codesys_home_offset_done(flow)
        self.teach_drive_state_changed.emit()

    def _on_drive_state(
        self,
        enabled: bool,
        busy: bool,
        command_status: str,
        motion_identity=_MISSING,
        service_session=_MISSING,
    ) -> None:
        self._enabled = enabled
        self._busy = busy
        self._drive_command_status = command_status
        self._drive_state_received_monotonic_s = time.monotonic()
        self._drive_state_generation += 1
        self._drive_motion_identity = (
            None if motion_identity is _MISSING else motion_identity
        )
        self._drive_service_session = (
            None if service_session is _MISSING else service_session
        )
        self._armed = bool(enabled)
        status_normalized = command_status.strip().lower()
        if self._sequence_runner.state == "running":
            if not enabled:
                self._sequence_runner.on_service_fault("Direct service was disabled")
            elif status_normalized in {
                "fault", "rejected", "timeout", "timeout_stopping", "uncertain", "disconnected",
            }:
                self._sequence_runner.on_service_fault(
                    f"Direct service entered {status_normalized}"
                )
            elif busy:
                self._sequence_runner.on_service_busy(
                    motion_identity=(
                        None if motion_identity is _MISSING else motion_identity
                    ),
                    service_session=(
                        None if service_session is _MISSING else service_session
                    ),
                )
            elif not busy and status_normalized == "done":
                idle_handler = getattr(self._sequence_runner, "on_service_idle", None)
                if callable(idle_handler):
                    idle_handler(
                        command_status,
                        motion_identity=(
                            None if motion_identity is _MISSING else motion_identity
                        ),
                        service_session=(
                            None if service_session is _MISSING else service_session
                        ),
                    )
        flow = self._home_offset_flow
        home_config_read_active = bool(
            self._home_config_pending_axis is not None
            or (
                flow is not None
                and flow.get("stage") in {"reading_config", "waiting_config_done"}
            )
        )
        watchdog_budget_refusal = (
            status_normalized == "watchdog_budget" and home_config_read_active
        )
        if flow is not None and (
            not enabled
            or status_normalized in {
                "fault", "rejected", "timeout", "uncertain", "disconnected",
                "home_config_invalid", "home_config_stale",
            }
            or watchdog_budget_refusal
        ):
            terminal_reasons = {
                "home_config_invalid": "Home Config data is invalid for the selected axis",
                "home_config_stale": (
                    "Home Config has no fresh matching CMD8 DONE for the current "
                    "session; check PSoC status/session and retry the read"
                ),
                "watchdog_budget": (
                    "Home Config read refused: insufficient guarded FC04 response window"
                ),
            }
            self._cancel_home_offset_flow(
                terminal_reasons.get(
                    status_normalized,
                    f"Direct service state: {status_normalized or 'disabled'}",
                ),
                clear_pending=True,
            )
        if not enabled:
            self.arm_status_label.setText(self._control_lease_status(self._armed))
        self._update_drive_state_label()
        self.command_status_label.setText(
            f"{self._t('command_status')}: "
            f"{self._display_action_message(command_status) if command_status else self._t('unavailable')}"
        )
        if watchdog_budget_refusal:
            self.command_status_label.setText(
                f"{self._t('command_status')}: {self._t('home_config_budget_refused')}"
            )
        if (
            self._home_config_pending_axis is not None
            and not busy
            and (
                status_normalized in {
                    "fault", "rejected", "timeout", "uncertain", "disconnected",
                    "home_config_invalid", "home_config_stale",
                }
                or watchdog_budget_refusal
            )
        ):
            self._home_config_pending_axis = None
            self._render_home_config()
        if (
            flow is not None
            and flow.get("stage") != "waiting_cycle_done"
            and not busy
            and not self._action_waiting
        ):
            self._advance_home_offset_flow(flow)
        pending_teach = self._pending_teach_drive_state
        if (
            pending_teach is not None
            and not busy
            and status_normalized in {"fault", "rejected", "timeout", "uncertain", "disconnected"}
        ):
            token = pending_teach[0]
            self._pending_teach_drive_state = None
            if self._active_action_token == token:
                self._active_action_token = None
                self._action_waiting = False
        self._set_controls_enabled(self._armed)
        self._update_safety_buttons()
        self._finish_teach_drive_request_if_confirmed()
        if self._home_offset_flow is not None and self._home_offset_flow.get("stage") == "waiting_hold":
            self._check_home_auto_hold_safety()
        elif self._home_offset_flow is not None and self._home_offset_flow.get("stage") == "waiting_cycle_done":
            self._check_codesys_home_offset_cycle_done(self._home_offset_flow)
        elif (
            self._home_offset_flow is not None
            and self._home_offset_flow.get("stage") in {"waiting_home_ack", "waiting_home_done"}
        ):
            self._check_codesys_home_offset_done(self._home_offset_flow)
        if getattr(self, "_home_speed_flow", None) is not None:
            self._check_home_speed_flow()
        self.teach_drive_state_changed.emit()

    def _clear_drive_state(self) -> None:
        self._enabled = False
        self._busy = False
        self._drive_command_status = ""
        self._drive_state_received_monotonic_s = None
        self._drive_service_session = None
        self._drive_motion_identity = None
        self._drive_state_generation += 1
        self._update_drive_state_label()

    def _update_drive_state_label(self) -> None:
        health = self._drive_command_status.strip().lower()
        if self._backend_mode == "codesys" and health in {"telemetry_unavailable", "telemetry_stale"}:
            self.drive_state_label.setText(self._display_action_message(health))
            self.drive_state_label.set_compact_text(
                "PSoC telemetry unavailable" if health == "telemetry_unavailable" else "PSoC telemetry stale"
            )
            return
        drive_enabled = bool(getattr(self, "_enabled", False))
        drive_busy = bool(getattr(self, "_busy", False))
        enabled = self._t("enabled") if drive_enabled else self._t("disabled")
        busy = self._t("busy") if drive_busy else self._t("idle")
        self.drive_state_label.setText(f"{self._t('state')}: {enabled} · {busy}")
        compact_enabled = self._t(
            "drive_enabled_short" if drive_enabled else "drive_disabled_short"
        )
        compact_busy = self._t("drive_busy_short" if drive_busy else "drive_idle_short")
        self.drive_state_label.set_compact_text(f"{compact_enabled} · {compact_busy}")

    def _update_ao_range(self) -> None:
        channel = int(self.ao_channel_combo.currentData() or 0)
        if channel < 2:
            self.ao_value_spin.setRange(0, 10000)
            self.ao_value_spin.setSuffix(" mV")
            if self.ao_value_spin.value() > 10000:
                self.ao_value_spin.setValue(10000)
        else:
            self.ao_value_spin.setRange(4000, 20000)
            self.ao_value_spin.setSuffix(" µA")
            if self.ao_value_spin.value() < 4000:
                self.ao_value_spin.setValue(4000)
        self._set_controls_enabled(self._armed)


__all__ = ["DirectPsocPanel"]
