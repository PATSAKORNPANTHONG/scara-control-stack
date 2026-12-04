/*
 * Cooperative multi-socket W5500 manager.
 *
 * One context is maintained per TCP socket while their common SPI transport
 * is arbitrated round-robin. Register polling and SEND/RX processing are
 * spread across gateway ticks; there are no busy-wait loops.
 */
#include "w5500_manager.h"
#include "board_safe_state.h"
#include "gateway_spi_bus.h"
#include "gateway_config.h"
#include "gateway_rtos.h"
#include "modbus_protocol.h"
#include <stdio.h>
#include <string.h>

#if GATEWAY_W5500_SOCKET_COUNT < 1U || GATEWAY_W5500_SOCKET_COUNT > 8U
#error "GATEWAY_W5500_SOCKET_COUNT must be from 1 through 8"
#endif
#if GATEWAY_W5500_MODBUS_SOCKET_COUNT < 1U || GATEWAY_W5500_MODBUS_SOCKET_COUNT >= GATEWAY_W5500_SOCKET_COUNT
#error "Reserve at least one W5500 socket for telemetry"
#endif
#if GATEWAY_W5500_TELEMETRY_SOCKET >= GATEWAY_W5500_SOCKET_COUNT
#error "Telemetry socket index is outside the configured W5500 socket count"
#endif
#if GATEWAY_W5500_TELEMETRY_SOCKET < GATEWAY_W5500_MODBUS_SOCKET_COUNT
#error "Telemetry socket must not overlap a Modbus control socket"
#endif
#if GATEWAY_W5500_RELAY_SOCKET >= GATEWAY_W5500_SOCKET_COUNT
#error "Relay socket index is outside the configured W5500 socket count"
#endif
#if GATEWAY_W5500_RELAY_SOCKET < GATEWAY_W5500_MODBUS_SOCKET_COUNT
#error "Relay socket must not overlap a Modbus control socket"
#endif
#if GATEWAY_W5500_RELAY_SOCKET == GATEWAY_W5500_TELEMETRY_SOCKET
#error "Relay socket must not overlap the telemetry socket"
#endif
#if GATEWAY_W5500_SOCKET_BUFFER_KIB != 1U && GATEWAY_W5500_SOCKET_BUFFER_KIB != 2U && GATEWAY_W5500_SOCKET_BUFFER_KIB != 4U && GATEWAY_W5500_SOCKET_BUFFER_KIB != 8U && GATEWAY_W5500_SOCKET_BUFFER_KIB != 16U
#error "Unsupported W5500 socket buffer size"
#endif
#if (GATEWAY_W5500_SOCKET_COUNT * GATEWAY_W5500_SOCKET_BUFFER_KIB) > 16U
#error "Configured W5500 socket buffers exceed 16 KiB"
#endif

#define HW_SOCKET_COUNT       (8U)
#define COMMON_BSB            (0x00U)
#define SOCK_REG_BSB(n)       ((uint8_t)(1U + ((n) * 4U)))
#define SOCK_TX_BSB(n)        ((uint8_t)(2U + ((n) * 4U)))
#define SOCK_RX_BSB(n)        ((uint8_t)(3U + ((n) * 4U)))
#define MR                     (0x0000U)
#define MR_RST                 (0x80U)
#define GAR                    (0x0001U)
#define SUBR                   (0x0005U)
#define SHAR                   (0x0009U)
#define SIPR                   (0x000FU)
#define RTR                    (0x0019U)
#define RCR                    (0x001BU)
#define PHYCFGR                (0x002EU)
#define VERSIONR               (0x0039U)
#define Sn_MR                  (0x0000U)
#define Sn_CR                  (0x0001U)
#define Sn_IR                  (0x0002U)
#define Sn_SR                  (0x0003U)
#define Sn_PORT                (0x0004U)
#define Sn_DIPR                (0x000CU)
#define Sn_RXBUF_SIZE          (0x001EU)
#define Sn_TXBUF_SIZE          (0x001FU)
#define Sn_TX_FSR              (0x0020U)
#define Sn_TX_WR               (0x0024U)
#define Sn_RX_RSR              (0x0026U)
#define Sn_RX_RD               (0x0028U)

/* Phase 3: Batch register reads to reduce SPI transaction overhead.
 * Read Sn_TX_FSR + Sn_TX_WR + Sn_RX_RSR (8 bytes: 0x0020-0x0027) in one transaction.
 * Saves ~3-5ms per Modbus request by eliminating 2 SPI round-trips. */
#define Sn_TX_RX_BATCH_BASE    (0x0020U)
#define Sn_TX_RX_BATCH_SIZE    (8U)
#define BATCH_TX_FSR_OFFSET    (0U)
#define BATCH_TX_WR_OFFSET     (2U)
#define BATCH_RX_RSR_OFFSET    (6U)
#define MR_TCP                 (0x01U)
#define CR_OPEN                (0x01U)
#define CR_LISTEN              (0x02U)
#define CR_CLOSE               (0x10U)
#define CR_SEND                (0x20U)
#define CR_RECV                (0x40U)
/* W5500 Sn_MR.ND sends immediate ACKs for received TCP data. */
#define MR_ND                  (0x20U)
#define IR_SEND_OK             (0x10U)
#define IR_TIMEOUT             (0x08U)
#define SR_CLOSED              (0x00U)
#define SR_INIT                (0x13U)
#define SR_LISTEN              (0x14U)
#define SR_SYNRECV             (0x16U)
#define SR_EST                 (0x17U)
#define SR_FIN_WAIT            (0x18U)
#define SR_CLOSING              (0x1AU)
#define SR_TIME_WAIT            (0x1BU)
#define SR_CLOSE_WAIT          (0x1CU)
#define SR_LAST_ACK             (0x1DU)
#define PHY_LINK_BIT           (0x01U)
#define CHIP_BUFFER_SIZE       ((uint16_t)(GATEWAY_W5500_SOCKET_BUFFER_KIB * 1024U))
#define CHIP_BUFFER_MASK       ((uint16_t)(CHIP_BUFFER_SIZE - 1U))
#define IO_BUFFER_SIZE         (512U)
/* Reduced from 3U to 1U for lower latency. Single retry balances W5500 register
 * stability (datasheet warns about concurrent RX/TX updates) with speed.
 * Saves ~4-8 ms per Modbus transaction. */
#define STABLE_READ_LIMIT      (1U)
/* Keep the W5500 VDM header plus payload below the SCB11 64-byte FIFO depth.
 * This avoids a multi-interrupt PDL transfer for each long Modbus response;
 * Sn_TX_WR is still committed only after every chunk has been staged. */
#define W5500_SPI_SAFE_PAYLOAD_CHUNK (60U)
#define W5500_TX_DIAGNOSTIC_THRESHOLD_MS (20U)
#define W5500_LISTEN_STATUS_POLL_MS (10U)
#define LAN_RELAY_TIMEOUT_DIAG_MAGIC (0x524C5944U)

typedef enum {
    M_DISCOVER_START = 0, M_DISCOVER_WAIT,
    M_RESET_LOW, M_RESET_WAIT,
    M_SW_RESET_START, M_SW_RESET_WRITE_WAIT,
    M_SW_RESET_POLL_START, M_SW_RESET_POLL_WAIT,
    M_VERSION_START, M_VERSION_WAIT,
    M_VERSION_STRESS_START, M_VERSION_STRESS_WAIT,
    M_COMMON_START, M_COMMON_WAIT, M_MEMORY_START, M_MEMORY_WAIT,
    M_LINK_DOWN_START, M_LINK_DOWN_WAIT, M_LINK_STABLE_START,
    M_LINK_STABLE_WAIT, M_RUN
} manager_state_t;

typedef enum {
    S_DISABLED = 0, S_MODE_START, S_MODE_CLEAR_WAIT, S_MODE_WAIT,
    S_PORT_START, S_PORT_WAIT,
    S_CLOSE_START, S_COMMAND_WRITE_WAIT, S_COMMAND_POLL_START,
    S_COMMAND_POLL_WAIT, S_CLOSE_CHECK_START, S_CLOSE_CHECK_WAIT,
    S_OPEN_CHECK_START, S_OPEN_CHECK_WAIT, S_LISTEN_CHECK_START,
    S_LISTEN_CHECK_WAIT, S_RELAY_PEER_START, S_RELAY_PEER_WAIT,
    S_STATUS_START, S_STATUS_WAIT,
    S_TX_FSR1_START, S_TX_FSR1_WAIT, S_TX_FSR2_START, S_TX_FSR2_WAIT,
    S_TX_WR_START, S_TX_WR_WAIT, S_TX_BUF1_START, S_TX_BUF1_WAIT,
    S_TX_BUF2_START, S_TX_BUF2_WAIT, S_TX_WR_SET_START, S_TX_WR_SET_WAIT,
    S_TX_IR_START, S_TX_IR_WAIT, S_TX_IR_CLEAR_WAIT,
    S_RX_RSR1_START, S_RX_RSR1_WAIT, S_RX_RSR2_START, S_RX_RSR2_WAIT,
    S_RX_RD_START, S_RX_RD_WAIT, S_RX_BUF1_START, S_RX_BUF1_WAIT,
    S_RX_BUF2_START, S_RX_BUF2_WAIT, S_RX_RD_SET_START, S_RX_RD_SET_WAIT,
    S_RELAY_RETRY_WAIT,
    S_RELAY_TX_IR_START, S_RELAY_TX_IR_WAIT, S_RELAY_TX_IR_CLEAR_WAIT
} socket_state_t;

typedef enum {
    ACTION_OPEN = 0, ACTION_LISTEN, ACTION_CLOSE_REOPEN,
    ACTION_CLOSE_LINK, ACTION_SEND, ACTION_RECEIVE
} command_action_t;

typedef enum { OWNER_NONE = 0, OWNER_MANAGER, OWNER_PHY, OWNER_SOCKET } owner_t;

typedef struct {
    uint8_t bsb;
    uint16_t address;
    uint8_t length;
    uint8_t data[6];
} init_write_t;

