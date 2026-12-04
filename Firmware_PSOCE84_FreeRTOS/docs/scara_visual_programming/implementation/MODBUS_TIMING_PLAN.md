# Direct PSoC Modbus timing map — 2026-10-12

Status: source analysis and user-log evidence; no scheduling patch or target measurement performed. User requested the timing map before another incremental Home Config fix. Release remains 0.1.29.

## Current sequence

```mermaid
sequenceDiagram
    participant UI as Studio UI
    participant S as Studio worker / service
    participant W as W5500 / communication task
    participant G as Unit-100 register image
    participant M as Motion task / MKS RTU
    UI->>S: Read Home Config (selected axis)
    S->>W: FC16 CMD8 + sequence
    W->>G: Admit mailbox; refresh PLC activity
    W-->>S: FC16 response (not motion DONE)
    G->>M: CMD8 handled asynchronously
    M-->>G: Home config / correlated terminal state
    loop Poll until correlated DONE
        opt Prior lease needs renewal before FC04 and cached state is safe
            S->>W: FC06 HR48 (minimum spacing / deadline checked)
            W-->>S: FC06 echo
        end
        S->>W: FC04 IR0..120 (121 words)
        W->>G: Copy existing telemetry, no RTU read here
        W-->>S: FC04 response (251-byte ADU)
        S->>S: Validate map / fault / sequence / freshness
        S->>W: FC06 HR48 when legal/due
        W->>G: Admit valid write; renew 250 ms watchdog
        W-->>S: FC06 echo
    end
    S->>W: FC03 HR112..115 (4 words), if budget allows
    W->>G: Read existing Home Config masks
    W-->>S: FC03 response (17-byte ADU)
    S->>S: Validate masks/session/deadline; expose Home action
```

Studio serializes each complete request/response on one socket. Nominal worker period is 100 ms, not a guaranteed transaction deadline. Unarmed monitor reads FC04 then FC03 AO; armed monitoring reads one complete FC04 and leaves AO cached. UI rendering must not send commands or become a prerequisite for heartbeat dispatch.

The current implementation marks a pending Home Config read on the first matching DONE poll, then performs FC03 on the next fresh poll. Thus the diagram's post-DONE FC03 entails another FC04/heartbeat in the current code. CMD8 publication is FC16 HR96..111: 45 B request and 12 B response, with an 8 s terminal deadline. CMD8's asynchronous motor operation reads 19 RTU registers; it is complete before DONE. Config approval ages out after 10 s.

## Timing components to measure separately

| Stage | Evidence / required measurement |
|---|---|
| PC action queue / poll lateness | Worker scheduling lateness; measure action enqueue-to-dispatch too |
| PC send | Existing sendall duration; TCP_NODELAY currently absent |
| PC response header/body wait | Existing exchange timestamps, transaction ID, FC, size |
| Firmware task wake / socket service | RX-ready-to-service plus maximum communication-task gap |
| ADU parse / local register handler | Existing local slow timing events; no MKS transaction for FC03/04 image reads |
| SPI response staging / CR_SEND | Stage separately from SEND_OK |
| SEND_OK | Remote TCP ACK observation, not first-byte wire time |
| MKS RTU execution | Separate asynchronous CMD8/Home execution and terminal result timing |

Match PC/board records by socket/session, Unit ID, FC and transaction ID. Compare local intervals on each clock; do not subtract PC and MCU absolute timestamps without clock synchronization. Record distributions (p50/p95/p99/max), failures, dropped diagnostics and queue depth, not only averages.

## Packet and scheduling baseline

