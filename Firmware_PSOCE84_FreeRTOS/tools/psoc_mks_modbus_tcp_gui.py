#!/usr/bin/env python3
"""CODESYS-independent PSoC MKS motion and local-I/O Modbus/TCP test GUI.

Uses only Python's standard library (Tkinter + socket) and gateway Unit 100.
The motion mailbox is HR96..111/IR96..119; local I/O uses zero-based coil,
holding and input addresses from gateway_io_map.h.
"""
from __future__ import annotations

import socket
import struct
import threading
import time
import json
import math
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk


FC_READ_INPUT = 4
FC_READ_HOLDING = 3
FC_WRITE_COIL = 5
FC_WRITE_REGISTER = 6
FC_WRITE_MULTIPLE = 16
HR_BASE = 96
HR_WORDS = 16
IR_BASE = 96
IR_WORDS = 24
POLL_INTERVAL_MS = 75  # Delay after each two-request poll; leave margin under 250 ms watchdog.
DO_RELAY_SYNC_READY = 0x0080  # IR81 bit 7: relay transport synchronized; no contact feedback.

CMD_MOVE = 1
CMD_ENABLE = 2
CMD_DISABLE = 3
CMD_STOP = 4
CMD_HOME = 6
CMD_RESET_FAULT = 7
CMD_READ_HOME_CONFIG = 8
CMD_SCAN_BAUD = 9
CMD_HOME_OFFSET = 10
CMD_SET_HOME_SPEED = 11
HOME_OFFSETS = (-54000, 197000, 700000)
KINEMATICS_FILE = Path(__file__).with_name("scara_kinematics.json")
TEACH_POINTS_FILE = Path(__file__).with_name("scara_teach_points.json")
TEACH_SETTLE_MS = 400
TEACH_STABLE_TOLERANCE_COUNTS = 8
HR_HOME_CONFIG_BASE = 112
HR_BAUD_SCAN_BASE = 116
HR_STATUS_WORDS = 8  # Home config 112..115 + baud-scan status 116..119.
BAUD_SCAN_RATES = (25000, 38400, 57600, 115200, 256000)
PSoC_DEFAULT_BAUD = 38400
UNREFERENCED_JOG_MAX_COUNTS = 1000
MOTION_TARGET_TOLERANCE_COUNTS = 64  # Match the firmware's completed-target tolerance.

STATE_NAMES = {
    0: "IDLE", 1: "DISPATCHING", 2: "EXECUTING",
    3: "DONE", 4: "FAULT", 5: "STOPPING",
}
FAULT_NAMES = {0: "none", 1: "invalid command", 2: "RTU error", 4: "timeout"}


class ModbusError(RuntimeError):
    pass


class ModbusTcp:
    def __init__(self) -> None:
        self.sock: socket.socket | None = None
        self.host = ""
        self.port = 502
        self.unit = 100
        self.timeout = 1.0
        self.tid = 0
        self.lock = threading.Lock()
        self.diagnostic_callback = None
        self.request_count = 0
        self.request_failures = 0
        self.last_request_summary = "no Modbus request yet"
        self.last_request_elapsed_ms = 0.0
        self.max_request_elapsed_ms = 0.0
        self.max_request_summary = "none"

    def connect(self, host: str, port: int, unit: int, timeout: float = 1.0) -> None:
        self.close()
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)
        self.sock = sock
        self.host, self.port, self.unit = host, port, unit
        self.timeout = timeout
        # Confirm the server responds to the expected motion input-register map.
        self.read_registers(FC_READ_INPUT, IR_BASE, IR_WORDS)

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def _recv_exact(self, count: int) -> bytes:
        assert self.sock is not None
        data = bytearray()
        while len(data) < count:
            part = self.sock.recv(count - len(data))
            if not part:
                raise ConnectionError("PSoC closed the TCP connection")
            data.extend(part)
        return bytes(data)

    def request(self, pdu: bytes) -> bytes:
        with self.lock:
            started = time.monotonic()
            request_tid: int | None = None
            request_name = self._describe_pdu(pdu)
            try:
                if self.sock is None:
                    raise ConnectionError("not connected")
                self.tid = (self.tid + 1) & 0xFFFF
                request_tid = self.tid
                header = struct.pack(">HHHB", self.tid, 0, len(pdu) + 1, self.unit)
                self.sock.sendall(header + pdu)
                mbap = self._recv_exact(7)
                tid, protocol, length, unit = struct.unpack(">HHHB", mbap)
                if tid != self.tid or protocol != 0 or unit != self.unit or length < 2:
                    raise ModbusError(f"bad MBAP response: {mbap.hex(' ')}")
                response = self._recv_exact(length - 1)
                if response[0] & 0x80:
                    code = response[1] if len(response) > 1 else -1
                    raise ModbusError(f"Modbus exception FC{response[0] & 0x7f}, code {code}")
                if response[0] != pdu[0]:
                    raise ModbusError(f"function mismatch: {response[0]} != {pdu[0]}")
            except Exception as exc:
                self._record_request(request_tid, request_name, started, str(exc))
                raise
            self._record_request(request_tid, request_name, started, None)
            return response

    @staticmethod
    def _describe_pdu(pdu: bytes) -> str:
        if len(pdu) >= 5 and pdu[0] in (FC_READ_INPUT, FC_READ_HOLDING):
            address, quantity = struct.unpack(">HH", pdu[1:5])
            return f"FC{pdu[0]} addr={address} qty={quantity}"
        if len(pdu) >= 6 and pdu[0] == FC_WRITE_MULTIPLE:
            address, quantity = struct.unpack(">HH", pdu[1:5])
            return f"FC16 addr={address} qty={quantity}"
        if len(pdu) == 5 and pdu[0] in (FC_WRITE_COIL, FC_WRITE_REGISTER):
            address, value = struct.unpack(">HH", pdu[1:5])
            return f"FC{pdu[0]} addr={address} value={value}"
        return f"FC{pdu[0] if pdu else 'empty'} len={len(pdu)}"

    def _record_request(
        self, request_tid: int | None, request_name: str,
        started: float, error: str | None,
    ) -> None:
        elapsed_ms = (time.monotonic() - started) * 1000.0
        self.request_count += 1
        self.last_request_elapsed_ms = elapsed_ms
        result = "OK" if error is None else f"ERROR={error}"
        tid_text = "?" if request_tid is None else str(request_tid)
        self.last_request_summary = (
            f"TID={tid_text} {request_name} {elapsed_ms:.1f}ms {result}"
        )
        if error is not None:
            self.request_failures += 1
        if elapsed_ms > self.max_request_elapsed_ms:
            self.max_request_elapsed_ms = elapsed_ms
            self.max_request_summary = self.last_request_summary
        # Per-request logging is intentionally limited to slow/error cases so
        # the diagnostic itself does not create a high-rate UI/log workload.
        if self.diagnostic_callback and (error is not None or elapsed_ms >= 40.0):
            try:
                self.diagnostic_callback(f"[NET-REQ] {self.last_request_summary}")
            except Exception:
                pass

    def read_registers(self, function: int, address: int, quantity: int) -> list[int]:
        response = self.request(struct.pack(">BHH", function, address, quantity))
        expected_bytes = quantity * 2
        if len(response) != expected_bytes + 2 or response[1] != expected_bytes:
            raise ModbusError(f"malformed FC{function} register response: {response.hex(' ')}")
        return list(struct.unpack(">" + "H" * quantity, response[2:]))

    def write_registers(self, address: int, values: list[int]) -> None:
        if not values or len(values) > 123:
            raise ValueError("invalid register count")
        payload = struct.pack(">" + "H" * len(values), *(v & 0xFFFF for v in values))
        pdu = struct.pack(">BHHB", FC_WRITE_MULTIPLE, address, len(values), len(payload)) + payload
        response = self.request(pdu)
        if len(response) != 5 or struct.unpack(">HH", response[1:5]) != (address, len(values)):
            raise ModbusError(f"FC16 echo mismatch: {response.hex(' ')}")

    def write_coil(self, address: int, enabled: bool) -> None:
        if not 0 <= address < 4:
            raise ValueError("DO coil address must be 0..3 (physical DO1..DO4)")
        pdu = struct.pack(">BHH", FC_WRITE_COIL, address, 0xFF00 if enabled else 0)
        if self.request(pdu) != pdu:
            raise ModbusError("FC05 coil echo mismatch")

    def write_register(self, address: int, value: int) -> None:
        if not 0 <= address <= 3 or not 0 <= value <= 0xFFFF:
            raise ValueError("AO register/value outside permitted range")
        pdu = struct.pack(">BHH", FC_WRITE_REGISTER, address, value)
        if self.request(pdu) != pdu:
            raise ModbusError("FC06 register echo mismatch")


def signed32(high: int, low: int) -> int:
    value = ((high & 0xFFFF) << 16) | (low & 0xFFFF)
    return value - 0x100000000 if value & 0x80000000 else value


def decode_gateway_io(
    input_0: list[int], input_32: list[int], input_64: list[int], holding_0: list[int]
) -> dict[str, object]:
    """Decode Unit-100's four small, zero-based Modbus blocks."""
    if (len(input_0), len(input_32), len(input_64), len(holding_0)) != (24, 24, 26, 4):
        raise ValueError("Incomplete Unit-100 I/O snapshot")
    u32 = lambda high, low: (high << 16) | low
    return {
        "di": input_0[4], "do": input_0[5],
        "ai_raw": input_0[0:4],
        "ai_value": [u32(input_0[16 + 2 * ch], input_0[17 + 2 * ch]) for ch in range(4)],
        "ina_current": [signed32(input_32[2 * ch], input_32[2 * ch + 1]) for ch in range(3)],
        "ina_bus_mv": input_32[6:9],
        "ina_power_uw": [u32(input_32[9 + 2 * ch], input_32[10 + 2 * ch]) for ch in range(3)],
        "ao_applied": [u32(input_32[16 + 2 * ch], input_32[17 + 2 * ch]) for ch in range(4)],
        "ao_command": holding_0[:],
        "ai_status": input_64[0:4], "ina_status": input_64[4:7],
        "ao_status": input_64[8:12], "ina_mask": input_64[12:15],
        "ready_mask": input_64[15], "map_version": input_64[16],
        "gateway_status": input_64[17], "plc_age_ms": input_64[18],
        "ai_age_ms": input_64[19:23], "ina_age_ms": input_64[23:26],
    }


def put_s32(words: list[int], index: int, value: int) -> None:
    value &= 0xFFFFFFFF
    words[index] = (value >> 16) & 0xFFFF
    words[index + 1] = value & 0xFFFF