typedef struct {
    socket_state_t state;
    command_action_t action;
    bool online;
    bool established;
    bool close_requested;
    bool tx_pending;
    uint8_t tx[IO_BUFFER_SIZE];
    size_t tx_length;
    uint8_t rx[IO_BUFFER_SIZE];
    size_t rx_length;
    size_t rx_pending_length;
    uint8_t reg[2];
    uint8_t batch_reg[Sn_TX_RX_BATCH_SIZE];  /* Phase 3: batched register buffer */
    uint8_t peer_ip[4];
    bool relay_peer_validated;
    uint8_t stable_attempts;
    uint16_t size_first;
    uint16_t size_second;
    uint16_t pointer;
    size_t tx_offset;
    size_t first_chunk;
    uint32_t deadline_ms;
    uint32_t command_write_done_ms;
    uint8_t command_poll_count;
    uint8_t command_last_cr;
    uint32_t next_status_ms;
    uint32_t last_activity_ms;
    uint32_t abnormal_status_since_ms;
    bool abnormal_status_active;
#if GATEWAY_W5500_DIAGNOSTICS
    bool tx_diag_valid;
    bool tx_diag_staged;
    bool tx_diag_committed;
    bool tx_diag_cr_send_done;
    uint16_t tx_diag_tid;
    uint8_t tx_diag_unit;
    uint8_t tx_diag_function;
    uint32_t tx_diag_stage_start_ms;
    uint32_t tx_diag_commit_ms;
    uint32_t tx_diag_cr_send_ms;
    bool tx_diag_timing_valid;
    uint32_t tx_diag_frame_complete_ms;
    uint32_t tx_diag_dispatch_ms;
    uint32_t tx_diag_response_ready_ms;
    uint8_t relay_diag_valid_flags;
    uint8_t relay_diag_preflight_ir;
    uint8_t relay_diag_post_ir;
    uint8_t relay_diag_tx_preview_length;
    uint8_t relay_diag_tx_preview[3];
    uint32_t relay_diag_tx_length;
    uint32_t relay_diag_generation;
    uint32_t relay_diag_preflight_ms;
    uint32_t relay_diag_cr_send_ms;
    uint32_t relay_diag_post_ir_ms;
#endif
} socket_context_t;

static const init_write_t common_init[] = {
    {COMMON_BSB, GAR, 4U, {GATEWAY_W5500_IP0, GATEWAY_W5500_IP1, GATEWAY_W5500_IP2, 1U}},
    {COMMON_BSB, SUBR, 4U, {255U, 255U, 255U, 0U}},
    {COMMON_BSB, SHAR, 6U, {0x02U, 0x00U, 0x00U, 0xE8U, 0x40U, 0x50U}},
    {COMMON_BSB, SIPR, 4U, {GATEWAY_W5500_IP0, GATEWAY_W5500_IP1, GATEWAY_W5500_IP2, GATEWAY_W5500_IP3}},
    {COMMON_BSB, RTR, 2U, {(uint8_t)(GATEWAY_W5500_RTR_100US >> 8U), (uint8_t)GATEWAY_W5500_RTR_100US}},
    {COMMON_BSB, RCR, 1U, {(uint8_t)GATEWAY_W5500_RCR}}
};

static manager_state_t manager_state;
static socket_context_t sockets[GATEWAY_W5500_SOCKET_COUNT];
static uint32_t socket_generation[GATEWAY_W5500_SOCKET_COUNT];
static owner_t operation_owner;
static bool operation_pending;
static bool operation_is_read;
static uint8_t active_socket;
static uint8_t service_cursor;
static uint8_t init_index;
static uint8_t memory_index;
static uint8_t version;
static uint8_t common_reg[6];
static uint8_t spi_tx[IO_BUFFER_SIZE + 3U];
static uint8_t spi_rx[IO_BUFFER_SIZE + 3U];
static uint8_t *read_destination;
static size_t operation_length;
static bool phy_link;
static bool phy_monitor_enabled;
static bool closing_for_link;
static uint32_t manager_deadline_ms;
static uint32_t discovery_next_probe_ms;
static uint32_t discovery_next_report_ms;
static uint32_t sw_reset_next_poll_ms;
static uint32_t next_phy_poll_ms;
static uint32_t link_candidate_ms;
static uint32_t post_reset_wait_ms;
static uint32_t restart_count;
static w5500_restart_reason_t last_restart_reason;
static uint8_t version_stress_value;
static uint32_t version_stress_completed;
static uint32_t version_stress_failures;

static uint16_t configured_socket_port(uint8_t index)
{
    if (index == GATEWAY_W5500_TELEMETRY_SOCKET)
        return GATEWAY_W5500_TELEMETRY_PORT;
    if (index == GATEWAY_W5500_RELAY_SOCKET)
        return GATEWAY_W5500_RELAY_PORT;
    return GATEWAY_W5500_TCP_PORT;
}

static bool reached(uint32_t now, uint32_t deadline)
{
    return (int32_t)(now - deadline) >= 0;
}

/* Treat consecutive non-operational Sn_SR samples as one abnormal episode.
 * Returning to LISTEN or EST clears it; changing between abnormal values does
 * not extend the recovery budget. */
static bool abnormal_status_expired(socket_context_t *socket,
                                    uint32_t now_ms)
{
    if (!socket->abnormal_status_active) {
        socket->abnormal_status_active = true;
        socket->abnormal_status_since_ms = now_ms;
        return false;
    }
    return reached(now_ms, socket->abnormal_status_since_ms +
                            GATEWAY_W5500_SOCKET_IDLE_TIMEOUT_MS);
}

static void clear_abnormal_status(socket_context_t *socket)
{
    socket->abnormal_status_active = false;
    socket->abnormal_status_since_ms = 0U;
}

static uint16_t get_be16(const uint8_t data[2])
{
    return (uint16_t)(((uint16_t)data[0] << 8U) | data[1]);
}

static void put_be16(uint8_t data[2], uint16_t value)
{
    data[0] = (uint8_t)(value >> 8U);
    data[1] = (uint8_t)value;
}

#if GATEWAY_W5500_DIAGNOSTICS
static void log_relay_send_timeout(uint8_t index,
                                   gateway_diag_event_t event,
                                   uint32_t now_ms)
{
    const socket_context_t *socket = &sockets[index];
    gateway_timing_diagnostic_t record;
    const uint32_t cr_send_age_ms =
        now_ms - socket->command_write_done_ms;
    const bool deadline_expired = reached(now_ms, socket->deadline_ms);
    const uint32_t deadline_remaining_ms = deadline_expired
        ? 0U : socket->deadline_ms - now_ms;
    const uint32_t deadline_overdue_ms = deadline_expired
        ? now_ms - socket->deadline_ms : 0U;
    const bool tx_bounds_valid = socket->tx_length <= IO_BUFFER_SIZE &&
                                 socket->tx_offset <= socket->tx_length;
    const bool pre_send = socket->state == S_RELAY_TX_IR_WAIT;
    const bool send_ir_snapshot_valid =
        event == GATEWAY_DIAG_EVENT_SEND_TIMEOUT &&
        (socket->state == S_TX_IR_WAIT || pre_send);
    const size_t tx_length = socket->tx_length <= IO_BUFFER_SIZE
        ? socket->tx_length : IO_BUFFER_SIZE;
    const size_t tx_offset = socket->tx_offset <= tx_length
        ? socket->tx_offset : tx_length;

    memset(&record, 0, sizeof(record));
    record.event = (uint8_t)event;
    record.observed_ms = now_ms;
    record.socket_index = index;
    record.stage_flags = pre_send ? 0U : GATEWAY_TIMING_DIAG_CR_SEND_VALID;
    record.cr_send_to_observation_ms = pre_send ? -1 : (int32_t)cr_send_age_ms;
    /* Event-specific bounded socket context for a relay send timeout. The
     * timing task owns formatting; no synchronous console output or SPI reads
     * are performed in the communication task. */
    record.detail_a = socket_generation[index];
    record.detail_b = (uint32_t)socket->state;
    record.detail_c = (uint32_t)socket->action;
    record.detail_d = socket->established ? 1U : 0U;
    record.detail_e = socket->relay_peer_validated ? 1U : 0U;
    record.detail_f = socket->tx_pending ? 1U : 0U;
    record.detail_g = (uint32_t)tx_offset;
    record.detail_h = (uint32_t)tx_length;
    record.detail_i = tx_bounds_valid ? 1U : 0U;
    record.detail_j = (uint32_t)socket->command_last_cr;
    record.detail_k = (uint32_t)socket->command_poll_count;
    record.detail_l = pre_send ? 0U : deadline_remaining_ms;
    record.detail_m = pre_send ? 0U : deadline_overdue_ms;
    record.detail_n = send_ir_snapshot_valid ? 1U : 0U;
    record.detail_o = send_ir_snapshot_valid ? (uint32_t)socket->reg[0] : 0U;
    record.detail_r = LAN_RELAY_TIMEOUT_DIAG_MAGIC;
    record.relay_valid_flags = socket->relay_diag_valid_flags;
    record.relay_preflight_ir = socket->relay_diag_preflight_ir;
    record.relay_post_ir = socket->relay_diag_post_ir;
    record.relay_tx_preview_length = socket->relay_diag_tx_preview_length;
    if (record.relay_tx_preview_length > sizeof(record.relay_tx_preview))
        record.relay_tx_preview_length =
            (uint8_t)sizeof(record.relay_tx_preview);
    memcpy(record.relay_tx_preview, socket->relay_diag_tx_preview,
           record.relay_tx_preview_length);
    record.relay_tx_length = socket->relay_diag_tx_length;
    record.relay_preflight_ms = socket->relay_diag_preflight_ms;
    record.relay_cr_send_ms = socket->relay_diag_cr_send_ms;
    record.relay_post_ir_ms = socket->relay_diag_post_ir_ms;
    /* The session generation is latched when this particular command is
     * accepted, so a later socket lifecycle change cannot relabel its trace. */
    record.detail_a = socket->relay_diag_generation;
    (void)gateway_rtos_timing_diagnostic_enqueue(&record);
}

static void log_tx_diagnostic(uint8_t index, gateway_diag_event_t event,
                              uint32_t now_ms)
{
    socket_context_t *socket = &sockets[index];
    gateway_timing_diagnostic_t record;
    const int32_t frame_to_dispatch_ms = socket->tx_diag_timing_valid
        ? (int32_t)(socket->tx_diag_dispatch_ms -
                    socket->tx_diag_frame_complete_ms) : -1;
    const int32_t dispatch_to_ready_ms = socket->tx_diag_timing_valid
        ? (int32_t)(socket->tx_diag_response_ready_ms -
                    socket->tx_diag_dispatch_ms) : -1;
    const int32_t ready_to_stage_ms =
        socket->tx_diag_timing_valid && socket->tx_diag_staged
        ? (int32_t)(socket->tx_diag_stage_start_ms -
                    socket->tx_diag_response_ready_ms) : -1;
    const int32_t stage_to_commit_ms =
        socket->tx_diag_staged && socket->tx_diag_committed
        ? (int32_t)(socket->tx_diag_commit_ms -
                    socket->tx_diag_stage_start_ms) : -1;
    const int32_t commit_to_cr_send_ms =
        socket->tx_diag_committed && socket->tx_diag_cr_send_done
        ? (int32_t)(socket->tx_diag_cr_send_ms -
                    socket->tx_diag_commit_ms) : -1;
    const int32_t cr_send_to_observation_ms = socket->tx_diag_cr_send_done
        ? (int32_t)(now_ms - socket->tx_diag_cr_send_ms) : -1;
    const int32_t ready_to_observation_ms = socket->tx_diag_timing_valid
        ? (int32_t)(now_ms - socket->tx_diag_response_ready_ms) : -1;
    const int32_t frame_to_observation_ms = socket->tx_diag_timing_valid
        ? (int32_t)(now_ms - socket->tx_diag_frame_complete_ms) : -1;

    if (!socket->tx_diag_valid) return;

    memset(&record, 0, sizeof(record));
    record.observed_ms = now_ms;
    record.transaction_id = socket->tx_diag_tid;
    record.event = (uint8_t)event;
    record.socket_index = index;
    record.unit_id = socket->tx_diag_unit;
    record.function_code = socket->tx_diag_function;
    record.stage_flags =
        (socket->tx_diag_staged ? GATEWAY_TIMING_DIAG_TX_STAGE_VALID : 0U) |
        (socket->tx_diag_committed
             ? GATEWAY_TIMING_DIAG_TX_COMMIT_VALID : 0U) |
        (socket->tx_diag_cr_send_done
             ? GATEWAY_TIMING_DIAG_CR_SEND_VALID : 0U);
    record.frame_complete_to_dispatch_ms = frame_to_dispatch_ms;
    record.dispatch_to_ready_ms = dispatch_to_ready_ms;
    record.ready_to_stage_ms = ready_to_stage_ms;
    record.stage_to_commit_ms = stage_to_commit_ms;
    record.commit_to_cr_send_ms = commit_to_cr_send_ms;
    record.cr_send_to_observation_ms = cr_send_to_observation_ms;
    record.ready_to_observation_ms = ready_to_observation_ms;
    record.frame_complete_to_observation_ms = frame_to_observation_ms;
    (void)gateway_rtos_timing_diagnostic_enqueue(&record);
    socket->tx_diag_valid = false;
}

