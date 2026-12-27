#!/usr/bin/env python3
"""
EE4266 M3 – File DUY NHẤT cần sửa để chạy E1–E5 (đặc tả mục 2.1). Sửa phần CẤU HÌNH rồi chạy:
    python3 run_test.py
Luồng A cần bridge đang chạy trên Gateway. Mọi lượt cần logger đang chạy trên Server (HTTP cổng 8000).
"""
import json
import random
import re
import sys
from pathlib import Path

# ==============================================================================
# 1. CHỌN CÁCH CHẠY
#    SESSION = 1 | 2 | 3 : chạy cả buổi của ma trận 67 lượt, tự đặt tên, netem và xáo trộn thứ tự chế độ.
#                          Chạy lại cùng số buổi thì TIẾP TỤC từ lượt còn thiếu.
#                          CoAP và MQTT là hai firmware riêng nên chỉ chạy các lượt của PROTO (firmware đang nạp).
#    SESSION = 0         : chạy MỘT lượt theo mục 2 và mục 4 bên dưới (demo cho thầy).
# ==============================================================================
SESSION = 0
SEED = 42                       # Quyết định thứ tự xáo trộn; giữ nguyên cho cả 3 buổi

# ==============================================================================
# 2. MỘT LƯỢT (chỉ dùng khi SESSION = 0, riêng PROTO dùng cho cả hai cách)
#    Tên dạng E2-L10-ACON-r1 sẽ được tính vào kết quả nên phải đúng điều kiện chuẩn; demo thì đặt tên khác.
# ==============================================================================
PROTO = "coap"                  # Firmware ĐANG NẠP trên ESP32: "coap" (Luồng A) | "mqtt" (Luồng B)
RUN_NAME = "demo_1"
COAP_MODE = "con"               # "con" | "non"
MQTT_QOS = 1                    # 0 | 1 | 2

# ==============================================================================
# 3. THỜI GIAN (chuẩn M3: 200 / 10 / 120 / 30; E5 tự dùng DRAIN 180). Demo nhanh: 30 / 3 / 30 / 5
# ==============================================================================
N = 200                         # Số mẫu chính thức (1 mẫu/s)
WARMUP = 10                     # Số mẫu làm nóng (1 mẫu/s)
DRAIN = 120                     # Giây chờ xả tối đa
TAIL = 30                       # Giây theo dõi thêm

# ==============================================================================
# 4. ĐIỀU KIỆN MẠNG tc netem ("" = không áp; chỉ dùng khi SESSION = 0)
#    Ví dụ: "loss 10%" | "delay 50ms" | "delay 50ms 15ms distribution normal" | "delay 50ms reorder 25% 50%"
# ==============================================================================
WIFI_BOTH = ""                  # Cả hai chiều wlo1
WIFI_OUT = ""                   # Gateway -> ESP32
WIFI_IN = ""                    # ESP32 -> Gateway (qua ifb0)
UP_BOTH = ""                    # Cả hai chiều enp2s0
UP_OUT = ""                     # Gateway -> Server
UP_IN = ""                      # Server -> Gateway (qua ifb1)

E5_MODE = ""                    # "" | "down" (E5a) | "loss100" (E5b)
E5_CUT_AT = 60
E5_DURATION = 60

# ==============================================================================
# 5. THAM SỐ NẰM TRONG FIRMWARE: script KHÔNG đổi được, chỉ ghi vào run.json. Phải khớp code ESP32.
#    Tham số nào ESP32 tự in trong báo cáo UART thì lấy theo ESP32.
# ==============================================================================
COAP_PARAMS = {"ack_timeout_ms": 2000, "max_retransmit": 4, "nstart": 1}
MQTT_PARAMS = {"keepalive": 30, "clean_session": 0, "outbox_expired_ms": 300000, "retransmit_ms": 1000}
# Lệnh UART chuyển chế độ. Sai thì script tự dừng sau warm-up (soi gói tin thật) và in bảng "help" của ESP32.
UART_CMDS = {
    "con": ["mode con"], "non": ["mode non"],
    "qos0": ["qos 0"], "qos1": ["qos 1"], "qos2": ["qos 2"],
}

# ==============================================================================
# 6. PHẦN CỨNG, ĐƯỜNG DẪN & AN TOÀN
# ==============================================================================
IF_WIFI = "wlo1"
IF_UP = "enp2s0"
UP_CIDR = "192.168.100.1/24"    # IP tĩnh của enp2s0, đặt lại sau E5a
ESP_PORT = "/dev/ttyUSB0"
ESP_IP = ""                     # "" = tự dò trên wlo1
SERVER_IP = "192.168.100.2"
EXP_DIR = Path(__file__).resolve().parent.parent / "experiments"
BRIDGE_DIR = Path.home() / "Documents/EE4266/Gateway/bridge"

