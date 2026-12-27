#!/usr/bin/env python3
"""
EE4266 M3 – E6 (lệnh LED), phần GATEWAY: bước 1-2-3, chờ Server làm 4-5-6, rồi 7-8. Sửa phần CẤU HÌNH rồi chạy:
    python3 e6_gateway.py
Cần sẵn: bridge chạy trên Gateway, logger.py chạy trên Server, ESP32 nạp firmware CoAP.
Khi màn hình báo CHỜ SERVER thì chạy trên Server:  python e6_server.py   (bật trước cũng được, không phải sửa gì).
Cổng UART, card mạng, thư mục bridge lấy từ mục 6 của run_test.py.
"""
import asyncio
import csv
import io
import json
import os
import queue
import re
import sys
import time

import exp_common as ec
import run_test as r
from coap_exp import CoapFlow

# ============================== CẤU HÌNH (chỉ sửa ở đây) ==============================
TEN_LUOT = "E6-L0-r1"           # "E6-L0-r1" | "E6-L10-r1" | "E6-FUNC-r1"; chạy lại thì thêm đuôi -t2, -t3
KIEU_TEST = "chuan_100"         # "chuan_100" | "kiem_thu_5_case" (dùng với E6-FUNC)
WIFI_NETEM = ""                 # "" cho L0 và FUNC | "loss 10%" cho L10; luôn áp cả hai chiều
SO_LENH = 100
NHIP_GUI_GIAY = 2.0
TTL_MS = 10000
VER_BAT_DAU = 1
RESET_ESP_TRUOC_LUOT = True     # False thì VER_BAT_DAU phải lớn hơn last_ver đang có trên ESP32
DRAIN_GIAY = 90                 # chờ ACK sau lệnh cuối
TAIL_GIAY = 20                  # chờ thêm để bắt ACK muộn hoặc lặp
CHO_SERVER_BAT_GIAY = 300
CHO_SERVER_XONG_GIAY = 600
# ======================================================================================

TOPIC_DK = f"ee4266/{ec.GROUP}/ctl/e6"


def make_cfg():
    if not re.fullmatch(r"[A-Za-z0-9_-]+", TEN_LUOT):
        raise ValueError("TEN_LUOT chỉ gồm chữ không dấu, số, '_' và '-'.")
    if KIEU_TEST not in ("chuan_100", "kiem_thu_5_case"):
        raise ValueError('KIEU_TEST chỉ nhận "chuan_100" hoặc "kiem_thu_5_case".')
    r.check_rule("WIFI_NETEM", WIFI_NETEM)
    if SO_LENH * NHIP_GUI_GIAY + DRAIN_GIAY + TAIL_GIAY >= CHO_SERVER_XONG_GIAY:
        raise ValueError("CHO_SERVER_XONG_GIAY phải lớn hơn SO_LENH * NHIP_GUI_GIAY + DRAIN_GIAY + TAIL_GIAY.")
    m = re.fullmatch(r"E6-(L0|L10)-r(\d)(-t\d+)?", TEN_LUOT)
    if m and (KIEU_TEST, WIFI_NETEM, SO_LENH, NHIP_GUI_GIAY, TTL_MS) != ("chuan_100", {"L0": "", "L10": "loss 10%"}[m[1]], 100, 2, 10000):
        raise ValueError(f"{TEN_LUOT} là lượt tính kết quả: phải là chuan_100, 100 lệnh, 2 s/lệnh, TTL 10000 và netem đúng tên. Demo thì đặt tên khác.")
    if not m and re.match(r"E\d-(?!FUNC-)", TEN_LUOT):
        raise ValueError("Tên bắt đầu bằng 'E<số>-' chỉ nhận E6-L0-r1, E6-L10-r1, E6-FUNC-r1 (có thể thêm -t2).")
    return {
        **r.make_cfg(TEN_LUOT, "con", WIFI_NETEM, WIFI_NETEM, "", "", ""),
        "mode": "put", "uart_cmds": {"put": r.UART_CMDS["con"]}, "n": SO_LENH, "drain": DRAIN_GIAY, "tail": 0,      # tail do Server chờ
        "reset": RESET_ESP_TRUOC_LUOT, "cell": {"exp": "E6", "cond": {"L0": "L00"}.get(m[1], m[1]), "rep": int(m[2])} if m else {},
        "e6": {"ten_luot": TEN_LUOT, "kieu_test": KIEU_TEST, "so_lenh": SO_LENH, "nhip_gui_giay": NHIP_GUI_GIAY, "ttl_ms": TTL_MS,
               "ver_bat_dau": VER_BAT_DAU, "drain_giay": DRAIN_GIAY, "tail_giay": TAIL_GIAY},
    }


