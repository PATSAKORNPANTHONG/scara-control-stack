# SCARA Studio Windows packaging

## 0.1.107 Adjusted weight classification and OPC UA reporting — 2026-11-30

Direct PSoC and CODESYS classify the adjusted weight, including Studio-hosted SFC payload branches. `StudioPayloadDecision` reports the adjusted `mass_g`, `raw_mass_g`, and signed `offset_g` in grams. The CODESYS v95 relay and firmware wire format are unchanged.

The full offline rerun passed 2,962 tests after the run concurrent with compilation aborted at a Direct PSoC worker test. The AMD64 standalone passed 12 seconds of isolated startup with empty stdout and stderr. Inno Setup 6.7.3 built `deployment/SCARAStudio-Setup-0.1.107.exe`, 38,320,609 bytes, with ProductVersion 0.1.107 and SHA-256 `BE4927EA21D50DBE364759E064094062110BE025EB60A7C4F05A4D7550D88158`. The standalone SHA-256 is `D186037BC871FB936FB12919F3AA52F5BB9A003349205997ABA7A8A1E4AA5124`.

Evidence is in `build_logs/full_suite_0_1_107_serial.log`, `build_logs/build_windows_20261130_124205.log`, `build_logs/installer_0_1_107.log`, and `build_logs/smoke_0_1_107.json`. The 0.1.106 deployment was archived at `build_archives/deployment.previous_20261130_124205_32932_59299715`. Installation and on-device verification remain pending.

## 0.1.106 Direct PSoC debug weight offset — 2026-11-30

Direct PSoC Diagnostics adds an opt-in weight offset for display, prefilled with −60 g. Raw estimates still drive classification and published decisions. The Direct setting is local to the running Studio session. CODESYS continues to read its offset from the PLC.

The full offline suite passed 2,958 tests. The AMD64 standalone passed a 12-second isolated startup with empty stdout and stderr. Inno Setup 6.7.3 built `deployment/SCARAStudio-Setup-0.1.106.exe`, 38,318,736 bytes, with ProductVersion 0.1.106 and SHA-256 `720486DB7E3273F1481E920E762E1CFE058793901144992C306FDA20C12BB575`. The standalone SHA-256 is `2C6458147C6EA556027F42FF3C6E52DDD1831E33D34434788740E671486D4F7B`.

Evidence is in `build_logs/full_suite_0_1_106.log`, `build_logs/build_windows_20261130_122539.log`, `build_logs/installer_0_1_106.log`, and `build_logs/smoke_0_1_106.json`. The 0.1.105 deployment was archived at `build_archives/deployment.previous_20261130_122539_28976_f2a73f1c`. Installation and live hardware verification remain pending.

## 0.1.105 CODESYS payload weight offset — 2026-11-30

The installer includes the CODESYS payload weight offset editor and raw and adjusted estimate display. The shared offset setting is available with the CODESYS v95 payload weight project. The previous 0.1.104 deployment is preserved under `build_archives/deployment.previous_20261130_121537_5656_4211857c`.

The focused packaging, payload display, and OPC UA suite passed 48 tests after the version update. The standalone and Inno Setup 6.7.3 builds completed. The AMD64 standalone stayed open for 12 seconds in an isolated offscreen startup with empty stdout and stderr. The generated module constants contain the weight offset UI, the new OPC UA GVL name, and version 0.1.105. The installer version resource reports 0.1.105.

Installer `deployment/SCARAStudio-Setup-0.1.105.exe`, 38,318,335 bytes, SHA-256 `D0659274CDB00756C97A1478D52B6D3AA91EB3A54C38013450CEB02B7E1F932B`. Standalone SHA-256 `FF6785A742E9311F72C5244C7972479B461D5AEC84DE342FEA5B3ACE4D2789DE`. Evidence is in `build_logs/build_windows_20261130_121537.log`, `build_logs/installer_0_1_105.log`, and `build_logs/smoke_0_1_105.json`. Installing on a host and connecting to a PLC were outside this verification.

## 0.1.103 Teach point deletion — 2026-11-19

The Windows installer adds an undoable Delete selected point action to Teach for SFC and Sequence. Full offline suite passed 2,918 tests (`build_logs/full_suite_0_1_103.log`). The standalone and installer builds passed (`build_logs/build_windows_20261119_154717.log` and `build_logs/installer_0_1_103.log`). The AMD64 executable stayed open for 12 seconds offscreen (`build_logs/smoke_0_1_103.json`). The prior deployment is archived at `build_archives/deployment.previous_20261119_154717_38824_08ca17ae`.

Installer `deployment/SCARAStudio-Setup-0.1.103.exe` reports ProductVersion 0.1.103 and is 38,302,208 bytes. SHA-256 is `7F8B396A668F2F59650F0A2D123C178FD993A50124F21905F3BD72E1C412B3DB`. No installation or target validation was performed.

## 0.1.102 CODESYS first payload estimate — 2026-11-19

This installer includes the fix that accepts the first matching estimate when CODESYS reports no prior result generation. The full suite passed 2,916 tests immediately before the version update. After that update, 59 focused tests passed (`build_logs/package_checks_0_1_102.log`).

The standalone and Inno builds passed (`build_logs/build_windows_20261119_135818.log` and `build_logs/installer_0_1_102.log`). The AMD64 executable stayed alive for 12 seconds in an offscreen startup test (`build_logs/smoke_0_1_102.json`). Its SHA-256 is `9079471A5666C20385C0E019620ED43205FEFA041443B8DD44B790E39DE123E5`.

Installer `deployment/SCARAStudio-Setup-0.1.102.exe` reports ProductVersion 0.1.102 and is 38,296,441 bytes. SHA-256 is `BC0A3C291AB9C6F5FB6AC20986BF7EDC31BAB19429B8D7F616CDE209E9CCBC3C`. The prior deployment was archived at `build_archives/deployment.previous_20261119_135818_2928_00e2b2a5`. No installation or target verification was performed.

## 0.1.93 CODESYS Weight Estimate and payload status — 2026-11-13

The installer packages the Studio-hosted Sequence and SFC changes for
CODESYS encoder-count Move Z estimates and the payload presence indicator.
Live estimation requires the separately built CODESYS v75 PayloadEstimate
project and a PSoC firmware version advertising the result capability.

`build_windows.ps1 -ReplaceExistingOutput` archived 0.1.92 under
`build_archives/deployment.previous_20261113_122411_7236_b280c168`.
`build_installer.ps1` compiled successfully with Inno Setup 6.7.3.
The focused offline suite passed 260 tests
(`build_logs/codesys_payload_estimate_093_offline.log`). The AMD64
standalone process stayed alive for 12 seconds in an offscreen launch
with empty stdout and stderr. Qt did not put the application log in
the temporary profile, so the startup version was not confirmed from
that log. The installer version resource reports 0.1.93.

Installer `deployment/SCARAStudio-Setup-0.1.93.exe`, 38,252,821 bytes,
SHA-256 `206048F3B8C8507AA8E374B6016E776F6833560BE97A4EAD3333F7DE3273D4FD`.
Standalone SHA-256
`E575B5C753656262313D1263484765428E0CA96AB561598AD36D216D09B7BA27`.
Build log `build_logs/build_windows_20261113_122411.log`.
Installer execution and hardware checks are unverified.

## 0.1.92 Payload weight on Sequence and SFC — 2026-11-12

Sequence and SFC show the current payload estimate and classification from
Diagnostics. The build includes configurable target weight and tolerance,
and supports payload model v3 (55 samples).

Built with `build_windows.ps1 -ReplaceExistingOutput` and
`build_installer.ps1` (Inno Setup 6.7.3). The first build stopped at a
missing Dependency Walker in the selected cache; the successful build
used the existing workspace cache. The 0.1.91 deployment was archived.
54 focused tests passed. The exact AMD64 standalone stayed open for 12
seconds in an isolated offscreen startup with empty stderr.

Installer `deployment/SCARAStudio-Setup-0.1.92.exe`, 38,240,182 bytes,
SHA-256 `A31865D6DCA2E9AD33A396110FA03900B729FC95A430C067EC0D790BAD9AD99C`.
Standalone SHA-256
`8EC015AE154959F29524BADF926117DD213B8A8EB140158AF6CD81883BB8BC64`.
Build log `build_logs/build_windows_20261112_130947.log`.
Installer execution and hardware checks are unverified.

## 0.1.85 Direct watchdog contract — 2026-11-01

Studio's lease is 500 ms to match the current firmware timeout. Cached
pre-heartbeat safety freshness stays 250 ms; feedback freshness 700 ms and
existing poll/heartbeat cadence are preserved. No firmware or CODESYS changes.
The protocol does not negotiate this duration; use the paired 500 ms firmware.

Focused service/transport/contract tests: 231 passed. Integrated Direct UI,
Sequence, SFC, Payload, reconnect and packaging tests: 263 passed; the final UI
mock-label adjustment was followed by 73 passing panel tests. Independent
source audit: PASS_WITH_NOTES. No clean full-suite pass is claimed.

Standalone and installer built successfully; exact AMD64 EXE passed 12-second
isolated offscreen startup with empty stderr and matching frozen source hashes.
Installer `deployment/SCARAStudio-Setup-0.1.85.exe`, 38,185,095 bytes, SHA-256
`DC772EA2BA4B2FE78C2E726B6BDCDE025C853E91F65588A4E1206662921EA468`.
Previous 0.1.84 deployment archived. No installation or target operation.
Evidence: `../../docs/scara_visual_programming/implementation/direct-watchdog-085.md`.

## 0.1.84 automatic payload capture repeat — 2026-11-01

Direct PSoC runner sends and confirms one owner CLEAR immediately before the
first automatic Move Z capture of a fresh session. Repeated captures and SFC
children retain their shared context. Firmware and PLC are unchanged.
Focused runner/payload/transport tests: 180 passed; packaging: 9 passed.
Independent source audit: PASS_WITH_NOTES. Broad regression remains incomplete:
the bounded rerun stopped at an old 500 ms stale-age assertion (318 passed,
1 failed), against the current 700 ms policy; no full-suite pass is claimed.

Standalone and Inno installer built successfully. The AMD64 standalone passed
a 12-second isolated offscreen startup with empty stderr and matching frozen
source hashes. Installer `deployment/SCARAStudio-Setup-0.1.84.exe`, 38,186,490
bytes, SHA-256 `1B08898B004771AB83E543217F008579EAF9C392AF23591AA5D263F765835754`.
Old deployment was preserved before the successful build. No installation or
target operation occurred. Evidence and remaining target checks:
`../../docs/scara_visual_programming/implementation/payload-repeat-084.md`.

## 0.1.81 Home stage timeout — 2026-10-26

CODESYS OP17 keeps the requested timeout for each logical pre-HOLD, selected-axis
config read, CMD10 Home/Offset and post-HOLD stage. Studio waits for the bounded
whole-cycle budget `(selected axes+3)*T+1000ms`, capped600000ms, plus2seconds.
Pair with CODESYSv73. Direct PSoC and other operations retain their behavior.
The separate PLC stale-feedback rejection remains unresolved; freshness and
watchdog thresholds were not changed.

Single standalone/installer build and12second isolated startup passed; stderr was
empty and all124frozen app source hashes matched. Installer
`deployment/SCARAStudio-Setup-0.1.81.exe`,38087927bytes,
SHA256`2DEA9280FB56A6ADD11480BA11C05574182A28F20757C0E3A47A90D24E240BAE`.
Broad regression recorded2244passed/3UItesttimingfailures; final affected modules
passed117after independently reviewed test-only clock/scheduling repairs. No clean
full-suite rerun is claimed. CODESYSv73 compiler0errors/0warnings, save/reopen and
independent artifact checks passed. No target operation or installation occurred.
Evidence:`../../docs/scara_visual_programming/implementation/evidence/home_stage_timeout_081_20261026.md`.

## 0.1.80 CODESYS-owned Home cycle — 2026-10-26

Home + Offset in CODESYS mode sends one operation17 with parameters; PLC owns pre-HOLD, retained config/Home+Offset and post-HOLD. Direct PSoC remains unchanged. Pair with CODESYSv72; v71 rejects17 without UI fallback. Final2242offline regression tests passed; source re-audit PASS after freshness-ownership, unchanged-mask completion and unsupported-response findings fixed. PLC13source tests passed; actualv72compiler/save/reopen/source/mapping checks passed0errors/0warnings.

Single Studio build and12s isolated startup passed; all124frozenfilesmatch; independent artifact audit PASS. Installer `deployment/SCARAStudio-Setup-0.1.80.exe`, SHA256 `1FAEAF98178AD2B60F7EB26FCF3F453A7138C0897144F6B7D6C66DD4241B0701`. Evidence `../../docs/scara_visual_programming/implementation/evidence/codesys_home_cycle_080_20261026.md`. No target operations; physical Home/clean-host installation remain unverified.

## 0.1.79 CODESYS Home wait feedback — 2026-10-26

Publishes accepted immutable OPC UA snapshots during synchronous command waits so Home safety receives current source data; no freshness threshold/STOP/watchdog change. Pair with CODESYSv71, which prevents a prior accepted STOP echo from rejecting pending ENABLE. No PSoC firmware change. Integrated2224tests pass; final affected68pass inclobservererror STOP/disconnect coverage. CODESYSv71 compiler0errors/0warnings and save/reopen/native/mapping audit PASS.

Single standalone/installer build and12s isolated startup passed;124frozenfilesmatch. Installer `deployment/SCARAStudio-Setup-0.1.79.exe`, SHA256 `21E74F79F25CF30D20D98F512D3F5408243F01A8A8702190FC7DA8EEBFF0622D`. Evidence `../../docs/scara_visual_programming/implementation/evidence/codesys_home_079_20261026.md`. No target operations; physical Home and clean-host install unverified.

