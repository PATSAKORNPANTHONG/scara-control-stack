# Section 3.5 design traceability

Scope: conceptual thesis design, not a claim that every channel has been commissioned. User steering explicitly retains the original16DO I2C architecture and reserves the LAN relay change and hardware failures for Chapter4. This document is supporting evidence, not part of the thesis prose.

| Topic | Evidence |
|---|---|
| Original16DO architecture | `docs/architecture_design.md:48`, `docs/hardware_design.md:57`, `docs/codesys_register_mapping.md:21`; MCP23017 output device0x21, separate input device0x20. Current LAN DO4 implementation is deliberately excluded from the requested conceptual baseline. |
| Secure/non-secure handover | `proj_cm33_s/main.c:63-94`. These are two execution domains of M33, not two additional processor cores. |
| Application startup | `proj_cm33_ns/app/main.c:213-223`; DI identity, CM55 enable, gateway initialisation, scheduler. Chapter prose abstracts these stages, not exact startup timing. |
| M33 task organisation | `proj_cm33_ns/app/gateway_rtos.c:29-50,780-819`. Five tasks; publisher priority equals communication, so no claim that it is the lowest-priority task. |
| Single communication owner | `proj_cm33_ns/app/gateway_app.c:369-406`; W5500, relay service in revised source, RTU bridge, TCP server and motion coordinator. Only conceptual baseline services appear in thesis. |
| M55 services | `proj_cm55/main.c:51-64,99-129`; mailbox consumer and USB task. No AI model invocation in this current entry point. |
| I2C devices | `proj_cm33_ns/devices/i2c/README.md`; `docs/architecture_design.md:43-63`; DI16, original DO16, AI4, AO4, per-axis INA226. |
| Acceptance versus completion | `proj_cm33_ns/protocols/modbus/gateway_io_map.c:559-605,792-813`; `proj_cm33_ns/protocols/modbus/mks_motion_coordinator.c:2839-2852,2951-3005`: accepted sequence and action states. Network acknowledgement does not establish physical output action. |
| State publication and inter-core buffering | `proj_cm33_ns/app/gateway_rtos.c:744-763`; `proj_cm33_ns/services/cm55_datalog_producer.c:118-141,223-243`; `shared/cm55_datalog_shared.h:13-27,45-87`. Bounded producer drops rather than blocks; coherent cache copy is not simultaneous sensor acquisition. |
| DI identity | `proj_cm33_ns/protocols/modbus/gateway_io_map.h:42-50`; `gateway_io_map.c:227-253`. Source-specific identity/age/validity retained conceptually, register offsets omitted from thesis. |
| USB schema and nominal rate | `proj_cm55/deepcraft/deepcraft_demo.c:15-32`;68channels,100Hz target. |
| Volatile buffering | `proj_cm55/datalog/cm55_datalog.c:1-7,166-184,274-283`; persistent storage readiness/write hooks default false. No on-board SD/filesystem persistence claim. |
| Supervision | `proj_cm33_ns/app/gateway_rtos.c:653-672`; worker-health qualification of watchdog. `gateway_app.c:191-278,331-359` for lease expiry and safe requests. No functional-safety certification claim. |

Artifact checks: three-page draw.io passed the skill validator; matching SVG/PNG figures were generated from one graph specification. PNG font loading is explicit for this Windows host. Figures are deterministic vector diagrams, so raster image generation was not used. No firmware source changed, build, flash or target operation performed.

Independent Luna/xhigh auditor: PASS after source, prose and all three PNGs were reviewed. Chapter keeps the user-selected16DO conceptual baseline, distinguishes acknowledgement from completion, and makes no commissioning claim. Absolute image paths support this workspace's preview; insert the supplied PNG/SVG figures separately when transferring the chapter to another document.

Arrow-rendering correction: the earlier PNG renderer did not preserve the intended SVG marker direction. Replaced SVG2 auto-start-reverse markers with explicit triangle geometry derived from each connector's terminal segment. Verified all27 arrowheads against their directed segments and checked all four cardinal directions. Regenerated the three PNG/SVG figures and draw.io, reran the draw.io validator (PASS), and visually inspected all three corrected PNGs. Graph source/target relationships and the16DO conceptual baseline are unchanged.
