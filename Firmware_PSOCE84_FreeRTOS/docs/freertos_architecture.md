# Firmware_PSOCE84 FreeRTOS architecture

Latest logic-loop revision: 2026-09-05. See
[Logic-loop review and regression evidence](rtos_logic_loop_review.md) for the
current TCP admission/response isolation, elapsed-time policy and bench gates.

## Scope

This project is a FreeRTOS transformation of `Firmware_PSOCE84`. The original
project remains separate and unchanged at:

`D:\Senoir_Project\Firmware\Firmware_PSOCE84`

The FreeRTOS project is located at:

`D:\Senoir_Project\Firmware\Firmware_PSOCE84_FreeRTOS`

The peripheral configuration, pin routing, Modbus map, W5500 protocol, I2C
device codecs and RS-485 protocol behavior were copied from the validated
baseline. Only the CM33 execution and synchronization model was changed.

## FreeRTOS version and configuration

- Infineon/Cypress FreeRTOS kernel: `release-v10.6.202`
- Kernel tick: 1 kHz
- Preemptive scheduling: enabled
- Tickless idle: disabled for deterministic Gateway V1 timing
- Stack overflow checking: level 2
- Application tasks: statically allocated
- Infineon abstraction-rtos dependencies may allocate from the C library heap
  through FreeRTOS `heap_3`; the four gateway application tasks remain static

FreeRTOS owns `SysTick_Handler`; application code must not call
`Cy_SysTick_Init()` in the normal FreeRTOS image.

## Task topology

```text
                    FreeRTOS 1 kHz tick
                            |
                  +---------v----------+
                  | Supervisor task    | priority 6
                  | age, timeout, safe |
                  | watchdog qualify   |
                  +----+-----------+---+
                       |           |
             safe request           safe request
                       |           |
             +---------v--+    +---v----------------+
             | Field I/O  |    | Communication      |
             | priority 5 |    | priority 4         |
             | I2C/TCPWM  |    | W5500/TCP/RS-485  |
             +------------+    +--------------------+
```

| Task | Priority | Static stack | Responsibility |
|---|---:|---:|---|
| supervisor | 6 | 512 words | 1 ms age counters, PLC timeout, safe-state request, watchdog qualification |
| field_io | 5 | 768 words | Sole owner of field I2C state machine and TCPWM pulse commits |
| communication | 4 | 1536 words | Sole owner of W5500 manager, Modbus TCP server and Modbus RTU bridge |
| cm55_log_tx | 3 | 768 words | Coherent RAM snapshot to CM55 every 10 ms; drops rather than blocks |

The field task is event-driven. SCB5 completion raises an interrupt and sends
a direct-to-task notification. The task then advances a bounded number of
state-machine steps so consecutive transfers are not rounded up to a full
FreeRTOS tick. Millisecond delays remain bounded by the 1 kHz kernel tick.

Housekeeping is rate-limited to once per millisecond even if several I2C state
transitions complete inside that millisecond. I2C completion bursts therefore
do not repeatedly lock the Modbus map or poll the same TCPWM command image.

## Shared data and synchronization

The Modbus I/O map is shared by the field, communication and supervisor tasks.
A statically allocated FreeRTOS mutex protects complete reads/writes, including
32-bit values stored in two Modbus registers. This prevents CODESYS from seeing
a high word from one sample and a low word from another sample.

Sample publication is batched under one mutex: an AI raw value, calibrated
engineering value, status and age are published together; INA226 current and
its status/age are also published together. All three pulse channels are read
as one committed snapshot instead of taking three separate locks.

## Lean multi-rate field schedule

The scheduler preserves the fast signals and removes transactions that do not
create new information:

| Signal/work | Target cadence | Accuracy/latency policy |
|---|---:|---|
| MCP23017 DI image | 10 ms / 100 Hz | Read every field scan |
| ADS1015 AI1..AI4 | each 10 ms / 100 Hz | Single-shot conversion; conversion-ready is still checked before data is accepted |
| INA226 current CH1..CH3 | each 10 ms / 100 Hz | Matches the approximately 8.8 ms internal fresh-conversion interval from 4x averaging and 1.1 ms shunt+bus conversions |
| INA226 VBUS/power/mask | 50 ms / 20 Hz | Coherent auxiliary snapshot; current cadence is unaffected |
| MCP23017 DO | on change, plus 1 s refresh | Changed output is picked up on the next field scan; refresh retains ACK/recovery coverage |
| MCP4728 AO1..AO4 | on DAC-code change, plus 1 s refresh | Calibration and clamp are recomputed every scan; I2C is skipped only when the resulting physical DAC code is unchanged |
| TCPWM pulse image | 1 ms maximum polling interval | Three channels are consumed atomically |
| W5500/RTU protocol work | SPI completion notification, with 1 ms fallback | Up to 24 bounded progress calls per burst; TCP admits at most 3 ADUs per millisecond globally, one per call |
| W5500 diagnostic map | 10 ms | Removes a 1 kHz diagnostic-map lock without slowing protocol processing |