## 0.1.78 SFC action entry and Move XYZ — 2026-10-26

Step Properties exposes Add / edit actions above a bounded list, and empty-Step editing opens enabled. Move XYZ is available for count-based Sequence/SFC actions on Direct/CODESYS, using one existing MoveJ mask0x07 and all three taught counts. No firmware/register-map change or Cartesian/synchronized-arrival guarantee. Final affected suite160passed, independent source review PASS_WITH_NOTES; broad2216passed/2obsoletepaletteexpectationfailures are documented separately and not claimed as a final-snapshot pass.

Standalone/installer build and 12s isolated startup passed. Installer `deployment/SCARAStudio-Setup-0.1.78.exe`, SHA256 `3E2BF53C68157DCFBF3A0C7D72AB320496ECF211C4F7330658026F2B98F48B01`. Evidence `../../docs/scara_visual_programming/implementation/evidence/actions_xyz_078_20261026.md`. No target operations; physical behavior and clean-host install remain unverified.

## 0.1.76 Studio-hosted CODESYS command service — 2026-10-26

Sequence/SFC logic stays in Studio; physical SFC operator-test authorization now explicitly accepts Direct PSoC or CODESYS, with exact backend confirmation and existing ownership/feedback gates retained. Count-based motion and four physical DO channels use the existing OPC UA command service. CODESYS v70 companion project closes legacy PLC graph/upload admission. No target operations performed.

Single combined standalone/installer build passed. AMD64 GUI startup remained alive 12s in isolated/offscreen mode, 124 frozen application files unchanged, 32 bundled icon hashes match. Installer `deployment/SCARAStudio-Setup-0.1.76.exe`, SHA256 `DDA57CF56E7797621019A47AD8920F850899FF720CF1F79D6670ACB15CBF8999`. Previous 0.1.75 deployment preserved. Full tests, logs, artifacts and limitations: `../../docs/scara_visual_programming/implementation/evidence/studio_codesys_service_076_20261026.md`. This is an operator-test candidate; physical execution and clean-host install remain unverified.

## 0.1.72 Direct SFC operator-test delivery — 2026-10-25

Standalone/installer BUILD_VERIFIED and ARTIFACT_VERIFIED; Direct/common1771passed/1OS-denied-loopback skip, isolated packaged startup12s,134 frozen source hashes unchanged,32 icons and Direct DI example match. Installer `deployment/SCARAStudio-Setup-0.1.72.exe` (37974845bytes), SHA256`247C7C6D65AADA0055C344C7F0CD29AB25AA2FF823C0F253DC0E80FA695DFD54`. Direct-only operator test; map8 required for physical DI SFC. No target/installer installation/clean-host verification. CODESYS/native expansion deferred. Full evidence and review limitation: `../../docs/scara_visual_programming/implementation/evidence/direct_sfc_072_delivery_20261025.md`; guide `../../docs/scara_visual_programming/Direct_SFC_Test_Quickstart.md`. Historical source status below is superseded for this Direct delivery.

## Current development source — 2026-10-24

T7 SFC diagnostics and the DI5–DI16 display repair are under development after the 0.1.71 source freeze. The executable below does not contain these later changes. Earlier focused SFC source tests passed75 cases; integrated regression has unresolved failures. No replacement package or target verification is claimed. See the current implementation handoff for exact test logs and scope.

## 0.1.71 SFC candidate — 2026-10-23

- Adds schema-v2 SFC Designer, virtual DI simulator, explicit legacy-copy import/mapping report, and Studio-hosted supervision. Existing schema-v1 Sequence remains available. Map7/8 controls are accepted; physical SFC DI evidence requires genuine map8 acquisition identity. Application physical SFC dispatch gate is hard-closed pending commissioning; no PLC-local SFC capability is claimed.
- Hosted runner/panel and new modeless UI/lifecycle received independent SOURCE reviews. Python syntax compilation passed. Subsequent focused source-runtime/UI tests are recorded in the handoff; the packaged executable itself has not been launched or installed, and no target operations have been performed in this goal. Do not interpret a successful package build as runtime or device evidence.
- Version 0.1.71 identifies this feature candidate, not repeated tooling probes. Version sources synchronized. Original 0.1.70 deployment preserved at `build_archives/deployment.previous_20261023_223256_35684_b5cca4c2`. Source hash inventory: `build_logs/sfc_0_1_71_sources_before.json`.
- First packaging invocation never reached the builder because Developer Shell changed its working directory. The next invocation explicitly restored the project directory. Standalone build passed in `build_logs/build_windows_20261023_223256.log` (Python3.11.9x64/Nuitka4.1.1/MSVC14.3); Inno6.7.3 compile passed in `build_logs/build_installer_sfc_0_1_71_20261023.log`. Optional-project/import warnings and deprecated Inno `x64` warning are retained.
- Standalone:49297920bytes, AMD64GUI PE, SHA256`1DA5C5F8160BA9524E0C4EB62A9526D28EB734339319D43B099D32CA1D665E27`. Installer:37955970bytes, normalized ProductVersion0.1.71, SHA256`45F5B50979C7FA13470B958EBD6B37D97A4B80BC09355A145C3E33941FFF8CE7`. All118selectedsource/data/metadata hashes before/after agree; packaged v1/v2 schemas and SFC example hashes equal source. Manifest: `build_logs/sfc_0_1_71_artifacts.json`. BUILD_VERIFIED/ARTIFACT_VERIFIED only; independent artifact review pending. No packaged startup or installer execution, clean-host or target evidence.

## 0.1.54 CODESYS monitor reconnect — 2026-10-18

- Repairs the CODESYS path missed by 0.1.53: an idle persistent shared monitor QThread no longer blocks central Connect or Direct eligibility. Extension/legacy requested flags retain endpoint ownership until the corresponding disconnected callback after client closure. Endpoint/finished callbacks refresh toolbar state. No automatic enable, write or replay was added; unresolved sequence gates remain intact.
- Final focused suite **102 passed in 12.45 s** (`../../build_logs/codesys_reconnect_focused_final_20261018.log`); independent Luna/xhigh audit **PASS_WITH_NOTES**, no scoped blocker. Full regression **1506 passed, 77 failed, 1 skipped, 1 collection error in 106.97 s** (`../../build_logs/codesys_reconnect_full_20261018.log`); exact failure identities match 0.1.53. No clean full-suite pass claimed. Root cause, test setup correction and accidental Direct connection attempt disclosure: `docs/CODESYS_RECONNECT_RECOVERY_20261018.md`.
- Standalone build passed: `build_logs/build_windows_20261018_203512.log`, Python 3.11.9 x64 / Nuitka 4.1.1 / MSVC 14.40.33807 HostX64/x64. Inno Setup 6.7.3 passed: `build_logs/build_installer_codesys_reconnect_0_1_54_20261018.log`. Existing optional-project/import and deprecated Inno `x64` warnings remain non-fatal. Prior deployment archived at `build_archives/deployment.previous_20261018_203512_36652_97ac0e68`.
- Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: **18,599,936 bytes**, AMD64 GUI PE `0x8664` / subsystem 2, SHA-256 `495541A31CCFBF52259E7F7D76BD3601C94732FE4C623C9A39337F288E3348EB`. Installer `deployment/SCARAStudio-Setup-0.1.54.exe`: **31,091,593 bytes**, ProductVersion **0.1.54**, SHA-256 `86FF46F7728CB0B0B8E41C0F272C3063B1D05730C9F39A4939DF417D30CF669D`.
- All 71 selected source/data/metadata hashes matched before/after packaging (`build_logs/codesys_reconnect_054_sources_before.json`, `codesys_reconnect_054_sources_after.json`); bundled calibration matches source. Artifact manifest: `build_logs/codesys_reconnect_054_artifacts.json`. Packaged startup stayed alive for 12 s with isolated user paths, separate working directory and Qt offscreen; stdout/stderr empty (`tmp/codesys_reconnect_054_smoke_f2f8878f4f154ddfa6925b9ae10b0fa3/result.json`). **OFFLINE_TESTED / BUILD_VERIFIED / ARTIFACT_VERIFIED**. Installer not executed; physical PLC reconnect and clean-host installation unverified. No target operation during packaging/smoke; the initial test setup connection attempt is disclosed separately.

## 0.1.53 Disconnect / reconnect recovery — 2026-10-18

- Connect is independent of the unresolved sequence document lock; execution and arm remain locked. Direct worker ownership lasts until matching finished cleanup. Explicitly queued GUI-thread relays reject retired-worker events by object identity and generation. Constructor/start exceptions restore connection availability when no worker runs; possibly running workers keep ownership until normal disconnect cleanup.
- Final focused reconnect/shell/integration/packaging/runtime selection: **41 passed in 4.72 s** (`../../build_logs/reconnect_focused_final_20261018.log`). Independent Luna/xhigh audit **PASS_WITH_NOTES**; four lifecycle tests include three real-QThread reconnect cycles with GUI-thread callbacks. Full-suite limitations: 1502 passed, 77 failed, 1 skipped, 1 collection error; **no full-suite pass claimed**. Details and low-priority existing finished-worker retention note: `docs/RECONNECT_RECOVERY_20261018.md`.
- Standalone build passed: `build_logs/build_windows_20261018_201752.log`, Python 3.11.9 x64 / Nuitka 4.1.1 / MSVC 14.40.33807 HostX64/x64. Inno Setup 6.7.3 passed: `build_logs/build_installer_reconnect_0_1_53_20261018.log`. Existing optional-project/import and deprecated Inno `x64` warnings remain non-fatal. Previous deployment preserved at `build_archives/deployment.previous_20261018_201752_38824_8f0d5043`.
- Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: **18,601,472 bytes**, AMD64 GUI PE `0x8664` / subsystem 2, SHA-256 `AF868526F365F704BFB0CE86486774E75EB947FBB8DD17E1866DC570733F1C23`. Installer `deployment/SCARAStudio-Setup-0.1.53.exe`: **31,091,636 bytes**, ProductVersion **0.1.53**, SHA-256 `E5A94CAFD9C12191C1B8760F54297713A0C8DB6BBCCF55B7F867D364E146AF11`.
- All 71 selected source/data/metadata hashes matched before/after packaging (`build_logs/reconnect_053_sources_before.json`, `reconnect_053_sources_after.json`). Artifacts: `build_logs/reconnect_053_artifacts.json`. Packaged startup stayed alive for 12 s with isolated user paths, unrelated working directory and Qt offscreen; empty stdout/stderr (`tmp/reconnect_053_smoke_d517954947a94995a8e1b3beee5d0c69/result.json`). **OFFLINE_TESTED / BUILD_VERIFIED / ARTIFACT_VERIFIED**. Installer not executed; physical reconnect, clean-host installation and robot behavior remain unverified. No firmware change, flash, controller connection or machine command.

## 0.1.52 Trends current and layout repair — 2026-10-17

- Replaces the shared parent-widget chart painter with five layout-owned metric cards and isolated canvas children. Adds calibrated/fresh INA1–INA3 current in amperes above drive RPM, Studio Command RPM reference, encoder counts and position error. Wide views use two columns below current; narrow views scroll in one column. Headings, readouts, controls and the collapsed Details note have distinct layout space. Axis selection and Pause display are available.
- No new Modbus polling or machine commands. Command references require matching supported/fresh schema, accepted sequence and command code; active speed also requires fresh motion state. A UI-only timer expires live readouts after 500 ms without frames. Details explains the unavailable drive Home-seek RPM and the Studio-request origin of command references.
- Focused tests: **35 passed in 2.39 s** (application-root `build_logs/axis_trends_focused_0_1_52_20261017.log`). Integration: **46 passed in 19.04 s** (`build_logs/axis_trends_integration_0_1_52_verified_20261017.log`). Independent Luna/xhigh source/offline visual audit: **PASS_WITH_NOTES**, no blocking findings. English/Thai 700/1100 logical-pixel views at actual 10/14 pt and 1280x800, 1366x768, 1705x1066 app shells were inspected; manifest `tmp/axis_trends_ui_review/evidence.json`. Native Windows 125/150% DPI was not tested. Broader full-suite collection limitations remain in `docs/AXIS_TRENDS_UI_FIX_20261017.md`.
- Standalone build succeeded: `build_logs/build_windows_20261017_155120.log`; Python 3.11.9 x64, Nuitka 4.1.1, MSVC 14.40.33807 HostX64/x64. Inno Setup 6.7.3 succeeded: `build_logs/build_installer_axis_trends_0_1_52_20261017.log`. The existing optional-project/import and deprecated Inno `x64` warnings were non-fatal. All **99** tracked source/data/metadata hashes stayed unchanged during packaging; before/after manifests are `build_logs/axis_trends_052_sources_before.json` and `build_logs/axis_trends_052_sources_after.json`. Previous 0.1.51 deployment preserved at `build_archives/deployment.previous_20261017_155120_20880_a89d8243`.
- Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: **18,568,704 bytes**, AMD64 GUI PE `0x8664`/subsystem 2, SHA-256 `448B37FC33D1F19E0CB9A396C68B6A3941F1AF359977E313688EED3FB7CC2AAB`. Installer `deployment/SCARAStudio-Setup-0.1.52.exe`: **31,085,473 bytes**, ProductVersion `0.1.52`, SHA-256 `B97699CA3DEE2431A0D677B08719496817DF01761988121D53917B764AD9E895`. Bundled calibration matches source. Artifact manifest: `build_logs/axis_trends_052_artifacts.json`.
- Packaged standalone stayed alive for 12 s with isolated user paths and Qt offscreen from a separate working directory; stdout/stderr were empty. Evidence: `tmp/axis_trends_052_packaged_smoke_c4ae085366384c3fafcca4d3d403bfbb/result.json`. **OFFLINE_TESTED / BUILD_VERIFIED / ARTIFACT_VERIFIED**. Installer was not executed; no firmware change/build/flash, controller connection, output write or robot motion. Clean-host installation, native DPI and hardware behavior remain unverified.

