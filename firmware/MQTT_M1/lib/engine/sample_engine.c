/*
 * sample_engine.c - sinh mẫu (esp_timer) -> queue -> tác vụ gửi, SNTP, bộ đếm,
 * mốc t_gen / t_send_start / t_done, báo cáo CSV qua UART, boot counter NVS.
 * API: xem sample_engine.h
 */
#include <stdio.h>
#include <string.h>
#include <ctype.h>
#include <stdint.h>
#include <stdbool.h>
#include <sys/time.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"

#include "esp_log.h"
#include "esp_sntp.h"
#include "esp_timer.h"
#include "nvs.h"

#include "mqtt_wifi.h"
#include "sample_engine.h"

static const char *TAG_ENG = "ENGINE";

/* ---------------- Kiểu dữ liệu ---------------- */
typedef struct {
    uint32_t seq;
    int64_t  ts_ms;
    float    v;
} sample_t;

typedef struct {
    uint32_t seq;
    int32_t  msg_id;
    int64_t  t_gen;
    int64_t  t_send_start;   /* lần gửi đầu */
    int64_t  t_done;         /* PUBACK / PUBCOMP (QoS 0: lúc publish trả về) */
    bool     failed;
} rec_t;

typedef struct {
    uint32_t generated, enqueued, dropped_src, send_ok, send_fail, queue_max;
} counters_t;

typedef enum { RUN_IDLE = 0, RUN_RUNNING, RUN_DRAINING } run_state_t;

/* ---------------- Biến nội bộ ---------------- */
static volatile bool s_time_synced = false;
static bool          s_sntp_stopped = false;

static QueueHandle_t       s_queue;
static esp_timer_handle_t  s_gen_timer;
static portMUX_TYPE        s_mux = portMUX_INITIALIZER_UNLOCKED;
static float             (*s_sensor_fn)(void) = NULL;

static rec_t      s_rec[MAX_SAMPLES];
static counters_t s_cnt;

static volatile run_state_t s_state = RUN_IDLE;
static volatile uint32_t    s_seq = 0;
static volatile uint32_t    s_target = 0;
static volatile int64_t     s_drain_start = 0;

static uint32_t s_boot = 0;
static char     s_run[32] = DEFAULT_RUN_ID;
static int      s_qos = DEFAULT_QOS;

/* ---------------- Tiện ích ---------------- */
static int64_t now_ms(void)
{
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;
}

static uint32_t load_boot_counter(void)
{
    nvs_handle_t h;
    uint32_t boot = 0;
    if (nvs_open("node", NVS_READWRITE, &h) == ESP_OK) {
        nvs_get_u32(h, "boot", &boot);
        boot++;
        nvs_set_u32(h, "boot", boot);
        nvs_commit(h);
        nvs_close(h);
    }
    return boot;
}

bool engine_is_idle(void)
{
    return s_state == RUN_IDLE;
}

/* ---------------- SNTP (F1) ---------------- */
static void time_sync_cb(struct timeval *tv)
{
    s_time_synced = true;
    ESP_LOGI(TAG_ENG, "SNTP: đã đồng bộ giờ, epoch = %lld", (long long)tv->tv_sec);
}

void sntp_start(void)
{
    esp_sntp_setoperatingmode(SNTP_OPMODE_POLL);
    esp_sntp_setservername(0, SNTP_SERVER);
    esp_sntp_set_time_sync_notification_cb(time_sync_cb);
    esp_sntp_init();
}

/* Dừng SNTP sau lần đồng bộ đầu để không có nhảy đồng hồ trong lúc đo.
 * Gọi từ task thường (không gọi trong callback của lwIP). */
void sntp_housekeeping(void)
{
    if (s_time_synced && !s_sntp_stopped) {
        esp_sntp_stop();
        s_sntp_stopped = true;
        ESP_LOGI(TAG_ENG, "SNTP: đã dừng (không đồng bộ lại trong lúc chạy thí nghiệm)");
    }
}

/* ---------------- Bản ghi mốc thời gian / bộ đếm ---------------- */
/* Được mqtt gọi khi có PUBACK (QoS 1) hoặc PUBCOMP (QoS 2) */
static void mark_acked(int msg_id)
{
    if (msg_id <= 0) {
        return;
    }
    int64_t t = now_ms();
    portENTER_CRITICAL(&s_mux);
    for (int i = 0; i < MAX_SAMPLES; i++) {
        rec_t *r = &s_rec[i];
        if (r->msg_id == msg_id && r->t_send_start && !r->t_done && !r->failed) {
            r->t_done = t;
            s_cnt.send_ok++;
            break;
        }
    }
    portEXIT_CRITICAL(&s_mux);
}

