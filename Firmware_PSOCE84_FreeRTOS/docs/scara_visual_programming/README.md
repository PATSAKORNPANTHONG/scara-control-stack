# SCARA Visual Programming App — Agent Handoff

Updated: 2026-10-09 (Asia/Bangkok)

Status: **Execution in progress. The editor/simulator and first offline-build-verified CODESYS runtime slice exist; live program protocol and hardware execution remain disabled.**

This package turns the approved brainstorming direction into a concrete development plan. It describes a Windows desktop application in which an operator teaches positions, drags robot-operation blocks into a sequence, validates the sequence, uploads it, and watches CODESYS execute it.

## Read this package in order

1. [DESIGN.md](DESIGN.md): goal, decisions, stack, architecture, UX, data pipeline, runtime behavior, and expected results.
2. [PROTOCOL.md](PROTOCOL.md): proposed versioned program representation and Modbus upload/run contract.
3. [TASKS.md](TASKS.md): dependency-ordered work packages, deliverables, acceptance criteria, and agent handoff rules.
4. [program.schema.json](program.schema.json): version 1 on-disk document schema.
5. [examples/pick_place.simulation.json](examples/pick_place.simulation.json): schema-valid example; intended for simulation, without a verified machine binding.
6. [OPERATOR_GUIDE.md](OPERATOR_GUIDE.md): current prototype operator workflow and safety boundary.
7. [FEATURE_SUPPORT.md](FEATURE_SUPPORT.md): verified, staged, disabled, and not-yet-integrated features.

The Markdown design documents are written in English so that another agent can directly use the technical requirements. UI labels and operator documentation may later support Thai and English.

## Goal

Deliver a packaged Windows application that supports no-code SCARA pick-and-place programming with:

- a drag-and-drop sequence editor;
- reusable named positions and hand-guided teaching;
- Move to Point, Move Z, Vacuum ON/OFF, Set DO/AO, Wait, Wait DI, and finite Repeat blocks;
- validation, local simulation, program upload, Run, Single Step, boundary Pause/Resume, and Stop;
- live robot, I/O, position, RPM, and INA226 current displays;
- CODESYS-owned sequence execution through a new `FB_RobotSequencer` and the existing motion controller;
- save/load project files and a Windows installer/executable.

The application is a program editor and HMI. CODESYS remains the execution authority, and the PSoC remains the gateway to the drives and Custom I/O Shield.

## Decisions to carry forward

| Area | Selected direction |
| --- | --- |
| Desktop framework | CPython 3.12 x64 + PySide6 / Qt Widgets |
| Initial editor | Structured sequence cards; drag to insert/reorder; automatic sequential connections |
| Complex flow | Finite Repeat in v1; If/Else and a diagram view in a later version |
| Program source | Versioned JSON with point IDs, tool IDs, and stable node IDs |
| Execution | Compile JSON to a bounded instruction table; interpret it in CODESYS |
| PLC implementation | Structured Text FBs; no CODESYS rebuild for each recipe edit |
| Communication | Continue through the local CODESYS Modbus TCP server; versioned extension for programs |
| Motion meaning | Endpoint positioning using the existing approximately coordinated joint-motion behavior |
| Packaging | `pyside6-deploy` / Nuitka, initially standalone folder plus installer |
| Early development | Simulator first; live connection is a later integration milestone |

These are design choices, not claims that the current runtime supports them.

## Existing implementation to inspect

Project root: `D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS`

| Source | Why it matters |
| --- | --- |
| `tools/codesys_scara_modbus_gui.py` | Working Tkinter HMI; local transport, mailbox encoding, status decoding, Random XY, teach, I/O, and trends |
| `tools/psoc_mks_modbus_tcp_gui.py` | Existing `ModbusTcp` framing and signed-value helpers; extract only reusable transport code |
| `tools/test_codesys_scara_modbus_gui.py` | Existing offline codec/transport tests |
| `tools/scara_kinematics.json` | Local preview configuration; currently not proof of the live retained PLC calibration |
| `Codesys_File/PLC_PRG_SCARA_LocalHMI.st` | Current local server, 32-word command mailbox, 112-word status image, opcodes 1–17 |
| `Codesys_File/FB_SCARA_Controller.st` | Motion/teach/I/O interface, retained calibration, homing, ACK handling, and arrival estimates |
| `Codesys_File/FB_PSoC_E84_SCARA.st` | Additional motion interface/reference; verify which FB the actual target project uses |
| `Codesys_File/README_SCARA_LocalHMI_v18.md` | Notes on approximate coordinated arrival and underlying drive limitations |
| `proj_cm33_ns/config/gateway_config.h` | Current firmware scheduling, network, and watchdog configuration |

Do not infer the running PLC version from a file name. Compare the selected project and its online retained configuration with these sources during live commissioning.

## Baseline facts and issues

