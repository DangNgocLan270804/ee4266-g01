/*
 * wifi_config.c - WiFi station + MQTT client (xem API trong wifi_config.h)
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"

#include "esp_log.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "mqtt_client.h"

#include "mqtt_wifi.h"

/* E5 mất uplink 60 s: mặc định 30 s của esp-mqtt sẽ xóa bản tin đang chờ trong outbox */
#if !defined(CONFIG_MQTT_OUTBOX_EXPIRED_TIMEOUT_MS) || CONFIG_MQTT_OUTBOX_EXPIRED_TIMEOUT_MS < 300000
#error "menuconfig > ESP-MQTT Configurations: bật 'MQTT Using custom configurations', đặt 'Outbox message expired timeout' >= 300000"
#endif

static const char *TAG_NET = "NET";

/* ---------------------------------------------------------- */
/* WiFi                                                       */
/* ---------------------------------------------------------- */
static EventGroupHandle_t s_wifi_eg;
#define WIFI_CONNECTED_BIT BIT0

static void wifi_event_handler(void *arg, esp_event_base_t base,
                               int32_t event_id, void *event_data)
{
    if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_wifi_eg, WIFI_CONNECTED_BIT);
        ESP_LOGW(TAG_NET, "WiFi mất kết nối, thử lại...");
        esp_wifi_connect();
    } else if (base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *e = (ip_event_got_ip_t *)event_data;
        ESP_LOGI(TAG_NET, "Đã nhận IP: " IPSTR, IP2STR(&e->ip_info.ip));
        xEventGroupSetBits(s_wifi_eg, WIFI_CONNECTED_BIT);
    }
}

void wifi_init_sta(void)
{
    s_wifi_eg = xEventGroupCreate();

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID,
                                               &wifi_event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP,
                                               &wifi_event_handler, NULL));

    wifi_config_t wc = {
        .sta = {
            .ssid = WIFI_SSID,
            .password = WIFI_PASS,
            .threshold.authmode = WIFI_AUTH_WPA2_PSK,
        },
    };
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wc));
    ESP_ERROR_CHECK(esp_wifi_start());
    esp_wifi_set_ps(WIFI_PS_NONE);   /* tắt tiết kiệm điện để độ trễ ổn định khi đo */
    ESP_LOGI(TAG_NET, "Đang kết nối WiFi \"%s\"...", WIFI_SSID);
}

void wifi_wait_connected(void)
{
    xEventGroupWaitBits(s_wifi_eg, WIFI_CONNECTED_BIT, pdFALSE, pdTRUE, portMAX_DELAY);
}

/* ---------------------------------------------------------- */
/* MQTT                                                       */
/* ---------------------------------------------------------- */
static esp_mqtt_client_handle_t s_client;
static volatile bool            s_connected = false;
static int                      s_keepalive = DEFAULT_KEEPALIVE_S;
static mqtt_published_cb_t      s_published_cb = NULL;

void mqtt_set_published_cb(mqtt_published_cb_t cb)
{
    s_published_cb = cb;
}

bool mqtt_is_connected(void)
{
    return s_connected;
}

int mqtt_get_keepalive(void)
{
    return s_keepalive;
}

static void mqtt_event_handler(void *handler_args, esp_event_base_t base,
                               int32_t event_id, void *event_data)
{
    esp_mqtt_event_handle_t event = event_data;

    switch ((esp_mqtt_event_id_t)event_id) {
    case MQTT_EVENT_CONNECTED:
        s_connected = true;
        printf("MQTT_EVT ts=%lld evt=CONNECTED session_present=%d\n",
               (long long)now_ms(), event->session_present);
        ESP_LOGI(TAG_NET, "MQTT đã kết nối (session_present=%d)", event->session_present);
        /* status retained: online (LWT sẽ đặt lại thành offline nếu mất kết nối đột ngột) */
        esp_mqtt_client_publish(s_client, TOPIC_STATUS, "online", 0, 1, 1);
        break;
    case MQTT_EVENT_DISCONNECTED:
        s_connected = false;
        printf("MQTT_EVT ts=%lld evt=DISCONNECTED\n", (long long)now_ms());
        ESP_LOGW(TAG_NET, "MQTT mất kết nối (client tự kết nối lại)");
        break;
    case MQTT_EVENT_PUBLISHED:
        if (s_published_cb) {
            s_published_cb(event->msg_id);
        }
        break;
    case MQTT_EVENT_ERROR:
        printf("MQTT_EVT ts=%lld evt=ERROR type=%d sock_errno=%d\n",
               (long long)now_ms(), event->error_handle->error_type,
               event->error_handle->esp_transport_sock_errno);
        ESP_LOGE(TAG_NET, "MQTT lỗi, error_type = %d", event->error_handle->error_type);
        break;
    default:
        break;
    }
}

void mqtt_start(void)
{
    esp_mqtt_client_config_t cfg = {
        .broker.address.uri = BROKER_URI,
        .credentials.client_id = CLIENT_ID,
        .session.keepalive = s_keepalive,
        .session.disable_clean_session = true,          /* Clean Session = 0 */
        .session.message_retransmit_timeout = MSG_RETRANSMIT_MS,
        .session.last_will.topic = TOPIC_STATUS,
        .session.last_will.msg = "offline",
        .session.last_will.msg_len = 7,
        .session.last_will.qos = 1,
        .session.last_will.retain = 1,
        .network.reconnect_timeout_ms = 2000,
    };

    s_client = esp_mqtt_client_init(&cfg);
    esp_mqtt_client_register_event(s_client, ESP_EVENT_ANY_ID, mqtt_event_handler, NULL);
    ESP_ERROR_CHECK(esp_mqtt_client_start(s_client));
}

void mqtt_restart(int keepalive_s)
{
    s_keepalive = keepalive_s;
    s_connected = false;
    if (s_client) {
        esp_mqtt_client_stop(s_client);
        esp_mqtt_client_destroy(s_client);
        s_client = NULL;
    }
    mqtt_start();
}

int mqtt_publish_data(const char *payload, int len, int qos)
{
    return esp_mqtt_client_publish(s_client, TOPIC_DATA, payload, len, qos, 0);
}