#pragma once

#include <stddef.h>
#include <stdint.h>

#define COAP_TIME_RSP_MAX 64

/* Tạo gói trả lời cho một gói CoAP nhận được. GET /time -> {"t_esp": <t_ms>}.
 * Trả về độ dài gói trả lời, 0 nếu không cần trả lời. */
size_t coap_time_reply(const uint8_t *req, size_t len, int64_t t_ms,
                       uint8_t rsp[COAP_TIME_RSP_MAX]);