- Current endpoint: `127.0.0.1:1502`, Unit ID `1`.
- Legacy status: FC04, offsets `0..111`, magic `0x5343`, version `2`.
- Legacy mailbox: FC16, holding-register offsets `0..31`.
- Current status polling target: 25 Hz; the GUI event drain uses a 20 ms callback.
- `PLCLink` already serializes socket access in a worker thread.
- The current app supports eight PLC teach slots. The new app must have its own larger point library rather than overwrite those eight slots to run every program.
- `GuiAcceptedSequence` means the local mailbox was processed. It is not proof of gateway acceptance or motion completion.
- The original legacy status snapshot mislabeled word 55 as `clients` and word 56 as `server_error`, even though the ST publisher assigns them to AO channel 4 and the local port. The SCARA Studio adapter and legacy GUI now preserve AO words 52..55 and word 56 as `server_port`; a focused regression covers channel 4 and port 1502.
- On this inspection date, local JSON uses `zero_j2 = 187000` and `z_zero_count = 650000`; ST initializers use `197000` and `700000`. Neither overrides live retained values. Do not automatically copy either set into the machine.
- The current controller estimates coordinated arrival; sequential RTU command dispatch and drive quantization prevent a claim of exact start/finish synchronization.

## First useful implementation milestone

Completed P2 milestone: a separate application entry point opens in Simulation mode. An operator can drag Move/Vacuum/Wait/Repeat cards, edit parameters, teach simulated points, save/load JSON, validate it, and watch the active card progress during simulation. This workflow does not depend on CODESYS being installed.

The first live milestone is the same recipe uploaded as an immutable program to `FB_RobotSequencer`, with correlated completion and a consistent active-step display.

## Current implementation status

The current progress source is [`TASKS.md`](TASKS.md), with detailed evidence in [`implementation/HANDOFF.md`](implementation/HANDOFF.md) and feature boundaries in [`FEATURE_SUPPORT.md`](FEATURE_SUPPORT.md). The latest `run_tests.ps1` invocation collected 613 tests: **612 passed, 1 skipped in 31.91 s**; a concise result record is [`implementation/evidence/scara_studio_integrated_tests_20261009_current_summary.txt`](implementation/evidence/scara_studio_integrated_tests_20261009_current_summary.txt). The skip is the synthetic loopback socket test when OS policy denies local access. The previous retained raw transcript covers 610 tests (**609 passed, 1 skipped**). After the 0.1.3 metadata and packaging assertions, the focused packaging/runtime selection passed **10 tests**. The P5 disposable-config/download-flag guard was re-run separately and passed. P1 typed mapping rejects lossy boolean/integer/numeric coercions, and P2 Qt drop-event tests cover block and point drops. The CODESYS v54/v55 candidates have offline build/reopen/native-export evidence; v55 is not target verified. P3/P4 mapped-window readback, calibration/tool identity, event timing, and commissioning remain open, while capabilities and Enable/Dispatch stay closed. P5's 0.1.3 standalone and installer are build/artifact verified; the exact installed executable starts and loads the bundled example from an unrelated CWD with Python removed from its child `PATH`, but this is not a clean-host test. The user confirms installing the exact 0.1.3 installer and supplied a complete simulation log reaching END. Read-only uninstall metadata and an installed-file hash confirm version 0.1.3 at `C:\Program Files\SCARA Studio\` and exact standalone hash match. The user reports a recipe persisted after close/reopen at `C:\Users\Acer\Documents\SCARA Studio\program.scara.json`, and the current recipe passes the source model loader/compiler; update/data preservation, clean Windows x64 without Python, Defender behavior, and uninstall remain open. The user confirms no PSoC is connected; a current local inspection found no CODESYS process or listener on ports 1502/1503, and no target readback, PLC download, or actuation was performed.

## Expected final handoff

- Application source organized by UI, domain, compiler, transport, and simulation.
- Reproducible dependency lock and packaging configuration.
- ST source and a documented, built CODESYS integration project.
- Versioned protocol document and matching Python/ST fixtures.
- Simulation example projects and a live commissioning report.
- An installable Windows build with user-writable projects/configuration/logs.
- A clear list of supported features, measured limitations, and remaining work.

This document package authorizes no automatic homing, drive enable, motion, firmware flash, or PLC download. Those operations must follow the user's separate commissioning instructions and the normal project workflow.

Windows packaging prerequisites and the current build limitation are recorded in [`tools/scara_studio/PACKAGING.md`](../../tools/scara_studio/PACKAGING.md).

## Handoff-package verification

The source schema was checked with a Draft 2020-12 validator, the example conforms to that schema, node/point/tool references and IDs were checked, and relative Markdown links resolve. The example's expected expansion was checked arithmetically: 31 instructions, 760 WORDs, seven chunks with a 40-WORD final chunk.

These checks validate the design artifacts. Current implementation and offline build evidence are tracked in [`implementation/HANDOFF.md`](implementation/HANDOFF.md); live PLC/hardware execution and download remain unperformed.

## Next implementation step

Continue from [`TASKS.md`](TASKS.md) and [`implementation/HANDOFF.md`](implementation/HANDOFF.md). The CODESYS v55 journal candidate passes offline build/reopen and native export. Version 0.1.3's exact installer is confirmed installed at `C:\Program Files\SCARA Studio\`; read-only installed-file SHA-256 matches the built standalone, and the user reports 24/24 simulated actions accepted and successful through END. The user also reports an installed-app recipe persisted at `C:\Users\Acer\Documents\SCARA Studio\program.scara.json` after close/reopen. P3/P4 still need a reachable, identity-confirmed runtime for read-only map/timing checks; the current host has no listener on 1502/1503, no matching CODESYS process, and no PSoC is connected. P5 still needs update/data-preservation, clean Windows x64 without Python, Defender, and uninstall checks; the user reports no separate clean PC/VM is available. Keep capabilities at zero and Enable/Dispatch disabled until their independent evidence gates pass. No target access or download is authorized by this document.
