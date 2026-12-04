# SCARA Control Stack

This repository contains the PSoC Edge E84 FreeRTOS firmware, SCARA Studio, and the CODESYS PLC project for the same SCARA system. The original directory structure is retained so project scripts can resolve their relative paths.

| Component | Entry point |
| --- | --- |
| PSoC firmware | [Firmware README](Firmware_PSOCE84_FreeRTOS/README.md) and [architecture](Firmware_PSOCE84_FreeRTOS/docs/freertos_architecture.md) |
| SCARA Studio | [Python package](Firmware_PSOCE84_FreeRTOS/tools/scara_studio/pyproject.toml) and [Windows packaging guide](Firmware_PSOCE84_FreeRTOS/tools/scara_studio/PACKAGING.md) |
| CODESYS | [v91 Emergency candidate](Firmware_PSOCE84_FreeRTOS/Codesys_File/dashboard_v91_rearm_busy_20261126) and [v95 Payload candidate](Firmware_PSOCE84_FreeRTOS/Codesys_File/dashboard_v95_payload_offset) |

Build firmware with Infineon ModusToolbox and restore the dependencies declared under each core project's `deps/`. Studio uses Python 3.11 or 3.12 and has an offline test workflow. Open the appropriate `.project` offline in CODESYS and check the device and library versions against its build report. The v91 and v95 project files are separate branches of the PLC work. Their integration and target commissioning require verification.

Build output, installers, local credentials, board logs, and temporary workspace data are managed outside this source snapshot. Perform target downloads and live commissioning separately.
