#!/usr/bin/env python3
"""
EE4266 – Gửi lệnh LED từ Server (luồng C, hợp đồng lệnh mục 5.3; dùng cho M2 và E6).

Server publish lệnh lên   ee4266/<gXX>/<dev>/cmd/led      (QoS 1, KHÔNG retained)
và nhận kết quả từ        ee4266/<gXX>/<dev>/cmd/led/ack  (QoS 1)

Lệnh (ĐẶT trạng thái, không toggle):
  {"cmd_id":"g01-000123","ver":123,"ts":1762156800123,"ttl_ms":10000,"led":1}
Kết quả (do bridge/ESP32 gửi về):
  {"cmd_id":"g01-000123","ver":123,"led":1,"status":"applied","t_applied":1762156800190}
  status ∈ applied | duplicate | stale | expired

Độ trễ lệnh = t_nhận_ack(Server) − t_gửi_lệnh(Server), tính theo ack ĐẦU TIÊN của mỗi cmd_id;
ack trùng (cùng cmd_id tới nhiều lần) đếm riêng.

ver phải tăng dần theo từng actuator kể cả giữa các lần chạy, nên ver cuối cùng đã dùng được lưu
trong file trạng thái (--state), lần chạy sau tiếp tục từ đó.

Ví dụ (PowerShell, trong server\\logger, dùng chung .venv của logger):
  .\\.venv\\Scripts\\python.exe ..\\tools\\cmd_sender.py --run E6-L0-r1 --count 100 --period 2
  .\\.venv\\Scripts\\python.exe ..\\tools\\cmd_sender.py --run M2-CMD-demo --count 10 --dup-every 3 --stale-every 4

File ghi ra trong --out-dir:
  cmd_<run>_<thời điểm>.jsonl    mỗi sự kiện: send / puback / ack (ghi ngay, flush)
  cmd_<run>_<thời điểm>_summary.json
"""
import argparse
import collections
import json
import os
import sys
import threading
import time

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion


def now_ms() -> float:
    return time.time_ns() / 1e6


def pct(sorted_vals, q):
    """Percentile kiểu nearest-rank, trả None nếu rỗng."""
    if not sorted_vals:
        return None
    k = max(0, min(len(sorted_vals) - 1, int(round(q / 100 * len(sorted_vals) + 0.5)) - 1))
    return sorted_vals[k]


