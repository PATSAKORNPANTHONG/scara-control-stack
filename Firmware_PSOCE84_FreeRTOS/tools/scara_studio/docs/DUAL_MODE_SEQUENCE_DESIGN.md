# Design Document: Dual-Mode Program Sequence (CodeSys + Direct PSoC)
> **Direct Move XY coordinated RPM — 2026-10-17 (OFFLINE_TESTED; scoped audit PASS_WITH_NOTES)**
>
> Owner: Senior integration; Executor owns Direct service changes; a separate Executor owns focused wire-payload tests; Auditor reviews the integrated result. Direct Move XY uses the legacy `psoc_mks_modbus_tcp_gui.py::plan_coordinated_speeds` distance-proportional RPM policy, calculated from fresh actual encoder counts and the final absolute target. The longest moving selected axis uses the requested RPM; shorter axes use proportional integer RPM, bounded to 1..requested RPM. The original selected mask, targets, acceleration, timeout and correlated ACK/DONE identity remain authoritative. RPM travels in existing HR109..111; no new firmware register or motion command is introduced.
>
> This matches nominal constant-speed travel times. Each MKS drive still controls acceleration/deceleration and receives its command sequentially over RS-485; identical physical start/arrival times and Cartesian interpolation are not guaranteed. Move Z remains a single-axis count move. Existing Teach encoder targets already include their captured mechanical coupling; the speed planner does not add compensation a second time. No live motion, installation or firmware flash was performed.
>
> Completed: implementation Executor (`psoc_direct.py`), tests Executor (`test_direct_coordinated_move.py` and the existing signed-target RPM assertion), Senior integration/documentation, independent Luna/xhigh read-only audit (`PASS_WITH_NOTES`, no blocking scoped findings). Final focused run: **70 passed in 0.73 s**, covering new coordinated moves, existing sequence service/runner and Direct panel dispatch. The exact test command and broader regression limitations are recorded in [Move XY verification](MOVE_XY_COORDINATED_VERIFICATION_20261017.md). Full regression is **not green**: an older Home test imports a removed register constant; six unrelated failing tests reproduce with the new planner disabled; a repeat remainder run stopped at 88% with a native Qt access violation, while that panel module passes in isolation. Packaged as **0.1.50** on user request; standalone/installer builds and isolated 12-second startup passed. Post-version checks: 70 focused tests and 12 packaging/runtime tests passed. See `../PACKAGING.md` for artifacts and hashes. Next step: compare physical J1/J2 arrival timing in an authorized unloaded target run.

> **Program workflow update — 0.1.35 (2026-10-13, built and offline verified; target verification pending)**
>
> Program provides the existing connection, Arm/Disarm, Reset Fault and STOP controls in one page. Connect/Arm remain explicit operator actions and reuse the existing command owner. Direct Run collects per-run consent and validates an isolated physical-execution copy; the saved `simulation_only` flag is preserved. The obsolete physical checkbox is hidden and inert. Startup is a minimal Direct draft with one 100 ms Delay, no physical action, no automatically loaded simulation or connection. Simulation navigation is removed; legacy simulator APIs remain internal.
>
> Both palettes expose the same seven labels. CODESYS On/Off remains a single-channel `set_do`; XY remains Cartesian pose and Z is mm, while Direct moves use encoder counts and grouped DO. CODESYS finite whole-sequence loops compile by bounded expansion with per-cycle source locations and the existing 256-row capacity. Continuous count0 is Direct-only. Existing PLC commissioning/capability gates still apply.
>
> During a physical sequence the tree stays readable/selectable, active Direct blocks use blue-gray, and document mutations (including Teach and profile binding) remain locked. Validation uses a short summary with full details in its tooltip; actual incompatible legacy blocks are not silently converted.

