/* Non-blocking W5500 register/socket state machine used by Modbus TCP. */
#ifndef W5500_MANAGER_H
#define W5500_MANAGER_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum {
    W5500_RESTART_NONE = 0,
    W5500_RESTART_SPI_ERROR,
    W5500_RESTART_SPI_TIMEOUT,
    W5500_RESTART_BAD_VERSION,
    W5500_RESTART_COMMAND_TIMEOUT,
    W5500_RESTART_OPEN_STATUS,
    W5500_RESTART_LISTEN_STATUS,
    W5500_RESTART_SEND_TIMEOUT,
    W5500_RESTART_SEND_IRQ_TIMEOUT,
    /* Append new public diagnostic values to preserve the existing numeric
     * meanings exposed through the Modbus status map. */
    W5500_RESTART_SW_RESET_TIMEOUT
} w5500_restart_reason_t;

bool w5500_manager_init(void);
void w5500_manager_tick(uint32_t now_ms);
bool w5500_manager_online(void);
bool w5500_manager_phy_linked(void);
uint8_t w5500_manager_version(void);
uint8_t w5500_manager_socket_count(void);
uint8_t w5500_manager_client_count(void);
uint8_t w5500_manager_modbus_client_count(void);
bool w5500_manager_socket_is_modbus(uint8_t socket_index);
bool w5500_manager_socket_is_telemetry(uint8_t socket_index);
bool w5500_manager_socket_is_relay(uint8_t socket_index);
uint16_t w5500_manager_socket_port(uint8_t socket_index);
/* Legacy aggregate query: true when at least one configured socket has an
 * established TCP client. */
bool w5500_manager_socket_established(void);
bool w5500_manager_socket_established_at(uint8_t socket_index);
/* Monotonically changes whenever a new TCP peer becomes established on this
 * hardware socket. Protocol layers use it to reject work that belonged to a
 * previous connection which happened to reuse the same socket index. */
uint32_t w5500_manager_socket_generation(uint8_t socket_index);
/* Refreshes the stale-socket deadline after one complete Modbus TCP ADU has
 * been admitted. TCP connection state alone is deliberately not sufficient. */
void w5500_manager_note_modbus_activity(uint8_t socket_index, uint32_t now_ms);
void w5500_manager_note_socket_activity(uint8_t socket_index,
                                        uint32_t now_ms);
bool w5500_manager_socket_read(uint8_t socket_index, uint8_t *data,
                               size_t capacity, size_t *length);
bool w5500_manager_socket_write_ready(uint8_t socket_index);
bool w5500_manager_socket_write(uint8_t socket_index, const uint8_t *data,
                                size_t length);
typedef struct {
    uint32_t frame_complete_ms;
    uint32_t dispatch_ms;
    uint32_t response_ready_ms;
} w5500_tx_timing_t;
/* Diagnostic-only timestamps in the gateway's millisecond tick domain. */
bool w5500_manager_socket_write_timed(uint8_t socket_index,
                                      const uint8_t *data, size_t length,
                                      const w5500_tx_timing_t *timing);
/* Request an asynchronous CLOSE/re-LISTEN. Used when a TCP stream is malformed
 * and frame boundaries can no longer be recovered safely. */
void w5500_manager_socket_close(uint8_t socket_index);
uint32_t w5500_manager_restart_count(void);
w5500_restart_reason_t w5500_manager_last_restart_reason(void);
uint32_t w5500_manager_version_stress_completed(void);
uint32_t w5500_manager_version_stress_failures(void);
#endif