DRY_RUN = False                 # True: chỉ in cấu hình / kế hoạch, không chạy
CONFIRM_BEFORE_RUN = True


# ==============================================================================
# KIỂM TRA CẤU HÌNH & GỌI SCRIPT (ít khi cần sửa dưới dòng này)
# ==============================================================================
MODES = ["qos0", "qos1", "qos2", "non", "con"]
SHORT = {"qos0": "BQ0", "qos1": "BQ1", "qos2": "BQ2", "non": "ANON", "con": "ACON"}
CONDS = {                       # điều kiện -> (netem Wi-Fi, netem uplink, E5), luôn cả hai chiều
    "E1": ("", "", ""), "E2-L10": ("loss 10%", "", ""), "E2-L20": ("loss 20%", "", ""),
    "E3-L10": ("", "loss 10%", ""), "E4-D50": ("delay 50ms", "", ""),
    "E5-A": ("", "", "down"), "E5-B": ("", "", "loss100"),
}


def make_cfg(run, mode, wifi_out, wifi_in, up_out, up_in, e5):
    return {
        "proto": "coap" if mode in ("con", "non") else "mqtt", "run": run, "run_dir": str(EXP_DIR / run), "seed": SEED,
        "mode": mode, "n": N, "warmup": WARMUP, "drain": max(DRAIN, 180) if e5 and N >= 200 else DRAIN, "tail": TAIL,
        "netem": {"wifi_out": wifi_out, "wifi_in": wifi_in, "up_out": up_out, "up_in": up_in},
        "e5": {"mode": e5, "cut_at": E5_CUT_AT, "duration": E5_DURATION},
        "firmware": COAP_PARAMS if mode in ("con", "non") else MQTT_PARAMS, "uart_cmds": UART_CMDS,
        "if_wifi": IF_WIFI, "if_up": IF_UP, "up_cidr": UP_CIDR, "esp_port": ESP_PORT, "esp_ip": ESP_IP,
        "server_ip": SERVER_IP, "bridge_dir": str(BRIDGE_DIR),
    }


def matrix_cfg(base, run):
    """Cấu hình chuẩn của một ô ma trận, ví dụ base = 'E2-L10-ACON-r1'."""
    cond, short, _ = base.rsplit("-", 2)
    wifi, up, e5 = CONDS[cond]
    return make_cfg(run, next(m for m in MODES if SHORT[m] == short), wifi, wifi, up, up, e5)


def session_plan(k):
    """Buổi nào cũng mở đầu bằng E1; mỗi lần lặp xáo trộn thứ tự chế độ theo SEED (mục 6.2)."""
    def block(cond, rep, modes=MODES):
        m = random.Random(f"{SEED}/{cond}/{rep}").sample(modes, len(modes))
        return [f"{cond}-{SHORT[x]}-r{rep}" for x in m]
    mix = random.Random(f"{SEED}/{k}")
    p = block("E1", k)
    for c in mix.sample(["E2-L10", "E2-L20"], 2):
        p += block(c, k)
    p += block("E3-L10", 1) if k == 1 else block("E4-D50", 1) if k == 2 else []
    for c in mix.sample(["E5-A", "E5-B"], 2):
        p += block(c, k, ["con", "qos1"])
    return p


def check_rule(name, rule):
    t = rule.split()
    if "reorder" in t and "delay" not in t:
        raise ValueError(f"{name}: 'reorder' bắt buộc phải đi kèm 'delay'.")
    if "distribution" in t and not re.search(r"\bdelay \S+ \d\S*", rule):
        raise ValueError(f"{name}: 'distribution' bắt buộc phải đi kèm 'delay <ms> <jitter>'.")