## 0.1.51 Direct PSoC axis trends — 2026-10-17

- Adds a Direct PSoC Trends tab with rolling J1–J3 plots for drive RPM, encoder counts, Studio-target position error, and command RPM. It uses the existing telemetry snapshots without adding polling. Missing/stale feedback is shown as a gap. Command RPM and position error are references from accepted Studio commands; drive Home-seek RPM and commands issued outside Studio are not present in the current telemetry map.
- Version sources synchronized to 0.1.51 for this feature release. Standalone build: `build_logs/build_windows_20261017_152539.log`; Python 3.11.9 x64, Nuitka 4.1.1, MSVC 14.40.33807 HostX64/x64. Inno Setup 6.7.3 compile transcript: `build_logs/build_installer_0_1_51_20261017.log`; its deprecated `x64` architecture identifier warning is non-fatal.
- Existing 0.1.50 deployment was preserved at `build_archives/deployment.previous_20261017_152539_37464_2153ed86` (the archived 0.1.50 installer hash matches the prior entry below).
- Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: 18,507,264 bytes, AMD64 PE `0x8664`, SHA-256 `B6A0AF7DBD570CD0D8AA322F5C1D5989D1D30F55D326B83A642190A94248C93F`. Installer `deployment/SCARAStudio-Setup-0.1.51.exe`: 31,073,761 bytes, ProductVersion `0.1.51`, SHA-256 `A6C0DC25A4F22A897188868433CDEC8AE0337BCA9AD93CEF90FEEFADF1EBC97C`.
- The packaged standalone stayed alive for 12 seconds in an isolated Qt offscreen startup with separate APPDATA/LOCALAPPDATA and working directory; stdout/stderr were empty. Smoke evidence: `tmp/axis_trends_smoke_0_1_51_dca6d89366cc4b73bbb4152ed4530b86/result.json`. Tests were not run. Installer was not executed; no firmware build/flash, controller connection, or robot command occurred. Evidence level: **BUILD_VERIFIED / ARTIFACT_VERIFIED**; clean-host installation and hardware behavior remain unverified.

## 0.1.50 Direct Move XY coordinated RPM — 2026-10-17

- Direct Move XY now reuses the legacy distance-proportional per-axis RPM policy. Sync and async command publication fill existing HR109..111; targets, compensation provenance, mask, enable/freshness guards and correlated DONE remain intact. Physical arrival remains approximate because drives own ramps and receive RTU commands sequentially.
- Verification after the version update: 70 focused motion/service/runner/panel tests passed; 12 packaging/runtime tests passed. Independent implementation audit PASS_WITH_NOTES. Broader regression limitations remain documented in `docs/MOVE_XY_COORDINATED_VERIFICATION_20261017.md`; no full-suite pass is claimed.
- Standalone build succeeded: `build_logs/build_windows_20261017_003146.log`, Python 3.11.9 x64, Nuitka 4.1.1, MSVC 14.40.33807 HostX64/x64. Previous deployment preserved at `build_archives/deployment.previous_20261017_003146_35508_bc210e54`. Inno Setup compile succeeded: `build_logs/installer_move_xy_0_1_50_20261017.log`; its deprecated `x64` identifier warning is non-fatal.
- Standalone: `deployment/SCARAStudio.dist/SCARAStudio.exe`, 18,382,336 bytes, AMD64 PE `0x8664`, SHA-256 `16160F13962035BDBF5336840044DDD8EBACF58F007494EC6085E1244E0FD23D`. Installer: `deployment/SCARAStudio-Setup-0.1.50.exe`, 31,046,786 bytes, SHA-256 `E13AE8C39C79AD3CD867E82C11DC6C99EAE9C1CCCC93F2C71931B19483F07D52`.
- BUILD_VERIFIED / ARTIFACT_VERIFIED: build log checked for nested errors; installer exists and hashes recorded. Packaged executable stayed alive for 12 s in an isolated offscreen launch from an unrelated working directory, with empty output logs. Evidence: `tmp/move_xy_0_1_50_smoke_837de24da84a4e44b3cc2c8932aa5710/result.json`. Installer was not executed. No firmware build/flash, connection, enable, output write or robot motion was performed; clean-host install and physical arrival timing remain unverified.

## 0.1.49 Direct telemetry receive trace — 2026-10-16

- Adds one-time Studio Messages diagnostics at both ends of telemetry delivery: validated FC04/FC03 register and byte counts plus map version/snapshot construction in the service, and a separate confirmation when that snapshot reaches the UI. FC04 shape errors now report requested register count, received PDU length, function and byte count. No Modbus behavior, command dispatch, or Enable/safety gates changed.
- User's COM3 capture for this issue shows 77 `SEND_OK` responses (38 FC04, 39 FC03) on one connected client, with `stream_err=0`, `stale=0`, and `safe_disc=0`. The firmware's `SEND_OK` is a remote TCP ACK and does not prove Studio accepted the Modbus PDU; the new two-stage Studio trace separates those cases.
- Standalone build log: `build_logs/build_windows_20261016_174822.log`; Python 3.11.9 x64, Nuitka 4.1.1, MSVC 14.40.33807 HostX64/x64. Inno Setup 6.7.3 compile succeeded. Standalone: `deployment/SCARAStudio.dist/SCARAStudio.exe`, 18,355,200 bytes, SHA-256 `3A2E032548577BE257AE488B1147414CB0CD351BD904645B70575D7FD80CF3A9`; installer: `deployment/SCARAStudio-Setup-0.1.49.exe`, 31,040,110 bytes, SHA-256 `43FCB684F71DF96D01F46CCA2C0E753D95393FB310173673EC22CF57C19AB780`. Existing 0.1.48 deployment preserved at `build_archives/deployment.previous_20261016_174821_37156_3c015e66`.
- BUILD_VERIFIED / ARTIFACT_VERIFIED. Tests and packaged startup smoke were not run. Installer not run; no firmware build, flash, or live controller operation. Next evidence needed is the Studio Messages output after connecting with 0.1.49: the service-level line should show whether responses validate, and the UI-level line should show whether a decoded snapshot reaches the view.

## 0.1.48 Home Config from guarded FC04 — 2026-10-16

- Firmware map v7 appends the four verified Home Config masks at IR121..IR124 (125-word FC04 image). Studio consumes them from the correlated CMD8 DONE snapshot and no longer performs an extra armed FC03 read. The UI map-version gate was updated to v7. Existing watchdog and command guards are unchanged; TLM1 schema 1 remains limited through IR120 for its 512-byte W5500 buffer.
- Release firmware `make build CONFIG=Release` completed all three core builds and signing/relocation/merge. Combined candidate: `../build/app_combined.hex`, 1,065,525 bytes, SHA-256 `A3775B13EC8DBBCE6F529072EA50E6754BF2B3E3121B8430D260744081FDD5B7`.
- SCARA Studio standalone build log: `build_logs/build_windows_20261016_172324.log`; Nuitka 4.1.1, Python 3.11.9 x64, MSVC 14.40.33807 HostX64/x64. Installer compile succeeded with Inno Setup 6.7.3. Standalone: 18,350,080 bytes, AMD64 PE, SHA-256 `52CA781AE8B3859EDF2EEB591209F1EE33D943B74F8869A937C1C9F1211AC124`; installer: 31,039,813 bytes, SHA-256 `5397B89B7B3A852A1354EE65C400311DFD433F391202141EDBAC06776D6C1CD0`.
- BUILD_VERIFIED / ARTIFACT_VERIFIED only. A later comment-only rebuild attempt was blocked because Nuitka's Dependency Walker cache was unavailable; the successful 0.1.48 package from the recorded build was restored from its preserved archive. Automated tests and packaged startup smoke were not run. No installer execution, flash, or target operation. Home behavior on the controller remains unverified. Detailed evidence: `../docs/scara_visual_programming/implementation/evidence/home_config_fc04_mapv7_20261016.md`.

## 0.1.40 Direct Move Sequence busy ownership — 2026-10-13

- Fix panel aborting its own sequence MoveJ on busy. Runner checks pending current move identity/session/mask, latches pre-ACK identity and requires matching ACK/DONE. Full1336 passed,1 skipped; independent Luna/xhigh audit PASS_WITH_NOTES, no blocking findings.
- Standalone `build_logs/build_windows_20261013_221654.log` and installer `build_logs/installer_sequence_busy_0_1_40_20261013.log` passed. Isolated packaged startup alive12s, empty output; AMD64 GUI, calibration present, seven source hashes unchanged.
- Installer30,845,570bytes SHA256 `940155D5EEB5215C6C39C18180351F86194EF7371567570EB1811CE48A4D57B3`; standalone17,414,656bytes SHA256 `329A6C173FD05ABA517D6EAAEEE7FFA8AFAE374C65C5592875B13C45CEC3BF43`. No firmware/live/installation operation. Evidence application-relative `docs/scara_visual_programming/implementation/evidence/direct_sequence_busy_0_1_40_20261013.md`.

## 0.1.39 Home + Offset ALL / signed feedback — 2026-10-13

- One ALL button issues one CMD10 mask7 after automatic current-session config reads/cache reuse and one confirmation. Negative encoder WORDs decode with existing freshness gates; timeout STOP cannot requeue itself while pending. Full1322 passed,1 skipped; independent audit PASS_WITH_NOTES.
- Standalone `build_logs/build_windows_20261013_183538.log` and installer `build_logs/installer_home_all_0_1_39_20261013.log` passed. Isolated packaged startup alive12s, empty output, AMD64 GUI PE, calibration present, six source hashes unchanged.
- Installer30,845,797bytes SHA256 `F57FF69C27741312A2E3354C1E6719AF93C6020BBD1E2583B2D4CE9FA451B38D`; standalone17,412,096bytes SHA256 `2754E219BD72369841674634F4B0A4223171D6A2B726C9B69B11F3707ED56F60`. No target/installation/firmware operation; no synchronized-start guarantee. Evidence application-relative `docs/scara_visual_programming/implementation/evidence/direct_home_all_0_1_39_20261013.md`.

## 0.1.38 FC03 budget / Enable controls — 2026-10-13

- FC04 keepalive config-read reservation measuredFC04+10ms; measuredRTT admission prevents undersized reads. Budget refusal cancels pendingHomeconfig while monitoring stays enabled. Enable/Disable wording and deadline identity/byte-progress diagnostics.1293 passed,1 skipped; audit PASS_WITH_NOTES.
- Standalone `build_logs/build_windows_20261013_180227.log` and installer `build_logs/installer_direct_fc03_0_1_38_20261013.log` passed; isolated packaged startup alive12s, output empty, AMD64 GUI, eight source hashes unchanged.
- Installer30,818,508bytes SHA256 `FD0FFC652E164ADA9EBBF2603704ACBEA8EADB65A1EC2713BBDB9713A13041B6`; standalone17,272,832bytes SHA256 `491D6215F1A885486873912C84D571FDB2D8DBB2FB8959E8F6103BCEA929D5A4`. No installation/target operation. Evidence application-relative `docs/scara_visual_programming/implementation/evidence/direct_fc03_budget_0_1_38_20261013.md`.

## 0.1.37 Direct Home config freshness wait — 2026-10-13

- Correlated CMD8 config no longer rejected solely on stale source encoder/status age. UI waits up to1s for fresh feedback after config DONE/idle; motion freshness gates preserved. Final1286 passed,1 skipped; independent audit PASS_WITH_NOTES.
- Standalone `build_logs/build_windows_20261013_173655.log` and installer `build_logs/installer_home_config_wait_0_1_37_20261013.log` passed. Isolated hidden/offscreen startup alive12s, empty stdout/stderr; six source hashes unchanged; AMD64 GUI PE.
- Installer30,813,504bytes SHA256 `C5934D773278D49DF86E2C1B16433F7FF127464C7DF35CB1EC42C22D20BD373C`; standalone17,248,256bytes SHA256 `083C57B499EB505DB967C177B997814238995E948C90858D841D4079788C41C0`. No installer execution or target operation. Evidence: `docs/scara_visual_programming/implementation/evidence/direct_home_config_wait_0_1_37_20261013.md` relative to application root.

## 0.1.36 Direct Home and legacy compensation — 2026-10-13

- Fixes Home Config DONE/idle callback order and duplicate confirmation; adds Home stage logging, saved per-axis offsets and correlated Home reference for legacy J1/J2 Jog compensation.
- Regression1280 passed,1 skipped; independent source/offline audit PASS_WITH_NOTES. Standalone build `build_logs/build_windows_20261013_170737.log` and installer `build_logs/installer_direct_home_0_1_36_20261013.log` passed. First build failed writing user DLL cache; retry used workspace cache without source changes. Eight source hashes unchanged.
- Installer `deployment/SCARAStudio-Setup-0.1.36.exe`:30,811,252bytes, SHA256 `5C7651A89D2D3B4DCD756B4BC0ED18662B7DCDD92646AA4C05076DF7EE81AA07`. Standalone17,241,088bytes, SHA256 `F26D90B2D77513A9B48785DF323D3A5AD6407A5D177F08335B7E5E549B38FB31`, PE AMD64/GUI. Bundled calibration hash matches source.
- Isolated hidden/offscreen packaged startup stayed alive12s; stdout/stderr empty. No installation, flash or target commands. Evidence: `docs/scara_visual_programming/implementation/evidence/direct_home_compensation_0_1_36_20261013.md` relative to application root.

## 0.1.35 Program workflow and active block — 2026-10-13

