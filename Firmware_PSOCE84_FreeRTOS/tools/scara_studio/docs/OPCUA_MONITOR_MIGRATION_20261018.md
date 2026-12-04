# OPC UA monitor integration — first production slice

**Superseded UI policy:** the user subsequently required OPC UA only for Studio–CODESYS. Source 0.1.56 removes the selectable Modbus path and migrates old preferences; see `OPCUA_ONLY_MIGRATION_20261019.md`. The PLC frame contract and v63 build evidence below are unchanged.

Studio source candidate: 0.1.55 (feature: read-only CODESYS OPC UA monitoring). This version does not imply that an installer has been built or installed.

## Scope and acceptance

Expose real CODESYS controller telemetry through standard OPC UA and show it in SCARA Studio CODESYS mode. Explicit connection only; no connection during construction. One worker owns one UA session. Keep Modbus monitoring as a selectable rollback. OPC UA is read-only in this slice: no program, settings, output, or motion writes and no fallback command connection. Existing commissioning/capability gates stay closed. This is not a claim of PLC Sequence commissioning or Godot integration.

The standalone `GVL_OPCUATest` roundtrip was confirmed by user logs and the CODESYS variable screenshot (RequestId=AckId=AckCount=1, values 1234/12.5/hello). It proves that dummy endpoint only, not this new monitor contract.

## Frozen namespace and frame

`Application.GVL_SCARA_OPCUA` exposes exactly two read-only symbols:

- `InterfaceSignature : STRING(48) := 'SCARA_STUDIO_OPCUA_MONITOR_V1'`
- `MonitorFrame : ARRAY[0..217] OF WORD`

Discover by unique BrowseName, never fixed namespace index/NodeId. Accept derived DataTypes only through bounded inverse HasSubtype links to String / UInt16 respectively; require Good status, correct Variant types, scalar signature, one-dimensional 218-element UInt16 array, and read-only UserAccessLevel. Reject the dummy test signature.

| Frame indices | Meaning |
| --- | --- |
| 0 | Magic 0x534F |
| 1 | Version 1 |
| 2, 3 | Begin generation: high WORD, low WORD |
| 4..39 | Existing VisualExtensionInput[126..161], 36-WORD control snapshot |
| 40..103 | Existing VisualExtensionInput[256..319], 64-WORD runtime snapshot |
| 104..215 | Existing GuiStatus[0..111], 112-WORD legacy telemetry |
| 216, 217 | End generation: high WORD, low WORD |

Embedded windows retain their existing word order, identities, units, validation and freshness rules. The outer generation must be equal, nonzero and even. Publisher first sets begin odd, copies all windows, writes end even, and writes begin even last. Generation advances by two on each publication, skips zero at wrap. The TON preset is 200 ms, with reset/restart scan overhead (nominal publication interval about 220 ms at a 10 ms task); default poll is 500 ms. Actual target cadence is unmeasured. The builder's `MONITOR_PUBLISH_INTERVAL_MS=200` records the TON preset, not a measured interval. A repeated generation must age from its last observed change, not the latest network read. Outer generation guards detect an overlapping PLC copy; target OPC UA array-copy behavior still requires verification. They do not make underlying sensor samples simultaneous/fresh or upgrade legacy telemetry atomicity.

Use existing ControlResult / RuntimeSnapshot / legacy telemetry decoders. Missing/stale/bad data stays unavailable. PLC runtime and control generations remain authoritative for existing LiveStatus. Log interface validation and connection/error transitions without free-form secrets.

## UI and authority

Add an explicit CODESYS transport selector and OPC UA endpoint field (`opc.tcp://127.0.0.1:4840`). First slice supports anonymous SecurityNone only on validated loopback endpoints; no remote plaintext mode or saved credentials. No automatic protocol fallback. While UA is selected, settings writes, program upload/run and separate legacy Modbus connect are disabled with a reason. Both status and legacy telemetry come from the same UA frame/session. Reconnect must work after error or manual disconnect without restarting Studio.

## Work and evidence

