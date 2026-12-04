# Emergency rearm verification

On v87, the target showed that asserting Abort did not clear the old Done output. On v88, the Execute pulse still left DRAIN stuck. On v89, trace7 showed a two-second readiness timeout with no dispatch. On v90, the target reached IDLE and recorded an explicit SLAVE_DEVICE_BUSY for dispatch generation 1. The next Enable was rejected by the sticky recovery failure.

v91 treats BUSY as a rejected write only when a Modbus error was recorded for the current generation and the FB did not report an abort. A timeout, an abort, an unrelated generation or any other error does not qualify. Any subsequent dispatch still requires a new operator Enable and all existing admission checks.

Compiler and source regression evidence do not exercise the installed Modbus FB. Target acceptance should capture the first Enable after DI3 release, repeated stop/release cycles, and recovery after BUSY. Record the request, dispatch generation, error generation, ACK and terminal result before the next request overwrites diagnostics.
