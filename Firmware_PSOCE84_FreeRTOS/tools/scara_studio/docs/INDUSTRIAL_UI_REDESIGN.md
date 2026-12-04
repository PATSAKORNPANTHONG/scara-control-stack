# Industrial Engineering Workspace — implementation contract

Approved 2026-10-13. Baseline Studio0.1.40. Target light desktop engineering UI inspired by TIA/CODESYS: Project tree, central workspaces, Properties inspector and Messages dock. Qt Widgets, existing controller services and physical safety gates remain authoritative. No hardware operations are authorized by this UI task.

## Visual contract

- Segoe UI English / Tahoma Thai. Body/table10pt; section/header10pt semibold; workspace heading and primary position12pt; secondary9pt. Font-metric minimum heights protect Thai glyphs; Qt handles scaling once.
- Logical sizes: ordinary control28, main controller action32, STOP36; table28 and command row32; icons16/20. Spacing4/8/12/16. Buttons size to content, not equal expanding columns.
- Background#EEF1F4, surface#FFFFFF, panel header#E2E7EC, text#202A35, secondary#526171, accent#245E8F, selection#DDEAF5, running#D7E4EC. Fault/STOP red, warning/stale amber, good green plus labels. Border1px; radius<=2px. No structural emoji; coherent local SVG icons. No overlapping nested scroll areas or repeated group borders.
- Program tree columns Step/Instruction/Target or Value/Status; loops remain hierarchical. Running row has blue-grey background plus left accent and text, independent of selection. Properties Apply/Revert use existing undo and execution locks. Block Library/Taught Points share one tabbed subpanel; Add/Enter alternative to drag. Missing taught point retains existing insertion gate and visible explanation.
- Teach captured-unsaved versus saved state explicit; I/O per-channel commands and mirrors; failedDO1..8,11,14 remain blocked. Stale data stays cached/marked, never invented zeros. Drives table plus compact Jog/Home and existing HomeALL. Controller Parameters categories retained.

## Frozen component APIs and ownership

- `ui/industrial_theme.py`: `build_stylesheet(font_family: str) -> str`, `apply_role(widget, role: str)`, `configure_table(table, command_rows=False)`, `icon(name: str) -> QIcon`, `COLORS` dictionary. Roles primary, secondary, stop, section-title, secondary-text, value. Table helper supports QTableWidget/QTreeWidget. Theme Executor owns only this module and ui/icons/industrial/. No other writer changes tokens.
- Teach construction extracted to `ui/teach_workspace.py: build_teach_workspace(window)`. Existing window attributes, localization registration and handler wiring remain accessible. Teach Executor owns this module and ui/controller_parameters.py, ui/legacy_telemetry_view.py. Shell alone changes app.py callbacks; coordinate any necessary Teach handler change through Shell.
- Sequence Executor owns ui/sequence_editor.py and ui/execution_status_panel.py. `SequenceEditor.take_inspector_widget()` transfers the single Properties widget to shell; shell reparenting must not duplicate signals. `inspector_requested` signal asks shell to reveal it. Retain block identity in column0 UserRole, MIME formats and all execution gates. Existing standalone editor still includes inspector before transfer.
- Direct Executor owns ui/psoc_direct_panel.py. Add `set_embedded_controls(embedded: bool)` to hide duplicate connection/control actions once shell proxies existing widgets; keep state/fault reason visible. Public `embedded_action_buttons()` returns existing widgets keyed connect, disconnect, enable, disable, reset_fault, stop; shell invokes their click paths and enabled states, never creates controller clients.
- Shell Executor owns app.py and new ui/industrial_workspace.py. Single instances of existing pages/services. Shared toolbar proxies existing per-backend actions and gates. Project200px, Properties300px, Messages collapsible. Under1200logical width inspector defaults collapsed with visible toggle. STOP never overflows. Versioned user layout; reset/fallback safe.
- Senior owns shared translations/ui_text.py, versions, protocol contracts, documentation, integration/build artifacts. Executors request translation keys; no overlapping edits.
- Verification Executor owns new industrial tests/render scripts and related evidence images. Other Executors run existing focused tests; ask verifier for new integration coverage. Auditor read-only after freeze. Everyone preserves concurrent/user edits and does not spawn children.