| Deliverable | Owner | State |
| --- | --- | --- |
| Contract, integration, dependencies, progress | Senior | Frozen contract |
| UA transport/worker and focused tests | executor_opcua_studio_transport; executor_opcua_finalize | OFFLINE_TESTED; partial-connect cancellation cleanup verified |
| Studio selector/preferences/routing and focused tests | executor_opcua_studio_analysis | OFFLINE_TESTED; transport rollback and retirement/reconnect checked |
| Separate PLC publisher/project builder | executor_opcua_plc_analysis; Senior owns IDE | BUILD_VERIFIED / ARTIFACT_VERIFIED, attempt 6 |
| Actual SDK ephemeral-server integration tests | executor_opcua_sdk_integration; Senior | 18 passed |
| Compiler/save/reopen and integrated checks | Senior | Compiler 0 errors / 0 warnings; 162 focused tests passed; full failure set unchanged |
| Independent review | auditor_opcua_resume | PASS_WITH_NOTES; no material scoped source defect |

No runtime download, flash, enable, output or motion operation is authorized by this implementation milestone. Preserve existing project/runtime and retained data.

## Baseline

SDK asyncua 1.1.8 and its pinned dependencies were installed only in `tmp/scara_studio_venv`; the global Python environment was not modified. Dependency install transcript: `../build_logs/opcua_dependencies_20261018.log`.

Existing monitor baseline: 51 tests passed; the prescribed runner also encountered the pre-existing unrelated `test_home_offset_all.py` collection failure (missing `HOME_CONFIG_BASE_HR`). Transcript: `../build_logs/opcua_monitor_baseline_20261018.log`. Focused runs may explicitly ignore that test file; do not change it or present the full baseline as clean.

## Delivery verification

- CODESYS report: `../../../Codesys_File/opcua_monitor/v63_OPCUAMonitor_build_report.txt`; final marker `V63_OPCUA_MONITOR_BUILD_SAVE_REOPEN_PASS`. Compiler and additional checks passed, clean saves and reopened source/mapping/symbol readbacks passed. The original user v62 file retained SHA-256 `740a86d6f6e7d0aff040cb1b2b00c952efa0ba367a82e9e4387aa54212cffdd8`.
- Builder probe attempts are preserved separately. Corrections concerned Python 2 inventory comparison, ScriptEngine task-name/TIME-literal representation, harmless configured dependency signatures with None variable access, and the correct two declarations of MonitorFrame (GVL plus publisher VAR_IN_OUT). No controller interlock was changed to pass verification.
- Focused final tests: `../build_logs/opcua_focused_final_20261019.log`, **162 passed**. SDK-only `../build_logs/opcua_sdk_final_20261019.log`, **18 passed**. Tests cover custom String/WORD DataTypes, dimensions/quality/access, repeated/torn generations, no write/fallback, cancellation during partial connect, worker retirement and explicit reconnect.
- `../build_logs/opcua_lint_20261019.log`: new UA modules/tests and settings pass Ruff; source compileall passed. Existing unrelated source lint was not reformatted.
- `../build_logs/opcua_ui_smoke_20261019.log` and `opcua_monitor_ui_1280_20261019.png`: offline render at 1280x900 with socket creation forbidden and no worker started. This is not native DPI or target verification.
- Studio source version and installer recipe metadata are synchronized to **0.1.55** for this feature. No standalone 0.1.55 distribution/installer has been built or installed; existing deployment artifacts remain intact. Use `../Launch Source.cmd` for this workspace source candidate.
- Final full regression: **1571 passed, 77 failed in 157.05 seconds**, with the known `HOME_CONFIG_BASE_HR` collection-error file explicitly ignored. Exact FAILED test identities match the existing 0.1.54 baseline: **0 added failures, 0 resolved failures**. This is not a clean full-suite pass. See `../build_logs/opcua_full_final_20261019.log` and `opcua_regression_comparison_20261019.txt`. Updated legacy command-gate test fixtures now explicitly identify Modbus mode; a new test proves an otherwise authorized/fresh command is denied in OPC UA mode. No production gate was weakened.
- Independent Luna/xhigh Auditor: **PASS_WITH_NOTES**, confirming the scoped read-only implementation and actual compiler/reopen evidence. Notes cover the unchanged broader failing baseline, absent production-target cadence/array-copy verification, and unbuilt installer. Generated artifact/source hashes: `../build_logs/opcua_delivery_20261019.json`.
- Target verification for this production monitor, remote encrypted authentication and Godot client integration remain outstanding. No PLC download, output, enable, robot motion or firmware flash occurred.
