# Simple Direct Sequencer — delivery 2026-10-13

## Implemented

Studio 0.1.34 Direct palette: Set DO On, Set DO Off, Move XY, Move Z, Delay, For Loop and Sequence Loop. DO steps accept multiple healthy channels and document-local names. DO1–8, DO11 and DO14 remain disabled. Vacuum and Analog are excluded from this sequencer. A starter DO9 On/Delay/Off program is available; physical opt-in and manual Connect/Arm remain explicit.

Teach captures signed J1/J2/J3 encoder counts without fabricated Cartesian coordinates. XY uses absolute J1/J2 targets; Z uses absolute J3. Motion requires confirmed Enable, fresh feedback and correlated terminal DONE. No Cartesian interpolation or synchronized arrival claim is made. Continuous sequence loop is count0 and terminates through STOP.

Firmware adds exact FC16 HR120/count2 mask/value and IR81 capability bit6. Unselected outputs are preserved. Unsupported firmware has no sequential group-write fallback. Legacy firmware FC05/FC15 remain compatible and are not a universal damaged-channel ban. TLM1 schema1 stays holding120/input121/510 bytes; full map snapshot holds122 registers.

## Verification

- SOURCE / OFFLINE_TESTED: prescribed Studio regression 1231 passed, 1 skipped (host-policy synthetic loopback denied), log `../../../../tools/scara_studio/build_logs/full_tests_simple_direct_0_1_34_final_20261013.log`.
- Native C regression: 9 suites PASS, `simple_direct_native_regression_final_20261013.log`. Telemetry production-source test checks full snapshot capacity122 and exact legacy packet510 bytes.
- Independent integrated audit PASS_WITH_NOTES; subsequent telemetry compatibility audit PASS. Notes: legacy external-client write scope and target commissioning remain separate.
- BUILD_VERIFIED: Studio standalone `build_windows_20261013_120753.log`, installer `installer_simple_direct_0_1_34_20261013.log`, and full firmware Release build `simple_direct_firmware_build_final_20261013.log`, all exit0. The first firmware compiler attempt exposed a telemetry size dependency; the corrected build preserves the old packet contract.
- ARTIFACT_VERIFIED: Studio executable PE machine0x8664/subsystem2; isolated offscreen smoke alive after12s, then only the owned process stopped. Pre-build hashes of12 application/map source files were unchanged after packaging. Firmware delivery copy SHA matches build/app_combined.hex.
- No target connection, live read/write, Arm, motion, flash, PLC download or installer execution was performed. Not TARGET_VERIFIED. Offline runner/service tests do not establish real timing or physical output completion.

## Artifacts

| Artifact | SHA256 |
| --- | --- |
| `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.34.exe` (30,761,405 bytes) | `A929D40B7160439E60597147D352E30DFA3227000A580B23BA17A99E1BB8D138` |
| `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe` | `289A31701DE8785F5F988033FB36D122F32B8368716CB5892A7AA22BE9F0AAEC` |
| `scara_simple_direct_sequence_20261013_app_combined.hex` (1,060,186 bytes) | `EE66C521DCCC83FFA9A16FA69F2D65032534A54A1FE9A039ED6D2D155BFAB633` |

Offline editor screenshots cover1280×800 and1920×1080 at100/125/150% scale. They verify the standalone editor layout, not the whole application or target behavior. Prior deployment preserved in `tools/scara_studio/build_archives/deployment.previous_20261013_120753_7212_ddea78c6`; prior firmware preserved in `tmp/pre_simple_direct_sequencer_20261013_app_combined.hex`.

## First target check

Use matching firmware and Studio. Start with the healthy DO starter sequence and inspect accepted command mirror/readback and actual output separately. Only after that succeeds, commission count Teach and count motion with selected axes enabled, clear working space and existing STOP/fault/watchdog conditions intact.