static int count_pending(void)
{
    int n = 0;
    portENTER_CRITICAL(&s_mux);
    for (int i = 0; i < MAX_SAMPLES; i++) {
        if (s_rec[i].t_send_start && !s_rec[i].t_done && !s_rec[i].failed) {
            n++;
        }
    }
    portEXIT_CRITICAL(&s_mux);
    return n;
}

void engine_print_stats(void)
{
    counters_t c;
    portENTER_CRITICAL(&s_mux);
    c = s_cnt;
    portEXIT_CRITICAL(&s_mux);
    printf("generated=%lu enqueued=%lu dropped_src=%lu send_ok=%lu send_fail=%lu "
           "queue_max=%lu pending_ack=%d\n",
           (unsigned long)c.generated, (unsigned long)c.enqueued,
           (unsigned long)c.dropped_src, (unsigned long)c.send_ok,
           (unsigned long)c.send_fail, (unsigned long)c.queue_max, count_pending());
}

void engine_print_report(void)
{
    counters_t c;
    portENTER_CRITICAL(&s_mux);
    c = s_cnt;
    portEXIT_CRITICAL(&s_mux);

    uint32_t n = s_seq;
    if (n > MAX_SAMPLES) {
        n = MAX_SAMPLES;
    }

    printf("\n===RUN_BEGIN run=%s dev=%s boot=%lu qos=%d keepalive=%d "
           "retransmit_ms=%d queue_len=%d clean_session=0 broker=%s\n",
           s_run, DEV_ID, (unsigned long)s_boot, s_qos, mqtt_get_keepalive(),
           MSG_RETRANSMIT_MS, QUEUE_LEN, BROKER_URI);
    printf("COUNTERS generated=%lu enqueued=%lu dropped_src=%lu send_ok=%lu "
           "send_fail=%lu queue_max=%lu\n",
           (unsigned long)c.generated, (unsigned long)c.enqueued,
           (unsigned long)c.dropped_src, (unsigned long)c.send_ok,
           (unsigned long)c.send_fail, (unsigned long)c.queue_max);
    printf("seq,t_gen,t_send_start,t_done\n");
    for (uint32_t i = 0; i < n; i++) {
        printf("%lu,%lld,%lld,%lld\n", (unsigned long)s_rec[i].seq,
               (long long)s_rec[i].t_gen, (long long)s_rec[i].t_send_start,
               (long long)s_rec[i].t_done);
    }
    printf("===RUN_END\n");
}

/* ---------------- Sinh mẫu (timer) -> queue -> gửi ---------------- */
static void gen_timer_cb(void *arg)
{
    if (s_state != RUN_RUNNING) {
        return;
    }

    uint32_t seq = ++s_seq;
    int64_t t = now_ms();
    sample_t smp = { .seq = seq, .ts_ms = t, .v = s_sensor_fn ? s_sensor_fn() : 0.0f };

    if (seq <= MAX_SAMPLES) {
        portENTER_CRITICAL(&s_mux);
        s_rec[seq - 1].seq = seq;
        s_rec[seq - 1].t_gen = t;
        portEXIT_CRITICAL(&s_mux);
    }

    bool ok = (xQueueSend(s_queue, &smp, 0) == pdTRUE);
    uint32_t qlen = uxQueueMessagesWaiting(s_queue);

    portENTER_CRITICAL(&s_mux);
    s_cnt.generated++;
    if (ok) {
        s_cnt.enqueued++;
        if (qlen > s_cnt.queue_max) {
            s_cnt.queue_max = qlen;
        }
    } else {
        s_cnt.dropped_src++;
    }
    portEXIT_CRITICAL(&s_mux);

    if (seq >= s_target) {
        s_drain_start = t;
        s_state = RUN_DRAINING;   /* ngừng sinh mẫu, chờ gửi nốt và nhận ack */
    }
}

static void send_sample(const sample_t *s)
{
    char payload[160];
    int len = snprintf(payload, sizeof(payload),
                       "{\"run\":\"%s\",\"dev\":\"%s\",\"boot\":%lu,\"seq\":%lu,"
                       "\"ts\":%lld,\"v\":%.1f}",
                       s_run, DEV_ID, (unsigned long)s_boot, (unsigned long)s->seq,
                       (long long)s->ts_ms, s->v);

    rec_t *r = &s_rec[s->seq - 1];
    int qos = s_qos;

    portENTER_CRITICAL(&s_mux);
    r->t_send_start = now_ms();
    portEXIT_CRITICAL(&s_mux);

    int id = mqtt_publish_data(payload, len, qos);

    portENTER_CRITICAL(&s_mux);
    if (id < 0) {
        r->failed = true;
        s_cnt.send_fail++;
    } else if (qos == 0) {
        r->t_done = now_ms();    /* QoS 0 không có ack */
        s_cnt.send_ok++;
    } else {
        r->msg_id = id;          /* t_done được ghi khi có PUBLISHED */
    }
    portEXIT_CRITICAL(&s_mux);
}

