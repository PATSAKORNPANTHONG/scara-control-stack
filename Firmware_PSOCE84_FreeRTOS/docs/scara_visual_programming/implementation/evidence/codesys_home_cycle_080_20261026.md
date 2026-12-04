# CODESYS-owned Home cycle — 0.1.80 / v72 candidate

## User request and scope

The new trace still shows the UI cancelling Home on stale panel feedback after OP11 dispatch. Unlike the earlier trace, it does not show the previous false-STOP ENABLE rejection. Copied user trace `tools/scara_studio/build_logs/home080_user_trace_20261026.txt`, SHA256 `E760A4F13513DE30B2BF82C32CDB5B12C586E1D390EF2CC7183BC38EB88F2C27`. The log contains no actual age values, so it does not prove whether the remaining freshness breach is local acquisition age or UI delivery timing. A read-only diagnostic client attempt stalled in Windows socket creation and was stopped; it returned no frame measurements and performed no command writes.

User explicitly requests a simpler CODESYS interface: one Studio Trigger plus parameters to a PLC FB. Frozen design `design/CODESYS_HOME_OFFSET_CYCLE.md` replaces CODESYS-only UI pre-HOLD/config/Home/post-HOLD choreography with one new operation17. Direct PSoC remains unchanged. Existing PLC HomePhase config and command10 logic is reused. Mandatory all-axis pre-HOLD avoids an unnecessary new conditional input/wiring path; selected-axis post-HOLD is part of terminal completion.

One existing OPC UA Request32/Frame160 ticket, one outer deadline, final command2/selected mask/accepted sequence identity after post-HOLD. Intermediate command2/config8/Home10 cannot finish the cycle. Legacy OP11/12 unchanged. Old PLC rejects op17 without UI fallback or retry. Local PLC feedback, retained Home configuration, limits/J2 compensation, owner/ARM/lease, STOP and fault handling remain authoritative. Homing seek speed is not rewritten; requested RPM remains offset RPM.

## Owners

PLC Executor: new v72 patch/source tests/offline builder/guard from pinned v71. Studio Executor: `opcua_control.py`, `ui/psoc_direct_panel.py`, new cycle tests and the two existing CODESYS Home UI test files, preserving Direct cases and legacy operation tests. Coordinator: shared contract, versioning, integration, exclusive actual builds, artifacts and evidence. Independent Luna/xhigh audit required before build.

## Source and test progress

Studio one-request route and service are implemented. An initial integrated run passed2234tests, but independent audit found three acceptance gaps: raw-sensor freshness was still duplicated in OP17 submission/completion; unchanged enable masks could prevent UI completion; and the older-server unsupported-response exception accepted overly broad identities. Those were fixed before packaging. The final service validates current outer control-frame ownership/armed state and clock consistency, delegates raw sensor/config/limit checks to PLC, accepts only a clean unsupported rejection without a firmware identity, and the worker republishes a correlated terminal enable observation even when masks remain7/7.

Focused final tests passed84cases, including real QThread-to-panel unchanged-mask completion, stale control-frame rejection, stale raw data delegated to PLC reason3 with numerical age diagnostics, terminal result adoption, malformed unsupported responses, Direct behavior, legacy OP11 correlation, STOP interruption and v79 snapshot publication. Final integrated offline regression after those production fixes passed **2242tests in165.66s**, excluding deferred PLC-owned SFC suites. Log `tools/scara_studio/build_logs/home_cycle080_final_regression_20261026.log`. Source review re-audit is pending; no successful build is claimed yet.

PLCv72 source patch applies to pinnedv71 and changes only controller declaration/implementation and bridge implementation. Initial source-derived suite10/10passed; independent review then required explicit active-command checks for internal stages. OP17 phase6 now requiresCMD2, phase11CMD8, phase31CMD10 before reference/phase40, phase41CMD2. Source assertions pin all four and mutation tests reject their removal/change. Legacy OP11/12 bypass remains unchanged. Final root suite **13/13passed**, log `tools/scara_studio/build_logs/home_cycle080_plc_source_final_20261026.log`. Independent PLC source/builder gate PASS_WITH_NOTES. Protocol does not echo active-axis mask: internal stage identity is accepted sequence+command, while the selected mask is locally serialized intent, not claimed as a firmware echo.

