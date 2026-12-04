# I2C device drivers

This directory owns chip-specific register maps and engineering-unit conversion. Drivers must depend on `gateway_i2c_bus.h`, never directly on PDL/HAL.

Initial V1 scaffold modules (not yet hardware-validated):

- `mcp23017.c`: digital input/output expander at `0x20`/`0x21`.
- `ads1015.c`: ADC acquisition at `0x48`.
- `mcp4728.c`: four-channel DAC at `0x60`.
- `ina226.c`: current monitors at `0x40`, `0x41`, `0x44`.

Each module will expose bounded transactions, presence/health state, scaling and calibration separately from the raw register access.

The current source is only a transport/API scaffold. Before hardware use, verify every command byte, register field, conversion wait, signed format, calibration value and power-up sequence against the exact component datasheet and PCB variant.
