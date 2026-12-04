# SCARA Visual Programming App — Detailed Design

Status: Proposed implementation target, version 1.

## 1. User goal and product boundary

An operator should be able to create a repeatable SCARA process by arranging recognizable operations: move to a taught point, turn vacuum on, wait for a sensor, move to another point, and release the workpiece. The operator should not need to edit Python or Structured Text.

The product consists of a desktop authoring/monitoring application and a CODESYS recipe executor. The existing PSoC gateway and MKS drive path continue to perform hardware communication. Vision and a digital twin can later consume the same robot API and program model.

Success is a complete edit → validate → simulate → upload → run → observe → save workflow, including clear failure reporting. A draggable canvas alone does not satisfy the goal.

### V1 scope

- Sequential programs and finite Repeat groups.
- Named Cartesian points, their teach provenance, and verified machine binding.
- Endpoint Move to Point using XY or XYZ; dedicated Z-only move.
- Vacuum ON/OFF mapped through a named tool configuration.
- Generic Set DO, Set AO, Wait Time, and Wait DI.
- Project save/load, undo/redo, validation, local simulation, upload, and runtime highlighting.
- Run, Single Step, Pause at the next operation boundary, Resume, Stop, and fault inspection.
- Live status, DI/DO/AI/AO/INA226 displays, and position/RPM/current trends.
- Windows x64 packaging.

### Later versions

If/Else, subprogram calls, explicit recovery branches, diagram editing, infinite cycles with an explicit runtime policy, image-based targets, calibration-assisted camera mapping, and Godot integration.

V1 does not claim linear Cartesian interpolation, collision-free trajectories, arbitrary simultaneous motion branches, or mid-motion pause/resume. Do not present a `MoveL` button until the controller implements and verifies that motion mode.

## 2. Architectural decisions

1. **Use PySide6 for the new application.** Keep the working Tkinter app as a migration/reference baseline until feature parity is demonstrated.
2. **Start with structured sequence cards.** Users reorder blocks and nest finite Repeat groups. Avoid arbitrary jumps or free cycles in v1.
3. **Use one program model.** A later diagram view is a projection/editor of the same model; it must not have a separate runtime or file format.
4. **Compile programs to data.** CODESYS receives a bounded instruction table, not generated Python/ST source. Editing a recipe does not trigger a PLC build.
5. **Execute the table in CODESYS.** Timers, DI waits, dispatch, completion checks, and ownership live in PLC FBs.
6. **Use one motion-command arbiter.** Manual controls, legacy HMI, and automatic programs must pass through the same ownership policy.
7. **Retain the legacy register prefix.** Add a negotiated protocol extension; existing v2 readers must continue to decode offsets `0..111` unchanged.
8. **Separate authoring from execution.** Upload creates a validated immutable active program. Editing the local draft during a run cannot modify that run.

## 3. Stack

| Layer | Technology | Responsibility |
| --- | --- | --- |
| Desktop runtime | CPython 3.12 x64 | Domain model, compiler, communication coordination, application services |
| UI | PySide6, Qt Widgets | Windows, dock panels, property editors, dialogs, localization |
| Editor canvas | QGraphicsView / QGraphicsScene / QGraphicsObject | Cards, selection, zoom, connectors, drag-and-drop |
| Editing history | QUndoStack / QUndoCommand | Undo/redo of model changes, not direct robot operations |
| Models | Python dataclasses + explicit enum/type definitions | No dependency on Tkinter or Qt in domain code |
| Persistence | JSON; JSON Schema Draft 2020-12; `jsonschema` | Versioned project files and readable validation errors |
| Transport | Extracted existing Modbus TCP codec behind a new interface | Single socket owner, exact framing, timeouts, serialized requests |
| Plotting | pyqtgraph + NumPy | Bounded buffers and efficient position/RPM/current plots |
| Simulation | Deterministic Python backend | Same service API and completion semantics as the PLC backend |
| PLC runtime | CODESYS ST FBs | Program storage, command ownership, sequencer, motion/I/O adapter |
| Hardware gateway | Existing CM33 FreeRTOS firmware | W5500 Modbus TCP, RS485/MKS, field I/O, watchdogs |
| Packaging | pyside6-deploy / Nuitka | Standalone Windows executable distribution |
| Installer | Inno Setup | Install application files and create shortcuts |
| Later vision | OpenCV in a worker/process | Frame processing and timestamped target results |

Pin exact tested package versions in a lock file during bootstrap; this document does not assert a particular package version is installed. Core v1 must not depend on OpenCV, ROS, CiRA CORE, or Godot. Review dependency redistribution terms when preparing the installer.

