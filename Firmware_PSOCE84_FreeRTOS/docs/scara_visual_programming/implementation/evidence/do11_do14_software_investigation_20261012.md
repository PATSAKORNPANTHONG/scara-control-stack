# DO11 / DO14 software mapping investigation — 2026-10-12

User reports these two physical channels do not operate. This investigation is offline; no target connection or output command was performed.

| Channel | FC05 coil offset | IR5 mask | MCP23017 output | ON PDU | I2C register/A/B bytes |
| --- | --- | --- | --- | --- | --- |
| DO11 | 10 (0x000A) | 0x0400 | GPB2 | 05 00 0A FF 00 | 14 00 04 |
| DO14 | 13 (0x000D) | 0x2000 | GPB5 | 05 00 0D FF 00 | 14 00 20 |

Source trace: Studio table binds each button's zero-based row by a lambda default argument (`ui/psoc_direct_panel.py:668-671`), queues that channel (`:1758-1769`), and the service passes it to FC05 (`psoc_direct.py:952-959`). The client sends big-endian address/value and checks the echo (`:539-547`). Firmware FC05 accepts offsets 0..15, sets bit `address` in a uint16 coil image, and updates input-register 5 (`gateway_io_map.c:678-697`). The field service passes the complete image to the MCP23017 OLATA/B codec (`field_i2c_service.c:718-727`), which sends bank A low byte followed by bank B high byte (`mcp23017.c:4-9`). Both banks initialize as outputs. Independent Executor source review also found schematic DO11/DO14 labels consistent with GPB2/GPB5.

Checks run by Senior:

- Prescribed SCARA runner with `-q -k 'do_channel_rows_route_independently or wire or direct_client'`: 11 passed, 916 deselected. The row-routing test explicitly clicks ON/OFF for all 16 rows without hardware access.
- Actual DirectPsocClient FC05 encoder with its exchange method replaced by an offline echo: all 32 ON/OFF PDUs passed, including DO11 offset 10 and DO14 offset 13. No socket was opened. Output: `do_mapping_studio_wire_20261012.log`.
- Native GCC compiled production `gateway_io_map.c` and `mcp23017.c` with the isolated probe `verify_do_mapping_20261012.c`: all 16 ON/OFF bits, FC05 echoes, IR5 mirrors, I2C byte ordering, and preservation of other channels passed. Output: `do_mapping_native_20261012.log`.

Conclusion: no channel-selective software/register defect was found in the inspected current Studio/firmware source. Evidence level is SOURCE / OFFLINE_TESTED, not target verification. IR5 is an accepted command mirror; it does not establish successful I2C application or output terminal voltage. ACK plus ON mirror narrows a physical failure to the downstream I2C/expander/driver/PCB/load path but cannot alone identify which element failed. No production logic was edited and no package rebuild is required for this investigation.

Separate existing issue: the legacy `psoc_mks_modbus_tcp_gui.py` write gate expects map version 5 while the current firmware/Studio expect 6. This can block every legacy-HMI DO command, but does not explain a selective DO11/DO14 failure in Studio. It was preserved as unrelated scope.