> **Current scope — Simple Direct Sequencer (2026-10-13, 0.1.34 built and offline verified; target commissioning pending)**
>
> The current user request narrows Direct mode to Set DO On, Set DO Off, Move XY, Move Z, Delay, For Loop, and Sequence Loop. XY means absolute J1/J2 encoder targets; Z means absolute J3 encoder target. It does not mean Cartesian interpolation, synchronized arrival, or millimeters. Teach stores signed encoder counts and source provenance without inventing a pose. Vacuum and Analog remain outside this Direct sequencer; existing manual panels and CODESYS documents are separate consumers.
>
> `set_do_group` carries unique one-based channels and one boolean value. Output names are document-local `do_names`. Group writes use one exact FC16 to new HR120/121 (mask/value), advertised by IR81 bit6; unsupported firmware must refuse the action rather than write sequentially. The masked operation preserves unselected coils and rejects damaged bits `0x24FF`. Existing addresses remain stable; holding count is122. Map v7 appends the four verified Home Config masks at IR121..124, making the FC04 snapshot 125 words so Studio can cache CMD8 results without a second armed FC03 request. FC06, partial and broader writes touching the extension are rejected. This capability requires the updated firmware before target use.
>
> Count moves use the existing CMD_MOVE_J mailbox with mask3 for XY and mask4 for Z, high-word-first signed32 targets, RPM and acceleration. They require fresh selected-axis feedback and previously correlated Enable DONE; no auto-enable occurs. The runner receives an immutable sequence/command/mask/session ticket only after the matching FC16 echo, then waits for fresh matching CMD_MOVE_J DONE with no fault. Transport ACK is not motion completion.
>
> Whole-sequence `sequence_loop_count` defaults to1;0 means continuous until STOP; nested `repeat` is the For Loop. Interpretation is bounded and driven by the existing worker/timer, without expanding all iterations. Manual Connect/Arm, explicit Run confirmation, STOP priority, stale/fault/session gates, and unknown-outcome lock remain. The previous 0.1.33 package below is historical evidence, not verification of this new scope.

> **Implementation disposition — 2026-10-13 (candidate 0.1.33)**
>
> This record supersedes the aspirational snippets and assumptions below wherever they conflict. Sections 4.2–4.4, 6, 7, and 9 contain the original proposal; their example `StructuredTextCompiler`, per-block gateway calls, synchronous polling/sleeps, automatic Direct connect/arm, and motion/vacuum examples are **not implemented APIs or instructions** and must not be copied into the product.
>
> **Implemented in Studio:** the sequence document has an undoable `CodeSys PLC` / `Direct PSoC` selector. Older documents without `execution_mode` remain CodeSys on open and are not mutated until an edit. The main window dispatches the selected mode after its mode-specific validation and explicit confirmation. A bilingual execution status panel reports state and progress; STOP is routed to the mode's existing owner, and an unresolved PLC outcome cannot fall through to the simulator's STOP. Editing and save/open actions stay locked while the physical execution is active or unresolved.
>
> **CodeSys path:** CodeSys does not compile Structured Text per run. Studio compiles the existing fixed-WORD program image and uses `LiveSessionLifecycle` for correlated acquire, upload, commit, RUN, lease renewal, STOP/pause/resume, terminal status, and release. Requests pass through the already serialized shared monitor worker with a single-use, exact-request authorization gate. The current PLC visual-program capability mask is zero, so current-target live sequence start is blocked before HELLO/write; this source change does not change the PLC project or commission that path.
>
> **Direct PSoC path:** the asynchronous sequence runner reuses the Direct panel's existing service, worker queue, connection, manual Arm state, session identity, and telemetry. Studio does not auto-connect or auto-arm. The Sequence Editor exposes an undoable **Allow physical Direct I/O (DO/AO only)** opt-in that clears `simulation_only` for Direct documents; this prototype path does not require a CODESYS machine binding. Each Run still requires a live Direct connection, manual Arm, fresh safety gates, and explicit operator confirmation. CODESYS documents retain the machine-binding requirement. Supported blocks are healthy-channel `set_do`, `set_ao`, `wait_time`, fresh/quality-checked `wait_di`, and `repeat`. Each output block waits for its matching Modbus transaction response; that response is not physical output or actuator completion. `move_point`, `move_z`, named `vacuum`, and `vacuum_cycle` are rejected: Direct pose conversion/kinematics and motion sequencing are not commissioned, the tool-to-DO map fingerprint is `00000000`, and vacuum-cycle outputs include disabled channels. The existing user-reported damaged output set DO1–DO8, DO11, and DO14 remains blocked at validation and command boundaries.
>
> **Safety and evidence:** stale feedback, mode mismatch, missing identity/capabilities, other active command producers, changed sessions, uncorrelated/late acknowledgements, and uncertain outcomes fail closed. A Direct sequence requires the operator to connect and arm manually and confirm exclusive command ownership. STOP is one-shot; no uncertain STOP/action is replayed. No firmware/PLC change, live connection, output write, Arm, Jog, Home, firmware flash, PLC download, or physical sequence test was performed for this implementation.
>
> The design goals of identical physical results, Direct-mode 20–30% speed improvement, watchdog-free normal operation, and emergency-stop completion within 200 ms are **not verified acceptance claims**. This implementation has no matched target benchmark, calibrated Direct pose mapping, or end-to-end STOP-time evidence. They remain future commissioning targets only after firmware/PLC capability and machine calibration are enabled, with paired target logs and independent safety validation.