## 4. Proposed source organization

Create `tools/scara_studio/` with a separate entry point; do not append the editor to the existing monolithic Tkinter class.

```text
tools/scara_studio/
  pyproject.toml
  src/scara_studio/
    __main__.py
    app.py
    domain/             # program, node, point, tool, status, error types
    persistence/        # schema, migrations, atomic project writes
    compiler/           # validation, lowering, binary encoding, source map
    services/           # document, teaching, connection, program lifecycle
    transport/          # Modbus codec, one worker, protocol v1 client
    backends/           # simulation and CODESYS adapters
    ui/                 # main window, canvas, cards, properties, live panels
    resources/          # icons, translations, styles, example documents
  tests/                # domain, compiler, protocol, backend and selected UX tests
  packaging/            # deployment spec and installer source
Codesys_File/visual_programming/
  DUT_RobotInstruction.st
  FB_RobotProgramStore.st
  FB_RobotCommandArbiter.st
  FB_RobotActionAdapter.st
  FB_RobotSequencer.st
  PLC_PRG_VisualProgram_Integration.st
```

The folder names are the target organization, not existing files. Keep schema and protocol constants synchronized through fixtures; do not maintain independent numeric opcode definitions without cross-checks.

## 5. Data model

### 5.1 Program document

Use stable string IDs for every point, tool, and node. Store the ordered/nested node structure independently from optional canvas coordinates. Moving a card on screen changes layout; changing order changes execution. These are separate edits.

The source document includes schema version, document ID, human name, revision, point library, tool configurations, blocks, and an optional verified machine binding. Revision increments only when execution-relevant data changes. UI pan/zoom does not change the program's execution revision.

V1 Repeat is finite and compiled by bounded expansion. Limits: 100 iterations per Repeat, nesting depth 4, and 256 compiled instructions including END. Reject an expansion that exceeds capacity before allocating the complete expanded list.

### 5.2 Positions and units

- Canonical UI/file coordinates: millimetres for X/Y/Z, clearly labeled.
- Wire coordinates: signed micrometres, stored as 32-bit integer pairs.
- Legacy endpoint adapter: X/Y are currently centimetres; convert explicitly. `X_cm = X_um / 10000.0`; Z uses `Z_mm = Z_um / 1000.0`.
- Encoder counts remain signed integers and are retained as teach provenance, not mixed with Cartesian units.
- Speed is the existing drive RPM request/cap. Do not label it mm/s.
- Acceleration is the existing MKS ramp parameter, not SI acceleration. V1 accepts `1..255`; the controller's optional zero-ramp behavior is excluded from the initial editor.
- Elbow selection is Auto / Down / Up, mapped to `-1 / 0 / 1`.

At teach time, capture a coherent actual position and the active calibration identity. The current 112-word status does not publish the controller's full Cartesian pose/calibration. The new status extension must export these from the controller; Python must not assume the JSON preview file is authoritative.

A position created before verified calibration is usable in simulation but blocked for live upload. A change to zero counts, count signs, gear ratios, link lengths, compensation, Z conversion, or tool offsets invalidates the machine binding and requires review/rebinding. Retained PLC parameters may differ from ST initializers.

For v1, export a read-only installation profile from the selected PLC's retained values during commissioning. The app uses this exported profile for preview/limit checks only when its computed fingerprint matches the live PLC fingerprint. Include the export procedure as a deliverable; do not manually merge the old local JSON into the installation. A future read-only configuration API may replace this export without changing pose units or fingerprint rules.

### 5.3 Tools and vacuum

A named vacuum tool maps Vacuum ON/OFF to a configured DO channel and active level. An optional vacuum-success DI has its own active level. V1 requires separate Wait DI or Wait blocks after Vacuum ON if the recipe needs grip confirmation or settling.

Tool mapping is captured in the compiled program identity and checked against the live installation binding. Do not silently assume DO1/DI1 belong to a vacuum system. The example uses those channels only as a simulation fixture.

Only one vacuum mapping per physical DO channel is permitted in v1. Names/IDs are authoring metadata; the installed channel roles, polarities, sensor channel, and fault policy determine the tool fingerprint. Tool edits invalidate the binding rather than silently reassigning the installed output.

`fault_output_policy` records `hold_last` or `set_off` for the tool. The chosen behavior must be reviewed for the actual tool. It does not override the existing PSoC communication-loss output policy. For example, gateway watchdog fallback can clear DO even when the sequence-level policy is hold-last.

## 6. Operator UX

### 6.1 Window layout

