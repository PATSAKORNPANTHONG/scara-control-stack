## 3.5 Firmware design

The firmware connects the SCARA control application to the robot drives and field I/O. It receives host commands, coordinates access to the communication buses, and publishes operating status. A separate data path provides the measurements needed for host-side AI development. The conceptual design retains the original I2C architecture with 16 digital outputs.

### 3.5.1 Processor responsibilities and hardware interfaces

The design divides the firmware between Cortex-M33 and Cortex-M55. Cortex-M33 owns the hardware interfaces and command execution. Its secure application establishes the initial board configuration and transfers execution to the non-secure gateway application. The non-secure application enables Cortex-M55 and initialises the gateway before starting the Cortex-M33 FreeRTOS scheduler.

The W5500 provides Ethernet connectivity and communicates with Cortex-M33 over SPI. SCARA Studio can access the gateway directly through Modbus TCP. When CODESYS is used, the PLC communicates with the same firmware interface. Communication between Studio and CODESYS belongs to the host and PLC layers, outside the firmware boundary.

The field I/O uses I2C devices: MCP23017 expanders provide 16 digital inputs and 16 digital outputs, ADS1015 provides four analog inputs, and MCP4728 provides four analog outputs. INA226 devices measure the supply current feeding each drive. The three MKS Servo42D drives exchange commands and feedback with the gateway through Modbus RTU over RS-485.

Cortex-M55 consumes records published by Cortex-M33 through shared memory and provides the USB connection to DEEPCRAFT. In this design, its role is data buffering and streaming for model development. Neural-network inference is outside the acquisition flow described here.

![Firmware responsibilities and physical interfaces](D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS/docs/scara_visual_programming/thesis/firmware-design/architecture.png)

*Figure 3.5a. Conceptual firmware architecture with the original 16-channel I2C digital-output interface. The I2C branches share the field bus. Shared-memory records flow from Cortex-M33 to Cortex-M55.*

### 3.5.2 FreeRTOS task organisation

FreeRTOS separates hardware servicing from supervision and data publication. Each shared bus has one service owner, which controls access for the functions that use it. This arrangement prevents separate functions from issuing overlapping transactions to the same peripheral.

The communication task advances Ethernet processing, the Modbus services and drive communication. Motion coordination runs within this service rather than in a separate task that independently accesses RS-485. The field I/O task handles I2C acquisition and output updates. Peripheral interrupts notify the relevant task when a transfer progresses or completes, allowing it to continue the remaining work in task context.

*Table 3.5. Firmware task responsibilities.*

| Processor | Task or service | Responsibility |
|---|---|---|
| Cortex-M33 | Supervisor | Maintain the supervisory timebase, evaluate communication permission and check worker progress before refreshing the hardware watchdog. |
| Cortex-M33 | Field I/O | Acquire DI, analog and current measurements, and apply DO/AO commands through the I2C devices. |
| Cortex-M33 | Communication | Service W5500, Modbus TCP, the shared RTU bridge and motion coordination. |
| Cortex-M33 | Record publisher | Copy a coherent cached state into the shared-memory data channel. |
| Cortex-M33 | Diagnostic logger | Drain diagnostic records without placing console printing in the main control path. |
| Cortex-M55 | Record consumer | Receive shared-memory records and maintain a bounded RAM buffer. |
| Cortex-M55 | USB service | Exchange acquisition commands and stream records to DEEPCRAFT. |

The record publisher copies information already held in memory. It does not initiate additional sensor transactions. This separates the requested logging rate from field-bus acquisition and keeps data collection from becoming another owner of the hardware interfaces.

### 3.5.3 Command and feedback flow

A command enters the firmware through the Ethernet interface. Before dispatch, the gateway checks whether the request is valid and whether the requesting connection is permitted to control the relevant function. Rejected requests return an error indication without starting the requested action.

An accepted request is passed to the corresponding service. An I/O request updates the commanded output image for the field I/O service, while a motion request proceeds through the motion coordinator and shared RTU bridge. The firmware then updates status as the action progresses. For motion, the accepted sequence identifier connects the reported state to the request being executed.

Request acceptance and completed execution are separate events. A successful network write confirms that the request reached the firmware interface. Motion completion depends on the subsequent execution state and drive feedback. Likewise, a commanded output value does not independently verify the mechanical response of the connected device.

![Command execution and supervision flow](D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS/docs/scara_visual_programming/thesis/firmware-design/command-flow.png)

*Figure 3.5b. Conceptual command lifecycle. Normal execution passes through validation, dispatch and status publication. Supervisory requests can interrupt this flow and take priority over normal commands.*

### 3.5.4 Measurement publication and AI data acquisition

The acquisition services update a state cache containing field inputs, drive feedback and command-related information. Host requests read the published state, while the data-acquisition path copies it into records for Cortex-M55. These records combine measurements with metadata that describes their age and validity.

A coherent record is a consistent copy of the cached state. The contributing sensors and drive queries can still have different acquisition times. The design therefore preserves source timing and quality information so that an older measurement remains distinguishable from a newly acquired value. DI records also carry source identity and sequence information to distinguish samples across acquisitions and controller restarts.

The Cortex-M33 publisher has a nominal period of 10 ms. It passes records through a bounded shared-memory ring, which Cortex-M55 drains into a RAM buffer for USB streaming. If the shared channel is full, the producer records a drop instead of waiting for the consumer. Buffer counters and sequence information expose gaps to the acquisition software.

The DEEPCRAFT live interface contains 68 channels and declares a target rate of 100 Hz. This is the publication target for training records. It does not require every source to produce a fresh measurement in each row. Session recording takes place on the host; the firmware buffer decouples that transfer from the control services.

![Feedback and training-data flow](D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS/docs/scara_visual_programming/thesis/firmware-design/telemetry-flow.png)

*Figure 3.5c. Feedback and training-data publication. The same cached operating state supports host feedback and the shared-memory path to DEEPCRAFT, with source timing and quality retained in the records.*

### 3.5.5 Supervisory control

The supervisory design limits control permission to an active, eligible connection. STOP requests and communication-lease expiry take priority over normal execution. When permission is withdrawn, the firmware requests the defined inactive states for outputs and initiates the drive-stop path. Digital outputs use a low command, while analog channels use their configured safe command values.

The hardware watchdog checks task progress as well as the supervisor itself. The supervisor refreshes it only after the field I/O and communication workers have reported progress. An operating supervisor therefore cannot conceal a stalled worker by continuing to refresh the watchdog alone.

Control status remains available to the host so that reconnection and a new control request can be handled explicitly. The firmware design separates this supervision from measurement streaming: a data consumer does not gain control authority by reading telemetry.