#endif

static bool start_read(uint8_t bsb, uint16_t address, uint8_t *destination,
                       size_t length, owner_t owner, uint32_t now_ms)
{
    if (operation_pending || !destination || length == 0U || length > IO_BUFFER_SIZE)
        return false;
    memset(spi_tx, 0, length + 3U);
    spi_tx[0] = (uint8_t)(address >> 8U);
    spi_tx[1] = (uint8_t)address;
    spi_tx[2] = (uint8_t)(bsb << 3U);
    read_destination = destination;
    operation_length = length;
    operation_is_read = true;
    operation_owner = owner;
    if (!gateway_spi_bus_start_transfer(spi_tx, spi_rx, length + 3U, now_ms)) {
        operation_owner = OWNER_NONE;
        return false;
    }
    operation_pending = true;
    return true;
}

static bool start_write(uint8_t bsb, uint16_t address, const uint8_t *source,
                        size_t length, owner_t owner, uint32_t now_ms)
{
    if (operation_pending || !source || length == 0U || length > IO_BUFFER_SIZE)
        return false;
    spi_tx[0] = (uint8_t)(address >> 8U);
    spi_tx[1] = (uint8_t)address;
    spi_tx[2] = (uint8_t)((bsb << 3U) | 0x04U);
    memcpy(&spi_tx[3], source, length);
    read_destination = NULL;
    operation_length = length;
    operation_is_read = false;
    operation_owner = owner;
    if (!gateway_spi_bus_start_transfer(spi_tx, spi_rx, length + 3U, now_ms)) {
        operation_owner = OWNER_NONE;
        return false;
    }
    operation_pending = true;
    return true;
}

static bool start_tx_buffer_chunk(uint8_t index, socket_context_t *socket,
                                  uint32_t now_ms)
{
    size_t ring_offset;
    size_t remaining;
    size_t until_wrap;
    size_t chunk_length;

    if (socket == NULL || socket->tx_offset >= socket->tx_length) return false;

    ring_offset = (size_t)((socket->pointer + socket->tx_offset) &
                           CHIP_BUFFER_MASK);
    remaining = socket->tx_length - socket->tx_offset;
    until_wrap = (size_t)CHIP_BUFFER_SIZE - ring_offset;
    chunk_length = remaining;
    if (chunk_length > until_wrap) chunk_length = until_wrap;
    if (chunk_length > W5500_SPI_SAFE_PAYLOAD_CHUNK)
        chunk_length = W5500_SPI_SAFE_PAYLOAD_CHUNK;

    if (!start_write(SOCK_TX_BSB(index), (uint16_t)ring_offset,
                     &socket->tx[socket->tx_offset], chunk_length,
                     OWNER_SOCKET, now_ms))
        return false;

    socket->first_chunk = chunk_length;
    return true;
}

static bool write8(uint8_t bsb, uint16_t address, uint8_t value,
                   owner_t owner, uint32_t now_ms)
{
    return start_write(bsb, address, &value, 1U, owner, now_ms);
}

static bool write16(uint8_t bsb, uint16_t address, uint16_t value,
                    owner_t owner, uint32_t now_ms)
{
    uint8_t data[2];
    put_be16(data, value);
    return start_write(bsb, address, data, 2U, owner, now_ms);
}

static void clear_socket(socket_context_t *socket)
{
    socket->online = false;
    socket->established = false;
    socket->close_requested = false;
    socket->tx_pending = false;
    socket->tx_length = 0U;
    socket->tx_offset = 0U;
    socket->rx_length = 0U;
    socket->rx_pending_length = 0U;
    memset(socket->peer_ip, 0, sizeof(socket->peer_ip));
    socket->relay_peer_validated = false;
    clear_abnormal_status(socket);
#if GATEWAY_W5500_DIAGNOSTICS
    socket->tx_diag_valid = false;
    socket->tx_diag_timing_valid = false;
    socket->relay_diag_valid_flags = 0U;
#endif
}

static void reset_socket_contexts(void)
{
    memset(sockets, 0, sizeof(sockets));
    for (uint8_t i = 0U; i < GATEWAY_W5500_SOCKET_COUNT; ++i)
        sockets[i].state = S_MODE_START;
    active_socket = 0U;
    service_cursor = 0U;
    closing_for_link = false;
}

static void note_new_connection(uint8_t index, uint32_t now_ms)
{
    socket_generation[index]++;
    /* Reserve zero as the never-connected value even after uint32_t wrap. */
    if (socket_generation[index] == 0U) socket_generation[index] = 1U;
    sockets[index].last_activity_ms = now_ms;
}

static void restart_manager(w5500_restart_reason_t reason, uint32_t now_ms)
{
#if GATEWAY_W5500_DIAGNOSTICS
    gateway_spi_diagnostics_t spi_diag;
    gateway_spi_bus_get_diagnostics(&spi_diag);
    {
        const socket_context_t *socket = active_socket < GATEWAY_W5500_SOCKET_COUNT
                                             ? &sockets[active_socket] : NULL;
        const bool socket_deadline_active =
            socket != NULL &&
            (socket->state == S_COMMAND_POLL_START ||
             socket->state == S_CLOSE_CHECK_START);
        const uint32_t deadline_overdue_ms =
            socket_deadline_active && reached(now_ms, socket->deadline_ms)
                ? now_ms - socket->deadline_ms : 0U;
        if (reason == W5500_RESTART_COMMAND_TIMEOUT && socket != NULL &&
            socket->action == ACTION_SEND)
            log_tx_diagnostic(active_socket,
                              GATEWAY_DIAG_EVENT_SEND_COMMAND_TIMEOUT, now_ms);
        {
            gateway_timing_diagnostic_t record;
            memset(&record, 0, sizeof(record));
            record.event = GATEWAY_DIAG_EVENT_W5500_RESTART;
            record.observed_ms = now_ms;
            record.socket_index = active_socket;
            record.detail_manager_state = (uint8_t)manager_state;
            record.detail_socket_state = socket != NULL
                                             ? (uint8_t)socket->state : 0U;
            record.detail_action = socket != NULL
                                       ? (uint8_t)socket->action : 0U;
            record.detail_a = (uint32_t)reason;
            record.detail_b = restart_count + 1U;
            record.detail_c = socket != NULL ? socket->deadline_ms : 0U;
            record.detail_d = deadline_overdue_ms;
            record.detail_e = socket != NULL && socket_deadline_active
                                  ? now_ms - socket->command_write_done_ms : 0U;
            record.detail_f = socket != NULL ? (uint32_t)socket->tx_length : 0U;
            record.detail_g = socket != NULL ? (uint32_t)socket->rx_length : 0U;
            record.detail_h = socket != NULL
                                  ? (uint32_t)socket->rx_pending_length : 0U;
            record.detail_tid = socket != NULL ? socket->command_poll_count : 0U;
            record.detail_local_tid = (uint16_t)operation_length;
            record.detail_socket = socket != NULL ? socket->command_last_cr : 0U;
            record.detail_unit = socket != NULL ? socket->reg[0] : 0U;
            record.detail_function = socket != NULL && socket->tx_pending ? 1U : 0U;
            record.detail_previous_function = operation_pending ? 1U : 0U;
            record.detail_local_tx_valid = (uint8_t)operation_owner;
            record.detail_local_socket = version;
            record.detail_spi_byte0 = spi_tx[0];
            record.detail_spi_byte1 = spi_tx[1];
            record.detail_spi_byte2 = spi_tx[2];
            (void)gateway_rtos_timing_diagnostic_enqueue(&record);

            memset(&record, 0, sizeof(record));
            record.event = GATEWAY_DIAG_EVENT_W5500_SPI_STATS;
            record.observed_ms = now_ms;
            record.detail_a = spi_diag.interrupt_transfers;
            record.detail_b = spi_diag.interrupt_bytes;
            record.detail_c = spi_diag.dma_transfers;
            record.detail_d = spi_diag.dma_bytes;
            record.detail_e = spi_diag.dma_errors;
            record.detail_f = spi_diag.dma_fallbacks;
            record.detail_g = spi_diag.dma_last_tx_cause;
            record.detail_h = spi_diag.dma_last_rx_cause;
            (void)gateway_rtos_timing_diagnostic_enqueue(&record);

            if (reason == W5500_RESTART_SPI_TIMEOUT) {
                memset(&record, 0, sizeof(record));
                record.event = GATEWAY_DIAG_EVENT_W5500_SPI_TIMEOUT;
                record.observed_ms = now_ms;
                record.socket_index = active_socket;
                record.detail_a = spi_diag.last_timeout_bsb;
                record.detail_b = spi_diag.last_timeout_address;
                record.detail_c = spi_diag.last_timeout_write;
                record.detail_d = spi_diag.last_timeout_length;
                record.detail_e = spi_diag.last_timeout_elapsed_ms;
                record.detail_f = gateway_spi_bus_clock_hz();
                record.detail_g = spi_diag.last_timeout_dma;
                record.detail_h = spi_diag.last_timeout_callback_count;
                record.detail_i = spi_diag.last_timeout_callback_events;
                record.detail_j = spi_diag.last_timeout_transfer_event;
                record.detail_k = spi_diag.last_timeout_transfer_status;
                record.detail_l = spi_diag.last_timeout_tx_remaining;
                record.detail_m = spi_diag.last_timeout_rx_remaining;
                record.detail_n = spi_diag.last_timeout_tx_fifo_count;
                record.detail_o = spi_diag.last_timeout_rx_fifo_count;
                record.detail_p = spi_diag.last_timeout_tx_fifo_status;
                record.detail_q = spi_diag.last_timeout_rx_fifo_status;
                record.detail_r = spi_diag.last_timeout_irq_pending;
                (void)gateway_rtos_timing_diagnostic_enqueue(&record);
            }
        }
    }
#endif
    restart_count++;
    last_restart_reason = reason;
    memset(sockets, 0, sizeof(sockets));
    phy_link = false;
    phy_monitor_enabled = false;
    closing_for_link = false;
    operation_pending = false;
    operation_owner = OWNER_NONE;
    board_w5500_set_reset(true);
    manager_deadline_ms = now_ms + GATEWAY_W5500_RESET_LOW_MS;
    post_reset_wait_ms = GATEWAY_W5500_RETRY_BACKOFF_MS;
    manager_state = M_RESET_LOW;
}

