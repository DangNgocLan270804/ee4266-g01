#!/usr/bin/env python3
"""
EE4266 M3 – Phân tích từ DỮ LIỆU THÔ (định nghĩa chỉ số mục 6.6, câu hỏi mục 6.9, hồ sơ U1–U3 mục 6.8).

  python analyze_m3.py                         # đọc ../experiments, ghi ./ket_qua (bảng + mọi đồ thị)
  python analyze_m3.py --list-plots            # tên các đồ thị
  python analyze_m3.py --plots cdf_E2-L10      # thầy chọn đồ thị nào thì vẽ lại đúng đồ thị đó
  python analyze_m3.py --only E1 E2            # chỉ một vài thí nghiệm

Chỉ cần Python >= 3.8 và matplotlib (pip install matplotlib). Chạy được trên Windows.
Ra: per_run.csv (mỗi lượt một dòng), summary.csv, ket_qua_M3.md, dedup/<run>.csv (tập đã loại trùng, F7), *.png
Mọi con số đều tính từ log/pcap; thiếu dữ liệu thì ghi "–", không ước lượng hộ.
Đọc được cả lượt của run_test.py lẫn run_m3.py (E6). Cần thư mục ../gateway (dùng chung hàm đọc pcapng).
E5: lấy mosquitto.log trong thư mục lượt; không có thì lấy experiments/_server/mosquitto.log.
"""
import argparse
import csv
import glob
import json
import os
import re
import struct
import sys
from collections import Counter, defaultdict, namedtuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'gateway'))
from exp_common import read_pcapng                       # noqa: E402

