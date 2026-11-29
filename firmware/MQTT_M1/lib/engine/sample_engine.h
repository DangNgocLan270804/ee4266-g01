#pragma once

#include <stdbool.h>

/* ===================== CẤU HÌNH ===================== */
#define SNTP_SERVER          "10.42.0.1"

#define DEFAULT_RUN_ID       "M1-test"
#define DEFAULT_QOS          1

#define SAMPLE_PERIOD_US     1000000            /* 1 mẫu/s */
#define DEFAULT_SAMPLES      200
#define MAX_SAMPLES          256                /* số bản ghi mốc thời gian lưu trong RAM */
#define QUEUE_LEN            100                /* hàng đợi nguồn (ghi vào run.json) */
#define DRAIN_TIMEOUT_MS     30000              /* chờ ack tối đa sau khi ngừng sinh mẫu */
/* ==================================================== */

/* Khởi tạo engine (gọi sau nvs_flash_init()).
 * sensor_fn: hàm đọc cảm biến (thật hoặc giả lập) do main.c cấp. */
void engine_init(float (*sensor_fn)(void));

/* ---- SNTP (F1: chỉ đồng bộ 1 lần lúc khởi động) ---- */
void sntp_start(void);
void sntp_housekeeping(void);   /* gọi định kỳ từ task thường: dừng SNTP sau lần đồng bộ đầu */

/* ---- Điều khiển lượt chạy ---- */
void engine_start_run(int n);
void engine_stop_run(void);
bool engine_is_idle(void);
void engine_set_qos(int q);
void engine_set_run(const char *id);

/* ---- Xuất thông tin qua UART ---- */
void engine_show(void);
void engine_print_stats(void);
void engine_print_report(void);