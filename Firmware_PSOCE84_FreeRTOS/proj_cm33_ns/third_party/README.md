# Third-party dependencies

External sources are kept here with their upstream URL, commit hash and license.

Planned dependencies:

- WIZnet `ioLibrary_Driver` for W5500 socket access.
- Optional FreeModbus source if the custom Modbus engine is replaced.

Device drivers for MCP23017, ADS1015, MCP4728 and INA226 are isolated behind the local `drivers/i2c` API; upstream code may be imported per-device after license and timing review.
