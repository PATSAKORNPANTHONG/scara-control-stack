# Industrial UI 0.1.42 follow-up

Scope: local-tab/Project-tree synchronization, compact Drives forms, Properties DO labels and shared light-theme dividers/native palette. No protocol, watchdog, motion, register or hardware change.

## Reproduced defects and fixes

- Navigation: local tab changes did not update the selected tree route; recurring refresh reapplied the old route. Local-tab and tree selection now synchronize without controller operations. Tests include actual timer refresh and both backends.
- Drives: wide Jog/Home groups stretched to 741 px although their content hints were approximately 144/173 px. Top alignment, zero vertical stretch and a trailing spacer keep fields together and preserve resize behavior.
- Properties: four channel columns inside a labelled form row clipped DO labels. The selector now uses a full-width responsive grid, complete DO numbers and wrapped alias/damage descriptions. Apply/Revert remain outside one bounded form scroll area.
- Dividers: native QFrame separator pixels inherited near-black WindowText from the generic QWidget text rule. Qt Windows-style pixel readback showed #202A35 before and #D7DDE3 after the dedicated divider rule.
- Native dark palettes: QMainWindow/Dialog-only backgrounds did not cover standalone/plain QWidget containers. The shared theme now initializes the native palette to explicit light semantic roles before MainWindow widgets are created.

## Verification status

Initial integrated run: 1383 passed, 7 failed, 1 skipped. This run overlapped test revisions and is retained as a failed checkpoint, not delivery evidence. Final regression, independent audit and packaging results will be recorded after source freeze.

Final frozen-source regression: **1394 passed, 1 skipped (53.97s)**, runner exit 0, `tools/scara_studio/build_logs/industrial_042_final_verified_20261014.log`. The existing loopback skip remains an OS restriction, not target verification.

One earlier full run terminated with a Windows Qt access violation during the existing SequenceEditor undo test. It remains unexplained and its log is retained (`industrial_042_final_regression_20261014.log`). The exact test passed alone and with all Properties tests; Senior's localization run passed 25 cases, broad UI passed 295 cases, and the subsequent complete frozen-source regression passed. No speculative lifetime code change was made. This single unreproduced harness failure remains a disclosed limitation.

Visual evidence: `tools/scara_studio/tmp/theme_lines_final_*` covers Program, Teach, Drives and Parameters, EN/TH at 1280 and 1705 logical px; `tmp/fix042_*_1705.png` covers Digital/Analog I/O, Diagnostics and Monitor. Properties integrated captures additionally check a 300px dock at 1280×800.

Evidence is offline Qt rendering; native monitor DPI, installation and robot behavior are not verified by this work. No target commands, flash or installer execution were performed.

## Build and artifacts

- One archive-preserving standalone/installer build succeeded, `tools/scara_studio/build_logs/industrial_ui_package_042_20261014.log` and `build_windows_20261014_224050.log`.
- All 94 source/build manifest hashes remained unchanged across packaging.
- Installer `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.42.exe`: 30,972,424 bytes, SHA256 `C6741C9822B62D1D8C5F4A028F9F41C011CCEF4453F50DB7BA54CDC35D3786F5`.
- Standalone `deployment/SCARAStudio.dist/SCARAStudio.exe`: 18,002,432 bytes, SHA256 `C3B1879138D100308E447216BC60F416DE4848612DA96CAB9AEE79379637FA31`.
- Isolated same-host offscreen startup stayed alive 12 seconds, empty stdout/stderr, AMD64 GUI subsystem, all 32 SVG assets matched source. Evidence `industrial_ui_042_packaged_smoke_20261014.json` and `industrial_ui_042_artifacts_20261014.json`.
- Previous 0.1.41 deployment is preserved at `tools/scara_studio/build_archives/deployment.previous_20261014_224050_39924_5072e029`.
- Independent source and final artifact audits: **PASS_WITH_NOTES**, no blockers. Auditor independently verified current source against all 94 hashed entries, artifact hashes/sizes, AMD64 GUI PE and 32 packaged SVGs. Non-blocking packaging warnings concern project-file discovery and deprecated Inno x64 syntax.