**Version:** 1.2  
**Date:** 2026-10-13  
**Target:** SCARA Studio v0.1.33+  
**Author:** System Architecture Team

---

## 1. Executive Summary

This document specifies the architecture for extending SCARA Studio's Program Sequence functionality to support two execution modes:

1. **CodeSys Mode** (existing): Program sequences compile to the existing fixed-WORD image and execute through the CODESYS PLC runtime lifecycle
2. **Direct PSoC Mode** (new): Program sequences execute directly on PSoC via Modbus TCP without CodeSys intermediary

The implementation maintains backward compatibility with existing CodeSys workflows while adding a parallel execution path for direct PSoC control.

---

## 2. Current Architecture Analysis

### 2.1 Existing Components

**Sequence Editor** (`ui/sequence_editor.py`)
- Visual block-based program editor
- Drag-and-drop interface with block types: move_point, move_z, vacuum, set_do, set_ao, wait_time, wait_di, repeat
- Document structure: JSON-based with points, tools, blocks
- Undo/redo with revision tracking
- Validation via `domain.validate_project()`

**PSoC Direct Module** (`psoc_direct.py`)
- `DirectPsocClient`: Modbus TCP client for Unit-100 communication
- `DirectPsocService`: Armed manual service with watchdog heartbeat (HR48)
- `DirectPsocSnapshot`: Telemetry snapshot (125 FC04 words + 4 AO commands)
- Motion commands: MOVE_J, ENABLE, DISABLE, STOP, RESET_FAULT, HOME_OFFSET
- Safety-first design: requires explicit arming, validates fresh telemetry

**PSoC Direct Panel** (`ui/psoc_direct_panel.py`)
- GUI for direct PSoC telemetry and manual jog control
- `_DirectPsocWorker`: Background thread for Modbus communication
- Armed control flow: connect → arm → enable axis → jog/move → disarm
- NOT currently integrated with sequence execution

### 2.2 Execution Flow Gap

**Current CodeSys Flow:**
```
Sequence Editor → Compiler → ST Code → CodeSys Runtime → PSoC (via gateway)
```

**Missing Direct PSoC Flow:**
```
Sequence Editor → ??? → Direct Modbus Commands → PSoC Unit-100
```

---

## 3. Design Goals

1. **Mode Selection**: User chooses execution mode before running sequence
2. **Unified Editor**: Single sequence editor works for both modes
3. **Block Compatibility**: Most blocks work in both modes (document exceptions)
4. **Safety Parity**: Direct mode maintains safety equivalent to CodeSys mode
5. **Status Feedback**: Real-time execution status for both modes
6. **Graceful Degradation**: Unsupported blocks in Direct mode show clear errors

---

## 4. Proposed Architecture

### 4.1 Mode Abstraction Layer

Create execution mode interface:

```python
# New file: scara_studio/execution/mode_interface.py

from abc import ABC, abstractmethod
from typing import Protocol

class ExecutionMode(ABC):
    """Abstract interface for program sequence execution."""
    
    @abstractmethod
    def validate_sequence(self, document: dict) -> list[str]:
        """Return list of validation errors specific to this mode."""
        pass
    
    @abstractmethod
    def prepare_execution(self, document: dict) -> bool:
        """Prepare runtime (connect, compile, arm). Returns success."""
        pass
    
    @abstractmethod
    def execute_block(self, block: dict, context: dict) -> ExecutionResult:
        """Execute single block with runtime context."""
        pass
    
    @abstractmethod
    def stop_execution(self) -> None:
        """Emergency stop for all axes."""
        pass
    
    @abstractmethod
    def cleanup(self) -> None:
        """Release resources after execution."""
        pass
    
    @abstractmethod
    def get_status(self) -> ExecutionStatus:
        """Return current execution state."""
        pass

@dataclass
class ExecutionResult:
    success: bool
    message: str
    duration_ms: float
    snapshot: Any | None = None

@dataclass
class ExecutionStatus:
    mode: str  # "codesys" | "direct_psoc"
    state: str  # "idle" | "preparing" | "running" | "paused" | "error"
    current_block_id: str | None
    current_occurrence: int
    error_message: str | None
```

### 4.2 CodeSys Mode Implementation