MODES = ['B-Q0', 'B-Q1', 'B-Q2', 'A-NON', 'A-CON']
COLOR = dict(zip(MODES, ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac']))     # màu cố định theo chế độ
INK, INK2, GRID = '#191919', '#666666', '#e4e4e4'
CONDS = ['E1', 'E2-L10', 'E2-L20', 'E3-L10', 'E4-D50', 'E5-A', 'E5-B']
CNAME = {'E1': 'E1 mạng tốt', 'E2-L10': 'E2 Wi-Fi mất 10%', 'E2-L20': 'E2 Wi-Fi mất 20%', 'E3-L10': 'E3 uplink mất 10%',
         'E4-D50': 'E4 Wi-Fi trễ 50 ms', 'E5-A': 'E5a card down 60 s', 'E5-B': 'E5b mất gói 100% 60 s'}


def pct(v, p):
    """Phân vị nearest-rank: phần tử thứ ceil(p·n) của dãy đã sắp."""
    v = sorted(v)
    return v[max(0, -(-len(v) * p // 100) - 1)] if v else None


def mean(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else None


def fmt(x, nd=1):
    return '–' if x is None else (f'{x:.{nd}f}' if isinstance(x, float) else str(x))


# ================================================================ Đọc pcap
Pkt = namedtuple('Pkt', 't src dst proto sport dport iplen seq flags data')      # t: ms


def decode(t, d):
    """Khung Ethernet -> [Pkt], chỉ TCP/UDP trên IPv4; loại khác -> []."""
    if len(d) < 34 or d[12:14] != b'\x08\x00':
        return []
    ip = d[14:]
    total, proto = struct.unpack('!H', ip[2:4])[0], ip[9]
    l4 = ip[(ip[0] & 15) * 4:total]
    src, dst = '.'.join(map(str, ip[12:16])), '.'.join(map(str, ip[16:20]))
    if proto == 17 and len(l4) >= 8:
        return [Pkt(t, src, dst, 'udp', *struct.unpack('!HH', l4[:4]), total, 0, 0, l4[8:])]
    if proto == 6 and len(l4) >= 20:
        return [Pkt(t, src, dst, 'tcp', *struct.unpack('!HH', l4[:4]), total,
                    struct.unpack('!I', l4[4:8])[0], l4[13], l4[(l4[12] >> 4) * 4:])]
    return []


def read_capture(d, J):
    """(gói trên Wi-Fi, gói trên uplink) từ capture.pcapng, hoặc từ wifi.pcap + up*.pcap của run_m3.py."""
    path = os.path.join(d, 'capture.pcapng')
    if os.path.exists(path):
        res = {J['cfg']['if_wifi']: [], J['cfg']['if_up']: []}
        for name, t, frame in read_pcapng(path):
            res[name] += decode(t, frame)
        return [sorted(v, key=lambda p: p.t) for v in res.values()]
    return (read_pcap(os.path.join(d, 'wifi.pcap')),
            sorted({p for f in glob.glob(os.path.join(d, 'up*.pcap')) for p in read_pcap(f)}, key=lambda p: p.t))


def server_file(d, name):
    old = os.path.join(d, 'server', 'logger_' + name)
    return old if os.path.exists(old) else os.path.join(d, name)


def adapt(J):
    """run.json của run_test.py -> tên trường mà phần phân tích dùng."""
    if 'window_ms' in J:
        J.update(t_start_ms=J['window_ms'][0], t_window_end_ms=J['window_ms'][1], samples=J['cfg']['n'], period_ms=1000,
                 source_counters=J['counters'], esp32_ip=J['esp_ip'], bridge_mqtt=J.get('bridge', {}), **J['e5_events'])
    return J


def read_pcap(path):
    """pcap cổ điển của tcpdump (micro/nano giây, Ethernet), chỉ giữ TCP/UDP trên IPv4."""
    out = []
    try:
        with open(path, 'rb') as f:
            b = f.read()
    except OSError:
        return out
    if len(b) < 24:
        return out
    magic = b[:4]
    en = '<' if magic in (b'\xd4\xc3\xb2\xa1', b'\x4d\x3c\xb2\xa1') else '>'
    div = 1e6 if magic in (b'\x4d\x3c\xb2\xa1', b'\xa1\xb2\x3c\x4d') else 1e3
    if struct.unpack(en + 'I', b[20:24])[0] & 0xFFFF != 1:
        raise ValueError(f'{path}: không phải pcap Ethernet')
    p = 24
    while p + 16 <= len(b):
        s, u, n, _ = struct.unpack(en + 'IIII', b[p:p + 16])
        d = b[p + 16:p + 16 + n]
        p += 16 + n
        out += decode(s * 1000 + u / div, d)
    return out


Pub = namedtuple('Pub', 'seq dup qos mid t times')     # t: byte cuối xuất hiện lần đầu; times: mọi lần segment chứa byte cuối


class Stream:
    """Một kết nối TCP tới cổng 1883: ghép lại chiều client→broker, tách gói MQTT, đếm TCP gửi lại."""

    def __init__(self):
        self.pkts, self.up = [], []
        self.retx, self.pubs, self.setup_end, self.garbled = [], [], None, False

    def finish(self, run):
        base = cur = None
        buf, segs, hold = bytearray(), [], {}
        for p in self.up:
            if p.flags & 2:
                base = cur = p.seq + 1
                continue
            if not p.data:
                continue
            if base is None:
                base = cur = p.seq
            rel = (p.seq - base + 2**31) % 2**32 - 2**31
            if rel < 0 and rel + len(p.data) <= 0:
                continue                                   # dữ liệu trước khi bắt đầu bắt gói
            if rel < len(buf) and len(p.data) > 1:
                self.retx.append(p.t)
            segs.append((p.t, rel, rel + len(p.data)))
            hold[rel] = p.data
            while True:                                    # nối các đoạn đã liền mạch
                k = next((k for k in hold if k <= len(buf) < k + len(hold[k])), None)
                if k is None:
                    break
                buf += hold.pop(k)[len(buf) - k:]
        i, key = 0, f'"run":"{run}"'
        while i + 2 <= len(buf):
            typ, size, mul, j = buf[i] >> 4, 0, 1, i + 1
            while j < len(buf):
                size += (buf[j] & 127) * mul
                mul *= 128
                j += 1
                if not buf[j - 1] & 128:
                    break
            if typ in (0, 15) or size > 100000:
                self.garbled = True
                break
            end = j + size
            if end > len(buf):
                break
            if typ == 3:
                qos, dup = (buf[i] >> 1) & 3, (buf[i] >> 3) & 1
                o = j + 2 + struct.unpack('!H', buf[j:j + 2])[0]
                mid = struct.unpack('!H', buf[o:o + 2])[0] if qos else None
                body = bytes(buf[o + (2 if qos else 0):end]).decode('utf-8', 'replace')
                m = re.search(r'"seq":\s*(\d+)', body)
                if m and key in body.replace(' ', ''):
                    ts = [t for t, a, b in segs if a < end <= b]
                    if ts:
                        self.pubs.append(Pub(int(m.group(1)), dup, qos, mid, ts[0], ts))
            i = end
        if any(p.flags & 2 for p in self.pkts):            # có bắt tay trong file: byte thiết lập = tới hết CONNACK
            self.setup_end = next((p.t for p in self.pkts if p.sport == 1883 and p.data[:1] == b'\x20'), self.pkts[-1].t)
        return self


def tcp_streams(pkts, run, ip=None):
    cur, all_ = {}, []
    for p in pkts:
        if p.proto != 'tcp' or 1883 not in (p.sport, p.dport):
            continue
        up = p.dport == 1883
        k = (p.src, p.sport) if up else (p.dst, p.dport)
        if ip and k[0] != ip:
            continue
        s = cur.get(k)
        if s is None or (up and p.flags & 2 and not p.flags & 16 and any(not x.flags & 2 for x in s.pkts)):
            s = cur[k] = Stream()
            all_.append(s)
        s.pkts.append(p)
        if up:
            s.up.append(p)
    return [s.finish(run) for s in all_]


def coap_posts(pkts, run, esp):
    """(phát: {seq: [(t, mid, type)]}, phản hồi 2.04: {mid: [t]}, gói của luồng A trên Wi-Fi)."""
    tx, ack, flow, key = defaultdict(list), defaultdict(list), [], f'"run":"{run}"'.encode()
    for p in pkts:
        if p.proto != 'udp' or len(p.data) < 4:
            continue
        if p.src == esp and p.dport == 5683:
            flow.append(p)
            m = re.search(rb'"seq":\s*(\d+)', p.data)
            if p.data[1] == 2 and m and key in p.data.replace(b' ', b''):
                tx[int(m.group(1))].append((p.t, p.data[2:4], (p.data[0] >> 4) & 3))
        elif p.dst == esp and p.sport == 5683:
            flow.append(p)
            ack[p.data[2:4]].append(p.t)
    return tx, ack, flow


# ================================================================ Một lượt
def load_raw(path):
    rows = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get('retain') or r.get('payload_b64'):
                continue
            try:
                r['j'] = json.loads(r['payload'])
            except (ValueError, TypeError):
                r['j'] = None
            rows.append(r)
    return rows


def load_report(path, run):
    """{seq: (t_gen, t_send_start, t_done)} từ báo cáo của run trong esp32_uart.log (bỏ báo cáo warm-up)."""
    res, inside = {}, False
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.partition('\t')[2].strip()
            if line.startswith('===RUN_'):
                inside = line.startswith(f'===RUN_BEGIN run={run} ')
            m = inside and re.fullmatch(r'(\d+),(\d+),(\d+),(\d+)', line)
            if m:
                res[int(m[1])] = tuple(int(x) for x in m.groups()[1:])
    return res


def analyze_run(d, J, broker_log):
    run, mode = J['run'], J['mode']
    R = {'run': run, 'cell': '-'.join(x for x in (J['exp'], J['cond']) if x), 'mode': mode, 'rep': J['rep'], 'valid': J['valid'], 'warn': []}
    raw = load_raw(server_file(d, 'raw.jsonl'))
    if J['exp'] == 'E6':
        return analyze_e6(R, J, raw, d)
    t0, t1 = J['t_start_ms'], J['t_window_end_ms']
    rows = [r for r in raw if isinstance(r['j'], dict) and r['j'].get('run') == run and 'seq' in r['j']]
    first = {}
    for r in rows:
        first.setdefault((run, r['j'].get('dev'), r['j'].get('boot'), r['j']['seq']), r)
    if len({k[1:3] for k in first}) > 1:
        R['warn'].append('nhiều boot/dev trong một lượt: ESP32 bị reset')
    inwin = {k: r for k, r in first.items() if r['t_recv_ms'] <= t1}
    cnt = J.get('source_counters', {})
    gen = cnt.get('generated')
    R.update(generated=gen, gen_ratio=gen / J['samples'] if gen else None, dropped_src=cnt.get('dropped_src'),
             send_fail=cnt.get('send_fail'), src_queue_max=cnt.get('queue_max'), received=len(inwin),
             late=len(first) - len(inwin), recv_ratio=len(inwin) / gen if gen else None)
    R['loss_pct'] = 100 * (1 - R['recv_ratio']) if gen else None
    R['dup_logger'], R['dup_flag'] = len(rows) - len(first), sum(r['dup'] for r in rows)
    seqs = [r['j']['seq'] for r in sorted(first.values(), key=lambda r: r['t_recv_ms'])]
    R['out_of_order'] = sum(b < a for a, b in zip(seqs, seqs[1:]))
    R['_dedup'] = sorted(first.values(), key=lambda r: r['j']['seq'])
    R['dup_app'] = len(R['_dedup']) - len({(r['j']['dev'], r['j']['boot'], r['j']['seq']) for r in R['_dedup']})
    lat = {r['j']['seq']: r['t_recv_ms'] - r['j']['ts'] for r in inwin.values()}
    R['_lat'] = lat
    R['lat_p50'], R['lat_p95'], R['lat_max'] = pct(lat.values(), 50), pct(lat.values(), 95), max(lat.values(), default=None)
    uniq = sum(r['len'] for r in inwin.values())
    R['payload_bytes'], R['goodput_Bps'] = uniq, uniq / (J['samples'] * J['period_ms'] / 1000)
    R['complete_s'] = (max(r['t_recv_ms'] for r in inwin.values()) - t0) / 1000 if inwin else None

    # ---- nguồn (mục 6.6: thời gian chờ tại nguồn)
    rep = load_report(os.path.join(d, 'esp32_uart.log'), run)
    R['_wait'] = {s: b - a for s, (a, b, _) in rep.items() if b}
    R['_serv'] = {s: c - b for s, (_, b, c) in rep.items() if b and c}
    R['wait_p50'], R['wait_p95'], R['wait_max'] = (pct(R['_wait'].values(), 50), pct(R['_wait'].values(), 95),
                                                   max(R['_wait'].values(), default=None))
    # ---- pcap
    wifi, up = read_capture(d, J)
    esp, w_in = J['esp32_ip'], defaultdict(list)
    us = [s for s in tcp_streams(up, run) if s.pubs]
    if mode[0] == 'A':
        tx, ack, flow = coap_posts(wifi, run, esp)
        for s, v in tx.items():
            w_in[s] = [x[0] for x in v]
        R['wire_dup_wifi'] = sum(len(v) - 1 for v in tx.values())
        R['_tx'] = {s: len(v) for s, v in tx.items()}
        R['_txgap'] = {s: [b[0] - a[0] for a, b in zip(v, v[1:])] for s, v in tx.items() if len(v) > 1}
        real = {('A-CON' if x[2] == 0 else 'A-NON') for v in tx.values() for x in v}
        wflow, wsetup = [(p.t, p.iplen) for p in flow], []
    else:
        ws = tcp_streams(wifi, run, esp)
        pubs = [p for s in ws for p in s.pubs]
        for p in pubs:
            w_in[p.seq] += p.times
        n = Counter(p.seq for p in pubs)
        R['wire_dup_wifi'], R['mqtt_dup1_wifi'] = sum(n.values()) - len(n), sum(p.dup for p in pubs)
        R['tcp_retx_wifi'] = sum(t0 <= t <= t1 for s in ws for t in s.retx)
        R['_slow'] = classify_slow(lat, rows, [t for s in ws for t in s.retx] + down_retx(up), pubs)
        real = {f'B-Q{p.qos}' for p in pubs}
        wflow = [(p.t, p.iplen) for s in ws for p in s.pkts if s.setup_end is None or p.t > s.setup_end]
        wsetup = [(p.t, p.iplen) for s in ws for p in s.pkts if s.setup_end is not None and p.t <= s.setup_end]
        if any(s.garbled for s in ws):
            R['warn'].append('không giải mã hết luồng MQTT trên Wi-Fi')
    if real and real != {mode}:
        R['warn'].append(f'chế độ thật trên dây là {sorted(real)}')
    if not wifi or not up:
        R['warn'].append('thiếu pcap')
    upubs = [p for s in us for p in s.pubs]
    n = Counter(p.seq for p in upubs)
    R['wire_dup_up'], R['tcp_retx_up'] = sum(n.values()) - len(n), sum(t0 <= t <= t1 for s in us for t in s.retx)
    # Thời gian qua Gateway: lần xuất hiện cuối trên Wi-Fi trước khi ra uplink -> lần đầu trên uplink
    gw = {}
    for p in upubs:
        a = [t for t in w_in.get(p.seq, []) if t <= p.t]
        if a and p.seq not in gw:
            gw[p.seq] = p.t - max(a)
    R['_gw'], R['gw_p50'], R['gw_p95'] = gw, pct(gw.values(), 50), pct(gw.values(), 95)
    # Overhead: byte tầng IP trong cửa sổ / byte payload duy nhất nhận được; byte thiết lập kết nối báo riêng
    inside = lambda v: sum(b for t, b in v if t0 <= t <= t1)                              # noqa: E731
    uflow = [(p.t, p.iplen) for s in us for p in s.pkts if s.setup_end is None or p.t > s.setup_end]
    usetup = [(p.t, p.iplen) for s in us for p in s.pkts if s.setup_end is not None and p.t <= s.setup_end]
    if uniq and wifi and up:
        R['ip_wifi'], R['ip_up'] = inside(wflow), inside(uflow)
        R['ovh_wifi'], R['ovh_up'] = R['ip_wifi'] / uniq, R['ip_up'] / uniq
        R['setup_wifi'], R['setup_up'] = inside(wsetup), inside(usetup)
    if J['exp'] == 'E5':
        R['_e5'] = e5_timeline(d, J, first, broker_log)
    return R


def down_retx(up):
    """Thời điểm broker gửi lại segment (PUBACK, PUBREC, PUBCOMP…) cho ESP32; nhìn trên uplink vì ở đó thấy gói trước khi netem Wi-Fi bỏ."""
    seen, out = {}, []
    for p in up:
        if p.proto == 'tcp' and p.sport == 1883 and p.data:
            k, end = (p.dst, p.dport), p.seq + len(p.data)
            if k in seen and (end - seen[k] + 2**31) % 2**32 - 2**31 <= 0:
                out.append(p.t)
            else:
                seen[k] = end
    return out


def classify_slow(lat, rows, retx, pubs):
    """Câu hỏi 1: mẫu chậm (> 200 ms) có TCP gửi lại (một trong hai chiều), có PUBLISH DUP=1 trước khi tới Server không?"""
    lim, skew = 200, 20                                    # t_recv của logger sớm hơn thực tế tới 16 ms (Python < 3.13 trên Windows): không nới thì sót đúng segment gửi lại đã giao mẫu
    ts = {r['j']['seq']: (r['j']['ts'], r['t_recv_ms']) for r in reversed(rows)}
    c = Counter()
    for s, v in lat.items():
        if v > lim:
            a, b = ts[s]
            tcp, dup = any(a <= t <= b + skew for t in retx), any(p.seq == s and p.dup and p.t <= b for p in pubs)
            c['total'] += 1
            c['tcp+dup' if tcp and dup else 'tcp' if tcp else 'dup' if dup else 'khac'] += 1
    return c


def e5_timeline(d, J, first, broker_log):
    """Mục 6.4: mọi mốc tính bằng giây kể từ lúc CẮT (phát hiện) hoặc lúc KHÔI PHỤC (nối lại, bản tin đầu, xả xong)."""
    cut, res = J['t_cut_ms'], J['t_restore_ms']
    E, A = {'cut_s': (res - cut) / 1000}, J['mode'][0] == 'A'
    cid = J.get('bridge_mqtt', {}).get('client_id', 'ee4266-g01-gw-bridge') if A else 'g01-esp32-1'
    det = lambda t: (t - cut) / 1000                                                    # noqa: E731
    rec = lambda t: (t - res) / 1000                                                    # noqa: E731
    if A:
        with open(os.path.join(d, 'bridge_f5.csv'), newline='', encoding='utf-8') as f:
            ev = [(int(r['ts_event_ms']), r['event']) for r in csv.DictReader(f)]
        E['client_detect'] = next((det(t) for t, e in ev if e == 'mqtt_disconnect' and t >= cut), None)
        E['client_reconnect'] = next((rec(t) for t, e in reversed(ev) if e == 'mqtt_reconnect' and t >= cut), None)
    else:
        with open(os.path.join(d, 'esp32_uart.log'), encoding='utf-8') as f:
            ev = [(int(a), b) for a, _, b in (line.partition('\t') for line in f) if a.isdigit()]
        E['client_detect'] = next((det(t) for t, l in ev if t >= cut and re.search(r'MQTT.*(mất kết nối|disconnect)', l, re.I)), None)
        E['client_reconnect'] = next((rec(t) for t, l in reversed(ev) if t >= cut
                                      and re.search(r'MQTT.*(đã kết nối|\bconnected)', l, re.I)), None)
    hit = [t for t, l in broker_log if cut <= t <= J['t_end_ms'] and cid in l
           and re.search(r'exceeded timeout|disconnected|socket error|already connected|closed its connection', l, re.I)]
    lwt = []
    if not A:                                              # LWT "offline" cũng là lúc broker coi client đã chết
        for r in load_raw(server_file(d, 'raw.jsonl')):
            if r['topic'].endswith('/status') and r['payload'] == 'offline' and r['t_recv_ms'] >= cut:
                lwt.append(r['t_recv_ms'])
    E['broker_detect'] = det(min(hit + lwt)) if hit + lwt else None
    arr = sorted((r['t_recv_ms'], r['j']['ts']) for r in first.values())
    after = [t for t, _ in arr if t >= res]
    E['first_after'] = rec(after[0]) if after else None
    back = [t for t, ts in arr if t >= res and ts < res]   # mẫu sinh trước lúc khôi phục nhưng tới sau
    E['backlog'], E['drained'] = len(back), rec(max(back)) if back else None
    E['points'] = [((ts - J['t_start_ms']) / 1000, (t - J['t_start_ms']) / 1000) for t, ts in arr]
    E['t_cut'], E['t_res'] = (cut - J['t_start_ms']) / 1000, (res - J['t_start_ms']) / 1000
    return E


def analyze_e6(R, J, raw, d):
    cmd, acks, rtt = {}, defaultdict(list), {}
    path = os.path.join(d, 'e6_commands.csv')
    if os.path.exists(path):                               # độ trễ do e6_server.py đo bằng đồng hồ đơn điệu, không dính độ mịn 15,6 ms của giờ Windows
        with open(path, encoding='utf-8', newline='') as f:
            rtt = {r['cmd_id']: float(r['rtt_ms']) for r in csv.DictReader(f) if r['rtt_ms']}
    put = [p.data[2:4] for p in read_capture(d, J)[0] if p.proto == 'udp' and p.dst == J['esp32_ip'] and p.dport == 5683
           and p.data[1:2] == b'\x03' and b'"cmd_id"' in p.data]             # Message ID của mọi PUT CON thấy trên Wi-Fi
    for r in raw:
        if isinstance(r['j'], dict) and 'cmd_id' in r['j']:
            if r['topic'].endswith('/cmd/led'):
                cmd.setdefault(r['j']['cmd_id'], r['j'])
            elif r['topic'].endswith('/cmd/led/ack'):
                acks[r['j']['cmd_id']].append((r['t_recv_ms'], r['j']))
    txt = J.get('esp32_status_final') or J.get('esp32_uart_status_final') or ''
    ver = re.search(r'last_ver"?\s*[=:]\s*(\d+)', txt)                # ver lớn nhất ESP32 đã áp dụng, kể cả khi kết quả không về tới Server
    lat, slow, st, best = {}, {}, Counter(), None
    for c, j in cmd.items():
        for _, a in acks.get(c, []):
            st[a.get('status')] += 1
        ok = next(((t, a) for t, a in acks.get(c, []) if a.get('status') == 'applied'), None)
        if ok:
            lat[c] = rtt.get(c, ok[0] - j['ts'])           # không có CSV thì lấy theo ts trong lệnh, cùng đồng hồ Server
        done = [t for t, a in acks.get(c, []) if a.get('status') in ('applied', 'duplicate')]                  # duplicate = đã thực thi từ trước
        if done:
            slow[c] = rtt.get(c, done[0] - j['ts'])
        if done or ver and j['ver'] == int(ver[1]):
            if best is None or j['ver'] > best['ver']:
                best = j
    m = re.search(r'\bled"?\s*[=:]\s*(\d)', txt)
    R.update(generated=len(cmd), received=len(lat), _lat=lat, lat_p50=pct(lat.values(), 50), lat_p95=pct(lat.values(), 95),
             lat_max=max(lat.values(), default=None),
             e6={'commands': len(cmd), 'applied': st['applied'], 'duplicate': st['duplicate'], 'stale': st['stale'],
                 'expired': st['expired'], 'only_dup': len(slow) - len(lat), 'p95_dup': pct(slow.values(), 95), 'no_ack': sum(c not in acks for c in cmd), 'put_retx': len(put) - len(set(put)),
                 'final_led': int(m[1]) if m else None, 'expect_led': best['led'] if best else None})
    e = R['e6']
    e['final_ok'] = None if None in (e['final_led'], e['expect_led']) else e['final_led'] == e['expect_led']
    return R


def load_broker_log(path):
    out = []
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                m = re.match(r'(\d{10}): (.*)', line)
                if m:
                    out.append((int(m[1]) * 1000, m[2]))
    except OSError:
        pass
    return out


# ================================================================ Đồ thị
def setup_mpl():
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams.update({'font.size': 10, 'font.family': 'DejaVu Sans', 'axes.edgecolor': GRID, 'axes.labelcolor': INK2,
                         'xtick.color': INK2, 'ytick.color': INK2, 'axes.titlecolor': INK, 'axes.titlesize': 12,
                         'axes.titlelocation': 'left', 'axes.spines.top': False, 'axes.spines.right': False, 'axes.grid': True,
                         'grid.color': GRID, 'grid.linewidth': .7, 'axes.axisbelow': True, 'legend.frameon': False,
                         'legend.labelcolor': INK2, 'figure.dpi': 150, 'savefig.bbox': 'tight'})
    return plt


def runs_of(RS, cell, mode=None):
    return [r for r in RS if r['cell'] == cell and (mode is None or r['mode'] == mode)]


def cdf(ax, vals, total, **kw):
    """CDF chia cho số mẫu ĐÃ SINH: đường dừng dưới 100% đúng bằng tỉ lệ mất."""
    v = sorted(max(x, .1) for x in vals)
    ax.step([v[0]] + v, [0] + [100 * (i + 1) / total for i in range(len(v))], where='post', lw=2, **kw)


def plot_cdf(plt, RS, cell):
    fig, ax = plt.subplots(figsize=(7.5, 4.3))
    for m in MODES:
        rs = [r for r in runs_of(RS, cell, m) if r['_lat'] and r['generated']]
        if rs:
            g = sum(r['generated'] for r in rs)
            v = [x for r in rs for x in r['_lat'].values()]
            cdf(ax, v, g, color=COLOR[m], label=f'{m}: mất {100 * (1 - len(v) / g):.1f}%, p95 {pct(v, 95):.0f} ms (n={len(rs)} lượt)')
    ax.set(xscale='log', ylim=(0, 101), xlabel='Độ trễ đầu-cuối t_recv − ts (ms, thang log)', ylabel='% số mẫu đã sinh',
           title=f'CDF độ trễ – {CNAME[cell]}')
    ax.legend(loc='upper left', bbox_to_anchor=(1, 1))
    return fig


def grouped(plt, RS, panels, title, fname_unit, cells=CONDS):
    """Cột nhóm theo điều kiện mạng, vạch mảnh = min–max giữa các lần lặp."""
    cells = [c for c in cells if runs_of(RS, c)]
    fig, axs = plt.subplots(len(panels), 1, figsize=(max(7, 1.55 * len(cells) + 2), 2.9 * len(panels)), sharex=True, squeeze=False)
    for ax, (key, sub, log) in zip(axs[:, 0], panels):
        for i, c in enumerate(cells):
            for k, m in enumerate(MODES):
                v = [r[key] for r in runs_of(RS, c, m) if r.get(key) is not None]
                if v:
                    x = i + (k - 2) * .16
                    ax.bar(x, mean(v), .14, color=COLOR[m])
                    if len(v) > 1:
                        ax.plot([x, x], [min(v), max(v)], color=INK, lw=1)
                    ax.annotate(f'{mean(v):.0f}' if mean(v) >= 100 else f'{mean(v):.3g}', (x, max(v)), xytext=(0, 2), textcoords='offset points', ha='center',
                                fontsize=6.5, color=INK2)
        if log:
            ax.set_yscale('log')
        ax.grid(axis='x', visible=False)
        ax.set_ylabel(fname_unit)
        ax.set_title(sub, fontsize=10)
    axs[-1, 0].set_xticks(range(len(cells)), [CNAME[c].replace(' ', '\n', 1) for c in cells])
    fig.tight_layout()
    h = [plt.Rectangle((0, 0), 1, 1, color=COLOR[m]) for m in MODES]
    fig.legend(h, MODES, loc='upper right', ncols=5, bbox_to_anchor=(.99, 1 + .14 / len(panels)), columnspacing=1, handlelength=1.2)
    fig.suptitle(title, x=.02, y=1 + .2 / len(panels), ha='left', va='top', fontsize=12, color=INK)
    return fig


def plot_steps(plt, RS):
    cells = [c for c in CONDS if any(n > 1 for r in runs_of(RS, c, 'A-CON') for n in r['_tx'].values())]
    if not cells:
        return None
    fig, axs = plt.subplots(len(cells), 1, figsize=(7.5, 1.9 * len(cells) + .6), sharex=True, squeeze=False)
    for ax, c in zip(axs[:, 0], cells):
        rs = runs_of(RS, c, 'A-CON')
        for a, b, n in ((2, 3, 'T'), (6, 9, '3T'), (14, 21, '7T'), (30, 45, '15T')):
            ax.axvspan(a, b, color='#efefef', lw=0)
            ax.text((a + b) / 2, 1.02, n, transform=ax.get_xaxis_transform(), ha='center', fontsize=8, color=INK2)
        v = [x / 1000 for r in rs for x in r['_serv'].values()]
        ax.hist(v, bins=[i * .25 for i in range(int(max(max(v), 10) / .25) + 2)], color=COLOR['A-CON'])
        ax.set_yscale('log')
        ax.set_ylabel('số mẫu (log)')
        ax.set_title(f'{CNAME[c]}', fontsize=10, pad=14)
    axs[-1, 0].set_xlabel('t_done − t_send_start (s); vùng xám: T, 3T, 7T, 15T với T ∈ [2; 3] s')
    fig.suptitle('Bậc trễ do CoAP CON truyền lại', x=.02, ha='left', fontsize=12, color=INK)
    fig.tight_layout()
    return fig


def plot_wait(plt, RS):
    cells = [c for c in ('E1', 'E2-L10', 'E2-L20', 'E3-L10') if runs_of(RS, c)]
    if not cells:                                          # ví dụ --only E4
        return None
    fig, axs = plt.subplots((len(cells) + 1) // 2, 2, figsize=(9.5, 3 * ((len(cells) + 1) // 2)), sharey=True, squeeze=False)
    for ax in axs.flat[len(cells):]:
        ax.set_visible(False)
    for ax, c in zip(axs.flat, cells):
        for m in MODES:
            v = [x for r in runs_of(RS, c, m) for x in r['_wait'].values()]
            if v:
                cdf(ax, v, len(v), color=COLOR[m], label=m)
        ax.set(xscale='log', xlabel='t_send_start − t_gen (ms)', ylim=(0, 101))
        ax.set_title(CNAME[c], fontsize=10)
    for ax in axs[:, 0]:
        ax.set_ylabel('% số mẫu')
    axs[0, 0].legend(loc='upper left')
    fig.suptitle('Thời gian chờ trong hàng đợi nguồn (ESP32)', x=.02, ha='left', fontsize=12, color=INK)
    fig.tight_layout()
    return fig


def plot_e5(plt, RS):
    cells = [c for c in ('E5-A', 'E5-B') if runs_of(RS, c)]
    if not cells:
        return None
    fig, axs = plt.subplots(1, len(cells), figsize=(5 * len(cells) + .5, 4), sharey=True, squeeze=False)
    for ax, c in zip(axs[0], cells):
        for m in ('A-CON', 'B-Q1'):
            rs = [r for r in runs_of(RS, c, m) if r.get('_e5')]
            for k, r in enumerate(rs[:1]):                 # một lượt đại diện (lần lặp nhỏ nhất), các lượt khác ở bảng
                e = r['_e5']
                ax.axvspan(e['t_cut'], e['t_res'], color='#efefef', lw=0)
                ax.plot(*zip(*e['points']), 'o', ms=6 if m == 'A-CON' else 2.5, color=COLOR[m], label=f'{m} ({r["run"]})')
        ax.set(xlabel='thời điểm sinh mẫu (s)', title=CNAME[c])
        ax.legend(loc='upper left', bbox_to_anchor=(0, -.17))
    axs[0, 0].set_ylabel('thời điểm tới Server (s)')
    fig.suptitle('Mất uplink: mẫu sinh trong vùng xám được giữ và xả sau khi khôi phục', x=.02, ha='left', fontsize=12, color=INK)
    fig.tight_layout()
    return fig


def plot_e6(plt, RS):
    fig, ax = plt.subplots(figsize=(7.5, 4))
    for c, col, name in (('E6-L00', '#84b9f3', 'không mất gói'), ('E6-L10', '#1757ac', 'Wi-Fi mất 10% hai chiều')):
        v = [x for r in runs_of(RS, c) for x in r['_lat'].values()]
        n = sum(r['generated'] for r in runs_of(RS, c))
        if v:
            cdf(ax, v, n, color=col, label=f'{name}: applied {len(v)}/{n}, p50 {pct(v, 50):.0f}, p95 {pct(v, 95):.0f} ms')
    ax.axvline(1000, color=INK2, lw=1, ls='--')
    ax.text(1000, 3, ' ngưỡng U3: p95 ≤ 1 s', color=INK2, fontsize=8)
    ax.set(xscale='log', ylim=(0, 101), xlabel='Độ trễ lệnh t_ack − t_gửi tại Server (ms, thang log)', ylabel='% số lệnh',
           title='E6 – CDF độ trễ lệnh LED')
    ax.legend(loc='upper left', bbox_to_anchor=(0, -.17))
    return fig


def all_plots(plt, RS):
    data = [r for r in RS if 'e6' not in r]
    P = {f'cdf_{c}': (lambda c=c: plot_cdf(plt, RS, c)) for c in CONDS if runs_of(RS, c)}
    if data:
        P['mat_mau'] = lambda: grouped(plt, data, [('loss_pct', 'Tỉ lệ mất trong cửa sổ nhận', False)], 'Tỉ lệ mất mẫu', '%')
        P['do_tre'] = lambda: grouped(plt, data, [('lat_p50', 'p50', True), ('lat_p95', 'p95', True)], 'Độ trễ đầu-cuối (chỉ mẫu nhận được, xem kèm tỉ lệ mất)', 'ms (log)')
        P['overhead'] = lambda: grouped(plt, data, [('ovh_wifi', 'Đoạn Wi-Fi', False), ('ovh_up', 'Đoạn uplink', False)],
                                        'Overhead: byte tầng IP / byte payload nhận được', 'lần')
        P['qua_gateway'] = lambda: grouped(plt, data, [('gw_p50', 'p50', True)], 'Thời gian qua Gateway', 'ms (log)', ['E1', 'E3-L10'])
        P['cho_tai_nguon'] = lambda: plot_wait(plt, RS)
        P['bac_CON'] = lambda: plot_steps(plt, RS)
        P['E5_timeline'] = lambda: plot_e5(plt, RS)
    if len(data) < len(RS):
        P['E6_cdf'] = lambda: plot_e6(plt, RS)
    return P


# ================================================================ Bảng kết quả
def table(head, rows):
    return '\n'.join(['| ' + ' | '.join(head) + ' |', '|' + '---|' * len(head)] + ['| ' + ' | '.join(map(str, r)) + ' |' for r in rows]) + '\n'


def cell_mean(RS, cell, mode, key):
    return mean([r.get(key) for r in runs_of(RS, cell, mode)])


def spread(rs, key, nd=1):
    v = [r[key] for r in rs if r.get(key) is not None]
    return '–' if not v else fmt(float(mean(v)), nd) + (f' [{fmt(float(min(v)), nd)}–{fmt(float(max(v)), nd)}]' if len(v) > 1 else '')


def write_md(path, RS, bad, missing):
    data = [r for r in RS if 'e6' not in r]
    o = ['# Kết quả M3 – tính tự động từ dữ liệu thô\n',
         f'{len(RS)} lượt hợp lệ được dùng; {len(bad)} lượt không hợp lệ bị loại{": " + ", ".join(bad) if bad else ""}.\n',
         'Giá trị là trung bình các lần lặp [nhỏ nhất–lớn nhất]. Phân vị: nearest-rank. "–": không có dữ liệu.\n']
    if missing:
        o.append(f'**Ma trận 6.2 còn thiếu {len(missing)} lượt:** {", ".join(f"{k} ×{n}" for k, n in Counter(missing).items())}\n')
    w = [(r['run'], x) for r in RS for x in r['warn']]
    if w:
        o += ['**Cảnh báo:**\n'] + [f'- {a}: {b}' for a, b in w] + ['']
    o.append('## 1. Bảng tổng hợp E1–E5\n')
    rows = []
    for c in CONDS:
        for m in MODES:
            rs = runs_of(data, c, m)
            if rs:
                rows.append([CNAME[c], m, len(rs), spread(rs, 'gen_ratio', 3), spread(rs, 'loss_pct'), sum(r['late'] for r in rs),
                             spread(rs, 'lat_p50'), spread(rs, 'lat_p95'), spread(rs, 'lat_max', 0), spread(rs, 'goodput_Bps'), spread(rs, 'complete_s')])
    o.append(table(['Điều kiện', 'Chế độ', 'Lượt', 'Sinh mẫu', 'Mất %', 'Đến muộn (tổng)', 'p50 ms', 'p95 ms', 'max ms', 'Goodput B/s', 'Hoàn tất s'], rows))
    o.append('## 2. Bản trùng (tổng các lượt)\n')
    rows = []
    for c in CONDS:
        for m in MODES:
            rs = runs_of(data, c, m)
            if rs:
                t = lambda k: sum(r.get(k) or 0 for r in rs)                              # noqa: E731
                rows.append([CNAME[c], m, t('wire_dup_wifi'), t('wire_dup_up'), t('dup_logger'), t('dup_app'), t('out_of_order')])
    o.append(table(['Điều kiện', 'Chế độ', '(i) trùng trên dây Wi-Fi', '(i) trùng trên dây uplink', '(ii) trùng tới logger', '(iii) sau loại trùng', 'Sai thứ tự'], rows))
    o.append('## 3. Câu 6.9.1 – Độ trễ của B khi mất gói: TCP hay MQTT?\n')
    rows = []
    for c in CONDS:
        for m in MODES[:3]:
            rs = [r for r in runs_of(data, c, m) if '_slow' in r]
            if rs:
                s = sum((r['_slow'] for r in rs), Counter())
                rows.append([CNAME[c], m, sum(r['tcp_retx_wifi'] for r in rs), sum(r['mqtt_dup1_wifi'] for r in rs),
                             s['total'], s['tcp'], s['dup'], s['tcp+dup'], s['khac']])
    o.append(table(['Điều kiện', 'Chế độ', 'Segment TCP gửi lại', 'PUBLISH DUP=1', 'Mẫu chậm', 'chỉ có TCP gửi lại', 'chỉ có DUP=1', 'cả hai', 'khác'], rows))
    o.append('Mẫu chậm: độ trễ > 200 ms. "Có TCP gửi lại" nghĩa là có segment gửi lại, từ ESP32 hoặc từ broker, trong khoảng từ lúc '
             'sinh mẫu tới lúc Server nhận. Cột "Segment TCP gửi lại" chỉ đếm chiều ESP32 gửi lên. message_retransmit_timeout của esp-mqtt xem trong run.json (`firmware`).\n')
    o.append('## 4. Câu 6.9.2 – Bậc trễ của A-CON (T, 3T, 7T) và hàng đợi nguồn\n')
    rows = []
    for c in CONDS:
        rs = runs_of(data, c, 'A-CON')
        g = defaultdict(list)
        for r in rs:
            for s, v in r['_serv'].items():
                if s in r['_tx']:
                    g[r['_tx'][s]].append(v / 1000)
        for n in sorted(g):
            k = 2**(n - 1) - 1
            rows.append([CNAME[c], n, len(g[n]), f'{min(g[n]):.2f} / {pct(g[n], 50):.2f} / {max(g[n]):.2f}', f'{2 * k}–{3 * k}' if k else '≈ RTT'])
    o.append(table(['Điều kiện', 'Số lần phát', 'Số mẫu', 't_done − t_send_start: min / p50 / max (s)', 'Lý thuyết (s)'], rows))
    rows = []
    for c in CONDS:
        rs = runs_of(data, c, 'A-CON')
        w, s = [x for r in rs for x in r['_wait'].values()], [x for r in rs for x in r['_serv'].values()]
        if w and s:
            rows.append([CNAME[c], fmt(float(pct(w, 50))), fmt(float(pct(w, 95))), fmt(float(max(w))), f'{100 * sum(w) / max(1, sum(w) + sum(s)):.1f}%',
                         max(r['src_queue_max'] or 0 for r in rs), sum(r['dropped_src'] or 0 for r in rs), sum(r['send_fail'] or 0 for r in rs)])
    o.append(table(['Điều kiện', 'Chờ nguồn p50 ms', 'p95 ms', 'max ms', 'Phần do chờ hàng đợi', 'Hàng đợi max', 'dropped_src', 'send_fail'], rows))
    o.append('"Phần do chờ hàng đợi" = Σ(t_send_start − t_gen) / Σ(t_done − t_gen), tính trên mẫu có đủ mốc.\n')
    o.append('## 5. Câu 6.9.3 – Overhead từng đoạn và thời gian qua Gateway\n')
    rows = [[CNAME[c], m, spread(rs, 'ovh_wifi', 2), spread(rs, 'ovh_up', 2), spread(rs, 'setup_wifi', 0), spread(rs, 'setup_up', 0),
             spread(rs, 'gw_p50', 2), spread(rs, 'gw_p95', 2)] for c in CONDS for m in MODES for rs in [runs_of(data, c, m)] if rs]
    o.append(table(['Điều kiện', 'Chế độ', 'Overhead Wi-Fi', 'Overhead uplink', 'Byte thiết lập Wi-Fi', 'Byte thiết lập uplink', 'Qua Gateway p50 ms', 'p95 ms'], rows))
    o.append('Lưu ý về điểm bắt gói: tcpdump thấy gói CHIỀU VÀO trước netem (kể cả gói sau đó bị ifb bỏ) và gói CHIỀU RA sau netem '
             '(không thấy gói bị bỏ). Vì vậy ở E2–E4 thời gian qua Gateway gồm cả trễ netem của chiều vào, chỉ E1 là thời gian xử lý thuần.\n')
    o.append('## 6. Câu 6.9.4 – E5: phát hiện và phục hồi\n')
    rows = [[r['run'], r['mode'], fmt(e['cut_s']), fmt(e['client_detect']), fmt(e['broker_detect']), fmt(e['client_reconnect']), fmt(e['first_after']),
             e['backlog'], fmt(e['drained']), fmt(float(r['loss_pct'])), r['dup_logger'], r['out_of_order']]
            for c in ('E5-A', 'E5-B') for r in runs_of(data, c) for e in [r['_e5']]]
    o.append(table(['Lượt', 'Chế độ', 'Cắt (s)', 'Client phát hiện', 'Broker phát hiện', 'Client nối lại', 'Bản tin đầu', 'Tồn đọng', 'Xả xong', 'Mất %', 'Trùng', 'Sai thứ tự'], rows))
    o.append('Client = bridge (A-CON) hoặc ESP32 (B-Q1). "Phát hiện" tính bằng giây từ lúc cắt; "nối lại", "bản tin đầu", "xả xong" tính từ lúc '
             'khôi phục. "–" ở cột phát hiện: không có sự kiện ngắt kết nối nào được ghi (chưa phát hiện, hoặc thiếu mosquitto.log).\n')
    o.append('## 7. E6 – Luồng lệnh\n')
    rows = [[r['run'], e['commands'], e['applied'], e['duplicate'], e['stale'], e['expired'], e['no_ack'], fmt(r['lat_p50']), fmt(r['lat_p95']), fmt(r['lat_max']),
             e['only_dup'], fmt(e['p95_dup']), e['put_retx'],
             {True: 'khớp', False: 'KHÔNG khớp', None: '–'}[e['final_ok']]] for r in RS if 'e6' in r for e in [r['e6']]]
    o.append(table(['Lượt', 'Lệnh', 'applied', 'duplicate', 'stale', 'expired', 'không ack', 'p50 ms', 'p95 ms', 'max ms', 'chỉ có ack duplicate', 'p95 ms gồm cả duplicate', 'PUT gửi lại', 'LED cuối'], rows))
    o.append('p50, p95, max tính theo ack applied đầu tiên (mục 5.3). "Chỉ có ack duplicate": lệnh đã thực thi nhưng phản hồi applied mất trên Wi-Fi, nên không có '
             'trong ba cột đó; cột kế bên tính thêm các lệnh này. "PUT gửi lại": bản lặp thấy được trong pcap; bản bị netem bỏ ở chiều ra không có trong pcap nên số thật cao hơn.\n')
    o.append('## 8. Đối chiếu yêu cầu hồ sơ U1–U3 (mục 6.8)\n')
    o.append(profiles(RS))
    o.append('Bảng này chỉ đối chiếu số đo với ngưỡng của đề. Việc chọn cấu hình và giải thích cơ chế (câu 5, 6) là phần của nhóm. Khi kết luận phải nêu giới hạn '
             'mục 6.1: đây là so sánh hai HỆ THỐNG A/B (kiến trúc, hàng đợi, NAT khác nhau), không phải so sánh riêng hai giao thức.\n')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(o))


def profiles(RS):
    def mark(ok):
        return {True: 'ĐẠT', False: 'KHÔNG', None: 'thiếu dữ liệu'}[ok]

    def every(v, f):
        return None if any(x is None for x in v) else all(f(x) for x in v)
    rows = []
    for m in MODES:
        loss = {c: cell_mean(RS, c, m, 'loss_pct') for c in CONDS}
        u1 = every([loss[c] for c in ('E1', 'E2-L10', 'E2-L20')], lambda x: x <= 5)
        ov = [cell_mean(RS, 'E1', m, k) for k in ('ovh_wifi', 'ovh_up')]
        rows.append(['U1 (mất ≤ 5% ở E1, E2)', m, ' / '.join(fmt(loss[c]) for c in ('E1', 'E2-L10', 'E2-L20')) + ' %',
                     'overhead E1 Wi-Fi / uplink: ' + ' / '.join(fmt(x, 2) for x in ov), mark(u1)])
    for m in MODES:
        cs = ['E2-L10', 'E3-L10'] + (['E5-A', 'E5-B'] if m in ('A-CON', 'B-Q1') else [])
        l, p = [cell_mean(RS, c, m, 'loss_pct') for c in cs], [cell_mean(RS, c, m, 'lat_p95') for c in cs[:2]]
        a, b = every(l, lambda x: x == 0), every(p, lambda x: x <= 3000)
        rows.append([f'U2 (không mất ở {", ".join(cs)}; p95 ≤ 3 s khi mất gói 10%)', m, ' / '.join(map(fmt, l)) + ' %',
                     'p95: ' + ' / '.join(fmt(x, 0) for x in p) + ' ms', mark(False if False in (a, b) else None if None in (a, b) else True)])
    r = next((r for r in RS if r['cell'] == 'E6-L10'), None)
    rows.append(['U3 (p95 lệnh ≤ 1 s khi mất gói 10%; lệnh lặp không gây sai)', 'C-PUT', f'LED cuối khớp: {r["e6"]["final_ok"]}' if r else '–',
                 f'p95: {fmt(r["lat_p95"], 0)} ms, gồm cả duplicate: {fmt(r["e6"]["p95_dup"], 0)} ms' if r else '–',
                 mark(None if not r or r['lat_p95'] is None else max(r['lat_p95'], r['e6']['p95_dup']) <= 1000 and r['e6']['final_ok'] is not False)])
    return table(['Hồ sơ', 'Chế độ', 'Số đo 1', 'Số đo 2', 'Kết quả'], rows)


# ================================================================ main
def expected():
    out = [f'{c}/{m}/r{r}' for c, n in (('E1', 3), ('E2-L10', 3), ('E2-L20', 3), ('E3-L10', 1), ('E4-D50', 1)) for r in range(1, n + 1) for m in MODES]
    out += [f'{c}/{m}/r{r}' for c in ('E5-A', 'E5-B') for r in (1, 2, 3) for m in ('A-CON', 'B-Q1')]
    return out + ['E6-L00/C-PUT/r1', 'E6-L10/C-PUT/r1']


def main():
    try:
        sys.stdout.reconfigure(encoding='utf-8')           # PowerShell mặc định không phải UTF-8
    except AttributeError:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description='EE4266 M3 – phân tích từ dữ liệu thô')
    ap.add_argument('dir', nargs='?', default=os.path.join(here, '..', 'experiments'))
    ap.add_argument('--out', default=os.path.join(here, 'ket_qua'))
    ap.add_argument('--only', nargs='+', metavar='E', help='ví dụ: --only E1 E2')
    ap.add_argument('--plots', nargs='+', help='chỉ vẽ các đồ thị này')
    ap.add_argument('--list-plots', action='store_true')
    ap.add_argument('--broker-log', default=None, help='mặc định <dir>/_server/mosquitto.log')
    ap.add_argument('--include-invalid', action='store_true', help='gộp cả lượt không hợp lệ (chỉ để soi lỗi)')
    a = ap.parse_args()
    blog = load_broker_log(a.broker_log or os.path.join(a.dir, '_server', 'mosquitto.log'))
    RS, bad = [], []
    for p in sorted(glob.glob(os.path.join(a.dir, '*', 'run.json'))):
        with open(p, encoding='utf-8') as f:
            J = json.load(f)
        if 'exp' not in J or (a.only and J['exp'] not in a.only):
            continue
        if not J['valid'] and not a.include_invalid:
            bad.append(J['run'])
            continue
        try:
            RS.append(analyze_run(os.path.dirname(p), adapt(J), load_broker_log(os.path.join(os.path.dirname(p), 'mosquitto.log')) or blog))
        except (OSError, KeyError, ValueError) as e:
            print(f'BỎ QUA {J["run"]}: {type(e).__name__} {e}')
            bad.append(J['run'])
    if not RS:
        sys.exit(f'Không có lượt hợp lệ nào trong {os.path.abspath(a.dir)} (lượt hỏng: {bad or "không"})')
    seen = {}
    for r in list(RS):                                     # một ô của ma trận chỉ lấy một lượt hợp lệ
        k = (r['cell'], r['mode'], r['rep'])
        if k in seen and not a.include_invalid:
            print(f'{r["run"]} trùng ô với {seen[k]}: chỉ dùng {seen[k]}')
            RS.remove(r)
        seen.setdefault(k, r['run'])
    plt = setup_mpl()
    P = all_plots(plt, RS)
    if a.list_plots:
        print('\n'.join(P))
        return
    unknown = set(a.plots or []) - set(P)
    if unknown:
        sys.exit(f'Không có đồ thị {sorted(unknown)}. Chọn trong: {", ".join(P)}')
    os.makedirs(os.path.join(a.out, 'dedup'), exist_ok=True)
    keys = list(dict.fromkeys(k for r in RS for k in r if not k.startswith('_') and k not in ('warn', 'e6')))
    with open(os.path.join(a.out, 'per_run.csv'), 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, keys, extrasaction='ignore')
        w.writeheader()
        w.writerows({k: round(v, 4) if isinstance(v, float) else v for k, v in r.items()} for r in RS)
    num = [k for k in keys if k not in ('run', 'cell', 'mode', 'rep', 'valid')]
    with open(os.path.join(a.out, 'summary.csv'), 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['cell', 'mode', 'runs'] + num)
        for c, m in sorted({(r['cell'], r['mode']) for r in RS}):
            rs = runs_of(RS, c, m)
            w.writerow([c, m, len(rs)] + [fmt(None if v is None else float(v), 4) for v in (mean([r.get(k) for r in rs]) for k in num)])
    for r in RS:
        if '_dedup' in r:
            with open(os.path.join(a.out, 'dedup', r['run'] + '.csv'), 'w', newline='', encoding='utf-8') as f:
                w = csv.writer(f)
                w.writerow(['run', 'dev', 'boot', 'seq', 'ts', 't_recv_ms', 'latency_ms', 'v'])
                w.writerows([x['j'][k] for k in ('run', 'dev', 'boot', 'seq', 'ts')] + [x['t_recv_ms'], round(x['t_recv_ms'] - x['j']['ts'], 3), x['j'].get('v')]
                            for x in r['_dedup'])
    # đếm theo SỐ lượt hợp lệ của mỗi ô, không theo số r: lượt r2 đo bù cho r1 hỏng vẫn đủ ô đó
    need = Counter(x.rsplit('/', 1)[0] for x in expected() if not a.only or x[:2] in a.only)
    missing = list((need - Counter(f'{r["cell"]}/{r["mode"]}' for r in RS)).elements())
    write_md(os.path.join(a.out, 'ket_qua_M3.md'), RS, bad, missing)
    done = []
    for name, fn in P.items():
        if a.plots and name not in a.plots:
            continue
        fig = fn()
        if fig:
            fig.savefig(os.path.join(a.out, name + '.png'))
            plt.close(fig)
            done.append(name)
    print(f'{len(RS)} lượt hợp lệ, {len(bad)} lượt bị loại, ma trận còn thiếu {len(missing)}/69.')
    for r in RS:
        for x in r['warn']:
            print(f'  CẢNH BÁO {r["run"]}: {x}')
    print(f'Đã ghi {os.path.abspath(a.out)}: per_run.csv, summary.csv, ket_qua_M3.md, dedup/, {len(done)} đồ thị: {", ".join(done)}')


if __name__ == '__main__':
    main()