## Schedule and acceptance

T0 Senior baseline/extraction/contract -> T1 theme -> T2 shell, T3 sequence, T4 direct, T5 teach/settings in disjoint files -> T6 verification -> T7 audit/integration/package. Model for every child gpt-6-luna/xhigh, fork none. Existing project venv and run_tests.ps1; no global dependency modifications.

- Screenshot EN/TH:1280x800,1366x768 at100%;1600x900 at125%;1920x1080 at150%. State whether scale simulated or native. >=12Program rows and16DO channels at1280x800 with Messages collapsed. No workspace horizontal overflow/clipped Thai/hidden STOP.
- Validate focus, contrast>=4.5:1 normal text, interaction states, inspector Apply/Revert/Undo, drag/add/loop/selection, TeachCapture/Save, backend navigation, layout reset/restart and stale/fault/running. Opening/switching/refresh does not send commands. Existing command/telemetry contracts remain unchanged.
- Full regression after integration; independent audit has no blocking findings. Build installer once final source passes; packaged offline smoke. Hardware unverified.

## Source references

- https://docs.tia.siemens.cloud/r/en-us/v20/introduction-to-the-tia-portal/user-interface-and-operation/layout-of-the-user-interface/project-view
- https://content.helpme-codesys.com/en/CODESYS%20Development%20System/_cds_cmd_window_autohide.html
- https://developercenter.robotstudio.com/api/robotstudio/articles/Concepts/Appearances/RibbonElements.html

## Progress

- T0 complete: baseline 0.1.40; Teach construction extracted with existing callbacks. Offline baseline EN/TH captures recorded by T6.
- T1 reviewed PASS_WITH_NOTES: shared theme component checks passed after correcting polished button heights, typography, input focus/disabled styles and generic label borders. Added contrasting Run/STOP variants (32 SVGs total); integration must use light variants on filled buttons.
- 2026-10-14 resume: T2 shell, T3 sequence, T4 Direct, T5 Teach/settings resume in disjoint owned files; T6 owns integration tests and visual matrix. Prior partial edits preserved. No redesign build or target verification yet.
- T4 source complete: 75 focused Direct panel/Home ALL tests passed; 16 command rows at 32 logical px. Integrated viewport acceptance remains pending.
- Candidate version 0.1.41 reserves the industrial workspace feature release. Previous 0.1.40 installer remains preserved until the archive-preserving build.
- T3 complete: Sequence tree and inspector Apply/Revert/Undo/dirty-selection, locked context menu, running visuals and compact status passed focused offline checks. Integration failures remain owned by shell/I/O/verification; final regression pending.
- Integration review found and assigned: whole-window STOP clipping, compressed Project dock, Properties visibility restore, and STOP routing when backend changes during an active Direct producer. Final audit must recheck these fixes.
- T2 completed focused tests: version 3 dock persistence/reset, 200px Project, responsive controller toolbar, backend-aware read-only CODESYS navigation and Direct session STOP ownership; 14 industrial workspace tests passed.
- T5 completed focused tests: compact Teach and Saved/Unsaved baseline, parameter/telemetry presentation. Direct pose remains solely rendered by app freshness gates; helper does not promote stale samples.
- First full regression: 1343 passed, 13 failed, 1 skipped (48.43s). Failures include legacy presentation assertions and one zoom stylesheet regression; owners are correcting against the approved UI contract. This is not a release pass. Final matrix and final regression remain pending.
- Integration resolved the legacy presentation failures, restored Zoom, made Direct/CODESYS action ownership explicit, and added CODESYS-only retained-settings Apply/publication with an in-flight backend lock. Lifecycle regression covers COMPLETE/FAILED/UNCERTAIN without automatic backend change.
- 2026-10-14 delivery checkpoint: 1362 passed, 1 skipped (51.27s), `build_logs/industrial_0_1_41_delivery_20261014.log`. The skip is the OS-denied loopback client (WinError 10013), not target transport evidence. This checkpoint precedes final per-row Analog UI completion.
- Final visual acceptance still open: six Analog table horizontal-overflow cases remain in the 64-case matrix; per-row AO inputs/Apply were found missing in source and are assigned to `final_analog_rows`. No build has started. Thai false failures from an English-only capture assertion were corrected in the capture harness; Thai font-height metadata itself had no failures.

