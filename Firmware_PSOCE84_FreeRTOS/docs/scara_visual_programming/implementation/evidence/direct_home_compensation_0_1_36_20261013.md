# Direct Home and legacy compensation — 0.1.36 candidate

## Request and source baseline

User reports DO Sequence works, but clicking manual Direct Home + Offset produces no visible action. User also requests per-axis offset and compensation parity with `tools/psoc_mks_modbus_tcp_gui.py` and its saved calibration.

The saved `tools/scara_kinematics.json` is the calibration source for this candidate: offsets J1=-54000, J2=187000, J3=650000 counts; coupling enabled, J1 reference delta=-123060 and J2 compensation delta=-21000 counts. Saved J1/J2 count signs are -1. These values differ from the legacy GUI's initial defaults; the saved values take precedence.

## Reproduced UI issue

The worker can emit matching Home Config DONE before publishing service idle. The panel attempted confirmation while its previous busy flag remained true, canceled the flow, and never resumed it. The regression reproduced this before the fix. The continuation now waits for the action callback and idle, rechecks the same axis/session/sequence and fresh safety data, then requests explicit confirmation. A second regression reproduced duplicate modal prompts; the flow now enters confirming before opening the modal and ignores duplicate config ACKs.

Home stages and blocked/cancel reasons are written to the Event Log. No target trace is claimed: this reproduced failure cancels before CMD10 is sent. Firmware trace coverage was inspected read-only; no firmware change is required to address this UI race.

## Implemented calibration behavior

- Immutable bundled calibration copies the saved legacy JSON. Each axis gets its own initial Home target and retains target/offset-RPM edits when switching axes. Stored drive HmSpeed remains unchanged; offset RPM applies to the offset move.
- Both J1/J2 must receive correlated HOME OFFSET DONE in the current session before J1 Jog applies `round(delta_J1 * -21000 / -123060)` to J2. Both affected axes must be fresh, online, stopped and command-confirmed enabled. Referenced target soft limits follow the saved legacy count/angle equations; Z Home offset is bounded by its saved count limits.
- ACK does not create a reference. STOP, timeout, fault, stale feedback, disconnect/session change and calibration replacement invalidate reference state. Calibration cannot be replaced while armed/busy. Raw encoder Teach/Sequence `move_counts` targets are not compensated again.
- Drives has one outer vertical scroll area when content exceeds the viewport. Connection/Arm/STOP remain fixed. Home counts/RPM are at least36 logical px; full-window tests check non-overlap and scroll-to-button accessibility. Calibration and status details are available in tooltips. Screenshots1280x800 and1920x1080 are offline evidence, not native DPI or target verification.

## Verification

- Initial focused UI result: 66 passed after the callback-order and modal fixes.
- Earlier full regression:1253 passed,1 skipped before the modal regression was added. An initial full run exposed an unrelated queued Qt signal test race; the test now waits for signal delivery while retaining the exact error assertion.
- Final compensation suite19 passed; existing Direct service166 passed; UI/Home73 passed. Prescribed integrated regression **1280 passed,1 skipped in37.99s**, `tools/scara_studio/build_logs/direct_home_compensation_0_1_36_final_20261013.log`.
- Independent Luna/xhigh Auditor **PASS_WITH_NOTES** at source/offline level. Standalone build in progress; version0.1.35 deployment archived at `tools/scara_studio/build_archives/deployment.previous_20261013_151752_33588_996548bc`. Eight source hashes captured before build in `direct_home_sources_before_build_20261013.json`.
- No live connection, output write, Arm, Home, Jog, flash or installation was performed.

## Packaging completed

The first standalone attempt failed writing the user Nuitka DLL dependency cache (`build_windows_20261013_151752.log`). Retry used a workspace dependency cache; actual standalone verification passed (`build_windows_20261013_170737.log`). Installer compilation passed (`installer_direct_home_0_1_36_20261013.log`). Earlier in-progress statements above describe the pre-build checkpoint.

- Installer30,811,252bytes; SHA256 `5C7651A89D2D3B4DCD756B4BC0ED18662B7DCDD92646AA4C05076DF7EE81AA07`.
- Standalone17,241,088bytes; SHA256 `F26D90B2D77513A9B48785DF323D3A5AD6407A5D177F08335B7E5E549B38FB31`; PE machine0x8664, GUI subsystem2.
- Eight pre-build source hashes unchanged. Bundled calibration SHA256 `418BE3DDA673F503D30D6AEB1AD44A471C73BAFC7F380051DA81311DF8751D8F` matches source.
- Hidden/offscreen startup with isolated settings and unrelated working directory remained alive12seconds; stdout/stderr empty (`tmp/home036_packaged_smoke/`). Only the owned smoke process was stopped.
- Evidence: SOURCE/OFFLINE_TESTED/BUILD_VERIFIED/ARTIFACT_VERIFIED. Actual Home, compensation, native DPI and clean-host installation remain unverified. No firmware update needed for this UI/service fix.
