/* Central demo/bring-up timing and network configuration. */
#ifndef GATEWAY_CONFIG_H
#define GATEWAY_CONFIG_H

/* J3 INA226 AVG=1 with 8.244 ms conversion requires ~16.5 ms total; allow margin. */
#define GATEWAY_I2C_TIMEOUT_MS       (25U)
#define GATEWAY_I2C_RECOVERY_TIMEOUT_MS (25U)
#define GATEWAY_FIELD_SCAN_PERIOD_MS (10U)
/* NC software stop uses the MCP23017's logical input image: with the board's
 * pull-ups and input inversion, a closed/healthy contact reads as 1. Select
 * channels with the one-based DI number; DI3 is the commissioning default. */
#ifndef GATEWAY_SOFTWARE_STOP_DI_CHANNEL
#define GATEWAY_SOFTWARE_STOP_DI_CHANNEL (3U)
#endif
#define GATEWAY_SOFTWARE_STOP_DI_MAX_AGE_MS (100U)
#if GATEWAY_SOFTWARE_STOP_DI_CHANNEL < 1U || \
    GATEWAY_SOFTWARE_STOP_DI_CHANNEL > 16U
#error "GATEWAY_SOFTWARE_STOP_DI_CHANNEL must select DI1 through DI16"
#endif
/* ADS1015 analog-input scan cadence. DI and J3 current have separate periods. */
#define GATEWAY_AI_SCAN_PERIOD_MS    (1000U)
/* J3 current and its overflow mask are read every 20 ms. Bus voltage and power
 * use this separate auxiliary cadence. */
#define GATEWAY_INA_AUX_PERIOD_MS    (50U)
/* Network diagnostics do not need a 1 kHz Modbus-map update. */
#define GATEWAY_STATUS_PUBLISH_PERIOD_MS (10U)
/* I2C AO is normally write-on-change; refresh verifies its bus acknowledgement.
 * LAN DO has no physical readback and uses its separate relay service. */
#define GATEWAY_OUTPUT_REFRESH_PERIOD_MS (1000U)
#define GATEWAY_SPI_TRANSFER_TIMEOUT_MS (5U)
/* Diagnostic candidate: keep W5500 payload DMA disabled while long socket TX
 * writes are segmented into SCB-FIFO-sized chunks. All SPI traffic therefore
 * uses the interrupt-driven SCB path for this A/B check. */
#define GATEWAY_W5500_SPI_DMA_ENABLE    (0U)
#define GATEWAY_W5500_SPI_DMA_THRESHOLD (64U)
/* PSoC and an externally powered W5500 module are not guaranteed to reach
 * operating voltage together.  Leave RSTn released and probe the read-only
 * VERSIONR register at this rate.  The first valid 0x04 response triggers the
 * controlled hardware/software reset sequence below. */
#define GATEWAY_W5500_DISCOVERY_POLL_MS (100U)
#define GATEWAY_W5500_RESET_LOW_MS   (1U) /* scheduler-rounded; datasheet minimum is 500 us */
/* Plug-in W5500 modules such as WIZ850io require at least 50 ms after RSTn
 * rises before the first SPI access.  Use 100 ms to cover module oscillator,
 * supervisor and clone-board startup margin. */
#define GATEWAY_W5500_READY_MS       (100U)
/* After the external RSTn sequence, also reset the W5500 register core through
 * Common Mode Register MR.RST.  The bit clears itself when reset is complete;
 * the manager polls it asynchronously instead of blocking the RTOS task. */
#define GATEWAY_W5500_SW_RESET_TIMEOUT_MS (20U)
#define GATEWAY_W5500_SW_RESET_POLL_MS    (1U)
/* A command's Sn_CR clear is polled through the shared SPI scheduler. The
 * earlier 20 ms wall deadline could expire while the communication task was
 * servicing other sockets and diagnostic output, then reset every TCP socket
 * even though Modbus requests and the motion task were healthy. */
#define GATEWAY_W5500_COMMAND_TIMEOUT_MS (100U)
/* Level 3 Fix: Increased from 2000ms to 5000ms to allow background task time
 * to detect and recover from stuck IR_TIMEOUT condition. Background task runs
 * every 50ms and can force socket recovery before this deadline. */
#define GATEWAY_W5500_SEND_TIMEOUT_MS (2000U)
/* Poll the physical link independently of TCP socket state. This prevents a
 * cable removal from leaving any socket stuck in SOCK_ESTABLISHED until the
 * peer's much longer TCP/keep-alive timeout expires. */
#define GATEWAY_W5500_LINK_POLL_MS     (50U)
#define GATEWAY_W5500_LINK_UP_STABLE_MS (300U)
/* A connected client must submit at least one complete Modbus ADU inside this
 * window. CODESYS cyclic channels normally do so every 20 ms. */
#define GATEWAY_W5500_SOCKET_IDLE_TIMEOUT_MS (2000U)
/* W5500 RTR is expressed in 100 us units.  2000 = 200 ms.  RCR=3 gives the
 * peer at least 600 ms (RTR × 3 retransmits) to establish the connection. */
