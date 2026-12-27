/* Chạy trên máy tính, không cần ESP32:
 *   gcc -Wall -fsanitize=address,undefined -Ilib/coap_time test/test_coap_time.c lib/coap_time/coap_time.c -o t && ./t */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "coap_time.h"

int main(void)
{
    uint8_t r[COAP_TIME_RSP_MAX];

    /* CON GET /time, token AB CD -> ACK 2.05 cùng Message ID và token */
    const uint8_t get[] = {0x42, 0x01, 0x12, 0x34, 0xAB, 0xCD, 0xB4, 't', 'i', 'm', 'e'};
    const uint8_t head[] = {0x62, 0x45, 0x12, 0x34, 0xAB, 0xCD, 0xC1, 50, 0xFF};
    const char body[] = "{\"t_esp\": 1766511900123}";
    size_t n = coap_time_reply(get, sizeof(get), 1766511900123LL, r);
    assert(n == sizeof(head) + strlen(body));
    assert(memcmp(r, head, sizeof(head)) == 0 && memcmp(r + sizeof(head), body, strlen(body)) == 0);

    /* NON -> NON; có Uri-Host đứng trước Uri-Path vẫn nhận ra */
    const uint8_t non[] = {0x50, 0x01, 0, 1, 0x31, 'h', 0x84, 't', 'i', 'm', 'e'};
    assert(coap_time_reply(non, sizeof(non), 1, r) && r[0] == 0x50 && r[1] == 0x45);

    /* sai đường dẫn, /time/x, sai phương thức */
    const uint8_t other[] = {0x40, 0x01, 0, 1, 0xB1, 'x'};
    const uint8_t deep[] = {0x40, 0x01, 0, 1, 0xB4, 't', 'i', 'm', 'e', 0x01, 'x'};
    const uint8_t post[] = {0x40, 0x02, 0, 1, 0xB4, 't', 'i', 'm', 'e'};
    assert(coap_time_reply(other, sizeof(other), 1, r) == 4 && r[1] == 0x84);
    assert(coap_time_reply(deep, sizeof(deep), 1, r) == 4 && r[1] == 0x84);
    assert(coap_time_reply(post, sizeof(post), 1, r) == 4 && r[1] == 0x85);

    /* ping -> RST; ACK và gói sai phiên bản bị bỏ qua */
    const uint8_t ping[] = {0x40, 0, 0, 7}, ack[] = {0x60, 0x45, 0, 1}, v2[] = {0x80, 1, 0, 1};
    assert(coap_time_reply(ping, 4, 1, r) == 4 && r[0] == 0x70 && r[3] == 7);
    assert(coap_time_reply(ack, 4, 1, r) == 0 && coap_time_reply(v2, 4, 1, r) == 0);

    /* gói bị cắt cụt ở mọi độ dài: không đọc quá bộ đệm (kiểm bằng AddressSanitizer) */
    for (size_t k = 0; k < sizeof(get); k++) {
        uint8_t cut[k + 1];
        memcpy(cut, get, k);
        coap_time_reply(cut, k, 1, r);
    }

    /* token dài nhất + giờ dài nhất vẫn vừa bộ đệm trả lời */
    const uint8_t big[] = {0x48, 1, 0, 1, 1, 2, 3, 4, 5, 6, 7, 8, 0xB4, 't', 'i', 'm', 'e'};
    assert(coap_time_reply(big, sizeof(big), INT64_MIN, r) < COAP_TIME_RSP_MAX);

    puts("OK");
    return 0;
}
