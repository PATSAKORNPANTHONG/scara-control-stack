# LAN relay SEND flag preflight candidate

The 2026-11-07 COM3 trace shows socket 4 closing on `SEND_TIMEOUT` with
`Sn_IR=0x1d` ten milliseconds after CR_SEND. This observation does not prove
whether a latched interrupt or an actual network failure caused the event.

The relay socket now reads Sn_IR before staging each send. A pre-existing
TIMEOUT closes the connection, while a SEND_OK without TIMEOUT is cleared with
its own W1C bit; unrelated flags are preserved. Post-SEND TIMEOUT still takes
priority over SEND_OK. Modbus sockets retain their existing send path. The
pre-send TIMEOUT diagnostic includes the IR value, an invalid SEND age (-1),
and zero deadline fields. Existing safe recovery and output-unknown behavior
remain in force.

Evidence: native w5500_scheduler, lan_relay and relay_admission suites passed;
`make build CONFIG=Release` passed with ModusToolbox. Candidate image:
`build_archives/relay_presend_flag_candidate_final_20261107/app_combined.hex`,
SHA256 `D8116D2453FBF419F77EBC7EF4232403F0A6E09FE64A347A6F7DBD430BB78486`.
No board flash or target test was performed. This candidate may detect and
fail closed on a pre-existing timeout; it does not establish that all relay
disconnects are fixed. Compare pre-send and post-send diagnostics on target.

## 2026-11-08: double-send candidate

Changed-channel ON/OFF frames are sent twice sequentially after the first
transport completes, provided the desired channel value is still current and
CLOSE ALL has not been requested. Disconnect/new generation clears pending
state. Bootstrap CLOSE ALL and periodic refresh remain single sends. A timeout
still closes the socket; this is not retry after an uncertain SEND, not contact
feedback, and does not claim to fix SEND_TIMEOUT. Native lan_relay and
relay_admission suites passed; Release all-core build passed. Candidate:
`build_archives/relay_double_send_candidate_20261108/app_combined.hex`, SHA256
`E861D7D583375F7792A3349003A868CB93718BC3951D872A0112C3EAA3E7AA93`.
No flash or physical verification. Independent source audit PASS_WITH_NOTES;
its STOP-during-in-flight-duplicate test coverage note was addressed and both
native suites passed again. Only test sources changed after the Release build.

## 2026-11-08: Studio operator-confirmed recovery candidate

Standalone Direct Sequence holds the current DO for up to 120 seconds only
when the exact fresh IR81.7 unsynchronized guard rejects it before Modbus
dispatch. The same session must remain armed and fresh; the operator must
explicitly inspect the workpiece and confirm before a single requeue. STOP,
session loss, timeout, stale/ambiguous errors and hosted SFC do not replay.
IR81.7 and write acknowledgments do not establish physical contact or payload
state; previously requested outputs are cleared by relay reconnect. No
automatic three-attempt replay of uncertain W5500 SENDs was implemented.
Focused integrated Studio tests: 154 passed offline. Independent source audit:
PASS_WITH_NOTES; physical integration unverified. Full offline regression was
interrupted during a stalled OPC UA SDK test after unrelated failures, including
signed feedback tests asserting a 500 ms threshold against the current 700 ms.
