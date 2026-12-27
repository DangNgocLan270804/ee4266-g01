/*
 * coap_time.c - phần CoAP (RFC 7252) vừa đủ cho GET /time
 * shortcut: bỏ qua mọi option ngoài Uri-Path, chuyển sang libcoap nếu cần thêm resource
 */
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "coap_time.h"

enum { TYPE_CON = 0, TYPE_NON = 1, TYPE_ACK = 2, TYPE_RST = 3 };
enum { CODE_GET = 0x01, CODE_CONTENT = 0x45, CODE_BAD_OPTION = 0x82,
       CODE_NOT_FOUND = 0x84, CODE_NOT_ALLOWED = 0x85 };

/* Đọc phần mở rộng 13/14 của delta hoặc length; false nếu gói hỏng */
static bool read_ext(const uint8_t **p, const uint8_t *end, uint32_t *v)
{
    if (*v == 13) {
        if (end - *p < 1) return false;
        *v = 13 + (*p)[0];
        *p += 1;
    } else if (*v == 14) {
        if (end - *p < 2) return false;
        *v = 269 + (((uint32_t)(*p)[0] << 8) | (*p)[1]);
        *p += 2;
    } else if (*v == 15) {
        return false;
    }
    return true;
}

static uint8_t route(uint8_t method, const uint8_t *p, const uint8_t *end)
{
    uint32_t opt = 0;
    int segments = 0;
    bool is_time = false;

    while (p < end && *p != 0xFF) {
        uint32_t delta = *p >> 4, olen = *p & 0x0F;
        p++;
        if (!read_ext(&p, end, &delta) || !read_ext(&p, end, &olen) ||
            olen > (size_t)(end - p)) {
            return CODE_BAD_OPTION;
        }
        opt += delta;
        if (opt == 11) {   /* Uri-Path */
            segments++;
            is_time = (olen == 4 && memcmp(p, "time", 4) == 0);
        }
        p += olen;
    }
    if (segments != 1 || !is_time) {
        return CODE_NOT_FOUND;
    }
    return method == CODE_GET ? CODE_CONTENT : CODE_NOT_ALLOWED;
}

size_t coap_time_reply(const uint8_t *req, size_t len, int64_t t_ms,
                       uint8_t rsp[COAP_TIME_RSP_MAX])
{
    if (len < 4 || (req[0] >> 6) != 1) {
        return 0;
    }
    uint8_t type = (req[0] >> 4) & 3, tkl = req[0] & 0x0F, code = req[1];

    if (type == TYPE_CON && code == 0) {   /* CoAP ping */
        rsp[0] = 0x40 | (TYPE_RST << 4);
        rsp[1] = 0;
        memcpy(rsp + 2, req + 2, 2);
        return 4;
    }
    /* chỉ nhận request (lớp 0.xx) kiểu CON hoặc NON */
    if (type > TYPE_NON || code == 0 || code >= 0x20 || tkl > 8 || len < 4u + tkl) {
        return 0;
    }

    size_t n = 4u + tkl;
    memcpy(rsp, req, n);   /* giữ nguyên Message ID và token */
    rsp[0] = 0x40 | ((type == TYPE_CON ? TYPE_ACK : TYPE_NON) << 4) | tkl;
    rsp[1] = route(code, req + n, req + len);
    if (rsp[1] == CODE_CONTENT) {
        rsp[n++] = 0xC1;   /* Content-Format = 50 (application/json) */
        rsp[n++] = 50;
        rsp[n++] = 0xFF;
        n += snprintf((char *)rsp + n, COAP_TIME_RSP_MAX - n, "{\"t_esp\": %lld}", (long long)t_ms);
    }
    return n;
}
