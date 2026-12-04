# Protocol layers

Protocol code owns framing and register semantics. It must not access PSoC pins directly.

- `modbus/modbus_tcp_bridge.c` validates TCP ADUs and routes Unit IDs.
- `modbus/gateway_io_map.c` owns the local Unit 100 register data model.
- `modbus/modbus_rtu_bridge.c` wraps transparent MKS PDUs in RTU address/CRC.
- `modbus/README.md` explains the complete byte flow with examples.
- `modbus/modbus_rtu_bridge.c` builds a transparent Unit-ID/PDU RTU frame, appends Modbus CRC16, and hands it to the RS-485 transport.
- `modbus/modbus_tcp_bridge.c` converts one complete Modbus TCP ADU to one RTU exchange and restores the original TCP transaction ID.
- W5500 socket accept/read/write glue will call this engine after the WIZnet dependency is added.
- The bridge deliberately does not own MKS register semantics; CODESYS remains the Modbus master and selects the drive/register/function.
