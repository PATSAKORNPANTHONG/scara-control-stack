/*
 * Modbus TCP ADU validator and asynchronous Unit-ID router.
 *
 * Unit 100 is processed immediately by the local data model. Units 1..3 and
 * write-only Unit 0 broadcasts keep their TCP request pending while the RTU
 * state machine works in later 1 ms scheduler rounds. The original Transaction
 * ID is retained in pending state.
 */
#include "modbus_tcp_bridge.h"
#include "modbus_rtu_bridge.h"
#include "modbus_protocol.h"
#include "gateway_io_map.h"
#include "gateway_config.h"

/* FC23 is a standard read/write function; keep the constant local to this
 * transparent MKS router so the shared protocol header remains unchanged. */
#define MODBUS_FC_READ_WRITE_MULTIPLE_REGISTERS (0x17U)

typedef enum {
    TCP_BRIDGE_IDLE = 0,
    TCP_BRIDGE_RTU_PENDING,
    TCP_BRIDGE_RESPONSE_READY
} tcp_bridge_state_t;

static tcp_bridge_state_t state;
static uint8_t pending_response[MODBUS_TCP_ADU_MAX_LENGTH];
static size_t pending_response_length;
static uint16_t pending_transaction;
static uint8_t pending_unit_id;
static uint8_t pending_function;
static uint8_t pending_broadcast_echo[5U];

static bool build_exception(uint16_t transaction, uint8_t unit_id,
                            uint8_t function, uint8_t exception_code)
{
    modbus_put_be16(&pending_response[0], transaction);
    modbus_put_be16(&pending_response[2], MODBUS_TCP_PROTOCOL_ID);
    modbus_put_be16(&pending_response[4], 3U);
    pending_response[6] = unit_id;
    pending_response[7] = (uint8_t)(function | 0x80U);
    pending_response[8] = exception_code;
    pending_response_length = 9U;
    state = TCP_BRIDGE_RESPONSE_READY;
    return true;
}

static bool valid_adu(const uint8_t *request, size_t length)
{
    if (!request || length < 8U || length > MODBUS_TCP_ADU_MAX_LENGTH)
        return false;
    return modbus_get_be16(&request[2]) == MODBUS_TCP_PROTOCOL_ID &&
           (size_t)modbus_get_be16(&request[4]) + 6U == length;
}

bool modbus_tcp_bridge_process_local(const uint8_t *request, size_t request_length,
                                     uint8_t *response, size_t capacity,
                                     size_t *response_length)
{
    return modbus_tcp_bridge_process_local_with_admission(
        request, request_length, response, capacity, response_length, NULL);
}

bool modbus_tcp_bridge_process_local_with_admission(
    const uint8_t *request, size_t request_length,
    uint8_t *response, size_t capacity, size_t *response_length,
    bool (*admission)(void))
{
    size_t pdu_length = 0U;
    if (!valid_adu(request, request_length) || request[6] != GATEWAY_IO_UNIT_ID ||
        !response || !response_length || capacity < MODBUS_TCP_ADU_MAX_LENGTH)
        return false;
    /* Encode directly in the reserved per-client TX buffer: no stack PDU copy.
     * The map mutex covers a complete operation, never a hardware wait. */
    if (!gateway_io_map_process_with_admission(
            &request[7], request_length - 7U, &response[7],
            MODBUS_PDU_MAX_LENGTH, &pdu_length, admission))
        return false;
    modbus_put_be16(&response[0], modbus_get_be16(&request[0]));
    modbus_put_be16(&response[2], MODBUS_TCP_PROTOCOL_ID);
    modbus_put_be16(&response[4], (uint16_t)(pdu_length + 1U));
    response[6] = request[6];
    *response_length = pdu_length + MODBUS_TCP_MBAP_LENGTH;
    return true;
}

