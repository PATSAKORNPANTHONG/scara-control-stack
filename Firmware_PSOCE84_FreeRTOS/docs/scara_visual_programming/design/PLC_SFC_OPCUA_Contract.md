# PLC SFC OPC UA contract — candidate V1

SOURCE only. This uses the existing standard OPC UA server with the existing
anonymous loopback restriction, not another TCP listener or a Modbus fallback.
Capability remains closed until integration, build and commissioning gates pass.

GVL `GVL_SCARA_OPCUA_SFC` contains six symbols: read-only InterfaceSignature
STRING(48) `SCARA_STUDIO_OPCUA_SFC_V1`, read/write Request WORD[192], CommitId
UDINT, Heartbeat WORD[4], StopId UDINT, and read-only Frame WORD[96]. Arrays are
zero-based. Resolve datatype aliases; scalar String does not require an
ArrayDimensions attribute, arrays require their exact one-dimensional lengths.

## Request

High WORD first for all multi-WORD integers; DINT uses two's complement. IEEE
CRC32 feeds all192 WORDs as high byte then low byte, zeroing WORDs38–39. Client
writes Request in full, then CommitId last. CommitId equals RequestId. Initialize
the next request from read CommitId +1 modulo UINT32, skipping zero. Server
accepts only delta1..0x7fffffff from its prior observed commit. Startup captures
retained CommitId without executing it; duplicate/out-of-order commits never run.
Unused fields and unused chunk padding must be zero.
Ordinary requests are strictly serialized: the client waits for matching terminal
resolution before committing another request. StopId is the independent exception.
The single ACK frame is not a multi-client reply queue; a concurrent request may
be rejected while the prior accepted operation continues. It must never complete
or cancel that prior operation by reusing the rejection result.

| WORDs | Field |
|---|---|
| 0,1 | magic0x5347, version1 |
| 2–3,4–5,6–7 | PLC boot, session, RequestId (session0 for ACQUIRE/RESET_CHART only) |
| 8,9 | operation, setup suboperation (SETUP only) |
| 10–11,12–13 | transfer ID (upload only), Run ID (RUN only) |
| 14–15,16–17 | image WORD count / image CRC (BEGIN only) |
| 18,19 | chunk offset/count (CHUNK only, count1..128) |
| 20,21,22–23 | setup axis mask, acceleration, timeout ms |
| 24–29,30–32 | setup three DINT targets, three UINT RPMs |
| 33 | reserved0 |
| 34–37 | ACQUIRE challenge UINT64 (ACQUIRE only) |
| 38–39 | request CRC |
| 40–55,56–57,58–59 | expected source SHA256/revision/image CRC (RUN only) |
| 60–63 | reserved0 |
| 64–191 | chunk data; unused words zero |

Operations:1ACQUIRE,2RELEASE,3BEGIN,4CHUNK,5COMMIT,6ABORT,7RUN,8RESET_CHART,
9SETUP. Setup suboperations use existing controller semantics:3ARM,4DISARM,
5ENABLE,6DISABLE,8RESET_FAULT,10HOME,11HOME_OFFSET,12READ_HOME_CONFIG. Reject
unsupported commands and setup during graph execution, pending action, upload
validation or STOP. RUN never implies ARM/Enable/Home or automatic setup.

SETUP field policy: ARM/DISARM require all setup payload fields zero.
ENABLE/DISABLE use mask1..7 and timeout1..600000, with zero targets/RPM/acceleration.
RESET_FAULT uses mask0 and the same timeout bound, other fields zero.
READ_HOME_CONFIG uses exactly mask1/2/4 and that timeout, other fields zero.
HOME/HOME_OFFSET use mask1..7, acceleration1..255, timeout1..600000 and selected
RPM1..3000 (unselected0). HOME targets are zero; HOME_OFFSET uses signed DINT
targets for selected axes, unselected targets zero.

BEGIN/CHUNK/COMMIT/ABORT use PLC_SFC_Image_Contract.md and one matching nonzero
transfer ID. RUN requires the committed image's full source SHA256, revision and
CRC to match, plus current session/boot and actual AUTO grant. Commit never starts
a run. Reset cannot clear UNKNOWN into motion. No automatic command retry.
RESET_CHART requires session0, no challenge, actual ownerNONE, admission fully
released and a resolved COMPLETE/FAULT state. It does not acquire or arm.

## Session and STOP

The PLC issues challenge `(boot <<32)|challenge_counter`. A valid ACQUIRE consumes
the challenge even if busy, preventing an old request from acquiring later.
Counters are nonzero and never wrap within a boot. PLC allocates a fresh session
counter for each accepted acquisition candidate, with exact boot/owner2/epoch
required before reporting SUCCEEDED. ACCEPTED is only queued admission. Exhausted
counters reject rather than reuse identities. Client matches boot, request,
operation and echoed challenge before adopting the assigned session.

Heartbeat WORDs0–1=session,2–3=token. Only a matching forward nonzero token refreshes
the1000ms lease; candidate lease starts at ACQUIRE receipt. Recovered heartbeat or
connection cannot resume a run. A new session starts disarmed with unknown enable
state; AUTO setup must establish its own correlated enable/reference evidence.
On acquisition the server captures the current heartbeat token as its baseline;
the client reads Heartbeat and starts with the next forward nonzero token. An
old retained token therefore cannot refresh the new candidate's lease.

StopId is a separate forward nonzero counter. Startup and duplicates do not
replay. A new explicit value bypasses request busy handling and uses the shared
confirmed STOP path. Successful write or echoed StopId is not STOP confirmation.

## Frame

Accept only equal nonzero even generation markers at2–3 and94–95. Match signature,
version and boot. A repeated generation never refreshes frame/source age. Copy
one coherent frame, never splice independent fields.

| WORDs | Field |
|---|---|
| 0,1,2–3 | magic0x5348, version1, generation start |
| 4–5,6–7 | boot, candidate/current session |
| 8–9,10,11,12 | acknowledged request, operation, result, reason |
| 13,14–15 | actual arbiter owner/epoch |
| 16,17,18–19,20–21,22 | chart state, Step index, Run, visit, Action index |
| 23,24–25 | flags, dispatch ID |
| 26–27,28–29,30–31,32–33 | committed revision/CRC/bank generation, received words |
| 34–37,38–41 | current ACQUIRE challenge, acknowledged challenge |
| 42,43,44 | enabled/enable-known/referenced masks |
| 45,46,47,48,49 | DI/chart/journal/setup reasons, setup state |
| 50–51,52,53,54–55 | PLC tick, DI image/quality/effective age |
| 56–57,58–61,62–63 | DI sequence, source boot64, acquisition tick |
| 64,65 | first eligible Transition/count |
| 66–81 |64 Transition state nibbles (lowest index in low nibble) |
| 82–83,84–85 | Step remaining ms / earliest open Transition remaining ms |
| 86–87,88–89,90,91 | command identity, expected STOP generation, STOP state, image validation reason |
| 92–93,94–95 | observed StopId, generation end |

Results:0idle,1accepted/pending,2succeeded,3rejected,4unknown/failed. Transition
states:0FALSE,1TRUE,2PENDING,3UNAVAILABLE,4EXPIRED,5INELIGIBLE. Flags:bit0 commissioned
chart capability,1session active,2armed,3controller enabled,4upload busy,5unresolved
STOP,6coherent pipeline evidence; remaining bits zero. These fields report
evidence; they do not authorize a client-side bypass.
