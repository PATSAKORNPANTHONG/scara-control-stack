# P0 Baseline Audit

Audit date: 2026-10-08 (Asia/Bangkok)

## Verified legacy interface

| Item | Current value/source |
| --- | --- |
| HMI endpoint | Local Modbus TCP server, default `127.0.0.1:1502`, Unit ID 1 (`codesys_scara_modbus_gui.py`) |
| Legacy command | FC16 holding register offsets 0–31; offsets 0,1,2 are sequence, opcode, axis mask |
| Legacy status | FC04 offsets 0–111, magic `0x5343`, status version 2 |
| HMI poll period | 40 ms target (25 Hz) |
| Application command owner | `PLCLink._run` serializes connect/disconnect, mailbox writes, and status polls on one worker |
| PLC opcode dispatcher | `PLC_PRG_SCARA_LocalHMI.st`, legacy opcodes 1–17 |
| Motion FB | `FB_SCARA_Controller`; retained operator values and eight retained teach slots |
| Endpoint meaning | Existing XY/XYZ calls are endpoint/joint coordinated behavior; v18 explicitly qualifies arrival as approximate |

## Project/version scope

The audited integration baseline is `Codesys_File/PSOC_E84_SCARA_Codesys_Integrated_v18.project`, with `PLC_PRG_SCARA_LocalHMI.st`, `FB_SCARA_Controller.st`, and the `SCARA_Control` native visualization export. The v19–v40 visual-runtime projects are separate offline prototypes derived during this work. No source artifact, IDE title, or offline build proves which project is currently downloaded to or running on the controller; the live project identity remains unverified.

## Legacy 32-WORD command mailbox

`PLC_PRG_SCARA_LocalHMI.st` decodes the local HMI holding image once when WORD 0 changes. U32/DINT values are high-WORD-first; the mask is restricted to low three axis bits. A changed sequence is acknowledged by `GuiAcceptedSequence` even when the opcode is later rejected by a guard; `GuiRejectReason` is the local decoder result. The Python `PLCLink` serializes mailbox writes and status polling on one worker. FC16 success alone is transport evidence, not command or motion success.

| Opcode | Meaning | Payload/bounds (zero-based holding offsets) |
| --- | --- | --- |
| 1–6 | Control enable, control disable, drive enable, drive disable, reset fault, STOP ALL | Mask at 2; STOP has priority inside the FB. |
| 7 | HOME selected axes | Mask at 2 must be exactly 1, 2, or 4 in the local Python-HMI decoder. |
| 8 | HOME + OFFSET selected axes | Mask at 2 must be nonzero and contain no bits outside 0..2; 1/2/4 select one axis and 7 selects all. |
| 9 | Relative joint jog | Signed count DINT at 3–4, speed RPM at 5, acceleration at 6; mask exactly 1/2/4; GUI/PLC rejects zero, absolute count over 1,000,000, or zero speed/acceleration. |
| 10 | Cartesian endpoint move | Speed at 5, acceleration at 6, X cm×1000 at 9–10, Y cm×1000 at 11–12, Z mm×1000 at 13–14, elbow mode −1/0/1 at 15, include-Z flag at 16. Local decoder selects XY mask 3 or XYZ mask 7. PLC/FB applies geometry and limits. |
| 11–12 | Save point / move saved point | Point number at 17, range 1..8. |
| 13–14 | Release selected axes / HOLD ALL | Release mask at 2; release requires a second matching request within five seconds and stopped/online axes. |
| 15–16 | Manual DO / AO | Channel at 18, value at 19. DO channel 1..16 and value 0/1. AO channel 1..4; channels 1/2 use 0..10000 mV, 3/4 use 4000..20000 microamps (GUI displays mA×1000). |
| 17 | Save per-axis homing speeds | J1/J2/J3 RPM at 20/21/22. Python GUI range is 1..1000 RPM; the direct Visu/FB parameter guards differ and must not be assumed identical. |

The 112-WORD status header identifies magic/version (`0x5343`, v2). It contains separate local GUI sequence/reject fields and controller accepted sequence/state/fault/flags; each signed actual/target count is a high-WORD-first pair. The ST publisher assigns words 52..55 to AO command channels 1..4 and word 56 to local server port 1502. Therefore those offsets must not be decoded as server client/error counters. The remaining published ranges include axis feedback/status, homed/released/home configuration, DI/DO, RTU diagnostics, raw analog input, INA226 words, pulse/PWM/motion images.