#define GATEWAY_W5500_RTR_100US        (2000U)
#define GATEWAY_W5500_RCR              (3U)
/* W5500 has eight hardware sockets. Five 2-KiB RX/TX socket pairs serve
 * concurrent CODESYS/diagnostic clients and the LAN relay, keeping scheduler/RAM
 * costs bounded. Sockets above this count are explicitly assigned 0 KiB. */
#define GATEWAY_W5500_SOCKET_COUNT      (5U)
#define GATEWAY_W5500_MODBUS_SOCKET_COUNT (3U)
#define GATEWAY_W5500_TELEMETRY_SOCKET   (3U)
/* Relay .200 initiates TCP to the factory server target .100:8800.
 * This socket never parses Modbus or refreshes the PLC watchdog. */
#define GATEWAY_W5500_RELAY_SOCKET       (4U)
#define GATEWAY_W5500_RELAY_PORT         (8800U)
#define GATEWAY_W5500_RELAY_PEER_IP0     (192U)
#define GATEWAY_W5500_RELAY_PEER_IP1     (168U)
#define GATEWAY_W5500_RELAY_PEER_IP2     (1U)
#define GATEWAY_W5500_RELAY_PEER_IP3     (200U)
#define GATEWAY_W5500_SOCKET_BUFFER_KIB (2U)
/* Telemetry is intentionally kept off port 502 so a logger cannot be parsed
 * as a PLC client or refresh the PLC safety heartbeat.  The stream is a
 * read-only binary snapshot protocol described in
 * docs/w5500_performance_and_telemetry.md. */
#define GATEWAY_W5500_TELEMETRY_PORT     (1503U)
#define GATEWAY_TELEMETRY_PERIOD_MS      (10U)
/* CM33 creates one coherent cross-core training row at 100 Hz.  CM55 storage
 * is decoupled through a shared mailbox, so a slow media writer cannot delay
 * field I/O, safety or Modbus tasks. */
#define GATEWAY_CM55_DATALOG_PERIOD_MS   (10U)
/* One telemetry socket service opportunity follows this many control socket
 * opportunities.  Control stays responsive without starving the logger. */
#define GATEWAY_TELEMETRY_CONTROL_WEIGHT (4U)
/* Keep RSTn released between failed bring-up attempts.  Besides preventing a
 * reset storm, this makes each failure readable on the debug UART and leaves
 * enough time to inspect RSTn/SPI with a meter or logic analyzer. */
#define GATEWAY_W5500_RETRY_BACKOFF_MS (500U)
/* Commissioning diagnostics use event-driven socket logs plus a one-second
 * Modbus request-gap summary. They do not print each frame; set
 * W5500_DIAGNOSTICS=0 when building a quiet production image. */
#ifndef GATEWAY_W5500_DIAGNOSTICS
#define GATEWAY_W5500_DIAGNOSTICS      (1U)
#endif
/* Set to e.g. 100000 for a commissioning image.  The manager repeatedly reads
 * VERSIONR before opening any sockets, reports progress over the debug UART
 * when W5500_DIAGNOSTICS=1 is also selected,
 * and only continues to normal service if every value is 0x04. */
#ifndef GATEWAY_W5500_VERSION_STRESS_READS
#define GATEWAY_W5500_VERSION_STRESS_READS (0U)
#endif
/* Increased from 250 ms to 500 ms as temporary workaround for CODESYS serialized
 * channel execution causing write-to-write gaps >250ms. Proper fix is to configure
 * CODESYS to interleave write channels or reduce cycle time. See memory:
 * codesys-watchdog-write-gap.md */
#define GATEWAY_PLC_TIMEOUT_MS       (500U)
/* Bounded global admission budget; each service call admits at most one ADU.
 * Three simultaneous cyclic channels need not wait three separate ticks. */
#define GATEWAY_MODBUS_ADMISSIONS_PER_MS (3U)
#define GATEWAY_UART_TX_TIMEOUT_US   (3000U)
/* PSoC-side bus rate only; configure every installed drive to match (8N1).
 * Override this one setting for another commissioning build. */
#ifndef GATEWAY_RS485_BAUD_RATE
#define GATEWAY_RS485_BAUD_RATE      (38400U)
#endif
#define GATEWAY_RTU_RESPONSE_TIMEOUT_MS (50U)
#define GATEWAY_RTU_INTERFRAME_TIMEOUT_US (1750U)
/* 1.75 ms RTU silence, rounded up to the 1 ms scheduler tick (2 ms). */
#define GATEWAY_RTU_INTERFRAME_TIMEOUT_MS \
    ((GATEWAY_RTU_INTERFRAME_TIMEOUT_US + 999U) / 1000U)
#define GATEWAY_W5500_TCP_PORT       (502U)
#define GATEWAY_W5500_IP0            (192U)
#define GATEWAY_W5500_IP1            (168U)
#define GATEWAY_W5500_IP2            (1U)
#define GATEWAY_W5500_IP3            (100U)
#define GATEWAY_COMMISSIONING_MODE   (0U)

/* Transparent RTU routing is intentionally limited to installed MKS drives. */
#define GATEWAY_MKS_UNIT_ID_FIRST    (1U)
#define GATEWAY_MKS_UNIT_ID_LAST     (3U)

#endif
