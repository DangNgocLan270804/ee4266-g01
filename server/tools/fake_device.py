#!/usr/bin/env python3
"""
EE4266 – THIẾT BỊ GIẢ trên PC, CHỈ để thử broker + logger khi chưa có firmware ESP32.

!! Không dùng dữ liệu từ script này cho thí nghiệm E1–E6: đề bài yêu cầu số liệu từ
   hệ thống thật (ESP32). Mã run mặc định bắt đầu bằng "TEST-" để dễ lọc bỏ.

Gửi payload đúng quy ước mục 5.1 lên ee4266/<group>/<dev>/sensor/temp,
có topic status retained "online" và LWT "offline" (mục 5.2, F3).

Ví dụ:
  python3 fake_device.py --group g03 --qos 1 --count 20
  python3 fake_device.py --group g03 --keepalive 10 --count 0   # chạy mãi; kill -9 để thử LWT
"""
import argparse
import json
import random
import signal
import time

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--group', required=True)
    ap.add_argument('--host', default='192.168.100.2')
    ap.add_argument('--port', type=int, default=1883)
    ap.add_argument('--dev', default='pc-test')
    ap.add_argument('--run', default=None, help='mặc định TEST-<giờ>')
    ap.add_argument('--qos', type=int, choices=[0, 1, 2], default=0)
    ap.add_argument('--keepalive', type=int, default=30)
    ap.add_argument('--count', type=int, default=10, help='0 = chạy mãi')
    ap.add_argument('--period', type=float, default=1.0)
    args = ap.parse_args()

    run = args.run or time.strftime('TEST-%H%M%S')
    base = f'ee4266/{args.group}/{args.dev}'
    status_topic = f'{base}/status'
    data_topic = f'{base}/sensor/temp'

    c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=f'ee4266-{args.group}-{args.dev}',
                    clean_session=False, protocol=mqtt.MQTTv311)
    c.will_set(status_topic, 'offline', qos=1, retain=True)       # LWT
    c.reconnect_delay_set(1, 8)

    def on_connect(cl, ud, flags, rc, props):
        print(f'connected rc={rc} session_present={flags.session_present}', flush=True)
        cl.publish(status_topic, 'online', qos=1, retain=True)    # status retained

    c.on_connect = on_connect
    c.connect(args.host, args.port, keepalive=args.keepalive)
    c.loop_start()

    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGINT, stop)

    seq = 0
    t0 = time.monotonic()
    while not stopping and (args.count == 0 or seq < args.count):
        seq += 1
        payload = {'run': run, 'dev': args.dev, 'boot': 0, 'seq': seq,
                   'ts': int(time.time() * 1000), 'v': round(25 + random.uniform(-0.5, 0.5), 2)}
        info = c.publish(data_topic, json.dumps(payload, separators=(',', ':')), qos=args.qos)
        print(f'pub seq={seq} mid={info.mid} qos={args.qos}', flush=True)
        # Giữ chu kỳ cố định (không trôi theo thời gian xử lý)
        time.sleep(max(0.0, t0 + seq * args.period - time.monotonic()))

    # Ngắt kết nối "sạch": báo offline trước, vì DISCONNECT sạch thì broker KHÔNG gửi LWT.
    c.publish(status_topic, 'offline', qos=1, retain=True).wait_for_publish(3)
    c.disconnect()
    c.loop_stop()


if __name__ == '__main__':
    main()
