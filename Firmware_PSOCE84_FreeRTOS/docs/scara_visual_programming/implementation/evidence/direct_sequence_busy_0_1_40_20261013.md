# Direct Move Sequence busy ownership — 0.1.40 candidate

## User evidence

User reports Home ALL and captured count points, then Move Sequence fails:

```text
Captured local point Origin at J1 -54017, J2 187003, J3 649973 counts
Captured local point Origin at J1 -94229, J2 179577, J3 649972 counts
Direct PSoC sequence · failed · Sequence cycle 1 of 1. Direct service became busy during sequence STOP ALL Modbus exchange was confirmed and the Direct service disarmed. Physical terminal behavior remains unverified.
Controls disabled · FC04 keepalive released
```

This message originates from Studio panel `_on_drive_state`, not a firmware fault code. Current callback aborts any running sequence on busy=True, including its own legitimate MoveJ execution. Runner already maintains action tokens and correlated motion identities and waits for matching controller DONE. The callback must distinguish the pending sequence move from external activity rather than remove all busy protection. Home config/RTU/safety faults are separate issues and are not established by this log.

## Acceptance and ownership

- Executor: panel/runner and focused new busy-ownership tests. Senior: versions, evidence, integration and exclusive Windows build. Auditor: independent read-only actual-source review.
- Allow own XY(mask3)/Z(mask4) move busy before and after transport ACK with appropriate ownership/session checks. Preserve ACK versus DONE, wrong identity/session rejection, stale data handling, unexpected busy during DO/delay, fault/disconnect/timeout and STOP priority.
- Offline only; no target connection/write/motion or firmware change.

## Implemented and verified

- Runner `on_service_busy` permits only current XY/Z pending motion with a new matching CMD_MOVE_J/axis-mask/session identity. First pre-ACK busy identity is latched and must match ACK. After ACK the exact current ticket and unchanged session are required. Panel prioritizes disabled/fault/timeout/uncertain/disconnected and delegates other busy to ownership validation. Foreign busy still aborts with current block ID.
- OFFLINE_TESTED: new ownership and existing runner/panel focused tests64 passed in0.65s. Full regression `tools/scara_studio/build_logs/direct_sequence_busy_0_1_40_full_20261013.log`:1336 passed,1 skipped in42.37s. Existing loopback skipped on host bind policy WinError10013. Tests cover XY/Z pre/postACK busy, matchingDONE versus oldsequence, wrongcommand/mask/session/identity, retained oldticket after reconnect, DO/delay busy, and fault/disabled priorities.
- BUILD_VERIFIED: standalone `build_windows_20261013_221654.log` and installer `installer_sequence_busy_0_1_40_20261013.log` passed. Isolated offscreen packaged startup alive12s with empty stdout/stderr; AMD64 GUI PE8664/subsystem2; bundled calibration present; seven frozen source hashes unchanged.
- Installer `SCARAStudio-Setup-0.1.40.exe`:30,845,570bytes SHA256 `940155D5EEB5215C6C39C18180351F86194EF7371567570EB1811CE48A4D57B3`. Standalone17,414,656bytes SHA256 `329A6C173FD05ABA517D6EAAEEE7FFA8AFAE374C65C5592875B13C45CEC3BF43`.
- Independent Luna/xhigh read-only audit PASS_WITH_NOTES: no blocking findings; actual seven source hashes matched. Notes: focused-run result reported by Executor but no separate persisted focused log; full suite includes those tests. Panel routing uses a stub runner, with real runner behavior separately covered; end-to-end Qt signal-order test would add coverage. No installer execution or target operation. The specific Studio busy abort is fixed offline; actual robot motion and separate PSoC Home/RTU faults remain target-unverified.