static bool valid_mks_broadcast_pdu(const uint8_t *pdu, size_t pdu_length)
{
    uint16_t start;
    uint16_t quantity;
    uint8_t byte_count;

    if (!pdu || pdu_length == 0U) return false;
    if (pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER) return pdu_length == 5U;
    if (pdu[0] != MODBUS_FC_WRITE_MULTIPLE_REGISTERS || pdu_length < 6U)
        return false;

    start = modbus_get_be16(&pdu[1]);
    quantity = modbus_get_be16(&pdu[3]);
    byte_count = pdu[5];
    return quantity >= 1U && quantity <= 123U &&
           (uint32_t)start + quantity <= 65536U &&
           byte_count == (uint8_t)(quantity * 2U) &&
           pdu_length == (size_t)byte_count + 6U;
}

static bool is_modbus_write_function(uint8_t function)
{
    return function == MODBUS_FC_WRITE_SINGLE_COIL ||
           function == MODBUS_FC_WRITE_SINGLE_REGISTER ||
           function == MODBUS_FC_WRITE_MULTIPLE_COILS ||
           function == MODBUS_FC_WRITE_MULTIPLE_REGISTERS ||
           function == MODBUS_FC_READ_WRITE_MULTIPLE_REGISTERS;
}

static bool is_modbus_read_function(uint8_t function)
{
    return function >= MODBUS_FC_READ_COILS &&
           function <= MODBUS_FC_READ_INPUT_REGISTERS;
}

/* Validate standard write framing and address arithmetic without imposing
 * register semantics on the transparent Unit-1..3 MKS route. The in-tree
 * motion coordinator emits FC06/FC10 writes; FC21/FC22 and other opaque
 * vendor functions remain transparent but are never classified as writes. */
static uint8_t remote_write_exception(const uint8_t *pdu, size_t pdu_length)
{
    uint16_t start;
    uint16_t quantity;
    uint8_t byte_count;

    if (!pdu || pdu_length == 0U) return MODBUS_EX_ILLEGAL_DATA_VALUE;
    switch (pdu[0]) {
    case MODBUS_FC_WRITE_SINGLE_COIL:
        if (pdu_length != 5U) return MODBUS_EX_ILLEGAL_DATA_VALUE;
        return modbus_get_be16(&pdu[3]) == 0x0000U ||
               modbus_get_be16(&pdu[3]) == 0xFF00U ? 0U :
               MODBUS_EX_ILLEGAL_DATA_VALUE;
    case MODBUS_FC_WRITE_SINGLE_REGISTER:
        return pdu_length == 5U ? 0U : MODBUS_EX_ILLEGAL_DATA_VALUE;
    case MODBUS_FC_WRITE_MULTIPLE_COILS:
        if (pdu_length < 6U) return MODBUS_EX_ILLEGAL_DATA_VALUE;
        start = modbus_get_be16(&pdu[1]);
        quantity = modbus_get_be16(&pdu[3]);
        byte_count = pdu[5];
        if (quantity == 0U || quantity > 1968U ||
            byte_count != (uint8_t)((quantity + 7U) / 8U) ||
            pdu_length != (size_t)byte_count + 6U)
            return MODBUS_EX_ILLEGAL_DATA_VALUE;
        return (uint32_t)start + quantity <= 65536U ? 0U :
               MODBUS_EX_ILLEGAL_DATA_ADDRESS;
    case MODBUS_FC_WRITE_MULTIPLE_REGISTERS:
        if (pdu_length < 6U) return MODBUS_EX_ILLEGAL_DATA_VALUE;
        start = modbus_get_be16(&pdu[1]);
        quantity = modbus_get_be16(&pdu[3]);
        byte_count = pdu[5];
        if (quantity == 0U || quantity > 123U ||
            byte_count != (uint8_t)(quantity * 2U) ||
            pdu_length != (size_t)byte_count + 6U)
            return MODBUS_EX_ILLEGAL_DATA_VALUE;
        return (uint32_t)start + quantity <= 65536U ? 0U :
               MODBUS_EX_ILLEGAL_DATA_ADDRESS;
    case MODBUS_FC_READ_WRITE_MULTIPLE_REGISTERS: {
        uint16_t read_start;
        uint16_t read_quantity;
        uint16_t write_start;
        uint16_t write_quantity;
        if (pdu_length < 10U) return MODBUS_EX_ILLEGAL_DATA_VALUE;
        read_start = modbus_get_be16(&pdu[1]);
        read_quantity = modbus_get_be16(&pdu[3]);
        write_start = modbus_get_be16(&pdu[5]);
        write_quantity = modbus_get_be16(&pdu[7]);
        byte_count = pdu[9];
        if (read_quantity == 0U || read_quantity > 125U ||
            write_quantity == 0U || write_quantity > 121U ||
            byte_count != (uint8_t)(write_quantity * 2U) ||
            pdu_length != (size_t)byte_count + 10U)
            return MODBUS_EX_ILLEGAL_DATA_VALUE;
        if ((uint32_t)read_start + read_quantity > 65536U ||
            (uint32_t)write_start + write_quantity > 65536U)
            return MODBUS_EX_ILLEGAL_DATA_ADDRESS;
        return 0U;
    }
    default:
        return 0U;
    }
}

