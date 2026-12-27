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

M2 – điều khiển lượt chạy qua MQTT (script E1 trên Gateway gọi, không phải thao tác tay trên Server):
  publish ee4266/<group>/ctl/run  {"run":"E1-ACON-r1","action":"start"}
      -> mở bộ file riêng <out-dir>/<run>/raw.jsonl, wire.jsonl, events.jsonl
      -> đo độ lệch đồng hồ TRƯỚC lượt (w32tm /stripchart tới --clock-peer) -> clock_before.txt
      -> publish ee4266/<group>/ctl/run/ack {"run":…,"action":"start","state":"ready",…}
  publish ee4266/<group>/ctl/run  {"run":"E1-ACON-r1","action":"stop"}
      -> đo độ lệch SAU lượt -> clock_after.txt, ghi server_side.json, quay về file "idle"
      -> publish …/ctl/run/ack {"run":…,"action":"stop","state":"done",…}
  Bản tin điều khiển cũng được ghi vào log thô như mọi bản tin khác.

  --http-port 8000: bật web server CHỈ ĐỌC phục vụ thư mục --out-dir, để Gateway tải file bằng
  curl http://192.168.100.2:8000/<run>/raw.jsonl

Ghi chú về t_recv:
  paho ghi message.timestamp (đồng hồ monotonic) ngay khi đọc xong gói PUBLISH.
  Với QoS 2, paho chỉ gọi on_message khi nhận PUBREL (trễ hơn 1 vòng PUBREC/PUBREL),
  nên logger quy đổi message.timestamp sang giờ hệ thống để t_recv là lúc PUBLISH tới,
  không phải lúc callback chạy. Cả hai mốc đều được ghi (t_recv_ms, t_cb_ms).
