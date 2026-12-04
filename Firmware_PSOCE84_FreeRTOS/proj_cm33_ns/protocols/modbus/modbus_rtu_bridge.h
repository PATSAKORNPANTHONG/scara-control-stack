/* Non-blocking Modbus RTU master transaction used by the TCP gateway. */
#ifndef MODBUS_RTU_BRIDGE_H
#define MODBUS_RTU_BRIDGE_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
typedef enum {
    MODBUS_RTU_IDLE = 0,
    MODBUS_RTU_PENDING,
    MODBUS_RTU_SUCCESS,
    /* Unit 0 finished transmitting and the mandatory silent guard elapsed.
     * No serial response exists for a broadcast. */
    MODBUS_RTU_BROADCAST_SENT,
    MODBUS_RTU_FAILURE
} modbus_rtu_result_t;

typedef enum {
    MODBUS_RTU_TRACE_NONE = 0,
    MODBUS_RTU_TRACE_SUCCESS,
    MODBUS_RTU_TRACE_EMPTY_TIMEOUT,
    MODBUS_RTU_TRACE_INVALID_FRAME,
    MODBUS_RTU_TRACE_TX_TIMEOUT,
    MODBUS_RTU_TRACE_CANCELLED,
    MODBUS_RTU_TRACE_BROADCAST_SENT
} modbus_rtu_trace_reason_t;

#define MODBUS_RTU_TRACE_PREVIEW_LENGTH (12U)
#define MODBUS_RTU_TRACE_TX_PREVIEW_LENGTH (20U)

/* Snapshot of the most recently completed RTU transaction. Relative times
 * are scheduler-tick observations, not logic-analyzer wire timestamps. */
typedef struct {
    uint32_t transaction_id;
    uint32_t tx_started_ms;
    uint32_t tx_completed_ms;
    uint32_t first_rx_ms;
    uint32_t last_rx_ms;
    uint32_t max_service_gap_ms;
    uint32_t baud_rate;
    uint16_t expected_response_length;
    uint16_t response_length;
    uint16_t request_length;
    uint8_t request_preview_length;
    /* First request bytes, including Unit ID and CRC, for failure diagnosis. */
    uint8_t request_preview[MODBUS_RTU_TRACE_TX_PREVIEW_LENGTH];
    /* First bytes received, preserved even when CRC/echo validation fails. */
    uint8_t response_preview[MODBUS_RTU_TRACE_PREVIEW_LENGTH];
    uint8_t unit_id;
    uint8_t function;
    uint8_t owner;
    uint8_t result;
    uint8_t reason;
    bool tx_completed;
    bool first_rx_seen;
} modbus_rtu_trace_t;

/* Starts exactly one request. The caller must keep ticking and later take the
 * result; no function in this interface waits for UART data. */
bool modbus_rtu_bridge_start(uint8_t unit_id, const uint8_t *pdu, size_t pdu_len,
                             uint32_t now_ms);
void modbus_rtu_bridge_tick(uint32_t now_ms);
modbus_rtu_result_t modbus_rtu_bridge_result(void);
bool modbus_rtu_bridge_take_response(uint8_t *response, size_t response_capacity,
                                     size_t *response_len);
bool modbus_rtu_bridge_get_last_trace(modbus_rtu_trace_t *trace);
bool modbus_rtu_bridge_take_broadcast_sent(void);
void modbus_rtu_bridge_cancel(void);
/* Preempts any PLC-owned RTU request, broadcasts the MKS emergency-stop
 * command (FC06, register 0x00F7, value 1), then repeats it to every configured
 * Unit so the acknowledgement masks still report per-drive results. */
void modbus_rtu_bridge_request_mks_emergency_stop(void);
bool modbus_rtu_bridge_safety_active(void);
uint8_t modbus_rtu_bridge_safety_success_mask(void);
uint8_t modbus_rtu_bridge_safety_failure_mask(void);
uint16_t modbus_rtu_crc16(const uint8_t *data, size_t length);
#endif
