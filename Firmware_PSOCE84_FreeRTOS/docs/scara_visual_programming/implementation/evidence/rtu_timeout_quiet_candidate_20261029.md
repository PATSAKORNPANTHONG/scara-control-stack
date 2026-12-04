# RTU timeout quiet candidate — 2026-10-29

After a failed RTU transaction, re-anchor the quiet interval at the next scheduler tick in both normal cancellation and safety-owned failure. The quiet state continues draining late bytes and restarts its silence timer on receipt; STOP preemption remains intact. This does not guarantee isolation from a response arriving after the bounded quiet interval, nor explain corrupted initial bytes.

The focused regression failed before the change and passed after it. Native suites `rtu_timing`, `rtu`, and `streams` passed. `make -j2 build CONFIG=Release` exited 0. Artifact: `rtu_timeout_quiet_candidate_20261029.hex`, SHA-256 `6CBB31BB191699E1CE33F1AB798230B05F8606AAC094F23FC65F4DBF73EF5AFB`.

Offline evidence only. No flash, target readback, or physical motion. Existing W5500 scheduler test failure remains unresolved. This candidate is not a complete fix for observed stale feedback or malformed RTU frames.

Follow-up audit found that cancellation during a TCP broadcast guard or completed broadcast could strand the bridge. A second candidate handles both through re-anchored quiet; regression covers both states and tick rollover. The three focused suites passed again, Release build exited 0, and independent source audit was PASS_WITH_NOTES (broadcast cancellation trace does not yet explicitly record CANCELLED). The newer artifact is `rtu_quiet_broadcast_candidate_20261029.hex`, SHA-256 `6CF4407369D01D26001F1A4957AC7BEA822943943795F40324BCD3AB17E51CB4`; it supersedes the first candidate for offline evaluation. Target and W5500 limitations still apply.