static bool start_plc_write(uint8_t unit_id, const uint8_t *pdu,
                            size_t pdu_length, uint32_t now_ms,
                            gateway_io_map_write_admission_fn admission)
{
    /* TCP and RTU work share one communication owner. Check the current RTU
     * slot first, then atomically admit the PLC write immediately before the
     * existing start call can begin UART TX. */
    if (modbus_rtu_bridge_result() != MODBUS_RTU_IDLE) {
        (void)build_exception(pending_transaction, unit_id, pending_function,
                              MODBUS_EX_SERVER_DEVICE_BUSY);
        return false;
    }
    if (admission != NULL && !admission()) {
        (void)build_exception(pending_transaction, unit_id, pending_function,
                              MODBUS_EX_SERVER_DEVICE_BUSY);
        return false;
    }
    if (!modbus_rtu_bridge_start(unit_id, pdu, pdu_length, now_ms)) {
        (void)build_exception(pending_transaction, unit_id, pending_function,
                              MODBUS_EX_GATEWAY_PATH_UNAVAILABLE);
        return false;
    }
    return true;
}

static bool build_broadcast_transmit_ack(void)
{
    /* This TCP response confirms that the gateway transmitted Unit 0 and
     * observed the RTU silent guard. It is not a response from any MKS drive. */
    modbus_put_be16(&pending_response[0], pending_transaction);
    modbus_put_be16(&pending_response[2], MODBUS_TCP_PROTOCOL_ID);
    modbus_put_be16(&pending_response[4], 6U); /* Unit ID + five-byte write echo */
    pending_response[6] = MODBUS_RTU_BROADCAST_UNIT_ID;
    for (size_t i = 0U; i < sizeof(pending_broadcast_echo); ++i)
        pending_response[7U + i] = pending_broadcast_echo[i];
    pending_response_length = 12U;
    state = TCP_BRIDGE_RESPONSE_READY;
    return true;
}

bool modbus_tcp_bridge_start(const uint8_t *request, size_t request_length,
                             uint32_t now_ms)
{
    return modbus_tcp_bridge_start_with_admission(request, request_length,
                                                   now_ms, NULL, NULL, NULL);
}

