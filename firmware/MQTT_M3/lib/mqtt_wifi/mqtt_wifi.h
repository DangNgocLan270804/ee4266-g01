#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <sys/time.h>

/* ===================== CẤU HÌNH WIFI ===================== */
#define WIFI_SSID            "Clawnicals"
#define WIFI_PASS            "00000000"

/* ===================== CẤU HÌNH MQTT ===================== */
/* Test tạm: trỏ về laptop. Khi có Server thật đổi thành mqtt://192.168.100.2:1883, gộp chung thì mqtt://10.42.0.1:1883 */
#define BROKER_URI           "mqtt://192.168.100.2:1883"

#define GROUP_ID             "g01"               /* sửa thành số nhóm của bạn */
#define DEV_ID               "esp32-1"
#define CLIENT_ID            GROUP_ID "-" DEV_ID /* cố định, bắt buộc cho Clean Session = 0 */

#define TOPIC_DATA           "ee4266/" GROUP_ID "/" DEV_ID "/sensor/temperature"
#define TOPIC_STATUS         "ee4266/" GROUP_ID "/" DEV_ID "/status"

#define DEFAULT_KEEPALIVE_S  30                  /* demo LWT: gõ "ka 10" */
#define MSG_RETRANSMIT_MS    1000                /* message_retransmit_timeout, ghi vào run.json */
/* ========================================================= */

/* Giờ epoch tính bằng mili-giây, dùng chung cho mọi mốc thời gian */
static inline int64_t now_ms(void)
{
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;
}

/* Hàm được gọi khi nhận PUBACK (QoS 1) hoặc PUBCOMP (QoS 2) */
typedef void (*mqtt_published_cb_t)(int msg_id);

/* ---- WiFi ---- */
void wifi_init_sta(void);          /* khởi tạo và bắt đầu kết nối WiFi station */
void wifi_wait_connected(void);    /* chặn cho tới khi có IP */

/* ---- MQTT ---- */
void mqtt_set_published_cb(mqtt_published_cb_t cb);   /* gọi trước mqtt_start() */
void mqtt_start(void);                                /* tạo và chạy client (Clean Session = 0, LWT, ...) */
void mqtt_restart(int keepalive_s);                   /* đổi Keep Alive: tạo lại client */
bool mqtt_is_connected(void);
int  mqtt_get_keepalive(void);
int  mqtt_publish_data(const char *payload, int len, int qos);   /* trả về msg_id (>=0) hoặc <0 nếu lỗi */