class Sender:
    def __init__(self, a):
        self.a = a
        self.topic_cmd = f'ee4266/{a.group}/{a.dev}/cmd/led'
        self.topic_ack = f'ee4266/{a.group}/{a.dev}/cmd/led/ack'
        os.makedirs(a.out_dir, exist_ok=True)
        stamp = time.strftime('%Y%m%d_%H%M%S')
        self.base = os.path.join(a.out_dir, f'cmd_{a.run}_{stamp}')
        self.log = open(self.base + '.jsonl', 'w', encoding='utf-8')
        self.lock = threading.Lock()
        self.sent = collections.OrderedDict()      # cmd_id -> thông tin lần gửi đầu
        self.mid2cmd = {}
        self.acks = collections.defaultdict(list)  # cmd_id -> [(t_recv, payload dict)]
        self.unknown_acks = 0
        self.connected = threading.Event()
        self.subscribed = threading.Event()
        # quy đổi msg.timestamp (monotonic) sang giờ hệ thống, giống logger
        self.mono_off = time.time() - time.monotonic()

        self.c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=a.client_id,
                             clean_session=False, protocol=mqtt.MQTTv311)
        self.c.on_connect = self.on_connect
        self.c.on_subscribe = self.on_subscribe
        self.c.on_message = self.on_message
        self.c.on_publish = self.on_publish
        self.c.reconnect_delay_set(1, 8)

    def write(self, rec):
        with self.lock:
            self.log.write(json.dumps(rec, ensure_ascii=False) + '\n')
            self.log.flush()

    # ---- callback MQTT ----------------------------------------------------
    def on_connect(self, c, ud, flags, rc, props=None):
        self.write({'type': 'connect', 't_ms': now_ms(), 'rc': str(rc),
                    'session_present': bool(flags.session_present)})
        print(f'[connect] rc={rc} session_present={flags.session_present}')
        c.subscribe(self.topic_ack, qos=1)
        self.connected.set()

    def on_subscribe(self, c, ud, mid, rcs, props=None):
        granted = [int(getattr(r, 'value', r)) for r in rcs]
        self.write({'type': 'suback', 't_ms': now_ms(), 'granted_qos': granted})
        print(f'[suback] {self.topic_ack} granted={granted}')
        self.subscribed.set()

    def on_publish(self, c, ud, mid, rc, props=None):
        t = now_ms()
        with self.lock:
            cid = self.mid2cmd.get(mid)
        self.write({'type': 'puback', 't_ms': t, 'mid': mid, 'cmd_id': cid})

    def on_message(self, c, ud, msg):
        t = (msg.timestamp + self.mono_off) * 1000.0
        raw = msg.payload.decode('utf-8', 'replace')
        rec = {'type': 'ack', 't_recv_ms': t, 'topic': msg.topic, 'qos': msg.qos,
               'dup': int(msg.dup), 'retain': int(msg.retain), 'payload': raw}
        self.write(rec)
        try:
            p = json.loads(raw)
            cid = p['cmd_id']
        except (ValueError, KeyError, TypeError):
            self.unknown_acks += 1
            return
        with self.lock:
            self.acks[cid].append((t, p))
            first = len(self.acks[cid]) == 1
            s = self.sent.get(cid)
        if s is None:
            self.unknown_acks += 1
            print(f'  ack lạ (không do lần chạy này gửi): {raw}')
            return
        lat = t - s['t_send_ms']
        tag = '' if first else '  (ack TRÙNG)'
        print(f'  ack {cid} ver={p.get("ver")} led={p.get("led")} {p.get("status")} '
              f'{lat:.1f} ms{tag}')

    # ---- gửi --------------------------------------------------------------
    def publish(self, cid, ver, led, kind):
        t = now_ms()
        payload = {'cmd_id': cid, 'ver': ver, 'ts': int(t), 'ttl_ms': self.a.ttl_ms, 'led': led}
        info = self.c.publish(self.topic_cmd, json.dumps(payload, separators=(',', ':')),
                              qos=1, retain=False)
        with self.lock:
            self.mid2cmd[info.mid] = cid
            if cid not in self.sent:
                self.sent[cid] = {'cmd_id': cid, 'ver': ver, 'led': led, 'kind': kind,
                                  't_send_ms': t}
        self.write({'type': 'send', 't_send_ms': t, 'mid': info.mid, 'kind': kind,
                    'topic': self.topic_cmd, 'payload': payload})
        print(f'-> {cid} ver={ver} led={led} [{kind}]')

    def run(self):
        a = self.a
        state = load_state(a.state)
        key = f'{a.group}/{a.dev}'
        ver = state.get(key, 0) if a.start_ver is None else a.start_ver - 1

        self.c.connect_async(a.host, a.port, keepalive=30)
        self.c.loop_start()
        if not self.subscribed.wait(15):
            print('!! chưa kết nối/subscribe được broker sau 15 s')
            return 2

        meta = {'type': 'start', 't_ms': now_ms(), 'run': a.run, 'group': a.group, 'dev': a.dev,
                'count': a.count, 'period_s': a.period, 'ttl_ms': a.ttl_ms,
                'dup_every': a.dup_every, 'stale_every': a.stale_every,
                'client_id': a.client_id, 'first_ver': ver + 1}
        self.write(meta)

        t0 = time.monotonic()
        led = a.first_led
        for i in range(a.count):
            # nhịp cố định theo đồng hồ monotonic, không trôi
            time.sleep(max(0.0, t0 + i * a.period - time.monotonic()))
            ver += 1
            cid = f'{a.group}-{ver:06d}'
            self.publish(cid, ver, led, 'new')
            last_cid, last_ver, last_led = cid, ver, led
            led = 1 - led
            # thử hợp đồng: gửi lại đúng lệnh vừa gửi (cùng cmd_id) -> phải nhận "duplicate"
            if a.dup_every and (i + 1) % a.dup_every == 0:
                time.sleep(a.inject_gap)
                self.publish(last_cid, last_ver, last_led, 'dup')
            # thử hợp đồng: lệnh có ver CŨ hơn lệnh đã áp dụng -> phải nhận "stale"
            if a.stale_every and (i + 1) % a.stale_every == 0 and last_ver > 1:
                time.sleep(a.inject_gap)
                self.publish(f'{a.group}-{last_ver - 1:06d}-s', last_ver - 1, 1 - last_led, 'stale')
        state[key] = ver
        save_state(a.state, state)

        # chờ ack của các lệnh còn thiếu
        deadline = time.monotonic() + a.wait
        while time.monotonic() < deadline:
            with self.lock:
                missing = [c for c in self.sent if c not in self.acks]
            if not missing:
                break
            time.sleep(0.2)
        self.c.loop_stop()
        self.c.disconnect()
        return self.summary()

    def summary(self):
        a = self.a
        new = [s for s in self.sent.values() if s['kind'] == 'new']
        lat_applied, statuses, no_ack, dup_acks = [], collections.Counter(), [], 0
        per_kind = collections.defaultdict(collections.Counter)
        for s in self.sent.values():
            acks = self.acks.get(s['cmd_id'], [])
            if not acks:
                no_ack.append(s['cmd_id'])
                per_kind[s['kind']]['no_ack'] += 1
                continue
            dup_acks += len(acks) - 1
            t_first, p_first = acks[0]
            st = p_first.get('status')
            statuses[st] += 1
            per_kind[s['kind']][st] += 1
            if s['kind'] == 'new' and st == 'applied':
                lat_applied.append(t_first - s['t_send_ms'])
        lat_applied.sort()
        all_status = collections.Counter(p.get('status') for v in self.acks.values() for _, p in v)
        applied = [(p.get('ver', -1), p.get('led')) for v in self.acks.values()
                   for _, p in v if p.get('status') == 'applied']
        final = max(applied) if applied else None
        sent_last = new[-1] if new else None
        res = {
            'run': a.run, 'commands_new': len(new), 'commands_total': len(self.sent),
            'status_first_ack': dict(statuses), 'status_all_acks': dict(all_status), 'by_kind': {k: dict(v) for k, v in per_kind.items()},
            'no_ack': no_ack, 'dup_acks': dup_acks, 'unknown_acks': self.unknown_acks,
            'latency_ms_applied': {
                'n': len(lat_applied), 'p50': pct(lat_applied, 50), 'p95': pct(lat_applied, 95),
                'max': lat_applied[-1] if lat_applied else None},
            'final_state': {
                'highest_applied_ver': final[0] if final else None,
                'led_of_highest_applied': final[1] if final else None,
                'last_sent_ver': sent_last['ver'] if sent_last else None,
                'last_sent_led': sent_last['led'] if sent_last else None},
        }
        with open(self.base + '_summary.json', 'w', encoding='utf-8') as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        L = res['latency_ms_applied']
        fmt = lambda x: '-' if x is None else f'{x:.1f}'
        print('\n===== TÓM TẮT', a.run)
        print(f'lệnh mới: {len(new)}  | tổng gửi (kể cả thử dup/stale): {len(self.sent)}')
        print(f'kết quả ack đầu tiên: {dict(statuses)}  | không có ack: {len(no_ack)}')
        print(f'theo loại gửi: { {k: dict(v) for k, v in per_kind.items()} }')
        print(f'mọi ack (kể cả ack cho lệnh gửi lại): {dict(all_status)}')
        print(f'ack trùng cmd_id: {dup_acks}  | ack lạ: {self.unknown_acks}')
        print(f'độ trễ lệnh (applied): n={L["n"]} p50={fmt(L["p50"])} p95={fmt(L["p95"])} '
              f'max={fmt(L["max"])} ms')
        fs = res['final_state']
        ok = fs['highest_applied_ver'] == fs['last_sent_ver']
        print(f'trạng thái cuối: ver áp dụng lớn nhất {fs["highest_applied_ver"]} -> led='
              f'{fs["led_of_highest_applied"]}; lệnh mới cuối cùng ver {fs["last_sent_ver"]} '
              f'led={fs["last_sent_led"]}  -> {"KHỚP" if ok else "KHÔNG khớp (xem no_ack/expired)"}')
        print(f'file: {self.base}.jsonl, {self.base}_summary.json')
        return 0


