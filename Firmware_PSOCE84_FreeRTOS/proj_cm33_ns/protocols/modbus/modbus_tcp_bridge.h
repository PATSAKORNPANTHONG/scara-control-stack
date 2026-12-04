/* Asynchronous Modbus TCP ADU router: local responses are immediate; RTU
 * responses become available after a non-blocking serial transaction. */
#ifndef MODBUS_TCP_BRIDGE_H
#define MODBUS_TCP_BRIDGE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Stateless local path: does not acquire the single shared RTU transaction.
 * Destination must provide room for a maximum ADU before any write executes. */
bool modbus_tcp_bridge_process_local(const uint8_t *request, size_t request_length,
                                     uint8_t *response, size_t capacity,
                                     size_t *response_length);
bool modbus_tcp_bridge_process_local_with_admission(
    const uint8_t *request, size_t request_length,
    uint8_t *response, size_t capacity, size_t *response_length,
    bool (*admission)(void));

bool modbus_tcp_bridge_start(const uint8_t *request, size_t request_length,
                             uint32_t now_ms);
/* Validated known writes use write_admission immediately before RTU start.
 * Opaque Unit-1..3 PDUs reserve the watchdog transition across the bounded
 * UART-start call (up to 2 ms physical-TX wait) without renewing activity;
 * FC01..FC04 bypass both callbacks. */
bool modbus_tcp_bridge_start_with_admission(
    const uint8_t *request, size_t request_length, uint32_t now_ms,
    bool (*write_admission)(void), bool (*opaque_tx_reserve)(void),
    void (*opaque_tx_release)(void));
void modbus_tcp_bridge_tick(uint32_t now_ms);
bool modbus_tcp_bridge_busy(void);
bool modbus_tcp_bridge_take_response(uint8_t *response, size_t response_capacity,
                                     size_t *response_length);
void modbus_tcp_bridge_cancel(void);

#endif
