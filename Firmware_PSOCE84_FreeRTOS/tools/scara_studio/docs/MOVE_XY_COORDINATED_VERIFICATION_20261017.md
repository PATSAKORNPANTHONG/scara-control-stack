# Direct Move XY nominal coordinated arrival — 2026-10-17

## Change and evidence level

SOURCE / OFFLINE_TESTED. Direct `move_counts` now calculates RPMs from fresh actual encoder counts to the final absolute targets, using the distance-proportional algorithm from `tools/psoc_mks_modbus_tcp_gui.py::plan_coordinated_speeds`. Both synchronous and asynchronous services populate existing HR109..111. No firmware change is required. Example: selected J1/J2 distances 10000/5000 counts at master RPM100 produce RPM100/50.

The requested axis mask, target counts, acceleration, timeout, session/sequence identity and ACK/DONE handling remain intact. At/below 64 counts, an axis retains a valid master RPM and remains selected; even an all-within-tolerance move still follows the existing mailbox and correlated terminal-completion path. Move Z skips multi-axis planning. Saved Teach encoder counts are not compensated again.

This is nominal travel-time matching with the same encoder-count/revolution assumption as the legacy application. Integer RPM resolution, each drive's acceleration/deceleration and sequential RS-485 dispatch can produce a physical arrival difference. No simultaneous-start, exact simultaneous-arrival or Cartesian interpolation claim is made.

## Focused verification

Working directory: `D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS`.

Project Python: `tmp/scara_studio_venv/Scripts/python.exe`; `QT_QPA_PLATFORM=offscreen`.

```powershell
& .\tmp\scara_studio_venv\Scripts\python.exe -m pytest `
  -c tools/scara_studio/pyproject.toml `
  tools/scara_studio/tests/test_direct_coordinated_move.py `
  tools/scara_studio/tests/test_direct_sequence_service.py `
  tools/scara_studio/tests/test_direct_psoc_runner.py `
  tools/scara_studio/tests/test_simple_direct_panel_dispatch.py `
  --basetemp tmp/<unique-directory> -q
```

Actual final result: **70 passed in 0.73 s**. Output: application-root `tmp/move_xy_focused_final_20261017.log`. Coverage includes sync/async FC16 payloads and post-echo identity, signed/reverse/equal-distance movement, 64/65-count boundary, signed32 extremes, unchanged targets/mask, Z-only behavior, stale feedback, partial enable refusal and correlated DONE rather than transport-only completion.

Independent Luna/xhigh Auditor reviewed actual source, tests and firmware consumption: **PASS_WITH_NOTES**, no blocking scoped correctness/safety/protocol findings. Auditor did not independently execute hardware operations or verify the Senior's temporary-directory regression logs.

## Broader regression limitations

- Unmodified full `run_tests.ps1 -q` stops during collection because `test_home_offset_all.py` imports removed `HOME_CONFIG_BASE_HR`; the implemented map-v7 Home path uses FC04 cache.
- A complete run excluding that collection-blocking module returned **1520 passed, 7 failed, 1 skipped in 82.34 s**. It collected the signed-target assertion before the test Executor updated the expected equal-speed tuple; that assertion subsequently passes with the correct `(20, 50, 50)` expectation. The new test file was not yet collected in this initial run. Log: application-root `tmp/move_xy_regression_20261017.log`.
- The six other failures were reproduced in isolation with `_apply_coordinated_move_speeds` replaced by a no-op in memory, restoring the previous equal-RPM publication behavior without editing production source. Result: **6 failed in 0.68 s**. These concern two older FC03 Home timing expectations, a DO hardware-status UI expectation, a missing `struct` import in a Home test, an old snapshot-only event-count expectation after diagnostics were added, and a test treating supported map7 as unsupported. Log: application-root `tmp/move_xy_baseline_failures_20261017.log`.
- A full remainder rerun after the new tests were saved stopped at 88% with `Windows fatal exception: access violation` during `psoc_direct_panel.py:910` widget creation in `test_simple_direct_panel_dispatch.py:36`. No full-pass result is claimed. That entire panel dispatch module passes in the final isolated 70-test run. Log: application-root `tmp/move_xy_regression_final_20261017.log`.

No unrelated tests or runtime behavior were altered to conceal these results. The implementation/test phase performed no build or target operations. Physical J1/J2 arrival timing is TARGET_UNVERIFIED.

## Requested application package

Subsequent user authorization: build the application. Candidate version synchronized to **0.1.50** in the five existing version sources. Post-version verification: **70 motion/service/runner/panel tests passed in 2.46 s**, and **12 packaging/runtime tests passed in 3.49 s**. Standalone and installer builds succeeded; AMD64 payload, artifact sizes/hashes and isolated 12-second packaged startup are recorded in `../PACKAGING.md` (0.1.50 entry). The installer was not executed, and no firmware build/flash or hardware operation occurred. Broader regression limitations above remain applicable.