static bool begin_command(uint8_t index, uint8_t command,
                          command_action_t action, uint32_t now_ms)
{
    socket_context_t *socket = &sockets[index];
    if (!write8(SOCK_REG_BSB(index), Sn_CR, command, OWNER_SOCKET, now_ms))
        return false;
    socket->action = action;
    /* Start the command-clear deadline after its SPI write completes; task
     * scheduling time before that completion is not W5500 command time. */
    socket->command_write_done_ms = 0U;
    socket->command_poll_count = 0U;
    socket->command_last_cr = 0xFFU;
    socket->state = S_COMMAND_WRITE_WAIT;
    return true;
}

#if GATEWAY_W5500_DIAGNOSTICS
static uint32_t deferred_close_reason(const char *why)
{
    if (strcmp(why, "MALFORMED_STREAM") == 0)
        return GATEWAY_W5500_CLOSE_MALFORMED_STREAM;
    if (strcmp(why, "MODBUS_IDLE_TIMEOUT") == 0)
        return GATEWAY_W5500_CLOSE_MODBUS_IDLE_TIMEOUT;
    if (strcmp(why, "ABNORMAL_SOCKET_STATUS") == 0)
        return GATEWAY_W5500_CLOSE_ABNORMAL_STATUS;
    if (strcmp(why, "SEND_DEADLINE") == 0)
        return GATEWAY_W5500_CLOSE_SEND_DEADLINE;
    if (strcmp(why, "SEND_TIMEOUT") == 0)
        return GATEWAY_W5500_CLOSE_SEND_TIMEOUT;
    if (strcmp(why, "PEER_CLOSE_WAIT") == 0)
        return GATEWAY_W5500_CLOSE_PEER;
    return GATEWAY_W5500_CLOSE_OTHER;
}
#endif

static void force_close(uint8_t index, const char *why,
                        command_action_t action, uint32_t now_ms)
{
    const bool abnormal_status_close =
        strcmp(why, "ABNORMAL_SOCKET_STATUS") == 0;
    const uint8_t observed_status = sockets[index].reg[0];
    const uint32_t abnormal_status_dwell_ms =
        abnormal_status_close && sockets[index].abnormal_status_active
            ? now_ms - sockets[index].abnormal_status_since_ms : 0U;
    clear_socket(&sockets[index]);
#if GATEWAY_W5500_DIAGNOSTICS
    {
        gateway_timing_diagnostic_t record;
        memset(&record, 0, sizeof(record));
        record.event = GATEWAY_DIAG_EVENT_W5500_CLOSE;
        record.observed_ms = now_ms;
        record.socket_index = index;
        record.detail_a = deferred_close_reason(why);
        if (abnormal_status_close) {
            record.detail_b = observed_status;
            record.detail_c = abnormal_status_dwell_ms;
        }
        (void)gateway_rtos_timing_diagnostic_enqueue(&record);
    }
#else
    (void)why;
    (void)abnormal_status_close;
    (void)observed_status;
    (void)abnormal_status_dwell_ms;
#endif
    if (!begin_command(index, CR_CLOSE, action, now_ms))
        restart_manager(W5500_RESTART_SPI_ERROR, now_ms);
}

/* Failures confined to the optional relay socket must not reset healthy
 * Modbus clients or the robot command path. Shared SPI errors still use the
 * manager-wide restart path in w5500_manager_tick(). */
static void recover_relay_socket(uint8_t index, const char *why,
                                 uint32_t now_ms)
{
    socket_context_t *socket = &sockets[index];

    if (socket->action == ACTION_CLOSE_LINK || closing_for_link) {
        clear_socket(socket);
        socket->state = S_DISABLED;
        return;
    }
    if (socket->action == ACTION_CLOSE_REOPEN) {
        clear_socket(socket);
        socket->deadline_ms = now_ms + GATEWAY_W5500_RETRY_BACKOFF_MS;
        socket->state = S_RELAY_RETRY_WAIT;
        return;
    }
    force_close(index, why, ACTION_CLOSE_REOPEN, now_ms);
}

static void command_done(uint8_t index, uint32_t now_ms)
{
    socket_context_t *socket = &sockets[index];
    switch (socket->action) {
    case ACTION_OPEN:
        socket->deadline_ms = now_ms + GATEWAY_W5500_COMMAND_TIMEOUT_MS;
        socket->state = S_OPEN_CHECK_START;
        break;
    case ACTION_LISTEN: socket->state = S_LISTEN_CHECK_START; break;
    case ACTION_CLOSE_REOPEN:
    case ACTION_CLOSE_LINK:
        socket->deadline_ms = now_ms + GATEWAY_W5500_COMMAND_TIMEOUT_MS;
        socket->state = S_CLOSE_CHECK_START;
        break;
    case ACTION_SEND:
        socket->deadline_ms = now_ms + GATEWAY_W5500_SEND_TIMEOUT_MS;
        socket->state = S_TX_IR_START;
        break;
    case ACTION_RECEIVE:
        socket->rx_length = socket->rx_pending_length;
        socket->rx_pending_length = 0U;
        socket->state = S_STATUS_START;
        break;
    }
}

static bool socket_state_is_tx(socket_state_t state)
{
    switch (state) {
    case S_TX_FSR1_START:
    case S_TX_FSR1_WAIT:
    case S_TX_FSR2_START:
    case S_TX_FSR2_WAIT:
    case S_TX_WR_START:
    case S_TX_WR_WAIT:
    case S_TX_BUF1_START:
    case S_TX_BUF1_WAIT:
    case S_TX_BUF2_START:
    case S_TX_BUF2_WAIT:
    case S_TX_WR_SET_START:
    case S_TX_WR_SET_WAIT:
    case S_TX_IR_START:
    case S_TX_IR_WAIT:
    case S_TX_IR_CLEAR_WAIT:
    case S_RELAY_TX_IR_START:
    case S_RELAY_TX_IR_WAIT:
    case S_RELAY_TX_IR_CLEAR_WAIT:
        return true;
    default:
        return false;
    }
}