- FC04 121 words: request 12 B, response 251 B. FC03 4 words: request 12 B, response 17 B. FC06: request and response 12 B. Sizes exclude TCP/IP/Ethernet overhead.
- Raw 251-byte serialization at SPI 25 MHz is about 0.080 ms, excluding register transactions, driver overhead, chunking and waits. This lower bound cannot explain measured end-to-end RTT by itself.
- W5500 stages up to 60 payload bytes per SPI chunk; a 251 B image typically needs five payload writes plus setup/status operations. Socket mode is MR_TCP without the ND option.
- Firmware priorities: supervisor 6 (1 ms), field I/O 5, communication 4, datalog 4, timing logger 3. Tick resolution 1 ms. Communication performs bounded work bursts and waits on notification/1 ms while SPI is busy. Same-priority datalog competition is a measurement candidate, not a proven cause.
- Valid admitted Unit-100 writes refresh firmware activity before echo. Reads do not renew the output watchdog. Studio conservatively budgets from request start; firmware expires from write admission at age >=250 ms. These are different reference points.
- RTU runs in the communication task with one bus owner. At 38,400 baud its interframe guard rounds to 2 ms and its response deadline is 50 ms from request start. UART physical-TX completion can synchronously wait up to 2 ms; supervisor/field tasks can preempt it. Unit-100 FC03/04 remains a local RAM path. CMD8 execution latency is therefore separate from its FC16 TCP echo.
- SPI permits one asynchronous transfer at a time; completion is consumed when communication wakes. Map mutex protects short RAM operations, not hardware waits. Safety expiry takes priority over normal RTU work.

## Confirmed Home Config budget issue

Current poll completes FC04, sends/waits for HR48, then reads Home Config via FC03. The FC03 budget also subtracts another FC04 estimate. That can reserve a read that need not occur before the next pre-poll heartbeat. Refusal diagnostics are formatted after cleanup clears timing fields, producing misleading `unavailable` values.

Latest reported 73 ms is a learned guarded HR48 response budget, not an FC03 measurement and not necessarily the latest RTT. The log does not retain the actual FC04/elapsed values needed to reconstruct the exact failed window.

## Proposed optimization order

1. Preserve pre-cleanup timing/error context; establish matching transaction traces and baseline before/after.
2. One service-owned deadline schedule: STOP first, then due heartbeat, motion/control commands, required readback, then telemetry. Preserve sequential socket transactions and command correlation; never replay an uncertain motion write.
3. Budget each transaction against the current lease, reserving the legal next heartbeat response and jitter. Use the recent validated motion image for permitted pre-poll renewal; avoid charging a completed FC04 twice. Bound Home FC03 by both lease and command deadline; do not increase the 250 ms watchdog.
   The next nominal poll can start less than 100 ms after the last HR48 request. Do not assume FC03 always consumes that spacing. A deadline scheduler must wait safely to the legal heartbeat time when needed, or refuse a transaction whose read+next response cannot fit. Test both early-next-poll and due-pre-poll cases; no early heartbeat or expired-lease renewal.
4. Test TCP_NODELAY on the PC and documented W5500 no-delayed-ACK behavior separately; do not assume either explains current latency. Preserve complete-ADU parsing and same-socket response order.
5. Keep full 121-word FC04 telemetry initially. Move optional/configuration reads to explicitly scheduled slots; only split telemetry later if measured costs justify it, retaining per-source freshness/quality.
6. Change RTOS only if traces show task-ready delay or long communication-service gaps. First remove blocking paths / shorten bounded work / isolate logging. Change datalog priority or communication wake strategy only with measured benefit and starvation/STOP/watchdog checks. No blanket priority or polling-frequency increase.

## Acceptance and evidence

Offline cases: measured variable RTT, scheduling jitter, FC03 crossing its deadline, heartbeat spacing, command timeout/STOP, stale/fault data, short/mismatched responses, reconnect and uncertain writes. Target evidence afterward: sustained armed telemetry and Home Config reads with no lease expiry, correlated CMD8 readback, plus intentional disconnect proving SAFE still occurs. Physical Home remains a separate authorized motion test.