## Delivery checklist

## Follow-up defects — 2026-10-14

### Editable DO hardware status and healthy-only picker

User follow-up: show only usable DO choices and list damaged channels in one note; allow Normal/Damaged selection in Digital I/O Hardware status. Defaults remain DO1–DO8, DO11, DO14 damaged. User explicitly confirmed Normal must restore sequencing eligibility and requested a matching firmware file for flash.

- Frozen units: public configuration is an immutable one-based set of DO numbers 1–16; empty is valid (all normal). Transport offsets remain zero-based and are derived at the boundary.
- Store the annotation in per-user preferences, not program/calibration schema. Malformed configuration falls back to the original damaged defaults. Independent windows/services must not share mutable global state.
- Status changes are local and disconnected-only; no automatic output write, enable or sequence run. Refresh never edits configuration. Both manual writes and sequence/service validation use the same captured policy.
- Hide damaged choices but preserve an existing selected damaged channel as an explicit invalid selection until the user clears it; never silently change the document or bypass validation.
- Firmware masked DO accepts any valid 16-bit channel mask, matching ordinary individual coil addressing; reject zero/value-outside-mask/malformed writes and preserve watchdog admission/atomic update. No new register or protocol schema.
- Owners: core/preferences/domain/service/runner = hardware_status_core; panel/worker = hardware_status_panel; picker/inspector = healthy_do_picker; firmware and exclusive Release build = configurable_do_firmware; app integration/evidence/packaging = Senior. Independent audit follows integration.
- Evidence required: default/custom/empty/malformed policy, persistence, sync/async individual/group gates, no I/O on annotation edits/refresh, 300px EN/TH picker, firmware host tests and actual Release combined HEX. No flash or target operation is authorized by this task.

2026-10-15 delivery for0.1.43: **1431passed,1skipped (88.16s)**; independent source/firmware/package audits found no blockers. Firmware Release and9 native C suites passed; combined HEX is verified with all3core images. Default six healthy choices and16 editable status rows fit the final1280×800 EN/TH captures. Source fixes cover instance-policy defaults for new blocks, all-damaged blocking, duplicate dirty callbacks, NoBrush cell reset and a visible Qt-vector dropdown indicator. Single archive-preserving app build and isolated startup passed,95source hashes unchanged. Evidence: `../../docs/scara_visual_programming/implementation/evidence/do_hardware_status_0_1_43_20261015.md` relative to the Studio project root. Target/installation/native popup/DPI remain unverified.

The installed 0.1.41 user report exposes gaps in the previous offline acceptance: local tab clicks were not tested across recurring refresh, and large logical desktop layouts were not inspected. This follow-up preserves controller behavior and fixes presentation/navigation only.

| Task | Owner | State | Verification required |
| --- | --- | --- | --- |
| Local tabs and Project tree synchronization | fix_navigation | Complete | Timer refresh, both backends, no workers/commands; Properties full-height fix |
| Compact Drives forms | fix_drives_layout | Complete | Wide/narrow/resize regression, unchanged handlers |
| Complete Properties channel labels | fix_properties | Complete | Integrated 300px dock, EN/TH, Apply/Revert, 2→4→2 resize |
| Black dividers across pages | fix_theme_lines | Complete | Before/after native pixel proof, forced-dark palette multi-page captures |
| Integration, independent audit, one package | Senior | Complete | 1394 passed/1 skipped; source/artifact audit PASS_WITH_NOTES; 0.1.42 installer and isolated startup verified |

No target operation is part of this follow-up. Previous release evidence remains historical and does not prove these reported interactions passed.