async def put_json_hong(ip):
    """Case 5: PUT CON với JSON cụt, gửi thẳng tới ESP32 -> mã trả lời, phải là 4.00."""
    import aiocoap
    ctx = await aiocoap.Context.create_client_context()
    try:
        m = aiocoap.Message(code=aiocoap.PUT, uri=f"coap://{ip}/actuator/led", payload=b'{"cmd_id":"g01-hong","ver":')
        m.opt.content_format = 50
        return str((await asyncio.wait_for(ctx.request(m).response, 10)).code)
    except Exception as e:                               # noqa: BLE001 – không trả lời cũng là một kết quả, ghi lại
        return repr(e)
    finally:
        await ctx.shutdown()


class E6Flow(CoapFlow):
    """Bắt tay với e6_server.py qua TOPIC_DK (QoS 1, không retain). run_steps gọi commands() sau warm-up, final_led() sau khi gỡ netem."""
    kq = {}

    def _led(self, esp):
        txt = esp.uart.text_after("status")
        m = re.search(r"\bled=(\d) last_ver=(-?\d+)", txt)
        if not m:
            raise ec.RunError(f'"status" của ESP32 không có led= và last_ver=: {txt[-200:]}')
        return txt, int(m[1]), int(m[2])

    def commands(self, esp):
        import paho.mqtt.client as mqtt
        from paho.mqtt.enums import CallbackAPIVersion
        last = self._led(esp)[2]
        if last >= VER_BAT_DAU:
            raise ec.RunError(f"ESP32 đang ở last_ver={last}: đặt VER_BAT_DAU lớn hơn, hoặc RESET_ESP_TRUOC_LUOT = True")
        run_id, inbox = f"{TEN_LUOT}_{time.strftime('%Y%m%d_%H%M%S')}", queue.Queue()
        self.kq = {"run_id": run_id}

        def on_message(_c, _u, m):
            try:
                tin = json.loads(m.payload)
                if tin["run_id"] == run_id and tin["loai"] in ("STARTED", "DONE", "ERROR"):
                    inbox.put(tin)
            except (ValueError, KeyError, TypeError):
                pass
        c = mqtt.Client(CallbackAPIVersion.VERSION2)
        c.on_connect = lambda c_, *_: c_.subscribe(TOPIC_DK, qos=1)
        c.on_message = on_message
        c.connect(self.cfg["server_ip"], 1883, 30)
        c.loop_start()

        def gui(loai, **k):
            return c.publish(TOPIC_DK, json.dumps({"loai": loai, "run_id": run_id, **k}), qos=1, retain=False)
        print("\n" + "*" * 78 + f"\n  >>> [BƯỚC 1-2-3 XONG] CHỜ SERVER, run_id={run_id}\n"
              "  Trên Server, trong thư mục server\\tools, gõ:   python e6_server.py\n" + "*" * 78 + "\a", flush=True)
        t0, han, xong = None, time.monotonic() + CHO_SERVER_BAT_GIAY, False
        try:
            while not xong:
                if t0 is None:
                    gui("READY", du_lieu=self.cfg["e6"])
                try:
                    tin = inbox.get(timeout=2)
                except queue.Empty:
                    if time.monotonic() > han:
                        raise ec.RunError("quá giờ chờ Server " + ("bật e6_server.py" if t0 is None else "làm xong bước 4-5-6")) from None
                    continue
                if tin["loai"] == "ERROR":
                    raise ec.RunError(f"Server báo lỗi: {tin['ly_do']}")
                if tin["loai"] == "DONE":
                    xong = True
                else:
                    t0, han = ec.now_ms(), time.monotonic() + CHO_SERVER_XONG_GIAY
                    ec.say(">>> [ĐANG ĐO] Server đang chạy bước 4-5-6, chờ DONE")
        finally:
            if not xong:
                gui("GATEWAY_ABORT").wait_for_publish(5)
            c.disconnect()
            c.loop_stop()
        ec.say(">>> [NHẬN DONE] Chạy bước 7-8")
        s, bang = tin["du_lieu"]["e6_summary"], tin["du_lieu"]["e6_commands_csv"]
        self.kq["e6_summary"], self.lenh = s, list(csv.DictReader(io.StringIO(bang)))
        with open(os.path.join(self.cfg["run_dir"], "e6_commands.csv"), "w", encoding="utf-8", newline="") as f:
            f.write(bang)
        with open(os.path.join(self.cfg["run_dir"], "e6_summary.json"), "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=2)
        if KIEU_TEST == "kiem_thu_5_case":
            ma = asyncio.run(put_json_hong(esp.ip()))
            self.kq["kiem_thu"] = {**{x["case"]: x["status"] == x["case"] for x in self.lenh}, "bad_request": ma.startswith("4.00")}
            ec.say(f"  5 case: {self.kq['kiem_thu']} (JSON hỏng -> {ma})")
        return [t0 or ec.now_ms(), ec.now_ms()], {"sent": s["sent"], "acked": s["acked"]}

    def final_led(self, esp):
        """Đối chiếu theo last_ver của ESP32: lệnh đã thực thi mà mất phản hồi "applied" vẫn phải được tính."""
        txt, led, ver = self._led(esp)
        dung = {int(x["ver"]): int(x["led"]) for x in self.lenh}.get(ver)
        self.kq["led_cuoi"] = {"esp32_ver": ver, "esp32_led": led, "lenh_led": dung,
                               "khop": led == dung and ver >= (self.kq["e6_summary"]["ver_applied_cuoi"] or 0)}
        s = self.kq["e6_summary"]
        ec.say("  " + ", ".join(f"{k}={s[k]}" for k in ("sent", "acked", "missing", "applied", "duplicate", "stale", "expired", "p50_ms", "p95_ms", "max_ms"))
               + f" | LED cuối {'KHỚP' if self.kq['led_cuoi']['khop'] else 'KHÔNG KHỚP'} {self.kq['led_cuoi']}")
        return txt

    def meta(self):
        return {**super().meta(), **self.kq}


def main():
    cfg = make_cfg()
    if ec.free_name(r.EXP_DIR, TEN_LUOT, r.SERVER_IP) != TEN_LUOT:
        raise ValueError(f"Lượt {TEN_LUOT} đã có dữ liệu trên Gateway hoặc Server. Đổi hậu tố, ví dụ {TEN_LUOT}-t2.")
    ok = ec.run_steps(cfg, E6Flow(cfg))
    print(f">>> [HOÀN TẤT] {'HỢP LỆ' if ok else 'KHÔNG HỢP LỆ, xem notes trong run.json'}. Toàn bộ file nằm trong: {cfg['run_dir']}")
    return int(not ok)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as e:
        sys.exit(f"[DỪNG] {e}")
    except KeyboardInterrupt:
        sys.exit("\nĐã dừng theo yêu cầu; mạng đã được gỡ netem.")
