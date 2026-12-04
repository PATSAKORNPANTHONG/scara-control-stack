# Studio-hosted CODESYS command service — 2026-10-26

## Scope

Studio owns Sequence and SFC graphs, transitions, DI predicates and timers. The existing OPC UA CODESYS command service executes count-based Move XY/Move Z and DO actions through PSoC. The selected backend is captured and rechecked after explicit operator confirmation. A finite build allowlist permits Direct PSoC or CODESYS operator tests; existing commissioning status is not promoted. No new protocol or PLC graph interpreter was introduced.

The v70 PLC project closes legacy graph/upload/settings admission while retaining HELLO, heartbeat, STOP and release. PLC-owned AutoMoveZ/settings command inputs are disabled. Canonical OPC UA bridge/controller/GVL and source freshness/ownership/STOP gates remain preserved from v69. Studio must remain running; this is not autonomous PLC execution.

## Offline evidence

- New hosted-service integration tests: 11 passed.
- UI authorization and affected SFC shell tests: 38 passed.
- Final focused CODESYS/authorization/checker subset: 128 passed.
- OPC UA UI suite: 27 passed after correcting the legacy Cartesian fixture to select Sequence rather than Welcome.
- Pipeline health suite: 16 passed after updating an obsolete error-text expectation from map-version-7 to supported-map. All invalid-map cache/ownership assertions remain.
- Broad final offline suite (excluding deferred `test_sfc_plc_*`): 2,200 passed / 1 failed in 159.24s. The sole failure was the old OPC UA UI integration fixture expecting Sequence controls on Welcome. The fixture now explicitly selects Sequence; its entire file passes 3 tests. No production behavior changed for these fixture repairs. Broad suite was not repeated after this final fixture-only correction.
- Final v70 pure patch suite: 5 passed, including extra-operation/range rejection and timestamp-only normalization.
- Initial restricted runs stalled in Windows loopback socket creation. Their owned processes were identified and stopped; final broad run used the same offline network guard with reviewed execution permissions. That guard blocks real PLC/device endpoints. Earlier failed/stalled logs remain preserved.

Logs are under `tools/scara_studio/build_logs/command_service_076_*`. No clean all-files suite pass is claimed after the last fixture correction. Deferred PLC-owned SFC suites do not validate this Studio-hosted design.

## CODESYS build and artifact evidence

Actual CODESYS V3.5 SP19 Patch 2 compilation reported **0 errors / 0 warnings**, with additional checks **0 errors**. Project was saved and reopened; source inventory, canonical UA source hashes, map7/map8 gates and primary/telemetry mappings passed readback. Both PSoC devices remain at `192.168.1.100:502`, Unit 100, with the existing 125-WORD feedback mapping. Four physical DO channels remain mapped.

Attempt `Codesys_File/studio_command_service_attempts/20261026_124226_643` then failed only at the final exported-native XML parse in IronPython on a non-ASCII project label. Its original report is preserved unchanged with BUILD_ERROR. CPython continuation parsed that already exported native and passed both service policy assertions. The independent auditor repeated this continuation and accepted compiler/artifact evidence with notes. No repeat compile was needed for a parser-only repair.

Published project: `Codesys_File/studio_command_service/PSOC_E84_SCARA_Codesys_v70_StudioCommandService.project`, 1,427,360 bytes, SHA256 `7db2da2899775fd4c613f6ccbc16852774b4c061ccf9f66ccf9d8b2de2a54a74`.

Native export: 15,125,774 bytes, SHA256 `75a1e0f51caecf49544d48c1b26922914007209ca288023ba3a02fc80c3ec7a5`.

Continuation parser SHA256: `7fb8d589e4052846ecd00bc89eff87ad648f33cb62a9e8647cd7b3fbf8f7e69c`. Original report SHA256 `a537f40e132b417fed434a5b552fc757df64b76cac7d8930d43ba4104abaf3f1`. Copies in the delivery folder were checked byte-identical to the attempt outputs.

Independent Luna/xhigh source and builder review: PASS_WITH_NOTES. Nonblocking notes: allowlist template itself should receive independent semantic validation if edited later; XML text comparison normalizes BOM/line endings. Current observed native exports differed only in one archive timestamp, verified independently at raw-byte level.

## Packaging status

BUILD_VERIFIED: Studio 0.1.76 combined standalone/installer build exited 0. Inno compile completed in 39.375s. Build log `tools/scara_studio/build_logs/service076_build_20261026.log` has no Traceback/PermissionError/FATAL/return_code1 markers. Existing optional-project/PySide warnings and Inno x64 deprecation warning remain nonfatal. Prior 0.1.75 deployment preserved at `tools/scara_studio/build_archives/deployment.previous_20261026_124938_7908_d2a9476d`.

ARTIFACT_VERIFIED: AMD64 GUI executable; 124 frozen application source/data/icon hashes unchanged; all 32 bundled icons match. Installer ProductVersion trimmed to 0.1.76. Isolated offscreen startup from an unrelated working directory and separate user-data paths remained alive 12s with empty stderr. Smoke report `tools/scara_studio/tmp/service076_smoke_04017241191141589ba69e78c02da60b/result.json`; frozen manifest `tools/scara_studio/tmp/service076_source_manifest.json`.

Installer `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.76.exe`, 38,072,796 bytes, SHA256 `DDA57CF56E7797621019A47AD8920F850899FF720CF1F79D6670ACB15CBF8999`.

Standalone `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`, 49,848,832 bytes, SHA256 `A2E27B07ECEE82F4D9A6B95CFEC325DCF3E6658408DFB8947F9587C4F146C508`.

Independent Luna/xhigh final artifact audit: PASS_WITH_NOTES. Auditor recomputed both artifact hashes and sizes, checked AMD64 GUI/version/build logs, all 124 manifest files and 32 icons, the prior deployment archive and smoke report. Existing nonfatal warnings and the final fixture-only regression limitation remain recorded. Same-host startup does not establish clean-host installation or physical execution.

## Remaining validation

No PLC login/download, firmware flash, controller connection, Enable, motion, DO/AO write or target test was performed. Physical Sequence/SFC behavior, previous PSoC socket/watchdog symptoms and clean-host installer behavior remain unverified. Use the delivery README for the staged operator test.