Final source regression for 0.1.42: `build_logs/industrial_042_final_verified_20261014.log`, **1394 passed, 1 skipped (53.97s)**. Earlier unreproduced Qt access violation remains recorded; exact/localized and broad UI tests plus subsequent full regression passed. Source audit is PASS_WITH_NOTES, no blockers. Packaging starts only after this source freeze.

- [x] T0 contract and Teach ownership extraction, preserve callbacks.
- [x] T1 semantic light theme, typography, focus/disabled states and 32 SVG assets.
- [x] T2 Project/Properties/Messages shell, version-3 layout, backend action ownership and fixed STOP.
- [x] T3 four-column Sequence tree, inspector Apply/Revert/Undo, locked running visuals, Add/drag and Zoom.
- [x] T4 per-channel DO and per-row AO, Drive/Jog/Home, diagnostics. Four AO row inputs/Apply use the existing handler, correct mV/µA ranges and freshness gate; drafts survive refresh/disconnect. Hidden raw/source-age details are exposed in row tooltips.
- [x] T5 Teach Saved/Unsaved baseline, compact Parameters/Monitor, retain dirty edits and source freshness.
- [x] T6 final 64-case EN/TH simulated-scale matrix and full regression: **1366 passed, 1 skipped (75.76s)**. Post-tooltip/channel-identity presentation follow-up: **75 affected tests passed**. All 64 viewport cases passed, plus running-state and Direct Parameters capability captures. Native desktop DPI is unverified.
- [x] T7 independent prebuild and final artifact audit **PASS_WITH_NOTES**, no blocking findings; single standalone/installer build, packaged smoke and 94 unchanged source hashes.

Layout preference version is **3**. The viewport tests require 12 Program rows and 16 DO rows at 1280×800 with Messages collapsed. Smaller logical heights retain one internal table/form scroll area. Properties uses 300 logical px at width >=1200 and an explicit toggle when automatically collapsed below that breakpoint; user-hidden docks remain hidden across restart.

## Built candidate 0.1.41 — 2026-10-14

Single archive-preserving build completed. Previous 0.1.40 deployment is in `build_archives/deployment.previous_20261014_202946_3324_e46343a7`.

- Installer: `deployment/SCARAStudio-Setup-0.1.41.exe`, 30,959,575 bytes, SHA-256 `BCE3BC1BBDEB7FAFD44A8FDDC0C07602F3335135FD046DB817D451BC5D69E7E0`.
- Standalone: `deployment/SCARAStudio.dist/SCARAStudio.exe`, 17,927,680 bytes, SHA-256 `895775DB13195426EADA83F864E0C8E057FA23023EC82712A90B6924B5215D0B`.
- Packaged isolated offscreen startup stayed alive 12 s, empty stdout/stderr; AMD64 PE `0x8664`, GUI subsystem 2; all 32 bundled SVG hashes match source.
- Levels: SOURCE, OFFLINE_TESTED, BUILD_VERIFIED and packaged ARTIFACT_VERIFIED startup/assets. No installer execution, clean-host upgrade, native DPI or target verification. No firmware, register map, watchdog, motion planning or DONE contract change.

Evidence under the main application `docs/scara_visual_programming/implementation/evidence/`:

- `industrial_ui_matrix_20261014.md` and associated PNG/JSON files (64 cases; Qt scale simulation, isolated preferences).
- `industrial_ui_041_artifacts_20261014.json` and `industrial_ui_041_packaged_smoke_20261014.json`.
- `industrial_ui_041_source_before_build.json` / `industrial_ui_041_source_after_build.json` (94 unchanged hashes).

Logs: `build_logs/industrial_0_1_41_verified_20261014.log`, `industrial_ui_matrix_verified_20261014.log`, `industrial_ui_package_041_20261014.log`, `build_windows_20261014_202946.log`, `industrial_ui_smoke_041_20261014.log`. The known skipped test is the OS-denied loopback client (`WinError 10013`); hardware networking is not proven by this release.