"""
import argparse
import base64
import functools
import http.server
import json
import os
import re
import signal
import subprocess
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

    def open_new(self, run=None):
        """run=None: file 'idle' raw_<giờ>.jsonl trong out_dir; run='E1-…': <out_dir>/<run>/raw.jsonl …"""
        with self.lock:
            for f in self.files.values():
                f.close()
            stamp = time.strftime('%Y%m%d_%H%M%S')
            self.stamp = stamp
            self.run = run
            self.dir = os.path.join(self.out_dir, run) if run else self.out_dir
            os.makedirs(self.dir, exist_ok=True)
            self.files = {
                name: open(os.path.join(self.dir, f'{name}.jsonl' if run else f'{name}_{stamp}.jsonl'),
                           'a', encoding='utf-8', buffering=1)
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

# Dòng mẫu của w32tm /stripchart:  10:30:01, d:+00.0005123s o:-00.0012345s  [...]
#   d = RTT, o = độ lệch đồng hồ máy này so với peer
STRIP_RE = re.compile(r'd:([+-]?[\d.,]+)s\s+o:([+-]?[\d.,]+)s')
RUN_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')


def measure_clock(peer: str, samples: int, path: str, limit_ms: float = 15.0) -> dict:
    """Đo độ lệch đồng hồ bằng w32tm (giống do_lech_dong_ho.ps1), lưu nguyên văn output vào path."""
    out = [f'# EE4266 – do lech dong ho Server so voi {peer}, luc {time.strftime("%Y-%m-%dT%H:%M:%S%z")}']
    best = None
    try:
        for cmd in (['w32tm', '/query', '/status'],
                    ['w32tm', '/stripchart', f'/computer:{peer}', f'/samples:{samples}']):
            p = subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=samples * 3 + 20)
            out.append('> ' + ' '.join(cmd))
            out.append(p.stdout.rstrip())
            if p.stderr.strip():
                out.append(p.stderr.rstrip())
        for line in out:
            for m in STRIP_RE.finditer(line):
                d = float(m.group(1).replace(',', '.')) * 1000
                o = float(m.group(2).replace(',', '.')) * 1000
                if best is None or d < best[0]:
                    best = (d, o)
    except (OSError, subprocess.SubprocessError) as e:
        out.append(f'LOI chay w32tm: {e!r}')
    if best is None:
        res = {'ok': False, 'error': 'không đọc được mẫu nào (Gateway có trả lời NTP không?)'}
    else:
        err = abs(best[1]) + best[0] / 2
        res = {'ok': err <= limit_ms, 'rtt_min_ms': round(best[0], 3), 'offset_ms': round(best[1], 3),
               'err_bound_ms': round(err, 3), 'limit_ms': limit_ms}
        out.append(f'TOM TAT: RTT_min = {best[0]:.2f} ms, offset tai RTT_min = {best[1]:.2f} ms, '
                   f'sai so bao thu = |offset| + RTT_min/2 = {err:.2f} ms => {"DAT" if res["ok"] else "CHUA DAT"}')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(out) + '\n')
    return res


def start_http(directory: str, bind: str, port: int):
    """Web server chỉ đọc (GET/HEAD) phục vụ thư mục log cho Gateway tải về."""
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=os.path.abspath(directory))
    srv = http.server.ThreadingHTTPServer((bind, port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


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
    ap.add_argument('--clock-peer', default='192.168.100.1', help='máy chủ NTP để đo độ lệch (Gateway)')
    ap.add_argument('--clock-samples', type=int, default=10)
    ap.add_argument('--no-clock', action='store_true', help='không đo đồng hồ khi start/stop lượt')
    ap.add_argument('--http-port', type=int, default=0, help='>0: bật web server chỉ đọc, ví dụ 8000')
    ap.add_argument('--http-bind', default='0.0.0.0', help='ví dụ 192.168.100.2 (chỉ mở trên dây LAN)')
    args = ap.parse_args()

    topic = args.topic or f'ee4266/{args.group}/#'
    client_id = args.client_id or f'ee4266-{args.group}-logger'
    ctl_topic = f'ee4266/{args.group}/ctl/run'
    files = JsonlFiles(args.out_dir)
    stop = threading.Event()
    run_info = {}          # thông tin lượt đang chạy, ghi ra server_side.json khi stop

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

    last_suback = {}

    def ack(run, action, state, **kw):
        body = {'run': run, 'action': action, 'state': state, 't_ms': round(now_ms(), 3), **kw}
        client.publish(ctl_topic + '/ack', json.dumps(body, ensure_ascii=False), qos=1)
        event('ctl_ack', **body)

    def clock(run_dir, phase):
        if args.no_clock:
            return {'ok': None, 'skipped': True}
        return measure_clock(args.clock_peer, args.clock_samples, os.path.join(run_dir, f'clock_{phase}.txt'))

    def ctl_start(run):
        if files.run:
            event('warning', msg=f'start {run} khi lượt {files.run} chưa stop – đóng lượt cũ, KHÔNG đo đồng hồ sau')
        files.open_new(run)
        run_info.clear()
        run_info.update(run=run, t_start_ms=round(now_ms(), 3), logger_client_id=client_id, topic=topic,
                        suback=dict(last_suback), python=sys.version.split()[0], paho=paho_version)
        event('run_start', run=run, dir=os.path.abspath(files.dir))

        def work():
            run_info['clock_before'] = clock(files.dir, 'before')
            ack(run, 'start', 'ready', clock_before=run_info['clock_before'])
        threading.Thread(target=work, daemon=True).start()

    def ctl_stop(run):
        if files.run != run:
            event('warning', msg=f'stop {run} nhưng lượt đang mở là {files.run}')
            ack(run, 'stop', 'error', error=f'lượt đang mở là {files.run}')
            return
        if run_info.get('stopping'):
            return                          # stop gửi lặp (QoS 1 gửi lại) – đang xử lý rồi
        run_info['stopping'] = True
        run_dir = files.dir

        def work():
            run_info['clock_after'] = clock(run_dir, 'after')
            run_info['t_stop_ms'] = round(now_ms(), 3)
            run_info.pop('stopping', None)
            event('run_stop', run=run)
            files.open_new(None)            # mọi bản tin sau đó vào file idle
            run_info['raw_lines'] = sum(1 for _ in open(os.path.join(run_dir, 'raw.jsonl'), encoding='utf-8'))
            with open(os.path.join(run_dir, 'server_side.json'), 'w', encoding='utf-8') as f:
                json.dump(run_info, f, ensure_ascii=False, indent=2)
            ack(run, 'stop', 'done', clock_after=run_info['clock_after'], raw_lines=run_info['raw_lines'],
                files=sorted(os.listdir(run_dir)))
        threading.Thread(target=work, daemon=True).start()

    def handle_ctl(payload):
        """Trả về (hàm, run) cần gọi, hoặc None nếu bản tin không hợp lệ."""
        try:
            body = json.loads(payload)
            run, action = body['run'], body['action']
        except (ValueError, KeyError, TypeError):
            event('warning', msg='bản tin ctl/run sai định dạng', payload=payload[:200])
            return None
        if not isinstance(run, str) or not RUN_RE.fullmatch(run) or action not in ('start', 'stop'):
            event('warning', msg='ctl/run: run phải gồm chữ/số/._- và action là start|stop', payload=payload[:200])
            return None
        return (ctl_start if action == 'start' else ctl_stop), run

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
        last_suback.update(granted_qos=granted, ok=ok, t_ms=round(now_ms(), 3))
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
        ctl = handle_ctl(payload) if msg.topic == ctl_topic and not msg.retain else None
        if ctl and ctl[0] is ctl_start:
            ctl[0](ctl[1])                  # mở file của lượt trước, để bản tin start nằm trong log lượt
        files.write('raw', rec)
        if ctl and ctl[0] is ctl_stop:
            ctl[0](ctl[1])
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
          paho=paho_version, python=sys.version.split()[0], ctl_topic=ctl_topic)
    if args.http_port:
        start_http(args.out_dir, args.http_bind, args.http_port)
        event('http', msg=f'web server chỉ đọc: http://{args.http_bind}:{args.http_port}/ -> {os.path.abspath(args.out_dir)}')

    # connect_async + retry_first_connection: broker chưa chạy thì tự thử lại (1–8 s),
    # mất kết nối giữa chừng thì paho tự kết nối lại với cùng Client ID / session.
    client.connect_async(args.host, args.port, keepalive=args.keepalive)
    client.loop_forever(retry_first_connection=True)
    event('stop')
    files.close()


if __name__ == '__main__':
    main()