```python
# New file: scara_studio/execution/codesys_mode.py

class CodeSysExecutionMode(ExecutionMode):
    """Existing CodeSys compilation and execution path."""
    
    def __init__(self, codesys_gateway):
        self.gateway = codesys_gateway
        self.compiler = StructuredTextCompiler()
    
    def validate_sequence(self, document: dict) -> list[str]:
        # Use existing validation + ST compilation checks
        errors = []
        try:
            self.compiler.compile(document)
        except CompilationError as e:
            errors.append(str(e))
        return errors
    
    def prepare_execution(self, document: dict) -> bool:
        # Compile to ST, upload to CodeSys, verify connection
        st_code = self.compiler.compile(document)
        return self.gateway.upload_and_start(st_code)
    
    def execute_block(self, block: dict, context: dict) -> ExecutionResult:
        # CodeSys handles execution; this monitors status via gateway
        return self.gateway.wait_for_block_completion(block["id"])
    
    # ... other methods delegate to existing CodeSys infrastructure
```

### 4.3 Direct PSoC Mode Implementation

```python
# New file: scara_studio/execution/direct_psoc_mode.py

class DirectPsocExecutionMode(ExecutionMode):
    """Direct Modbus TCP execution without CodeSys."""
    
    def __init__(self, host="192.168.1.50", port=502):
        self.client = DirectPsocClient(host, port, unit_id=100)
        self.service = DirectPsocService(self.client)
        self.enabled_axes = set()
        self.tool_states = {}
    
    def validate_sequence(self, document: dict) -> list[str]:
        errors = []
        
        # Check for unsupported blocks
        unsupported = self._find_unsupported_blocks(document["blocks"])
        errors.extend(unsupported)
        
        # Validate motion parameters are within PSoC limits
        for block in self._flat_blocks(document["blocks"]):
            if block["type"] in {"move_point", "move_z"}:
                if not 1 <= block["speed_rpm"] <= 3000:
                    errors.append(f"Block {block['id']}: speed_rpm must be 1-3000")
                if not 1 <= block["acceleration"] <= 255:
                    errors.append(f"Block {block['id']}: acceleration must be 1-255")
        
        return errors
    
    def prepare_execution(self, document: dict) -> bool:
        # Connect to PSoC, read snapshot, arm service
        self.client.connect()
        snapshot = self.client.read_monitor_snapshot()
        
        if not snapshot.map_supported:
            raise RuntimeError("PSoC firmware version mismatch")
        
        self.service.arm()
        return True
    
    def execute_block(self, block: dict, context: dict) -> ExecutionResult:
        """Execute single block via direct Modbus commands."""
        start_time = time.monotonic()
        
        try:
            if block["type"] == "move_point":
                result = self._execute_move_point(block, context)
            elif block["type"] == "move_z":
                result = self._execute_move_z(block, context)
            elif block["type"] == "set_do":
                result = self._execute_set_do(block)
            elif block["type"] == "set_ao":
                result = self._execute_set_ao(block)
            elif block["type"] == "vacuum":
                result = self._execute_vacuum(block, context)
            elif block["type"] == "wait_time":
                result = self._execute_wait_time(block)
            elif block["type"] == "wait_di":
                result = self._execute_wait_di(block)
            elif block["type"] == "repeat":
                result = self._execute_repeat(block, context)
            else:
                raise ValueError(f"Unsupported block type: {block['type']}")
            
            elapsed_ms = (time.monotonic() - start_time) * 1000
            return ExecutionResult(True, "Complete", elapsed_ms, self.service.snapshot)
        
        except Exception as e:
            elapsed_ms = (time.monotonic() - start_time) * 1000
            return ExecutionResult(False, str(e), elapsed_ms, self.service.snapshot)
    
    def _execute_move_point(self, block: dict, context: dict) -> None:
        """Convert point to encoder counts and execute MOVE_J."""
        # Get point coordinates
        point = next(p for p in context["points"] if p["id"] == block["point_id"])
        pose_mm = point["pose_mm"]
        
        # Convert Cartesian (x, y, z) → encoder counts (J1, J2, J3)
        # This requires inverse kinematics + calibration
        kinematics = context.get("kinematics")
        if not kinematics:
            raise RuntimeError("Direct PSoC mode requires calibrated kinematics")
        
        j1, j2, j3 = kinematics.inverse(pose_mm["x"], pose_mm["y"], pose_mm["z"], 
                                         elbow=block["elbow"])
        
        # Enable required axes
        axes_to_enable = {0, 1, 2} if block["axes"] == "xyz" else {0, 1}
        for axis in axes_to_enable:
            if axis not in self.enabled_axes:
                self.service.submit("enable", axis)
                self._wait_for_done()
                self.enabled_axes.add(axis)
        
        # Submit MOVE_J for each axis
        for axis, target_counts in enumerate([j1, j2, j3]):
            if axis in axes_to_enable:
                self.service.submit("jog_to_target", axis, target_counts,
                                   block["speed_rpm"], block["acceleration"],
                                   timeout_ms=block["timeout_ms"])
                self._wait_for_done()
    
    def _execute_vacuum(self, block: dict, context: dict) -> None:
        """Set vacuum tool DO channel."""
        tool = next(t for t in context["tools"] if t["id"] == block["tool_id"])
        channel = tool["do_channel"]
        value = block["enabled"] == tool["on_level"]
        
        self.service.write_do(channel, value)
        time.sleep(0.1)  # Allow settle
        
        # Check vacuum_ok_di if configured
        if tool.get("vacuum_ok_di") and block["enabled"]:
            self._wait_for_di(tool["vacuum_ok_di"], tool["vacuum_ok_level"],
                            stable_ms=100, timeout_ms=block["timeout_ms"])
    
    def _wait_for_done(self) -> None:
        """Poll service until motion state reaches DONE or FAULT."""
        deadline = time.monotonic() + 60  # Max 60s
        
        while time.monotonic() < deadline:
            snapshot = self.service.poll()
            
            if snapshot.motion_state == MOTION_DONE:
                return
            elif snapshot.motion_state == MOTION_FAULT:
                raise RuntimeError(f"Motion fault: 0x{snapshot.motion_fault:04X}")
            
            time.sleep(0.05)
        
        raise RuntimeError("Motion timeout waiting for DONE")
    
    # ... other _execute_* methods follow similar pattern
```

