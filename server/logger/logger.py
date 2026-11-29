#!/usr/bin/env python3
"""
EE4266 – Logger trên Server (yêu cầu F7 của đề bài).

- Subscribe QoS 2, Clean Session = 0, Client ID cố định.
- Kiểm tra QoS được cấp trong SUBACK (phải là 2) và ghi lại.
- Ghi log THÔ mọi lần nhận, TRƯỚC mọi bước lọc: t_recv, topic, QoS, DUP, RETAIN, payload.
  Việc loại trùng làm ở bước phân tích (analysis/), không làm ở đây.

File ghi ra (JSON Lines, mỗi dòng 1 bản ghi) trong --out-dir:
  raw_<thời điểm>.jsonl    mỗi bản tin được giao cho logger (on_message)
  wire_<thời điểm>.jsonl   mỗi gói PUBLISH tới logger trên dây (kể cả bản DUP của QoS 2,
                           mà paho tự gộp lại không giao cho on_message)
  events_<thời điểm>.jsonl connect / suback / disconnect / cảnh báo

Gửi SIGHUP (Linux) để đóng file cũ và mở bộ file mới (dùng cho script chạy từng lượt):
  pkill -HUP -f logger.py

Ghi chú về t_recv:
  paho ghi message.timestamp (đồng hồ monotonic) ngay khi đọc xong gói PUBLISH.
  Với QoS 2, paho chỉ gọi on_message khi nhận PUBREL (trễ hơn 1 vòng PUBREC/PUBREL),
  nên logger quy đổi message.timestamp sang giờ hệ thống để t_recv là lúc PUBLISH tới,
  không phải lúc callback chạy. Cả hai mốc đều được ghi (t_recv_ms, t_cb_ms).
"""
import argparse
import base64
import json
import os
import re
import signal
import sys
import threading
import time

import paho.mqtt
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

paho_version = paho.mqtt.__version__   # cần paho-mqtt >= 2.0 (CallbackAPIVersion.VERSION2)


def now_ms() -> float:
    return time.time_ns() / 1e6


class JsonlFiles:
    """Ba file JSONL, ghi từng dòng và flush ngay (không mất dữ liệu nếu bị kill)."""

    def __init__(self, out_dir: str):
        self.out_dir = out_dir
        self.lock = threading.Lock()
        self.files = {}
        self.open_new()

    def open_new(self):
        with self.lock:
            for f in self.files.values():
                f.close()
            os.makedirs(self.out_dir, exist_ok=True)
            stamp = time.strftime('%Y%m%d_%H%M%S')
            self.stamp = stamp
            self.files = {
                name: open(os.path.join(self.out_dir, f'{name}_{stamp}.jsonl'), 'a', encoding='utf-8', buffering=1)
                for name in ('raw', 'wire', 'events')
            }

    def write(self, name: str, obj: dict):
        line = json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
        with self.lock:
            self.files[name].write(line + '\n')

    def close(self):
        with self.lock:
            for f in self.files.values():
                f.close()


# Dòng debug paho ghi cho mỗi PUBLISH đến (MQTT 3.1.1):
#   Received PUBLISH (d0, q2, r0, m5), 'ee4266/g03/esp32-1/sensor/temp', ...  (78 bytes)
WIRE_RE = re.compile(r"Received PUBLISH \(d(\d), q(\d), r(\d), m(\d+)\), '(.*)', \.\.\.\s+\((\d+) bytes\)")