- Top: connection, robot state, control enabled, program revision, operation mode, Validate, Upload, Run, Step, Pause/Resume, Stop.
- Left: searchable library grouped into Motion, Tool, I/O, Timing, and Structure.
- Centre: structured card sequence with automatic connectors, group nesting, selection, drag insertion markers, and active-node highlight.
- Right: type-specific properties, named point selection, timeout, and validation results linked to node IDs.
- Bottom: event log and collapsible live trends/I/O views.

Create visually distinct Edit, Teach, and Run modes. Disable dispatching edits/manual moves that conflict with an active Auto owner; allow local draft editing while the active uploaded program remains immutable. Display both draft revision and active uploaded revision when they differ.

### 6.2 Required editing behavior

Insert, delete, reorder, duplicate with new IDs, nested Repeat, multi-select where useful, undo/redo, keyboard delete, zoom, fit-to-view, and readable parameter summaries on the cards. Double-click opens properties; it never directly sends motion.

Dragging a point into the sequence creates a Move block referencing the point ID. Deleting a referenced point must show its usages and require replacement/removal; never leave a dangling point reference silently.

### 6.3 Runtime display

Use separate labels for connection, robot motion state, and program state. A robot may be DONE while the program is running a Wait DI. A program may be PAUSED while the drives remain enabled.

Each node has pending, active, done, or fault status for a specific run ID. When Repeat expands the same source node several times, show the iteration number. Source-map metadata maps compiled instruction indices back to original node IDs.

Do not derive program success from the legacy robot `State = DONE` alone. Highlight the PLC-reported active/completed instruction from the current run and program revision.

## 7. Data pipeline

```mermaid
flowchart TD
  A[Drag cards / teach points / edit properties] --> B[Versioned program document]
  B --> C[Schema and semantic validation]
  C --> D[Compile: resolve points/tools and expand Repeat]
  D --> E[Instruction image + CRC + source map]
  E --> F[Chunk upload to PLC staging buffer]
  F --> G[PLC range/opcode/binding validation and COMMIT]
  G --> H[Immutable active program]
  H --> I[FB_RobotSequencer]
  I --> J[Command arbiter + action adapter]
  J --> K[Existing FB_SCARA_Controller]
  K --> L[PSoC gateway / MKS drives / Custom I/O]
  L --> M[Feedback and diagnostics]
  M --> K
  K --> I
  I --> N[Runtime status: run / instruction / result / time]
  N --> O[Qt models / node highlight / log / trends]
```

### 7.1 Authoring → compilation

1. UI edits domain data through undoable document commands.
2. File schema validates shape and versions.
3. Semantic validation checks IDs, references, units, finite values, type ranges, finite Repeat expansion, timeouts, tool mapping, and binding. Reject a Wait DI whose requested stable interval exceeds its timeout.
4. Resolve point/tool references into fixed instruction values for that upload. Keep a source map from each instruction to node ID and Repeat iteration.
5. Compile a deterministic big-endian WORD image. The same source plus binding produces the same bytes and CRC.
6. Display a summary of step count, points, tool channels, revision, and motion meaning.

### 7.2 Upload → execution

1. Negotiate extension capabilities and acquire an application command session.
2. Read PLC boot identity and verified calibration/tool identity.
3. BEGIN creates a staging upload; write and acknowledge each chunk.
4. COMMIT checks complete length, program CRC, supported instructions, ranges, and binding; it swaps active data only while the runner is not active.
5. RUN or STEP creates a new run ID. The PLC checks control/link/homing/held-axis prerequisites and owns dispatch.
6. Each action receives a unique action correlation ID; dispatch once and wait for its own result.
7. On completion, persist the terminal instruction result in status until a later action/run explicitly replaces it.
8. UI reads a coherent runtime snapshot and updates the active node using the source map.

### 7.3 Feedback → display

Continue the legacy 25 Hz combined status poll for position/RPM/current/I/O. Read the extension runtime window on the same connection with bounded scheduling. Raw I/O source age and quality remain meaningful even when UI refresh is faster than the sensor.

Plot position in counts, measured RPM, and valid INA current in mA. Render invalid/stale current as a gap. Sampling, UI repaint, and device polling are distinct rates; never describe the 25 Hz GUI refresh as proof of 25 Hz independent motor samples.

## 8. PLC runtime design

### 8.1 Responsibilities

`FB_RobotProgramStore` owns bounded staging/active images, upload acknowledgements, CRC/structure validation, immutable active program identity, and duplicate-upload handling.

`FB_RobotCommandArbiter` assigns one command owner: NONE, MANUAL, or AUTO. STOP is a priority request available independently of the owner. Manual Jog/Home/Release, legacy Visu commands, and legacy mailbox commands must pass this gate while Auto owns the robot.

