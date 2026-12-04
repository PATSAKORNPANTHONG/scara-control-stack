# Studio–CODESYS: OPC UA only — 0.1.56 source candidate

## User request and cause

The user selected CODESYS mode but connected to Modbus TCP 127.0.0.1:1503/Unit 255. Version 0.1.55 deliberately retained Modbus as its default and restored the old transport preference. The displayed log was accurate; the migration behavior was confusing and did not meet the user's intended OPC UA-only connection.

This requirement supersedes the selectable Modbus rollback in `OPCUA_MONITOR_MIGRATION_20261018.md`.

## Required behavior

- Studio–CODESYS connections use only `OpcUaReadOnlyMonitorWorker` and the OPC UA endpoint. No transport selector, Modbus host/port/unit fields, or fallback PLC Modbus connection.
- The central Connect/Disconnect controls own the single UA session and all PLC status/I/O/trend updates. There is no separate legacy Modbus connection button in the app.
- Migrate preference schemas 1–4 automatically to schema 5; ignore stored Modbus choices/addresses. Preserve language, damaged-channel preferences and a valid existing OPC UA endpoint. Persist only those settings, no Modbus connection fields. Legacy dataclass fields/constants remain caller-compatibility values only, not a network route.
- Show `OPC UA` and the actual endpoint in connection logs and status. Read-only command/settings/profile gates and explicit connect/disconnect/reconnect remain enforced.
- Direct PSoC mode and the downstream CODESYS–PSoC Modbus link serve separate purposes and remain available. This task removes the Studio–CODESYS Modbus path, not the drive/board protocols.
- Existing CODESYS v63 OPC UA namespace and frame contract are unchanged. No firmware or PLC download is needed to prepare the Studio source changes. Using the new monitor still requires that the user deploy the v63 candidate.

## Work and evidence

| Task | Owner | State |
| --- | --- | --- |
| App routing and connection UI | executor_opcua_only_ui | Complete; 3 focused tests passed |
| Existing app/UI test migration | executor_opcua_only_tests | Complete; 105 passed plus 18 retired-contract tests passed |
| Preference migration, version, integration | Senior | Complete; 35 focused tests and offline UI smoke passed |
| Independent review | Auditor | PASS_WITH_NOTES; source, hashes and baseline failure identities independently checked |

OPC UA protocol filter: **82 passed**. Filters overlap and must not be summed. Syntax and scoped lint pass. The fresh screenshot is `../build_logs/opcua_only_ui_1280_20261019.png`; the similarly named `opcua_monitor_ui_1280_20261019.png` belongs to historical 0.1.55 and shows the superseded selector.

Final integrated regression: **1572 passed, 77 failed** in 143.63 seconds. The failed test identities exactly match the 77-failure pre-existing baseline: zero added, zero removed. The known unrelated `test_home_offset_all.py` collection error was explicitly excluded. This is not a clean full-suite pass. Evidence: `../build_logs/opcua_only_full_final_20261019.log`, `../build_logs/opcua_only_regression_comparison_20261019.json`, and `../build_logs/opcua_only_delivery_20261019.json`.

Independent Luna/xhigh Auditor: **PASS_WITH_NOTES** for Studio source. No blocking issue in the UA-only route; listed hashes and failure-ID comparison independently verified. Notes: no installer/production target verification; current concurrently changed PLC artifact is excluded/unverified; an importable standalone legacy FC04 worker remains for backend compatibility, but the app never constructs or falls back to it.

## Opening the updated source

Close the previously running Studio process, then open `../Launch Source.cmd`. In CODESYS mode the endpoint is `opc.tcp://127.0.0.1:4840`; press Connect explicitly. The connection log and header identify OPC UA. If the deployed PLC does not expose the v63 namespace, the error is reported without Modbus fallback. Monitoring remains read-only; this release does not enable sequence execution through OPC UA.

No runtime access, output/drive operation, motion, download or flash was performed. Source candidate only; no standalone package was built.

## Concurrent PLC file change

The v63 `.project` changed during this task (last write 2026-10-19 13:34:36 local, 1,335,584 bytes, SHA-256 `3fd2918b303e75c67d347ed6dbe10b6e46111f5f39ca8c23e32ac990ceb2fec1`). No task agent edited or opened the PLC project in this Studio-only slice; the cause is unconfirmed. It was preserved. The historical build evidence applies to hash `aff272385d135e056d735e857374c1b3026700fa407782a25393303175cc3fc3`, not the current file. The current PLC file is excluded from this delivery manifest and is not newly build/artifact verified.
