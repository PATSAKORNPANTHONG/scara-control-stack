r"""Local SCARA HMI. Connects to CODESYS, never directly to the PSoC.

The layout and operator workflows follow psoc_mks_modbus_tcp_gui.py. CODESYS
remains the only motion controller and the only Modbus client of the PSoC.
Run: python tools\codesys_scara_modbus_gui.py
"""
from __future__ import annotations

import json
import math
import queue
import random
import socket
import threading
import time
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import messagebox, ttk

from psoc_mks_modbus_tcp_gui import ModbusTcp, signed32

HOST = "127.0.0.1"
PORT = 1502
UNIT = 1
MAGIC = 0x5343
STATUS_VERSION = 2
STATUS_REG_COUNT = 112
EXPECTED_GATEWAY_MAP_VERSION = 5
STATUS_POLL_INTERVAL_S = 0.04  # Refresh the combined position/RPM image at 25 Hz.
MAX_CONTROLLER_SPEED_RPM = 3000
PROFILE = Path(__file__).with_name("scara_kinematics.json")
MOTION_STATES = {
    0: ("IDLE", "#475569"),
    1: ("DISPATCHING", "#2563eb"),
    2: ("EXECUTE", "#2563eb"),
    3: ("DONE", "#15803d"),
    4: ("FAULT", "#b91c1c"),
    5: ("STOPPING", "#c2410c"),
}


def pair(value: int) -> tuple[int, int]:
    raw = value & 0xFFFFFFFF
    return (raw >> 16) & 0xFFFF, raw & 0xFFFF


def unsigned32(words: list[int], offset: int) -> int:
    return ((words[offset] & 0xFFFF) << 16) | (words[offset + 1] & 0xFFFF)


def xy_point_within_limits(x: float, y: float, elbow_mode: int, profile: dict) -> bool:
    """Check for an IK branch with a small margin inside the configured joint limits."""
    l1=float(profile["l1_cm"])
    l2=float(profile["l2_cm"])
    margin=2.0
    j1_min=float(profile["j1_min_deg"])+margin
    j1_max=float(profile["j1_max_deg"])-margin
    j2_min=float(profile["j2_min_deg"])+margin
    j2_max=float(profile["j2_max_deg"])-margin
    if l1<=0 or l2<=0:
        return False
    u=-x
    v=y
    cosine=(u*u+v*v-l1*l1-l2*l2)/(2.0*l1*l2)
    if not -1.0<=cosine<=1.0:
        return False
    sine=math.sqrt(max(0.0,1.0-cosine*cosine))
    alpha=math.atan2(v,u)
    beta_up=math.atan2(l2*sine,l1+l2*cosine)
    beta_down=math.atan2(-l2*sine,l1+l2*cosine)
    q1_up=math.degrees(alpha-beta_up)
    q2_up=math.degrees(math.atan2(sine,cosine))
    q1_down=math.degrees(alpha-beta_down)
    q2_down=-q2_up
    up_ok=j1_min<=q1_up<=j1_max and j2_min<=q2_up<=j2_max
    down_ok=j1_min<=q1_down<=j1_max and j2_min<=q2_down<=j2_max
    if elbow_mode==1:
        return up_ok
    if elbow_mode==0:
        return down_ok
    return up_ok or down_ok


def build_xy_random_points(x_min: float, x_max: float, y_min: float, y_max: float,
                           point_count: int, min_separation: float, elbow_mode: int,
                           profile: dict, rng: random.Random | None = None,
                           avoid_points: list[tuple[float, float]] | None = None
                           ) -> list[tuple[float, float]]:
    """Pick spread-out random XY points inside a rectangle and the IK guard rails."""
    if x_min>=x_max or y_min>=y_max:
        raise ValueError("Workspace bounds must have min < max")
    if not all(math.isfinite(value) for value in (x_min,x_max,y_min,y_max,min_separation)):
        raise ValueError("Workspace bounds and spacing must be finite numbers")
    if max(abs(x_min),abs(x_max),abs(y_min),abs(y_max))>25.0:
        raise ValueError("Workspace bounds must stay within ±25 cm")
    if not 4<=point_count<=12:
        raise ValueError("Point count must be 4..12")
    if not 1.0<=min_separation<=15.0:
        raise ValueError("Minimum separation must be 1..15 cm")
    if elbow_mode not in (-1,0,1):
        raise ValueError("Elbow mode must be -1, 0, or 1")

    rng=rng or random.Random()
    candidates=[]
    for _ in range(12000):
        x=rng.uniform(x_min,x_max)
        y=rng.uniform(y_min,y_max)
        if xy_point_within_limits(x,y,elbow_mode,profile):
            candidates.append((x,y))
    if len(candidates)<point_count:
        raise ValueError("Too few reachable points in this rectangle; widen the bounds or choose Auto elbow")

    # Random first point, then greedily take points far from the existing set.
    # This keeps targets scattered instead of clustering a purely random draw.
    anchors=list(avoid_points or [])
    first_candidates=[candidate for candidate in candidates
                      if all(math.hypot(candidate[0]-point[0],candidate[1]-point[1])>=min_separation
                             for point in anchors)]
    if not first_candidates:
        raise ValueError("No reachable first point meets the minimum spacing from the previous target")
    for _attempt in range(24):
        first=rng.choice(first_candidates)
        remaining=candidates.copy()
        remaining.remove(first)
        selected=[first]
        complete=True
        for _ in range(1,point_count):
            best_distance=-1.0
            best_candidates=[]
            for candidate in remaining:
                nearest=min(math.hypot(candidate[0]-point[0],candidate[1]-point[1])
                            for point in anchors+selected)
                if nearest<min_separation:
                    continue
                if nearest>best_distance+1e-9:
                    best_distance=nearest
                    best_candidates=[candidate]
                elif abs(nearest-best_distance)<=1e-9:
                    best_candidates.append(candidate)
            if not best_candidates:
                complete=False
                break
            selected.append(rng.choice(best_candidates))
            remaining.remove(selected[-1])
        if complete:
            rng.shuffle(selected)
            return selected
    raise ValueError(
        f"Cannot place {point_count} reachable points at least {min_separation:.1f} cm apart; "
        "widen the workspace or reduce point count/spacing")


def snapshot(words: list[int]) -> dict:
    if len(words) < STATUS_REG_COUNT or words[0] != MAGIC or words[1] != STATUS_VERSION:
        raise ValueError("CODESYS Local HMI register map/version mismatch")
    return {
        "ack": words[2], "reject": words[3], "state": words[4],
        "fault": words[5], "mask": words[6], "psoc_ack": words[7],
        "sequence": words[8], "flags": words[9],
        "actual": [signed32(words[10+i*2], words[11+i*2]) for i in range(3)],
        "target": [signed32(words[16+i*2], words[17+i*2]) for i in range(3)],
        "rpm": [v-65536 if v & 0x8000 else v for v in words[22:25]],
        "drive": words[25:28], "homed": words[28], "released": words[29],
        "home_phase": words[30], "home_valid": words[31], "home_no_limit": words[32],
        "di": words[33], "do": words[34], "io_ready": words[35],
        "rtu": words[36:42], "fb_reject": words[42], "active": words[43],
        "home_direction": words[44], "home_end_limit": words[45],
        "age": words[46], "io_reject": words[47], "ai_raw": words[48:52],
        "ao_command": words[52:56], "server_port": words[56],
        "ina_current_ma": [signed32(words[57+i*2], words[58+i*2]) / 1000.0 for i in range(3)],
        "ina_bus_v": [words[63+i] / 1000.0 for i in range(3)],
        "ina_power_mw": [unsigned32(words, 66+i*2) / 1000.0 for i in range(3)],
        "ai_value": [unsigned32(words, 72+i*2) for i in range(4)],
        "ao_applied": [unsigned32(words, 80+i*2) for i in range(4)],
        "ai_status": words[88:92], "ina_status": words[92:95],
        "ina_mask": words[95:98], "ao_status": words[98:102],
        "ai_age": words[102:106], "ina_age": words[106:109],
        "map_version": words[109], "gateway_status": words[110],
        "plc_command_age": words[111],
    }


