# Editable DO hardware status — SCARA Studio 0.1.43

## Requested behavior

Show only healthy DO choices in the Sequence Properties picker; combine damaged channels into a note. Digital I/O Hardware status allows Normal/Damaged selection. Defaults remain DO1–DO8, DO11 and DO14 damaged. User explicitly requested that Normal restore sequencing eligibility and that a matching firmware file be delivered for flashing. No target operation was authorized or performed.

## Implementation

- Shared one-based immutable channel policy, strict 1–16 integer validation, empty set valid. Schema3 per-user preferences migrate schemas1/2 and retain the previous damaged defaults when status data is malformed. No program/calibration schema change.
- Panel, worker, sync/async services, runner, domain validation and editor all receive the per-instance policy. Status changes are disconnected-only; refresh changes neither configuration nor machine outputs. Startup/close preserve the preference. Status saving does not commit unrelated endpoint drafts.
- Picker shows only healthy channels. Existing damaged selections remain explicitly invalid until cleared and Applied; no silent document changes. New Set DO blocks choose an actually healthy channel; all-damaged status produces a visible blocker without insertion. Repeated refresh does not duplicate dirty callbacks.
- Normal status cells clear brushes with NoBrush; invalid QColor defaults were found to create black cell rails. This is covered by status-toggle regression and refreshed screenshots.
- Firmware masked FC16 accepts DO1–DO16, matching the existing single-coil address range. Zero masks, values outside mask, malformed requests and failed admission remain rejected. Watchdog, atomic commit, STOP priority and motion completion behavior are unchanged.

## Firmware evidence

Release `make.exe build CONFIG=Release` exited 0; map and test objects recompiled, signing/relocation/merge passed. All9 native C suites passed. The combined HEX checksum/parser verification includes every signed CM33-S, shifted CM33-NS and CM55 byte with zero mismatches. CM33-S/CM55 match the archived baseline; CM33-NS ends16bytes earlier, explicitly recorded rather than padded.

Firmware: `scara_configurable_do_20261015_app_combined.hex`, 1,060,141 bytes, SHA256 `62df60a5b0aaf7a748ca7684ba07165dc72ef296f48fe91302f6d3cbc4a8a80b`.

Manifest: `scara_configurable_do_build_verification_20261015.json`; build/native logs: `scara_configurable_do_release_build_20261015.log`, `scara_configurable_do_native_tests_20261015.log`.

## Integration checkpoints

First full attempt stopped during collection on a stale panel-constant test import. Subsequent full checkpoint:1424passed,3failed,1skipped; failures were fake-window fixtures missing the new explicit status field, which were corrected without a production fallback. The UI audit also identified the new-block default choosing from the static policy; this is corrected and tested. Neither failed checkpoint is delivery evidence.

Final frozen-source regression: **1431 passed, 1 skipped (88.16s)**, runner exit0, `tools/scara_studio/build_logs/do_status_final_20261015.log`. The existing loopback skip is an OS restriction. Refreshed EN/TH screenshots after the final NoBrush/QPainter fixes: `tmp/do_status_picker_clean_en.png`, `_th.png`, and `tmp/digital_io_status_final_en.png`, `_th.png`, each with JSON metadata. Six default healthy choices and all16 status rows fit at1280×800 with a300px Properties dock; no worker/connection/target command was created by captures.

The status dropdown affordance is painted as a native Qt vector. An offscreen popup viewport was not visible reliably, so its test covers the status selection signal path through `setCurrentIndex` and proves no I/O; native popup interaction remains unverified.

Independent source/firmware audit: **PASS_WITH_NOTES**, no blockers. Auditor verified the current HEX size/hash and current full-regression summary. UI evidence uses offline Qt; native DPI/installation and physical terminal behavior remain unverified.

## Built app artifacts

One archive-preserving build succeeded (`tools/scara_studio/build_logs/do_status_package_043_20261015.log`, `build_windows_20261015_132151.log`). All95 source hashes remained unchanged across packaging. Prior0.1.42 remains in `build_archives/deployment.previous_20261015_132151_36012_c5a209f3`.

- Installer: `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.43.exe`,30,994,194bytes, SHA256 `42DB1565874C2C4611806A7803E60D7CCB8693A27DCA13EE90BD00283419DEB5`.
- Standalone: `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`,18,105,344bytes, SHA256 `7786BEE33AF61A743C661702FE1295F0A51C7F316290B3A957C8C487426FC828`.
- Packaged isolated startup stayed alive12seconds with empty output, AMD64 GUI subsystem and32SVGs matching source. Records: `industrial_ui_043_artifacts_20261015.json`, `industrial_ui_043_packaged_smoke_20261015.json`, and paired source hash manifests. Final independent artifact audit found no blocking issues and verified current files against all95source hashes and both artifact hashes/sizes. Standalone mode requires the entire `.dist` folder; the installer includes it.

Use the new Studio and the supplied firmware together to restore previously blocked channels to Normal for group sequencing. The current defaults remain damaged; status is a user annotation, not terminal measurement or automatic health detection. The supported project programming command is recorded, not run, in `scara_configurable_do_build_verification_20261015.json` (`make.exe program CONFIG=Release`, loading project `build/app_combined.hex`). No firmware flash or installer execution was performed by this task.