`FB_RobotActionAdapter` translates an instruction into existing controller inputs, generates a one-scan dispatch edge, latches parameters, and reports acceptance/completion/failure for the same action ID. Add narrowly scoped controller entry points where needed; do not duplicate IK, compensation, or the existing planner.

`FB_RobotSequencer` advances the instruction pointer and owns Wait/Wait DI timers, boundary Pause, Step mode, terminal result, timeouts, and session-loss handling.

`PLC_PRG` calls these components in a documented order and publishes status. It must not contain a second scattered sequence implementation.

### 8.2 New adapter work required

- Move to Point maps to existing `MoveXY` / `MoveXYZ` after verified unit conversion.
- Pure Z positioning needs a dedicated guarded request that preserves J1/J2 targets. The inspected interface does not expose an arbitrary Z-only absolute request; implement this addition explicitly.
- New point library does not depend on the eight legacy retained teach slots.
- DO/AO acceptance can use existing write-accepted/reject outputs, with results latched for the action ID.
- Motion completion needs correlated downstream evidence. Existing AcceptedSequence is an acceptance marker; confirm the firmware/controller terminal-state contract and extend reporting if the current contract cannot distinguish stale completion.
- Publish controller FK pose and calibration identity; do not reconstruct them from unrelated defaults.

### 8.3 Program states

| State | Meaning | Permitted next state |
| --- | --- | --- |
| EMPTY | No committed program | READY after upload commit |
| READY | Valid immutable program, no active run | RUNNING via RUN/STEP |
| RUNNING | Dispatching/executing/waiting | PAUSING, DONE, STOPPING, FAULT |
| PAUSING | Pause requested; current instruction finishes | PAUSED, STOPPING, FAULT |
| PAUSED | No active action; next PC retained | RUNNING via RESUME/STEP, STOPPING |
| STOPPING | Stop requested; awaiting confirmed motion stop | ABORTED or FAULT |
| DONE | END reached for this run | READY/new run after explicit command |
| ABORTED | Run stopped; automatic resume prohibited | READY after explicit reset/revalidation |
| FAULT | Run failed with a latched reason | READY after explicit reset and restored prerequisites |

Upload is a separate state machine; UPLOADING must not be confused with robot/program RUNNING.

### 8.4 Action phases

Use IDLE → DISPATCH → WAIT_ACCEPT → WAIT_TERMINAL → SUCCESS/FAILURE. RejectReason, transport errors, and timeouts belong to the issued action. An ACK never directly marks a move successful.

The final result is keyed by boot ID, session ID, run ID, active program identity, and instruction index. A short move can finish between GUI polls; completion must remain latched so the GUI need not observe EXECUTE before accepting the correlated terminal result.

On an uncertain transport result, halt further dispatch. Reconcile the same request/action ID; do not issue a new physical action as a retry. Clear a latched old reject only at a well-defined new-action boundary, not as an incidental UI poll.

### 8.5 Pause, Stop, lease expiry, and faults

- Pause: v1 waits until the current instruction completes. A Wait DI can remain in PAUSING until it matches or times out; Stop remains available.
- Step: executes one compiled instruction and then pauses before the next. Expanded tool/macro operations are separate instructions; disclose that granularity in the UI.
- Stop: inhibits future dispatch first, requests controller stop, and latches ABORTED only after a verified stopped result. A timeout produces a stop-related fault rather than a false success.
- App session lease: initial default is 1,000 ms, refreshed by a session-valid heartbeat every 200 ms. Expiry inhibits dispatch and requests Stop. It is separate from the firmware's PLC/gateway watchdog.
- Robot feedback loss, control disable, released axes, or invalid binding while active: inhibit new actions and request Stop; latch a reason.
- PLC restart: cancel sessions/uploads/runs, change boot ID, and require a fresh handshake and explicit Run. Never resume a recipe automatically from retained PC.
- Reconnecting the app: display live state and reconcile it; never replay the last RUN or motion automatically.

The actual runtime must provide a boot identity that changes on every application start and cannot silently repeat after power loss. If boot uniqueness cannot be established, capability negotiation must block live program execution. A tested startup-generation mechanism or validated runtime random source is required; a constant initializer is insufficient.

## 9. Validation policy

Distinguish three levels:

1. **Document validation:** types, finite numbers, IDs, ranges, references, capacities, and supported features.
2. **Machine binding validation:** live calibration/tool identities, available axes/I/O, and known motion limits.
3. **Runtime validation:** fresh applicable feedback, ownership, current prerequisites, rejection, timeout, and action completion.