- Program-local Connect/Disconnect, Direct Arm/Disarm/ResetFault and existing gated STOP; explicit per-run consent instead of hidden editor checkbox; default minimal Direct Delay draft, no loaded simulation or Simulation navigation. Readable blue-gray active Direct block, mutation controls hidden during execution, guarded Teach/profile edits. Seven common palette labels with mode-specific units; CODESYS finite loops use existing bounded image compiler. No firmware/protocol changes.
- Final regression **1252 passed,1 skipped in36.92s**, `build_logs/program_workflow_full_0_1_35_delivery_20261013.log`; independent audit **PASS_WITH_NOTES**. Standalone `build_logs/build_windows_20261013_130711.log` and installer `build_logs/installer_program_workflow_0_1_35_20261013.log` exit0. Previous deployment archived before the singlebuild.
- Installer `deployment/SCARAStudio-Setup-0.1.35.exe`,30,779,146bytes,SHA256 `F51CE5842269B0ED9521565D9EA05F82479E3CB151694AB2F208DDF0AAD914AE`. Executable17,114,112bytes,PE AMD64/GUI; isolated offscreen launch alive12s. No installer execution or hardware commissioning. Full evidence: `docs/scara_visual_programming/implementation/evidence/program_workflow_0_1_35_delivery_20261013.md` relative to applicationroot.

## 0.1.33 Direct PSoC sequence opt-in — 2026-10-13

- Enables prototype Direct PSoC sequences through an explicit, undoable editor opt-in for physical DO/AO. Direct I/O-only documents no longer require a CODESYS machine binding. Manual connect/Arm, freshness and safety gates, explicit Run confirmation, correlated responses, unsupported-block rejection, and damaged DO restrictions remain in effect.
- Prescribed Studio regression: **1148 passed, 1 skipped in 175.50 s** (`build_logs/full_tests_direct_sequence_optin_0_1_33_20261013.log`). Final focused run after keyboard tab-order adjustment: **6 passed, 1143 deselected in 1.53 s** (`build_logs/focused_tests_direct_sequence_0_1_33_20261013.log`). The skip is the OS-policy-blocked synthetic Modbus loopback (`WinError 10013`).
- Standalone build passed with Python 3.11.9 x64, Nuitka 4.1.1, and MSVC 14.40.33807 HostX64/x64. `deployment/SCARAStudio.dist/SCARAStudio.exe`: **16,769,536 bytes**, AMD64 PE `0x8664`, SHA-256 `9604ED68FBFAF85DA91008591BA897DB1CCF3FC6C6D7404EFA53F39139A628FB`. Inno Setup 6.7.3 successfully compiled `deployment/SCARAStudio-Setup-0.1.33.exe`: **30,711,982 bytes**, SHA-256 `9310C906E13E212C1A091E10675C3EC6AABBAB7F2BF32D1B160E3A3CB3A394DA`.
- The hidden/offscreen standalone remained alive for 12 seconds from an unrelated working directory with isolated APPDATA/LOCALAPPDATA, with empty stdout/stderr; only that smoke-test PID was stopped. Logs: `build_logs/build_windows_20261013_011102.log`, `build_logs/focused_tests_direct_sequence_0_1_33_20261013.log`, and `build_logs/smoke_0_1_33_20261013.log`. Full hash/smoke/archive details: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_33_direct_sequence_package_20261013.txt`.
- The previous nonempty deployment was preserved at `build_archives/deployment.previous_20261013_011102_48036_27c6cac3`. Non-fatal build notices: pyside6-deploy could not resolve an optional project file and noted a generic `import PySide6`; Inno emitted the existing deprecated `x64` architecture identifier warning. The installer compile's complete console transcript was not separately saved; successful compiler result and artifact verification were observed directly.
- Evidence: **OFFLINE_TESTED / BUILD_VERIFIED / ARTIFACT_VERIFIED**. Installer not run/installed. No live PSoC/PLC connection or command was made; target sequence, output actuation, physical STOP timing, and watchdog behavior remain unverified.

## 0.1.31 Home orchestration / Disarm diagnostics — 2026-10-12

- Home + Offset automatically reads and correlates selected-axis config before confirmation; Jog reflects command-confirmed Enable. Expiry/fault diagnostics preserve pending request context. Matching firmware candidate retains strictly read-only monitoring after clean Disarm and supports explicit rearm after SAFE;250ms unchanged.
- Prescribed regression1034passed,1skipped in33.26s. Native8suitesPASS; firmware Release3coresPASS. Nuitka/MSVC AMD64 GUI and Inno6.7.3 builds passed; isolated hidden/offscreen packaged startup alive12seconds, stdout/stderr empty. Previous0.1.30 deployment preserved at build_archives/deployment.previous_20261012_224725_37084_71fb4ea7.
- Installer30545586bytes SHA256 `1A7A4B6A3D3321F2BC20B0DFA0E211E7BF79E9AD29B8D352013500E9CEC28BB4`; standalone15915520bytes SHA256 `D0CC8F2B7936AE0689AFB33BB09EBD0C5EBE628304293C1740D0B17BACF04C01`. Logs: build_windows_20261012_224725.log, build_installer_0_1_31_20261012.log, packaging_tests_0_1_31_ship_20261012.log.
- Detailed firmware artifact/hash/flash command and limits: docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_31_home_disarm_20261012.md (application-relative). No target operations/installation; intermittent fault/expiry and serial silence not claimed resolved.

## 0.1.30 event-driven Direct PSoC / FC04 keepalive — 2026-10-12

- Nonblocking TID transport and worker-thread Qt socket readiness/deadline service. New firmware connection-bound FC04 keepalive; old firmware HR48 fallback. Watchdog250ms unchanged; one outstanding ADU, STOP priority, no uncertain-write replay, truthful stale data and damaged DO guards preserved.
- Final prescribed suite1020passed,1skipped in55.11s; native8suitesPASS; independent Luna/xhigh Auditor PASS_WITH_NOTES. Actual firmware Release and Nuitka/MSVC AMD64 GUI builds passed. Inno6.7.3 installer30525318bytes SHA256777BF59D260C15DBEB7795208B2C58A44DFA25EC79C3AB2039D64F11F2359B4E. Standalone15824384bytes SHA256E0FE637A434F0DE5709EDA0C8C7F65C2A6ACBEE729E245C13BD63FA1615812A6; isolated hidden/offscreen startup alive12seconds.
- Previous0.1.29 preserved at build_archives/deployment.previous_20261012_170555_8940_d8d28200. Detailed source hashes, artifacts, logs, flash command and limitations: docs/scara_visual_programming/implementation/evidence/scara_direct_event_keepalive_0_1_30_20261012.md (application-relative). Build logs: build_windows_20261012_170555.log, build_installer_0_1_30_20261012.log, packaging_tests_0_1_30_ship_20261012.log.
- No installation, target connection/read/write, flash, PLC download or motion performed. Build-host evidence only; target cadence/latency and physical Home remain unverified.

## 0.1.29 armed INA refresh and Home gate — 2026-10-12

- Armed polling now reads all 121 FC04 words once per round; INA/I/O and frame timestamps update from that actual response. AO remains cached; its fresh FC03 prerequisite applies to Arm, not armed Home. Motion freshness, faults, watchdog and damaged DO gates retained.
- Final regression: 991 passed, 1 skipped in 35.05 s; independent Auditor PASS_WITH_NOTES. Log: build_logs/packaging_tests_0_1_29_ship_20261012.log.
- Standalone AMD64 GUI build passed; 15,363,584 bytes, SHA256 `3C14C7166A75785FE5BB3DD9D284C9CF8BE942CD03856B1F48EF5603753ECD5B`. Installer 30,430,894 bytes, SHA256 `EE14EFCF6F1A5A636765B292BE7DEAF0C55722F85523B7DD254506370C1C9CBE`.
- Logs: build_windows_20261012_153557.log, build_installer_0_1_29_20261012.log, smoke_0_1_29_20261012.log. Isolated offline startup alive 12 seconds. Previous deployment archived deployment.previous_20261012_153557_39992_ea82bd5b. No target operations or installation; hardware verification pending. Remote WinError 10054 remains a separate unresolved report.

## 0.1.28 Direct Home + Offset and drive state — 2026-10-12

- Adds selected-axis CMD8 Home Config read/verified FC03 HR112..115 followed by confirmed CMD10 Home + Offset to absolute signed encoder counts. Stored homing speed unchanged; offset RPM separate. Drive table distinguishes raw F1 feedback from command-confirmed Enabled/Disabled/Unknown. Damaged DO command restrictions retained.
- Final run_tests.ps1: **990passed,1skipped in31.64s**; independent Auditor PASS_WITH_NOTES. Tests include deadline/identity/STOP/fault/deferred FC03 and UI localization/geometry. Screenshots inspected1280×800 and1920×1080 offscreen.
- Python3.11.9x64 / Nuitka4.1.1 / MSVC14.40.33807 / Inno6.7.3 builds passed. Standalone15,363,584bytes, AMD64 GUI, SHA256 `AF2BCD3280715B704597F0F926BA1B5840CBDA54DE368E96754467D5B9F37A7D`; installer30,430,938bytes, SHA256 `D61D2AD036B7D3DFBE9808191CC94D8B99E239ADB9C9DF1691F823CB60E50354`.
- Logs: build_logs/packaging_tests_0_1_28_ship_20261012.log, build_windows_20261012_150922.log, build_installer_0_1_28_20261012.log, smoke_0_1_28_20261012.log. Hidden isolated offline startup alive12seconds; build-host only. Prior deployment archived deployment.previous_20261012_150922_34776_f6caa23c. Inno existing deprecated x64 warning non-fatal. No installation or target operations; hardware Home + Offset unverified.

## 0.1.27 damaged DO command disable — 2026-10-12

- DO1–DO8, DO11 and DO14 are user-reported damaged. Direct PSoC shows localized damaged status and disables both ON/OFF; service rejects these channels before heartbeat or output writes. DI/DO telemetry remains readable. The other six channels keep existing gates. No physical OFF command was sent.
- Prescribed regression: **959 passed, 1 skipped in 34.05 s** (OS-restricted synthetic loopback). Independent Luna/xhigh Auditor: **PASS_WITH_NOTES**, with reconnect assertion noted as additional coverage; reconnect gating was reviewed in source. Offline screenshots at 1280×800 and 1920×1080 were inspected.
- Python 3.11.9 x64 / Nuitka 4.1.1 / MSVC 14.40.33807 / Inno Setup 6.7.3 builds passed. AMD64 GUI standalone: **15,232,000 bytes**, SHA256 `E141AD39C87DCA906C056457F388E22B129FDC865E24F1B013098B32A365668F`. Installer: **30,401,271 bytes**, SHA256 `122519165FB887B7B5A07623FE3450FE07C99EED532C42BCF1738C47AA71785E`.
- Packaged EXE stayed alive for 12 seconds with isolated app data and offline defaults. Prior deployment preserved in `build_archives/deployment.previous_20261012_141331_40760_4e51895d`. Logs: `build_logs/packaging_tests_0_1_27_20261012.log`, `build_windows_20261012_141331.log`, `build_installer_0_1_27_20261012.log`, `smoke_0_1_27_20261012.log`. Inno's existing deprecated `x64` identifier warning is non-fatal. No installation or target operation performed.

## 0.1.26 Direct PSoC workspace redesign and DO damage annotation — 2026-10-12

- Synchronized release version `0.1.26` across `pyproject.toml`, runtime `__version__`, checked-in `PKG-INFO`, Inno Setup, and the expected installer path. The prior 0.1.25 deployment was preserved at `build_archives/deployment.previous_20261012_131015_32308_8b47a4b8`.
- Prescribed `run_tests.ps1`: **926 passed, 1 skipped in 44.12 s**. The one skip is the synthetic loopback test whose code skips when the OS denies local listener/client access. Transcript: `build_logs/packaging_tests_0_1_26_20261012.log`.
- Built with Python 3.11.9 x64, Nuitka 4.1.1, MSVC 14.40.33807 HostX64/x64, and Inno Setup 6.7.3. Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: **15,225,856 bytes**, AMD64 PE `0x8664`, SHA-256 `92844465273ABD58F3F42D94A8ECE5C941AD51F3F78AFE54E7795A65DD4AF18F`. Installer `deployment/SCARAStudio-Setup-0.1.26.exe`: **30,399,889 bytes**, SHA-256 `91C74D11881A999953B217EEEC9D0DF2E502C79C91BEDD43397F98CA352F83C1`. Nuitka build transcript: `build_logs/build_windows_20261012_131016.log`.
- The packaged standalone remained alive for 12 seconds in a hidden startup smoke from an unrelated working directory with isolated APPDATA/LOCALAPPDATA. This confirms build-host startup only. Inno reported a non-fatal deprecated `x64` architecture identifier warning; its setup script retains 64-bit install mode. Installer compilation completed successfully in 23.750 s; the concise console record and full artifact/test evidence are in `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_26_ui_redesign_package_evidence_20261012.txt`.
- No user installation, clean-host validation, PLC/PSoC connection, Modbus request/write, drive enable/Jog, firmware flash, or PLC download was performed. The 0.1.26 UI labels DO1–DO8 as user-reported damaged; that annotation is not hardware telemetry or an electrical finding. Target verification remains pending.

## 0.1.24 non-blocking cross-layer timing diagnostics — 2026-10-11

- Application logs use one listener thread and a bounded 256-record queue; enqueue never blocks the Modbus caller. Rotating file size and retention remain 2 MiB and 3 backups. Full-queue drops increment a readable handler counter.
- The x64 standalone stayed alive for the 8-second isolated/offscreen smoke. PE machine `0x8664`, PE32+ (`0x020B`), Windows GUI subsystem `2`.
- Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: 15,157,248 bytes, SHA256 `AE0310862B7DFF391ECD1FC143E73B847722F620E3B3581BAAC3B7A9BC58A1B0`.
- Installer `deployment/SCARAStudio-Setup-0.1.24.exe`: 30,385,449 bytes, Inno Setup 6.7.3, SHA256 `326DC2CE1490E2DEA676B9ED232339BB60479DBEDAAFA39F3106B7D6E37C386B`.
- Build logs: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_24_windows_build_20261011.log` and `scara_studio_0_1_24_installer_build_20261011.log`; smoke/hash evidence: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_24_diagnostics_package_evidence_20261011.txt`.
- This is build-host startup evidence only; it does not verify user installation, target timing, heartbeat renewal, Arm/Jog, or physical I/O.

## 0.1.22 stage-aware Arm/re-arm and no console window — 2026-10-11

- Renewal prediction uses actual elapsed plus pending read/next guarded response; strict250ms deadline and freshness unchanged. Re-arm with learned88msbudget covered. Nuitka explicitly uses `--windows-console-mode=disable`; finalpayloadAMD640x8664 / PE subsystem2WINDOWS_GUI. No runtimeCMDfromthisEXE; app/fileloggingunchanged.
- Final prescribed regression **908 passed,1 skipped33.96s** (WindowsloopbackWin10013). Service independentre-audit **PASS_WITH_NOTES**. Build/installer passed; exactGUIpayloadalive8s offscreen. Targetcadence/Arm/Jog/userinstallation/nativeUIunverified.
- FINAL installer `deployment/SCARAStudio-Setup-0.1.22.exe`:30373003bytes, ProductVersion0.1.22, SHA256 `12E37BBD77EBE43CEE284C1A336B3DAE45290F024F310A31EE967863B7433C54`. Standalone15100416bytes SHA256 `F89367EA532ABC5B8A5B5A5D000A2EF31CC6AF4CCFA4A28B68FFBC8958D48A6F`. Earlier0.1.22 consolebuild archived, notdelivered. Evidence: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_22_package_evidence_20261011.txt`.