## Command producers and internal dispatch paths

| Producer | Commands/behavior | Evidence and arbitration note |
| --- | --- | --- |
| Python GUI `tools/codesys_scara_modbus_gui.py` | Manual control/drive/reset/STOP, per-axis jog/HOME/HOME+OFFSET, Cartesian XY/XYZ, saved points, release/hold, DO/AO, home-speed writes, and Random XY. Random XY issues one opcode-10 target at a time and waits for its sequence/status before generating/sending the next point. | Uses one `PLCLink` worker and the legacy 32-WORD mailbox. It is a client-side sequence producer; it does not own or coordinate the native Visu. |
| Native CODESYS Visu `SCARA_Control.native` | Directly binds FB inputs/parameters for control/drives, reset/STOP, Home/HomeOffset, six jog directions, XY/XYZ, saved points, release/hold, DO/AO, preview and tuning values. | The three displayed joint HOME buttons in this export all bind `PLC_PRG.fbScara.Home`; they are not distinct `HomeJ1/J2/J3` inputs. `HomeAxisMask` is a separate editable parameter and initializes to 7, so a per-axis-looking button is not proof of a per-axis mask. The FB clears momentary inputs after edge sampling. |
| `FB_SCARA_Controller` internal state machine | Converts input edges into priority-selected Motion_Command operations; staged HOME reads each selected axis configuration, writes HmSpeed, then issues command 6 or 10; release is armed/confirmed; Cartesian and saved-point requests share the same single mailbox. | This is internal dispatch, not an independent operator interface. No shared arbiter currently excludes every external/manual producer from an Auto owner. |
| Alternate ST programs | `PLC_PRG_SCARA_Motion.st` calls `FB_PSoC_E84_SCARA` with separate `ScaraExecute`/`ScaraGoHome` interface. `PLC_PRG_SCARA_Controller.st` contains a thin `FB_SCARA_Controller` call. | These are alternate program/source call sites, not proof of active runtime deployment. Search of checked `.st` files found these plus the audited LocalHMI call. Deployment identity is unknown. |

## Acceptance and terminal evidence

- FC16 success indicates only that the Modbus write was sent/accepted at the transport layer.
- `GuiAcceptedSequence` means PLC_PRG consumed the changed GUI mailbox sequence; it is not the controller ACK.
- `FB_SCARA_Controller.AcceptedSequence` is the PSoC/gateway mailbox acknowledgement for the current sequence. `CommandAckTimedOut` stops retransmission after one second; late-ACK recovery reconciles the same sequence and clears the communication diagnostic but does not assert that an operation completed.
- General state/fault fields are controller-wide diagnostics, not a latched terminal result keyed to each GUI request. The staged HOME path is stronger: it requires the matching expected sequence plus state DONE and zero fault before advancing its phase. Random XY additionally correlates the PLC GUI sequence, downstream sequence/ACK, and idle/done state before scheduling the next target.
- Therefore arbitrary manual commands do not yet have a reliable per-command terminal-result contract. The new visual sequencer must not treat an old DONE or an accepted sequence as proof of the current action's success.

## Status image mismatch

At baseline, Python `snapshot()` named `words[55]` `clients` and `words[56]` `server_error`, while also slicing AO commands through `words[52:56]`. The ST publisher maps `GuiStatus[52..55]` to `AO_Command[0..3]` and `GuiStatus[56]` to port 1502. The SCARA Studio adapter preserves the four AO command words and local port. A 2026-10-09 P0 follow-up corrected the legacy Tkinter GUI snapshot to expose `server_port` at word 56 and removed the unsupported `clients` / `server_error` aliases; `test_legacy_gui_status_snapshot.py` verifies AO channel 4 and port 1502. Client/error diagnostics remain unavailable unless a later compatible status version explicitly publishes them.

## Configuration mismatch

The local preview JSON currently says `zero_j2: 187000`, `z_zero_count: 650000`; inspected ST initializers say `ZeroJ2_Count: 197000` and `Z_Zero_Count: 700000`. The user has previously edited retained PLC parameters, so neither file initializes the authoritative live machine. The application must show UNBOUND until a read-only machine profile matches the CODESYS calibration fingerprint.

## Motion and program gaps

