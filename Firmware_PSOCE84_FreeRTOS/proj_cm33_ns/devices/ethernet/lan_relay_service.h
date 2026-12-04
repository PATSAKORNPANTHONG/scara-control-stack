#ifndef LAN_RELAY_SERVICE_H
#define LAN_RELAY_SERVICE_H

#include <stdbool.h>
#include <stdint.h>

/* Call once during gateway startup, then from the cooperative communication
 * loop. The service never waits for SPI or TCP completion. */
void lan_relay_service_init(void);
void lan_relay_service_tick(uint32_t now_ms);

/* Request a non-blocking all-relays-OFF frame. The request clears the desired
 * DO image, remains latched across link loss, and keeps relay admission closed
 * until the CLOSE ALL frame is transport-complete. */
void lan_relay_service_request_close_all(void);

/* True only after the current TCP generation has transported CLOSE ALL OFF.
 * This is transport readiness, not contact feedback. */
bool lan_relay_service_connected(void);

#endif