static void socket_step(uint8_t index, uint32_t now_ms, bool completed)
{
    socket_context_t *s = &sockets[index];
    const uint8_t rb = SOCK_REG_BSB(index);

    /* A malformed-stream close can arrive while a segmented TX is between
     * asynchronous SPI operations. socket_step() runs only when no SPI op is
     * outstanding (or after its completion), so abort TX before advancing
     * Sn_TX_WR or issuing SEND. The uncommitted bytes are discarded by CLOSE. */
    if (s->close_requested &&
        (s->state == S_STATUS_START || socket_state_is_tx(s->state))) {
        force_close(index, "MALFORMED_STREAM", ACTION_CLOSE_REOPEN, now_ms);
        return;
    }

    switch (s->state) {
    case S_DISABLED: break;
    case S_MODE_START:
        /* Discard prior-session W1C flags only after this socket is closed. */
        if (write8(rb, Sn_IR, 0xFFU, OWNER_SOCKET, now_ms))
            s->state = S_MODE_CLEAR_WAIT;
        break;
    case S_MODE_CLEAR_WAIT:
        if (completed && write8(rb, Sn_MR,
                   (uint8_t)(MR_TCP |
                       (index < GATEWAY_W5500_MODBUS_SOCKET_COUNT ? MR_ND : 0U)),
                   OWNER_SOCKET, now_ms))
            s->state = S_MODE_WAIT;
        break;
    case S_MODE_WAIT:
        if (completed) s->state = S_PORT_START;
        break;
    case S_PORT_START:
        if (write16(rb, Sn_PORT, configured_socket_port(index), OWNER_SOCKET,
                    now_ms))
            s->state = S_PORT_WAIT;
        break;
    case S_PORT_WAIT:
        if (completed && !begin_command(index, CR_OPEN, ACTION_OPEN, now_ms)) restart_manager(W5500_RESTART_SPI_ERROR, now_ms);
        break;
    case S_CLOSE_START:
        if (!begin_command(index, CR_CLOSE, ACTION_CLOSE_LINK, now_ms)) restart_manager(W5500_RESTART_SPI_ERROR, now_ms);
        break;
    case S_COMMAND_WRITE_WAIT:
        if (completed) {
            s->command_write_done_ms = now_ms;
#if GATEWAY_W5500_DIAGNOSTICS
            if (s->action == ACTION_SEND && s->tx_diag_valid) {
                s->tx_diag_cr_send_ms = now_ms;
                s->tx_diag_cr_send_done = true;
            }
            if (s->action == ACTION_SEND &&
                w5500_manager_socket_is_relay(index)) {
                s->relay_diag_cr_send_ms = now_ms;
                s->relay_diag_valid_flags |= RELAY_DIAG_CR_SEND_VALID;
            }
#endif
            s->deadline_ms = now_ms + GATEWAY_W5500_COMMAND_TIMEOUT_MS;
            s->state = S_COMMAND_POLL_START;
        }
        break;
    case S_COMMAND_POLL_START:
        if (reached(now_ms, s->deadline_ms)) {
            if (w5500_manager_socket_is_relay(index)) {
                if (s->action == ACTION_SEND) {
#if GATEWAY_W5500_DIAGNOSTICS
                    log_relay_send_timeout(
                        index, GATEWAY_DIAG_EVENT_SEND_COMMAND_TIMEOUT,
                        now_ms);
#endif
                }
                recover_relay_socket(index,
                    s->action == ACTION_SEND ? "SEND_TIMEOUT"
                                             : "ABNORMAL_SOCKET_STATUS",
                    now_ms);
            } else {
                restart_manager(W5500_RESTART_COMMAND_TIMEOUT, now_ms);
            }
        }
        else if (start_read(rb, Sn_CR, s->reg, 1U, OWNER_SOCKET, now_ms)) s->state = S_COMMAND_POLL_WAIT;
        break;
    case S_COMMAND_POLL_WAIT:
        if (completed) {
            s->command_poll_count++;
            s->command_last_cr = s->reg[0];
            if (s->reg[0] == 0U) command_done(index, now_ms);
            else s->state = S_COMMAND_POLL_START;
        }
        break;
    case S_CLOSE_CHECK_START:
        if (reached(now_ms, s->deadline_ms)) {
            if (w5500_manager_socket_is_relay(index))
                recover_relay_socket(index, "ABNORMAL_SOCKET_STATUS",
                                     now_ms);
            else
                restart_manager(W5500_RESTART_COMMAND_TIMEOUT, now_ms);
        }
        else if (start_read(rb, Sn_SR, s->reg, 1U, OWNER_SOCKET, now_ms)) s->state = S_CLOSE_CHECK_WAIT;
        break;
    case S_CLOSE_CHECK_WAIT:
        if (completed) { if (s->reg[0] == SR_CLOSED) s->state = s->action == ACTION_CLOSE_LINK ? S_DISABLED : S_MODE_START; else s->state = S_CLOSE_CHECK_START; }
        break;
    case S_OPEN_CHECK_START:
        if (start_read(rb, Sn_SR, s->reg, 1U, OWNER_SOCKET, now_ms)) s->state = S_OPEN_CHECK_WAIT;
        break;
    case S_OPEN_CHECK_WAIT:
        if (!completed) break;
        if (s->reg[0] == SR_INIT) { if (!begin_command(index, CR_LISTEN, ACTION_LISTEN, now_ms)) restart_manager(W5500_RESTART_SPI_ERROR, now_ms); }
        else if (s->reg[0] == SR_CLOSED && !reached(now_ms, s->deadline_ms)) s->state = S_OPEN_CHECK_START;
        else if (w5500_manager_socket_is_relay(index))
            recover_relay_socket(index, "ABNORMAL_SOCKET_STATUS", now_ms);
        else
            restart_manager(W5500_RESTART_OPEN_STATUS, now_ms);
        break;
    case S_LISTEN_CHECK_START:
        if (start_read(rb, Sn_SR, s->reg, 1U, OWNER_SOCKET, now_ms)) s->state = S_LISTEN_CHECK_WAIT;
        break;
    case S_LISTEN_CHECK_WAIT:
        if (!completed) break;
        if (s->reg[0] == SR_LISTEN || s->reg[0] == SR_EST) {
            clear_abnormal_status(s);
            s->online = true;
            if (s->reg[0] == SR_LISTEN)
                s->next_status_ms = now_ms + W5500_LISTEN_STATUS_POLL_MS;
            if (s->reg[0] == SR_EST &&
                w5500_manager_socket_is_relay(index)) {
                /* Do not expose an arbitrary TCP peer as the relay client.
                 * Read Sn_DIPR asynchronously, then confirm the socket is
                 * still EST before advancing its connection generation. */
                s->established = false;
                s->relay_peer_validated = false;
                s->state = S_RELAY_PEER_START;
                break;
            }
            if (s->reg[0] == SR_EST && !s->established)
                note_new_connection(index, now_ms);
            s->established = s->reg[0] == SR_EST;
            s->last_activity_ms = now_ms;
            s->state = S_STATUS_START;
#if GATEWAY_W5500_DIAGNOSTICS
            printf("[W5500] socket %u %s %u.%u.%u.%u:%u t=%lu\r\n", (unsigned int)index,
                   s->established ? "ESTABLISHED" : "LISTEN", (unsigned int)GATEWAY_W5500_IP0,
                   (unsigned int)GATEWAY_W5500_IP1, (unsigned int)GATEWAY_W5500_IP2,
                   (unsigned int)GATEWAY_W5500_IP3,
                   (unsigned int)configured_socket_port(index),
                   (unsigned long)now_ms);
#endif
        } else if (s->reg[0] == SR_SYNRECV) {
            /* A half-open handshake is transient. Hand it to the normal status
             * pump so it gets the same bounded socket-local dwell as other
             * unsupported TCP states instead of restarting the whole chip. */
            s->online = true;
            s->established = false;
            (void)abnormal_status_expired(s, now_ms);
            s->state = S_STATUS_START;
        } else if (s->reg[0] == SR_INIT &&
                   !reached(now_ms, s->deadline_ms)) {
            clear_abnormal_status(s);
            s->state = S_LISTEN_CHECK_START;
        } else if (abnormal_status_expired(s, now_ms)) {
            force_close(index, "ABNORMAL_SOCKET_STATUS",
                        ACTION_CLOSE_REOPEN, now_ms);
        } else {
            /* Unknown startup statuses, including a socket that stayed INIT
             * past its open deadline, get socket-local recovery. */
            s->established = false;
            s->state = S_LISTEN_CHECK_START;
        }
        break;
    case S_RELAY_PEER_START:
        if (start_read(rb, Sn_DIPR, s->peer_ip, sizeof(s->peer_ip),
                       OWNER_SOCKET, now_ms))
            s->state = S_RELAY_PEER_WAIT;
        break;
    case S_RELAY_PEER_WAIT:
        if (!completed) break;
        if (s->peer_ip[0] == GATEWAY_W5500_RELAY_PEER_IP0 &&
            s->peer_ip[1] == GATEWAY_W5500_RELAY_PEER_IP1 &&
            s->peer_ip[2] == GATEWAY_W5500_RELAY_PEER_IP2 &&
            s->peer_ip[3] == GATEWAY_W5500_RELAY_PEER_IP3) {
            s->relay_peer_validated = true;
            s->state = S_STATUS_START;
        } else {
            force_close(index, "RELAY_WRONG_PEER",
                        ACTION_CLOSE_REOPEN, now_ms);
        }
        break;
    case S_STATUS_START:
        if (reached(now_ms, s->next_status_ms) && start_read(rb, Sn_SR, s->reg, 1U, OWNER_SOCKET, now_ms)) { s->next_status_ms = now_ms + 1U; s->state = S_STATUS_WAIT; }
        break;
    case S_STATUS_WAIT:
        if (!completed) break;
        if (w5500_manager_socket_is_relay(index) && !s->established) {
            if (s->reg[0] == SR_EST && !s->relay_peer_validated) {
                /* A connection can arrive through the regular status poll
                 * instead of the initial LISTEN check. Validate it through
                 * the same peer-address and follow-up-status sequence. */
                s->online = true;
                s->state = S_RELAY_PEER_START;
                break;
            }
            s->relay_peer_validated = false;
        }
        if (s->reg[0] == SR_EST && !s->established) {
            note_new_connection(index, now_ms);
#if GATEWAY_W5500_DIAGNOSTICS
            printf("[W5500] socket %u ESTABLISHED t=%lu\r\n", (unsigned int)index, (unsigned long)now_ms);
#endif
        }
        s->established = s->reg[0] == SR_EST;
        if (s->reg[0] == SR_CLOSE_WAIT) {
#if GATEWAY_W5500_DIAGNOSTICS
            if (s->tx_pending)
                log_tx_diagnostic(index, GATEWAY_DIAG_EVENT_PEER_CLOSE, now_ms);
#endif
            force_close(index, "PEER_CLOSE_WAIT", ACTION_CLOSE_REOPEN, now_ms);
        }
        else if (s->reg[0] == SR_CLOSED) {
#if GATEWAY_W5500_DIAGNOSTICS
            if (s->tx_pending)
                log_tx_diagnostic(index, GATEWAY_DIAG_EVENT_PEER_CLOSE, now_ms);
#endif
            clear_socket(s); s->state = S_MODE_START;
        }
        else if (s->reg[0] == SR_INIT) { clear_abnormal_status(s); s->online = false; if (!begin_command(index, CR_LISTEN, ACTION_LISTEN, now_ms)) restart_manager(W5500_RESTART_SPI_ERROR, now_ms); }
        else if (s->reg[0] == SR_LISTEN) {
            clear_abnormal_status(s);
            s->online = true;
            s->next_status_ms = now_ms + W5500_LISTEN_STATUS_POLL_MS;
            s->state = S_STATUS_START;
        }
        else if (s->reg[0] == SR_SYNRECV) {
            s->online = true;
            if (abnormal_status_expired(s, now_ms))
                force_close(index, "ABNORMAL_SOCKET_STATUS",
                            ACTION_CLOSE_REOPEN, now_ms);
            else
                s->state = S_STATUS_START;
        }
        else if (s->reg[0] == SR_EST) {
            clear_abnormal_status(s);
            if (!w5500_manager_socket_is_relay(index) &&
                reached(now_ms, s->last_activity_ms +
                                  GATEWAY_W5500_SOCKET_IDLE_TIMEOUT_MS))
                force_close(index, "MODBUS_IDLE_TIMEOUT",
                            ACTION_CLOSE_REOPEN, now_ms);
            else if (s->tx_pending)
                s->state = w5500_manager_socket_is_relay(index)
                               ? S_RELAY_TX_IR_START : S_TX_FSR1_START;
            else if (s->rx_length == 0U) s->state = S_RX_RSR1_START;
            else s->state = S_STATUS_START;
        } else if (abnormal_status_expired(s, now_ms)) {
            force_close(index, "ABNORMAL_SOCKET_STATUS",
                        ACTION_CLOSE_REOPEN, now_ms);
        } else {
            s->state = S_STATUS_START;
        }
        break;
    case S_RELAY_TX_IR_START:
        if (start_read(rb, Sn_IR, s->reg, 1U, OWNER_SOCKET, now_ms))
            s->state = S_RELAY_TX_IR_WAIT;
        break;
    case S_RELAY_TX_IR_WAIT:
        if (!completed) break;
#if GATEWAY_W5500_DIAGNOSTICS
        s->relay_diag_preflight_ir = s->reg[0];
        s->relay_diag_preflight_ms = now_ms;
        s->relay_diag_valid_flags |= RELAY_DIAG_PRE_IR_VALID;
#endif
        /* A timeout before this SEND is an uncertain connection: close it,
         * never clear it and proceed. A stale SEND_OK alone is not an ACK
         * for the next transaction, so discard only that flag. */
        if ((s->reg[0] & IR_TIMEOUT) != 0U) {
#if GATEWAY_W5500_DIAGNOSTICS
            log_relay_send_timeout(index, GATEWAY_DIAG_EVENT_SEND_TIMEOUT, now_ms);
#endif
            force_close(index, "SEND_TIMEOUT", ACTION_CLOSE_REOPEN, now_ms);
        } else if ((s->reg[0] & IR_SEND_OK) != 0U) {
            if (write8(rb, Sn_IR, IR_SEND_OK, OWNER_SOCKET, now_ms))
                s->state = S_RELAY_TX_IR_CLEAR_WAIT;
        } else s->state = S_TX_FSR1_START;
        break;
    case S_RELAY_TX_IR_CLEAR_WAIT:
        if (completed) s->state = S_TX_FSR1_START;
        break;
    case S_TX_FSR1_START:
        if (start_read(rb, Sn_TX_RX_BATCH_BASE, s->batch_reg, Sn_TX_RX_BATCH_SIZE, OWNER_SOCKET, now_ms)) s->state = S_TX_FSR1_WAIT;
        break;
    case S_TX_FSR1_WAIT: if (completed) { s->size_first = get_be16(&s->batch_reg[BATCH_TX_FSR_OFFSET]); s->stable_attempts = 0U; s->state = S_TX_FSR2_START; } break;
    case S_TX_FSR2_START:
        if (start_read(rb, Sn_TX_RX_BATCH_BASE, s->batch_reg, Sn_TX_RX_BATCH_SIZE, OWNER_SOCKET, now_ms)) s->state = S_TX_FSR2_WAIT;
        break;
    case S_TX_FSR2_WAIT:
        if (!completed) break;
        s->size_second = get_be16(&s->batch_reg[BATCH_TX_FSR_OFFSET]);
        if (s->size_first != s->size_second && ++s->stable_attempts < STABLE_READ_LIMIT) { s->size_first = s->size_second; s->state = S_TX_FSR2_START; }
        else if (s->size_first != s->size_second || s->size_second < s->tx_length) s->state = S_STATUS_START;
        else { s->pointer = get_be16(&s->batch_reg[BATCH_TX_WR_OFFSET]); s->state = S_TX_BUF1_START; }
        break;
    case S_TX_WR_START:
        if (start_read(rb, Sn_TX_WR, s->reg, 2U, OWNER_SOCKET, now_ms)) s->state = S_TX_WR_WAIT;
        break;
    case S_TX_WR_WAIT:
        if (completed) {
            s->pointer = get_be16(s->reg);
            s->tx_offset = 0U;
            s->state = S_TX_BUF1_START;
        }
        break;
    case S_TX_BUF1_START:
        if (start_tx_buffer_chunk(index, s, now_ms)) {
#if GATEWAY_W5500_DIAGNOSTICS
            if (s->tx_diag_valid && !s->tx_diag_staged) {
                s->tx_diag_stage_start_ms = now_ms;
                s->tx_diag_staged = true;
            }
#endif
            s->state = S_TX_BUF1_WAIT;
        }
        break;
    case S_TX_BUF1_WAIT:
        if (completed) {
            s->tx_offset += s->first_chunk;
            s->state = s->tx_offset < s->tx_length ? S_TX_BUF2_START
                                                    : S_TX_WR_SET_START;
        }
        break;
    case S_TX_BUF2_START:
        if (start_tx_buffer_chunk(index, s, now_ms)) s->state = S_TX_BUF2_WAIT;
        break;
    case S_TX_BUF2_WAIT:
        if (completed) {
            s->tx_offset += s->first_chunk;
            s->state = s->tx_offset < s->tx_length ? S_TX_BUF2_START
                                                    : S_TX_WR_SET_START;
        }
        break;
    case S_TX_WR_SET_START:
        if (write16(rb, Sn_TX_WR, (uint16_t)(s->pointer + s->tx_length), OWNER_SOCKET, now_ms)) s->state = S_TX_WR_SET_WAIT;
        break;
    case S_TX_WR_SET_WAIT:
        if (completed) {
#if GATEWAY_W5500_DIAGNOSTICS
            if (s->tx_diag_valid) {
                s->tx_diag_commit_ms = now_ms;
                s->tx_diag_committed = true;
            }
#endif
            if (!begin_command(index, CR_SEND, ACTION_SEND, now_ms))
                restart_manager(W5500_RESTART_SPI_ERROR, now_ms);
        }
        break;
    case S_TX_IR_START:
        if (reached(now_ms, s->deadline_ms)) {
#if GATEWAY_W5500_DIAGNOSTICS
            log_tx_diagnostic(index, GATEWAY_DIAG_EVENT_SEND_TIMEOUT, now_ms);
            if (w5500_manager_socket_is_relay(index))
                log_relay_send_timeout(
                    index, GATEWAY_DIAG_EVENT_SEND_TIMEOUT, now_ms);
#endif
            force_close(index, "SEND_DEADLINE", ACTION_CLOSE_REOPEN, now_ms);
        }
        else if (start_read(rb, Sn_IR, s->reg, 1U, OWNER_SOCKET, now_ms)) s->state = S_TX_IR_WAIT;
        break;
    case S_TX_IR_WAIT:
        if (!completed) break;
#if GATEWAY_W5500_DIAGNOSTICS
        if (w5500_manager_socket_is_relay(index) &&
            s->action == ACTION_SEND) {
            s->relay_diag_post_ir = s->reg[0];
            s->relay_diag_post_ir_ms = now_ms;
            s->relay_diag_valid_flags |= RELAY_DIAG_POST_IR_VALID;
        }
#endif
        if ((s->reg[0] & IR_TIMEOUT) != 0U) {
#if GATEWAY_W5500_DIAGNOSTICS
            log_tx_diagnostic(index, GATEWAY_DIAG_EVENT_SEND_TIMEOUT, now_ms);
            if (w5500_manager_socket_is_relay(index))
                log_relay_send_timeout(
                    index, GATEWAY_DIAG_EVENT_SEND_TIMEOUT, now_ms);
#endif
            if (write8(rb, Sn_IR, IR_TIMEOUT, OWNER_SOCKET, now_ms))
                s->state = S_TX_IR_CLEAR_WAIT;
        }
        else if ((s->reg[0] & IR_SEND_OK) != 0U) {
#if GATEWAY_W5500_DIAGNOSTICS
            if (s->tx_diag_valid && s->tx_diag_cr_send_done) {
                const bool slow_send_wait =
                    (now_ms - s->tx_diag_cr_send_ms) >
                    W5500_TX_DIAGNOSTIC_THRESHOLD_MS;
                const bool slow_response_wait = s->tx_diag_timing_valid &&
                    (now_ms - s->tx_diag_frame_complete_ms) >
                    W5500_TX_DIAGNOSTIC_THRESHOLD_MS;
                if (slow_send_wait || slow_response_wait)
                    log_tx_diagnostic(index, GATEWAY_DIAG_EVENT_SEND_OK,
                                      now_ms);
                else
                    s->tx_diag_valid = false;
            }
#endif
            if (write8(rb, Sn_IR, IR_SEND_OK, OWNER_SOCKET, now_ms))
                s->state = S_TX_IR_CLEAR_WAIT;
        }
        else s->state = S_TX_IR_START;
        break;
    case S_TX_IR_CLEAR_WAIT:
        if (!completed) break;
        if ((s->reg[0] & IR_TIMEOUT) != 0U) force_close(index, "SEND_TIMEOUT", ACTION_CLOSE_REOPEN, now_ms);
        else {
#if GATEWAY_W5500_DIAGNOSTICS
            s->tx_diag_valid = false;
#endif
            s->tx_pending = false;
            s->tx_length = 0U;
            s->tx_offset = 0U;
            s->state = S_STATUS_START;
        }
        break;
    case S_RX_RSR1_START:
        if (start_read(rb, Sn_TX_RX_BATCH_BASE, s->batch_reg, Sn_TX_RX_BATCH_SIZE, OWNER_SOCKET, now_ms)) s->state = S_RX_RSR1_WAIT;
        break;
    case S_RX_RSR1_WAIT: if (completed) { s->size_first = get_be16(&s->batch_reg[BATCH_RX_RSR_OFFSET]); s->stable_attempts = 0U; s->state = S_RX_RSR2_START; } break;
    case S_RX_RSR2_START:
        if (start_read(rb, Sn_TX_RX_BATCH_BASE, s->batch_reg, Sn_TX_RX_BATCH_SIZE, OWNER_SOCKET, now_ms)) s->state = S_RX_RSR2_WAIT;
        break;
    case S_RX_RSR2_WAIT:
        if (!completed) break;
        s->size_second = get_be16(&s->batch_reg[BATCH_RX_RSR_OFFSET]);
        if (s->size_first != s->size_second && ++s->stable_attempts < STABLE_READ_LIMIT) { s->size_first = s->size_second; s->state = S_RX_RSR2_START; }
        else if (s->size_first != s->size_second || s->size_second == 0U) s->state = S_STATUS_START;
        else { s->rx_pending_length = s->size_second < sizeof(s->rx) ? s->size_second : sizeof(s->rx); s->state = S_RX_RD_START; }
        break;
    case S_RX_RD_START:
        if (start_read(rb, Sn_RX_RD, s->reg, 2U, OWNER_SOCKET, now_ms)) s->state = S_RX_RD_WAIT;
        break;
    case S_RX_RD_WAIT:
        if (completed) { s->pointer = get_be16(s->reg); s->first_chunk = CHIP_BUFFER_SIZE - (s->pointer & CHIP_BUFFER_MASK); if (s->first_chunk > s->rx_pending_length) s->first_chunk = s->rx_pending_length; s->state = S_RX_BUF1_START; }
        break;
    case S_RX_BUF1_START:
        if (start_read(SOCK_RX_BSB(index), (uint16_t)(s->pointer & CHIP_BUFFER_MASK), s->rx, s->first_chunk, OWNER_SOCKET, now_ms)) s->state = S_RX_BUF1_WAIT;
        break;
    case S_RX_BUF1_WAIT: if (completed) s->state = s->first_chunk < s->rx_pending_length ? S_RX_BUF2_START : S_RX_RD_SET_START; break;
    case S_RX_BUF2_START:
        if (start_read(SOCK_RX_BSB(index), 0U, &s->rx[s->first_chunk], s->rx_pending_length - s->first_chunk, OWNER_SOCKET, now_ms)) s->state = S_RX_BUF2_WAIT;
        break;
    case S_RX_BUF2_WAIT: if (completed) s->state = S_RX_RD_SET_START; break;
    case S_RX_RD_SET_START:
        if (write16(rb, Sn_RX_RD, (uint16_t)(s->pointer + s->rx_pending_length), OWNER_SOCKET, now_ms)) s->state = S_RX_RD_SET_WAIT;
        break;
    case S_RX_RD_SET_WAIT:
        if (completed && !begin_command(index, CR_RECV, ACTION_RECEIVE, now_ms)) restart_manager(W5500_RESTART_SPI_ERROR, now_ms);
        break;
    case S_RELAY_RETRY_WAIT:
        if (reached(now_ms, s->deadline_ms) &&
            !begin_command(index, CR_CLOSE, ACTION_CLOSE_REOPEN, now_ms))
            restart_manager(W5500_RESTART_SPI_ERROR, now_ms);
        break;
    }
}

