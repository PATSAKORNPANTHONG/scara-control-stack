/* Periodic W5500 socket pump. One complete ADU is admitted per scheduler
 * round; an RTU-backed request may remain pending across later rounds. */
#ifndef MODBUS_TCP_SERVER_H
#define MODBUS_TCP_SERVER_H
#include <stdbool.h>
#include <stdint.h>
#define MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS (95U)
#define MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN (0x4B41U)
#define MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN (0x4B44U)
#define MODBUS_TCP_DI_STOP_ACK_TOKEN (0x4B52U)

typedef enum {
    MODBUS_TCP_ADMISSION_DENIAL_NONE = 0,
    MODBUS_TCP_ADMISSION_DENIAL_OWNER_OTHER,
    MODBUS_TCP_ADMISSION_DENIAL_RECOVERY_REQUIRED,
    MODBUS_TCP_ADMISSION_DENIAL_LEASE_OR_SAFE
} modbus_tcp_admission_denial_reason_t;

typedef struct {
    uint32_t admitted_count;
    uint32_t denied_count;
    modbus_tcp_admission_denial_reason_t last_denial_reason;
    uint8_t last_denied_socket;
    uint32_t last_denied_generation;
    uint8_t last_denied_function;
    bool direct_owner_active;
    uint8_t direct_owner_socket;
    uint32_t direct_owner_generation;
    bool direct_rearm_required;
    bool safe_applied;
} modbus_tcp_admission_snapshot_t;

void modbus_tcp_server_init(void);
void modbus_tcp_server_tick(uint32_t now_ms);
void modbus_tcp_server_enter_safe_state(void);
/* True while a control ADU/response is queued or the shared RTU bridge is
 * active. Low-priority telemetry uses this as back-pressure. */
bool modbus_tcp_server_control_pending(void);
/* Diagnostic counters are debugger-readable and reset by server_init(). */
uint32_t modbus_tcp_server_stream_error_count(void);
uint32_t modbus_tcp_server_stale_response_count(void);
uint32_t modbus_tcp_server_safe_disconnect_count(void);
void modbus_tcp_server_get_admission_snapshot(
    modbus_tcp_admission_snapshot_t *snapshot);
#endif