### 4.4 Sequence Runner Integration

```python
# New file: scara_studio/execution/sequence_runner.py

class SequenceRunner:
    """High-level sequence execution coordinator."""
    
    def __init__(self, mode: ExecutionMode):
        self.mode = mode
        self.state = "idle"
        self.current_block_id = None
        self.stop_requested = False
    
    def run_sequence(self, document: dict) -> None:
        """Execute complete sequence in selected mode."""
        # Validate
        errors = self.mode.validate_sequence(document)
        if errors:
            raise ValidationError("\n".join(errors))
        
        # Prepare runtime
        if not self.mode.prepare_execution(document):
            raise RuntimeError("Failed to prepare execution environment")
        
        try:
            self.state = "running"
            context = {
                "points": document["points"],
                "tools": document["tools"],
                "kinematics": self._load_kinematics(),
            }
            
            self._execute_blocks(document["blocks"], context)
            
            self.state = "complete"
        except Exception as e:
            self.state = "error"
            self.mode.stop_execution()
            raise
        finally:
            self.mode.cleanup()
    
    def _execute_blocks(self, blocks: list[dict], context: dict, 
                       parent_occurrence: int = 0) -> None:
        """Recursively execute block list with repeat support."""
        for block in blocks:
            if self.stop_requested:
                raise InterruptedError("Execution stopped by user")
            
            self.current_block_id = block["id"]
            
            if block["type"] == "repeat":
                for i in range(block["count"]):
                    occurrence = parent_occurrence + i
                    self._execute_blocks(block["children"], context, occurrence)
            else:
                result = self.mode.execute_block(block, context)
                if not result.success:
                    raise ExecutionError(f"Block {block['id']} failed: {result.message}")
    
    def stop(self) -> None:
        """Request graceful stop."""
        self.stop_requested = True
        self.mode.stop_execution()
```

---

## 5. UI Integration

### 5.1 Mode Selector in Sequence Editor

Add mode toggle to `SequenceEditor`:

```python
# Modify: scara_studio/ui/sequence_editor.py

class SequenceEditor(QWidget):
    def __init__(self, document: dict, parent=None, language: str = "en"):
        # ... existing init ...
        
        # NEW: Add mode selector to toolbar
        mode_layout = QHBoxLayout()
        mode_label = QLabel(translate("editor.execution_mode", language))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("CodeSys PLC", "codesys")
        self.mode_combo.addItem("Direct PSoC", "direct_psoc")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        
        mode_layout.addWidget(mode_label)
        mode_layout.addWidget(self.mode_combo)
        mode_layout.addStretch()
        
        center_layout.insertLayout(0, mode_layout)  # Add above sequence tree
        
    def _on_mode_changed(self, index):
        """Revalidate sequence for selected mode."""
        mode = self.mode_combo.currentData()
        self.document["execution_mode"] = mode  # Store in document
        
        try:
            if mode == "direct_psoc":
                validator = DirectPsocModeValidator()
                errors = validator.validate(self.document)
                if errors:
                    self.validation.setText("\n".join(errors))
                    self.validation.setStyleSheet("color: #b42318")
            else:
                validate_project(self.document)
                self._clear_validation_error()
        except Exception as e:
            self.set_validation_error(e)
```