bool modbus_tcp_bridge_start_with_admission(
    const uint8_t *request, size_t request_length, uint32_t now_ms,
    gateway_io_map_write_admission_fn write_admission,
    bool (*opaque_tx_reserve)(void), void (*opaque_tx_release)(void))
{
    size_t pdu_length;

    if (state != TCP_BRIDGE_IDLE || !valid_adu(request, request_length)) return false;

    pending_transaction = modbus_get_be16(&request[0]);
    pending_unit_id = request[6];
    pending_function = request[7];
    pdu_length = request_length - MODBUS_TCP_MBAP_LENGTH;

    if (pending_unit_id == GATEWAY_IO_UNIT_ID) {
        if (!modbus_tcp_bridge_process_local_with_admission(
                request, request_length, pending_response,
                sizeof(pending_response), &pending_response_length,
                write_admission))
            return false;
        state = TCP_BRIDGE_RESPONSE_READY;
        return true;
    }

    if (pending_unit_id == MODBUS_RTU_BROADCAST_UNIT_ID) {
        /* MKS documents FC06/FC10 writes and explicitly states that Unit 0
         * never responds. Reject reads and malformed writes before putting an
         * unverifiable command on the shared serial bus. */
        if (!valid_mks_broadcast_pdu(&request[7], pdu_length))
            return build_exception(pending_transaction, pending_unit_id,
                                   pending_function,
                                   (pending_function == MODBUS_FC_WRITE_SINGLE_REGISTER ||
                                    pending_function == MODBUS_FC_WRITE_MULTIPLE_REGISTERS) ?
                                   MODBUS_EX_ILLEGAL_DATA_VALUE :
                                   MODBUS_EX_ILLEGAL_FUNCTION);
        if (modbus_rtu_bridge_safety_active())
            return build_exception(pending_transaction, pending_unit_id,
                                   pending_function, MODBUS_EX_SERVER_DEVICE_BUSY);
        for (size_t i = 0U; i < sizeof(pending_broadcast_echo); ++i)
            pending_broadcast_echo[i] = request[7U + i];
        if (!start_plc_write(pending_unit_id, &request[7], pdu_length, now_ms,
                             write_admission))
            return true;
        state = TCP_BRIDGE_RTU_PENDING;
        return true;
    }

    if (pending_unit_id < GATEWAY_MKS_UNIT_ID_FIRST ||
        pending_unit_id > GATEWAY_MKS_UNIT_ID_LAST)
        return build_exception(pending_transaction, pending_unit_id,
                               pending_function, MODBUS_EX_GATEWAY_PATH_UNAVAILABLE);

    if (modbus_rtu_bridge_safety_active())
        return build_exception(pending_transaction, pending_unit_id,
                               pending_function, MODBUS_EX_SERVER_DEVICE_BUSY);
    if (is_modbus_write_function(pending_function)) {
        const uint8_t write_error = remote_write_exception(&request[7], pdu_length);
        if (write_error != 0U)
            return build_exception(pending_transaction, pending_unit_id,
                                   pending_function, write_error);
        if (!start_plc_write(pending_unit_id, &request[7], pdu_length, now_ms,
                             write_admission))
            return true;
        state = TCP_BRIDGE_RTU_PENDING;
        return true;
    }
    if (!is_modbus_read_function(pending_function)) {
        /* Unknown/vendor-specific PDU framing stays transparent. Since its
         * read/write meaning is unknown (including FC21/FC22), reserve the
         * lease across the bounded UART-start call. This cannot renew
         * activity or recover SAFE; it only orders a start already admitted
         * at age < 250 ms before the supervisor's timeout transition. */
        bool reserved = false;
        bool started;
        if (modbus_rtu_bridge_result() != MODBUS_RTU_IDLE)
            return build_exception(pending_transaction, pending_unit_id,
                                   pending_function,
                                   MODBUS_EX_SERVER_DEVICE_BUSY);
        if (opaque_tx_reserve != NULL) {
            if (opaque_tx_release == NULL || !opaque_tx_reserve())
                return build_exception(pending_transaction, pending_unit_id,
                                       pending_function,
                                       MODBUS_EX_SERVER_DEVICE_BUSY);
            reserved = true;
        }
        started = modbus_rtu_bridge_start(pending_unit_id, &request[7],
                                          pdu_length, now_ms);
        if (reserved) opaque_tx_release();
        if (!started)
            return build_exception(pending_transaction, pending_unit_id,
                                   pending_function,
                                   MODBUS_EX_GATEWAY_PATH_UNAVAILABLE);
        state = TCP_BRIDGE_RTU_PENDING;
        return true;
    }
    if (!modbus_rtu_bridge_start(pending_unit_id, &request[7], pdu_length, now_ms))
        return build_exception(pending_transaction, pending_unit_id,
                               pending_function, MODBUS_EX_GATEWAY_PATH_UNAVAILABLE);
    state = TCP_BRIDGE_RTU_PENDING;
    return true;
}