Reachable endpoints do not establish a collision-free joint trajectory. V1 should state this in the preview and keep path review visible. A later path checker must model the swept links/tool and obstacles before promising automatic collision avoidance.

Unknown schema/protocol versions are rejected with a migration explanation. Never `eval` JSON expressions or execute user-supplied Python in v1.

## 10. Performance and threading

Domain operations and Qt item updates run on the GUI thread. Modbus I/O belongs to one worker; use queued signals to publish immutable status objects. Never mutate widgets from the worker or block a button callback while waiting for a network reply.

Existing legacy status payload is 112 × 2 × 25 = 5,600 bytes/s, before protocol overhead. The proposed 64-word runtime window adds 3,200 bytes/s at 25 Hz. These are payload estimates, not benchmark results. Actual poll cadence must be measured, especially with uploads and graph painting active.

Prioritize Stop/control requests, then heartbeats, then telemetry, then bulk upload. Allow one outstanding Modbus transaction; stop after a bounded request timeout and surface loss rather than queue unbounded retries. Break upload into acknowledged chunks so polling and control remain responsive. Do not claim Modbus/desktop Stop has an emergency-stop response guarantee.

The current read-only extension and legacy monitors share one background worker and serialize polls across their separate TCP endpoints. When both read-only polls are due together, the extension snapshot is serviced first and legacy telemetry follows. A bounded priority writer is implemented and fake-transport tested: STOP/control outrank heartbeat, due telemetry, and upload chunks; queue entries expire or are discarded when the endpoint generation changes. The shipped GUI intentionally supplies no write gate, so this does not enable uploads or commands. Keep the write-capable client and command path disabled until target map readback and supervised commissioning verify the PLC protocol, stop behavior, binding, and motion completion contract.

Use bounded trend buffers (initially 120 s at 25 Hz), update existing plot curves instead of rebuilding all objects, and repaint plots at a capped 10–20 Hz independently of acquisition. Only repaint the visible editor/plots when data changes.

Initial benchmark targets, subject to measurement: 100 source cards / up to 256 compiled steps, responsive drag/selection, and no UI stalls exceeding 200 ms during normal simulation/telemetry. Publish the benchmark machine and observed percentiles; these numbers are targets, not guarantees.

## 11. Persistence and packaging

- Project files: operator-selected location, `.scara.json` suffix.
- User settings/logs: Qt standard writable application-data paths; never the installation directory or the bundled resource folder.
- Save atomically via temporary file + replace. Keep the last readable file if saving fails.
- Resource loading: independent of current working directory.
- First launch: disconnected Simulation mode; no automatic drive enable or homing.
- Connection settings: configurable host/port/unit; show active endpoint and negotiated versions.
- Package as Windows x64 standalone distribution, then installer. Test on a clean machine without Python installed.
- CODESYS runtime and its configuration/license are separate installation prerequisites for live use; packaging the HMI does not package the PLC runtime.

## 12. Expected results

The operator can create a pick-and-place program using points and blocks, validate it, preview its sequence, save/reload it, upload it to CODESYS, and observe the exact node/iteration currently running. The same project can run in simulation without hardware.

The PLC completes each motion or I/O instruction according to its own correlated result, handles timers/DI waits locally, and prevents conflicting Manual/Auto commands. Errors identify the failed node, action phase, and reason. Reconnection/restart never silently repeats a motion.

The final executable runs without a Python installation and preserves projects/configuration across app updates. Completion evidence must include both offline protocol tests and a separately recorded live commissioning run.

## 13. Reference concepts

The following primary sources informed the product direction. They are examples/framework documentation, not evidence that our new runtime already exists:

- [Universal Robots: First Program](https://www.universal-robots.com/manuals/EN/HTML/SW5_24/Content/prod-usr-man/complianceUR30/H_g5_sections/firstuse/The_first_program_g5_en.htm): waypoints, I/O, and structured program logic.
- [ABB Wizard Easy Programming](https://www.abb.com/global/en/areas/robotics/products/software/wizard-easy-programming): industrial graphical/block programming.
- [CODESYS SFC](https://content.helpme-codesys.com/en/CODESYS%20SFC/_cds_programming_in_sfc.html): steps, actions, and transitions.
- [Qt Graphics View](https://doc.qt.io/qt-6/graphicsview.html): scene/item editing and drag-and-drop.
- [Qt for Python deployment](https://doc.qt.io/qtforpython-6/deployment/deployment-pyside6-deploy.html): executable packaging through pyside6-deploy/Nuitka.