### 5.2 Execution Status Panel

Create unified status display:

```python
# New file: scara_studio/ui/execution_status_panel.py

class ExecutionStatusPanel(QWidget):
    """Real-time execution status for any mode."""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        
        self.mode_label = QLabel("Mode: Not Running")
        self.state_label = QLabel("State: Idle")
        self.block_label = QLabel("Block: —")
        self.progress_bar = QProgressBar()
        
        layout.addWidget(self.mode_label)
        layout.addWidget(self.state_label)
        layout.addWidget(self.block_label)
        layout.addWidget(self.progress_bar)
        
        self.stop_button = QPushButton("STOP ALL")
        self.stop_button.setEnabled(False)
        self.stop_button.setStyleSheet("font-weight: bold; color: red;")
        layout.addWidget(self.stop_button)
    
    def update_status(self, status: ExecutionStatus):
        self.mode_label.setText(f"Mode: {status.mode.upper()}")
        self.state_label.setText(f"State: {status.state.capitalize()}")
        
        if status.current_block_id:
            self.block_label.setText(f"Block: {status.current_block_id[:8]}...")
        
        self.stop_button.setEnabled(status.state == "running")
```

---

## 6. Original Block Compatibility Proposal (Superseded)

> The matrix below is preserved as design history. Use the implemented support list in the Implementation disposition at the top of this file; the old Direct motion/vacuum checkmarks are not supported product behavior.

| Block Type | CodeSys | Direct PSoC | Notes |
|-----------|---------|-------------|-------|
| move_point | ✅ | ✅ | Requires calibrated IK in Direct mode |
| move_z | ✅ | ✅ | Z-only motion supported |
| vacuum | ✅ | ✅ | Maps to DO channel |
| vacuum_cycle | ✅ | ⚠️ | Simplified in Direct mode (no CODESYS cycle state) |
| set_do | ✅ | ✅ | Direct write to coil |
| set_ao | ✅ | ✅ | Direct write to register |
| wait_time | ✅ | ✅ | time.sleep() in Direct mode |
| wait_di | ✅ | ✅ | Polling loop in Direct mode |
| repeat | ✅ | ✅ | Software loop in Direct mode |

**Direct PSoC Limitations:**
- No collision detection (CodeSys has soft limits)
- No synchronized multi-axis moves (sequential only)
- vacuum_cycle timing may differ

---

## 7. Original Safety Examples (Superseded)

> These examples are preserved as design history only. Use the actual worker, ownership, freshness, identity, and STOP behavior in the Implementation disposition above. The synchronous polling and automatic-arm examples below are not implemented and are not safe to copy into the application.

### 7.1 Arming Requirements (Direct PSoC)
```python
def prepare_direct_psoc_execution(service: DirectPsocService):
    # 1. Verify no motion fault
    snapshot = service.poll()
    if snapshot.motion_fault != 0:
        raise SafetyError("Clear motion fault before execution")
    
    # 2. Verify motion state is safe
    if snapshot.motion_state not in {MOTION_IDLE, MOTION_DONE}:
        raise SafetyError("PSoC must be idle before arming")
    
    # 3. Arm watchdog
    service.arm()  # Starts HR48 heartbeat at 100ms interval
    
    # 4. Return arming confirmation
    return True
```

### 7.2 Watchdog Heartbeat
Direct PSoC mode must maintain HR48 writes at <250ms intervals:
- Service automatically handles heartbeat during `poll()`
- Sequence runner calls `service.poll()` between blocks
- Any exception triggers automatic `disarm()` in finally block

### 7.3 Emergency Stop
```python
def emergency_stop_all_modes():
    if mode_type == "codesys":
        codesys_gateway.send_stop()
    elif mode_type == "direct_psoc":
        service.submit("stop", axis=0)  # STOP ALL (mask 0x0007)
        service.disarm()
```

---

## 8. Delivery State and Remaining Work

### Implemented in the 0.1.33 candidate

- [x] Persisted, undoable mode selector; legacy documents default to CODESYS.
- [x] CODESYS adapter over the existing fixed-WORD compiler and lifecycle.
- [x] Direct PSoC asynchronous runner for the safe subset listed in Section 6's implementation disposition.
- [x] Undoable physical Direct I/O opt-in; Direct-only I/O documents no longer depend on a CODESYS machine binding.
- [x] Mode-specific validation, damaged-output and uncommissioned-tool-map blocks.
- [x] Unified bilingual status/progress display and owner-routed STOP.
- [x] App-level guarded CODESYS request routing through the shared worker.
- [x] Offline unit/UI/regression coverage for both adapters and safety boundaries.