def plan_coordinated_speeds(
    actual: tuple[int, int, int],
    target: tuple[int, int, int],
    axis_mask: int,
    master_rpm: int,
    motor_counts_rev: float,
) -> tuple[tuple[int, int, int], int, tuple[float, float, float]]:
    """Match nominal travel times using each motor's encoder-count distance.

    The MKS drive owns acceleration/deceleration, so these constant-speed
    estimates cannot guarantee identical physical arrival times.
    """
    if not 1 <= master_rpm <= 3000 or motor_counts_rev <= 0 or not math.isfinite(motor_counts_rev):
        raise ValueError("Invalid master RPM or motor counts/rev")
    distances = tuple(abs(target[axis] - actual[axis]) if axis_mask & (1 << axis) else 0
                      for axis in range(3))
    moving_mask = sum(1 << axis for axis, distance in enumerate(distances)
                      if distance > MOTION_TARGET_TOLERANCE_COUNTS)
    longest = max((distance for axis, distance in enumerate(distances)
                   if moving_mask & (1 << axis)), default=0)
    speeds = [master_rpm] * 3
    estimated_seconds = [0.0] * 3
    if longest:
        for axis, distance in enumerate(distances):
            if moving_mask & (1 << axis):
                speeds[axis] = max(1, min(master_rpm, round(master_rpm * distance / longest)))
                estimated_seconds[axis] = 60.0 * distance / (motor_counts_rev * speeds[axis])
    return (speeds[0], speeds[1], speeds[2]), moving_mask, tuple(estimated_seconds)


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("PSoC E84 → MKS Modbus/TCP test")
        self.geometry("1160x850")
        self.minsize(980, 720)
        self.mb = ModbusTcp()
        self.poll_job: str | None = None
        self.command_watch_job: str | None = None
        self.busy_command = False
        self.command_wait_warning_logged = False
        self.active_sequence: int | None = None
        self.active_command: int | None = None
        self.motion_state = 0
        self.motion_fault = 0
        self.last_input_registers: list[int] | None = None
        self._diag_last_successful_poll = 0.0
        self.command_min_poll_at = 0.0
        self.sequence = 0
        self.actual = [0, 0, 0]
        self.online_mask = 0
        self.active_axis_mask = 0
        self.referenced_mask = 0
        # The enable state is not exposed in the gateway feedback map. These
        # masks record only commands acknowledged during this GUI connection.
        self.release_state_known_mask = 0
        self.released_mask = 0
        self.teach_hold_required = False
        self.home_direction_mask = 0
        self.home_config_valid_mask = 0
        self.home_end_limit_mask = 0
        self.home_no_limit_mask = 0
        self.pending_home: dict[str, object] | None = None
        self.baud_scan_state = 0
        self.baud_scan_rows: list[str] = []
        self.previous_online_mask: int | None = None
        self.previous_rtu_diagnostics: tuple[int, int, int, int] | None = None
        self._diag_last_timer_poll = 0.0
        self._diag_poll_window_started = time.monotonic()
        self._diag_poll_window_count = 0
        self._diag_poll_window_max_gap_ms = 0.0
        self._diag_poll_window_max_cycle_ms = 0.0
        self._diag_poll_window_max_late_ms = 0.0
        self._diag_last_command_watch = 0.0
        self.host_var = tk.StringVar(value="192.168.1.100")
        self.port_var = tk.StringVar(value="502")
        self.unit_var = tk.StringVar(value="100")
        self.axis_var = tk.IntVar(value=0)
        self.step_var = tk.StringVar(value="1000")
        self.speed_var = tk.StringVar(value="60")
        # The MKS driver's internal HmSpeed is independent of the normal move
        # speed. Start conservatively; the user can tune each drive separately.
        self.home_speed_vars: dict[str, tk.StringVar] = {
            "home_speed_j1_rpm": tk.StringVar(value="30"),
            "home_speed_j2_rpm": tk.StringVar(value="30"),
            "home_speed_j3_rpm": tk.StringVar(value="30"),
        }
        self.accel_var = tk.StringVar(value="100")
        self.timeout_var = tk.StringVar(value="60000")
        self.xy_x_var = tk.StringVar(value="-24.074")
        self.xy_y_var = tk.StringVar(value="0")
        self.z_target_var = tk.StringVar(value="0")
        self.branch_var = tk.StringVar(value="Auto (nearest)")
        self.sync_arrival_var = tk.BooleanVar(value=True)
        self.teach_axis_vars = [tk.BooleanVar(value=axis < 2) for axis in range(3)]
        self.teach_name_var = tk.StringVar()
        self.teach_status_var = tk.StringVar(value="Connect and release an axis to hand-guide. A point without confirmed HOME + OFFSET is saved as a non-replayable draft.")
        self.teach_feedback_var = tk.StringVar(value="Encoder feedback: disconnected")
        self.teach_capture_job: str | None = None
        self.teach_delete_armed: tuple[str, float] | None = None
        self.teach_release_armed: tuple[int, float] | None = None
        self.teach_points, self.teach_storage_error = self._load_teach_points()
        self.io_poll_phase = 0
        self.io_next_poll_at = 0.0
        self.io_blocks: dict[str, list[int]] = {}
        self.io_manual_do_var = tk.BooleanVar(value=False)
        self.io_manual_ao_var = tk.BooleanVar(value=False)
        self.io_status_var = tk.StringVar(value="Connect to read Unit 100 I/O. DO/AO writes are disarmed.")
        self.io_relay_sync_var = tk.StringVar(value="Relay sync: unavailable; DO writes blocked")
        self.io_di_vars = [tk.StringVar(value="—") for _ in range(16)]
        self.io_do_vars = [tk.StringVar(value="—") for _ in range(4)]
        self.io_ai_vars = [tk.StringVar(value="—") for _ in range(4)]
        self.io_ao_vars = [tk.StringVar(value="—") for _ in range(4)]
        self.io_ao_entry_vars = [tk.StringVar() for _ in range(4)]
        self.io_ina_vars = [tk.StringVar(value="—") for _ in range(3)]
        self.cart_status_var = tk.StringVar(value="Solve a target to preview it; preview never moves the robot.")
        self.cart_actual_var = tk.StringVar(value="Actual pose: Home + Offset J1/J2 first (and Z before XYZ moves).")
        self.cart_solution_var = tk.StringVar(value="No IK solution selected.")
        self.kin_vars: dict[str, tk.StringVar] = {
            "l1_cm": tk.StringVar(value="12.054"),
            "l2_cm": tk.StringVar(value="12.020"),
            "motor_counts_rev": tk.StringVar(value="16384"),
            "gear_j1": tk.StringVar(value="30.044"),
            "gear_j2": tk.StringVar(value="30.044"),
            "zero_j1": tk.StringVar(value="-54000"),
            "zero_j2": tk.StringVar(value="197000"),
            # Empirical raw-encoder coupling: J1 -123060 counts required
            # J2 -21000 counts to keep the distal link orientation.
            "j2_comp_enable": tk.StringVar(value="1"),
            "j2_comp_j1_ref_counts": tk.StringVar(value="-123060"),
            "j2_comp_counts": tk.StringVar(value="-21000"),
            "j1_count_sign": tk.StringVar(value="1"),
            "j2_count_sign": tk.StringVar(value="1"),
            "j1_min_deg": tk.StringVar(value="-30"),
            "j1_max_deg": tk.StringVar(value="180"),
            "j2_min_deg": tk.StringVar(value="-120"),
            "j2_max_deg": tk.StringVar(value="120"),
            "z_pitch_mm": tk.StringVar(value="8"),
            "z_gear": tk.StringVar(value="2"),
            "z_zero_count": tk.StringVar(value="700000"),
            "z_count_sign": tk.StringVar(value="1"),
            "z_min_count": tk.StringVar(value="0"),
            "z_max_count": tk.StringVar(value="700000"),
        }
        self.ik_solution: tuple[float, float] | None = None
        self.preview_angles: tuple[float, float] | None = None
        self.preview_job: str | None = None
        self.preview_started = 0.0
        self.preview_from = (0.0, 0.0)
        self.preview_to = (0.0, 0.0)
        self._load_kinematics()
        self._calibration_signature = self._calibration_key()
        self._applied_values = {key: var.get() for key, var in self.kin_vars.items()}
        self.connection_var = tk.StringVar(value="Disconnected")
        self.summary_var = tk.StringVar(value="Connect to PSoC to read status.")
        self._build_ui()
        self.mb.diagnostic_callback = self._log
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)

        ttk.Label(
            root,
            text="Requires the normal gateway firmware (W5500/Modbus TCP enabled); the standalone MKS serial-test image has no TCP server.",
            foreground="#8a4b00", wraplength=850,
        ).pack(fill="x", pady=(0, 8))
        ttk.Label(
            root,
            text="A command is complete only at DONE. Wait for DONE before another move; STOP ALL remains available while moving.",
            foreground="#315b7d", wraplength=850,
        ).pack(fill="x", pady=(0, 8))

        conn = ttk.LabelFrame(root, text="Modbus TCP connection", padding=8)
        conn.pack(fill="x")
        ttk.Label(conn, text="Host").grid(row=0, column=0, sticky="w")
        ttk.Entry(conn, textvariable=self.host_var, width=18).grid(row=0, column=1, padx=(4, 12))
        ttk.Label(conn, text="Port").grid(row=0, column=2, sticky="w")
        ttk.Entry(conn, textvariable=self.port_var, width=7).grid(row=0, column=3, padx=(4, 12))
        ttk.Label(conn, text="Unit ID").grid(row=0, column=4, sticky="w")
        ttk.Entry(conn, textvariable=self.unit_var, width=7).grid(row=0, column=5, padx=(4, 12))
        self.connect_button = ttk.Button(conn, text="Connect", command=self._connect)
        self.connect_button.grid(row=0, column=6, padx=4)
        ttk.Button(conn, text="Disconnect", command=self._disconnect).grid(row=0, column=7, padx=4)
        ttk.Label(conn, textvariable=self.connection_var).grid(row=0, column=8, padx=12, sticky="w")

        status = ttk.LabelFrame(root, text="PSoC motion status (FC04 IR96..IR119)", padding=8)
        status.pack(fill="x", pady=(10, 0))
        labels = ["Accepted seq", "State", "Fault", "Online mask", "RTU req/ok", "Empty/invalid", "Last RX/result"]
        self.status_values: list[tk.StringVar] = []
        for col, label in enumerate(labels):
            ttk.Label(status, text=label).grid(row=0, column=col, padx=5, sticky="w")
            val = tk.StringVar(value="—")
            self.status_values.append(val)
            ttk.Label(status, textvariable=val, font=("Consolas", 10, "bold")).grid(row=1, column=col, padx=5, sticky="w")

        self.pages = ttk.Notebook(root)
        self.pages.pack(fill="both", expand=True, pady=(8, 0))
        self.manual_tab = ttk.Frame(self.pages, padding=4)
        self.cart_tab = ttk.Frame(self.pages, padding=8)
        self.home_speed_tab = ttk.Frame(self.pages, padding=14)
        self.teach_tab = ttk.Frame(self.pages, padding=10)
        self.io_tab = ttk.Frame(self.pages, padding=10)
        self.pages.add(self.manual_tab, text="Jog / Status / Log")
        self.pages.add(self.cart_tab, text="Cartesian / IK")
        self.pages.add(self.home_speed_tab, text="Homing speed")
        self.pages.add(self.teach_tab, text="Hand guide / Points")
        self.pages.add(self.io_tab, text="DI / DO / AI / AO / INA226")
        self._build_home_speed_tab()
        self._build_teach_tab()
        self._build_io_tab()
        self.pages.bind("<<NotebookTabChanged>>", self._on_main_tab_changed)

        self.axis_actual_labels: list[tk.StringVar] = []
        self.home_info_labels: list[tk.StringVar] = []
        for axis in range(3):
            frame = ttk.LabelFrame(self.manual_tab, text=f"MKS unit {axis + 1}", padding=8)
            frame.pack(fill="x", pady=(8, 0))
            actual = tk.StringVar(value="Position: —")
            self.axis_actual_labels.append(actual)
            ttk.Label(frame, textvariable=actual, width=24).pack(side="left")
            home_info = tk.StringVar(value="MKS home config: not checked")
            self.home_info_labels.append(home_info)
            ttk.Label(frame, textvariable=home_info, width=28).pack(side="left", padx=4)
            ttk.Button(frame, text="Enable", command=lambda a=axis: self._send_simple(CMD_ENABLE, 1 << a)).pack(side="left", padx=3)
            ttk.Button(frame, text="Disable", command=lambda a=axis: self._send_simple(CMD_DISABLE, 1 << a)).pack(side="left", padx=3)
            ttk.Button(frame, text="Move + step", command=lambda a=axis, d=1: self._move_relative(a, d)).pack(side="left", padx=3)
            ttk.Button(frame, text="Move − step", command=lambda a=axis, d=-1: self._move_relative(a, d)).pack(side="left", padx=3)
            ttk.Button(frame, text="Read Home Config", command=lambda a=axis: self._send_simple(CMD_READ_HOME_CONFIG, 1 << a)).pack(side="left", padx=3)
            ttk.Button(frame, text="HOME", command=lambda a=axis: self._home_axis(a)).pack(side="left", padx=3)
            ttk.Button(frame, text="HOME + OFFSET", command=lambda a=axis: self._home_offset_axis(a)).pack(side="left", padx=3)

        params = ttk.LabelFrame(self.manual_tab, text="Move settings", padding=8)
        params.pack(fill="x", pady=(10, 0))
        for col, (label, var, width) in enumerate((
            ("Step counts", self.step_var, 10), ("Speed RPM", self.speed_var, 8),
            ("Acceleration", self.accel_var, 8), ("Timeout ms", self.timeout_var, 10),
        )):
            ttk.Label(params, text=label).grid(row=0, column=col * 2, sticky="w")
            ttk.Entry(params, textvariable=var, width=width).grid(row=0, column=col * 2 + 1, padx=(4, 16))
        ttk.Button(params, text="Read now", command=self._poll_once).grid(row=0, column=8, padx=4)
        actions = ttk.Frame(self.manual_tab)
        actions.pack(fill="x", pady=10)
        ttk.Button(actions, text="STOP ALL", command=lambda: self._send_simple(CMD_STOP, 0x0007)).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="RESET FAULT", command=lambda: self._send_simple(CMD_RESET_FAULT, 0x0007)).pack(side="left")
        ttk.Label(actions, textvariable=self.summary_var, wraplength=480).pack(side="left", padx=16, fill="x", expand=True)

        scan = ttk.LabelFrame(self.manual_tab, text="PSoC → MKS baud-rate scan (read-only status probes)", padding=6)
        scan.pack(fill="x", pady=(0, 8))
        ttk.Button(scan, text="Scan baud rates", command=self._scan_baud_rates).pack(side="left", padx=(0, 8))
        self.scan_status_var = tk.StringVar(value="Idle — the scan never changes a drive's saved baud rate.")
        ttk.Label(scan, textvariable=self.scan_status_var).pack(side="left", padx=5)
        columns = ("baud", "unit1", "unit2", "unit3")
        self.scan_table = ttk.Treeview(scan, columns=columns, show="headings", height=4)
        for col, label in zip(columns, ("Baud", "MKS 1", "MKS 2", "MKS 3")):
            self.scan_table.heading(col, text=label)
            self.scan_table.column(col, width=100 if col == "baud" else 80, anchor="center")
        self.scan_table.pack(side="left", fill="x", expand=True, padx=(8, 0))
        for rate in BAUD_SCAN_RATES:
            self.baud_scan_rows.append(self.scan_table.insert("", "end", values=(rate, "—", "—", "—")))

        log_frame = ttk.LabelFrame(self.manual_tab, text="Request / response log", padding=6)
        log_frame.pack(fill="both", expand=True)
        log_toolbar = ttk.Frame(log_frame)
        log_toolbar.pack(fill="x", pady=(0, 4))
        ttk.Button(log_toolbar, text="Copy log", command=self._copy_log).pack(side="left")
        ttk.Label(log_toolbar, text="Copies the full visible log to the clipboard.",
                  foreground="#666666").pack(side="left", padx=8)
        self.log_text = tk.Text(log_frame, height=12, wrap="word", state="disabled", font=("Consolas", 9))
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self._log("Client ready. This program sends commands to physical MKS drives through PSoC.")
        self._build_cartesian_tab()
        self._draw_robot_preview()

    def _load_kinematics(self) -> None:
        try:
            data = json.loads(KINEMATICS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key, value in data.items():
                    if key in self.kin_vars:
                        self.kin_vars[key].set(str(value))
                    elif key in self.home_speed_vars:
                        self.home_speed_vars[key].set(str(value))
        except FileNotFoundError:
            pass
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Could not load {KINEMATICS_FILE}: {exc}")

    @staticmethod
    def _load_teach_points() -> tuple[dict[str, dict[str, object]], str | None]:
        try:
            data = json.loads(TEACH_POINTS_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("points"), list):
                raise ValueError("unsupported teach-point file format")
            points: dict[str, dict[str, object]] = {}
            for point in data["points"]:
                if not isinstance(point, dict):
                    raise ValueError("invalid teach-point record")
                name, counts, calibration = point.get("name"), point.get("counts"), point.get("calibration")
                if (not isinstance(name, str) or not name.strip() or len(name) > 64 or
                        name in points or not isinstance(counts, list) or len(counts) != 3 or
                        any(type(value) is not int or not -0x80000000 <= value <= 0x7FFFFFFF for value in counts) or
                        not isinstance(calibration, dict)):
                    raise ValueError("invalid or duplicate teach point")
                points[name] = point
            return points, None
        except FileNotFoundError:
            return {}, None
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return {}, f"Cannot read {TEACH_POINTS_FILE.name}: {exc}. Existing file will not be overwritten."

    def _save_teach_points(self) -> None:
        if self.teach_storage_error is not None:
            raise ValueError(self.teach_storage_error)
        data = {"schema": 1, "points": list(self.teach_points.values())}
        temporary = TEACH_POINTS_FILE.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(TEACH_POINTS_FILE)

    @staticmethod
    def _teach_calibration(p: dict[str, float | int]) -> dict[str, float | int]:
        keys = (
            "motor_counts_rev", "gear_j1", "gear_j2", "zero_j1", "zero_j2",
            "j1_count_sign", "j2_count_sign", "j2_comp_enable",
            "j2_comp_j1_ref_counts", "j2_comp_counts", "z_pitch_mm",
            "z_gear", "z_zero_count", "z_count_sign",
        )
        return {key: p[key] for key in keys}

    def _build_teach_tab(self) -> None:
        ttk.Label(
            self.teach_tab,
            text=(
                "Keep the MKS and PSoC powered while teaching. RELEASE sends MKS 0x00F3=0; "
                "the encoder should keep updating. Support the arm, especially Z, before releasing it. "
                "Move by hand slowly and watch the live counts: software limits cannot stop manual motion. "
                "Back-driving can generate voltage; do not spin with power off. "
                "HOLD sends 0x00F3=1 and may apply torque suddenly."
            ),
            wraplength=1000, foreground="#8a4b00", justify="left",
        ).pack(fill="x", pady=(0, 10))

        release = ttk.LabelFrame(self.teach_tab, text="Manual release / hold", padding=8)
        release.pack(fill="x")
        for axis, var in enumerate(self.teach_axis_vars):
            ttk.Checkbutton(release, text=f"J{axis + 1}", variable=var).pack(side="left", padx=(0, 14))
        ttk.Button(release, text="RELEASE selected", command=lambda: self._teach_set_enable(False)).pack(side="left", padx=4)
        ttk.Button(release, text="HOLD selected", command=lambda: self._teach_set_enable(True)).pack(side="left", padx=4)
        ttk.Button(release, text="HOLD ALL", command=lambda: self._teach_set_enable(True, 0x07)).pack(side="left", padx=4)
        ttk.Label(self.teach_tab, textvariable=self.teach_feedback_var, font=("Consolas", 10), wraplength=1000).pack(fill="x", pady=8)

        capture = ttk.LabelFrame(self.teach_tab, text="Save encoder position", padding=8)
        capture.pack(fill="x", pady=(4, 8))
        ttk.Label(capture, text="Point name").pack(side="left")
        ttk.Entry(capture, textvariable=self.teach_name_var, width=28).pack(side="left", padx=8)
        ttk.Button(capture, text="Save new point", command=lambda: self._capture_teach_point(False)).pack(side="left", padx=4)
        ttk.Button(capture, text="Update selected point", command=lambda: self._capture_teach_point(True)).pack(side="left", padx=4)
        ttk.Label(self.teach_tab, textvariable=self.teach_status_var, wraplength=1000).pack(fill="x", pady=(0, 8))

        saved = ttk.LabelFrame(self.teach_tab, text=f"Saved points ({TEACH_POINTS_FILE.name})", padding=8)
        saved.pack(fill="both", expand=True)
        columns = ("name", "j1", "j2", "j3", "replay", "captured")
        self.teach_table = ttk.Treeview(saved, columns=columns, show="headings", height=9, selectmode="browse")
        for key, heading, width in (
            ("name", "Name", 180), ("j1", "J1 counts", 120),
            ("j2", "J2 counts", 120), ("j3", "Z counts", 120),
            ("replay", "Replay", 85), ("captured", "Captured", 165),
        ):
            self.teach_table.heading(key, text=heading)
            self.teach_table.column(key, width=width, anchor="w" if key in ("name", "captured") else "e")
        table_scroll = ttk.Scrollbar(saved, orient="vertical", command=self.teach_table.yview)
        self.teach_table.configure(yscrollcommand=table_scroll.set)
        self.teach_table.pack(side="left", fill="both", expand=True)
        table_scroll.pack(side="right", fill="y")
        self.teach_table.bind("<<TreeviewSelect>>", self._teach_point_selected)
        actions = ttk.Frame(self.teach_tab)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="Move to selected point", command=self._move_to_teach_point).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="Delete selected point", command=self._delete_teach_point).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="STOP ALL", command=lambda: self._send_simple(CMD_STOP, 0x07)).pack(side="left")
        ttk.Label(
            self.teach_tab,
            text="Save accepts stable encoder counts; points without confirmed HOME + OFFSET or inside-limit validation are drafts. "
                 "Move to point requires a replay-ready point and HOLD ALL acknowledged. "
                 "Saved values are absolute motor encoder counts; changing calibration blocks reuse until recaptured. "
                 "The straight travel between points is not checked for collision.",
            wraplength=1000, foreground="#8a4b00", justify="left",
        ).pack(fill="x", pady=(8, 2))
        self._refresh_teach_table()
        if self.teach_storage_error is not None:
            self.teach_status_var.set(self.teach_storage_error)

    def _build_io_tab(self) -> None:
        ttk.Label(
            self.io_tab,
            text=("Gateway Unit 100, zero-based addresses. DI/AI/INA226 are read-only. "
                  "DO is the requested command image only, not physical relay/contact feedback; "
                  "AO applied is DAC-command feedback, not a physical output measurement."),
            wraplength=1050, foreground="#8a4b00", justify="left",
        ).pack(fill="x", pady=(0, 8))
        arming = ttk.Frame(self.io_tab)
        arming.pack(fill="x", pady=(0, 6))
        ttk.Checkbutton(arming, text="Arm manual DO writes", variable=self.io_manual_do_var).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(arming, text="Arm manual AO writes", variable=self.io_manual_ao_var).pack(side="left")
        ttk.Label(
            self.io_tab,
            text="Manual writes can conflict with CODESYS or another TCP client. On PLC timeout, firmware clears DO and returns AO to safe values.",
            wraplength=1050, foreground="#8a4b00", justify="left",
        ).pack(fill="x", pady=(0, 8))

        io_pages = ttk.Notebook(self.io_tab)
        io_pages.pack(fill="both", expand=True)
        digital = ttk.Frame(io_pages, padding=8)
        analog = ttk.Frame(io_pages, padding=8)
        io_pages.add(digital, text="Digital 16 DI / 4 DO")
        io_pages.add(analog, text="Analog / INA226")

        di = ttk.LabelFrame(digital, text="DI1..16 — logical active-high (IR4)", padding=8)
        do = ttk.LabelFrame(digital, text="DO1..4 — coil FC05; requested image IR5 (not contact feedback)", padding=8)
        di.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        do.grid(row=0, column=1, sticky="nsew")
        digital.columnconfigure(0, weight=1)
        digital.columnconfigure(1, weight=2)
        for axis in range(16):
            ttk.Label(di, text=f"DI{axis + 1:02d}", width=7).grid(row=axis, column=0, sticky="w", pady=1)
            ttk.Label(di, textvariable=self.io_di_vars[axis], width=8).grid(row=axis, column=1, sticky="w", pady=1)
        for axis in range(4):
            ttk.Label(do, text=f"DO{axis + 1:02d}", width=7).grid(row=axis, column=0, sticky="w", pady=1)
            ttk.Label(do, textvariable=self.io_do_vars[axis], width=8).grid(row=axis, column=1, sticky="w", pady=1)
            ttk.Button(do, text="ON", width=6, command=lambda a=axis: self._write_manual_do(a, True)).grid(row=axis, column=2, padx=2, pady=1)
            ttk.Button(do, text="OFF", width=6, command=lambda a=axis: self._write_manual_do(a, False)).grid(row=axis, column=3, padx=2, pady=1)
        ttk.Label(do, textvariable=self.io_relay_sync_var, wraplength=420).grid(
            row=4, column=0, columnspan=4, sticky="w", pady=(8, 0)
        )

        ai = ttk.LabelFrame(analog, text="AI — raw IR0..3, engineering IR16..23", padding=8)
        ai.pack(fill="x", pady=(0, 8))
        for channel in range(4):
            unit = "mV" if channel < 2 else "µA"
            ttk.Label(ai, text=f"AI{channel + 1} ({unit})", width=13).grid(row=channel, column=0, sticky="w", pady=2)
            ttk.Label(ai, textvariable=self.io_ai_vars[channel], width=58).grid(row=channel, column=1, sticky="w", pady=2)

        ao = ttk.LabelFrame(analog, text="AO — command HR0..3; DAC-applied IR48..55", padding=8)
        ao.pack(fill="x", pady=(0, 8))
        for channel in range(4):
            unit = "mV (0..10000)" if channel < 2 else "µA (4000..20000)"
            ttk.Label(ao, text=f"AO{channel + 1} {unit}", width=21).grid(row=channel, column=0, sticky="w", pady=2)
            ttk.Entry(ao, textvariable=self.io_ao_entry_vars[channel], width=11).grid(row=channel, column=1, padx=4, pady=2)
            ttk.Button(ao, text="Set", width=7, command=lambda a=channel: self._write_manual_ao(a)).grid(row=channel, column=2, padx=4, pady=2)
            ttk.Label(ao, textvariable=self.io_ao_vars[channel], width=48).grid(row=channel, column=3, sticky="w", padx=8, pady=2)

        ina = ttk.LabelFrame(analog, text="INA226 — current IR32..37, bus IR38..40, power IR41..46", padding=8)
        ina.pack(fill="x")
        for channel in range(3):
            ttk.Label(ina, text=f"INA{channel + 1}", width=13).grid(row=channel, column=0, sticky="w", pady=2)
            ttk.Label(ina, textvariable=self.io_ina_vars[channel], width=85).grid(row=channel, column=1, sticky="w", pady=2)

        ttk.Label(self.io_tab, textvariable=self.io_status_var, wraplength=1050).pack(fill="x", pady=(8, 0))

    def _on_main_tab_changed(self, _event: tk.Event) -> None:
        # Arm switches never survive navigating away from this page.
        self.io_manual_do_var.set(False)
        self.io_manual_ao_var.set(False)
        if self.pages.select() == str(self.io_tab):
            self.io_blocks.clear()
            self.io_poll_phase = 0
            self.io_next_poll_at = 0.0
            self.io_status_var.set("Refreshing Unit-100 I/O; manual writes disarmed.")

    def _clear_io_display(self) -> None:
        self.io_blocks.clear()
        self.io_poll_phase = 0
        self.io_next_poll_at = 0.0
        self.io_manual_do_var.set(False)
        self.io_manual_ao_var.set(False)
        for values in (self.io_di_vars, self.io_do_vars, self.io_ai_vars,
                       self.io_ao_vars, self.io_ina_vars):
            for value in values:
                value.set("—")
        self.io_status_var.set("Disconnected or waiting for fresh Unit-100 I/O. Manual writes disarmed.")

    @staticmethod
    def _io_quality(status: int, age_ms: int | None = None) -> str:
        if status & 0x08 or not status & 0x01:
            quality = "STALE/invalid"
        elif status & 0x02:
            quality = "over-range"
        else:
            quality = "valid"
        if age_ms is not None:
            quality += f", age={age_ms} ms"
        return quality

    def _poll_io_phase(self) -> None:
        if self.pages.select() != str(self.io_tab) or self.mb.sock is None:
            return
        now = time.monotonic()
        if now < self.io_next_poll_at:
            return
        # One short read per normal motion-poll cycle. Four phases refresh the
        # complete image without creating a long GUI pause or PLC-watchdog gap.
        blocks = (
            ("input_0", FC_READ_INPUT, 0, 24),
            ("input_32", FC_READ_INPUT, 32, 24),
            ("input_64", FC_READ_INPUT, 64, 26),
            ("holding_0", FC_READ_HOLDING, 0, 4),
        )
        key, function, address, count = blocks[self.io_poll_phase]
        self.io_blocks[key] = self.mb.read_registers(function, address, count)
        self.io_poll_phase = (self.io_poll_phase + 1) % len(blocks)
        self.io_next_poll_at = time.monotonic() + 0.15
        if all(name in self.io_blocks for name, *_ in blocks):
            decoded = decode_gateway_io(*(self.io_blocks[name] for name, *_ in blocks))
            self._render_io_snapshot(decoded)

    def _render_io_snapshot(self, data: dict[str, object]) -> None:
        di_mask, do_mask = int(data["di"]), int(data["do"])
        for channel in range(16):
            self.io_di_vars[channel].set("ON" if di_mask & (1 << channel) else "OFF")
        for channel in range(4):
            self.io_do_vars[channel].set("ON" if do_mask & (1 << channel) else "OFF")
        for channel in range(4):
            unit = "mV" if channel < 2 else "µA"
            self.io_ai_vars[channel].set(
                f"{data['ai_value'][channel]:,} {unit}  raw={data['ai_raw'][channel]}  "
                f"[{self._io_quality(data['ai_status'][channel], data['ai_age_ms'][channel])}]"
            )
            self.io_ao_vars[channel].set(
                f"HR={data['ao_command'][channel]:,}  DAC-applied={data['ao_applied'][channel]:,} {unit}  "
                f"[{self._io_quality(data['ao_status'][channel])}]"
            )
        for channel in range(3):
            mask = data["ina_mask"][channel]
            self.io_ina_vars[channel].set(
                f"I={data['ina_current'][channel] / 1000:+.3f} mA  "
                f"V={data['ina_bus_mv'][channel] / 1000:.3f} V  "
                f"P={data['ina_power_uw'][channel] / 1_000_000:.4f} W  "
                f"[{self._io_quality(data['ina_status'][channel], data['ina_age_ms'][channel])}; "
                f"CVRF={int(bool(mask & 0x08))}, OVF={int(bool(mask & 0x04))}]"
            )
        safe = bool(int(data["gateway_status"]) & 1)
        relay_ready = bool(int(data["gateway_status"]) & DO_RELAY_SYNC_READY)
        self.io_relay_sync_var.set(
            "Relay transport synchronized (IR81.7); IR5 is the requested image, not contact feedback"
            if relay_ready else
            "Relay transport not synchronized (IR81.7); physical relay state is unavailable, OFF is not confirmed, and DO writes are blocked"
        )
        self.io_status_var.set(
            f"Unit 100 map v{data['map_version']} • "
            f"gateway {'SAFE (requested DO image cleared; physical relay OFF unconfirmed)' if safe else 'active'} • "
            f"PLC age={data['plc_age_ms']} ms • refreshed {time.strftime('%H:%M:%S')}"
        )

    def _io_preflight_write(self, ready_bit: int | None = None, *, do_relay: bool = False) -> None:
        if self.mb.sock is None or self.mb.unit != 100:
            raise ValueError("Connect to gateway Unit 100 before writing local I/O")
        ready, version, status = self.mb.read_registers(FC_READ_INPUT, 79, 3)
        if version != 7:
            raise ValueError(f"Unexpected Unit-100 I/O map version {version}; expected 7")
        if status & 1:
            raise ValueError("Gateway is in safe state; output command is blocked")
        if do_relay:
            if not status & DO_RELAY_SYNC_READY:
                raise ValueError("LAN relay transport is not synchronized (IR81.7); DO command is blocked")
            return
        if ready_bit is None:
            raise ValueError("Missing I/O readiness bit")
        if not ready & ready_bit:
            raise ValueError("Output I2C device is not ready; command is blocked")

    def _write_manual_do(self, channel: int, enabled: bool) -> None:
        if not 0 <= channel < 4:
            self.io_status_var.set("Only physical DO1..DO4 are available; no output was changed.")
            return
        if not self.io_manual_do_var.get():
            self.io_status_var.set("Arm manual DO writes first; no output was changed.")
            return
        try:
            self._io_preflight_write(do_relay=True)
            self.mb.write_coil(channel, enabled)
            mirror = self.mb.read_registers(FC_READ_INPUT, 5, 1)[0]
            if bool(mirror & (1 << channel)) != enabled:
                raise ModbusError(f"DO{channel + 1} mirror did not match the requested state")
            if "input_0" in self.io_blocks:
                self.io_blocks["input_0"][5] = mirror
            for axis in range(4):
                self.io_do_vars[axis].set("ON" if mirror & (1 << axis) else "OFF")
            self._log(f"MANUAL DO{channel + 1:02d} {'ON' if enabled else 'OFF'}: FC05 echo and IR5 mirror OK")
            self.io_status_var.set(
                f"DO{channel + 1:02d} {'ON' if enabled else 'OFF'} accepted by PSoC; terminal voltage is not measured."
            )
        except Exception as exc:
            self.io_manual_do_var.set(False)
            self._log(f"MANUAL DO{channel + 1:02d} ERROR: {exc}")
            self.io_status_var.set(
                f"DO{channel + 1:02d} result uncertain: {exc}. Writes disarmed; check the refreshed mirror before retrying."
            )

    def _write_manual_ao(self, channel: int) -> None:
        if not self.io_manual_ao_var.get():
            self.io_status_var.set("Arm manual AO writes first; no output was changed.")
            return
        try:
            value = int(self.io_ao_entry_vars[channel].get().strip())
            minimum, maximum = (0, 10000) if channel < 2 else (4000, 20000)
            if not minimum <= value <= maximum:
                raise ValueError(f"AO{channel + 1} must be {minimum}..{maximum} {'mV' if channel < 2 else 'µA'}")
            self._io_preflight_write(0x04)  # AO MCP4728 ready bit in IR79.
            self.mb.write_register(channel, value)
            actual = self.mb.read_registers(FC_READ_HOLDING, channel, 1)[0]
            if actual != value:
                raise ModbusError(f"AO{channel + 1} holding register did not match")
            if "holding_0" in self.io_blocks:
                self.io_blocks["holding_0"][channel] = actual
            self._log(f"MANUAL AO{channel + 1} HR{channel}={value}: FC06 echo and FC03 readback OK")
            self.io_status_var.set(
                f"AO{channel + 1} command {value} accepted; inspect DAC-applied feedback and measure the terminal if needed."
            )
        except Exception as exc:
            self.io_manual_ao_var.set(False)
            self._log(f"MANUAL AO{channel + 1} ERROR: {exc}")
            self.io_status_var.set(
                f"AO{channel + 1} result uncertain: {exc}. Writes disarmed; check the refreshed command before retrying."
            )

    def _param_float(self, key: str) -> float:
        value = float(self.kin_vars[key].get().strip())
        if not math.isfinite(value):
            raise ValueError(f"{key} must be a finite number")
        return value

    def _param_int(self, key: str) -> int:
        value = int(self.kin_vars[key].get().strip())
        return value

    def _kinematics(self) -> dict[str, float | int]:
        p: dict[str, float | int] = {
            "l1_cm": self._param_float("l1_cm"),
            "l2_cm": self._param_float("l2_cm"),
            "motor_counts_rev": self._param_float("motor_counts_rev"),
            "gear_j1": self._param_float("gear_j1"),
            "gear_j2": self._param_float("gear_j2"),
            "zero_j1": self._param_int("zero_j1"),
            "zero_j2": self._param_int("zero_j2"),
            "j2_comp_enable": self._param_int("j2_comp_enable"),
            "j2_comp_j1_ref_counts": self._param_int("j2_comp_j1_ref_counts"),
            "j2_comp_counts": self._param_int("j2_comp_counts"),
            "j1_count_sign": self._param_int("j1_count_sign"),
            "j2_count_sign": self._param_int("j2_count_sign"),
            "j1_min_deg": self._param_float("j1_min_deg"),
            "j1_max_deg": self._param_float("j1_max_deg"),
            "j2_min_deg": self._param_float("j2_min_deg"),
            "j2_max_deg": self._param_float("j2_max_deg"),
            "z_pitch_mm": self._param_float("z_pitch_mm"),
            "z_gear": self._param_float("z_gear"),
            "z_zero_count": self._param_int("z_zero_count"),
            "z_count_sign": self._param_int("z_count_sign"),
            "z_min_count": self._param_int("z_min_count"),
            "z_max_count": self._param_int("z_max_count"),
        }
        for key in ("l1_cm", "l2_cm", "motor_counts_rev", "gear_j1", "gear_j2", "z_pitch_mm", "z_gear"):
            if float(p[key]) <= 0.0:
                raise ValueError(f"{key} must be greater than zero")
        for key in ("j1_count_sign", "j2_count_sign", "z_count_sign"):
            if int(p[key]) not in (-1, 1):
                raise ValueError(f"{key} must be either +1 or -1")
        if int(p["j2_comp_enable"]) not in (0, 1):
            raise ValueError("J2 compensation enable must be 0 or 1")
        if int(p["j2_comp_j1_ref_counts"]) == 0:
            raise ValueError("J1 compensation reference counts must not be zero")
        if float(p["j1_min_deg"]) >= float(p["j1_max_deg"]):
            raise ValueError("J1 minimum angle must be below its maximum")
        if float(p["j2_min_deg"]) >= float(p["j2_max_deg"]):
            raise ValueError("J2 minimum angle must be below its maximum")
        if int(p["z_min_count"]) >= int(p["z_max_count"]):
            raise ValueError("Z minimum count must be below its maximum")
        for key in ("zero_j1", "zero_j2", "j2_comp_j1_ref_counts", "j2_comp_counts", "z_zero_count", "z_min_count", "z_max_count"):
            if not -0x80000000 <= int(p[key]) <= 0x7FFFFFFF:
                raise ValueError(f"{key} is outside signed 32-bit range")
        return p

    def _calibration_key(self) -> tuple[float | int, ...]:
        try:
            p = self._kinematics()
            return tuple(p[key] for key in (
                "motor_counts_rev", "gear_j1", "gear_j2", "zero_j1", "zero_j2",
                "j2_comp_enable", "j2_comp_j1_ref_counts", "j2_comp_counts",
                "j1_count_sign", "j2_count_sign", "z_pitch_mm", "z_gear",
                "z_zero_count", "z_count_sign", "z_min_count", "z_max_count",
            ))
        except (ValueError, KeyError):
            return ()

    def _build_cartesian_tab(self) -> None:
        scroll_area = ttk.Frame(self.cart_tab)
        scroll_area.pack(fill="both", expand=True)
        self.cart_scroll_canvas = tk.Canvas(scroll_area, highlightthickness=0)
        vertical_scroll = ttk.Scrollbar(scroll_area, orient="vertical", command=self.cart_scroll_canvas.yview)
        horizontal_scroll = ttk.Scrollbar(scroll_area, orient="horizontal", command=self.cart_scroll_canvas.xview)
        self.cart_scroll_canvas.configure(
            yscrollcommand=vertical_scroll.set,
            xscrollcommand=horizontal_scroll.set,
        )
        vertical_scroll.pack(side="right", fill="y")
        horizontal_scroll.pack(side="bottom", fill="x")
        self.cart_scroll_canvas.pack(side="left", fill="both", expand=True)
        cart_content = ttk.Frame(self.cart_scroll_canvas)
        self.cart_scroll_content = cart_content
        self.cart_scroll_window = self.cart_scroll_canvas.create_window(
            (0, 0), window=cart_content, anchor="nw"
        )
        cart_content.bind("<Configure>", self._update_cart_scrollregion)
        self.cart_scroll_canvas.bind("<Configure>", self._update_cart_scrollregion)
        self.bind_all("<MouseWheel>", self._scroll_cart_with_wheel, add="+")

        body = ttk.Frame(cart_content)
        body.pack(fill="both", expand=True)
        controls = ttk.Frame(body, width=330)
        controls.pack(side="left", fill="y", padx=(0, 10))
        controls.pack_propagate(False)

        target = ttk.LabelFrame(controls, text="Cartesian target", padding=8)
        target.pack(fill="x")
        ttk.Label(target, text="X from base (cm)").grid(row=0, column=0, sticky="w")
        ttk.Entry(target, textvariable=self.xy_x_var, width=12).grid(row=0, column=1, padx=5, pady=3)
        ttk.Label(target, text="Y up (cm)").grid(row=1, column=0, sticky="w")
        ttk.Entry(target, textvariable=self.xy_y_var, width=12).grid(row=1, column=1, padx=5, pady=3)
        ttk.Label(target, text="Z from offset (mm)").grid(row=2, column=0, sticky="w")
        ttk.Entry(target, textvariable=self.z_target_var, width=12).grid(row=2, column=1, padx=5, pady=3)
        ttk.Label(target, text="Elbow branch").grid(row=3, column=0, sticky="w")
        ttk.Combobox(
            target, textvariable=self.branch_var, state="readonly", width=17,
            values=("Auto (nearest)", "Elbow + (q2 > 0)", "Elbow − (q2 < 0)"),
        ).grid(row=3, column=1, padx=5, pady=3)
        ttk.Label(target, text="Longest-axis max RPM").grid(row=4, column=0, sticky="w")
        ttk.Entry(target, textvariable=self.speed_var, width=12).grid(row=4, column=1, padx=5, pady=3)
        ttk.Button(target, text="Solve + Preview", command=self._solve_cartesian).grid(
            row=5, column=0, columnspan=2, sticky="ew", pady=(7, 3)
        )
        ttk.Label(target, textvariable=self.cart_solution_var, wraplength=300).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(5, 0)
        )

        actions = ttk.LabelFrame(controls, text="Hardware commands", padding=8)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="Preview animation (simulation only)", command=self._animate_preview).pack(fill="x", pady=2)
        ttk.Button(actions, text="Move XY (J1 + J2 together)", command=lambda: self._send_cartesian(False)).pack(fill="x", pady=2)
        ttk.Button(actions, text="Move XYZ (all three axes)", command=lambda: self._send_cartesian(True)).pack(fill="x", pady=2)
        ttk.Checkbutton(
            actions, text="Match arrival times (estimated per-axis RPM)",
            variable=self.sync_arrival_var,
        ).pack(anchor="w", pady=(3, 2))
        ttk.Button(actions, text="HOME + OFFSET ALL 3", command=self._home_offset_all).pack(fill="x", pady=(7, 2))
        safety_actions = ttk.Frame(actions)
        safety_actions.pack(fill="x", pady=(5, 2))
        ttk.Button(safety_actions, text="STOP ALL", command=lambda: self._send_simple(CMD_STOP, 0x0007)).pack(side="left", padx=(0, 6))
        ttk.Button(safety_actions, text="RESET FAULT", command=lambda: self._send_simple(CMD_RESET_FAULT, 0x0007)).pack(side="left")
        ttk.Label(actions, text="Home automatically refreshes each selected MKS configuration before motion. Moves send absolute targets. These soft limits protect only commands sent by this Python app; CODESYS/raw Modbus can bypass them, and they are not safety-rated.",
                  wraplength=300, foreground="#8a4b00").pack(fill="x", pady=(5, 0))
        ttk.Label(controls, textvariable=self.cart_status_var, wraplength=315,
                  foreground="#315b7d").pack(fill="x", pady=(8, 0))
        ttk.Label(controls, textvariable=self.cart_actual_var, wraplength=315).pack(fill="x", pady=(8, 0))

        view = ttk.Frame(body)
        view.pack(side="left", fill="both", expand=True)
        ttk.Label(view, text="Robot preview • base at origin • +Y is up • CW joint angles are positive").pack(anchor="w")
        self.robot_canvas = tk.Canvas(view, background="#fbfcfe", highlightthickness=1,
                                      highlightbackground="#9aa7b3", height=420)
        self.robot_canvas.pack(fill="both", expand=True, pady=(4, 4))
        self.robot_canvas.bind("<Configure>", lambda _event: self._draw_robot_preview())
        ttk.Label(view, text="This is a kinematic preview, not collision detection. The software limits are not safety-rated hard limits.",
                  foreground="#8a4b00", wraplength=670).pack(anchor="w")

        params = ttk.LabelFrame(cart_content, text="Robot / calibration parameters (editable and saved locally)", padding=6)
        params.pack(fill="x", pady=(8, 0))
        fields = [
            ("Link 1 cm", "l1_cm"), ("Link 2 cm", "l2_cm"), ("Motor counts/rev", "motor_counts_rev"), ("Gear J1", "gear_j1"),
            ("Gear J2", "gear_j2"), ("J1 zero count", "zero_j1"), ("J2 zero count", "zero_j2"),
            ("J2 comp enable 0/1", "j2_comp_enable"), ("J2 comp J1 ref ct", "j2_comp_j1_ref_counts"),
            ("J2 comp ct", "j2_comp_counts"), ("J1 count sign ±1", "j1_count_sign"),
            ("J1 min °", "j1_min_deg"), ("J1 max °", "j1_max_deg"), ("J2 count sign ±1", "j2_count_sign"), ("J2 min °", "j2_min_deg"),
            ("J2 max °", "j2_max_deg"), ("Z pitch mm", "z_pitch_mm"), ("Z gear", "z_gear"), ("Z zero count", "z_zero_count"),
            ("Z count sign ±1", "z_count_sign"), ("Z min count", "z_min_count"), ("Z max count", "z_max_count"),
        ]
        for index, (label, key) in enumerate(fields):
            row, pair = divmod(index, 5)
            col = pair * 2
            ttk.Label(params, text=label).grid(row=row, column=col, sticky="w", padx=(2, 3), pady=2)
            ttk.Entry(params, textvariable=self.kin_vars[key], width=10).grid(row=row, column=col + 1, sticky="w", padx=(0, 7), pady=2)
        ttk.Button(params, text="Apply + Save parameters", command=self._apply_kinematics).grid(
            row=4, column=10, sticky="e", padx=5, pady=4
        )
        ttk.Label(params, text="J2 comp is a raw-count coupling estimate: at the configured J1 reference delta, add the configured J2 compensation delta. It applies to Cartesian targets and referenced J1 jogs; set enable=0 to disable. Verify carefully at low speed. Re-home after changing calibration.",
                  foreground="#8a4b00", wraplength=970).grid(row=5, column=0, columnspan=11, sticky="w", padx=3, pady=(3, 0))

    def _update_cart_scrollregion(self, _event: tk.Event) -> None:
        canvas = self.cart_scroll_canvas
        canvas.itemconfigure(
            self.cart_scroll_window,
            width=max(canvas.winfo_width(), self.cart_scroll_content.winfo_reqwidth()),
        )
        canvas.configure(scrollregion=canvas.bbox("all"))

    def _scroll_cart_with_wheel(self, event: tk.Event) -> None:
        if self.pages.select() != str(self.cart_tab):
            return
        widget = self.winfo_containing(event.x_root, event.y_root)
        while widget is not None and widget is not self.cart_scroll_canvas:
            widget = widget.master
        if widget is self.cart_scroll_canvas:
            self.cart_scroll_canvas.yview_scroll(-int(event.delta / 120), "units")

    def _build_home_speed_tab(self) -> None:
        settings = ttk.LabelFrame(
            self.home_speed_tab,
            text="MKS internal homing speed (HmSpeed, motor RPM)",
            padding=12,
        )
        settings.pack(fill="x", anchor="n")
        ttk.Label(
            settings,
            text=(
                "Set a separate home-seek speed for each MKS drive. Before HOME or HOME + OFFSET, "
                "the app writes these values to the selected drives while preserving their current "
                "trigger polarity, home direction, and EndLimit setting. This does not change Jog/Move speed."
            ),
            wraplength=850,
            justify="left",
        ).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 12))
        for axis, key in enumerate(("home_speed_j1_rpm", "home_speed_j2_rpm", "home_speed_j3_rpm")):
            ttk.Label(settings, text=f"MKS unit {axis + 1} home speed").grid(
                row=axis + 1, column=0, sticky="w", padx=(0, 12), pady=5
            )
            ttk.Spinbox(
                settings,
                textvariable=self.home_speed_vars[key],
                from_=1,
                to=3000,
                increment=1,
                width=10,
            ).grid(row=axis + 1, column=1, sticky="w", pady=5)
            ttk.Label(settings, text="RPM").grid(row=axis + 1, column=2, sticky="w", padx=8)
        home_speed_actions = ttk.Frame(settings)
        home_speed_actions.grid(row=4, column=0, columnspan=4, sticky="w", pady=(12, 4))
        ttk.Button(
            home_speed_actions, text="Save profile on this PC", command=self._save_home_speed_profile
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            home_speed_actions,
            text="Write HmSpeed to all 3 MKS (no movement)",
            command=self._apply_home_speed_profile_to_drives,
        ).pack(side="left")
        ttk.Label(
            settings,
            text=(
                "Range: 1–3000 RPM. Start low and verify direction/limit behavior with clear travel. "
                "Profile is saved on this PC; the MKS setting is applied and acknowledged immediately before each Home."
            ),
            foreground="#8a4b00",
            wraplength=850,
            justify="left",
        ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(5, 0))

    def _home_speeds(self) -> tuple[int, int, int]:
        values = tuple(
            self._bounded_int(var, f"MKS {axis + 1} home speed", 1, 3000)
            for axis, var in enumerate(self.home_speed_vars.values())
        )
        return values[0], values[1], values[2]

    def _apply_home_speed_profile_to_drives(self) -> None:
        self._start_home_with_config_check(CMD_SET_HOME_SPEED, 0x0007, apply_only=True)

    def _save_home_speed_profile(self, speeds: tuple[int, int, int] | None = None) -> bool:
        try:
            selected_speeds = speeds if speeds is not None else self._home_speeds()
            if not KINEMATICS_FILE.exists():
                data: dict[str, float | int] = {}
            else:
                loaded = json.loads(KINEMATICS_FILE.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("The local robot profile is not a JSON object.")
                data = loaded
            for key, value in zip(self.home_speed_vars, selected_speeds):
                data[key] = value
            KINEMATICS_FILE.write_text(
                json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            self._log(
                "Homing speed profile saved locally: "
                + ", ".join(f"MKS {axis + 1}={rpm} RPM" for axis, rpm in enumerate(selected_speeds))
            )
            if speeds is None:
                messagebox.showinfo("Profile saved", f"Homing speeds saved to {KINEMATICS_FILE.name}.")
            return True
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            messagebox.showerror("Could not save homing speeds", str(exc))
            return False

    def _apply_kinematics(self) -> None:
        try:
            params = self._kinematics()
            for key, value in zip(self.home_speed_vars, self._home_speeds()):
                params[key] = value
            signature = self._calibration_key()
            calibration_changed = signature != self._calibration_signature
            KINEMATICS_FILE.write_text(
                json.dumps(params, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            if calibration_changed:
                self.referenced_mask = 0
                self.cart_status_var.set("Calibration changed: run HOME + OFFSET before commanding IK/jog again.")
            self._calibration_signature = signature
            self._applied_values = {key: var.get() for key, var in self.kin_vars.items()}
            self.ik_solution = None
            self.cart_solution_var.set("Parameters saved. Solve a target again.")
            self._update_cart_actual()
            self._draw_robot_preview()
            self._log(f"Kinematics saved to {KINEMATICS_FILE.name}; reference mask cleared={calibration_changed}.")
        except (ValueError, OSError) as exc:
            messagebox.showerror("Invalid robot parameters", str(exc))

    def _require_applied_parameters(self) -> bool:
        if any(var.get() != self._applied_values.get(key) for key, var in self.kin_vars.items()):
            messagebox.showwarning(
                "Apply parameters first",
                "Robot parameters have unsaved edits. Click Apply + Save parameters first. "
                "Changing encoder calibration clears the reference state; run HOME + OFFSET again before moving.",
            )
            return False
        return True

    def _joint_counts_per_degree(self, axis: int, p: dict[str, float | int]) -> float:
        gear = float(p["gear_j1"] if axis == 0 else p["gear_j2"])
        return float(p["motor_counts_rev"]) * gear / 360.0

    @staticmethod
    def _j2_compensation_counts(j1_delta_counts: int, p: dict[str, float | int]) -> int:
        """Return raw MKS J2 counts coupled to a raw J1 encoder displacement."""
        if not int(p["j2_comp_enable"]):
            return 0
        ratio = int(p["j2_comp_counts"]) / int(p["j2_comp_j1_ref_counts"])
        return round(j1_delta_counts * ratio)

    def _joint_targets_from_angles(
        self, q1_deg: float, q2_deg: float, p: dict[str, float | int]
    ) -> tuple[int, int]:
        """Map desired joint angles to actuator counts, including belt compensation."""
        j1 = round(
            int(p["zero_j1"])
            + q1_deg * self._joint_counts_per_degree(0, p) * int(p["j1_count_sign"])
        )
        j2_nominal = round(
            int(p["zero_j2"])
            + q2_deg * self._joint_counts_per_degree(1, p) * int(p["j2_count_sign"])
        )
        j2 = j2_nominal + self._j2_compensation_counts(j1 - int(p["zero_j1"]), p)
        return j1, j2

    @staticmethod
    def _fk_xy(q1_deg: float, q2_deg: float, l1_cm: float, l2_cm: float) -> tuple[float, float]:
        q1 = math.radians(q1_deg)
        q12 = math.radians(q1_deg + q2_deg)
        return -l1_cm * math.cos(q1) - l2_cm * math.cos(q12), l1_cm * math.sin(q1) + l2_cm * math.sin(q12)

    def _actual_joint_angles(self, p: dict[str, float | int]) -> tuple[float, float] | None:
        if self.referenced_mask & 0x03 != 0x03:
            return None
        return self._point_angles(tuple(self.actual), p)

    def _update_cart_actual(self) -> None:
        if not hasattr(self, "robot_canvas"):
            return
        try:
            p = self._kinematics()
            angles = self._actual_joint_angles(p)
            if angles is None:
                self.cart_actual_var.set(
                    f"Actual counts: J1={self.actual[0]:,}, J2={self.actual[1]:,}, Z={self.actual[2]:,} • reference mask=0x{self.referenced_mask:02X}"
                )
                self._draw_robot_preview()
                return
            x, y = self._fk_xy(*angles, float(p["l1_cm"]), float(p["l2_cm"]))
            z_text = "unreferenced"
            if self.referenced_mask & 0x04:
                counts_per_mm = float(p["motor_counts_rev"]) * float(p["z_gear"]) / float(p["z_pitch_mm"])
                z_mm = (self.actual[2] - int(p["z_zero_count"])) / counts_per_mm * int(p["z_count_sign"])
                z_text = f"{z_mm:.2f} mm"
            self.cart_actual_var.set(f"Actual: J1={angles[0]:+.2f}°, J2={angles[1]:+.2f}° • X={x:.2f}, Y={y:.2f} cm • Z={z_text}")
            if self.ik_solution is None:
                self.preview_angles = angles
            self._draw_robot_preview(current_angles=angles)
        except ValueError as exc:
            self.cart_actual_var.set(f"Parameter error: {exc}")

    def _ik_candidates(self, x_cm: float, y_cm: float, p: dict[str, float | int]) -> list[tuple[float, float]]:
        l1, l2 = float(p["l1_cm"]), float(p["l2_cm"])
        u, v = -x_cm, y_cm
        cosine = (u * u + v * v - l1 * l1 - l2 * l2) / (2.0 * l1 * l2)
        if cosine < -1.0 - 1e-9 or cosine > 1.0 + 1e-9:
            return []
        if abs(cosine - 1.0) < 1e-12:
            cosine = 1.0
        elif abs(cosine + 1.0) < 1e-12:
            cosine = -1.0
        cosine = min(1.0, max(-1.0, cosine))
        elbow = math.acos(cosine)
        candidates: list[tuple[float, float]] = []
        for q2_rad in (elbow, -elbow):
            q1_rad = math.atan2(v, u) - math.atan2(l2 * math.sin(q2_rad), l1 + l2 * math.cos(q2_rad))
            q2_deg = math.degrees(q2_rad)
            for turn in (-2, -1, 0, 1, 2):
                q1_deg = math.degrees(q1_rad) + 360.0 * turn
                if (float(p["j1_min_deg"]) - 1e-8 <= q1_deg <= float(p["j1_max_deg"]) + 1e-8 and
                        float(p["j2_min_deg"]) - 1e-8 <= q2_deg <= float(p["j2_max_deg"]) + 1e-8):
                    if not any(abs(q1_deg - old[0]) < 1e-7 and abs(q2_deg - old[1]) < 1e-7 for old in candidates):
                        candidates.append((q1_deg, q2_deg))
        return candidates

    def _solve_cartesian(self) -> None:
        try:
            p = self._kinematics()
            x, y = float(self.xy_x_var.get().strip()), float(self.xy_y_var.get().strip())
            if not math.isfinite(x) or not math.isfinite(y):
                raise ValueError("X and Y must be finite values")
            candidates = self._ik_candidates(x, y, p)
            if not candidates:
                reach = float(p["l1_cm"]) + float(p["l2_cm"])
                self.ik_solution = None
                self.cart_solution_var.set(f"Unreachable or outside joint limits (max reach {reach:.3f} cm).")
                self.cart_status_var.set("No allowed IK branch for this XY point. Check the workspace and angle guard rails.")
                self._draw_robot_preview()
                return
            branch = self.branch_var.get()
            if branch.startswith("Elbow +"):
                candidates = [candidate for candidate in candidates if candidate[1] >= -1e-7]
            elif branch.startswith("Elbow −"):
                candidates = [candidate for candidate in candidates if candidate[1] <= 1e-7]
            if not candidates:
                raise ValueError("The selected elbow branch is outside the configured joint limits")
            current = self._actual_joint_angles(p)
            if current is None:
                current = (0.0, 0.0)
            q1, q2 = min(candidates, key=lambda q: abs(q[0] - current[0]) + abs(q[1] - current[1]))
            raw1, raw2 = self._joint_targets_from_angles(q1, q2, p)
            comp = self._j2_compensation_counts(raw1 - int(p["zero_j1"]), p)
            self.ik_solution = (q1, q2)
            self.preview_angles = (q1, q2)
            self.cart_solution_var.set(
                f"J1={q1:+.3f}° → {raw1:+,} counts\n"
                f"J2={q2:+.3f}° → {raw2:+,} counts (comp {comp:+,})\n"
                f"{branch} • within software limits"
            )
            self.cart_status_var.set("Preview ready. No motor command was sent.")
            self._draw_robot_preview()
        except (ValueError, OverflowError) as exc:
            self.ik_solution = None
            self.cart_solution_var.set("No valid solution.")
            self.cart_status_var.set(str(exc))

    def _draw_robot_preview(self, current_angles: tuple[float, float] | None = None) -> None:
        canvas = getattr(self, "robot_canvas", None)
        if canvas is None:
            return
        width = max(canvas.winfo_width(), 400)
        height = max(canvas.winfo_height(), 280)
        canvas.delete("all")
        try:
            p = self._kinematics()
            l1, l2 = float(p["l1_cm"]), float(p["l2_cm"])
            reach = l1 + l2
            scale = min((width - 90) / (2.0 * reach), (height - 80) / (2.0 * reach))
            cx, cy = width / 2.0, height / 2.0
            px = lambda x: cx + x * scale
            py = lambda y: cy - y * scale
            canvas.create_line(30, cy, width - 20, cy, fill="#bdc7d0", dash=(3, 4))
            canvas.create_line(cx, 18, cx, height - 20, fill="#bdc7d0", dash=(3, 4))
            canvas.create_oval(px(-reach), py(reach), px(reach), py(-reach), outline="#d2dce5", dash=(3, 4))
            canvas.create_text(cx + 6, 14, text="Y+", anchor="w", fill="#596b78")
            canvas.create_text(width - 23, cy - 8, text="X+", anchor="e", fill="#596b78")
            # J1 soft-limit rays from the -X zero pose.
            for key, color in (("j1_min_deg", "#71a889"), ("j1_max_deg", "#71a889")):
                q1 = math.radians(float(p[key]))
                gx, gy = -reach * math.cos(q1), reach * math.sin(q1)
                canvas.create_line(cx, cy, px(gx), py(gy), fill=color, dash=(5, 4), width=1)
            canvas.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill="#293b4a", outline="")
            if current_angles is not None:
                self._draw_arm(canvas, current_angles, l1, l2, px, py, color="#93a1ad", width=5, tag="current")
            angles = self.preview_angles or current_angles
            if angles is not None:
                self._draw_arm(canvas, angles, l1, l2, px, py, color="#0878c9", width=4, tag="preview")
                x, y = self._fk_xy(*angles, l1, l2)
                canvas.create_oval(px(x) - 5, py(y) - 5, px(x) + 5, py(y) + 5, fill="#ee8a22", outline="white", width=1)
            canvas.create_text(10, height - 10, text="Dashed green: J1 software limits • blue: preview • gray: measured pose",
                               anchor="w", fill="#596b78")
        except (ValueError, ZeroDivisionError):
            canvas.create_text(width / 2, height / 2, text="Correct the robot parameters, then Apply + Save", fill="#a33")

    @staticmethod
    def _draw_arm(canvas: tk.Canvas, angles: tuple[float, float], l1: float, l2: float,
                  px, py, color: str, width: int, tag: str) -> None:
        q1, q2 = angles
        x1, y1 = -l1 * math.cos(math.radians(q1)), l1 * math.sin(math.radians(q1))
        x2, y2 = x1 - l2 * math.cos(math.radians(q1 + q2)), y1 + l2 * math.sin(math.radians(q1 + q2))
        # Canvas center is the base; use its center from the coordinate transform.
        base_x, base_y = px(0.0), py(0.0)
        elbow_x, elbow_y = px(x1), py(y1)
        end_x, end_y = px(x2), py(y2)
        canvas.create_line(base_x, base_y, elbow_x, elbow_y, fill=color, width=width, capstyle="round", tags=tag)
        canvas.create_line(elbow_x, elbow_y, end_x, end_y, fill=color, width=width, capstyle="round", tags=tag)
        joint_r = 5 if tag == "preview" else 4
        for x, y in ((elbow_x, elbow_y), (end_x, end_y)):
            canvas.create_oval(x - joint_r, y - joint_r, x + joint_r, y + joint_r,
                               fill=color, outline="white", width=1, tags=tag)

    def _animate_preview(self) -> None:
        if self.ik_solution is None:
            self._solve_cartesian()
        if self.ik_solution is None:
            return
        if self.preview_job:
            try:
                self.after_cancel(self.preview_job)
            except tk.TclError:
                pass
        p = self._kinematics()
        self.preview_from = self._actual_joint_angles(p) or (0.0, 0.0)
        self.preview_to = self.ik_solution
        self.preview_started = time.monotonic()
        self.cart_status_var.set("Simulating the joint path on screen only — no Modbus command is sent.")
        self._animate_preview_frame()

    def _animate_preview_frame(self) -> None:
        elapsed = min(1.0, (time.monotonic() - self.preview_started) / 1.2)
        # Smoothstep interpolation is visual only; there is no collision check.
        amount = elapsed * elapsed * (3.0 - 2.0 * elapsed)
        self.preview_angles = tuple(
            start + (end - start) * amount
            for start, end in zip(self.preview_from, self.preview_to)
        )
        p = self._kinematics()
        self._draw_robot_preview(current_angles=self._actual_joint_angles(p))
        if elapsed < 1.0:
            self.preview_job = self.after(20, self._animate_preview_frame)
        else:
            self.preview_job = None
            self.cart_status_var.set("Simulation preview finished; motors were not commanded.")

    def _log(self, message: str) -> None:
        self.log_text.configure(state="normal")
        now = time.time()
        stamp = f"{time.strftime('%H:%M:%S', time.localtime(now))}.{int((now % 1.0) * 1000):03d}"
        self.log_text.insert("end", f"{stamp}  {message}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _askyesno_logged(self, title: str, message: str) -> bool:
        started = time.monotonic()
        self._log(f"[GUI-DIALOG] OPEN title={title!r}")
        try:
            answer = messagebox.askyesno(title, message)
        finally:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            risk = "; near or over the 250 ms PLC heartbeat budget" if elapsed_ms >= 200.0 else ""
            self._log(
                f"[GUI-DIALOG] CLOSE title={title!r} elapsed={elapsed_ms:.1f}ms "
                f"answer={'yes' if 'answer' in locals() and answer else 'no'}{risk}"
            )
        return answer

    def _copy_log(self) -> None:
        contents = self.log_text.get("1.0", "end-1c")
        try:
            self.clipboard_clear()
            self.clipboard_append(contents)
            self.update_idletasks()
            self.summary_var.set("Full log copied to clipboard.")
        except tk.TclError as exc:
            self._log(f"CLIPBOARD ERROR: {exc}")
            messagebox.showerror("Copy log failed", str(exc))

    def _connect(self) -> None:
        try:
            host = self.host_var.get().strip()
            port, unit = int(self.port_var.get()), int(self.unit_var.get())
            if not 1 <= port <= 65535 or not 1 <= unit <= 247:
                raise ValueError("Port must be 1..65535 and Unit ID 1..247")
            self.mb.connect(host, port, unit)
            self._diag_last_timer_poll = 0.0
            self._diag_last_command_watch = 0.0
            self.last_input_registers = None
            self._diag_last_successful_poll = 0.0
            self.command_min_poll_at = 0.0
            # RTU diagnostic counters are 16-bit values and may reset if the
            # gateway reboots while this client is disconnected. Start a new
            # comparison epoch so reconnects cannot produce misleading deltas.
            self.previous_online_mask = None
            self.previous_rtu_diagnostics = None
            self.referenced_mask = 0
            self.release_state_known_mask = 0
            self.released_mask = 0
            self._clear_io_display()
            self.connection_var.set(f"Connected {host}:{port}, Unit {unit}")
            self._log(f"Connected; FC04 IR96..119 read succeeded (Unit {unit}).")
            self.sequence = self.mb.read_registers(FC_READ_HOLDING, HR_BASE, HR_WORDS)[0]
            try:
                local = self.mb.sock.getsockname() if self.mb.sock else "closed"
                peer = self.mb.sock.getpeername() if self.mb.sock else "closed"
            except OSError:
                local, peer = "unknown", "unknown"
            self._log(
                f"[GUI-NET] local={local} peer={peer} timeout={self.mb.timeout:.1f}s; "
                f"timer poll={POLL_INTERVAL_MS}ms; each cycle reads FC04+FC03(8); "
                "command watcher uses the latest poll snapshot (no extra network reads)"
            )
            self._poll_once(source="connect")
            self._schedule_poll()
        except Exception as exc:
            self.mb.close()
            self.connection_var.set("Connection failed")
            self._log(f"CONNECT ERROR: {exc}")
            messagebox.showerror("Modbus TCP connection failed", str(exc))

    def _disconnect(self) -> None:
        if self.teach_capture_job:
            self.after_cancel(self.teach_capture_job)
            self.teach_capture_job = None
        self.teach_release_armed = None
        self.teach_delete_armed = None
        if self.poll_job:
            self.after_cancel(self.poll_job)
            self.poll_job = None
        self._cancel_command_watch()
        self.mb.close()
        self._diag_last_timer_poll = 0.0
        self._diag_last_command_watch = 0.0
        self.busy_command = False
        self.active_sequence = None
        self.active_command = None
        self.active_axis_mask = 0
        self.last_input_registers = None
        self._diag_last_successful_poll = 0.0
        self.command_min_poll_at = 0.0
        self.pending_home = None
        self.referenced_mask = 0
        self.release_state_known_mask = 0
        self.released_mask = 0
        self._clear_io_display()
        self.connection_var.set("Disconnected")
        self._update_cart_actual()
        self._update_teach_feedback()
        self._log("Disconnected.")

    def _cancel_command_watch(self) -> None:
        if self.command_watch_job:
            try:
                self.after_cancel(self.command_watch_job)
            except tk.TclError:
                pass
            self.command_watch_job = None

    def _schedule_poll(self) -> None:
        if self.mb.sock is not None:
            self._diag_next_poll_due = time.monotonic() + POLL_INTERVAL_MS / 1000.0
            self.poll_job = self.after(POLL_INTERVAL_MS, self._poll_timer)

    def _poll_timer(self) -> None:
        self.poll_job = None
        now = time.monotonic()
        if self._diag_last_timer_poll:
            gap_ms = (now - self._diag_last_timer_poll) * 1000.0
            self._diag_poll_window_max_gap_ms = max(self._diag_poll_window_max_gap_ms, gap_ms)
            due = getattr(self, "_diag_next_poll_due", now)
            late_ms = max(0.0, (now - due) * 1000.0)
            self._diag_poll_window_max_late_ms = max(self._diag_poll_window_max_late_ms, late_ms)
            if gap_ms >= 150.0 or late_ms >= 50.0:
                self._log(
                    f"[GUI-POLL-GAP] timer_gap={gap_ms:.1f}ms late_by={late_ms:.1f}ms "
                    f"last_req=({self.mb.last_request_summary})"
                )
        self._diag_last_timer_poll = now
        self._poll_once(source="timer")
        self._schedule_poll()

    def _poll_once(self, source: str = "manual") -> None:
        if self.mb.sock is None:
            return
        started = time.monotonic()
        self._diag_poll_window_count += 1
        try:
            regs = self.mb.read_registers(FC_READ_INPUT, IR_BASE, IR_WORDS)
            status_words = self.mb.read_registers(
                FC_READ_HOLDING, HR_HOME_CONFIG_BASE, HR_STATUS_WORDS
            )
            home = status_words[:4]
            scan_regs = status_words[4:]
            self._update_baud_scan(scan_regs)
            (self.home_direction_mask, self.home_config_valid_mask,
             self.home_end_limit_mask, self.home_no_limit_mask) = home
            self.actual = [signed32(regs[4], regs[5]), signed32(regs[6], regs[7]), signed32(regs[8], regs[9])]
            accepted, state, fault, online = regs[0:4]
            self.last_input_registers = regs
            self._diag_last_successful_poll = time.monotonic()
            self.online_mask = online & 0x07
            self.motion_state = state
            self.motion_fault = fault
            rtu_diagnostics = tuple(regs[18:22])
            if self.previous_online_mask is None:
                self._log(
                    f"ONLINE MASK initial 0x{online:02X}; "
                    f"RTU req/ok={rtu_diagnostics[0]}/{rtu_diagnostics[1]}, "
                    f"empty/invalid={rtu_diagnostics[2]}/{rtu_diagnostics[3]}"
                )
            elif online != self.previous_online_mask:
                dropped = self.previous_online_mask & ~online & 0x07
                recovered = online & ~self.previous_online_mask & 0x07
                axis_names = ("Unit 1", "Unit 2", "Unit 3")
                dropped_names = ", ".join(
                    name for axis, name in enumerate(axis_names)
                    if dropped & (1 << axis)
                ) or "none"
                recovered_names = ", ".join(
                    name for axis, name in enumerate(axis_names)
                    if recovered & (1 << axis)
                ) or "none"
                if self.previous_rtu_diagnostics is not None:
                    deltas = tuple(
                        (current - previous) & 0xFFFF
                        for current, previous in zip(
                            rtu_diagnostics, self.previous_rtu_diagnostics
                        )
                    )
                    delta_text = (
                        f"since previous poll: req/ok=+{deltas[0]}/+{deltas[1]}, "
                        f"empty/invalid=+{deltas[2]}/+{deltas[3]}; "
                    )
                else:
                    delta_text = ""
                self._log(
                    f"ONLINE MASK 0x{self.previous_online_mask:02X} -> 0x{online:02X}; "
                    f"dropped={dropped_names}, recovered={recovered_names}; "
                    f"{delta_text}total RTU req/ok={rtu_diagnostics[0]}/{rtu_diagnostics[1]}, "
                    f"empty/invalid={rtu_diagnostics[2]}/{rtu_diagnostics[3]}"
                )
            self.previous_online_mask = online
            self.previous_rtu_diagnostics = rtu_diagnostics
            self._update_teach_feedback()
            self.status_values[0].set(str(accepted))
            self.status_values[1].set(f"{STATE_NAMES.get(state, 'UNKNOWN')} ({state})")
            self.status_values[2].set(FAULT_NAMES.get(fault, str(fault)))
            self.status_values[3].set(f"0x{online:04X}")
            self.status_values[4].set(f"{regs[18]} / {regs[19]}")
            self.status_values[5].set(f"{regs[20]} / {regs[21]}")
            self.status_values[6].set(f"{regs[22]} / {regs[23]}")
            for axis in range(3):
                self.axis_actual_labels[axis].set(
                    f"Position: {self.actual[axis]} | Drive status: {regs[10 + axis]} | Speed: {self._s16(regs[13 + axis])} RPM"
                )
                bit = 1 << axis
                if self.home_config_valid_mask & bit:
                    direction = "CCW" if self.home_direction_mask & bit else "CW"
                    mode = "NO-LIMIT (obstruction)" if self.home_no_limit_mask & bit else "limit switch"
                    limit = "EndLimit enabled" if self.home_end_limit_mask & bit else "EndLimit off"
                    self.home_info_labels[axis].set(f"HmDir: {direction} (motor) | {mode} | {limit}")
                else:
                    self.home_info_labels[axis].set("MKS home config: not checked")
            self._update_cart_actual()
            self._poll_io_phase()
            if fault:
                self.summary_var.set(f"PSoC reports motion fault {fault}: {FAULT_NAMES.get(fault, 'unknown')}")
            elif state == 4:
                self.summary_var.set("Coordinator is in FAULT; read RTU counters/result and inspect log.")
        except Exception as exc:
            self._log(
                f"POLL ERROR: {exc}; last_req=({self.mb.last_request_summary}); "
                f"requests={self.mb.request_count}, failures={self.mb.request_failures}"
            )
            self.connection_var.set("Connection lost")
            self.mb.close()
            self.referenced_mask = 0
            self.online_mask = 0
            self.release_state_known_mask = 0
            self.released_mask = 0
            self._clear_io_display()
            self._update_cart_actual()
            self._update_teach_feedback()
        finally:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            self._diag_poll_window_max_cycle_ms = max(
                self._diag_poll_window_max_cycle_ms, elapsed_ms
            )
            if elapsed_ms >= 60.0:
                self._log(f"[GUI-POLL-SLOW] source={source} cycle={elapsed_ms:.1f}ms")
            now = time.monotonic()
            if now - self._diag_poll_window_started >= 5.0:
                self._log(
                    f"[GUI-POLL-SUMMARY] window=5s cycles={self._diag_poll_window_count} "
                    f"timer_gap_max={self._diag_poll_window_max_gap_ms:.1f}ms "
                    f"timer_late_max={self._diag_poll_window_max_late_ms:.1f}ms "
                    f"cycle_max={self._diag_poll_window_max_cycle_ms:.1f}ms "
                    f"req_total={self.mb.request_count} req_fail={self.mb.request_failures} "
                    f"req_max={self.mb.max_request_summary}"
                )
                self._diag_poll_window_started = now
                self._diag_poll_window_count = 0
                self._diag_poll_window_max_gap_ms = 0.0
                self._diag_poll_window_max_cycle_ms = 0.0
                self._diag_poll_window_max_late_ms = 0.0

    @staticmethod
    def _s16(value: int) -> int:
        return value - 0x10000 if value & 0x8000 else value

    def _next_sequence(self) -> int:
        if self.mb.sock is None:
            raise ConnectionError("Connect first")
        current = self.mb.read_registers(FC_READ_HOLDING, HR_BASE, HR_WORDS)[0]
        self.sequence = (current + 1) & 0xFFFF
        if self.sequence == 0:
            self.sequence = 1
        return self.sequence

    def _send_command(
        self,
        command: int,
        axis_mask: int,
        target: tuple[int, int, int] | None = None,
        axis_speeds: tuple[int, int, int] | None = None,
    ) -> None:
        if self.mb.sock is None:
            messagebox.showwarning("Not connected", "Connect to the PSoC first.")
            return
        if self.busy_command and command != CMD_STOP:
            messagebox.showwarning(
                "Motion command in progress",
                "Wait for the current command to finish. STOP ALL is available while moving.",
            )
            return
        if command not in (CMD_STOP, CMD_RESET_FAULT) and self.motion_state in (1, 2, 5):
            messagebox.showwarning(
                "PSoC is busy",
                f"PSoC state is {STATE_NAMES.get(self.motion_state, self.motion_state)}. Wait for DONE before issuing another command.",
            )
            return
        if self.motion_state == 4 and command not in (CMD_STOP, CMD_RESET_FAULT):
            messagebox.showwarning("PSoC fault", "Press RESET FAULT and confirm the fault clears before moving.")
            return
        if command in (CMD_MOVE, CMD_HOME, CMD_HOME_OFFSET) and (self.released_mask or self.teach_hold_required):
            messagebox.showwarning(
                "Drive released",
                "One or more axes are released for hand guiding. Press HOLD ALL and wait for DONE before commanding motion.",
            )
            return
        if command in (CMD_MOVE, CMD_HOME, CMD_HOME_OFFSET, CMD_SET_HOME_SPEED) and (self.online_mask & axis_mask) != axis_mask:
            missing = axis_mask & ~self.online_mask
            messagebox.showwarning("Axis offline", f"Selected axis mask 0x{axis_mask:02X} is not fully online; missing mask 0x{missing:02X}. Refresh/check RS-485 before moving.")
            return
        if command in (CMD_HOME, CMD_HOME_OFFSET, CMD_SET_HOME_SPEED):
            if command == CMD_HOME and axis_mask not in (1, 2, 4):
                messagebox.showwarning("Single-axis HOME only", "Plain HOME is intentionally limited to one axis. Use HOME + OFFSET ALL 3 for the coordinated routine.")
                return
            if axis_mask == 0 or (self.home_config_valid_mask & axis_mask) != axis_mask:
                messagebox.showwarning("Home config not verified", "The automatic Home precheck has not verified every selected drive. Try the Home command again; it reads the settings first.")
                return
            if self.home_no_limit_mask & axis_mask:
                messagebox.showerror("Home blocked", "At least one selected MKS is configured for noLimit homing, which drives against an obstruction. Change it to limit-switch homing before using HOME.")
                return
        if command in (CMD_STOP, CMD_RESET_FAULT):
            # An intervening stop/reset cancels an automatic config-read → home chain.
            self.pending_home = None
        try:
            sequence = self._next_sequence()
            words = [0] * HR_WORDS
            words[0] = sequence
            words[1] = command
            if command == CMD_SET_HOME_SPEED:
                # HR99/acceleration are not the MKS HmSpeed fields; the actual
                # per-axis values travel in HR109..HR111 for command 11.
                words[2] = 0
                speed = 1
            else:
                words[2] = self._bounded_int(self.accel_var, "Acceleration", 0, 255)
                speed = self._bounded_int(self.speed_var, "Speed RPM", 1, 3000)
            words[3] = speed
            timeout = None
            if target is not None:
                for axis, position in enumerate(target):
                    put_s32(words, 4 + 2 * axis, position)
                timeout = self._bounded_int(self.timeout_var, "Timeout ms", 1, 0xFFFFFFFF)
                words[10], words[11] = (timeout >> 16) & 0xFFFF, timeout & 0xFFFF
                if command == CMD_MOVE and axis_speeds is not None:
                    if len(axis_speeds) != 3 or any(not 1 <= rpm <= 3000 for rpm in axis_speeds):
                        raise ValueError("Each axis RPM must be 1..3000")
                    words[13:16] = list(axis_speeds)
                else:
                    words[13:16] = [speed, speed, speed]
            elif command in (CMD_HOME, CMD_HOME_OFFSET):
                timeout = self._bounded_int(self.timeout_var, "Timeout ms", 1, 0xFFFFFFFF)
                words[10], words[11] = (timeout >> 16) & 0xFFFF, timeout & 0xFFFF
            elif command == CMD_SET_HOME_SPEED:
                if axis_speeds is None:
                    raise ValueError("Per-axis HmSpeed values are required before setting MKS homing speed.")
                words[13:16] = list(axis_speeds)
            words[12] = axis_mask
            if command == CMD_SET_HOME_SPEED and axis_speeds is not None:
                payload_note = f"HmSpeed={axis_speeds} RPM (MKS FC16 register 0x0090)"
            else:
                payload_note = f"targets={target} axis_rpm={tuple(words[13:16])}"
            self._log(f"TX FC16 HR96..111: seq={sequence} cmd={command} mask=0x{axis_mask:04X} {payload_note}")
            if command == CMD_DISABLE:
                # A lost TCP reply does not prove the drive stayed enabled.
                # Keep motion locked out until HOLD ALL is acknowledged.
                self.teach_hold_required = True
                self._update_teach_feedback()
            self.mb.write_registers(HR_BASE, words)
            self._log("RX FC16 write echo OK. Polling for PSoC accepted sequence and RTU result...")
            if command == CMD_STOP:
                self._cancel_command_watch()
            self.busy_command = True
            self.command_wait_warning_logged = False
            self.active_sequence = sequence
            self.active_command = command
            self.active_axis_mask = axis_mask
            # The command watcher consumes snapshots from the normal polling
            # loop. Ignore any snapshot taken before this write was accepted.
            self.command_min_poll_at = time.monotonic()
            self.summary_var.set(f"Sent sequence {sequence}; waiting for PSoC/MKS result…")
            wait_seconds = timeout / 1000.0 + 2.0 if timeout is not None else 6.0
            deadline = time.monotonic() + wait_seconds
            self.command_watch_job = self.after(
                100, lambda: self._watch_command(sequence, deadline)
            )
        except Exception as exc:
            self._log(f"COMMAND ERROR: {exc}")
            messagebox.showerror("Command failed", str(exc))

    def _watch_command(self, sequence: int, deadline: float) -> None:
        self.command_watch_job = None
        watch_now = time.monotonic()
        if self._diag_last_command_watch:
            watch_gap_ms = (watch_now - self._diag_last_command_watch) * 1000.0
            if watch_gap_ms >= 200.0:
                self._log(
                    f"[GUI-CMD-SNAPSHOT-GAP] command_seq={sequence} "
                    f"callback_gap={watch_gap_ms:.1f}ms "
                    f"poll_snapshot_age={(watch_now - self._diag_last_successful_poll) * 1000.0:.1f}ms"
                )
        self._diag_last_command_watch = watch_now
        if sequence != self.active_sequence:
            return
        if self.mb.sock is None:
            self.busy_command = False
            self.active_sequence = None
            self.active_command = None
            return
        try:
            regs = self.last_input_registers
            if (regs is None or
                    self._diag_last_successful_poll < self.command_min_poll_at):
                # The regular poll is already scheduled; waiting for its next
                # snapshot avoids a second competing poller on the same socket.
                self.command_watch_job = self.after(
                    50, lambda: self._watch_command(sequence, deadline)
                )
                return
            accepted, state, fault = regs[0], regs[1], regs[2]
            diag = f"accepted={accepted}, state={STATE_NAMES.get(state, state)}, fault={fault}, RTU req/ok={regs[18]}/{regs[19]}, empty/invalid={regs[20]}/{regs[21]}, last RX/result={regs[22]}/{regs[23]}"
            if state == 4 or fault:
                prefix = "PSoC command fault" if accepted == sequence else "PSoC fault before accepting command"
                self._log(f"{prefix} seq {sequence}; {diag}")
                self.summary_var.set(f"{prefix}: {FAULT_NAMES.get(fault, str(fault))}. Press RESET FAULT before another move.")
                if self.active_command in (CMD_HOME, CMD_HOME_OFFSET):
                    self.referenced_mask &= ~self.active_axis_mask
                    self._update_cart_actual()
                if self.active_command in (CMD_ENABLE, CMD_DISABLE, CMD_STOP, CMD_RESET_FAULT):
                    self.release_state_known_mask &= ~self.active_axis_mask
                    self.released_mask &= ~self.active_axis_mask
                    self._update_teach_feedback()
                self.busy_command = False
                if self.active_command == CMD_READ_HOME_CONFIG and self.pending_home is not None:
                    self._log("Automatic home precheck aborted: MKS configuration read failed.")
                    self.pending_home = None
                elif self.active_command == CMD_SET_HOME_SPEED and self.pending_home is not None:
                    self._log("Home cancelled: MKS did not acknowledge the HmSpeed register write; no Home command sent.")
                    self.pending_home = None
                self.active_sequence = None
                self.active_command = None
                self.active_axis_mask = 0
                return
            if accepted == sequence and (state == 3 or (state == 0 and self.active_command == CMD_RESET_FAULT)):
                completed_command = self.active_command
                completed_mask = self.active_axis_mask
                self._log(f"PSoC command COMPLETED sequence {sequence}; {diag}")
                self.summary_var.set(f"Command {sequence} completed; state {STATE_NAMES.get(state, state)}.")
                if self.active_command == CMD_HOME_OFFSET:
                    self.referenced_mask |= self.active_axis_mask
                    self.cart_status_var.set(f"Home + Offset confirmed for mask 0x{self.active_axis_mask:02X}; Cartesian moves are now referenced.")
                elif self.active_command == CMD_HOME:
                    self.referenced_mask &= ~self.active_axis_mask
                    self.cart_status_var.set("HOME completed without offset; run HOME + OFFSET before Cartesian moves.")
                if completed_command == CMD_DISABLE:
                    self.release_state_known_mask |= completed_mask
                    self.released_mask |= completed_mask
                    self.teach_hold_required = True
                    self.teach_status_var.set(f"Release acknowledged for mask 0x{completed_mask:02X}; guide the arm slowly.")
                elif completed_command == CMD_ENABLE:
                    self.release_state_known_mask |= completed_mask
                    self.released_mask &= ~completed_mask
                    if self.release_state_known_mask == 0x07 and self.released_mask == 0:
                        self.teach_hold_required = False
                    self.teach_status_var.set(f"Hold acknowledged for mask 0x{completed_mask:02X}.")
                elif completed_command in (CMD_STOP, CMD_RESET_FAULT):
                    self.release_state_known_mask = 0
                    self.released_mask = 0
                    self.teach_status_var.set("Drive enable state is unknown after stop/reset; use HOLD ALL before point replay.")
                self._update_teach_feedback()
                self._update_cart_actual()
                self.busy_command = False
                self.active_sequence = None
                self.active_command = None
                self.active_axis_mask = 0
                if completed_command == CMD_READ_HOME_CONFIG and self.pending_home is not None:
                    self._advance_home_precheck()
                elif completed_command == CMD_SET_HOME_SPEED and self.pending_home is not None:
                    pending = self.pending_home
                    if pending.get("phase") == "apply_speed":
                        home_command = int(pending["command"])
                        home_mask = int(pending["axis_mask"])
                        home_targets = pending["targets"]
                        home_speeds = pending["home_speeds"]
                        self.pending_home = None
                        speed_text = ", ".join(
                            f"MKS {axis + 1}={home_speeds[axis]} RPM"
                            for axis in range(3) if home_mask & (1 << axis)
                        )
                        self._log(f"MKS acknowledged HmSpeed write at 0x0090: {speed_text}; dispatching Home now.")
                        self._send_command(home_command, home_mask, home_targets)
                    elif pending.get("phase") == "apply_speed_only":
                        speeds = pending["home_speeds"]
                        mask = int(pending["axis_mask"])
                        speed_text = ", ".join(
                            f"MKS {axis + 1}={speeds[axis]} RPM"
                            for axis in range(3) if mask & (1 << axis)
                        )
                        self.pending_home = None
                        self._log(f"MKS acknowledged HmSpeed write at register 0x0090: {speed_text}; no motion was commanded.")
                        self.summary_var.set("Homing speeds written to the selected MKS drives; motors were not moved.")
                return
            if time.monotonic() >= deadline:
                if accepted == sequence:
                    if not self.command_wait_warning_logged:
                        self._log(
                            f"COMMAND EXCEEDED GUI WAIT seq {sequence}; {diag}. "
                            "Continuing to poll until PSoC reports DONE/FAULT."
                        )
                        self.summary_var.set(
                            "Command is still active beyond the expected wait; "
                            "continuing to monitor. Do not issue another move; STOP ALL remains available."
                        )
                        self.command_wait_warning_logged = True
                    # The firmware timeout is per motion phase. HOME + OFFSET can
                    # legitimately take longer than one timeout interval because
                    # it seeks the switch, primes the drive, then performs the offset.
                    # Do not abandon the watcher here: doing so leaves busy_command
                    # latched forever even after the PSoC reaches DONE.
                    self.command_watch_job = self.after(
                        1000, lambda: self._watch_command(sequence, float("inf"))
                    )
                else:
                    hr = self.mb.read_registers(FC_READ_HOLDING, HR_BASE, HR_WORDS)
                    self._log(f"TIMEOUT waiting for seq {sequence}; mailbox HR96={hr[0]}, HR97={hr[1]}, HR108={hr[12]}; {diag}")
                    self.summary_var.set(f"PSoC did not accept sequence {sequence}. Inspect mailbox and RTU diagnostics.")
                    self.busy_command = False
                    if self.active_command in (CMD_ENABLE, CMD_DISABLE):
                        self.release_state_known_mask &= ~self.active_axis_mask
                        self.released_mask &= ~self.active_axis_mask
                        self._update_teach_feedback()
                    if self.active_command in (CMD_READ_HOME_CONFIG, CMD_SET_HOME_SPEED):
                        self.pending_home = None
                    self.active_sequence = None
                    self.active_command = None
                    self.active_axis_mask = 0
                return
            if accepted == sequence:
                self.summary_var.set(f"PSoC accepted command {sequence}; still {STATE_NAMES.get(state, state)}…")
            self.command_watch_job = self.after(150, lambda: self._watch_command(sequence, deadline))
        except Exception as exc:
            self._log(
                f"WATCH ERROR: {exc}; last_req=({self.mb.last_request_summary}); "
                f"requests={self.mb.request_count}, failures={self.mb.request_failures}"
            )
            if self.active_command in (CMD_HOME, CMD_HOME_OFFSET):
                self.referenced_mask &= ~self.active_axis_mask
                self._update_cart_actual()
            if self.active_command in (CMD_ENABLE, CMD_DISABLE):
                self.release_state_known_mask &= ~self.active_axis_mask
                self.released_mask &= ~self.active_axis_mask
                self._update_teach_feedback()
            self.busy_command = False
            if self.active_command in (CMD_READ_HOME_CONFIG, CMD_SET_HOME_SPEED):
                self.pending_home = None
            self.active_sequence = None
            self.active_command = None
            self.active_axis_mask = 0

    def _send_simple(self, command: int, axis_mask: int) -> None:
        self._send_command(command, axis_mask)

    def _refresh_teach_table(self) -> None:
        selected = self.teach_table.selection()
        selected_name = selected[0] if selected else None
        for item in self.teach_table.get_children():
            self.teach_table.delete(item)
        for name, point in sorted(self.teach_points.items()):
            counts = point["counts"]
            replay = "Ready" if point.get("replay_ready", True) else "Draft"
            self.teach_table.insert(
                "", "end", iid=name,
                values=(name, *(f"{count:+,}" for count in counts), replay, point.get("captured_at", "")),
            )
        if selected_name in self.teach_points:
            self.teach_table.selection_set(selected_name)

    def _teach_point_selected(self, _event: tk.Event | None = None) -> None:
        selected = self.teach_table.selection()
        if selected:
            self.teach_name_var.set(selected[0])

    def _update_teach_feedback(self) -> None:
        states = []
        for axis in range(3):
            bit = 1 << axis
            if not self.release_state_known_mask & bit:
                state = "unknown"
            else:
                state = "RELEASED" if self.released_mask & bit else "HOLD requested"
            states.append(f"J{axis + 1}={self.actual[axis]:+,} ({state})")
        online = f"0x{self.online_mask:02X}" if self.mb.sock is not None else "disconnected"
        hold_note = "  |  HOLD ALL required before motion" if self.teach_hold_required else ""
        self.teach_feedback_var.set(f"Encoder: {'  |  '.join(states)}  |  online {online}{hold_note}")

    def _teach_set_enable(self, enabled: bool, axis_mask: int | None = None) -> None:
        if axis_mask is None:
            axis_mask = sum(1 << axis for axis, var in enumerate(self.teach_axis_vars) if var.get())
        if axis_mask == 0:
            self.teach_status_var.set("Select at least one axis.")
            return
        if self.mb.sock is None:
            self.teach_status_var.set("Connect to PSoC first.")
            return
        if self.busy_command:
            self.teach_status_var.set("Wait for the current command to complete.")
            return
        self._poll_once(source="teach-enable")
        regs = self.last_input_registers if self.mb.sock is not None else None
        if regs is None or regs[1] not in (0, 3) or regs[2] != 0:
            self.teach_status_var.set("PSoC must be IDLE/DONE without a fault before changing drive enable.")
            return
        if (regs[3] & axis_mask) != axis_mask:
            self.teach_status_var.set(f"Selected axes are not all online (mask 0x{regs[3] & 0x07:02X}).")
            return
        if not enabled and any(regs[10 + axis] != 1 for axis in range(3) if axis_mask & (1 << axis)):
            self.teach_status_var.set("Release blocked: selected drives have not reported stopped status.")
            return
        if not enabled:
            now = time.monotonic()
            if (self.teach_release_armed is None or self.teach_release_armed[0] != axis_mask or
                    now > self.teach_release_armed[1]):
                self.teach_release_armed = (axis_mask, now + 5.0)
                self.teach_status_var.set(
                    f"Support the arm first. Press RELEASE selected again within 5 seconds for mask 0x{axis_mask:02X}."
                )
                return
            self.teach_release_armed = None
        else:
            self.teach_release_armed = None
        self._log(f"TEACH {'HOLD' if enabled else 'RELEASE'} request: mask=0x{axis_mask:02X}")
        self._send_command(CMD_ENABLE if enabled else CMD_DISABLE, axis_mask)
        if self.busy_command:
            self.teach_status_var.set(
                f"Waiting for MKS {'enable' if enabled else 'disable'} acknowledgment for mask 0x{axis_mask:02X}."
            )

    def _teach_fresh_stopped_snapshot(self, require_drive_stopped: bool = True) -> tuple[int, int, int]:
        if self.mb.sock is None or self.busy_command:
            raise ValueError("Connect and wait for the current command to finish")
        self._poll_once(source="teach-point")
        regs = self.last_input_registers if self.mb.sock is not None else None
        if regs is None:
            raise ValueError("No fresh PSoC encoder snapshot")
        if regs[1] not in (0, 3) or regs[2] != 0 or (regs[3] & 0x07) != 0x07:
            raise ValueError("All three drives must be online and PSoC must be IDLE/DONE without a fault")
        if require_drive_stopped and any(regs[10 + axis] != 1 for axis in range(3)):
            raise ValueError("All three MKS drives must report stopped before replaying a point")
        return tuple(signed32(regs[4 + 2 * axis], regs[5 + 2 * axis]) for axis in range(3))

    def _point_angles(self, counts: tuple[int, int, int], p: dict[str, float | int]) -> tuple[float, float]:
        j1 = (counts[0] - int(p["zero_j1"])) / self._joint_counts_per_degree(0, p) * int(p["j1_count_sign"])
        j2_motor = counts[1] - int(p["zero_j2"]) - self._j2_compensation_counts(
            counts[0] - int(p["zero_j1"]), p
        )
        j2 = j2_motor / self._joint_counts_per_degree(1, p) * int(p["j2_count_sign"])
        return j1, j2

    def _check_point_limits(self, counts: tuple[int, int, int], p: dict[str, float | int]) -> None:
        if any(not -0x80000000 <= count <= 0x7FFFFFFF for count in counts):
            raise ValueError("Point count is outside signed 32-bit range")
        q1, q2 = self._point_angles(counts, p)
        if not float(p["j1_min_deg"]) <= q1 <= float(p["j1_max_deg"]):
            raise ValueError(f"J1 point angle {q1:+.2f}° is outside its soft limits")
        if not float(p["j2_min_deg"]) <= q2 <= float(p["j2_max_deg"]):
            raise ValueError(f"J2 point angle {q2:+.2f}° is outside its soft limits")
        if not int(p["z_min_count"]) <= counts[2] <= int(p["z_max_count"]):
            raise ValueError(f"Z point {counts[2]:,} is outside its soft count limits")

    def _capture_teach_point(self, update_selected: bool) -> None:
        if self.teach_capture_job is not None:
            self.teach_status_var.set("A point capture is already settling.")
            return
        try:
            if self.teach_storage_error is not None:
                raise ValueError(self.teach_storage_error)
            selected = self.teach_table.selection()
            if update_selected:
                if not selected:
                    raise ValueError("Select an existing point to update")
                name = selected[0]
            else:
                name = self.teach_name_var.get().strip()
                if not name or len(name) > 64 or any(char in name for char in "\r\n\t"):
                    raise ValueError("Point name must be 1..64 characters on one line")
                if name in self.teach_points:
                    raise ValueError("Point already exists; select it and use Update selected point")
            p = self._kinematics()
            first = self._teach_fresh_stopped_snapshot(require_drive_stopped=False)
            self.teach_status_var.set(f"Checking that '{name}' has stopped moving…")
            self.teach_capture_job = self.after(
                TEACH_SETTLE_MS,
                lambda: self._finish_teach_capture(name, first, self._teach_calibration(p)),
            )
        except (OSError, ValueError, ModbusError) as exc:
            self.teach_status_var.set(str(exc))
            self._log(f"TEACH CAPTURE BLOCKED: {exc}")

    def _finish_teach_capture(
        self, name: str, first: tuple[int, int, int], calibration: dict[str, float | int]
    ) -> None:
        self.teach_capture_job = None
        try:
            second = self._teach_fresh_stopped_snapshot(require_drive_stopped=False)
            if any(abs(second[axis] - first[axis]) > TEACH_STABLE_TOLERANCE_COUNTS for axis in range(3)):
                raise ValueError("Encoder values changed while capturing; release the arm and try again")
            p = self._kinematics()
            if calibration != self._teach_calibration(p):
                raise ValueError("Calibration changed during capture")
            params_applied = all(
                var.get() == self._applied_values.get(key) for key, var in self.kin_vars.items()
            )
            draft_reasons = []
            if self.referenced_mask != 0x07:
                draft_reasons.append("HOME + OFFSET not confirmed for all axes in this connection")
            if not params_applied:
                draft_reasons.append("robot parameters have unsaved edits")
            try:
                self._check_point_limits(second, p)
            except ValueError as exc:
                draft_reasons.append(str(exc))
            record: dict[str, object] = {
                "name": name, "counts": list(second), "calibration": calibration,
                "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "replay_ready": not draft_reasons,
                "draft_reason": "; ".join(draft_reasons),
            }
            old = self.teach_points.get(name)
            self.teach_points[name] = record
            try:
                self._save_teach_points()
            except (OSError, ValueError):
                if old is None:
                    del self.teach_points[name]
                else:
                    self.teach_points[name] = old
                raise
            self._refresh_teach_table()
            self.teach_table.selection_set(name)
            self.teach_table.see(name)
            state = "Ready for replay" if not draft_reasons else f"Draft only: {record['draft_reason']}. Recapture after resolving it"
            self.teach_status_var.set(
                f"Saved '{name}' at J1={second[0]:+,}, J2={second[1]:+,}, Z={second[2]:+,}. {state}."
            )
            self._log(f"TEACH POINT SAVED name={name!r} counts={second} replay_ready={not draft_reasons} reason={record['draft_reason']!r}")
        except (OSError, ValueError, ModbusError) as exc:
            self.teach_status_var.set(str(exc))
            self._log(f"TEACH CAPTURE FAILED: {exc}")

    def _delete_teach_point(self) -> None:
        selected = self.teach_table.selection()
        if not selected:
            self.teach_status_var.set("Select a point to delete.")
            return
        name = selected[0]
        now = time.monotonic()
        if self.teach_delete_armed is None or self.teach_delete_armed[0] != name:
            self.teach_delete_armed = (name, now + 5.0)
            self.teach_status_var.set(f"Press Delete selected point again within 5 seconds to remove '{name}'.")
            return
        if now > self.teach_delete_armed[1]:
            self.teach_delete_armed = (name, now + 5.0)
            self.teach_status_var.set(f"Press Delete selected point again within 5 seconds to remove '{name}'.")
            return
        self.teach_delete_armed = None
        try:
            old = self.teach_points.pop(name)
            try:
                self._save_teach_points()
            except (OSError, ValueError):
                self.teach_points[name] = old
                raise
            self._refresh_teach_table()
            self.teach_status_var.set(f"Deleted point '{name}'.")
            self._log(f"TEACH POINT DELETED name={name!r}")
        except (OSError, ValueError) as exc:
            self.teach_status_var.set(str(exc))

    def _move_to_teach_point(self) -> None:
        selected = self.teach_table.selection()
        if not selected:
            self.teach_status_var.set("Select a saved point first.")
            return
        try:
            if not self._require_applied_parameters():
                return
            if self.referenced_mask != 0x07:
                raise ValueError("Complete HOME + OFFSET for all three axes in this connection first")
            if self.release_state_known_mask != 0x07 or self.released_mask or self.teach_hold_required:
                raise ValueError("Press HOLD ALL and wait for DONE before moving to a saved point")
            point = self.teach_points[selected[0]]
            if not point.get("replay_ready", True):
                raise ValueError(
                    f"This point is a draft and cannot be replayed: {point.get('draft_reason', 'reference was not verified')}. "
                    "Complete HOME + OFFSET and update the point at the desired location."
                )
            p = self._kinematics()
            if point["calibration"] != self._teach_calibration(p):
                raise ValueError("Point was captured with different calibration; recapture it before moving")
            target = tuple(point["counts"])
            self._check_point_limits(target, p)
            start = self._teach_fresh_stopped_snapshot()
            speed = self._bounded_int(self.speed_var, "Speed RPM", 1, 3000)
            speeds, mask, seconds = plan_coordinated_speeds(
                start, target, 0x07, speed, float(p["motor_counts_rev"]),
            )
            if not mask:
                self.teach_status_var.set(f"Already at '{selected[0]}' within {MOTION_TARGET_TOLERANCE_COUNTS} counts.")
                return
            timeout_ms = self._bounded_int(self.timeout_var, "Timeout ms", 1, 0xFFFFFFFF)
            if max(seconds) * 1000 >= timeout_ms:
                raise ValueError("Estimated travel time reaches the PSoC timeout; increase timeout or speed")
            self._log(
                f"TEACH POINT MOVE name={selected[0]!r} start={start} target={target} "
                f"mask=0x{mask:02X} speeds={speeds}"
            )
            self._send_command(CMD_MOVE, mask, target, axis_speeds=speeds)
            if self.busy_command:
                self.teach_status_var.set(f"Moving to '{selected[0]}' at absolute counts {target}.")
        except (OSError, ValueError, ModbusError, KeyError) as exc:
            self.teach_status_var.set(str(exc))
            self._log(f"TEACH POINT MOVE BLOCKED: {exc}")

    def _scan_baud_rates(self) -> None:
        if self.mb.sock is None:
            messagebox.showwarning("Not connected", "Connect to the PSoC first.")
            return
        if self.baud_scan_state == 1 or self.motion_state in (1, 2, 5):
            messagebox.showwarning("PSoC busy", "Wait until motion or the current scan is complete.")
            return
        if not self._askyesno_logged(
            "Start read-only baud scan?",
            "The firmware will temporarily change only the PSoC RS-485 UART and read status from Units 1–3 at each listed rate. "
            f"It will not write a baud/address setting to any MKS drive and will restore PSoC to {PSoC_DEFAULT_BAUD} baud when finished. "
            "Confirm that all motors are stationary before continuing.",
        ):
            return
        for rate, row in zip(BAUD_SCAN_RATES, self.baud_scan_rows):
            self.scan_table.item(row, values=(rate, "…", "…", "…"))
        self.scan_status_var.set("Starting scan…")
        self._send_command(CMD_SCAN_BAUD, 0x0007)

    def _update_baud_scan(self, values: list[int]) -> None:
        state, index, high, low = values
        self.baud_scan_state = state
        packed = ((high & 0xFFFF) << 16) | (low & 0xFFFF)
        for rate_index, (rate, row) in enumerate(zip(BAUD_SCAN_RATES, self.baud_scan_rows)):
            mask = (packed >> (rate_index * 3)) & 0x7
            if state == 0 and mask == 0:
                cells = (rate, "—", "—", "—")
            else:
                cells = (rate, *("OK" if mask & (1 << axis) else "—" for axis in range(3)))
            self.scan_table.item(row, values=cells)
        if state == 0:
            self.scan_status_var.set("Idle — the scan never changes a drive's saved baud rate.")
        elif state == 1:
            self.scan_status_var.set(f"Scanning {BAUD_SCAN_RATES[min(index, len(BAUD_SCAN_RATES)-1)]} baud… motors must remain stationary")
        elif state == 2:
            self.scan_status_var.set(f"Complete — each OK is a valid PSoC read response from that MKS at that baud; PSoC restored to {PSoC_DEFAULT_BAUD}.")
        elif state == 3:
            self.scan_status_var.set("Scan failed or could not start; check that all three axes were recently confirmed stopped and inspect the log.")
        elif state == 4:
            self.scan_status_var.set("Scan cancelled/stopped; PSoC baud restored. Check drive status before continuing.")

    def _home_axis(self, axis: int) -> None:
        self._start_home_with_config_check(CMD_HOME, 1 << axis)

    def _home_offset_axis(self, axis: int) -> None:
        self._request_home_offset(1 << axis)

    def _home_offset_all(self) -> None:
        self._request_home_offset(0x0007)

    def _request_home_offset(self, axis_mask: int) -> None:
        if not self._require_applied_parameters():
            return
        try:
            p = self._kinematics()
            targets = (int(p["zero_j1"]), int(p["zero_j2"]), int(p["z_zero_count"]))
            if not int(p["z_min_count"]) <= targets[2] <= int(p["z_max_count"]):
                raise ValueError("Z offset count must be inside the configured Z count limits")
            if (axis_mask & 0x04) and targets[2] in (
                int(p["z_min_count"]), int(p["z_max_count"])
            ):
                edge = "minimum" if targets[2] == int(p["z_min_count"]) else "maximum"
                self._log(
                    f"SAFETY WARNING: Z Home+Offset target {targets[2]:,} is exactly "
                    f"the configured {edge} soft limit."
                )
                if not self._askyesno_logged(
                    "Z offset is at a soft-limit edge",
                    f"Z Home+Offset will command {targets[2]:,} counts, exactly at the "
                    f"configured {edge} ({p['z_min_count']}..{p['z_max_count']}). "
                    "This software guard is not enforced by PSoC for raw Modbus/CODESYS "
                    "commands, and the endpoint may be close to the physical limit. "
                    "Confirm the travel is clear and this endpoint is intentional.",
                ):
                    self.cart_status_var.set("Home + Offset cancelled at Z soft-limit edge.")
                    return
        except ValueError as exc:
            messagebox.showerror("Invalid offset parameters", str(exc))
            return
        self._start_home_with_config_check(CMD_HOME_OFFSET, axis_mask, targets)

    def _start_home_with_config_check(
        self,
        command: int,
        axis_mask: int,
        targets: tuple[int, int, int] | None = None,
        apply_only: bool = False,
    ) -> None:
        """Read fresh MKS homing configuration automatically, then confirm and home."""
        if self.mb.sock is None:
            messagebox.showwarning("Not connected", "Connect to the PSoC first.")
            return
        if self.pending_home is not None or self.busy_command:
            messagebox.showwarning("PSoC busy", "Wait for the current command or home precheck to finish.")
            return
        if self.motion_state in (1, 2, 5) or self.motion_state == 4 or self.motion_fault:
            messagebox.showwarning("PSoC not ready", "Wait for motion to stop, or use RESET FAULT before homing.")
            return
        if (self.online_mask & axis_mask) != axis_mask:
            missing = axis_mask & ~self.online_mask
            messagebox.showwarning("Axis offline", f"Selected axes are not all online; missing mask 0x{missing:02X}.")
            return
        axes = [axis for axis in range(3) if axis_mask & (1 << axis)]
        if not axes:
            messagebox.showerror("No axes selected", "Select at least one axis to home.")
            return
        try:
            home_speeds = self._home_speeds()
        except ValueError as exc:
            messagebox.showerror("Invalid homing speed", str(exc))
            return
        self.pending_home = {
            "command": command,
            "axis_mask": axis_mask,
            "targets": targets,
            "home_speeds": home_speeds,
            "apply_only": apply_only,
            "axes": axes,
            "index": 0,
        }
        self.cart_status_var.set("Reading the selected MKS home settings automatically before homing…")
        self._log(f"HOME precheck: refreshing MKS configuration for mask=0x{axis_mask:02X}.")
        self._read_next_home_config()

    def _read_next_home_config(self) -> None:
        pending = self.pending_home
        if pending is None:
            return
        axes = pending["axes"]
        index = int(pending["index"])
        if index >= len(axes):
            self._confirm_and_dispatch_home()
            return
        axis = axes[index]
        self._send_command(CMD_READ_HOME_CONFIG, 1 << axis)
        if not self.busy_command:
            self.pending_home = None

    def _advance_home_precheck(self) -> None:
        pending = self.pending_home
        if pending is None:
            return
        axes = pending["axes"]
        index = int(pending["index"])
        axis = axes[index]
        bit = 1 << axis
        if not (self.home_config_valid_mask & bit):
            self._log(f"HOME precheck failed: Unit {axis + 1} configuration is not valid.")
            self.cart_status_var.set(f"Could not verify MKS {axis + 1} home configuration; no homing command sent.")
            self.pending_home = None
            return
        if self.home_no_limit_mask & bit:
            self._log(f"HOME precheck blocked: Unit {axis + 1} is configured for noLimit homing.")
            self.cart_status_var.set(f"Home blocked: MKS {axis + 1} is in noLimit mode; no motion command sent.")
            messagebox.showerror(
                "Home blocked",
                f"MKS {axis + 1} is configured for noLimit homing, which seeks against an obstruction. "
                "Change it to limit-switch homing before homing.",
            )
            self.pending_home = None
            return
        pending["index"] = index + 1
        self._read_next_home_config()

    def _confirm_and_dispatch_home(self) -> None:
        pending = self.pending_home
        if pending is None:
            return
        axis_mask = int(pending["axis_mask"])
        command = int(pending["command"])
        targets = pending["targets"]
        home_speeds = pending["home_speeds"]
        apply_only = bool(pending.get("apply_only", False))
        names = []
        configs = []
        for axis in range(3):
            bit = 1 << axis
            if not axis_mask & bit:
                continue
            direction = "CCW" if self.home_direction_mask & bit else "CW"
            endlimit_note = "EndLimit on" if self.home_end_limit_mask & bit else "EndLimit off"
            configs.append(
                f"MKS {axis + 1}: HmSpeed {home_speeds[axis]} RPM, home motor direction "
                f"{direction}, limit-switch mode, {endlimit_note}"
            )
            if targets is not None:
                names.append(f"MKS {axis + 1} → {targets[axis]:+,} absolute counts")
        if apply_only:
            action = (
                "Write only the per-axis HmSpeed settings to the selected MKS drives. "
                "This sends the 0x0090 setting command and does not move the motors."
            )
            title = "Confirm writing HmSpeed to MKS"
        elif command == CMD_HOME_OFFSET:
            action = "Home each selected drive, then move to the configured absolute offset(s):\n\n" + "\n".join(names)
            title = "Confirm HOME + OFFSET"
        else:
            action = "Home the selected drive(s) using their stored MKS settings."
            title = "Confirm HOME"
        message = (
            action
            + "\n\n"
            + "\n".join(configs)
            + "\n\n"
            + "The reported direction is the MKS motor direction, not the joint angle or encoder +/− direction. "
            + (
                "The app will write HmSpeed to each selected MKS at register 0x0090, preserving the verified "
                "trigger/direction/EndLimit settings, then issue Home. "
                if not apply_only else
                "No Home or movement command will be sent. "
            )
            + "Confirm the switch is wired and travel is clear. Multiple selected axes may move; keep the full workspace clear. Continue?"
        )
        if not self._askyesno_logged(title, message):
            self.pending_home = None
            self.cart_status_var.set("Homing-speed write cancelled; no MKS setting or motion command sent.")
            self._log("HmSpeed write/Home cancelled after automatic MKS configuration check.")
            return
        if not self._save_home_speed_profile(home_speeds):
            self.pending_home = None
            return
        if apply_only:
            self._log(f"HmSpeed apply request: mask=0x{axis_mask:02X}; no Home command will follow.")
        elif command == CMD_HOME_OFFSET:
            self._log(f"HOME+OFFSET request: mask=0x{axis_mask:02X}, targets={targets}")
        else:
            self._log(f"HOME request: mask=0x{axis_mask:02X}.")
        pending["phase"] = "apply_speed_only" if apply_only else "apply_speed"
        self._log(
            ("Applying per-axis HmSpeed to the drives: " if apply_only else "Applying per-axis HmSpeed before homing: ")
            + ", ".join(
                f"MKS {axis + 1}={home_speeds[axis]} RPM"
                for axis in range(3) if axis_mask & (1 << axis)
            )
        )
        self._send_command(CMD_SET_HOME_SPEED, axis_mask, axis_speeds=home_speeds)
        if not self.busy_command:
            self.pending_home = None

    def _send_cartesian(self, include_z: bool) -> None:
        if not self._require_applied_parameters():
            return
        if (self.referenced_mask & 0x03) != 0x03:
            messagebox.showwarning("Not referenced", "Complete HOME + OFFSET for J1 and J2 before using Cartesian motion.")
            return
        requested_mask = 0x0007 if include_z else 0x0003
        if include_z and (self.referenced_mask & 0x04) == 0:
            messagebox.showwarning("Z not referenced", "Complete HOME + OFFSET for Z before sending Move XYZ.")
            return
        if self.mb.sock is None:
            messagebox.showwarning("Not connected", "Connect to the PSoC first.")
            return
        try:
            # Synchronization must use a fresh starting position, not a GUI
            # value from an earlier poll or a previous IK preview.
            snapshot = self.mb.read_registers(FC_READ_INPUT, IR_BASE, IR_WORDS)
            if snapshot[1] not in (0, 3) or snapshot[2] != 0:
                raise ValueError("PSoC is busy or faulted; wait for IDLE/DONE or reset the fault")
            if (snapshot[3] & requested_mask) != requested_mask:
                raise ValueError(f"Selected axes are not all online (required 0x{requested_mask:02X}, current 0x{snapshot[3] & 0x07:02X})")
            start_actual = tuple(signed32(snapshot[4 + 2 * axis], snapshot[5 + 2 * axis])
                                 for axis in range(3))
            self.actual = list(start_actual)
            self.motion_state = snapshot[1]
            self.online_mask = snapshot[3] & 0x07
            # Re-solve at send time so edited XY and Auto branch use the
            # same fresh feedback used for the speed calculation.
            self._solve_cartesian()
            if self.ik_solution is None:
                return
            p = self._kinematics()
            q1, q2 = self.ik_solution
            if not float(p["j1_min_deg"]) <= q1 <= float(p["j1_max_deg"]):
                raise ValueError(f"J1 target {q1:.3f}° is outside {p['j1_min_deg']}..{p['j1_max_deg']}° guard rail")
            if not float(p["j2_min_deg"]) <= q2 <= float(p["j2_max_deg"]):
                raise ValueError(f"J2 target {q2:.3f}° is outside {p['j2_min_deg']}..{p['j2_max_deg']}° guard rail")
            targets = list(self.actual)
            targets[0], targets[1] = self._joint_targets_from_angles(q1, q2, p)
            j2_comp = self._j2_compensation_counts(targets[0] - int(p["zero_j1"]), p)
            if include_z:
                z_mm = float(self.z_target_var.get().strip())
                if not math.isfinite(z_mm):
                    raise ValueError("Z target must be finite")
                counts_per_mm = float(p["motor_counts_rev"]) * float(p["z_gear"]) / float(p["z_pitch_mm"])
                targets[2] = round(int(p["z_zero_count"]) + z_mm * counts_per_mm * int(p["z_count_sign"]))
                if not int(p["z_min_count"]) <= targets[2] <= int(p["z_max_count"]):
                    raise ValueError(f"Z target {targets[2]:,} counts is outside {p['z_min_count']}..{p['z_max_count']}")
            if any(not -0x80000000 <= count <= 0x7FFFFFFF for count in targets):
                raise ValueError("An absolute target exceeds the signed 32-bit register range")
            master_rpm = self._bounded_int(self.speed_var, "Speed RPM", 1, 3000)
            planned_speeds, moving_mask, estimated_seconds = plan_coordinated_speeds(
                start_actual, tuple(targets), requested_mask,
                master_rpm, float(p["motor_counts_rev"]),
            )
            if moving_mask == 0:
                self.cart_status_var.set("Already at the selected Cartesian target; no move sent.")
                return
            synchronized = self.sync_arrival_var.get()
            axis_speeds = planned_speeds if synchronized else (master_rpm,) * 3
            if not synchronized:
                estimated_seconds = tuple(
                    60.0 * abs(targets[axis] - start_actual[axis]) /
                    (float(p["motor_counts_rev"]) * master_rpm)
                    if moving_mask & (1 << axis) else 0.0
                    for axis in range(3)
                )
            timeout_ms = self._bounded_int(self.timeout_var, "Timeout ms", 1, 0xFFFFFFFF)
            if max(estimated_seconds) * 1000.0 >= timeout_ms:
                raise ValueError("Estimated travel time reaches the PSoC timeout; increase Timeout ms or Speed RPM")
            speed_text = ", ".join(
                f"J{axis + 1}={axis_speeds[axis]} RPM (~{estimated_seconds[axis]:.2f} s)"
                for axis in range(3) if moving_mask & (1 << axis)
            )
            speed_mode = "Coordinated" if synchronized else "Fixed"
            self.cart_status_var.set(f"{speed_mode} speed plan: {speed_text} (nominal estimates)")
            x, y = float(self.xy_x_var.get()), float(self.xy_y_var.get())
            z_display = f", Z={float(self.z_target_var.get()):+.2f} mm" if include_z else " (Z held at current count)"
            if not self._askyesno_logged(
                "Send Cartesian move?",
                f"Move to X={x:+.3f} cm, Y={y:+.3f} cm{z_display}?\n"
                f"Joint targets: J1={q1:+.2f}° ({targets[0]:+,}), J2={q2:+.2f}° ({targets[1]:+,}; comp {j2_comp:+,}), Z count={targets[2]:+,}.\n"
                f"{speed_mode} motor speeds: {speed_text}.\n"
                "Arrival times are estimates; MKS acceleration and sequential RS-485 dispatch can shift them.\n\n"
                "The preview has no collision model. Confirm the robot's path is clear and the soft limits are set inside the physical limit switches.",
            ):
                return
            latest = self.mb.read_registers(FC_READ_INPUT, IR_BASE, IR_WORDS)
            latest_actual = tuple(signed32(latest[4 + 2 * axis], latest[5 + 2 * axis])
                                  for axis in range(3))
            if latest[1] not in (0, 3) or latest[2] != 0 or (latest[3] & moving_mask) != moving_mask:
                raise ValueError("PSoC state changed while confirming; no move was sent")
            if any(abs(latest_actual[axis] - start_actual[axis]) > MOTION_TARGET_TOLERANCE_COUNTS
                   for axis in range(3) if moving_mask & (1 << axis)):
                raise ValueError("Motor position changed while confirming; solve and send again")
            self._log(
                f"Cartesian {'XYZ' if include_z else 'XY'}: XY=({x:.3f},{y:.3f}) cm, "
                f"q=({q1:.3f},{q2:.3f}) deg, start={start_actual}, "
                f"targets={tuple(targets)}, axis_rpm={axis_speeds}, "
                f"nominal_s={tuple(round(t, 3) for t in estimated_seconds)}"
            )
            self._send_command(CMD_MOVE, moving_mask, tuple(targets),
                               axis_speeds=axis_speeds if synchronized else None)
        except (ValueError, OverflowError, OSError, ModbusError) as exc:
            self.cart_status_var.set(str(exc))
            messagebox.showerror("Cartesian move blocked", str(exc))

    def _move_relative(self, axis: int, sign: int) -> None:
        try:
            step = self._bounded_int(self.step_var, "Step counts", 1, 2_000_000_000)
            if self.mb.sock is None:
                raise ConnectionError("Connect first")
            # Refresh position right before forming the absolute target.
            regs = self.mb.read_registers(FC_READ_INPUT, IR_BASE, IR_WORDS)
            self.actual = [signed32(regs[4], regs[5]), signed32(regs[6], regs[7]), signed32(regs[8], regs[9])]
            targets = list(self.actual)
            targets[axis] += sign * step
            command_mask = 1 << axis
            compensation_delta = 0
            # When both joints are referenced, a J1 jog should preserve the
            # distal joint angle by moving the coupled J2 actuator as well.
            if axis == 0 and (self.referenced_mask & 0x03) == 0x03:
                try:
                    p = self._kinematics()
                    compensation_delta = self._j2_compensation_counts(sign * step, p)
                except ValueError:
                    raise
                if compensation_delta:
                    targets[1] += compensation_delta
                    command_mask |= 0x02
            if not -0x80000000 <= targets[axis] <= 0x7FFFFFFF:
                raise ValueError("target exceeds signed 32-bit range")
            if command_mask & 0x02 and not -0x80000000 <= targets[1] <= 0x7FFFFFFF:
                raise ValueError("compensated J2 target exceeds signed 32-bit range")
            referenced = (self.referenced_mask & (1 << axis)) != 0
            if not referenced:
                if step > UNREFERENCED_JOG_MAX_COUNTS:
                    raise ValueError(
                        f"MKS {axis + 1} is not Home + Offset referenced. "
                        f"Unreferenced jog is limited to {UNREFERENCED_JOG_MAX_COUNTS:,} counts per click; "
                        "reduce Step counts and jog in small increments."
                    )
                if not self._askyesno_logged(
                    "Unreferenced count jog",
                    f"MKS {axis + 1} has not completed HOME + OFFSET.\n\n"
                    f"Send a raw relative move of {sign * step:+,} encoder counts "
                    f"({self.actual[axis]:,} → {targets[axis]:,})?\n\n"
                    f"Angle/count soft-limit checks are unavailable before referencing. "
                    f"This jog is capped at {UNREFERENCED_JOG_MAX_COUNTS:,} counts per click. "
                    "Confirm the path is clear; use STOP ALL if motion is unexpected.",
                ):
                    return
                self._log(
                    f"UNREFERENCED COUNT JOG axis={axis + 1}: "
                    f"relative={sign * step:+d}, target={targets[axis]}; "
                    "angle/count soft-limit check unavailable"
                )
            else:
                if not self._require_applied_parameters():
                    return
                p = self._kinematics()
                if axis in (0, 1):
                    if axis == 0:
                        angle = (targets[0] - int(p["zero_j1"])) / self._joint_counts_per_degree(0, p) * int(p["j1_count_sign"])
                    else:
                        j2_joint_target = targets[1] - int(p["zero_j2"]) - self._j2_compensation_counts(
                            self.actual[0] - int(p["zero_j1"]), p
                        )
                        angle = j2_joint_target / self._joint_counts_per_degree(1, p) * int(p["j2_count_sign"])
                    minimum = float(p["j1_min_deg"] if axis == 0 else p["j2_min_deg"])
                    maximum = float(p["j1_max_deg"] if axis == 0 else p["j2_max_deg"])
                    if not minimum <= angle <= maximum:
                        raise ValueError(f"MKS {axis + 1} jog blocked: target angle {angle:+.2f}° would exceed soft limits {minimum:+g}..{maximum:+g}°")
                    if command_mask & 0x02:
                        j2_angle = (targets[1] - int(p["zero_j2"]) - self._j2_compensation_counts(
                            targets[0] - int(p["zero_j1"]), p
                        )) / self._joint_counts_per_degree(1, p) * int(p["j2_count_sign"])
                        if not float(p["j2_min_deg"]) <= j2_angle <= float(p["j2_max_deg"]):
                            raise ValueError(f"Compensated J2 angle {j2_angle:+.2f}° would exceed soft limits {p['j2_min_deg']:+g}..{p['j2_max_deg']:+g}°")
                else:
                    if not int(p["z_min_count"]) <= targets[axis] <= int(p["z_max_count"]):
                        raise ValueError(f"Z jog blocked: target {targets[axis]:,} is outside soft count limits {p['z_min_count']}..{p['z_max_count']}")
            self._log(
                f"Unit {axis + 1}: actual={self.actual[axis]}, relative step={sign * step}, "
                f"absolute target={targets[axis]}, J2 compensation={compensation_delta:+d}, mask=0x{command_mask:02X}"
            )
            self._send_command(CMD_MOVE, command_mask, tuple(targets))
        except Exception as exc:
            self._log(f"MOVE ERROR: {exc}")
            messagebox.showerror("Move command failed", str(exc))

    @staticmethod
    def _bounded_int(var: tk.StringVar, label: str, minimum: int, maximum: int) -> int:
        value = int(var.get().strip())
        if not minimum <= value <= maximum:
            raise ValueError(f"{label} must be {minimum}..{maximum}")
        return value

    def _on_close(self) -> None:
        self._disconnect()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
