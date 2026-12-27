/*
 * EE4266 - ESP32, LUỒNG B (MQTT trực tiếp) - mốc M1 và M3 (E1–E5)
 *
 *   wifi_config.*   : WiFi + MQTT (Clean Session = 0, Client ID cố định, LWT, status retained)
 *   sample_engine.* : SNTP, sinh mẫu, hàng đợi, bộ đếm nguồn
 *   coap_time.*     : trả lời CoAP GET /time để Gateway đo độ lệch đồng hồ
 *   main.c          : cảm biến giả lập, lệnh UART, app_main
 *
 * Giá trị cảm biến v là GIẢ LẬP (ghi rõ trong README).
 *
 * Lệnh UART (gõ trong monitor, kết thúc bằng Enter):
 *   run <id>       đặt mã lượt chạy
 *   start [n]      bắt đầu sinh n mẫu (mặc định 200), 1 mẫu/s
 *   stop           ngừng sinh mẫu, chờ gửi nốt rồi in báo cáo
 *   status         xem cấu hình, kết nối, trạng thái, hàng đợi
 *   stats          xem bộ đếm nguồn
 *   report         in lại báo cáo CSV của lượt gần nhất
 *   time           in giờ hiện tại (t_esp, epoch ms)
 *   qos <0|1|2>    đổi QoS khi publish
 *   ka <giây>      đổi Keep Alive (demo LWT: ka 10)
 */

#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "esp_log.h"
#include "esp_random.h"
#include "nvs_flash.h"
#include "driver/uart.h"
#include "lwip/sockets.h"

#include "mqtt_wifi.h"
#include "sample_engine.h"
#include "coap_time.h"

static const char *TAG = "MAIN";

#define CMD_HELP "run <id> | start [n] | stop | status | stats | report | time | qos <0|1|2> | ka <giây>"

/* ---------------- Cảm biến giả lập: 25.0 ~ 30.0 ---------------- */
static float read_sensor(void)
{
    return 25.0f + (float)(esp_random() % 500) / 100.0f;
}

/* ---------------- Lệnh UART ---------------- */
static void handle_cmd(char *line)
{
    int a;

    if (strncmp(line, "start", 5) == 0) {
        int n = DEFAULT_SAMPLES;
        if (line[5] != '\0' && sscanf(line + 5, "%d", &n) != 1) {
            printf("Cú pháp: start [n]\n");
            return;
        }
        engine_start_run(n);
    } else if (strncmp(line, "run ", 4) == 0) {
        engine_set_run(line + 4);
    } else if (strcmp(line, "stop") == 0) {
        engine_stop_run();
    } else if (strcmp(line, "status") == 0) {
        engine_show();
    } else if (strcmp(line, "stats") == 0) {
        engine_print_stats();
    } else if (strcmp(line, "report") == 0) {
        engine_print_report();
    } else if (strcmp(line, "time") == 0) {
        printf("t_esp=%lld\n", (long long)now_ms());
    } else if (sscanf(line, "qos %d", &a) == 1) {
        engine_set_qos(a);
    } else if (sscanf(line, "ka %d", &a) == 1) {
        if (!engine_is_idle()) {
            printf("Không đổi Keep Alive khi đang chạy.\n");
        } else if (a < 1 || a > 3600) {
            printf("Keep Alive hợp lệ: 1..3600 giây.\n");
        } else {
            printf("Keep Alive = %d s, đang kết nối lại MQTT...\n", a);
            mqtt_restart(a);
        }
    } else if (line[0] != '\0') {
        printf("Lệnh không hợp lệ. Dùng: " CMD_HELP "\n");
    }
}

static void console_task(void *arg)
{
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 512, 0, 0, NULL, 0));

    char line[64];
    size_t n = 0;

    for (;;) {
        uint8_t c;
        int r = uart_read_bytes(UART_NUM_0, &c, 1, pdMS_TO_TICKS(200));
        sntp_housekeeping();   /* dừng SNTP sau lần đồng bộ đầu (F1) */
        if (r <= 0) {
            continue;
        }
        if (c == '\r' || c == '\n') {
            if (n > 0) {
                line[n] = '\0';
                handle_cmd(line);
                n = 0;
            }
        } else if (n < sizeof(line) - 1) {
            line[n++] = (char)c;
        }
    }
}

/* ---------------- CoAP GET /time (UDP 5683) ---------------- */
static void coap_time_task(void *arg)
{
    struct sockaddr_in addr = {
        .sin_family = AF_INET,
        .sin_port = htons(5683),
        .sin_addr.s_addr = htonl(INADDR_ANY),
    };
    int sock = socket(AF_INET, SOCK_DGRAM, 0);
    if (sock < 0 || bind(sock, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        ESP_LOGE(TAG, "CoAP /time: không mở được cổng UDP 5683 (errno %d)", errno);
        if (sock >= 0) {
            close(sock);
        }
        vTaskDelete(NULL);
        return;
    }

    for (;;) {
        uint8_t req[128], rsp[COAP_TIME_RSP_MAX];
        struct sockaddr_in from;
        socklen_t from_len = sizeof(from);
        int n = recvfrom(sock, req, sizeof(req), 0, (struct sockaddr *)&from, &from_len);
        if (n < 0) {
            vTaskDelay(pdMS_TO_TICKS(100));
            continue;
        }
        size_t len = coap_time_reply(req, (size_t)n, now_ms(), rsp);
        if (len > 0) {
            sendto(sock, rsp, len, 0, (struct sockaddr *)&from, from_len);
        }
    }
}

/* ---------------- app_main ---------------- */
void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    engine_init(read_sensor);

    wifi_init_sta();
    wifi_wait_connected();

    sntp_start();
    mqtt_start();

    xTaskCreate(console_task, "console", 4096, NULL, 4, NULL);
    xTaskCreate(coap_time_task, "coap_time", 4096, NULL, 5, NULL);

    ESP_LOGI(TAG, "Sẵn sàng. Lệnh: " CMD_HELP);
}