### Still blocked or unverified

- [ ] CODESYS target sequence start: current PLC capability mask is zero; a PLC project change and commissioning evidence are required.
- [ ] Direct `move_point` / `move_z`: define and verify signed encoder units, homing/calibration identity, pose conversion, limits and motion completion contract before implementation.
- [ ] Direct named vacuum: commission the tool-to-DO mapping and hardware polarity; keep damaged outputs unavailable.
- [ ] Direct pause/resume: no supported equivalent in the current direct sequence runner.
- [ ] Hardware stop/watchdog/connection-loss validation and measured end-to-end latency.
- [ ] Mode equivalence and cycle-time benchmarks using an approved, guarded test cell.

The 0.1.33 candidate must not be described as production-ready until the blocked target and commissioning items are complete.

---

## 9. Verification Record

- Final full Studio regression for the 0.1.33 Direct opt-in: **1148 passed, 1 skipped in 175.50 s** (`build_logs/full_tests_direct_sequence_optin_0_1_33_20261013.log`). The skip is the host-policy-limited synthetic loopback test (`WinError 10013`), not target transport evidence. A few earlier runs exposed freshness fixtures that aged while `MainWindow` was being constructed; the tests now create the window before capturing monotonic timestamps. The production 1.5-second freshness gate was not weakened. Final focused UI/domain/runner/dispatch/package checks after the keyboard tab-order adjustment: **6 passed, 1143 deselected** (`build_logs/focused_tests_direct_sequence_0_1_33_20261013.log`).
- Focused tests cover CODESYS lifecycle correlation and identity, app one-use write authorization, Direct worker action-token correlation, fresh DI quality, STOP-before-disarm, DO damage rejection, tool-map blocking, UI localization/progress, and legacy mode defaulting.
- Independent Luna/xhigh source audit of the Direct opt-in: **PASS_WITH_NOTES**; the initial documentation-drift note is resolved in this versioned record. Direct commissioning remains unverified.
- Windows standalone and installer for v0.1.33: **BUILD_VERIFIED / ARTIFACT_VERIFIED**. PE is AMD64; the hidden isolated standalone startup smoke remained alive for 12 seconds. Sizes, SHA-256 values, build log and archive are in `implementation/evidence/scara_studio_0_1_33_direct_sequence_package_20261013.txt`. Inno Setup emitted its existing deprecated `x64` architecture identifier warning.
- No PLC/PSoC endpoint was contacted and no live command was issued. The installer was built but not run. Tests and smoke do not verify final positions, watchdog survival under hardware load, STOP latency, relay response, or physical cycle time.

### 2026-10-13 Direct PSoC sequence enablement — v0.1.33

- Root cause fixed: Direct sequences could not be started from a new offline document because there was no editor control to clear `simulation_only`, and the shared domain validator required a CODESYS machine binding even for the Direct I/O-only subset.
- Added a bilingual, keyboard-reachable, undoable physical Direct I/O checkbox. It only changes the document; it does not connect, Arm, or send commands. Direct physical validation now permits a missing CODESYS machine binding, while CODESYS still requires one. The normal Run confirmation, manual connection/Arm, freshness/session/service checks, unsupported-block guards, damaged-DO blocks, and correlated worker actions remain in place.
- Full prescribed regression: **1148 passed, 1 skipped in 175.50 s** (`build_logs/full_tests_direct_sequence_optin_0_1_33_20261013.log`). The skip is the host-policy-blocked synthetic Modbus loopback (`WinError 10013`). Final focused UI/domain/runner/dispatch/package regressions after the keyboard tab-order adjustment: **6 passed, 1143 deselected** (`build_logs/focused_tests_direct_sequence_0_1_33_20261013.log`).
- The Windows standalone and installer are now built and verified; see `implementation/evidence/scara_studio_0_1_33_direct_sequence_package_20261013.txt`. Target operations: none. Direct PSoC runtime behavior, output effects, STOP timing, and device watchdog behavior remain target-unverified.

### Original Testing Proposal (Historical; Not Target Evidence)

### 9.1 Unit Tests
```python
def test_direct_psoc_move_point():
    mode = DirectPsocExecutionMode()
    mode.client = MockModbusClient()
    mode.service = MockDirectService()
    
    block = {
        "id": "test1",
        "type": "move_point",
        "point_id": "p1",
        "axes": "xyz",
        "speed_rpm": 60,
        "acceleration": 100,
    }
    
    context = {
        "points": [{"id": "p1", "pose_mm": {"x": 100, "y": 200, "z": 50}}],
        "kinematics": MockKinematics(),
    }
    
    result = mode.execute_block(block, context)
    assert result.success
    assert mode.service.last_command == "jog_to_target"
```