static void finish_run(void)
{
    esp_timer_stop(s_gen_timer);
    xQueueReset(s_queue);
    s_state = RUN_IDLE;
    engine_print_report();
}

static void sender_task(void *arg)
{
    sample_t smp;

    for (;;) {
        if (s_state == RUN_DRAINING) {
            bool timeout = (now_ms() - s_drain_start) > DRAIN_TIMEOUT_MS;
            if ((uxQueueMessagesWaiting(s_queue) == 0 && count_pending() == 0) || timeout) {
                finish_run();
                continue;
            }
        }
        if (xQueueReceive(s_queue, &smp, pdMS_TO_TICKS(200)) == pdTRUE) {
            send_sample(&smp);
        }
    }
}

/* ---------------- API điều khiển lượt chạy ---------------- */
void engine_start_run(int n)
{
    if (s_state != RUN_IDLE) {
        printf("Đang có lượt chạy, gõ 'stop' để dừng.\n");
        return;
    }
    if (!s_time_synced) {
        printf("Chưa đồng bộ SNTP, chưa thể bắt đầu.\n");
        return;
    }
    if (!mqtt_is_connected()) {
        printf("MQTT chưa kết nối tới broker.\n");
        return;
    }
    if (n < 1) {
        n = 1;
    }
    if (n > MAX_SAMPLES) {
        n = MAX_SAMPLES;
    }

    portENTER_CRITICAL(&s_mux);
    memset(&s_cnt, 0, sizeof(s_cnt));
    memset(s_rec, 0, sizeof(s_rec));
    portEXIT_CRITICAL(&s_mux);

    xQueueReset(s_queue);
    s_seq = 0;
    s_target = (uint32_t)n;
    s_state = RUN_RUNNING;
    esp_timer_stop(s_gen_timer);
    ESP_ERROR_CHECK(esp_timer_start_periodic(s_gen_timer, SAMPLE_PERIOD_US));
    printf("Bắt đầu lượt '%s': %d mẫu, QoS %d, Keep Alive %d s.\n",
           s_run, n, s_qos, mqtt_get_keepalive());
}

void engine_stop_run(void)
{
    if (s_state == RUN_RUNNING) {
        s_drain_start = now_ms();
        s_state = RUN_DRAINING;
        printf("Đã ngừng sinh mẫu, đang chờ gửi nốt...\n");
    } else {
        printf("Không có lượt nào đang sinh mẫu.\n");
    }
}

void engine_set_qos(int q)
{
    if (s_state != RUN_IDLE) {
        printf("Không đổi QoS khi đang chạy.\n");
    } else if (q < 0 || q > 2) {
        printf("QoS phải là 0, 1 hoặc 2.\n");
    } else {
        s_qos = q;
        printf("QoS = %d\n", s_qos);
    }
}

void engine_set_run(const char *id)
{
    size_t len = strlen(id);
    bool ok = (len > 0 && len < sizeof(s_run));
    for (size_t i = 0; ok && i < len; i++) {
        if (!isalnum((unsigned char)id[i]) && id[i] != '-' && id[i] != '_') {
            ok = false;
        }
    }
    if (s_state != RUN_IDLE) {
        printf("Không đổi mã run khi đang chạy.\n");
    } else if (!ok) {
        printf("Mã run chỉ gồm chữ, số, '-' và '_' (tối đa %d ký tự).\n",
               (int)sizeof(s_run) - 1);
    } else {
        strcpy(s_run, id);
        printf("run = %s\n", s_run);
    }
}

void engine_show(void)
{
    printf("run=%s dev=%s boot=%lu qos=%d keepalive=%d mqtt=%s time=%s state=%d\n",
           s_run, DEV_ID, (unsigned long)s_boot, s_qos, mqtt_get_keepalive(),
           mqtt_is_connected() ? "connected" : "disconnected",
           s_time_synced ? "synced" : "not-synced", (int)s_state);
}

/* ---------------- Khởi tạo ---------------- */
void engine_init(float (*sensor_fn)(void))
{
    s_sensor_fn = sensor_fn;
    s_boot = load_boot_counter();
    ESP_LOGI(TAG_ENG, "dev=%s boot=%lu client_id=%s", DEV_ID, (unsigned long)s_boot, CLIENT_ID);

    s_queue = xQueueCreate(QUEUE_LEN, sizeof(sample_t));
    const esp_timer_create_args_t targs = {
        .callback = gen_timer_cb,
        .name = "gen",
    };
    ESP_ERROR_CHECK(esp_timer_create(&targs, &s_gen_timer));

    mqtt_set_published_cb(mark_acked);
    xTaskCreate(sender_task, "sender", 6144, NULL, 6, NULL);
}