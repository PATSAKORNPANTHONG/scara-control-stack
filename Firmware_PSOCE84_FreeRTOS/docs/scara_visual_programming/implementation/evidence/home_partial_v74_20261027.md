# Partial Home+Offset and stale feedback on v74 — 2026-10-27

## User report

During OP17 all-axis Home+Offset the user reports that motion stopped after
one axis appeared to reach Home. Request 3 was rejected for stale feedback;
request 5 later reported stale feedback with sampled raw accepted sequence 7,
state 2 and command 10, while controller sequence was 8. Request 7 reported
reason 6 with raw accepted sequence 16, state 3 and command 10 while controller
sequence was 18. These are snapshots at result publication. The raw sequence is
not sufficient by itself to associate CMD10 with a particular Studio request.

For request 5 the post-result frame had gateway age 110 ms, IR120 49 ms,
status ages 11/57/34 ms and online mask 7. These are not a latched record of
the earlier scan that triggered rejection, and cannot prove which feedback
check failed. User reported both CODESYS device Status indicators green.

Read-only Windows TCP observations showed PLC runtime PID 15564 talking to
192.168.1.100:502: one Established, one SynSent and an older FinWait2; later
one Established and one SynSent with different local port numbers. These show
connection transitions, but do not by themselves identify command versus
telemetry device or prove a connection caused the reported Home abort. A single
read-only OPC UA connection attempt timed out before a frame was acquired. No
control request, motion, PLC download, flash or serial port access was made.

## Source findings and limits

The v74 PLC computes `PositionFeedbackAgeMs` from the last accepted IR120
sample using a conservative 250 ms receipt allowance. It accepts another
sample only when the 100 ms IR58 counter changes, then ages it every PLC
scan. A source age of 49 ms starts at a derived age of 299 ms and exceeds the
500 ms gate after more than 201 ms without an accepted update. The UI raw
age is not the PLC-derived age. This mechanism is a plausible reason-3
source, not proof of the value at the actual failure scan.

During OP17, controller checks selected-axis status ages, online mask, and
derived position age in every active Home phase. Failure queues a STOP,
clears the phase and reports reason 3; loss of permission reports reason 5.
The bridge independently reports reason 3 on its own raw receipt-age or
reset-detection paths. v74 also rejects actions when the command transport
is not ready, using existing reason 6. Reason 6 can have other causes; no
single source condition is established for request 7. Neither an emitted
STOP intent nor green device status after the event confirms physical STOP.

Do not change the 500 ms safety limit, the 250 ms conservative allowance,
or the watchdog on this evidence. A telemetry cycle candidate of 50 ms may
reduce Ethernet scheduling delay but cannot improve the underlying RS-485
sensor update or guarantee a result. Baseline cycle must first be read back
from CODESYS; v74 export/report does not record its exact configured period.

## Serial log captured during user test

`C:/Users/Acer/.codex/attachments/6c4fc2e1-d107-46f9-8df2-2f3c47731cf5/Pasted text.txt`
contains motion trace and watchdog events. Seq 56 CMD10 was requested at
43834 ms; the trace shows each axis in SEEK, and axis 1 reports active Home
limit at 44236 ms. At 44432 ms the PLC watchdog expired at 250 ms since the
last accepted lease-renewing activity (44182 ms), and SAFE closed Modbus
sockets. The same trace shows HOME_INTERRUPTED/stop-requested at 44708 ms.
Seq 66 CMD10 was requested at 56851 ms; watchdog expired at 57102 ms, with
last lease activity 56852 ms, followed by HOME_INTERRUPTED at 57379 ms.
Serial traces are emitted in batches: use their embedded ms values rather
than text order to compare. Neither trace demonstrates completed offset.

These are direct evidence of watchdog expiration and SAFE disconnect
during both recorded Home attempts; the separate PLC feedback-stale reason
may be a consequence or an additional condition and is not yet isolated.
The aggregate `MODBUS-TCP rx=28/s` includes reads and is not a lease rate;
the last denial and counters are cumulative. Establish why qualifying
write/lease renewal pauses before modifying any safety threshold. v74 does
not implement a dedicated primary-socket KA/FC04 lease handshake. Source
supports that approach only when the same socket is explicitly armed;
its load, acknowledgement, fail-closed reconnect and cross-session safety
must be designed and checked before use.

## Next evidence

Obtain serial log covering the active event (W5500, MODBUS-TCP, admission,
and HOME/STOP/FAULT if present), plus exact current Status of both command
and telemetry devices. To distinguish controller from bridge rejection,
capture/latch `PLC_PRG.PositionFeedbackAgeMs`, IR58, IR120, the selected-axis
status ages, command channel ready/error, controller HomePhase and its
action state/reason at the first fault scan. Values viewed only after the
result may have refreshed. Preserve event identities and existing safety
gates. Existing OPC UA Frame 156/157 are reserved; do not repurpose them.