### 9.2 Integration Tests
- [ ] Run identical sequence in both modes, verify final positions match
- [ ] Test mode switching without restart
- [ ] Verify safety stops work in both modes
- [ ] Benchmark execution time (Direct PSoC should be faster for simple sequences)

### 9.3 Safety Tests
- [ ] Watchdog timeout recovery
- [ ] Mid-execution stop command
- [ ] Connection loss during execution
- [ ] Invalid kinematics handling

---

## 10. Original Open Questions (Resolved in the Implementation Disposition Above)

1. **Kinematics Module**: Does `scara_studio` already have inverse kinematics? Check for:
   - `kinematics.py` or similar
   - Calibration data storage location
   - Coordinate frame definitions

2. **Encoder Count Mapping**: How are encoder counts mapped to physical positions?
   - Gear ratios configuration
   - Home offset storage
   - Count-to-mm conversion factors

3. **CodeSys Gateway Interface**: What is the existing CodeSys communication protocol?
   - Is there a `codesys_gateway.py` module?
   - How does status feedback work currently?
   - Can we reuse connection for hybrid mode?

4. **Tool Configuration**: Where is vacuum tool→DO mapping stored?
   - In project document?
   - Separate configuration file?
   - How to resolve tool_id to physical channel?

5. **UI Layout**: Where should mode selector live?
   - In main toolbar?
   - Sequence editor header?
   - Project settings dialog?

---

## 11. Original Proposed File Structure (Historical)

```
scara_studio/
├── execution/                  # NEW MODULE
│   ├── __init__.py
│   ├── mode_interface.py       # Abstract ExecutionMode
│   ├── codesys_mode.py         # Existing CodeSys path
│   ├── direct_psoc_mode.py     # New direct execution
│   └── sequence_runner.py      # High-level coordinator
│
├── ui/
│   ├── sequence_editor.py      # MODIFIED: Add mode selector
│   ├── execution_status_panel.py  # NEW: Status display
│   └── psoc_direct_panel.py    # EXISTING: Already has worker
│
├── psoc_direct.py              # EXISTING: No changes needed
├── domain.py                   # MODIFIED: Add mode-aware validation
└── kinematics.py               # ??? Check if exists
```

---

## 12. Acceptance Matrix

| Criterion | Status | Evidence / limit |
| --- | --- | --- |
| Select a mode before execution | **Implemented / offline-tested** | Undoable editor selector and app dispatch tests |
| Preserve legacy documents | **Implemented / offline-tested** | Missing field defaults to CodeSys without open-time mutation |
| Execute Direct safe subset asynchronously | **Implemented / offline-tested** | Existing worker, correlated action tokens, fresh DI tests; no target run |
| Execute CODESYS through existing lifecycle | **Implemented / offline-tested** | Exact image/session lifecycle and app write gate; actual target capability is zero so start remains blocked |
| Reject unsupported or unsafe Direct blocks | **Implemented / offline-tested** | Motion, vacuum, vacuum-cycle, damaged DO guards |
| Show progress/status and route STOP | **Implemented / offline-tested** | Passive UI and no simulator fallback for unresolved PLC outcome |
| Same physical final position in both modes | **Not verified** | Direct kinematics/motion mapping is not commissioned |
| Direct mode 20–30% faster | **Not verified** | No comparable target timing evidence |
| Emergency stop completes within 200 ms | **Not verified** | No physical end-to-end stop timing measurement |
| Watchdog never expires in normal use | **Not verified** | Requires paired hardware/firmware/Studio trace under target load |
| Immediate connection-loss physical disarm | **Not verified** | Offline tests validate fail-closed scheduling, not physical timing or output state |
| Motion limits enforced equivalently | **Not verified** | Direct motion blocks remain disabled; CODESYS target commissioning absent |

---

## 13. References

- `psoc_direct.py`: Direct PSoC protocol specification
- `sequence_editor.py`: Current editor implementation
- PSoC Modbus Map v7 documentation
- MKS Servo Drive command reference

---

**Handoff Note for Codex:**
This document provides the architectural blueprint. Before implementation, please:
1. Answer the "Open Questions" section
2. Verify kinematics module availability
3. Check CodeSys gateway interface
4. Propose specific file locations for mode selector UI

The core insight is: **Treat execution modes as swappable strategies behind a common interface, allowing the sequence editor to remain mode-agnostic.**
