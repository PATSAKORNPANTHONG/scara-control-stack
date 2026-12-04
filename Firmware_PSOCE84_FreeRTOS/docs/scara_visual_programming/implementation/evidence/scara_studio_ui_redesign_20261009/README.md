# SCARA Studio UI redesign evidence — 2026-10-09

Evidence level: **BUILD_VERIFIED / ARTIFACT_VERIFIED / OFFLINE_TESTED**. Independent read-only UI audit: **PASS_WITH_NOTES**. Qt offscreen captures do not verify native Windows display rendering; standalone startup was smoke-tested on the build host, while running the installer remains pending.

## Visual captures

- `before_stacked_ui_1653x1157.png` is the pre-redesign UI. The baseline screenshot was requested at 1280×800 but the old stacked layout's minimums expanded it to 1653×1157.
- The 16 `program_*`, `simulation_*`, `monitor_*`, and `physical_*` PNGs show every workspace at 1280×800 and 1920×1080 at 100%, 1280×800 physical at 125%, and 1280×800 physical at 150%.
- `capture_100.json`, `capture_125.json`, and `capture_150.json` record scale, logical window size, captured physical dimensions, language/font, Event Log visibility, and that no monitor worker was created.
- Captures used separate `QT_QPA_PLATFORM=offscreen` processes with `QT_SCALE_FACTOR` set before QApplication creation. At 125%, the logical window is 1024×640; at 150%, it is 853×533. The Event Log dock is visible at 100% and follows the compact-display rule (hidden) at 125%/150%.

## Interaction and test evidence

- At 150%/853×533 logical, the Program editor used a dense 3×2 action layout; all six command buttons remained visible. Thai palette entries wrapped without horizontal scrolling, and full item labels remained available as tooltips. The 125% layout retained its wider proportions.
- A Thai keyboard Tab smoke reached all six sequence command buttons in order.
- The user confirms installing the exact 0.1.3 installer above and supplying the log. It records 24 dispatched actions receiving acceptance ACK and terminal SUCCESS, six simulated waits completed with DI1 changes, and the program reaching END. The verbatim log is [`scara_studio_0.1.3_user_simulation_run_20261009.txt`](scara_studio_0.1.3_user_simulation_run_20261009.txt). The text has no version/build hash, so the artifact association is based on direct user confirmation, not binary readback.
- From `tools/scara_studio`, `run_tests.ps1 tools/scara_studio/tests/test_ui.py`: **24 passed**. The focused sequence/editor/language selection: **9 passed**. The integrated `run_tests.ps1` suite: **612 passed, 1 skipped in 16.75 s**. The skipped loopback test is denied by the Windows sandbox; no target was contacted.
- The integrated run initially found one assertion tied to the old group title. It now checks the displayed `VIRTUAL ONLY` wording. Its focused regression passed before the final full-suite pass.

## Boundaries

- No CODESYS, Modbus, PSoC, PLC, or robot connection was opened. `monitor_worker` remained unset in each capture. Physical controls remain disabled and inert.
- The standalone 0.1.3 executable remained open for 4 seconds in an offline Qt offscreen startup smoke with APPDATA/LOCALAPPDATA redirected to a workspace-local smoke directory. The process was stopped afterward. This verifies packaged startup on the build host, not installation on a clean Windows machine.
- Inno Setup 6.7.3 compiled and verified the 0.1.3 installer, which the user confirms installing. Clean-Windows installation, uninstall, preservation of per-user data, Defender behavior, and native display verification remain open. See [0.1.3 packaging evidence](packaging_0.1.3_build_20261009.txt).