def load_state(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(path, st):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(st, f, indent=2)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description='Gửi lệnh LED (luồng C) và đo độ trễ lệnh')
    ap.add_argument('--group', default='g01')
    ap.add_argument('--dev', default='esp32-1')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=1883)
    ap.add_argument('--client-id', default=None, help='mặc định ee4266-<group>-cmd')
    ap.add_argument('--run', required=True, help='mã lượt, ví dụ E6-L0-r1')
    ap.add_argument('--count', type=int, default=10, help='số lệnh mới (E6: 100)')
    ap.add_argument('--period', type=float, default=2.0, help='giây giữa 2 lệnh (E6: 2)')
    ap.add_argument('--ttl-ms', type=int, default=10000)
    ap.add_argument('--first-led', type=int, choices=[0, 1], default=1)
    ap.add_argument('--start-ver', type=int, default=None, help='ép ver bắt đầu (mặc định đọc --state)')
    ap.add_argument('--state', default=os.path.join(here, 'cmd_state.json'))
    ap.add_argument('--dup-every', type=int, default=0, help='cứ N lệnh thì gửi lại 1 lệnh cùng cmd_id')
    ap.add_argument('--stale-every', type=int, default=0, help='cứ N lệnh thì gửi 1 lệnh ver cũ')
    ap.add_argument('--inject-gap', type=float, default=0.3, help='giây chờ trước lệnh thử dup/stale')
    ap.add_argument('--wait', type=float, default=20.0, help='giây chờ ack sau lệnh cuối')
    ap.add_argument('--out-dir', default='logs_cmd')
    a = ap.parse_args()
    if a.client_id is None:
        a.client_id = f'ee4266-{a.group}-cmd'
    return Sender(a).run()


if __name__ == '__main__':
    sys.exit(main())