static bool all_disabled(void)
{
    for (uint8_t i = 0U; i < GATEWAY_W5500_SOCKET_COUNT; ++i)
        if (sockets[i].state != S_DISABLED) return false;
    return true;
}

static void close_all_for_link(void)
{
    phy_link = false;
    phy_monitor_enabled = false;
    closing_for_link = true;
    for (uint8_t i = 0U; i < GATEWAY_W5500_SOCKET_COUNT; ++i) {
        clear_socket(&sockets[i]);
        sockets[i].state = S_CLOSE_START;
    }
}

static void manager_step(uint32_t now_ms, bool completed)
{
    uint8_t sn;
    uint16_t reg;
    uint8_t value;
    switch (manager_state) {
    case M_DISCOVER_START:
        /* RSTn remains released while the module's independent supply and
         * oscillator start.  A missing/unpowered W5500 normally returns
         * 0x00/0xFF; retrying the read is safer than issuing blind reset
         * pulses before the module has power. */
        if (reached(now_ms, discovery_next_probe_ms) &&
            start_read(COMMON_BSB, VERSIONR, &version, 1U,
                       OWNER_MANAGER, now_ms)) {
            manager_state = M_DISCOVER_WAIT;
        }
        break;
    case M_DISCOVER_WAIT:
        if (!completed) break;
        if (version == 0x04U) {
#if GATEWAY_W5500_DIAGNOSTICS
            printf("[W5500] first VERSIONR=0x04 detected t=%lu; "
                   "starting controlled reset\r\n",
                   (unsigned long)now_ms);
#endif
            /* The module is now proven powered and SPI-responsive.  Reset it
             * once so all common/socket registers start from a known state. */
            board_w5500_set_reset(true);
            manager_deadline_ms = now_ms + GATEWAY_W5500_RESET_LOW_MS;
            post_reset_wait_ms = GATEWAY_W5500_READY_MS;
            manager_state = M_RESET_LOW;
        } else {
#if GATEWAY_W5500_DIAGNOSTICS
            if (reached(now_ms, discovery_next_report_ms)) {
                printf("[W5500] waiting for powered device VERSIONR=0x%02X "
                       "t=%lu\r\n", (unsigned int)version,
                       (unsigned long)now_ms);
                discovery_next_report_ms = now_ms + 1000U;
            }
#endif
            discovery_next_probe_ms =
                now_ms + GATEWAY_W5500_DISCOVERY_POLL_MS;
            manager_state = M_DISCOVER_START;
        }
        break;
    case M_RESET_LOW:
        if (reached(now_ms, manager_deadline_ms)) { board_w5500_set_reset(false); manager_deadline_ms = now_ms + post_reset_wait_ms; manager_state = M_RESET_WAIT; }
        break;
    case M_RESET_WAIT:
        if (reached(now_ms, manager_deadline_ms))
            manager_state = M_SW_RESET_START;
        break;
    case M_SW_RESET_START:
        /* W5500 Common MR bit 7 resets all internal registers.  Network and
         * socket registers are deliberately programmed again below. */
        if (write8(COMMON_BSB, MR, MR_RST, OWNER_MANAGER, now_ms)) {
            manager_deadline_ms =
                now_ms + GATEWAY_W5500_SW_RESET_TIMEOUT_MS;
            manager_state = M_SW_RESET_WRITE_WAIT;
        }
        break;
    case M_SW_RESET_WRITE_WAIT:
        if (completed) {
            sw_reset_next_poll_ms =
                now_ms + GATEWAY_W5500_SW_RESET_POLL_MS;
            manager_state = M_SW_RESET_POLL_START;
        }
        break;
    case M_SW_RESET_POLL_START:
        if (reached(now_ms, manager_deadline_ms)) {
            restart_manager(W5500_RESTART_SW_RESET_TIMEOUT, now_ms);
        } else if (reached(now_ms, sw_reset_next_poll_ms) &&
                   start_read(COMMON_BSB, MR, common_reg, 1U,
                              OWNER_MANAGER, now_ms)) {
            manager_state = M_SW_RESET_POLL_WAIT;
        }
        break;
    case M_SW_RESET_POLL_WAIT:
        if (!completed) break;
        if ((common_reg[0] & MR_RST) == 0U) {
#if GATEWAY_W5500_DIAGNOSTICS
            printf("[W5500] software reset complete MR=0x%02X t=%lu\r\n",
                   (unsigned int)common_reg[0], (unsigned long)now_ms);
#endif
            manager_state = M_VERSION_START;
        } else if (reached(now_ms, manager_deadline_ms)) {
            restart_manager(W5500_RESTART_SW_RESET_TIMEOUT, now_ms);
        } else {
            sw_reset_next_poll_ms =
                now_ms + GATEWAY_W5500_SW_RESET_POLL_MS;
            manager_state = M_SW_RESET_POLL_START;
        }
        break;
    case M_VERSION_START:
        if (start_read(COMMON_BSB, VERSIONR, &version, 1U, OWNER_MANAGER, now_ms)) manager_state = M_VERSION_WAIT;
        break;
    case M_VERSION_WAIT:
        if (!completed) break;
        if (version != 0x04U) restart_manager(W5500_RESTART_BAD_VERSION, now_ms);
        else {
#if GATEWAY_W5500_DIAGNOSTICS
            printf("[W5500] VERSIONR=0x04 OK t=%lu\r\n", (unsigned long)now_ms);
#endif
            version_stress_completed = 0U;
            version_stress_failures = 0U;
            if (GATEWAY_W5500_VERSION_STRESS_READS != 0U)
                manager_state = M_VERSION_STRESS_START;
            else {
                init_index = 0U;
                manager_state = M_COMMON_START;
            }
        }
        break;
    case M_VERSION_STRESS_START:
        if (start_read(COMMON_BSB, VERSIONR, &version_stress_value, 1U,
                       OWNER_MANAGER, now_ms))
            manager_state = M_VERSION_STRESS_WAIT;
        break;
    case M_VERSION_STRESS_WAIT:
        if (!completed) break;
        version_stress_completed++;
        if (version_stress_value != 0x04U) version_stress_failures++;
#if GATEWAY_W5500_DIAGNOSTICS
        if ((version_stress_completed % 10000U) == 0U ||
            version_stress_completed == GATEWAY_W5500_VERSION_STRESS_READS) {
            printf("[W5500] VERSIONR stress %lu/%lu failures=%lu last=0x%02X\r\n",
                   (unsigned long)version_stress_completed,
                   (unsigned long)GATEWAY_W5500_VERSION_STRESS_READS,
                   (unsigned long)version_stress_failures,
                   (unsigned int)version_stress_value);
        }
#endif
#if GATEWAY_W5500_VERSION_STRESS_READS > 0U
        if (version_stress_completed < GATEWAY_W5500_VERSION_STRESS_READS) {
            manager_state = M_VERSION_STRESS_START;
            break;
        }
#endif
        if (version_stress_failures != 0U) {
            restart_manager(W5500_RESTART_BAD_VERSION, now_ms);
        } else {
            init_index = 0U;
            manager_state = M_COMMON_START;
        }
        break;
    case M_COMMON_START:
        if (start_write(common_init[init_index].bsb, common_init[init_index].address, common_init[init_index].data, common_init[init_index].length, OWNER_MANAGER, now_ms)) manager_state = M_COMMON_WAIT;
        break;
    case M_COMMON_WAIT:
        if (completed) { init_index++; if (init_index < sizeof(common_init) / sizeof(common_init[0])) manager_state = M_COMMON_START; else { memory_index = 0U; manager_state = M_MEMORY_START; } }
        break;
    case M_MEMORY_START:
        sn = (uint8_t)(memory_index / 2U);
        reg = (memory_index & 1U) == 0U ? Sn_RXBUF_SIZE : Sn_TXBUF_SIZE;
        value = sn < GATEWAY_W5500_SOCKET_COUNT ? (uint8_t)GATEWAY_W5500_SOCKET_BUFFER_KIB : 0U;
        if (write8(SOCK_REG_BSB(sn), reg, value, OWNER_MANAGER, now_ms)) manager_state = M_MEMORY_WAIT;
        break;
    case M_MEMORY_WAIT:
        if (completed) { memory_index++; if (memory_index < HW_SOCKET_COUNT * 2U) manager_state = M_MEMORY_START; else { next_phy_poll_ms = now_ms; manager_state = M_LINK_DOWN_START; } }
        break;
    case M_LINK_DOWN_START:
        if (reached(now_ms, next_phy_poll_ms) && start_read(COMMON_BSB, PHYCFGR, common_reg, 1U, OWNER_MANAGER, now_ms)) manager_state = M_LINK_DOWN_WAIT;
        break;
    case M_LINK_DOWN_WAIT:
        if (!completed) break;
        if ((common_reg[0] & PHY_LINK_BIT) != 0U) { link_candidate_ms = now_ms; next_phy_poll_ms = now_ms + GATEWAY_W5500_LINK_POLL_MS; manager_state = M_LINK_STABLE_START; }
        else { next_phy_poll_ms = now_ms + GATEWAY_W5500_LINK_POLL_MS; manager_state = M_LINK_DOWN_START; }
        break;
    case M_LINK_STABLE_START:
        if (reached(now_ms, next_phy_poll_ms) && start_read(COMMON_BSB, PHYCFGR, common_reg, 1U, OWNER_MANAGER, now_ms)) manager_state = M_LINK_STABLE_WAIT;
        break;
    case M_LINK_STABLE_WAIT:
        if (!completed) break;
        if ((common_reg[0] & PHY_LINK_BIT) == 0U) { next_phy_poll_ms = now_ms + GATEWAY_W5500_LINK_POLL_MS; manager_state = M_LINK_DOWN_START; }
        else if (reached(now_ms, link_candidate_ms + GATEWAY_W5500_LINK_UP_STABLE_MS)) {
            phy_link = true; phy_monitor_enabled = true; next_phy_poll_ms = now_ms + GATEWAY_W5500_LINK_POLL_MS; reset_socket_contexts(); manager_state = M_RUN;
#if GATEWAY_W5500_DIAGNOSTICS
            printf("[W5500] link stable; %u sockets, %u KiB RX/TX each t=%lu\r\n", (unsigned int)GATEWAY_W5500_SOCKET_COUNT, (unsigned int)GATEWAY_W5500_SOCKET_BUFFER_KIB, (unsigned long)now_ms);
#endif
        } else { next_phy_poll_ms = now_ms + GATEWAY_W5500_LINK_POLL_MS; manager_state = M_LINK_STABLE_START; }
        break;
    case M_RUN: break;
    }
}