With steady outputs, one 10 ms field pass falls from 30 logical I2C device
operations to an average of 17.8 operations: DI 1, ADS1015 12, INA current 3,
and INA auxiliary 9 operations once in five scans. DO/AO refresh contributes
only five additional writes per second. This is an estimated 40.7% reduction
in logical field-bus operations while retaining 100 Hz DI, AI and current
targets. Actual rates and jitter must be confirmed from the Modbus age fields
on the physical 400 kHz bus.

Hardware peripherals have one owner:

- SCB5 I2C and TCPWM: field task
- W5500 SPI, socket state and Modbus TCP: communication task
- RS-485 Modbus RTU state: communication task
- PLC timeout decision and watchdog: supervisor task

The supervisor never mutates W5500, RTU, I2C or TCPWM state directly. It clears
the safe Modbus image and sets owner-task requests. This avoids preemption in
the middle of an SPI, UART, I2C or TCPWM operation.

## Watchdog policy

The supervisor does not kick the MCWDT merely because it is alive. The field
and communication tasks must both set progress bits during each 100 ms health
window. If either task stops making progress, watchdog refresh stops and the
configured hardware watchdog can reset the MCU.

## PLC timeout safe state

When PLC activity exceeds `GATEWAY_PLC_TIMEOUT_MS`:

1. The supervisor atomically clears the local Modbus output image.
2. The field task stops all TCPWM pulse outputs and schedules safe MCP23017 and
   MCP4728 writes.
3. The communication task closes active Modbus TCP sockets before discarding
   their stream buffers, then starts the MKS emergency-stop sequence. CODESYS
   reconnects to a fresh W5500 `LISTEN` socket instead of resuming a possibly
   partial TCP ADU.
4. Gateway safe-state status is exposed to CODESYS.

A new valid request does not cancel an already-issued owner-task safe request.
If it lands directly on the timeout boundary, firmware reasserts the safe RAM
output image and safe status, completes both owner-task actions, and closes the
old TCP stream. A later request on the fresh CODESYS connection may then clear
the safe indication. This prevents a boundary-timed write from overwriting the
timeout transition.

Owner-task handoff normally resumes on a completion event or the 1 ms fallback.
This is not a proven worst-case bound: task contention, active transfers, device
failures and retries affect physical output latency. Verify on hardware.

## Build and flash

```powershell
cd D:\Senoir_Project\Firmware\Firmware_PSOCE84_FreeRTOS
make getlibs
make build
make program
```

The successful combined build image is `build\app_combined.hex`.

## Verification status

- FreeRTOS dependencies resolved successfully.
- CM33 secure, CM33 non-secure and CM55 projects compile and link.
- EdgeProtectTools sign/relocate/merge completed.
- `build\app_combined.hex` generated.
- Hardware runtime verification is still required before replacing the
  bare-metal production image.

Required bench checks:

1. Confirm the FreeRTOS boot banner on the debug UART.
2. Confirm W5500 VERSIONR, link recovery and four-client behavior.
3. Confirm Modbus TCP cyclic reads/writes and PLC timeout recovery.
4. Check DI/AI/INA age registers to measure actual sample cadence and jitter.
5. Confirm DO/AO/pulse safe-state latency during PLC disconnect.
6. Confirm MKS emergency stop completes while Ethernet is disconnected.
7. Run for several hours and confirm the watchdog does not reset a healthy
   system.

## Current limitations

- The internal conversion time of ADS1015 and INA226 remains the hard accuracy
  limit. Reading the registers faster would mostly duplicate samples rather
  than create more measurement bandwidth.
- INA226 VBUS/power/mask currently share the current channel's validity status;
  they do not have independent Modbus age registers. A production map revision
  is needed if CODESYS must diagnose auxiliary-data freshness separately.
- CPU load percentage is not yet exposed because FreeRTOS run-time statistics
  require a separate high-resolution counter. Bench age/jitter measurements
  are required before claiming a guaranteed worst-case sampling rate.

## CM55 datalog addition

CM33 now has a fourth, lower-priority `cm55_log_tx` task. Every 10 ms it copies
the coherent Modbus RAM image into a non-blocking shared-SOCMEM ring. It is not
part of the watchdog quorum and never owns I2C, SPI or UART hardware. CM55
drains this ring into its own rolling RAM buffer. See
`cm55_datalog_architecture.md` for the record schema, cache-coherency rules and
persistent-storage extension point.

## Motion trace UART isolation (2026-10-16)

The communication task now copies completed motion-trace records into a bounded
RAM queue. The lower-priority `timing_log` task owns their UART printing, so a
long `[MOTION-TRACE]` / `[MOTION-RTU]` report cannot hold up W5500 or Modbus
service in the communication task. Queue-full behavior keeps the source trace
pending for a later drain; it does not block or change motion/watchdog policy.
Release build is verified; Home+Offset and the FC04 lease still require a
bench run on the target to confirm the observed disconnect is resolved.
RTU failure traces also retain the first 12 received bytes so the next invalid
frame can be classified without treating a rejected response as valid data.