Python re-audit PASS after all three findings fixed. Full final2242tests passed. CODESYSv72 guarded invocation refused an already-open IDE (PID42176), with no process stopped. User was asked to Save/close IDE; actual compiler/save/reopen remains pending that user action. A later default-scope Get-Process returned no process, but the elevated guarded builder still found42176. Elevated read-only inspection confirmed a real user IDE opened at16:46 with `--project=...v71...project`, responding, and window title ending `project* - CODESYS` (unsaved changes). It was not a task-owned headless builder and was not terminated. Do not treat default-scope process invisibility as proof that the IDE closed. After the user saves, verify baseline hashes and preserve/rebase any saved user changes instead of resetting them. PLC Runtime may stay running; offline build does not access it.

## Studio artifact

BUILD_VERIFIED/ARTIFACT_VERIFIED: single archive-preserving Studio0.1.80 standalone/installer build exited0, Inno34.547s. Log `tools/scara_studio/build_logs/home_cycle080_build_20261026.log`, no fatal markers. Prior0.1.79 deployment preserved at `tools/scara_studio/build_archives/deployment.previous_20261026_185329_3124_f3b83736`. All124 frozen application files match `tools/scara_studio/tmp/home_cycle080_source_manifest.json`.

Installer `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.80.exe`,38,089,949bytes,SHA256 `1FAEAF98178AD2B60F7EB26FCF3F453A7138C0897144F6B7D6C66DD4241B0701`.

Standalone `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`,49,919,488bytes,SHA256 `1BCBF7F04F9B11622F75433DCE2B4EAFFB9B146DA1B25FA3E4265A431E4312FF`.

Isolated offscreen startup survived12s with no stderr; installer ProductVersion0.1.80. Smoke `tools/scara_studio/tmp/service0180_smoke_5d6b2bdd40d244acb9e36edf2919a5b7/result.json`. Independent Luna/xhigh artifact audit PASS (hashes,AMD64GUI,124files,version,logs,smoke). Standalone Windows version-resource blank remains a nonblocking metadata limitation. CODESYSv72 is still unbuilt, so this is not a complete commissioned pair and old v71 will reject operation17.

No live command, flash, enable, motion or output operation authorized/performed. No physical Home success claimed.

## v72 actual build after IDE closure

User confirmed IDE closed. The saved v71 project hash remained the pinned value, so no user-source rebase was needed. Actual offline CODESYS build at `Codesys_File/studio_command_service_attempts/20261026_191525_339` exited0: compiler0errors/0warnings and additionalchecks0errors. Source inventory, expected controller/bridge edits, preserved mappings, save/reopen and exported OP17 policy assertions passed. No target operation.

Published `Codesys_File/studio_command_service/PSOC_E84_SCARA_Codesys_v72_StudioCommandService.project`,1,532,608bytes,SHA256 `db5c8584e7ab898060d5cf7d558501b5aeb379aab84709178df5bbdfdb5fb5fa`.

Published native15,134,572bytes,SHA256 `84c81b11747058df784855495cb1cd467bf80d5f1d58cdb764e1248216fd93e9`. Published project/native/report copies were hash-checked identical to attempt outputs. Full report `studio_command_service_v72_build_report.txt`; prior versions preserved. Independent Luna/xhigh v72 artifact audit PASS: recomputed published/attempt hashes, parsed actual exported controller/bridge and compared against the exact reviewed transformation, checked all four internal command gates/final-only identity/STOP policy and matching pre/post mappings. BUILD_VERIFIED and ARTIFACT_VERIFIED only; no target commissioning.