static void schedule_socket(uint32_t now_ms)
{
    const uint8_t control_slots =
        (uint8_t)(GATEWAY_W5500_MODBUS_SOCKET_COUNT *
                  GATEWAY_TELEMETRY_CONTROL_WEIGHT);
    const uint8_t telemetry_slot = control_slots;
    const uint8_t slot_count = (uint8_t)(control_slots + 2U);

    if (closing_for_link && all_disabled()) { closing_for_link = false; next_phy_poll_ms = now_ms; manager_state = M_LINK_DOWN_START; return; }
    /* Weighted round-robin gives Modbus control several opportunities for
     * each telemetry opportunity.  Telemetry remains bounded and cannot
     * starve control, while it still progresses when the PLC is busy. */
    for (uint8_t count = 0U; count < slot_count; ++count) {
        const uint8_t slot = service_cursor;
        const uint8_t index = slot < control_slots
                                  ? (uint8_t)(slot %
                                      GATEWAY_W5500_MODBUS_SOCKET_COUNT)
                                  : (slot == telemetry_slot
                                         ? GATEWAY_W5500_TELEMETRY_SOCKET
                                         : GATEWAY_W5500_RELAY_SOCKET);
        service_cursor = (uint8_t)((service_cursor + 1U) % slot_count);
        if (sockets[index].state == S_DISABLED) continue;
        active_socket = index;
        const socket_state_t before = sockets[index].state;
        socket_step(index, now_ms, false);
        /* A future deadline on an idle LISTEN socket must not consume the
         * only scheduling opportunity while another socket has work ready.
         * Scan remains bounded by the weighted slot count. */
        if (manager_state != M_RUN || operation_pending ||
            sockets[index].state != before) return;
    }
}

