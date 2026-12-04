# Direct Home config/freshness wait — 0.1.37 candidate

Fixes two reproduced offline failures from the user's0.1.36 log: service rejected matching CMD8 DONE because source encoder/status age crossed500ms; panel snapshot/timer canceled the config flow for the same temporary staleness. No target operation performed.

Service now validates fresh FC04 mailbox, session/sequence/axis/command/DONE/no fault and config age before FC03. Source-age checks remain mandatory at CMD10 dispatch. UI keeps context/fresh fault/offline/input checks while config is busy, then waits at most1s for fresh feedback after config DONE+idle. Confirmation and motion still require fresh feedback, and modal return rechecks conditions.

Focused tests: delayed sync/async config regression2 passed; existing service166 passed; UI owned13 passed and existing Home subset6 passed (copy follow-up8 passed). Final full regression1286 passed,1 skipped in41.52s, `tools/scara_studio/build_logs/home_config_wait_0_1_37_final_20261013.log`; independent Luna/xhigh Auditor PASS_WITH_NOTES. Build pending.250ms watchdog and STOP unchanged. Separate user link-down (~366ms) and timeout-stop lease expiry are not claimed fixed by this change.

Firmware inspection is read-only: normal CMD8 one19-register RTU read, response timeout50ms and subsequent poll eligibility2ms. A conditional RTU-busy DISPATCHING stall and lower-priority queued logger delay exist but are not confirmed causes for these runs. No firmware source change required for reproduced Studio failures.

## Delivered build evidence

- Standalone build passed: `tools/scara_studio/build_logs/build_windows_20261013_173655.log`; installer passed: `installer_home_config_wait_0_1_37_20261013.log`. Previous deployment preserved at `build_archives/deployment.previous_20261013_173654_5428_45117bba`.
- Installer30,813,504bytes SHA256 `C5934D773278D49DF86E2C1B16433F7FF127464C7DF35CB1EC42C22D20BD373C`; executable17,248,256bytes SHA256 `083C57B499EB505DB967C177B997814238995E948C90858D841D4079788C41C0`, AMD64 GUI PE.
- Six prebuild source hashes unchanged; bundled calibration matches source hash `418BE3DDA673F503D30D6AEB1AD44A471C73BAFC7F380051DA81311DF8751D8F`.
- Isolated hidden/offscreen standalone startup alive12s; stdout/stderr empty (`tmp/home037_packaged_smoke/`). Only owned smoke process stopped. Installer not executed; Home/keepalive/physical motion not target verified.
- SOURCE/OFFLINE_TESTED/BUILD_VERIFIED/ARTIFACT_VERIFIED. Not TARGET_VERIFIED. No firmware build/flash or live command performed.
