# Studio hosted execution through the CODESYS command service

## Scope

SCARA Studio owns Sequence traversal, SFC active Steps, transition expressions, timers and DI event qualification. CODESYS exposes the existing OPC UA control interface as a command executor. PSoC retains hardware servicing, Modbus RTU drive access, field I/O and its watchdog. This delivery does not deploy a graph interpreter, program-image upload or a second SFC command producer to the PLC.

```mermaid
flowchart LR
    Studio[Studio Sequence or SFC logic] -->|OPC UA command request|PLC[CODESYS command service]
    PLC -->|Modbus TCP command|PSoC[PSoC hardware controller]
    PSoC --> Devices[Drives and field I O]
    PSoC -->|Fresh measured feedback|PLC
    PLC -->|Status identity age and DI|Studio
```

## Existing interface retained

Use `GVL_SCARA_OPCUA_CONTROL`: signature `SCARA_STUDIO_OPCUA_CONTROL_V1`, Request 32 WORDs, Frame 160 WORDs, CommitId, Heartbeat and StopId. These are OPC UA variables served by the standard CODESYS OPC UA Server. The service analogy does not require an MCP server or a new raw-TCP protocol, nor does it imply that IEC function blocks are automatically exposed as callable OPC UA Methods.

| User action | Existing execution contract |
| --- | --- |
| Set DO | OP14, physical channels DO1 through DO4; wire channel index 0 through 3 |
| Set several DO | OP16, validated low four-bit channel mask |
| Move XY | OP13 count move, axis mask 0x03 |
| Move Z | OP13 count move, axis mask 0x04 |
| Enable and Home | Existing correlated control operations and feedback checks |
| STOP | Existing high-priority stop request and correlated terminal verification |

Movement targets are signed encoder counts. Speed is RPM; acceleration and timeout retain their existing validated ranges. Taught points must include encoder counts. No automatic interpretation of Cartesian millimetres as counts is allowed. Both program types use the same command runner and the same OPC UA service rather than a PLC-owned whole-program upload/RUN route.

## Responsibility and failure handling

Studio evaluates transitions only from valid, fresh, identity-consistent map8 DI observations. It permits one Sequence or hosted SFC lease at a time and preflights the whole chart before dispatch. Per-action commands are bound to the selected backend, control session and connection. Runtime authorization remains an operator-test configuration with an explicit backend allowlist and confirmation, not a claim of target commissioning.

CODESYS retains command validation, exclusive ownership, heartbeat/session expiry, command acceptance and correlated completion, fault propagation and STOP priority. These are command lifecycle responsibilities even though process logic remains in Studio. An OPC UA write or mailbox ACK does not establish motion completion. A DO command does not independently verify a relay contact or attached load.

If Studio exits or communication is lost, its graph does not continue autonomously on the PLC. Existing leases and stop handling apply. Uncertain outcomes remain unresolved; reconnect must not replay a motion or automatically resume a chart. A failed relay connection cannot prove the contacts are OFF merely because an OFF command was requested.

## Delivery and verification plan

1. Reuse the saved and reopened v69 map8 application as the canonical PLC baseline, including its OPC UA bridge/controller and DI16/DO4 mappings.
2. Create a separate v70 StudioCommandService project. Explicitly reject obsolete graph upload/run operations and disconnect legacy automatic movement/settings execution wires while retaining ownership, telemetry and STOP supervision.
3. Allow Studio-hosted SFC on explicitly listed Direct PSoC and CODESYS operator-test backends. Bind each run to its actual selected backend. Leave PLC-owned SFC execution separate and disabled.
4. Test count-action lowering, DI freshness/identity, shared runner exclusion, backend selection, command completion and STOP behavior offline. Build/reopen/export the PLC project and package Studio once after source integration.
5. Report actual compiler, artifact and offline-test evidence separately from target commissioning. No live PLC download, firmware flash, enabling, motion or output writes are part of the offline build work.