## 0.1.21 action failure visibility and runtime identity — 2026-10-11

- Logs original action failures and ends uncertain/disconnected/closed-client sessions before fallback polling; recoverable validation retains monitoring. About in English/Thai and startup show runtime version. Service/protocol/watchdog250ms unchanged.
- Prescribed regression: **898 passed,1 skipped34.80s** (Windows loopback WinError10013). Integrated independent source audit: **PASS_WITH_NOTES**. Windows standalone/Inno builds passed; exact AMD64 payload stayed alive8seconds in isolated/offscreen startup, with existing Qt font warning.
- Installer `deployment/SCARAStudio-Setup-0.1.21.exe`:30371283bytes, ProductVersion0.1.21, SHA256 `4B79B5D00A17B581816A2FDC2AD657B6659405661AF38854D3ABD61CACD88ED1`. Standalone15094784bytes, SHA256 `1CF97316CD30C95EA4095FD54E2A362EACFFC72DADA406345966E3A81CFCC802`. Previous0.1.20 archived; source hashes unchanged during build. Details: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_21_package_evidence_20261011.txt`. No target operations or user installation verified; latency and Arm/Jog remain unverified.

## 0.1.20 armed safety-read scheduling — 2026-10-11

- Armed Direct PSoC polling reads IR80–120 (41 WORDs), keeping cached non-safety I/O receive times unchanged. Disarmed monitor remains full 121 WORDs plus FC03 AO. I/O not refreshed while armed is shown cached/stale; full monitor resumes after Disarm.
- HR48 keeps the strict 250 ms request-start watchdog and observed RTT budget. Short polls wait to the 100 ms heartbeat interval and recheck the real lease before writing. Disconnect presentation clears armed/busy state without dropping cached measurements.
- Final prescribed regression: **892 passed, 1 skipped in 34.53 s**, skip is Windows-denied loopback access WinError10013. Independent service/UI audit and restored-source re-audit: **PASS_WITH_NOTES**. Target operation is unverified; STOP cannot preempt a synchronous read or spacing wait.
- Windows standalone/installer build passed. Standalone: **15,087,104 bytes**, SHA256 `A9D9FA302755265BAD341295C463149B31097C47BF1046AAD71DDD52D2A8E7FC`, AMD64 PE `0x8664`. Installer `deployment/SCARAStudio-Setup-0.1.20.exe`: **30,369,555 bytes**, ProductVersion0.1.20, SHA256 `6FAC9D4B20E271E4B64CEC56D9B5258D3D125A170D478DCE32432092C6565F14`. Exact payload passed an 8-second isolated/offscreen startup smoke; target/installation acceptance remains unverified. Evidence: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_20_package_evidence_20261011.txt`. A concurrent external change to initial budget 100 ms was detected, preserved in the evidence, and corrected to audited 50 ms. The contaminated packaging attempt was stopped and its output archived before rebuilding.

SCARA Studio is packaged as a Windows x64 standalone directory with PySide6's
`pyside6-deploy` (Nuitka), with an optional Inno Setup 6 installer wrapper.
Packaging does not enable PLC command execution.

# 0.1.19 HR48 lease response-headroom gate — 2026-10-11

- Before each HR48 FC06, Studio compares the remaining lease with its current response budget (including the guard). If remaining time is not greater than that budget, it disarms without sending. The 250 ms late-response rejection remains in place; a delayed echo still fails closed. Regression coverage includes the post-FC04 path with 40 ms remaining against an 80 ms measured budget, the 1 ms versus 50 ms first-poll case, and a pre-deadline accepted write whose delayed echo arrives late.
- Version `0.1.19` is synchronized in pyproject.toml, runtime `__version__`, PKG-INFO, Inno Setup, and build_installer.ps1. The prescribed runner passed **887 tests, 1 skipped**; the focused heartbeat/watchdog subset passed **26 tests**. Standalone SHA-256: `17742ADB1B27A1640606C3B89DB58BF0959D8B12F99F09BAE1F142679964A8D9`. Installer `deployment/SCARAStudio-Setup-0.1.19.exe`: **30,365,930 bytes**, SHA-256 `FFBB0D4EC7B2BF6742BE6181BD6E6396E00BB20F8A0F2A0AC8F870B13F58B5E4`. Test, build, smoke, audit, and target-boundary records are in `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_19_package_evidence_20261011.txt` and `docs/scara_visual_programming/implementation/HANDOFF.md`. No target operation was performed.

# 0.1.18 HR48 watchdog timing fix — 2026-10-11

- Studio sends the initial HR48 immediately after Arm's final validation and schedules later heartbeats using the last FC04 duration plus the largest observed successful FC06 response time and a 10 ms guard. The fail-closed 250 ms lease remains unchanged. Full prescribed regression: **886 passed, 1 skipped in 30.86 s**; see `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_18_full_tests_final_20261011.log`.
- Firmware source atomically gates validated writes against the 250 ms lease/SAFE state and reserves opaque Unit-1..3 UART start without renewing activity. Seven native C suites passed; the source audit returned **PASS_WITH_NOTES**. The offline ModusToolbox Release build completed all three core projects and postbuild sign/relocation/merge, producing evaluation candidate `docs/scara_visual_programming/implementation/evidence/scara_hr48_watchdog_admission_candidate_20261011_app_combined.hex`. The audit notes a Secure-core FPU/VLLDM advisory and two unrelated unused-function warnings; see the firmware evidence record. No flash or target check was done. The UART start may wait up to 2 ms and can return while transmission continues.
- Standalone: `deployment/SCARAStudio.dist/SCARAStudio.exe`, **15,064,576 bytes**, AMD64 PE `0x8664`, SHA-256 `C785FEDDB9D25FE011735D08FF4EDF8ACD701EE56F725DB2721E8219D867B742`. Installer: `deployment/SCARAStudio-Setup-0.1.18.exe`, **30,365,723 bytes**, ProductVersion `0.1.18`, SHA-256 `BA69C782E544B88E187A57B99207D7874D6E3D386198DAE31A3114251DC78251`. Built using Python 3.11.9, Nuitka 4.1.1, MSVC 14.40.33807 HostX64/x64 and Inno Setup 6.7.3.
- The isolated/offscreen standalone stayed alive for 8 seconds; stderr contains Qt's existing missing-font-directory warning. This is build-host startup evidence, not installation or target evidence. Logs, smoke record, and prior deployment archives are listed in `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_18_package_evidence_20261011.txt`.
- First packaging attempt failed because Nuitka could not create a dependency cache directory under `%LocalAppData%`; the wrapper still reported success because `pyside6-deploy` emitted a nested error while returning exit 0. `build_windows.ps1` now fails on the nested error markers. Retry used a workspace-local Nuitka cache with the existing approved Dependency Walker executable copied in after SHA-256 verification; no new download and no ACL change.

# 0.1.17 Direct PSoC monitor/control usability — 2026-10-11

- Final source uses a last-known-value display cache with explicit `cached · stale` labels, full disarmed FC04 map polling (`IR0..IR120`) plus the four-word FC03 AO mirror, Arm/Disarm buttons, and a fresh-fault-only Reset PSoC Fault button. Robot command logic, protocol and watchdog were not changed.
- The live-control freshness rule follows the service: Arm needs a fresh FC03 mirror and valid fresh map/motion telemetry; after Arm, controls require fresh FC04 motion data through `IR120` but do not require FC03 to be polled continuously. STOP remains available under its existing connection/map gate. Offline regression: **880 passed, 1 skipped in 33.35 s**; transcript `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_17_full_tests_release_final_20261011.log`. The `-q` log omits the skip reason. Independent source audit: **PASS_WITH_NOTES**; see the implementation handoff for scope and remaining firmware risk.
- Windows x64 build: Python 3.11.9, Nuitka 4.1.1, MSVC HostX64/x64 14.40.33807, Inno Setup 6.7.3. Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: 15,062,528 bytes, AMD64 PE `0x8664`, SHA-256 `BED62541BA2A6192BE615050B6C23BDADED353F4139E29454569B8C0A173E66A`. Installer `deployment/SCARAStudio-Setup-0.1.17.exe`: 30,364,641 bytes, ProductVersion `0.1.17`, SHA-256 `12F0639F07F1872E35626A7714CA77AFA30C02B71A2394DE18919A87CE9E58BC`.
- Final package evidence: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_17_package_evidence_final_20261011.txt`. Build transcript: `build_logs/build_windows_20261011_144000.log`; console: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_17_windows_build_final_console_20261011.log`. The previous deployment is preserved at `build_archives/deployment.previous_20261011_144000_38624_0243f5e7`. The packaged app survived an 8-second isolated/offscreen build-host startup smoke; Qt emitted the existing missing font-directory warning. This does not verify installation on the user's machine or a clean host.
- No PSoC/CODESYS connection, Modbus operation, physical command, firmware flash or PLC download was performed. A firmware watchdog lease-admission finding remains open, so physical Arm/Jog/DO/AO remain unverified and should not be used until firmware is fixed and re-audited.

# 0.1.16 Direct PSoC coherent monitor and fault recovery UI — 2026-10-11

- Disarmed polling now reads the full FC04 map-v6 input image (IR0..IR120, 121 WORDs) and the four AO command mirror words through FC03 each poll. It makes no disarmed writes. Armed polling/watchdog behavior is unchanged. The response is approximately 251 bytes; no new live timing result is claimed.
- Replaced both physical-control checkboxes with Arm/Disarm buttons and bilingual confirmation. Previously sampled table values remain visible with explicit cached/stale markings; freshness gates still use the live sample timestamps. Added a disarmed, fresh-fault-only Reset PSoC Fault command; the dialog explains it does not clear MKS alarms and that a later MOVE_J can enable selected axes.
- Prescribed `run_tests.ps1 -q`: **878 passed, 1 skipped in 31.72 s**. Transcript `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_16_full_tests_20261011.log`. Independent source audit is pending. The skip is the host-OS-denied synthetic loopback case.
- Standalone: `deployment/SCARAStudio.dist/SCARAStudio.exe`, 15,060,480 bytes, AMD64 PE `0x8664`, SHA-256 `00FCEAE86E6E78F040F8C1778B053950C9B735BEDDC1C29E1D5C9DF5D0E9EBA0`. Installer: `deployment/SCARAStudio-Setup-0.1.16.exe`, 30,363,827 bytes, ProductVersion `0.1.16`, SHA-256 `55A2F6203586AE30DB3DFDC3E3D732B83A9DCE111BADC5B4FBAA2765F6F6EAFD`. Built with Python 3.11.9, Nuitka 4.1.1, MSVC HostX64/x64 14.40.33807 and Inno Setup 6.7.3.
- The standalone remained alive for an 8-second hidden/offscreen startup smoke, but no app-log file was found in the isolated profile; startup log text is not claimed. Qt emitted the existing absent bundled-font-directory warning. See `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_16_offline_startup_smoke_20261011.log` and the build evidence named in the handoff.
- No installation or target operation occurred. An existing firmware watchdog admission finding is still unresolved, so this package is not evidence for Arm/Jog/physical I/O. User installation/read-only monitor feedback remains pending.

# 0.1.15 phased Direct PSoC monitor polling — 2026-10-11