def main():
    ap = argparse.ArgumentParser(description='EE4266 MQTT raw logger (F7)')
    ap.add_argument('--group', required=True, help='mã nhóm, ví dụ g03')
    ap.add_argument('--host', default='127.0.0.1', help='địa chỉ broker (logger chạy ngay trên Server)')
    ap.add_argument('--port', type=int, default=1883)
    ap.add_argument('--topic', default=None, help='mặc định ee4266/<group>/#')
    ap.add_argument('--client-id', default=None, help='mặc định ee4266-<group>-logger (CỐ ĐỊNH, không đổi giữa các lượt)')
    ap.add_argument('--keepalive', type=int, default=60)
    ap.add_argument('--out-dir', default='logs')
    ap.add_argument('--quiet', action='store_true', help='không in từng bản tin ra màn hình')
    args = ap.parse_args()

    topic = args.topic or f'ee4266/{args.group}/#'
    client_id = args.client_id or f'ee4266-{args.group}-logger'
    files = JsonlFiles(args.out_dir)
    stop = threading.Event()

    client = mqtt.Client(
        CallbackAPIVersion.VERSION2,
        client_id=client_id,
        clean_session=False,          # Clean Session = 0
        protocol=mqtt.MQTTv311,
    )
    client.reconnect_delay_set(min_delay=1, max_delay=8)

    def event(kind, **kw):
        rec = {'t_ms': round(now_ms(), 3), 'event': kind, **kw}
        files.write('events', rec)
        print(f"[{kind}] {kw}", flush=True)

    def on_connect(c, userdata, flags, reason_code, properties):
        event('connect', reason=str(reason_code), session_present=bool(flags.session_present),
              client_id=client_id, clean_session=0, keepalive=args.keepalive, host=args.host, port=args.port)
        if reason_code.is_failure:
            return
        # Subscribe lại mỗi lần kết nối (vô hại kể cả khi session đã có sẵn subscription).
        c.subscribe(topic, qos=2)

    def on_subscribe(c, userdata, mid, reason_code_list, properties):
        granted = [rc.value for rc in reason_code_list]   # MQTT 3.1.1: value = QoS được cấp, 0x80 = lỗi
        ok = all(g == 2 for g in granted)
        event('suback', topic=topic, requested_qos=2, granted_qos=granted, ok=ok)
        if not ok:
            event('warning', msg='QoS được cấp trong SUBACK KHÁC 2 - kiểm tra lại broker/ACL', granted_qos=granted)

    def on_disconnect(c, userdata, flags, reason_code, properties):
        event('disconnect', reason=str(reason_code))

    def on_message(c, userdata, msg):
        t_cb = time.time()
        mono_now = time.monotonic()
        t_recv = t_cb - (mono_now - msg.timestamp)      # lúc gói PUBLISH tới (xem docstring)
        try:
            payload = msg.payload.decode('utf-8')
            b64 = False
        except UnicodeDecodeError:
            payload = base64.b64encode(msg.payload).decode('ascii')
            b64 = True
        rec = {
            't_recv_ms': round(t_recv * 1000, 3),
            't_cb_ms': round(t_cb * 1000, 3),
            'topic': msg.topic,
            'qos': msg.qos,
            'dup': int(msg.dup),
            'retain': int(msg.retain),
            'mid': msg.mid,
            'len': len(msg.payload),
            'payload': payload,
        }
        if b64:
            rec['payload_b64'] = True
        files.write('raw', rec)
        if not args.quiet:
            print(f"{rec['t_recv_ms']:.3f} q{msg.qos} d{rec['dup']} r{rec['retain']} {msg.topic} {payload[:120]}", flush=True)

    def on_log(c, userdata, level, buf):
        if buf.startswith('Received PUBLISH'):
            m = WIRE_RE.match(buf)
            if m:
                d, q, r, mid, t, n = m.groups()
                files.write('wire', {'t_ms': round(now_ms(), 3), 'dup': int(d), 'qos': int(q), 'retain': int(r),
                                     'mid': int(mid), 'topic': t, 'len': int(n)})

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.on_log = on_log

    def handle_stop(signum, frame):
        stop.set()
        client.disconnect()

    def handle_hup(signum, frame):
        files.open_new()
        event('rotate', stamp=files.stamp)

    signal.signal(signal.SIGINT, handle_stop)
    signal.signal(signal.SIGTERM, handle_stop)
    if hasattr(signal, 'SIGHUP'):
        signal.signal(signal.SIGHUP, handle_hup)

    event('start', topic=topic, client_id=client_id, out_dir=os.path.abspath(args.out_dir),
          paho=paho_version, python=sys.version.split()[0])

    # connect_async + retry_first_connection: broker chưa chạy thì tự thử lại (1–8 s),
    # mất kết nối giữa chừng thì paho tự kết nối lại với cùng Client ID / session.
    client.connect_async(args.host, args.port, keepalive=args.keepalive)
    client.loop_forever(retry_first_connection=True)
    event('stop')
    files.close()


if __name__ == '__main__':
    main()
