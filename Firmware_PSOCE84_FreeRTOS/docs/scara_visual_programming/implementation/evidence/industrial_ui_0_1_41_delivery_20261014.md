# SCARA Studio 0.1.41 — Industrial Engineering Workspace

Delivered 2026-10-14 (Asia/Bangkok). Approved redesign implemented with the existing Qt/controller services.

The shell provides Project navigation, a central controller toolbar, Properties and collapsible Messages. Program uses a four-column Sequence tree with inline Apply/Revert, undo, drag/Add, running highlight and loop controls. Teach shows saved/unsaved points and preserves fresh-feedback capture gates. DO has per-channel ON/OFF, aliases and blocked damaged channels; AO has four per-row value inputs and Apply. Drives, Monitor, Diagnostics and Parameters use the shared light theme and compact layouts.

Backend ownership is explicit: navigation creates no controller connection; Direct sessions retain STOP and cannot switch backend while connected; CODESYS parameter Apply/publication requires CODESYS selection, and backend selection is locked during a settings transaction. Existing physical gates, freshness, command correlation, watchdog, STOP priority and DONE semantics remain authoritative.

Verification:

- SOURCE / OFFLINE_TESTED: 1366 passed, 1 skipped in 75.76s. The skipped loopback client was OS-denied (`WinError 10013`). A final tooltip/channel-identity presentation follow-up passed 75 affected tests.
- 64/64 EN/TH viewport cases passed: 1280×800 and 1366×768 at100%; simulated1600×900 at125%,1920×1080 at150%. Source captures use isolated preferences and Qt offscreen scale simulation; native display/DPI is unverified. Additional running-state and Direct Parameters capability captures are included.
- BUILD_VERIFIED: one MSVC/Nuitka standalone build and Inno installer compile completed. Previous deployment preserved in the build archive. Before/after source manifests contain94 unchanged hashes.
- ARTIFACT_VERIFIED: isolated offscreen standalone startup stayed alive12s with empty stdout/stderr; AMD64 machine0x8664, GUI subsystem2; all32 SVG icons matched source hashes.
- Independent Luna/xhigh Auditor: **PASS_WITH_NOTES**, no blocking findings. Read actual source, tests, build logs, manifests, artifact hashes and smoke evidence. No installer execution, clean-host installation, native DPI or target verification.

Artifacts:

| Artifact | Bytes | SHA-256 |
| --- | ---: | --- |
| `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.41.exe` | 30,959,575 | `BCE3BC1BBDEB7FAFD44A8FDDC0C07602F3335135FD046DB817D451BC5D69E7E0` |
| `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe` | 17,927,680 | `895775DB13195426EADA83F864E0C8E057FA23023EC82712A90B6924B5215D0B` |

Evidence beside this report:

- [Visual matrix](industrial_ui_matrix_20261014.md), PNG/JSON captures and running-state examples.
- [Artifact manifest](industrial_ui_041_artifacts_20261014.json), [packaged smoke](industrial_ui_041_packaged_smoke_20261014.json).
- [Source before build](industrial_ui_041_source_before_build.json), [source after build](industrial_ui_041_source_after_build.json).

Logs under `tools/scara_studio/build_logs/`: `industrial_0_1_41_verified_20261014.log`, `industrial_ui_matrix_verified_20261014.log`, `industrial_ui_package_041_20261014.log`, `build_windows_20261014_202946.log`, `industrial_ui_smoke_041_20261014.log`. Nonfatal packaging warnings concern project-file/PySide6 detection and the existing Inno x64 identifier; compile and smoke succeeded. No firmware build/flash or live controller operation was performed.