References: [Modbus TCP implementation guide, TCP_NODELAY and timeout management](https://www.modbus.org/file/secure/messagingimplementationguide.pdf); [FreeRTOS periodic task timing](https://freertos.org/Documentation/02-Kernel/04-API-references/02-Task-control/02-vTaskDelayUntil). Modbus defines no universal response-time requirement; choose budgets from this device's measured latency and application deadlines.

## Approved implementation contract (candidate, not target verified)

User subsequently authorizes implementation of nonblocking transactions combined with FC04 keepalive. Shared interface frozen before consumer edits:

- Firmware capability: IR81 bit5, preserving all existing bits and 121-word layout. HR95 was unassigned; exact Unit100 FC06 HR95=0x4B41 explicitly arms connection-bound FC04 keepalive, 0x4B44 disarms. Other write shapes must not implicitly arm. Active ownership cannot be stolen by another connection. Session/socket generation and close/SAFE clear binding. Among reads, only full FC04 IR0/count121 may renew that owner's live lease; valid owner writes retain existing renewal semantics. Another monitor or nonowner HR48 cannot renew it. Expired reads do not revive SAFE. Legacy HR48 behavior remains before direct ownership and after clean KD release. An unexpected direct-owner close sets a re-arm barrier: explicit KA may recover after SAFE is installed, or explicit KD from a new connection may release the barrier after SAFE is fully applied without refreshing activity or clearing SAFE. No automatic KD on Connect; the user explicitly Disarms/releases before returning to legacy control.
- Studio uses capability detection and explicit KA echo; uncertain handshake closes rather than silently falling back. Old firmware uses HR48. Successful full FC04 uses a conservative host request-start lease and must arrive before the prior lease expires. No increase beyond250ms.
- Transport adds begin_exchange / pump_exchange with one pending TID, complete MBAP/PDU validation, partial send/receive and absolute deadline, plus readiness and file-descriptor information. Existing synchronous clients remain compatible. Direct GUI uses continuations and socket readiness/deadline events; no blocking network calls in its command/poll paths and no automatic replay.
- PC TCP_NODELAY; W5500 ND bit for Modbus sockets only. Preserve SEND_OK state and per-socket response order; do not claim ND removes every RTT delay. No RTOS priority change presently justified.
- Armed connection-owned FC04 mode starts the next full-map read at response completion, with queued actions taking priority. One outstanding ADU prevents overlapping requests; pending socket readiness/deadlines prevent CPU polling. Unarmed monitoring and legacy HR48 retain the nominal 100 ms schedule. UI snapshot redraw is throttled to 100 ms without changing source acquisition timestamps. This is a candidate cadence, not a target request-rate or latency guarantee.
- Owners: transport Executor (modbus.py/tests); direct runtime Executor (service/panel/tests); firmware lease Executor (server/app/map/tests); W5500 Executor (manager/scheduler test); Senior integration/manifests/build/docs; independent Auditor after integration. All source preparation and tests offline; no flash/download/live commands authorized or performed.

## Disarm monitor correction (0.1.31 candidate)

- Exact accepted owner KD marks only that socket generation as a released monitor. Arbitrary legacy KD does not mark it. SAFE still occurs at250ms and applies outputs; other clients close as before.
- At SAFE entry, the candidate survives only if buffered/FIFO frames are complete local FC03/FC04 or exact KD, no opaque bridge work exists, and no staged/in-flight pre-SAFE read response can be delivered afterward. Partial or ambiguous boundary traffic closes the stream. Only an exact KD echo may remain in TX.
- After SAFE is fully applied, ordinary read fragments reassemble using TCP framing. Complete local FC03/FC04 and KD are non-renewing. Every ordinary write/other unit or function is rejected by closing that retained stream.
- Explicit exact KA after the completed SAFE boundary may recover through the existing admission path and bind a new owner on the same marked generation. A pre-boundary queued KA cannot survive. Failed admission preserves SAFE and the marker; successful admission clears retention. Reads never rearm, no automatic KA/replay is introduced, and250ms remains unchanged.
- Home UI composes existing CMD8/DONE/FC03/CMD10 operations like the reference HMI; no register remapping, drive homing speed rewrite or weakening of configuration/freshness gates.