class PLCModbusTcp(ModbusTcp):
    """Reuse the proven framing layer without its PSoC-specific connect probe."""

    def connect(self, host: str, port: int, unit: int, timeout: float = 1.0) -> None:
        self.close()
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)
        self.sock = sock
        self.host, self.port, self.unit = host, port, unit
        self.timeout = timeout


class PLCLink:
    """Single serialized socket owner; GUI thread never performs network I/O."""

    def __init__(self, events: queue.Queue):
        self.client = PLCModbusTcp()
        self.events = events
        self.jobs: queue.Queue = queue.Queue()
        self.running = True
        self.connected = False
        self.sequence = 0
        self.last_status: dict | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def submit(self, name: str, *args) -> None:
        self.jobs.put((name, args))

    def _run(self) -> None:
        next_poll = time.monotonic()
        while self.running:
            try:
                name, args = self.jobs.get(timeout=max(0.01, min(0.1, next_poll-time.monotonic())))
                if name == "connect":
                    self.client.close()
                    self.client.connect(args[0], args[1], args[2], timeout=1.0)
                    for attempt in range(5):
                        try:
                            state = snapshot(self.client.read_registers(4, 0, STATUS_REG_COUNT))
                            break
                        except ValueError:
                            if attempt == 4:
                                raise
                            time.sleep(0.05)
                    state["_sample_time"] = time.monotonic()
                    self.connected = True
                    self.sequence = state["ack"]
                    self.last_status = state
                    self.events.put(("connected", state))
                elif name == "disconnect":
                    self.client.close()
                    self.connected = False
                    self.events.put(("disconnected", None))
                elif name == "command":
                    opcode, mask, fields = args
                    if not self.connected:
                        raise RuntimeError("Connect to CODESYS first")
                    self.sequence = (self.sequence + 1) & 0xFFFF or 1
                    mailbox = [0] * 32
                    mailbox[0:3] = [self.sequence, opcode, mask]
                    for address, value in fields.items():
                        mailbox[address] = value & 0xFFFF
                    self.client.write_registers(0, mailbox)
                    self.events.put(("sent", (self.sequence, opcode, mask)))
                elif name == "close":
                    self.running = False
                    self.client.close()
                else:
                    raise ValueError(name)
            except queue.Empty:
                pass
            except Exception as exc:
                self.events.put(("error", str(exc)))
                if name in ("connect", "disconnect"):
                    self.connected = False
                    self.client.close()
            if self.connected and time.monotonic() >= next_poll:
                try:
                    state = snapshot(self.client.read_registers(4, 0, STATUS_REG_COUNT))
                    state["_sample_time"] = time.monotonic()
                    self.last_status = state
                    self.events.put(("status", state))
                except Exception as exc:
                    self.connected = False
                    self.client.close()
                    self.events.put(("lost", str(exc)))
                # Keep a start-to-start polling cadence instead of adding a
                # full 40 ms after each TCP response. Skip missed slots rather
                # than issuing a burst if a response or command takes too long.
                next_poll += STATUS_POLL_INTERVAL_S
                now = time.monotonic()
                while next_poll <= now:
                    next_poll += STATUS_POLL_INTERVAL_S


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("SCARA Control — CODESYS Local Modbus HMI")
        self.geometry("1220x820")
        self.minsize(900, 620)
        self.events: queue.Queue = queue.Queue()
        self.link = PLCLink(self.events)
        self.state: dict | None = None
        self.pending: tuple[int, float] | None = None
        self.host = tk.StringVar(value=HOST)
        self.port = tk.StringVar(value=str(PORT))
        self.unit = tk.StringVar(value=str(UNIT))
        self.steps = tk.StringVar(value="1000")
        self.speed = tk.StringVar(value="60")
        self.accel = tk.StringVar(value="100")
        self.x = tk.StringVar(value="-10")
        self.y = tk.StringVar(value="-15")
        self.z = tk.StringVar(value="0")
        self.elbow = tk.StringVar(value="-1")
        self.point = tk.StringVar(value="1")
        self.home_speeds = [tk.StringVar(value=v) for v in ("60", "60", "180")]
        self.trend_window = tk.StringVar(value="120")
        # Status polling is 25 Hz (40 ms); keep a full 120 s at that rate.
        self.trend_history = [deque(maxlen=3000) for _ in range(3)]
        self.xy_x_min = tk.StringVar(value="-20")
        self.xy_x_max = tk.StringVar(value="0")
        self.xy_y_min = tk.StringVar(value="-20")
        self.xy_y_max = tk.StringVar(value="0")
        self.xy_points_per_cycle = tk.StringVar(value="8")
        self.xy_min_separation = tk.StringVar(value="5")
        self.xy_speed = tk.StringVar(value="10")
        self.xy_acceleration = tk.StringVar(value="20")
        self.xy_elbow = tk.StringVar(value="0")
        self.xy_cycle_status = tk.StringVar(value="Stopped")
        self.xy_cycle_active = False
        self.xy_cycle_waiting = False
        self.xy_cycle_targets: list[tuple[float,float]] = []
        self.xy_cycle_index = 0
        self.xy_cycle_sequence_before = 0
        self.xy_cycle_gui_sequence = 0
        self.xy_cycle_sent_at = 0.0
        self.xy_cycle_speed_rpm = 10
        self.xy_cycle_acceleration = 20
        self.xy_cycle_elbow = 0
        self.xy_cycle_bounds = (-20.0,0.0,-20.0,0.0)
        self.xy_cycle_min_separation = 5.0
        self.xy_cycle_point_count = 8
        self.xy_cycle_profile: dict = {}
        self.xy_cycle_input_widgets = []
        self.xy_cycle_elbow_combo = None
        self.xy_cycle_start_button = None
        self.close_pending = False
        self.connection = tk.StringVar(value="Disconnected")
        self.summary = tk.StringVar(value="Connect to the CODESYS runtime; PSoC is not addressed by this GUI")
        self.motion_status = tk.StringVar(value="ROBOT STATE  DISCONNECTED")
        self.control_status = tk.StringVar(value="PLC CONTROL  UNKNOWN")
        self.axes = [tk.StringVar(value="—") for _ in range(3)]
        self._build()
        self.after(20, self._drain)
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _build(self):
        style = ttk.Style(self)
        style.configure("Title.TLabel", font=("Segoe UI", 14, "bold"))
        style.configure("Axis.TLabel", font=("Consolas", 11))
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="PSoC E84 / MKS Servo42D — CODESYS Control", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Python GUI → local CODESYS Modbus server → PLC controller → PSoC gateway → drives").pack(anchor="w", pady=(2, 8))
        conn = ttk.LabelFrame(outer, text="Connection", padding=8)
        conn.pack(fill="x")
        for caption, variable, width in (("Host", self.host, 18), ("Port", self.port, 7), ("Unit", self.unit, 5)):
            ttk.Label(conn, text=caption).pack(side="left", padx=(4, 2))
            ttk.Entry(conn, textvariable=variable, width=width).pack(side="left", padx=(0, 10))
        ttk.Button(conn, text="Connect", command=self._connect).pack(side="left", padx=3)
        ttk.Button(conn, text="Disconnect", command=lambda: self.link.submit("disconnect")).pack(side="left", padx=3)
        ttk.Label(conn, textvariable=self.connection).pack(side="left", padx=12)
        status_strip=tk.Frame(outer,bg="#e8eef5",padx=6,pady=5)
        status_strip.pack(fill="x",pady=(6,0))
        self.motion_badge=tk.Label(status_strip,textvariable=self.motion_status,
                                   bg="#64748b",fg="white",font=("Segoe UI",10,"bold"),
                                   padx=12,pady=6,width=25,anchor="w")
        self.motion_badge.pack(side="left",padx=(0,8))
        self.control_badge=tk.Label(status_strip,textvariable=self.control_status,
                                    bg="#64748b",fg="white",font=("Segoe UI",10,"bold"),
                                    padx=12,pady=6,width=25,anchor="w")
        self.control_badge.pack(side="left")
        ttk.Label(outer, textvariable=self.summary).pack(anchor="w", pady=6)
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(0, 6))
        for label, op, mask in (("CONTROL ENABLE", 1, 7), ("CONTROL DISABLE", 2, 7), ("DRIVES ENABLE", 3, 7),
                                ("DRIVES DISABLE", 4, 7), ("RESET FAULT", 5, 7),
                                ("STOP ALL", 6, 7)):
            ttk.Button(bar, text=label, command=lambda o=op,m=mask:self._command(o,m)).pack(side="left", padx=3)
        ttk.Button(bar, text="HOME + OFFSET ALL", command=self._confirm_home_all).pack(side="left", padx=3)
        book = ttk.Notebook(outer)
        book.pack(fill="both", expand=True)
        jog = ttk.Frame(book, padding=8)
        cart = ttk.Frame(book, padding=8)
        teach = ttk.Frame(book, padding=8)
        io = ttk.Frame(book, padding=8)
        home = ttk.Frame(book, padding=8)
        trends = ttk.Frame(book, padding=8)
        xy_cycle = ttk.Frame(book, padding=10)
        log_tab = ttk.Frame(book, padding=8)
        for tab, label in ((jog,"Jog / Status"),(cart,"Cartesian / IK"),(teach,"Hand guide / Points"),
                           (io,"I/O"),(home,"Homing speed"),(trends,"Motor trends"),
                           (xy_cycle,"Random XY"),(log_tab,"Log")):
            book.add(tab, text=label)
        for axis in range(3):
            pane = ttk.LabelFrame(jog, text=f"JOINT {axis+1}", padding=12)
            pane.grid(row=0, column=axis, sticky="nsew", padx=6, pady=6)
            ttk.Label(pane, textvariable=self.axes[axis], style="Axis.TLabel", justify="left").pack(anchor="w")
            buttons = ttk.Frame(pane)
            buttons.pack(fill="x", pady=8)
            mask = 1 << axis
            ttk.Button(buttons,text="MOVE −",command=lambda m=mask:self._jog(m,-1)).pack(side="left",padx=2)
            ttk.Button(buttons,text="HOME",command=lambda m=mask:self._confirm_home(m,False)).pack(side="left",padx=2)
            ttk.Button(buttons,text="MOVE +",command=lambda m=mask:self._jog(m,1)).pack(side="left",padx=2)
            ttk.Button(pane,text="HOME + OFFSET",command=lambda m=mask:self._confirm_home(m,True)).pack(anchor="w")
            jog.columnconfigure(axis, weight=1)
        settings = ttk.LabelFrame(jog, text="Move settings", padding=8)
        settings.grid(row=1,column=0,columnspan=3,sticky="ew",pady=10)
        for col,(name,var) in enumerate((("Step counts",self.steps),("Speed RPM",self.speed),("Acceleration",self.accel))):
            ttk.Label(settings,text=name).grid(row=0,column=col*2,sticky="e",padx=5)
            ttk.Entry(settings,textvariable=var,width=10).grid(row=0,column=col*2+1,sticky="w")
        control = ttk.LabelFrame(cart,text="Cartesian target",padding=10)
        control.pack(side="left",fill="y",padx=4)
        for i,(label,var) in enumerate((("X cm",self.x),("Y cm",self.y),("Z mm",self.z),("Elbow -1/0/1",self.elbow))):
            ttk.Label(control,text=label).grid(row=i,column=0,sticky="w",pady=5)
            ttk.Entry(control,textvariable=var,width=12).grid(row=i,column=1,padx=8)
        ttk.Button(control,text="Preview",command=self._preview).grid(row=4,column=0,columnspan=2,sticky="ew",pady=6)
        ttk.Button(control,text="Move XY (J1+J2)",command=lambda:self._cart_move(False)).grid(row=5,column=0,columnspan=2,sticky="ew",pady=4)
        ttk.Button(control,text="Move XYZ",command=lambda:self._cart_move(True)).grid(row=6,column=0,columnspan=2,sticky="ew",pady=4)
        self.canvas = tk.Canvas(cart,bg="#f8fbff",width=580,height=520,highlightthickness=1,highlightbackground="#adc4d8")
        self.canvas.pack(side="left",fill="both",expand=True,padx=8)
        ttk.Label(teach,text="Release selected axes for hand guidance, then HOLD ALL before moving a saved point.").pack(anchor="w")
        row = ttk.Frame(teach)
        row.pack(anchor="w",pady=10)
        for axis in range(3):
            ttk.Button(row,text=f"RELEASE J{axis+1}",command=lambda m=1<<axis:self._command(13,m)).pack(side="left",padx=3)
        ttk.Button(row,text="HOLD ALL",command=lambda:self._command(14,7)).pack(side="left",padx=3)
        pointrow = ttk.Frame(teach)
        pointrow.pack(anchor="w",pady=8)
        ttk.Label(pointrow,text="Point 1–8").pack(side="left")
        ttk.Entry(pointrow,textvariable=self.point,width=5).pack(side="left",padx=6)
        ttk.Button(pointrow,text="SAVE POINT",command=lambda:self._point_command(11)).pack(side="left",padx=4)
        ttk.Button(pointrow,text="MOVE SAVED POINT",command=lambda:self._point_command(12)).pack(side="left",padx=4)
        self.io_summary=tk.StringVar(value="I/O values unavailable until connected")
        ttk.Label(io,textvariable=self.io_summary).pack(anchor="w",pady=(0,6))
        io_book=ttk.Notebook(io)
        io_book.pack(fill="both",expand=True)
        digital=ttk.Frame(io_book,padding=8)
        analog=ttk.Frame(io_book,padding=8)
        ina=ttk.Frame(io_book,padding=8)
        io_book.add(digital,text="Digital I/O")
        io_book.add(analog,text="Analog I/O")
        io_book.add(ina,text="INA226")

        self.di_do_tree=self._make_io_tree(
            digital,
            (("channel","Channel",90),("di","DI input",150),("do","DO command",150)),
            height=16)
        for ch in range(1,17):
            self.di_do_tree.insert("","end",iid=f"dio{ch}",values=(f"{ch:02d}","—","—"))
        do_pane=ttk.LabelFrame(digital,text="Manual DO command",padding=8)
        do_pane.pack(fill="x",pady=(8,0))
        self.do_channel=tk.StringVar(value="1")
        self.do_value=tk.StringVar(value="1")
        ttk.Label(do_pane,text="Channel (1–16)").pack(side="left")
        ttk.Entry(do_pane,textvariable=self.do_channel,width=6).pack(side="left",padx=4)
        ttk.Label(do_pane,text="Value (0/1)").pack(side="left")
        ttk.Entry(do_pane,textvariable=self.do_value,width=6).pack(side="left",padx=4)
        ttk.Button(do_pane,text="APPLY DO",command=lambda:self._io_command(15,self.do_channel,self.do_value)).pack(side="left",padx=6)

        self.ai_ao_tree=self._make_io_tree(
            analog,
            (("channel","Ch",55),("raw","AI raw",80),("ai","AI value",110),
             ("ai_state","AI quality",150),("ai_age","AI age ms",85),
             ("ao_set","AO setpoint",115),("ao_applied","AO applied*",115),
             ("ao_state","AO quality",150)),
            height=4)
        for ch in range(1,5):
            self.ai_ao_tree.insert("","end",iid=f"aio{ch}",values=(ch,"—","—","—","—","—","—","—"))
        ttk.Label(analog,text="* AO applied = command accepted by the gateway, not a measurement at the output terminals.").pack(anchor="w",pady=(6,0))
        ao_pane=ttk.LabelFrame(analog,text="Manual AO command",padding=8)
        ao_pane.pack(fill="x",pady=(8,0))
        self.ao_channel=tk.StringVar(value="1")
        self.ao_value=tk.StringVar(value="0")
        ttk.Label(ao_pane,text="Channel (1–4)").pack(side="left")
        ttk.Entry(ao_pane,textvariable=self.ao_channel,width=6).pack(side="left",padx=4)
        ttk.Label(ao_pane,text="Value (Ch1/2: mV; Ch3/4: mA×1000)").pack(side="left")
        ttk.Entry(ao_pane,textvariable=self.ao_value,width=9).pack(side="left",padx=4)
        ttk.Button(ao_pane,text="APPLY AO",command=lambda:self._io_command(16,self.ao_channel,self.ao_value)).pack(side="left",padx=6)

        self.ina_tree=self._make_io_tree(
            ina,
            (("channel","Channel",85),("current","Current mA",125),("voltage","Bus V",110),
             ("power","Power mW",125),("quality","Quality",180),
             ("conversion","Conversion",130),("age","Sample age ms",110)),
            height=3)
        for ch in range(1,4):
            self.ina_tree.insert("","end",iid=f"ina{ch}",values=(ch,"—","—","—","—","—","—"))
        ttk.Label(home,text="Writes drive homing-speed parameters through the CODESYS controller.").pack(anchor="w")
        for axis,var in enumerate(self.home_speeds):
            line=ttk.Frame(home)
            line.pack(anchor="w",pady=6)
            ttk.Label(line,text=f"J{axis+1} RPM",width=12).pack(side="left")
            ttk.Entry(line,textvariable=var,width=10).pack(side="left")
        ttk.Button(home,text="SAVE HOME SPEEDS",command=self._set_home_speeds).pack(anchor="w",pady=10)
        trend_controls=ttk.Frame(trends)
        trend_controls.pack(fill="x",pady=(0,6))
        ttk.Label(trend_controls,text="History window").pack(side="left")
        trend_window=ttk.Combobox(trend_controls,textvariable=self.trend_window,
                                  values=("30","60","120","300"),width=6,state="readonly")
        trend_window.pack(side="left",padx=(5,4))
        trend_window.bind("<<ComboboxSelected>>",lambda _event:self._draw_trends())
        ttk.Label(trend_controls,text="seconds · position (left), measured RPM (right), valid INA current (outer right)").pack(side="left",padx=6)
        ttk.Button(trend_controls,text="CLEAR HISTORY",command=self._clear_trends).pack(side="right")
        self.trend_canvas=tk.Canvas(trends,bg="#101827",highlightthickness=0)
        self.trend_canvas.pack(fill="both",expand=True)
        self.trend_canvas.bind("<Configure>",lambda _event:self._draw_trends())
        ttk.Label(xy_cycle,text="Random, widely spaced XY targets · J1/J2 only · Z stays at its current position",
                  font=("Segoe UI",11,"bold")).pack(anchor="w",pady=(0,8))
        ttk.Label(xy_cycle,text=("The GUI samples reachable points inside the XY box, keeps them at least the "
                                "chosen distance apart, then reshuffles a fresh set after every lap. Elbow-down "
                                "is the default to keep one IK branch. The next point is sent only after CODESYS "
                                "reports DONE; motion is stepped point-to-point."),
                  wraplength=900,justify="left").pack(anchor="w",pady=(0,8))
        pattern=ttk.LabelFrame(xy_cycle,text="Random workspace box and motion",padding=10)
        pattern.pack(anchor="nw",fill="x")
        for column,(label,var,width) in enumerate((
                ("X min (cm)",self.xy_x_min,8),
                ("X max (cm)",self.xy_x_max,8),
                ("Y min (cm)",self.xy_y_min,8),
                ("Y max (cm)",self.xy_y_max,8),
                ("Points/lap (4–12)",self.xy_points_per_cycle,8),
                ("Min spacing (cm)",self.xy_min_separation,8),
                (f"Speed RPM (1–{MAX_CONTROLLER_SPEED_RPM})",self.xy_speed,8),
                ("Acceleration (1–255)",self.xy_acceleration,8))):
            row=column//4
            col=(column%4)*2
            ttk.Label(pattern,text=label).grid(row=row,column=col,sticky="e",padx=5,pady=6)
            entry=ttk.Entry(pattern,textvariable=var,width=width)
            entry.grid(row=row,column=col+1,sticky="w",padx=(0,14),pady=6)
            self.xy_cycle_input_widgets.append(entry)
        ttk.Label(pattern,text="Elbow (-1 auto / 0 down / 1 up)").grid(row=2,column=0,sticky="e",padx=5,pady=6)
        self.xy_cycle_elbow_combo=ttk.Combobox(pattern,textvariable=self.xy_elbow,values=("-1","0","1"),
                                                width=7,state="readonly")
        self.xy_cycle_elbow_combo.grid(row=2,column=1,sticky="w",padx=(0,14),pady=6)
        actions=ttk.Frame(xy_cycle)
        actions.pack(anchor="w",pady=10)
        self.xy_cycle_start_button=ttk.Button(actions,text="START RANDOM XY",command=self._start_xy_cycle)
        self.xy_cycle_start_button.pack(side="left",padx=(0,6))
        ttk.Button(actions,text="STOP TEST",command=lambda:self._stop_xy_cycle("Stopped by operator")).pack(side="left",padx=6)
        ttk.Label(actions,textvariable=self.xy_cycle_status,font=("Segoe UI",10,"bold")).pack(side="left",padx=12)
        warning=ttk.LabelFrame(xy_cycle,text="Safety checks",padding=10)
        warning.pack(anchor="nw",fill="x",pady=(4,0))
        ttk.Label(warning,text=("Requires PLC Control Enable, J1/J2 online and homed, not released, and no fault. "
                                "The first random target may be far from the current pose. Confirm the shown "
                                "target list and the whole box/path before starting. Local IK preflight keeps a "
                                "2° margin inside the GUI joint limits; PLC guard rails remain authoritative and "
                                "neither check detects collisions. 3000 RPM is only the controller/protocol ceiling, "
                                "not a recommended test speed—start low and increase gradually. Keep the physical E-stop ready. STOP TEST finishes the current point; "
                                "use STOP ALL to interrupt motion."),wraplength=900,justify="left").pack(anchor="w")
        ttk.Button(log_tab,text="Copy log",command=self._copy_log).pack(anchor="w")
        self.log=tk.Text(log_tab,wrap="none",height=20)
        self.log.pack(fill="both",expand=True,pady=6)
        self._log("GUI ready. This instance talks to CODESYS only, not directly to PSoC.")

    def _make_io_tree(self,parent,columns,height):
        shell=ttk.Frame(parent)
        shell.pack(fill="both",expand=True)
        names=[item[0] for item in columns]
        tree=ttk.Treeview(shell,columns=names,show="headings",height=height)
        for name,title,width in columns:
            tree.heading(name,text=title)
            tree.column(name,width=width,minwidth=55,anchor="center",stretch=True)
        ybar=ttk.Scrollbar(shell,orient="vertical",command=tree.yview)
        xbar=ttk.Scrollbar(shell,orient="horizontal",command=tree.xview)
        tree.configure(yscrollcommand=ybar.set,xscrollcommand=xbar.set)
        tree.grid(row=0,column=0,sticky="nsew")
        ybar.grid(row=0,column=1,sticky="ns")
        xbar.grid(row=1,column=0,sticky="ew")
        shell.rowconfigure(0,weight=1)
        shell.columnconfigure(0,weight=1)
        return tree

    def _log(self, message):
        self.log.insert("end",time.strftime("%H:%M:%S ")+message+"\n")
        self.log.see("end")

    def _copy_log(self):
        self.clipboard_clear()
        self.clipboard_append(self.log.get("1.0","end-1c"))

    def _connect(self):
        try:
            self.link.submit("connect",self.host.get().strip(),int(self.port.get()),int(self.unit.get()))
        except ValueError as exc:
            messagebox.showerror("Connection",str(exc))

    def _command(self,opcode,mask=7,fields=None):
        if self.xy_cycle_active:
            if opcode==6:
                self._stop_xy_cycle("STOP ALL pressed")
            else:
                messagebox.showwarning("Random XY test active","Stop the test before sending another command.")
                return
        if self.state is None:
            messagebox.showwarning("Not connected","Connect to CODESYS first.")
            return
        if self.pending and opcode != 6:
            messagebox.showwarning("Command active","Wait for the current command or press STOP ALL.")
            return
        if self.state["flags"] & 1 and opcode not in (5,6):
            messagebox.showwarning("PSoC busy","The current motion is not DONE yet. STOP ALL remains available.")
            return
        self.link.submit("command",opcode,mask,fields or {})

    def _jog(self,mask,sign):
        try:
            step=int(self.steps.get())*sign
            if not 1 <= abs(step) <= 1000000:
                raise ValueError("Step counts must be 1..1000000")
            speed=int(self.speed.get()); accel=int(self.accel.get())
            if not 1 <= speed <= 3000 or not 1 <= accel <= 65535:
                raise ValueError("Speed/acceleration outside allowed range")
            hi,lo=pair(step)
            self._command(9,mask,{3:hi,4:lo,5:speed,6:accel})
        except ValueError as exc:
            messagebox.showerror("Jog setting",str(exc))

    def _confirm_home(self,mask,offset):
        label="HOME + OFFSET" if offset else "HOME"
        if messagebox.askyesno("Confirm homing",f"{label} J{mask.bit_length()}? Ensure the path is clear and E-stop is available."):
            opcode, selected_mask = self._home_request(mask, offset)
            self._command(opcode, selected_mask)

    @staticmethod
    def _home_request(mask, offset):
        """Keep per-axis HOME and HOME+OFFSET masks unchanged end-to-end."""
        if mask not in (1, 2, 4, 7):
            raise ValueError("Homing mask must select J1, J2, J3, or all axes")
        return (8 if offset else 7), mask

    def _confirm_home_all(self):
        if messagebox.askyesno("Confirm homing", "HOME + OFFSET all 3 axes? Ensure all paths are clear and E-stop is available."):
            opcode, selected_mask = self._home_request(7, True)
            self._command(opcode, selected_mask)

    def _cart_move(self,include_z):
        try:
            coords=[round(float(v.get())*1000) for v in (self.x,self.y,self.z)]
            if any(abs(v)>2000000000 for v in coords):
                raise ValueError("Target outside representable range")
            elbow=int(self.elbow.get())
            if elbow not in (-1,0,1):
                raise ValueError("Elbow must be -1, 0 or 1")
            fields={5:int(self.speed.get()),6:int(self.accel.get()),15:elbow,16:int(include_z)}
            for index,value in zip((9,11,13),coords):
                fields[index],fields[index+1]=pair(value)
            if messagebox.askyesno("Confirm Cartesian move",f"Move to X={self.x.get()} cm, Y={self.y.get()} cm"+(f", Z={self.z.get()} mm" if include_z else "")+"?\nCODESYS will apply guard rails."):
                self._command(10,7 if include_z else 3,fields)
        except ValueError as exc:
            messagebox.showerror("Cartesian target",str(exc))

    def _start_xy_cycle(self):
        try:
            if self.xy_cycle_active:
                raise ValueError("Random XY test is already running")
            s=self.state
            if s is None or not self.link.connected:
                raise ValueError("Connect to the local CODESYS server first")
            if self.pending:
                raise ValueError("Wait for the pending GUI command to finish")
            if not (s["flags"] & (1<<3)):
                raise ValueError("PLC Control Enable is OFF")
            if not (s["flags"] & (1<<4)):
                raise ValueError("CODESYS motion link is not ready")
            if s["fault"] or s["state"] not in (0,3) or (s["flags"] & 1) or s["home_phase"]:
                raise ValueError("Robot must be IDLE or DONE with no fault, active command, or homing sequence")
            if (s["mask"] & 0x3)!=0x3:
                raise ValueError("J1 and J2 must both be online")
            if (s["homed"] & 0x3)!=0x3:
                raise ValueError("Home J1 and J2 before starting the random XY test")
            if s["released"] & 0x3:
                raise ValueError("Hold J1 and J2 before starting the random XY test")

            x_min=float(self.xy_x_min.get())
            x_max=float(self.xy_x_max.get())
            y_min=float(self.xy_y_min.get())
            y_max=float(self.xy_y_max.get())
            point_count=int(self.xy_points_per_cycle.get())
            min_separation=float(self.xy_min_separation.get())
            speed=int(self.xy_speed.get())
            acceleration=int(self.xy_acceleration.get())
            elbow=int(self.xy_elbow.get())
            if not all(math.isfinite(value) for value in (x_min,x_max,y_min,y_max,min_separation)):
                raise ValueError("Workspace bounds and minimum spacing must be finite numbers")
            if not 4<=point_count<=12:
                raise ValueError("Points per lap must be 4..12")
            if not 1<=speed<=MAX_CONTROLLER_SPEED_RPM:
                raise ValueError(f"Test speed must be 1..{MAX_CONTROLLER_SPEED_RPM} RPM")
            if not 1<=acceleration<=255:
                raise ValueError("Acceleration must be 1..255")
            if elbow not in (-1,0,1):
                raise ValueError("Elbow mode must be -1, 0, or 1")
            profile=json.loads(PROFILE.read_text(encoding="utf-8"))
            targets=build_xy_random_points(
                x_min,x_max,y_min,y_max,point_count,min_separation,elbow,profile)
        except (ValueError,KeyError,TypeError,OSError,json.JSONDecodeError) as exc:
            messagebox.showerror("Random XY test",str(exc))
            return

        points_text="\n".join(f"  {index+1:02d}: X={x:.2f}, Y={y:.2f} cm"
                               for index,(x,y) in enumerate(targets))
        prompt=(f"Start random J1/J2 point cycle in X=[{x_min:.1f},{x_max:.1f}], "
                f"Y=[{y_min:.1f},{y_max:.1f}] cm?\n{point_count} points/lap, at least "
                f"{min_separation:.1f} cm apart, {speed} RPM. Each lap gets a new random set.\n\n"
                f"First set:\n{points_text}\n\n" +
                ("CAUTION: speed is above 60 RPM. This is substantially faster than the previously tested range; "
                 "verify the mechanism is clear and be ready to use the physical E-stop.\n\n"
                 if speed>60 else "") +
                "The first target may be far from the current pose. Confirm the listed points, full "
                "workspace/path clearance, and physical E-stop before starting. STOP TEST finishes "
                "the current point; STOP ALL interrupts motion.")
        if not messagebox.askyesno("Confirm random XY cycle",prompt):
            return
        self.xy_cycle_targets=targets
        self.xy_cycle_index=0
        self.xy_cycle_sequence_before=int(s["sequence"])
        self.xy_cycle_gui_sequence=0
        self.xy_cycle_speed_rpm=speed
        self.xy_cycle_acceleration=acceleration
        self.xy_cycle_elbow=elbow
        self.xy_cycle_bounds=(x_min,x_max,y_min,y_max)
        self.xy_cycle_min_separation=min_separation
        self.xy_cycle_point_count=point_count
        self.xy_cycle_profile=profile
        self.xy_cycle_waiting=False
        self.xy_cycle_active=True
        self._set_xy_cycle_controls(True)
        self.xy_cycle_status.set("Starting · waiting for first guarded move")
        self._log(f"Random XY cycle started: X=[{x_min:.2f},{x_max:.2f}] Y=[{y_min:.2f},{y_max:.2f}] cm; "
                  f"points/lap={point_count}, spacing≥{min_separation:.2f} cm, speed={speed} RPM")
        self.after(50,self._send_xy_cycle_point)

    def _set_xy_cycle_controls(self,active):
        entry_state="disabled" if active else "normal"
        for widget in self.xy_cycle_input_widgets:
            widget.configure(state=entry_state)
        if self.xy_cycle_elbow_combo is not None:
            self.xy_cycle_elbow_combo.configure(state="disabled" if active else "readonly")
        if self.xy_cycle_start_button is not None:
            self.xy_cycle_start_button.configure(state="disabled" if active else "normal")

    def _send_xy_cycle_point(self):
        if not self.xy_cycle_active:
            return
        s=self.state
        if s is None or not self.link.connected:
            self._stop_xy_cycle("Connection lost; cycle stopped")
            return
        if s["fault"] or s["state"] in (4,5):
            self._stop_xy_cycle(f"Controller fault {s['fault']}; cycle stopped")
            return
        if (not (s["flags"] & (1<<3)) or not (s["flags"] & (1<<4)) or
                (s["mask"] & 0x3)!=0x3 or (s["homed"] & 0x3)!=0x3 or
                (s["released"] & 0x3) or s["home_phase"]):
            self._stop_xy_cycle("Link/control/online/home safety precondition changed")
            return
        if self.pending:
            self.after(150,self._send_xy_cycle_point)
            return
        if (s["flags"] & 1) or s["state"] not in (0,3):
            self._stop_xy_cycle(f"Controller is not ready for next point (state={s['state']})")
            return

        x_cm,y_cm=self.xy_cycle_targets[self.xy_cycle_index]
        fields={5:self.xy_cycle_speed_rpm,6:self.xy_cycle_acceleration,
                15:self.xy_cycle_elbow,16:0}
        for address,value in ((9,round(x_cm*1000)),(11,round(y_cm*1000)),
                              (13,0)):
            fields[address],fields[address+1]=pair(value)
        self.xy_cycle_sequence_before=int(s["sequence"])
        self.xy_cycle_gui_sequence=0
        self.xy_cycle_sent_at=time.monotonic()
        self.xy_cycle_waiting=True
        self.xy_cycle_status.set(f"Sending point {self.xy_cycle_index+1}/{len(self.xy_cycle_targets)} · waiting for DONE")
        self._log(f"XY cycle point {self.xy_cycle_index+1}/{len(self.xy_cycle_targets)}: X={x_cm:.3f} cm Y={y_cm:.3f} cm")
        self.link.submit("command",10,3,fields)

    def _tick_xy_cycle(self,s):
        if not self.xy_cycle_active or not self.xy_cycle_waiting:
            return
        if s["fault"] or s["state"] in (4,5):
            self._stop_xy_cycle(f"Motion ended abnormally (state={s['state']}, fault={s['fault']})")
            return
        if (not (s["flags"] & (1<<3)) or not (s["flags"] & (1<<4)) or
                (s["mask"] & 0x3)!=0x3 or (s["homed"] & 0x3)!=0x3 or
                (s["released"] & 0x3) or s["home_phase"]):
            self._stop_xy_cycle("Link/control/online/home safety precondition changed")
            return

        if self.xy_cycle_gui_sequence and s["ack"]==self.xy_cycle_gui_sequence:
            if s["reject"] or s["fb_reject"]:
                self._stop_xy_cycle(f"PLC rejected target (GUI reject={s['reject']}, controller reject={s['fb_reject']})")
                return
        motion_sequence=int(s["sequence"])
        if motion_sequence!=self.xy_cycle_sequence_before and int(s["psoc_ack"])==motion_sequence:
            if s["state"] in (0,3):
                self.xy_cycle_waiting=False
                self.xy_cycle_index=(self.xy_cycle_index+1)%len(self.xy_cycle_targets)
                if self.xy_cycle_index==0:
                    previous_target=self.xy_cycle_targets[-1]
                    try:
                        x_min,x_max,y_min,y_max=self.xy_cycle_bounds
                        self.xy_cycle_targets=build_xy_random_points(
                            x_min,x_max,y_min,y_max,self.xy_cycle_point_count,
                            self.xy_cycle_min_separation,self.xy_cycle_elbow,
                            self.xy_cycle_profile,avoid_points=[previous_target])
                    except (ValueError,KeyError,TypeError) as exc:
                        self._stop_xy_cycle(f"Could not generate next safe random set: {exc}")
                        return
                    self._log("Random XY lap completed; generated a fresh separated point set")
                self.xy_cycle_status.set(f"DONE · next point {self.xy_cycle_index+1}/{len(self.xy_cycle_targets)}")
                self.after(150,self._send_xy_cycle_point)
                return
        elapsed=time.monotonic()-self.xy_cycle_sent_at
        if not self.xy_cycle_gui_sequence and elapsed>5.0:
            self._stop_xy_cycle("GUI command was not sent within 5 s")
        elif self.xy_cycle_gui_sequence and elapsed>5.0 and s["ack"]!=self.xy_cycle_gui_sequence:
            self._stop_xy_cycle("Local CODESYS did not acknowledge the target")
        elif elapsed>60.0:
            self._stop_xy_cycle("Target did not reach DONE within 60 s",stop_all=True)

    def _stop_xy_cycle(self,reason="Stopped by operator",stop_all=False):
        was_active=self.xy_cycle_active
        self.xy_cycle_active=False
        self.xy_cycle_waiting=False
        self._set_xy_cycle_controls(False)
        self.xy_cycle_status.set("Stopped" if reason=="Stopped by operator" else f"Stopped · {reason}")
        if was_active:
            self._log("XY cycle stopped: "+reason)
        if stop_all and self.state is not None and self.link.connected:
            self._command(6,7)

    def _point_command(self,opcode):
        try:
            number=int(self.point.get())
            if not 1<=number<=8: raise ValueError("Point must be 1..8")
            self._command(opcode,7,{17:number})
        except ValueError as exc:
            messagebox.showerror("Teach point",str(exc))

    def _io_command(self,opcode,channel,value):
        try:
            ch=int(channel.get()); val=int(value.get())
            if opcode==15:
                if not 1<=ch<=16: raise ValueError("DO channel must be 1..16")
                if val not in (0,1): raise ValueError("DO value must be 0 or 1")
            elif opcode==16:
                if not 1<=ch<=4: raise ValueError("AO channel must be 1..4")
                low,high=(0,10000) if ch<=2 else (4000,20000)
                if not low<=val<=high:
                    unit="mV" if ch<=2 else "mA×1000"
                    raise ValueError(f"AO channel {ch} value must be {low}..{high} {unit}")
            else:
                raise ValueError("Unsupported I/O command")
            self._command(opcode,7,{18:ch,19:val})
        except ValueError as exc:
            messagebox.showerror("I/O",str(exc))

    def _set_home_speeds(self):
        try:
            values=[int(v.get()) for v in self.home_speeds]
            if any(v<1 or v>1000 for v in values): raise ValueError("Home RPM must be 1..1000")
            self._command(17,7,{20:values[0],21:values[1],22:values[2]})
        except ValueError as exc:
            messagebox.showerror("Homing speed",str(exc))

    def _preview(self):
        self.canvas.delete("all")
        try:
            x=float(self.x.get()); y=float(self.y.get())
            profile=json.loads(PROFILE.read_text(encoding="utf-8"))
            l1=float(profile["l1_cm"]); l2=float(profile["l2_cm"])
            radius=math.hypot(x,y)
            if radius>l1+l2 or radius<abs(l1-l2): raise ValueError("Target outside geometric reach")
            cos2=max(-1,min(1,(radius*radius-l1*l1-l2*l2)/(2*l1*l2)))
            q2=math.acos(cos2)
            if int(self.elbow.get())==0: q2=-q2
            q1=math.atan2(y,x)-math.atan2(l2*math.sin(q2),l1+l2*math.cos(q2))
            w=max(self.canvas.winfo_width(),580); h=max(self.canvas.winfo_height(),520)
            cx=w/2; cy=h/2; scale=min(w,h)*0.42/(l1+l2)
            ex=cx+l1*math.cos(q1)*scale; ey=cy-l1*math.sin(q1)*scale
            tx=ex+l2*math.cos(q1+q2)*scale; ty=ey-l2*math.sin(q1+q2)*scale
            self.canvas.create_oval(cx-(l1+l2)*scale,cy-(l1+l2)*scale,cx+(l1+l2)*scale,cy+(l1+l2)*scale,outline="#d5e4ef",dash=(4,4))
            self.canvas.create_line(cx,cy,ex,ey,fill="#1c6ca8",width=7)
            self.canvas.create_line(ex,ey,tx,ty,fill="#19a383",width=7)
            for px,py in ((cx,cy),(ex,ey),(tx,ty)):
                self.canvas.create_oval(px-5,py-5,px+5,py+5,fill="#ef8d38")
            self.canvas.create_text(12,12,anchor="nw",text=f"Preview only: J1 {math.degrees(q1):.2f}°, J2 {math.degrees(q2):.2f}°; PLC validates move",fill="#345")
        except Exception as exc:
            self.canvas.create_text(12,12,anchor="nw",text=str(exc),fill="#b33")

    def _drain(self):
        try:
            while True:
                name,payload=self.events.get_nowait()
                if name in ("connected","status"):
                    self.state=payload
                    if name=="connected":
                        self.connection.set(f"Connected {self.host.get()}:{self.port.get()}")
                        self._log("Connected to local CODESYS Modbus server")
                    self._render(payload)
                elif name=="sent":
                    sequence,op,mask=payload
                    self.pending=(sequence,time.monotonic())
                    if self.xy_cycle_active and self.xy_cycle_waiting and op==10 and mask==3:
                        self.xy_cycle_gui_sequence=sequence
                    self._log(f"Sent GUI sequence={sequence} op={op} mask=0x{mask:02X}")
                elif name in ("lost","disconnected"):
                    if self.xy_cycle_active:
                        self._stop_xy_cycle("Connection lost; no further XY points will be sent")
                    self.state=None;self.pending=None;self.connection.set("Disconnected")
                    self._update_operating_status(None)
                    self._log("Connection lost: "+str(payload) if name=="lost" else "Disconnected")
                elif name=="error":
                    self._log("ERROR: "+payload)
                    if self.xy_cycle_active and self.xy_cycle_waiting:
                        self._stop_xy_cycle("Modbus command error; no further points will be sent")
        except queue.Empty:
            pass
        self.after(20,self._drain)

    def _render(self,s):
        self._record_trends(s)
        self._update_operating_status(s)
        self.summary.set(f"PLC state={s['state']} fault={s['fault']} mask=0x{s['mask']:02X} | GUI ack={s['ack']} reject={s['reject']} | PSoC seq={s['sequence']}/{s['psoc_ack']} | RTU={s['rtu'][0]}/{s['rtu'][1]}")
        for i in range(3):
            self.axes[i].set(f"Actual  {s['actual'][i]:>10}\nTarget  {s['target'][i]:>10}\nRPM     {s['rpm'][i]:>10}\nDrive   {s['drive'][i]:>10}")
        self._render_io(s)
        if self.pending:
            seq,started=self.pending
            if s['ack']==seq:
                self._log(f"PLC accepted GUI sequence {seq}; PLC reject={s['reject']}, controller reject={s['fb_reject']}")
                self.pending=None
            elif time.monotonic()-started>5:
                self._log(f"GUI sequence {seq} not acknowledged within 5 s")
                self.pending=None
        self._tick_xy_cycle(s)

    def _update_operating_status(self,s):
        if s is None:
            self.motion_status.set("ROBOT STATE  DISCONNECTED")
            self.control_status.set("PLC CONTROL  UNKNOWN")
            self.motion_badge.configure(bg="#64748b")
            self.control_badge.configure(bg="#64748b")
            return

        state=int(s["state"])
        label,color=MOTION_STATES.get(state,(f"UNKNOWN ({state})","#64748b"))
        fault=int(s["fault"])
        if fault and state!=4:
            label=f"FAULT 0x{fault:04X}"
            color="#b91c1c"
        elif state==4 and fault:
            label=f"FAULT 0x{fault:04X}"
        self.motion_status.set(f"ROBOT STATE  {label}")
        self.motion_badge.configure(bg=color)

        enabled=bool(int(s["flags"]) & (1<<3))
        self.control_status.set("PLC CONTROL  ENABLED" if enabled else "PLC CONTROL  DISABLED")
        self.control_badge.configure(bg="#15803d" if enabled else "#64748b")

    def _record_trends(self,s):
        sample_time=float(s.get("_sample_time",time.monotonic()))
        for axis,history in enumerate(self.trend_history):
            ina_status=int(s["ina_status"][axis])
            ina_valid=(s["map_version"]==EXPECTED_GATEWAY_MAP_VERSION and
                       (ina_status & 0x0001)!=0 and (ina_status & 0x0002)==0 and
                       (ina_status & 0x0004)!=0 and (ina_status & 0x0008)==0)
            current=float(s["ina_current_ma"][axis]) if ina_valid else None
            # One history point per received combined status image. This keeps
            # position, measured RPM, and INA current on the same 40 ms cadence.
            history.append((sample_time,int(s["actual"][axis]),
                            int(s["rpm"][axis]),current))
        self._draw_trends()

    def _clear_trends(self):
        for history in self.trend_history:
            history.clear()
        self._draw_trends()

    def _draw_trends(self):
        canvas=getattr(self,"trend_canvas",None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        width=max(canvas.winfo_width(),640)
        height=max(canvas.winfo_height(),360)
        try:
            window_seconds=max(1,int(self.trend_window.get()))
        except (ValueError,tk.TclError):
            window_seconds=120
        now=time.monotonic()
        outer_top=8
        panel_gap=8
        panel_height=(height-2*outer_top-2*panel_gap)/3
        left=92
        right=145
        plot_width=max(10,width-left-right-10)

        for axis,history in enumerate(self.trend_history):
            panel_top=outer_top+axis*(panel_height+panel_gap)
            panel_bottom=panel_top+panel_height
            canvas.create_rectangle(5,panel_top,width-5,panel_bottom,
                                    fill="#182336",outline="#34445c")
            visible=[point for point in history if now-point[0]<=window_seconds]
            if visible:
                latest=visible[-1]
                current_text=(f"{latest[3]:.1f} mA" if latest[3] is not None else "invalid / uncal")
                heading=f"J{axis+1}     POS {latest[1]:,} counts     SPEED {latest[2]} RPM"
            else:
                current_text="waiting"
                heading=f"J{axis+1}     waiting for CODESYS status"
            canvas.create_text(15,panel_top+8,anchor="nw",text=heading,
                               fill="#e8eef8",font=("Segoe UI",10,"bold"))
            canvas.create_line(width-365,panel_top+14,width-343,panel_top+14,
                               fill="#55d6be",width=2)
            canvas.create_text(width-337,panel_top+8,anchor="nw",text="position",
                               fill="#a9b8cc",font=("Segoe UI",9))
            canvas.create_line(width-252,panel_top+14,width-230,panel_top+14,
                               fill="#ffad5c",width=2)
            canvas.create_text(width-224,panel_top+8,anchor="nw",text="speed",
                               fill="#a9b8cc",font=("Segoe UI",9))
            canvas.create_line(width-160,panel_top+14,width-138,panel_top+14,
                               fill="#c792ea",width=2)
            canvas.create_text(width-132,panel_top+8,anchor="nw",text=f"INA {current_text}",
                               fill="#a9b8cc",font=("Segoe UI",9))

            plot_top=panel_top+32
            plot_bottom=panel_bottom-20
            if plot_bottom<=plot_top:
                continue
            positions=[point[1] for point in visible]
            speeds=[point[2] for point in visible]
            currents=[point[3] for point in visible if point[3] is not None]
            pmin,pmax=self._trend_range(positions)
            smin,smax=self._trend_range(speeds)
            cmin,cmax=self._trend_range(currents)
            plot_right=left+plot_width

            for tick in range(5):
                fraction=tick/4
                y=plot_bottom-fraction*(plot_bottom-plot_top)
                pvalue=pmin+fraction*(pmax-pmin)
                svalue=smin+fraction*(smax-smin)
                cvalue=cmin+fraction*(cmax-cmin)
                canvas.create_line(left,y,plot_right,y,fill="#34445c")
                canvas.create_text(left-7,y,anchor="e",text=f"{pvalue:,.0f}",
                                   fill="#55d6be",font=("Segoe UI",8))
                canvas.create_text(plot_right+5,y,anchor="w",text=f"{svalue:.0f}",
                                   fill="#ffad5c",font=("Segoe UI",8))
                canvas.create_text(plot_right+62,y,anchor="w",
                                   text=(f"{cvalue:.1f}" if currents else "—"),
                                   fill="#c792ea",font=("Segoe UI",8))
            canvas.create_line(left,plot_top,left,plot_bottom,fill="#55d6be")
            canvas.create_line(plot_right,plot_top,plot_right,plot_bottom,fill="#ffad5c")
            canvas.create_line(plot_right+56,plot_top,plot_right+56,plot_bottom,fill="#c792ea")

            for tick,label in ((0,f"-{window_seconds}s"),(0.5,f"-{window_seconds//2}s"),(1,"now")):
                x=left+tick*plot_width
                canvas.create_line(x,plot_top,x,plot_bottom,fill="#26354a",dash=(2,4))
                canvas.create_text(x,plot_bottom+3,anchor="n",text=label,
                                   fill="#a9b8cc",font=("Segoe UI",8))
            if len(visible)<2:
                continue
            position_coords=[]
            speed_coords=[]
            current_segments=[]
            current_coords=[]
            for timestamp,position,rpm,current in visible:
                x=left+max(0.0,min(1.0,(timestamp-(now-window_seconds))/window_seconds))*plot_width
                py=plot_bottom-(position-pmin)/(pmax-pmin)*(plot_bottom-plot_top)
                sy=plot_bottom-(rpm-smin)/(smax-smin)*(plot_bottom-plot_top)
                position_coords.extend((x,py))
                speed_coords.extend((x,sy))
                if current is None:
                    if len(current_coords)>=4:
                        current_segments.append(current_coords)
                    current_coords=[]
                else:
                    cy=plot_bottom-(current-cmin)/(cmax-cmin)*(plot_bottom-plot_top)
                    current_coords.extend((x,cy))
            if len(current_coords)>=4:
                current_segments.append(current_coords)
            canvas.create_line(*position_coords,fill="#55d6be",width=2,smooth=False)
            canvas.create_line(*speed_coords,fill="#ffad5c",width=2,smooth=False)
            for segment in current_segments:
                canvas.create_line(*segment,fill="#c792ea",width=2,smooth=False)

    @staticmethod
    def _trend_range(values):
        if not values:
            return -1.0,1.0
        low=float(min(values))
        high=float(max(values))
        span=high-low
        padding=max(span*0.08,1.0 if abs(low)<10000 else abs(low)*0.005)
        return low-padding,high+padding

    @staticmethod
    def _quality(value, map_version=EXPECTED_GATEWAY_MAP_VERSION):
        # A zero/unknown status word is not evidence that the physical channel
        # is invalid when the gateway is still publishing its legacy data but
        # not the V5 quality/status extension.
        if map_version != EXPECTED_GATEWAY_MAP_VERSION:
            return f"STATUS UNAVAILABLE (gateway map v{map_version}; need v{EXPECTED_GATEWAY_MAP_VERSION})"
        flags=["VALID" if value & 0x0001 else "INVALID"]
        if value & 0x0002: flags.append("OVER-RANGE")
        flags.append("CALIBRATED" if value & 0x0004 else "UNCAL")
        if value & 0x0008: flags.append("STALE")
        return " / ".join(flags)

    def _render_io(self,s):
        di=s["di"] & 0xFFFF
        do=s["do"] & 0xFFFF
        for ch in range(1,17):
            self.di_do_tree.item(
                f"dio{ch}",
                values=(f"{ch:02d}","ON" if di & (1 << (ch-1)) else "OFF",
                        "ON" if do & (1 << (ch-1)) else "OFF"))

        for ch in range(4):
            ai_value=s["ai_value"][ch]
            ai_display=(f"{ai_value/1000.0:.3f} V" if ch<2 else f"{ai_value/1000.0:.3f} mA")
            ao_command=s["ao_command"][ch]
            ao_applied=s["ao_applied"][ch]
            ao_set=(f"{ao_command/1000.0:.3f} V" if ch<2 else f"{ao_command/1000.0:.3f} mA")
            ao_value=(f"{ao_applied/1000.0:.3f} V" if ch<2 else f"{ao_applied/1000.0:.3f} mA")
            self.ai_ao_tree.item(
                f"aio{ch+1}",
                values=(ch+1,s["ai_raw"][ch],ai_display,self._quality(s["ai_status"][ch],s["map_version"]),s["ai_age"][ch],
                        ao_set,ao_value,self._quality(s["ao_status"][ch],s["map_version"])))

        for ch in range(3):
            mask=s["ina_mask"][ch]
            conversion="READY" if mask & 0x0008 else "WAIT"
            if mask & 0x0004: conversion += " / OVERFLOW"
            self.ina_tree.item(
                f"ina{ch+1}",
                values=(ch+1,f"{s['ina_current_ma'][ch]:.3f}",f"{s['ina_bus_v'][ch]:.3f}",
                        f"{s['ina_power_mw'][ch]:.3f}",self._quality(s["ina_status"][ch],s["map_version"]),
                        conversion,s["ina_age"][ch]))

        ready=s["io_ready"]
        ready_text=(f"DI expander={'OK' if ready&1 else 'OFF'}  "
                    f"DO expander={'OK' if ready&2 else 'OFF'}  "
                    f"DAC={'OK' if ready&4 else 'OFF'}  "
                    f"INA1={'OK' if ready&8 else 'OFF'} INA2={'OK' if ready&16 else 'OFF'} INA3={'OK' if ready&32 else 'OFF'}")
        self.io_summary.set(
            f"DI=0x{di:04X}  DO=0x{do:04X}  I/O ready=0x{ready:04X}  |  {ready_text}  |  "
            f"Gateway map v{s['map_version']} status=0x{s['gateway_status']:04X}  "
            f"PLC command age={s['plc_command_age']} ms")

    def _close(self):
        if self.close_pending:
            return
        if self.xy_cycle_active:
            if self.link.connected and self.state is not None:
                if not messagebox.askyesno(
                        "XY cycle active",
                        "Send STOP ALL before closing the GUI? The stop is sent over Modbus; "
                        "keep the physical E-stop available."):
                    return
                self._stop_xy_cycle("GUI closing; STOP ALL requested")
                self._command(6,7)
                self.close_pending = True
                self.after(1200,self._finish_close)
                return
            messagebox.showwarning(
                "No controller connection",
                "The XY cycle is active but STOP ALL cannot be sent. Use the physical E-stop if motion continues.")
            self._stop_xy_cycle("GUI closing without controller connection")
        self._finish_close()

    def _finish_close(self):
        self.link.submit("close")
        self.destroy()


if __name__=="__main__":
    App().mainloop()