bool w5500_manager_init(void)
{
    memset(sockets, 0, sizeof(sockets));
    operation_pending = false; operation_owner = OWNER_NONE; phy_link = false;
    phy_monitor_enabled = false; closing_for_link = false; version = 0U;
    post_reset_wait_ms = GATEWAY_W5500_READY_MS; restart_count = 0U;
    version_stress_completed = 0U; version_stress_failures = 0U;
    last_restart_reason = W5500_RESTART_NONE;
    /* Do not reset blindly at CPU boot.  The W5500 module can be powered from
     * a different rail and may not be ready yet.  Probe first, then reset on
     * the first valid VERSIONR response. */
    board_w5500_set_reset(false);
    discovery_next_probe_ms = 0U;
    discovery_next_report_ms = 0U;
    manager_deadline_ms = 0U;
    manager_state = M_DISCOVER_START;
#if GATEWAY_W5500_DIAGNOSTICS
    printf("[W5500] init probe-first poll=%u ms sockets=%u buffer=%u KiB "
           "ready=%u ms sw-reset=%u ms\r\n",
           (unsigned int)GATEWAY_W5500_DISCOVERY_POLL_MS,
           (unsigned int)GATEWAY_W5500_SOCKET_COUNT,
           (unsigned int)GATEWAY_W5500_SOCKET_BUFFER_KIB,
           (unsigned int)GATEWAY_W5500_READY_MS,
           (unsigned int)GATEWAY_W5500_SW_RESET_TIMEOUT_MS);
#endif
    return true;
}

bool w5500_manager_online(void)
{
    if (!phy_link) return false;
    for (uint8_t i = 0U; i < GATEWAY_W5500_SOCKET_COUNT; ++i) if (sockets[i].online) return true;
    return false;
}

bool w5500_manager_phy_linked(void) { return phy_link; }
uint8_t w5500_manager_version(void) { return version; }
uint8_t w5500_manager_socket_count(void) { return GATEWAY_W5500_SOCKET_COUNT; }

bool w5500_manager_socket_is_modbus(uint8_t index)
{
    return index < GATEWAY_W5500_MODBUS_SOCKET_COUNT;
}

bool w5500_manager_socket_is_telemetry(uint8_t index)
{
    return index == GATEWAY_W5500_TELEMETRY_SOCKET;
}

bool w5500_manager_socket_is_relay(uint8_t index)
{
    return index == GATEWAY_W5500_RELAY_SOCKET;
}

uint16_t w5500_manager_socket_port(uint8_t index)
{
    return index < GATEWAY_W5500_SOCKET_COUNT
               ? configured_socket_port(index)
               : 0U;
}

uint8_t w5500_manager_client_count(void)
{
    uint8_t count = 0U;
    for (uint8_t i = 0U; i < GATEWAY_W5500_SOCKET_COUNT; ++i) if (sockets[i].established) count++;
    return count;
}

uint8_t w5500_manager_modbus_client_count(void)
{
    uint8_t count = 0U;
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i)
        if (sockets[i].established) count++;
    return count;
}

bool w5500_manager_socket_established(void) { return w5500_manager_client_count() != 0U; }
bool w5500_manager_socket_established_at(uint8_t index)
{
    return index < GATEWAY_W5500_SOCKET_COUNT && phy_link &&
           sockets[index].online && sockets[index].established &&
           !sockets[index].close_requested;
}

uint32_t w5500_manager_socket_generation(uint8_t index)
{
    return index < GATEWAY_W5500_SOCKET_COUNT ? socket_generation[index] : 0U;
}

void w5500_manager_note_modbus_activity(uint8_t index, uint32_t now_ms)
{
    if (w5500_manager_socket_is_modbus(index))
        w5500_manager_note_socket_activity(index, now_ms);
}

void w5500_manager_note_socket_activity(uint8_t index, uint32_t now_ms)
{
    if (w5500_manager_socket_established_at(index))
        sockets[index].last_activity_ms = now_ms;
}

bool w5500_manager_socket_read(uint8_t index, uint8_t *data, size_t capacity, size_t *length)
{
    size_t take;
    if (index >= GATEWAY_W5500_SOCKET_COUNT || !data || !length || capacity == 0U) return false;
    take = sockets[index].rx_length < capacity ? sockets[index].rx_length : capacity;
    if (take != 0U) { memcpy(data, sockets[index].rx, take); sockets[index].rx_length -= take; memmove(sockets[index].rx, &sockets[index].rx[take], sockets[index].rx_length); }
    *length = take;
    return true;
}

bool w5500_manager_socket_write_ready(uint8_t index)
{
    return w5500_manager_socket_established_at(index) && !sockets[index].tx_pending;
}

bool w5500_manager_socket_write(uint8_t index, const uint8_t *data, size_t length)
{
    return w5500_manager_socket_write_timed(index, data, length, NULL);
}

bool w5500_manager_socket_write_timed(uint8_t index, const uint8_t *data,
                                      size_t length,
                                      const w5500_tx_timing_t *timing)
{
    if (!w5500_manager_socket_write_ready(index) || !data || length == 0U || length > IO_BUFFER_SIZE) return false;
    memcpy(sockets[index].tx, data, length);
    sockets[index].tx_length = length;
    sockets[index].tx_offset = 0U;
    sockets[index].tx_pending = true;
#if GATEWAY_W5500_DIAGNOSTICS
    if (w5500_manager_socket_is_relay(index)) {
        const size_t preview_length = length < sizeof(sockets[index].relay_diag_tx_preview)
            ? length : sizeof(sockets[index].relay_diag_tx_preview);
        sockets[index].relay_diag_valid_flags = 0U;
        sockets[index].relay_diag_preflight_ir = 0U;
        sockets[index].relay_diag_post_ir = 0U;
        sockets[index].relay_diag_tx_preview_length = (uint8_t)preview_length;
        memset(sockets[index].relay_diag_tx_preview, 0,
               sizeof(sockets[index].relay_diag_tx_preview));
        if (preview_length != 0U) {
            memcpy(sockets[index].relay_diag_tx_preview, data, preview_length);
            sockets[index].relay_diag_valid_flags |= RELAY_DIAG_TX_PREVIEW_VALID;
        }
        sockets[index].relay_diag_tx_length = (uint32_t)length;
        sockets[index].relay_diag_generation = socket_generation[index];
        sockets[index].relay_diag_preflight_ms = 0U;
        sockets[index].relay_diag_cr_send_ms = 0U;
        sockets[index].relay_diag_post_ir_ms = 0U;
    }
    sockets[index].tx_diag_valid =
        index < GATEWAY_W5500_MODBUS_SOCKET_COUNT && length >= 2U;
    sockets[index].tx_diag_staged = false;
    sockets[index].tx_diag_committed = false;
    sockets[index].tx_diag_cr_send_done = false;
    sockets[index].tx_diag_timing_valid =
        sockets[index].tx_diag_valid && timing != NULL && length >= 8U &&
        ((data[7] & 0x7FU) == MODBUS_FC_READ_HOLDING_REGISTERS ||
         (data[7] & 0x7FU) == MODBUS_FC_READ_INPUT_REGISTERS ||
         (data[7] & 0x7FU) == MODBUS_FC_WRITE_SINGLE_REGISTER);
    if (sockets[index].tx_diag_valid && length >= 8U) {
        sockets[index].tx_diag_tid =
            (uint16_t)(((uint16_t)data[0] << 8U) | data[1]);
        sockets[index].tx_diag_unit = data[6];
        sockets[index].tx_diag_function = (uint8_t)(data[7] & 0x7FU);
    }
    if (sockets[index].tx_diag_timing_valid) {
        sockets[index].tx_diag_frame_complete_ms = timing->frame_complete_ms;
        sockets[index].tx_diag_dispatch_ms = timing->dispatch_ms;
        sockets[index].tx_diag_response_ready_ms = timing->response_ready_ms;
    }
#else
    (void)timing;
#endif
    return true;
}

void w5500_manager_socket_close(uint8_t index)
{
    if (index >= GATEWAY_W5500_SOCKET_COUNT) return;
    sockets[index].rx_length = 0U; sockets[index].tx_length = 0U;
    sockets[index].rx_pending_length = 0U;
    sockets[index].tx_offset = 0U;
    sockets[index].tx_pending = false; sockets[index].close_requested = true;
}

uint32_t w5500_manager_restart_count(void) { return restart_count; }
w5500_restart_reason_t w5500_manager_last_restart_reason(void) { return last_restart_reason; }
uint32_t w5500_manager_version_stress_completed(void) { return version_stress_completed; }
uint32_t w5500_manager_version_stress_failures(void) { return version_stress_failures; }

void w5500_manager_tick(uint32_t now_ms)
{
    gateway_spi_result_t result;
    owner_t completed_owner = OWNER_NONE;
    uint8_t completed_socket = active_socket;
    gateway_spi_bus_tick(now_ms);
    if (operation_pending) {
        result = gateway_spi_bus_take_result();
        if (result == GATEWAY_SPI_RESULT_NONE) return;
        operation_pending = false; completed_owner = operation_owner; operation_owner = OWNER_NONE;
        if (result != GATEWAY_SPI_RESULT_SUCCESS) {
            /* An independently powered module can make the first discovery
             * transfer fail rather than simply return 0x00/0xFF.  Keep RSTn
             * released and retry without counting this as a runtime restart. */
            if (manager_state == M_DISCOVER_WAIT &&
                completed_owner == OWNER_MANAGER) {
                board_w5500_set_reset(false);
                version = 0U;
                discovery_next_probe_ms =
                    now_ms + GATEWAY_W5500_DISCOVERY_POLL_MS;
                manager_state = M_DISCOVER_START;
                return;
            }
            restart_manager(result == GATEWAY_SPI_RESULT_TIMEOUT ?
                            W5500_RESTART_SPI_TIMEOUT :
                            W5500_RESTART_SPI_ERROR, now_ms);
            return;
        }
        if (operation_is_read) memcpy(read_destination, &spi_rx[3], operation_length);
    }
    if (completed_owner == OWNER_MANAGER) manager_step(now_ms, true);
    else if (completed_owner == OWNER_PHY) {
        next_phy_poll_ms = now_ms + GATEWAY_W5500_LINK_POLL_MS;
        if ((common_reg[0] & PHY_LINK_BIT) == 0U) {
#if GATEWAY_W5500_DIAGNOSTICS
            printf("[W5500] link down; closing all sockets t=%lu\r\n", (unsigned long)now_ms);
#endif
            close_all_for_link();
        } else phy_link = true;
    } else if (completed_owner == OWNER_SOCKET) {
        const bool command_write_completed =
            completed_socket < GATEWAY_W5500_SOCKET_COUNT &&
            sockets[completed_socket].state == S_COMMAND_WRITE_WAIT;
        socket_step(completed_socket, now_ms, true);
        /* Give the relay command-clear follow-up one bounded SPI opportunity
         * before unrelated sockets can queue ahead of its first poll. If
         * Sn_CR is still busy, later polls use the normal fair scheduler. */
        if (command_write_completed &&
            !operation_pending &&
            completed_socket < GATEWAY_W5500_SOCKET_COUNT &&
            sockets[completed_socket].state == S_COMMAND_POLL_START)
            socket_step(completed_socket, now_ms, false);
    }
    if (operation_pending) return;
    if (manager_state != M_RUN) { manager_step(now_ms, false); return; }
    if (phy_monitor_enabled && reached(now_ms, next_phy_poll_ms)) {
        if (start_read(COMMON_BSB, PHYCFGR, common_reg, 1U, OWNER_PHY, now_ms)) return;
    }
    schedule_socket(now_ms);
}