def single_cfg():
    if PROTO not in ("coap", "mqtt") or COAP_MODE not in ("con", "non") or MQTT_QOS not in (0, 1, 2):
        raise ValueError("PROTO / COAP_MODE / MQTT_QOS không hợp lệ, xem chú thích ở mục 2.")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", RUN_NAME):
        raise ValueError("RUN_NAME chỉ gồm chữ không dấu, số, '_' và '-'.")
    if E5_MODE not in ("", "down", "loss100"):
        raise ValueError(f"E5_MODE không hợp lệ: {E5_MODE!r}.")
    for name, both, out, in_ in (("WIFI", WIFI_BOTH, WIFI_OUT, WIFI_IN), ("UP", UP_BOTH, UP_OUT, UP_IN)):
        if both and (out or in_):
            raise ValueError(f"Chỉ đặt {name}_BOTH HOẶC cặp {name}_OUT/{name}_IN, không đặt cùng lúc.")
        for r in (both, out, in_):
            check_rule(name, r)
    if E5_MODE and (UP_BOTH or UP_OUT or UP_IN):
        raise ValueError("Đang bật E5_MODE nên không được đặt thêm UP_*.")
    if E5_MODE and E5_CUT_AT + E5_DURATION >= N:
        raise ValueError(f"E5_CUT_AT + E5_DURATION phải nhỏ hơn N ({N}) để còn mẫu mới sau khi khôi phục.")
    mode = COAP_MODE if PROTO == "coap" else f"qos{MQTT_QOS}"
    cfg = make_cfg(RUN_NAME, mode, WIFI_OUT or WIFI_BOTH, WIFI_IN or WIFI_BOTH, UP_OUT or UP_BOTH, UP_IN or UP_BOTH, E5_MODE)
    m = re.fullmatch(r"((?:%s)-(?:%s)-r\d)(-t\d+)?" % ("|".join(CONDS), "|".join(SHORT.values())), RUN_NAME)
    if m:
        if cfg != matrix_cfg(m[1], RUN_NAME):
            raise ValueError(f"Tên {RUN_NAME} thuộc ma trận nhưng chế độ/netem/E5 không khớp tên. Sửa lại hoặc đặt tên khác.")
        check_standard()
    elif re.match(r"E\d-", RUN_NAME):
        raise ValueError("Tên bắt đầu bằng 'E<số>-' phải đúng dạng ma trận, ví dụ E1-BQ0-r1, E2-L10-ACON-r1, E5-A-BQ1-r2.")
    return cfg


def check_standard():
    if (N, WARMUP, DRAIN, TAIL, E5_CUT_AT, E5_DURATION) != (200, 10, 120, 30, 60, 60):
        raise ValueError("Lượt của ma trận phải dùng N=200, WARMUP=10, DRAIN=120, TAIL=30, E5 60/60.")


def run(cfg):
    if cfg["proto"] == "coap":
        import coap_exp as exp
    else:
        import mqtt_exp as exp
    return exp.run_exp(cfg)


def confirm():
    if CONFIRM_BEFORE_RUN:
        input("\nNhấn Enter để bắt đầu (Ctrl+C để hủy)... ")


def run_session():
    import exp_common as ec
    check_standard()
    if PROTO not in ("coap", "mqtt"):
        raise ValueError('PROTO chỉ nhận "coap" hoặc "mqtt".')
    plan = [b for b in session_plan(SESSION) if matrix_cfg(b, b)["proto"] == PROTO]
    done = {b for b in plan if ec.is_done(EXP_DIR, b)}
    for b in plan:
        print("[x]" if b in done else "[ ]", b)
    todo = [b for b in plan if b not in done]
    print(f"Buổi {SESSION}, firmware {PROTO}: còn {len(todo)}/{len(plan)} lượt, tối đa khoảng {len(todo) * 7 / 60:.1f} giờ")
    if DRY_RUN or not todo:
        return 0
    confirm()
    failed = streak = 0
    for b in todo:
        ok = False
        for _ in range(3):                               # lượt hỏng vẫn giữ lại, chạy lại với tên -t2, -t3
            ok = run(matrix_cfg(b, ec.free_name(EXP_DIR, b, SERVER_IP)))
            if ok:
                break
        failed, streak = failed + (not ok), 0 if ok else streak + 1
        if streak == 2:
            print("DỪNG: 2 lượt liên tiếp hỏng cả 3 lần. Kiểm tra hệ thống rồi chạy lại cùng lệnh để tiếp tục.")
            break
    print(f"KẾT THÚC buổi {SESSION}: {failed} lượt chưa hợp lệ")
    return int(failed > 0)


def main():
    if SESSION not in (0, 1, 2, 3):
        raise ValueError("SESSION chỉ nhận 0, 1, 2 hoặc 3.")
    if SESSION:
        return run_session()
    cfg = single_cfg()
    print(json.dumps(cfg, indent=2, ensure_ascii=False))
    if DRY_RUN:
        print("[DRY_RUN] Chỉ kiểm tra cấu hình, chưa chạy.")
        return 0
    import exp_common as ec
    if ec.free_name(EXP_DIR, RUN_NAME, SERVER_IP) != RUN_NAME:
        raise ValueError(f"Lượt {RUN_NAME} đã có dữ liệu trên Gateway hoặc Server. Hãy đổi RUN_NAME.")
    confirm()
    return int(not run(cfg))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as e:
        sys.exit(f"[DỪNG] {e}")
    except KeyboardInterrupt:
        sys.exit("\nĐã dừng theo yêu cầu; mạng đã được gỡ netem.")