void modbus_tcp_bridge_tick(uint32_t now_ms)
{
    uint8_t rtu_response[MODBUS_RTU_ADU_MAX_LENGTH];
    size_t rtu_response_length = 0U;
    modbus_rtu_result_t rtu_result;

    if (state != TCP_BRIDGE_RTU_PENDING) return;
    (void)now_ms; /* RTU timing is advanced centrally by gateway_app_poll(). */

    rtu_result = modbus_rtu_bridge_result();
    if (rtu_result == MODBUS_RTU_PENDING) return;
    if (rtu_result == MODBUS_RTU_BROADCAST_SENT) {
        if (!modbus_rtu_bridge_take_broadcast_sent()) {
            modbus_rtu_bridge_cancel();
            (void)build_exception(pending_transaction, pending_unit_id,
                                  pending_function,
                                  MODBUS_EX_GATEWAY_PATH_UNAVAILABLE);
            return;
        }
        (void)build_broadcast_transmit_ack();
        return;
    }
    if (rtu_result != MODBUS_RTU_SUCCESS ||
        !modbus_rtu_bridge_take_response(rtu_response, sizeof(rtu_response),
                                         &rtu_response_length)) {
        modbus_rtu_bridge_cancel();
        (void)build_exception(pending_transaction, pending_unit_id,
                              pending_function, MODBUS_EX_GATEWAY_TARGET_NO_RESPONSE);
        return;
    }

    /* RTU response is Unit + PDU + CRC. TCP needs MBAP + PDU. */
    if (rtu_response_length < 5U || rtu_response_length > MODBUS_RTU_ADU_MAX_LENGTH) {
        (void)build_exception(pending_transaction, pending_unit_id,
                              pending_function, MODBUS_EX_GATEWAY_TARGET_NO_RESPONSE);
        return;
    }
    modbus_put_be16(&pending_response[0], pending_transaction);
    modbus_put_be16(&pending_response[2], MODBUS_TCP_PROTOCOL_ID);
    modbus_put_be16(&pending_response[4], (uint16_t)(rtu_response_length - 2U));
    pending_response[6] = rtu_response[0];
    for (size_t i = 1U; i < rtu_response_length - 2U; ++i)
        pending_response[6U + i] = rtu_response[i];
    pending_response_length = rtu_response_length + 4U;
    state = TCP_BRIDGE_RESPONSE_READY;
}

bool modbus_tcp_bridge_busy(void)
{
    return state != TCP_BRIDGE_IDLE;
}

bool modbus_tcp_bridge_take_response(uint8_t *response, size_t response_capacity,
                                     size_t *response_length)
{
    if (state != TCP_BRIDGE_RESPONSE_READY || !response || !response_length ||
        response_capacity < pending_response_length) return false;
    for (size_t i = 0U; i < pending_response_length; ++i) response[i] = pending_response[i];
    *response_length = pending_response_length;
    pending_response_length = 0U;
    state = TCP_BRIDGE_IDLE;
    return true;
}

void modbus_tcp_bridge_cancel(void)
{
    if (state == TCP_BRIDGE_RTU_PENDING) modbus_rtu_bridge_cancel();
    pending_response_length = 0U;
    state = TCP_BRIDGE_IDLE;
}