- The disarmed Direct PSoC monitor refreshes FC04 IR96..IR120 every poll and rotates FC04 IR0..23, IR32..55, IR64..95, and FC03 HR0..3. The public map-v6 snapshot remains 121 WORDs; unread values are unknown and freshness is based on per-register host receipt times. Armed polling remains on the existing watchdog-guarded full-image path.
- The first source audit found two HIGH Arm freshness issues. The final candidate invalidates the FC03 AO mirror after AO writes, requires a complete explicitly fresh four-word mirror in service and panel Arm gates, and rechecks the snapshot after sequence seeding. The final prescribed regression is **859 passed, 1 skipped in 30.00 s**; independent source audit is **PASS_WITH_NOTES**. Exact evidence and limitations are in `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_15_package_evidence_20261011.txt`.
- Standalone built with Python 3.11.9, Nuitka 4.1.1 and MSVC 14.40.33807 HostX64/x64: 15,044,608 bytes, AMD64 PE `0x8664`, SHA-256 `C139E7CDE90719283A638527D22D56C8C257AB9968F6E3EB47933AD54DA9328A`. Inno Setup 6.7.3 installer `deployment/SCARAStudio-Setup-0.1.15.exe`: 30,360,982 bytes, ProductVersion 0.1.15, SHA-256 `EBA174820AF066D13D9EBB566F43A72632D99646849E5450C184D8807EB10BA6`.
- Packaged standalone remained alive for 8 seconds in offline/offscreen startup with isolated user paths. The startup log confirms offline simulation and physical I/O disabled. This is build-host startup evidence, not installed-app, clean-host, target, or native-DPI verification. The existing Inno `x64` architecture warning is non-fatal.
- No PSoC/CODESYS target access, Modbus writes, Arm/Jog/DO/AO, firmware flash or PLC download was performed. The PSoC↔MKS RTU no-response fault remains unresolved; this candidate does not claim to fix firmware or prove live physical controls.

# 0.1.14 Direct PSoC RS-485 diagnostics — 2026-10-11

- Added a bilingual read-only Direct PSoC panel line for RTU counters and last result from the already-polled Unit-100 FC04 image IR114..IR119. It introduces no new connection, poll or write. Values are PSoC↔MKS RTU diagnostics, not Studio↔PSoC TCP telemetry. Supported-map uint16 values (including 65535) are shown raw; unsupported map/schema and stale state are handled explicitly.
- Focused direct-panel regression: **3 passed**, transcript `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_14_direct_rtu_focused_tests_20261011.log`. Prescribed `run_tests.ps1`: **848 passed, 1 skipped of 849 in 32.32 s**. The skipped case is the OS-denied synthetic Modbus loopback. Full transcript: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_14_direct_rtu_full_tests_20261011.log`.
- Built with Python 3.11.9, Nuitka 4.1.1, MSVC HostX64/x64 14.40.33807 and Inno Setup 6.7.3. Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: 14,945,280 bytes, AMD64 PE (`0x8664`), SHA-256 `45AE0112D304A01A2421E658B8A7598267AF58160BD474C7A8EE76EBC80BC278`. Installer `deployment/SCARAStudio-Setup-0.1.14.exe`: 30,340,399 bytes, SHA-256 `5DE4DFDBED8D9DF0BDEDF337FCBD3995A644CDD657C2B2D9D7C8AFAE4E672FC1`.
- Build transcript: `build_logs/build_windows_20261011_124958.log`; artifact and smoke record: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_14_direct_rtu_package_evidence_20261011.txt`. The candidate passed an 8-second offscreen startup smoke using isolated profile paths. This does not establish installed-app or clean-host behavior. `build_archives/deployment.previous_20261011_124645_32780_747651b2` is the prior 0.1.13 deployment; `build_archives/deployment.previous_20261011_124958_13148_c6268070` is the partial first 0.1.14 attempt. The successful corrected deployment is the current `deployment` folder. The successful Inno compile was observed at console (`23.890 s`, Inno 6.7.3); a separate raw ISCC transcript was not retained.
- Independent Auditor: **PASS_WITH_NOTES**; the counter-wrap and code-coverage notes were resolved. No live PSoC/PLC operation was performed. User installation and target readback remain pending.

# 0.1.13 Direct PSoC motion-fault readout — 2026-10-11

- Candidate build uses the project's approved Windows packaging path: Python 3.11.9, Nuitka 4.1.1, MSVC HostX64/x64 14.40.33807, and Inno Setup 6.7.3. The first default-shell attempt stopped before compile because Developer C++ tools were unavailable in that shell; the successful retry launched the explicit amd64 VS Developer shell. Full logs are recorded in `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_13_fault_arm_windows_build_retry_20261011.log` and `.../scara_studio_0_1_13_fault_arm_installer_build_20261011.log`.
- Standalone: `deployment/SCARAStudio.dist/SCARAStudio.exe`, 14,936,064 bytes, AMD64 PE, SHA-256 `E6C3FDE9D95AFE574910B47F9CE981158A79575D3416DEE8A2FE90942ECDF030`. Installer: `deployment/SCARAStudio-Setup-0.1.13.exe`, 30,338,450 bytes, SHA-256 `D60E237339D44256A1B1FE194C96025E12640489F442C9129E3EC814E0277CD5`. Prior deployment was preserved in `build_archives/deployment.previous_20261011_122428_14812_16d18e5b`.
- Packaged process stayed alive for 8 seconds in offscreen mode on the build host. The smoke did not find the expected app log in the isolated Qt user profile, so app-log startup evidence is incomplete; do not report this as installed-app verification. The Qt missing-font-directory warning is nonfatal. Installer has not been installed by Codex or user-confirmed for 0.1.13.
- A read-only UI diagnostic displays FC04 IR97 motion state and IR98 fault bits and keeps Arm disabled when telemetry is stale/unavailable or faulted. A source Auditor also found an unresolved firmware-side expired-lease write-admission race; this candidate is suitable for read-only diagnosis only until firmware is fixed and re-audited. No target command operation was part of this package build.

## 0.1.11 Direct PSoC poll timing diagnostics — 2026-10-10

The read-only/direct PSoC client now reports elapsed time for the FC04 input
image and FC03 AO-command snapshot separately, including the total read phase
when the existing 250 ms output-watchdog guard closes the session. The guard,
read order, heartbeat policy, and fail-closed behavior are unchanged.

- `build_windows.ps1 -ReplaceExistingOutput` and `build_installer.ps1` passed
  with Python 3.11.9, Nuitka 4.1.1, MSVC toolset directory 14.40.33807
  (compiler 19.40.33811, HostX64/x64), and Inno Setup compiler engine 6.7.3.
  Nuitka's banner separately labels the selected compiler `cl 14.3`; the
  resolved compiler path is recorded in the build transcript and its `/Bv`
  output in `scara_studio_0_1_11_tool_versions_20261010.log`.
- Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: 14,888,960 bytes,
  AMD64 PE32+, SHA-256
  `C32E2B5DE53505871F59E5C0C1AADD6E588574431C7FB4B05570555F82702B56`.
- Installer `deployment/SCARAStudio-Setup-0.1.11.exe`: 30,328,639 bytes,
  SHA-256
  `A2C5336A58FCD49BC376BD251FFAF0313BD793989F784455AC807C4A9FEED3C9`.
- Packaged standalone startup smoke: process remained alive for 8 seconds with
  Qt offscreen and isolated per-user data paths. The installer was not installed
  by this build check; clean-host install and recipe migration remain unverified.
- Regression: 835 passed, 1 skipped; the skip is the OS-denied synthetic
  Modbus loopback test. Direct PSoC focused tests: 51 passed.
- Logs/evidence are recorded under
  `docs/scara_visual_programming/implementation/evidence/` and the corresponding
  build transcript is `scara_studio_0_1_11_windows_package_build_retry1_20261010.log`;
  the concise ISCC result/warning record is
  `scara_studio_0_1_11_installer_build_summary_20261010.log`.

Inno Setup emitted a non-fatal warning that the script's `x64` architecture
identifier is deprecated. Build succeeded; changing the installer architecture
declaration is separate from these poll-timing diagnostics.

## 0.1.9 Direct PSoC Test candidate — 2026-10-10

Separate direct-PSoC monitor and explicitly armed manual controls are included.
Default startup remains offline; packaging/startup did not access hardware.
Prescribed regression: 825 passed, 1 skipped (sandbox loopback denial).
Independent source audit: PASS_WITH_NOTES; retained implementation handoff
records the notes and target limitations.

MSVC x64/Nuitka 4.1.1 and Inno Setup 6.7.3 builds exited 0. Logs:
`build_logs/build_windows_20261010_191200.log` and
`build_logs/build_installer_0.1.9_20261010.log`. Previous deployment is archived.

- AMD64 EXE: 14,878,720 bytes; SHA256
  `BA74A266976C6CECEFC0FE671B9A699AC97D1072ABD31D40ED736C1015867D85`.
- Installer `deployment/SCARAStudio-Setup-0.1.9.exe`: 30,326,485 bytes; SHA256
  `F5E16BD1E7C1CD0FB4086FB40BC3E8004B0421CB6358C1B867366E9E7F3726FF`.

Packaged offscreen startup remained alive for 8 seconds using isolated
APPDATA/LOCALAPPDATA and an unrelated working directory. Nonfatal Qt font
directory warning remains. Clean-host installation, native scaling and
physical command behavior remain unverified.

## Build environment

- Windows x64 and Python 3.11 or 3.12.
- The project virtual environment at `../../tmp/scara_studio_venv`, installed
  from `requirements-lock.txt`.
- The pinned Nuitka dependency in `packaging-requirements.txt`.
- A supported C/C++ compiler toolchain for Nuitka on Windows.
- Inno Setup 6 is optional and only needed for the installer.

The deployment profile includes only Qt plugin directories present in the
Windows PySide6 package, including the `qwindows` platform plugin; the offline
packaging-contract test checks these paths against the installed PySide6 files.

From this directory, run `build_windows.ps1`. It checks that Nuitka already
exists and does not install from the network implicitly. If you deliberately
want the script to install the pinned build dependency, pass
`-InstallBuildDependencies`; this invokes pip and may require network access.
Before touching an existing deployment folder, it also checks for `cl.exe` or
`clang-cl.exe` (including the standard Visual Studio Build Tools locations) and
stops with an actionable message when no compiler is available.
The script verifies the installed Nuitka version against the exact package pin.
The wrapper supports Windows PowerShell 5.1 and PowerShell 7; its native
Nuitka invocation temporarily handles stderr warnings as non-terminating and
still fails on a nonzero process exit code, restoring the caller's error
preference afterward.
PySide6 `pyside6-deploy` purges its entire `deployment/` folder at startup, so
the wrapper refuses to run over a non-empty folder unless
`-ReplaceExistingOutput` is explicitly supplied. With that switch, the entire
old folder (including any installer output) is moved to a unique backup under
`build_archives/` before the new build. Timestamped logs are kept separately in
`build_logs/` so the deploy cleanup cannot remove them. The expected standalone
executable is `deployment/SCARAStudio.dist/SCARAStudio.exe`.

Run `build_installer.ps1` only after the standalone folder exists. It expects
Inno Setup's `ISCC.exe` on `PATH`, installs into Program Files, and creates a
Start Menu shortcut with an optional desktop shortcut. Existing versioned
installer output is not overwritten.

## User data

- Recipes default to the user's `Documents/SCARA Studio` folder.
- Rotating application logs use Qt's per-user `AppLocalDataLocation`; the
  active file is `scara_studio.log` with three backups, each capped at 2 MiB.
- User data is separate from the installation directory so Program Files
  permissions do not prevent recipe or log writes.

## Build verification — 2026-10-09

- The user authorized the pinned Nuitka installation and the Dependency Walker
  download. The x64 helper was fetched into Nuitka's per-user cache. No other
  build dependency was downloaded.
- `build_windows.ps1 -ReplaceExistingOutput` completed with exit code 0 using
  Python 3.11.9, Nuitka 4.1.1, and MSVC `cl` 14.3. The guarded script verified
  `deployment/SCARAStudio.dist/SCARAStudio.exe` (13,381,632 bytes; SHA-256
  `AA500264B5B1E5206A35DFCEECFD790575292E0E1B836259046E583527000DF7`).
- `build_installer.ps1` completed with exit code 0 using Inno Setup 6.7.3 and
  verified `deployment/SCARAStudio-Setup-0.1.0.exe` (30,040,331 bytes; SHA-256
  `CA15EA89063F09F8CDE10AA2178E4615A39075A4B667D84A768A4A94A0169DAB`). ISCC
  reported a successful compile in 25.469 seconds.
- The successful standalone log is
  `build_logs/build_windows_20261009_142338.log`. Nuitka reported the expected
  x86_64 Windows target. The executable PE header is AMD64; the Inno installer
  is the usual x86 bootstrapper. The three earlier partial deployment
  directories were preserved under `build_archives/`. The PySide6 deploy helper
  rewrote `pysidedeploy.spec` during the successful non-dry-run build; its
  visible mode, entry point, modules, plugins, and extra args match the intended
  configuration, but no pre-build hash was captured for byte-for-byte
  comparison. The Executor did not manually edit the spec or build scripts.
- The installer builder reported exit code 0 and ISCC reported compile success;
  the guarded expected-file check passed. The ISCC output was not saved to a
  separate log, so the installer compile result is recorded from the build
  invocation while the resulting PE artifact is independently inspected.
- Nonfatal warnings remain in the log: PySide6 could not identify a project
  file and found a generic `import PySide6`; ISCC warned that the `x64`
  architecture identifier is deprecated. `CLCACHE_DIR` was pointed to
  `deployment/clcache` to avoid the sandbox's denied LocalAppData object-cache
  writes; no additional download prompt occurred.

## Corrective 0.1.0 candidate rebuild and startup smoke — 2026-10-09

- After the P0–P2 audit fixes, `build_windows.ps1 -ReplaceExistingOutput` and
  `build_installer.ps1` both exited 0. The previous deployment was preserved
  at `build_archives/deployment.previous_20261009_144924_12744_1d20e573`;
  the candidate version remains 0.1.0. No additional dependency was
  downloaded. Build log:
  `build_logs/build_windows_20261009_144924.log`.
