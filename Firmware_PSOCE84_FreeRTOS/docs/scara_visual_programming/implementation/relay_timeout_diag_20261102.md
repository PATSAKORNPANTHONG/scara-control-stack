# LAN relay timeout diagnostics — 2026-11-02

- Scope: diagnostic candidate for relay socket timeout; no intended changes to watchdog, admission, retry, or relay safety state machine.
- Owner: coordinator; manager instrumentation: relay_diag; independent review: relay_audit_v2 PASS_WITH_NOTES.
- Evidence: Release build passed, `build_artifacts/relay_timeout_diag_20261102/build_final.log`; native `lan_relay` and `relay_admission` passed. Existing `w5500_scheduler` suite fails at test_w5500_scheduler.c:696, matching the previously documented baseline failure; timeout record mapping is not covered by a new focused runtime assertion.
- Candidate: `build_artifacts/relay_timeout_diag_20261102/candidate.hex`, SHA-256 `44CF3760B0DD901A629CBAE3C43C9FE7A016C045CE22A48C33875D3B4DC72933`. Pre-build baseline `before.hex`, SHA-256 `80D76D323D92D8710C50613B7040F0349A799ED2C701173EC862A5C8700589C3`.
- Output: `[LAN-RELAY-TIMEOUT]` records observed tick, event, generation, software state/action, cached flags, TX progress, deadline and IR validity/value. Cached state is not a new hardware read; `ir_valid=0` means no completed IR sample. No command bytes are captured. Queue overflow may drop a record; check `timing_diag_dropped`.
- Next: user may flash and collect serial output through a recurrence. TARGET_UNVERIFIED; no flashing or robot/relay commands were performed by this task.
