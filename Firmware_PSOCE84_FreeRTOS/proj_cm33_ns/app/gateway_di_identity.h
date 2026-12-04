#ifndef GATEWAY_DI_IDENTITY_H
#define GATEWAY_DI_IDENTITY_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint64_t nonce;
    bool valid;
} gateway_di_identity_t;

void gateway_di_identity_init(void);
gateway_di_identity_t gateway_di_identity_get(void);

#endif