- The new standalone executable is 13,396,992 bytes, AMD64 PE32+, SHA-256
  `5A92511F901A9B3A42A0825B335F97C1790319D52FF65A2FF65A66751CF33BC8`.
  The installer is 30,041,677 bytes, the expected I386 Inno bootstrapper,
  SHA-256 `9901AB7C8BB2DAE572E4F42FB44DD5B437F5D46CFACA3AE1B2D384D231001CB0`.
  ISCC 6.7.3 reported compile success in 22.454 seconds; the installer build
  script does not retain a separate ISCC log.
- The successful standalone log has the same nonfatal PySide6 project-file and
  generic-import warnings as the prior build. ISCC again warned that the
  `x64` architecture identifier is deprecated.
- The new EXE was launched with `QT_QPA_PLATFORM=offscreen` and all Qt user
  paths redirected into `tmp/runtime-smoke-profile-candidate-144924`. It
  remained in the event loop for 15 seconds. Its app log confirms startup in
  default offline simulation mode, the bundled simulated pick-and-place
  program, and physical I/O disabled. Captured stderr is
  `tmp/runtime-smoke-candidate-144924.stderr.txt`; the app log is under that
  profile's `AppData/Local/Packages/.../scara_studio.log`. Qt emitted the
  nonfatal missing-font-directory and offscreen `propagateSizeHints` warnings.
  The process was stopped after the startup window; graceful shutdown and
  visible-window workflow were not exercised.

- An additional **OFFLINE_TESTED** launch ran the same standalone executable
  with the current working directory set to
  `tmp/runtime-smoke-arbitrary-cwd-20261009/unrelated-working-directory` and
  Qt user paths redirected to `tmp/runtime-smoke-arbitrary-cwd-20261009/profile`.
  The process stayed alive for 8 seconds. Its user-local log confirms offline
  simulation and successful loading of the bundled pick-and-place sample with
  physical I/O disabled. Captured stdout/stderr are in that smoke directory.
  Qt emitted the same nonfatal font-directory and offscreen size-hint warnings.
  This covers resource lookup from an unrelated working directory for the
  standalone folder; packaged recipe save/load and protected installed-directory
  launch remain open.

## Historical 0.1.0/0.1.1 verification checkpoint — superseded by current 0.1.4 section at the end

The following notes preserve the earlier release checkpoint. They are not the current build-candidate status; use the final 0.1.4 section and implementation handoff. The user's installed version remains 0.1.3.

The current standalone executable and installer are **BUILD_VERIFIED /
ARTIFACT_VERIFIED**; the standalone EXE also has **OFFLINE_TESTED** startup and
unrelated-working-directory smoke evidence. The user reports installing and
launching SCARA Studio. Their supplied event log records the bundled sample
reaching `END` through offline simulation with physical I/O disabled; it does
not identify the installed version/hash or path. Separately, read-only Windows
uninstall metadata confirms the installed version is `0.1.0` at
`C:/Program Files/SCARA Studio/`; the installed executable SHA-256 matches the
0.1.0 artifact recorded for that checkpoint. It does not identify the later
0.1.1 candidate, whose installation remains pending.
The log is archived at
`docs/scara_visual_programming/implementation/evidence/user_installed_simulation_smoke_20261009.txt`.
This is user-provided installed-run evidence with the installed binary identity
verified; no clean Windows x64 machine without Python has been confirmed. Before
release, verify installed-app recipe save/reopen and data preservation, confirm
recipes/logs remain in user-writable paths, check Windows Defender behavior, and
uninstall on a clean machine.

- A read-only check of the current Windows profile found the app's expected
  per-user log at `%LOCALAPPDATA%/SCARA Studio/SCARA Studio/scara_studio.log`
  (30,539 bytes) and the default `%USERPROFILE%/Documents/SCARA Studio`
  directory. The queried `preferences.json` was not present. The app-local log
  contains two startup entries, three simulation runs, and three sample `END`
  entries; no matching save/reopen event entries were found. This supports
  installed startup, simulation, logging, and Documents-path availability only;
  it does not verify recipe persistence or prove that the user-data directories
  are populated with a saved recipe. The app-local log is user data and was not
  copied into the repository.
- A read-only ACL check on this host found inherited Read & Execute for
  `BUILTIN\Users` on `C:/Program Files/SCARA Studio/` and inherited
  read/execute entries for its children. The current profile owner has Full
  Control entries on both `Documents/SCARA Studio` and
  `AppData/Local/SCARA Studio/SCARA Studio`. The current token has `Users`
  enabled and `Administrators` deny-only. This is ACL-level evidence for the
  inspected paths only; it is not a write test or a tree-wide effective-access
  proof. The host reports Windows 10 Home Single Language 26H2, build 26300,
  and has the project Python 3.11 virtual environment, so it is not a clean
  no-Python host. An independent read-only review returned PASS_WITH_NOTES for
  this scoped classification.

Live PLC monitoring must be verified separately against an authorized endpoint.
Packaging does not authorize PLC download or robot motion.

## Historical profile-preview 0.1.1 candidate — 2026-10-09 (superseded by the 0.1.4 candidate)

- Version 0.1.1 packages the profile-aware, read-only calibration preview and
  CODESYS-matched IK singular-boundary correction. The package version is
  consistent in `pyproject.toml`, `packaging/SCARAStudio.iss`, and
  `build_installer.ps1`; the stable Inno `AppId` is preserved so an installed
  0.1.0 can be upgraded. The pre-build `pysidedeploy.spec` was byte-identical
  before and after the build (2,786 bytes; SHA-256
  `70EE0F13AFDD970022A533587252873884B2E56612867DBDA4F7A3DDCEDC1293`).
- `build_windows.ps1 -ReplaceExistingOutput` exited 0. The standalone
  `deployment/SCARAStudio.dist/SCARAStudio.exe` is 13,520,384 bytes, AMD64
  PE32+, SHA-256
  `8B9CFCED058143349A516E32A3AD7BEAFB703296115E26635F3E6EC15A553D5E`.
  The Nuitka log is
  `build_logs/build_windows_20261009_155156.log`.
- `build_installer.ps1` and Inno Setup 6.7.3 exited 0. The installer
  `deployment/SCARAStudio-Setup-0.1.1.exe` is 30,068,098 bytes, I386 PE32
  bootstrapper, SHA-256
  `4DD057184B4E916AE605DE88D77F278CF3831B5988CFF2A3C9DCC45B9D81441C`.
  The installer log is `build_logs/build_installer_20261009_155427.log`.
- The candidate stayed alive for 10.142 seconds in a fresh, unique, offscreen
  Qt profile. Its app log reports startup in offline simulation mode and
  physical I/O disabled. Captured evidence is under
  `tmp/final_0_1_1_20261009_155134_8000d1a7/`. Qt emitted nonfatal warnings
  about the missing font directory and unsupported offscreen
  `propagateSizeHints()`. The smoke process was stopped after the check.
- Nuitka reported unresolved project-file and generic `import PySide6`
  warnings; Inno Setup substituted the deprecated `x64` architecture
  identifier. These did not fail the build. Focused packaging tests passed
  (**7 passed**); the integrated test workflow passed **607**, skipped **1**,
  in 16.11 seconds. The single skip is the sandbox-denied Modbus loopback
  test. The latest 14.66-second integrated rerun transcript is
  `docs/scara_visual_programming/implementation/evidence/scara_studio_integrated_tests_20261009.log`.
  Evidence level: **BUILD_VERIFIED / ARTIFACT_VERIFIED / OFFLINE_TESTED**.
- The user reports the existing 0.1.0 installation runs the bundled sample to
  `END`; that log and the read-only installed hash identify 0.1.0, not this
  0.1.1 candidate. The user offered to install the new installer and report
  results. Installed-app update/save/reopen, data preservation, clean Windows
  x64 without Python, Defender behavior, and uninstall remain open.
- The user confirms no PSoC is connected. No PLC/Modbus operation was performed
  for this packaging build; no PSoC profile/readback or commissioning evidence
  is available. Packaging does not authorize PLC downloads or robot motion.

## Deploy-config portability correction — 2026-10-09

PySide6's non-dry-run deploy helper updates the config file it receives with
the selected Python executable and resolved default icon paths. The checked-in
`pysidedeploy.spec` now leaves those machine-specific values blank, and
`build_windows.ps1` copies it to a unique disposable spec beside the template,
passes that copy to deploy from the application root, and removes only the
created file in `finally`. The source contract also refuses a temp-name
collision. This keeps project-relative `project_dir` and `launcher.py` context
while isolating PySide6's config writes.

After the change, the focused packaging suite passed **8 tests**; a targeted
template/config run passed **2 tests**; PowerShell parsing returned **0
errors**. The full suite passed **608 tests, skipped 1 of 609 in 14.62 s**;
the skip is the synthetic loopback test denied by sandbox OS policy. Its
transcript is `docs/scara_visual_programming/implementation/evidence/scara_studio_integrated_tests_20261009_disposable_spec.log`.
No disposable config remained. The current template is 2,569 bytes with
SHA-256
`E595F36371404A098A0B2829A72D56D55B51A09B5532F2823A162BC7057C2392`.
The existing 0.1.1 deployment remained 636 files, with unchanged standalone
and installer SHA-256 values recorded above. The independent packaging Auditor
returned **PASS_WITH_NOTES**: the source defect is closed, while mutation and
cleanup under an actual deploy remain unverified. Evidence is **SOURCE /
OFFLINE_TESTED**; the post-change deploy/build was not run. The existing 0.1.1
installer was preserved for the user's installation check.

## Historical manual-controls 0.1.2 candidate — 2026-10-09 (superseded by the 0.1.4 candidate)

- Version 0.1.2 packages the current UI with visible but disabled Home + Offset,
  J1–J3 Jog, and Drive Enable/Disable placeholders. `pyproject.toml`, runtime
  `scara_studio.__version__`, checked-in `PKG-INFO`,
  `packaging/SCARAStudio.iss`, and `build_installer.ps1` all declare 0.1.2;
  the stable Inno `AppId` is unchanged. The 0.1.1 deployment is preserved at
  `build_archives/deployment.previous_20261009_164124_11252_3467a593`.
- An initial PowerShell 5.1 build exposed native-stderr handling: under
  `$ErrorActionPreference='Stop'`, Nuitka's ordinary warning stopped the
  wrapper. That provisional retry succeeded under PS 7, revealing the runtime
  version mismatch before delivery. The wrapper now saves/restores the
  preference in `finally`, continues on native stderr warnings, and checks the
  saved process exit code. A PowerShell 5.1 warning/exit probe confirmed exit 0
  proceeds and exit 42 fails; both paths restore `Stop`. After correcting the
  runtime and package metadata, the guarded Windows PowerShell 5.1 standalone
  build and installer compile both exited 0. The final build logs are
  `build_logs/build_windows_0_1_2_versionsync_ps51_20261009_165359.log`,
  `build_logs/build_windows_20261009_165406.log`, and
  `build_logs/build_installer_0_1_2_versionsync_20261009_165627.log`.
- The final standalone
  `deployment/SCARAStudio.dist/SCARAStudio.exe` is 13,531,136 bytes, AMD64
  PE32+, SHA-256
  `AD62B0D7056E0EAC573AFBF7B18F28E4C6D5B46937FF1BA2DA4E85D115F38992`.
  The Inno Setup 6.7.3 installer
  `deployment/SCARAStudio-Setup-0.1.2.exe` is 30,071,338 bytes, I386 PE32
  bootstrapper, SHA-256
  `5CD922BA26DAEB78893055A978C3753A86E81013FACC7709B52C9641DEF233BE`.
  Inno reported a successful compile in 23.250 seconds. The earlier provisional
  0.1.2 build is archived at
  `build_archives/deployment.previous_20261009_165406_38948_ddf7c1c3` with its
  original hashes in the handoff.
- The current deployment contains 636 files, including 93 under
  `SCARAStudio.dist`. The checked-in `pysidedeploy.spec` remains 2,569 bytes
  with SHA-256
  `E595F36371404A098A0B2829A72D56D55B51A09B5532F2823A162BC7057C2392`;
  no disposable `pysidedeploy.build_*.spec` remains. The archived 0.1.1
  standalone and installer hashes still match their previously recorded
  values.
- The exact final-hash standalone stayed alive for 10.146 seconds with Qt
  offscreen, with profile paths redirected under
  `tmp/final_0_1_2_versionsync_20261009_165304_a9acbd44/`. Its app log reports
  offline simulation and physical I/O disabled. The smoke summary records PID
  36316 and confirms it remained alive for 10 seconds before only that process
  was stopped. Nonfatal output included Nuitka's unresolved project file and
  generic PySide6 import warnings, Inno's deprecated `x64` architecture
  substitution, a missing bundled Qt fonts directory, and the offscreen
  plugin's `propagateSizeHints()` warning.
- Focused packaging tests passed **8/8**; PowerShell parser and deploy-script
  discovery checks passed under Windows PowerShell 5.1 and PowerShell 7.6.5.
  The warning/exit probe and post-build version check also passed.
  The integrated source suite was rerun after the final packaging-version and
  wrapper changes: **609 passed, 1 skipped of 610 in 15.17 s**. The skip is
  the sandbox-denied synthetic loopback case. Transcript:
  `docs/scara_visual_programming/implementation/evidence/scara_studio_integrated_tests_20261009_p5_final.log`.
  Evidence level: **BUILD_VERIFIED / ARTIFACT_VERIFIED / OFFLINE_TESTED**.
- At the 0.1.2 checkpoint, the installer had not been launched or installed.
  User installation/update, recipe save/reopen, user-data preservation, clean
  Windows without Python, Defender behavior, and uninstall were open then; see
  the user-installed 0.1.3 status and current 0.1.4 section at the end for later installed-app reports and remaining
  release checks. No CODESYS or PSoC connection, FC04 request, PLC download, or
  physical actuation occurred at that checkpoint. The user confirms no PSoC is
  connected; a CODESYS v55 endpoint and expected map were not confirmed then.