- Local mailbox sends one operation at a time; it is not a sequence upload protocol.
- GUI ACK confirms local PLC mailbox processing, not PSoC execution or motion completion.
- The current HMI status exports actual/target encoder counts, but no FK pose or calibration fingerprint.
- The inspected controller has `MoveXY`/`MoveXYZ` and eight save/move teach points; no generic arbitrary Z-only absolute request or separate long recipe store is exposed.
- Motion code contains late-ACK recovery and completion-sensitive state logic. The new sequencer must use a correlated, latched terminal result and must not infer completion from an old DONE.
- Manual Visu inputs and GUI commands both reach the existing controller. Auto ownership must be enforced at a shared PLC arbiter before an automatic recipe is enabled.
- Current motion controls only support approximate coordinated endpoint motion. The editor must label that honestly; no v1 `MoveL` claim.

## Environment constraints observed

- The workspace parent/project directory has no Git metadata. Existing files may be user working state; implementation should be additive, preserving the legacy GUI and CODESYS project files.
- The active Python environment is 3.11.9. PySide6, pyqtgraph, NumPy, PyInstaller, and Nuitka are unavailable in the checked environment; Python package cache contains no PySide6 or pyqtgraph wheel.
- The legacy transport regression uses a deterministic fake socket and patches only `socket.create_connection`, so it verifies fragmented MBAP receive, FC04/FC16 framing, and payload layout without binding a local port; see `tools/test_codesys_scara_modbus_gui.py`. The current Windows sandbox's loopback restriction therefore does not block this protocol evidence. A kernel-level loopback integration test remains environment-dependent and is not needed for offline import/codec acceptance.

## P3 arbiter wiring addendum — 2026-10-08

- The current v41 builder now requests Manual ownership for known GUI opcodes
  1..17 except priority STOP opcode 6, and aggregates direct Visu/legacy-FB
  action inputs before calling `FB_RobotVisualRuntimeBridge`. Persistent
  `ControlEnable` and `ManualIOArmed` levels hold the Manual lease so AUTO
  cannot acquire while those manual modes are enabled. The bridge is ordered
  before the shared controller call and passes its explicit `ManualPermitted`
  output.
- `FB_SCARA_Controller` defaults `ManualPermitted` to FALSE, samples raw edge
  triggers continuously, and gates all inventoried controller action edges
  with the permission. GUI parameter commits are gated as well; priority STOP
  remains independent. The Cartesian MoveXYZ target-Z choice uses the gated
  edge rather than an ungated held level.
- This is source/builder/test evidence only. Retained tuning fields remain
  directly writable from Visu, alternate ST call sites have unknown deployment
  status, and v41 has not been built/reopened in CODESYS. Consequently the
  complete Manual/Auto producer acceptance gate remains open; AUTO acquire,
  capabilities, COMMIT/RUN and ActionAdapter Enable/Dispatch remain disabled.

## P3 native Visu settings staging addendum — 2026-10-08

- The v18/v40 native export still directly binds its input boxes to active
  retained FB fields. The v41 builder now transforms the newly exported
  `SCARA_Control` device image so 37 settings fields use `Visu*` staging
  instance variables for both display and edit bindings. DO/AO and
  `ManualIOArmed` are deliberately not redirected.
- These staging variables are ordinary non-retained FB locals. On startup the
  FB copies current retained settings into the editor bank. A Save Settings
  edge can copy the complete staged bank into retained state only with Manual
  permission, valid bounds, idle/done controller state, no fault, no pending
  mailbox command, and no active HOME phase. Motion-related manual edges are
  rejected while staged values differ from active values; STOP and drive
  disable remain available.
- Offline tests verify all 37 `Value` and `InputBoxVariable` remaps and fail
  closed on a missing or duplicated mapping. The v41 builder also schedules a
  second native export after project reopen to verify remaps survived save/load.
  Full offline suite currently reports 190 passes, but the v41 CODESYS project
  has not been created/built/reopened in this checkpoint. Therefore the native
  transform and ST behavior are source-level only; the actual Visu runtime,
  compiled retention behavior, alternate ST call sites, and deployed project
  remain unverified. No PLC or robot operation occurred.

## Source files examined

- `tools/codesys_scara_modbus_gui.py`
- `tools/psoc_mks_modbus_tcp_gui.py`
- `tools/test_codesys_scara_modbus_gui.py`
- `tools/scara_kinematics.json`
- `Codesys_File/PLC_PRG_SCARA_LocalHMI.st`
- `Codesys_File/FB_SCARA_Controller.st`
- `Codesys_File/README_SCARA_LocalHMI_v18.md`
