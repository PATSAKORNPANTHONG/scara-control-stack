# Direct SFC operator-test delivery — 0.1.72

Evidence: OFFLINE_TESTED / BUILD_VERIFIED / ARTIFACT_VERIFIED. Hardware commissioning, installer execution and clean-host installation remain unverified. Full session goal remains active; CODESYS/native SFC is deferred.

## Delivered artifacts

| Artifact | Bytes | SHA256 |
|---|---:|---|
| `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.72.exe` | 37974845 | `247C7C6D65AADA0055C344C7F0CD29AB25AA2FF823C0F253DC0E80FA695DFD54` |
| `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe` | 49374208 | `8D8EE2C57692E016A15980BA5E21DB43553EEA3473C4B1902B4EF28F386E8848` |
| `build/firmware_candidates/sfc_di_identity_map8_20261023.hex` | 1101247 | `19127F5011F78610DF4E47FC8DEBF61E6436C2B527D85E3B03F2793F05BA4B68` |

Firmware is the previously verified combined Release/map8 candidate; it was rehashed, not rebuilt or flashed during this delivery. Guide: `docs/scara_visual_programming/Direct_SFC_Test_Quickstart.md`.

## Verification

- Direct/common integrated selection: **1771 passed, 1 skipped, 83.78s**. Scope:108 test files excluding names beginning `test_codesys_`, `test_opcua_`, `test_sfc_plc_`. Log `tools/scara_studio/build_logs/direct_sfc_0_1_72_integrated_final_20261025.log`. This is not a whole-application pass. CODESYS source checker failures remain separately recorded in `direct_sfc_0_1_72_full_20261025.log`.
- Skipped loopback test: OS denied client socket access, WinError10013; reason confirmed in `direct_sfc_072_skip_reason.log`. No target transport evidence inferred.
- One standalone build: Python3.11.9x64, Nuitka4.1.1, MSVC14.40.33807 HostX64/x64. Log `build_windows_20261025_095329.log`; completed executable marker present and no nested exception/fatal markers. Existing optional-project/import warnings remain non-fatal.
- Previous output preserved at `tools/scara_studio/build_archives/deployment.previous_20261025_095329_10008_74856305`.
- Inno Setup6.7.3: successful29.907s compile, ProductVersion0.1.72. Log `build_installer_direct_sfc_072_20261025.log`; deprecated x64 identifier warning remains.
- All134 frozen source/build hashes matched after build: `tmp/direct_sfc_0_1_72_source_manifest.json`.
- Same-host isolated offscreen startup stayed alive12s; empty stdout/stderr; AMD64 GUI PE0x8664/subsystem2;32 SVG hashes and bundled Direct DI example match source. Report: `tools/scara_studio/tmp/direct_sfc_072_smoke_8cbede09d48845bbb65f453100fea01a/result.json`.
- Independent initial source audit PASS_WITH_NOTES. Final source reviewer reported no blocking source defect and matched134 manifest hashes, but its turn ended at account usage limit before a formal final verdict/artifact audit. Artifact checks above were performed by the coordinator; do not claim independent artifact approval.

## Operational scope

Explicit Direct-only operator-test channel, with existing Enable, fresh map8 DI source identity/session, single producer and STOP/disconnect guards. Default chart waits for DI1 release/rising and DI2 ON; no motion/DO actions. Virtual DI remains simulation-only. No auto-connect/run/enable on startup or reconnect. No target operations performed.