- The final 0.1.2 distribution and installer path scan found no literal
  repository-root match in 94 files (128,417,868 bytes); report:
  `docs/scara_visual_programming/implementation/evidence/artifact_path_scan_20261009_0_1_2_versionsync.txt`
  (SHA-256 `E02646B6CD279AD52E6210BEBD3BCB9CC5019D8FCA626C5BA744654C8DF3A5C2`).

## Historical 0.1.3 UI-redesign candidate — superseded by 0.1.4 below

- Version 0.1.3 packages the native Program/Simulation/Monitor/Physical
  Controls workspace redesign. Existing command handlers and safety gates
  were retained; physical controls remain visible, disabled, and without
  command callbacks. Qt offscreen captures cover 1280×800 and 1920×1080 at
  100%, plus 125%/150% scaling. The user-reported simulation log is summarized
  in `docs/scara_visual_programming/implementation/HANDOFF.md`.
- The guarded Nuitka standalone build completed with MSVC x64; the exact
  approved Dependency Walker user-cache prompt was accepted. Build log:
  `build_logs/build_windows_20261009_174941.log`. Inno Setup 6.7.3 compiled
  the installer successfully in 22.172 seconds; its only warning was the
  deprecated `x64` architecture identifier.
- Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: 13,644,288 bytes,
  SHA-256 `DE99C8B55D28754D20D7B5521A7D4BC3A4D92322E3E5EE480AF8F0F3744FAB4D`.
  Installer `deployment/SCARAStudio-Setup-0.1.3.exe`: 30,094,131 bytes,
  SHA-256 `EF3FA90A6F686357E14F91C8F1F94A44214A3084D9B2F7CD7D2E7B0E7607540B`.
- The exact standalone executable stayed alive for 4 seconds in an offline
  Qt startup smoke with APPDATA/LOCALAPPDATA redirected to a workspace-local
  directory; the process started by the smoke was then stopped. This is
  **BUILD_VERIFIED / ARTIFACT_VERIFIED / OFFLINE_TESTED**, not native-display
  or installed-package acceptance.
- The user supplied a completed offline simulation log identified as 0.1.3:
  **24** actions each received acceptance ACK and terminal SUCCESS, six
  simulated waits completed with DI1 transitions, and the sample reached
  END. The user confirms installing the exact installer above and supplying
  that run log; classify this as **USER-REPORTED INSTALLER AND OFFLINE
  SIMULATION ACCEPTANCE**. The log itself contains no version/build hash, so
  tying the run log to the executable remains user testimony. The installed
  executable and host OS are recorded in the readback below. The user later
  reported save/reopen; per-user data preservation/update, clean Windows x64
  without Python, Defender behavior, uninstall, and native display checks remain
  open.
- A subsequent read-only registry query reports `SCARA Studio version 0.1.3`,
  DisplayVersion `0.1.3`, and install location
  `C:\Program Files\SCARA Studio\`. The installed
  `SCARAStudio.exe` is 13,644,288 bytes and hashes to
  `DE99C8B55D28754D20D7B5521A7D4BC3A4D92322E3E5EE480AF8F0F3744FAB4D`, an
  exact match for the standalone artifact built above. The host is Windows 10
  Home Single Language 26H2, build 26300, UBR 9550. This establishes installed
  artifact readback on the build host, not clean-machine/no-Python behavior.
- The user-run app log was not found at the expected default AppLocalData path
  during this read-only check, so no independent log-file timestamp/hash
  correlation is claimed. The user-provided UI event log remains the evidence
  of the completed simulation. Save/reopen and per-user data preservation,
  Defender behavior, uninstall, and native display checks remained open at this
  read-only checkpoint.
- A follow-up launched the exact installed `C:\Program Files\SCARA Studio\SCARAStudio.exe` from a workspace-local unrelated current directory, with `APPDATA` and `LOCALAPPDATA` redirected to the workspace. The process remained alive for 6 seconds and was then stopped by its owning smoke script. Captured stderr contained only Qt's nonfatal missing `PySide6/lib/fonts` directory warning. The redirected expected app-log path was not created, so no app-event correlation is claimed. This supports **OFFLINE_TESTED installed startup from an unrelated CWD**, not clean-host or Defender acceptance.
  Details, paths, and capture hashes: `docs/scara_visual_programming/implementation/evidence/scara_studio_ui_redesign_20261009/installed_app_startup_smoke_unrelated_cwd_20261009.txt`.
- After this readback, the user reported saving `program.scara.json`, closing and
  reopening the installed app, and finding the recipe still present at
  `%USERPROFILE%/Documents/SCARA Studio/program.scara.json`. This is
  **USER-REPORTED P5 persistence evidence**. A metadata-only file readback found
  1,684 bytes with SHA-256
  `B19E0F0CC1BAC9500350C11548C83BB9FE5E5244600080252DA54C500D700BAF`. The project
  venv source `load_project()` and `compile_project()` both accept the current
  file under Python 3.11.9 (revision 9, 7 instructions, 184 words, CRC32
  `C4B7E34D`); this did not
  invoke the installed binary's Open action, and no before/after hash is
  available. See
  `docs/scara_visual_programming/implementation/evidence/scara_studio_ui_redesign_20261009/p5_recipe_persistence_readback_20261009.txt`.
  A read-only Defender status query could not load the host's `ConfigDefender`
  module because Windows PowerShell remoting support is unavailable; a filtered
  Defender Operational event query returned an authorization error. No scan or
  setting was changed, and no Defender conclusion is claimed.
  A separate installed-app smoke then ran with the Python-related environment
  variables removed and `PATH` limited to `%SystemRoot%\System32;%SystemRoot%`.
  The installed process remained alive for 8 seconds; its redirected app log
  confirms offline simulation startup and bundled sample loading with physical
  I/O disabled. It is not a clean-host test because Python remains installed on
  this host. Details and log hash:
  `docs/scara_visual_programming/implementation/evidence/scara_studio_ui_redesign_20261009/p5_installed_minimal_path_smoke_20261009.txt`.
  Update/data preservation, clean Windows x64 without Python, Defender behavior,
  uninstall, and native display remain open. The user
  reports no separate clean Windows PC or VM is currently available.
- UI-checkpoint summary: **612 passed, 1 skipped in 16.75 s**; its raw
  transcript was not retained. The latest saved full-suite transcript records
  **612 passed, 1 skipped of 613 in 31.91 s** at that earlier packaging checkpoint.
  After the P4 local profile-binding workflow, the latest `run_tests.ps1` run
  collected 622 tests: **621 passed, 1 skipped in 67.58 s**; summary:
  `docs/scara_visual_programming/implementation/evidence/scara_studio_integrated_tests_20261009_current_summary.txt`.
  The skip is the OS-denied local loopback socket test. The previous retained
  raw transcript (610 collected, 609 passed, 1 skipped) remains at
  `docs/scara_visual_programming/implementation/evidence/scara_studio_integrated_tests_20261009_p5_final.log`.
  After version metadata and packaging assertions, the focused packaging/runtime
  selection passed **10 passed, 603 deselected in 2.56 s**. The single skipped
  integrated case is the sandbox-denied synthetic loopback test.
- No PLC, Modbus, CODESYS, PSoC, or robot connection/action was performed.
  Physical controls remain disabled/inert. The current execution host has no
  listener on TCP 1502/1503; PSoC is not connected.

## Current 0.1.4 branded Windows candidate — 2026-10-09

- The source adds an original repo-local SCARA arm SVG and a four-resolution
  ICO (16, 32, 48, and 256 px). Qt application/window icons, the Nuitka EXE
  resource, Inno Setup wizard/uninstall identity, and Start Menu/Desktop
  shortcuts use the branded asset. Runtime `__version__`, `pyproject.toml`,
  checked-in egg metadata, Inno version, and installer output guard all agree
  on **0.1.4**. The existing Inno `AppId` is unchanged.
- Packaging tests: **9 passed**; latest integrated runner: **623 collected,
  622 passed, 1 OS-permission-skipped loopback test in 65.78 s**. Raw full
  transcript: `docs/scara_visual_programming/implementation/evidence/scara_studio_integrated_tests_20261009_p5_branding.log`;
  current summary:
  `docs/scara_visual_programming/implementation/evidence/scara_studio_integrated_tests_20261009_current_summary.txt`.
- `build_windows.ps1 -ReplaceExistingOutput` completed with Python 3.11.9,
  Nuitka 4.1.1, and MSVC x64 `cl` 14.3. The standalone EXE is **13,638,656
  bytes**, SHA-256
  `31984C83EC176B1A8C5E26A6D6D470813563070C941D54BB10CE1616AD83A459`;
  build log `build_logs/build_windows_20261009_192237.log`. Inno Setup 6.7.3
  compiled the **30,089,397-byte** installer successfully in 46.625 seconds;
  SHA-256
  `11CE4A46A50F7DB9A4CD79A93768C5F73C014CE36A610E171A4C8372D6CF297D`;
  compile transcript `build_logs/build_installer_0_1_4_20261009_192439.log`.
  The only compiler warning was Inno's existing deprecated `x64` identifier.
- Nuitka's first noninteractive attempt declined its download at the default
  “No”; the restricted-network retry then failed DNS for
  `dependencywalker.com`. The user had already approved the per-user cache
  download, so the successful retry used network access and passed
  `--assume-yes-for-downloads` only through that build's disposable config.
  The checked-in `pysidedeploy.spec` was restored and its SHA-256 is identical
  to the pre-build value `2D6971CEFC6E2715D79F541A8479B2DE9D907F242036EAD90B01CE4F146D967D`.
  Inno Setup's installed directory was added to `PATH` only for its build
  process.
- The exact standalone stayed alive for 6 seconds in Qt offscreen mode from an
  unrelated working directory with Python absent from its child `PATH` and
  `APPDATA`/`LOCALAPPDATA` redirected. Its hash stayed constant; the packaged
  ICO matches the source. No application log was created, and stderr contained
  only Qt's nonfatal missing-font-directory notice. This is startup and
  resource evidence, not visible icon/UI, install, or clean-host evidence:
  `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_4_startup_smoke_20261009.txt`.
- A case-insensitive ASCII/UTF-16LE literal scan searched 96 files / 128,560,615
  bytes for repository and full app-root strings with backslash and forward-
  slash forms; zero matches were found. Packed/compressed and alternate
  encodings are not covered. Full output:
  `docs/scara_visual_programming/implementation/evidence/artifact_path_scan_20261009_0_1_4.txt`.
- The user has not installed 0.1.4; the installed/user-accepted version remains
  0.1.3. Update-data preservation, installed 0.1.4 Open/Save, clean Windows x64
  without Python, Defender behavior, uninstall, and native-display checks
  remain open. The user reports no separate clean Windows PC/VM is available.
  No CODESYS, PLC, Modbus, PSoC, or robot operation occurred.

## 0.1.5 retained-settings candidate — 2026-10-09

- Version 0.1.5 includes the CODESYS retained-settings editor and the latest STOP/readback recovery fixes. Version sources were synchronized across runtime, package metadata, Inno Setup, and the build guard; the stable installer AppId was preserved.
- The full prescribed `run_tests.ps1` suite passed **694 tests with 1 OS-permission skip of 695 in 25.48 s** after version synchronization. Full evidence: `docs/scara_visual_programming/implementation/evidence/scara_studio_0_1_5_candidate_20261009.txt`.
- Standalone build passed with Python 3.11.9, Nuitka 4.1.1, and x64 MSVC 14.3. A separate unarchived compiler-discovery probe—not the retained failed build logs—showed that the default Developer PowerShell could expose HostX86\x86\cl.exe; its raw output was not saved. The successful run used explicit amd64 host and target. In restricted environments, point `NUITKA_CACHE_DIR` at the existing approved user cache, then place `NUITKA_CACHE_DIR_SCONS_MSVC_CONFIG` and `CLCACHE_DIR` under the project deployment cache to avoid LocalAppData ACL failures. Verified successful log: `build_logs/build_windows_20261009_234649.log`.
- Standalone: `deployment/SCARAStudio.dist/SCARAStudio.exe`, 14,323,200 bytes, SHA-256 `C6C5FC3A5B2ABE04A91928EE4FD1A69FA19871033CAE6FF30865FA48BD0C509A`. Installer: `deployment/SCARAStudio-Setup-0.1.5.exe`, 30,218,887 bytes, SHA-256 `DFBF261BCBAFD174F9FCE8541821F568ED74CB30EA68D5D2847FCCE4A1FA358B`. Inno Setup 6.7.3 compiled successfully in 23.750 s. Add its installed `ISCC.exe` directory to PATH only for the build process if it is not already present.
- The standalone passed an 8-second hidden/offscreen startup from an unrelated working directory with Python absent from its child PATH and isolated user-data folders. The distribution plus installer scan covered 96 files / 129,375,063 bytes and found no literal repository/app paths in the tested ASCII/UTF-16LE forms. The Qt font-directory warning was nonfatal but native display typography remains unverified.
- Before success, the preserved build logs show an initial shell with no Nuitka-usable compiler and noninteractive dependency prompts defaulting to No; a MinGW fallback cache denial; then x64 MSVC selected but SCons denied on the LocalAppData config lock. A separate unarchived direct shell probe (raw output not saved) found the default Developer PowerShell resolving to HostX86\x86\cl.exe and Nuitka rejected that compiler against x64 Python. See `implementation/evidence/scara_studio_0_1_5_candidate_20261009.txt` for which facts came from retained logs versus the separate probe. Do not ship the deployment `clcache` folder as part of the app; the actual standalone payload is `SCARAStudio.dist` and the installer includes that directory only.
