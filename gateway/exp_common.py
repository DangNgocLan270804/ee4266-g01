"""
EE4266 M3 – Hạ tầng dùng chung cho Luồng A và B (đặc tả mục 2.2). Không chạy trực tiếp, chạy run_test.py (E1–E5) hoặc e6_gateway.py (E6).
Script không sửa và không điền thay số liệu nào: lượt hỏng vẫn giữ nguyên, đánh dấu valid=false kèm lý do.
"""
import asyncio
import collections
import functools
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

GROUP = 'g01'
LABEL = {'con': 'A-CON', 'non': 'A-NON', 'qos0': 'B-Q0', 'qos1': 'B-Q1', 'qos2': 'B-Q2', 'put': 'C-PUT'}
RESYNC_MS = 8                   # sai số ESP32 vượt mức này trước lượt thì reset để SNTP lại (ngưỡng hợp lệ là 15 ms)
CAPTURE_FILTER = 'tcp port 1883 or udp port 5683 or udp port 123 or icmp or arp or udp port 67 or udp port 68'


class RunError(ValueError):
    """Lượt hỏng: giữ dữ liệu, đánh dấu không hợp lệ."""


def now_ms():
    return time.time_ns() // 1_000_000


def say(msg):
    print(f'[{datetime.now():%H:%M:%S}] {msg}', flush=True)


SUDO = [] if getattr(os, 'geteuid', lambda: 0)() == 0 else ['sudo', '-n']      # Windows (chỉ đọc pcap) không có geteuid


def sh(cmd, check=True):
    p = subprocess.run(cmd, capture_output=True, text=True, errors='replace')
    if check and p.returncode:
        raise RunError(f'{" ".join(cmd)} -> mã {p.returncode}: {(p.stdout + p.stderr).strip()}')
    return p.stdout + p.stderr


def sudo_keepalive():
    """Buổi đo dài hơn hạn nhớ mật khẩu của sudo (15 phút) nên phải gia hạn định kỳ."""
    if not SUDO:
        return
    subprocess.run(['sudo', '-v'], check=True)

    def loop():
        while True:
            time.sleep(60)
            subprocess.run(['sudo', '-n', '-v'], capture_output=True)
    threading.Thread(target=loop, daemon=True).start()


# ================================================================ Tên lượt trên đĩa
def is_done(exp_dir, base):
    """Ô ma trận đã có lượt hợp lệ chưa (kể cả lần thử -t2, -t3)."""
    for p in [*exp_dir.glob(f'{base}/run.json'), *exp_dir.glob(f'{base}-t*/run.json')]:
        if json.loads(p.read_text(encoding='utf-8'))['valid']:
            return True
    return False


def free_name(exp_dir, base, server_ip):
    """Tên chưa dùng ở cả Gateway lẫn Server: dùng lại tên thì logger ghi nối vào file cũ, sinh trùng giả."""
    name, k = base, 1
    while (exp_dir / name).exists() or Server(server_ip).get(f'{name}/raw.jsonl') is not None:
        k += 1
        name = f'{base}-t{k}'
    return name


# ================================================================ UART ESP32
class Uart:
    def __init__(self, port):
        import serial
        s = serial.Serial()
        s.port, s.baudrate, s.timeout = port, 115200, 0.2
        s.dtr = s.rts = False                 # mở cổng mà không kéo EN/IO0
        s.open()
        self.s, self.lines, self.cv, self.log = s, [], threading.Condition(), None
        threading.Thread(target=self._reader, daemon=True).start()

    def log_to(self, path):
        with self.cv:
            if self.log:
                self.log.close()
            self.log = open(path, 'a', encoding='utf-8', buffering=1) if path else None

    def _reader(self):
        buf = b''
        while True:
            try:
                buf += self.s.read(256)
            except Exception as e:                       # noqa: BLE001 – rút cáp USB
                buf += f'\n!!UART lỗi: {e}\n'.encode()
                time.sleep(1)
            while b'\n' in buf:
                raw, buf = buf.split(b'\n', 1)
                line = raw.decode('utf-8', 'replace').rstrip('\r')
                t = now_ms()
                with self.cv:
                    self.lines.append((t, line))
                    if self.log:
                        self.log.write(f'{t}\t{line}\n')
                    self.cv.notify_all()

    def mark(self):
        with self.cv:
            return len(self.lines)

    def send(self, cmd):
        with self.cv:
            if self.log:
                self.log.write(f'{now_ms()}\t>>> {cmd}\n')
        self.s.write(cmd.encode() + b'\n')

    def wait(self, pattern, since, timeout, fatal=None):
        """Chờ dòng khớp từ vị trí since -> (match, chỉ số, t_ms). Hết giờ -> None. Gặp fatal -> RunError."""
        rx, bad, end, i = re.compile(pattern, re.I), fatal and re.compile(fatal), time.monotonic() + timeout, since
        with self.cv:
            while True:
                while i < len(self.lines):
                    t, line = self.lines[i]
                    m = rx.search(line)
                    if m:
                        return m, i, t
                    if bad and bad.search(line):
                        raise RunError(f'ESP32: {line}')
                    i += 1
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self.cv.wait(left)

    def cmd(self, cmd, timeout=3):
        """Gửi lệnh, trả về dòng trả lời đầu tiên (bỏ dòng log kiểu 'I (123) …'); '' nếu im lặng."""
        i = self.mark()
        self.send(cmd)
        r = self.wait(rf'^(?!{ASYNC_LINE})\s*\S', i, timeout)
        return r[0].string.strip() if r else ''

    def text_after(self, cmd, sec=1.5):
        i = self.mark()
        self.send(cmd)
        time.sleep(sec)
        with self.cv:
            return '\n'.join(l for _, l in self.lines[i:])

    def reset(self):
        """Reset qua chân EN (mạch auto-program của DevKit): ESP32 khởi động lại và đồng bộ SNTP lại."""
        self.s.dtr = False
        self.s.rts = True
        time.sleep(0.2)
        self.s.rts = False


@functools.lru_cache(maxsize=None)
def open_uart(port):
    """Mở một lần cho cả buổi, tránh đóng/mở cổng làm ESP32 reset."""
    return Uart(port)


BAD_REPLY = re.compile(r'LỖI|không tồn tại|không hợp lệ|cú pháp|^Lệnh|unknown|invalid|error|usage', re.I)
# dòng ESP32 tự in xen vào, không phải câu trả lời của lệnh (ESP_LOG có thể kèm mã màu)
ASYNC_LINE = r'(?:\x1b\[[\d;]*m)*(?:[IWEDV] \(\d+\)|MQTT_EVT|SNTP_SYNC)'
RESET_LINE = r'rst:0x|Guru Meditation|!!UART lỗi'


class Esp:
    """ESP32 qua UART (lệnh status / mode / run / start) và CoAP GET /time."""

    def __init__(self, cfg):
        self.cfg, self.uart = cfg, open_uart(cfg['esp_port'])

    def ready(self, timeout=60, mqtt=False):
        """Chờ nguồn rảnh (hàng đợi và outbox rỗng), có Wi-Fi, đã SNTP -> trả về boot."""
        end, txt = time.monotonic() + timeout, ''
        while time.monotonic() < end:
            txt = self.uart.text_after('status', 1.0)
            st, flags = re.search(r'state=(\w+)', txt), dict(re.findall(r'\b(wifi|sntp|time|net|mqtt)=(\w+)', txt))
            if not mqtt:
                flags.pop('mqtt', None)                  # ở chế độ CoAP thì MQTT ngắt là bình thường
            boot = re.search(r'boot=(\d+)', txt)
            if boot and (not st or st[1] in ('idle', '0')) and all(v not in ('0', 'disconnected', 'down', 'not') for v in flags.values()):
                return int(boot[1])
            time.sleep(1)
        raise RunError(f'ESP32 chưa sẵn sàng sau {timeout} s. "status" trả về: '
                       + (txt.strip()[-300:] or '(im lặng: ESP32 chưa vào được Wi-Fi, hoặc đang mở monitor ở cửa sổ khác)'))

    def set_mode(self, mode):
        for c in self.cfg['uart_cmds'][mode]:
            r = self.uart.cmd(c)
            if not r or BAD_REPLY.search(r):
                raise RunError(f'ESP32 không nhận lệnh "{c}" ({r or "im lặng"}). ESP32 đang nạp đúng firmware của Luồng {LABEL[mode][0]} chưa? Bảng help:\n'
                               + self.uart.text_after('help'))
        return self.ready(mqtt=mode.startswith('qos'))

    def ip(self):
        if self.cfg['esp_ip']:
            return self.cfg['esp_ip']
        rows = [l.split() for l in sh(['ip', '-4', 'neigh', 'show', 'dev', self.cfg['if_wifi']]).splitlines() if l.strip()]
        ips = [r[0] for r in rows if r[-1] not in ('FAILED', 'INCOMPLETE')]
        if len(ips) > 1:
            ips = [i for i in ips if not subprocess.run(['ping', '-c1', '-W1', i], capture_output=True).returncode]
        if len(ips) != 1:
            raise RunError(f'không xác định được IP ESP32: {ips}. Điền ESP_IP trong run_test.py')
        return ips[0]

    def clock(self):
        return esp_clock(self.ip())

    def resync(self):
        """Reset để ESP32 đồng bộ SNTP lại (last_ver của lệnh LED cũng về đầu)."""
        self.uart.reset()
        time.sleep(5)
        self.ready(90)

    def synced_clock(self):
        """ESP32 chỉ SNTP lúc khởi động rồi trôi dần: sát ngưỡng thì reset TRƯỚC lượt để đồng bộ lại."""
        for k in range(4):
            c = self.clock()
            if c['ok'] and c['err_bound_ms'] <= (RESYNC_MS if k < 2 else 15):
                break
            if k < 3:
                say(f'  sai số ESP32 {c.get("err_bound_ms", c.get("error"))}: reset để SNTP lại')
                self.resync()
        return c

    def start(self, run, n):
        """-> (vị trí trong log UART, thời điểm ESP32 xác nhận start)."""
        r = self.uart.cmd(f'run {run}')
        if BAD_REPLY.search(r) or run not in r:
            raise RunError(f'ESP32 không nhận mã lượt "{run}": {r or "im lặng"}')
        i = self.uart.mark()
        self.uart.send(f'start {n}')
        m = self.uart.wait(r'^\s*(?:OK\b.*)?bắt đầu|^OK.*start', i, 5, fatal=r'LỖI|^Chưa|chưa kết nối|^Đang có|^Không')
        if not m:
            raise RunError('ESP32 không xác nhận lệnh start')
        return i, m[2]

    def report(self, run, since, timeout):
        """Chờ báo cáo ===RUN_BEGIN … ===RUN_END -> (tham số ở dòng đầu, bộ đếm, các dòng log trước báo cáo)."""
        b = self.uart.wait(rf'===RUN_BEGIN run={re.escape(run)}\s', since, timeout, fatal=RESET_LINE)
        e = b and self.uart.wait(r'===RUN_END', b[1], 60, fatal=RESET_LINE)
        if not e:
            raise RunError(f'không nhận được báo cáo đầy đủ của ESP32 cho {run}')
        with self.uart.cv:
            lines = [l for _, l in self.uart.lines[since:e[1]]]
        k = b[1] - since
        cnt = next((l for l in lines[k:] if l.startswith('COUNTERS')), '')
        return dict(re.findall(r'(\w+)=(\S+)', lines[k])), {a: int(v) for a, v in re.findall(r'(\w+)=(\d+)', cnt)}, lines[:k]


# ================================================================ Đồng hồ (mục 6.7)
async def _coap_get(ip, path, n, timeout, gap):
    import aiocoap
    ctx = await aiocoap.Context.create_client_context()
    rows = []
    try:
        for _ in range(n):
            t1 = time.time_ns() / 1e6
            try:
                r = await asyncio.wait_for(ctx.request(aiocoap.Message(code=aiocoap.GET, uri=f'coap://{ip}/{path}')).response, timeout)
                rows.append((t1, time.time_ns() / 1e6, bytes(r.payload), None))
            except Exception as e:                       # noqa: BLE001 – ghi lỗi từng lần, vẫn đo tiếp
                rows.append((t1, None, b'', repr(e)))
                if len(rows) >= 3 and all(x[1] is None for x in rows):
                    break                                # 3 lần đầu đều im: khỏi chờ đủ n lần
            await asyncio.sleep(gap)
    finally:
        await ctx.shutdown()
    return rows


def esp_clock(ip, n=10):
    samples = []
    for t1, t4, body, err in asyncio.run(_coap_get(ip, 'time', n, 2.5, 0.2)):
        s = {'t1': round(t1, 3)}
        try:
            if err:
                raise ValueError(err)
            v = json.loads(body)
            t_esp = v['t_esp'] if isinstance(v, dict) else int(v)
            s.update(t_esp=t_esp, t4=round(t4, 3), rtt_ms=round(t4 - t1, 3), offset_ms=round(t_esp - (t1 + t4) / 2, 3))
        except (ValueError, KeyError, TypeError) as e:
            s['error'] = str(e)
        samples.append(s)
    good = [s for s in samples if 'rtt_ms' in s]
    if not good:
        return {'ok': False, 'error': 'ESP32 không trả lời GET /time', 'samples': samples}
    b = min(good, key=lambda s: s['rtt_ms'])
    err = abs(b['offset_ms']) + b['rtt_ms'] / 2
    return {'ok': b['rtt_ms'] <= 20 and err <= 15, 'rtt_min_ms': b['rtt_ms'], 'offset_ms': b['offset_ms'],
            'err_bound_ms': round(err, 3), 'n_ok': len(good), 'samples': samples}


# ================================================================ Bắt gói: 1 file capture.pcapng cho cả hai card
class Capture:
    def __init__(self, run_dir):
        self.dir, self.procs = run_dir, []

    def start(self, *ifs):
        path = os.path.join(self.dir, f'part{len(self.procs)}.pcapng')
        # ghi qua stdout: dumpcap chạy bằng root tự bỏ quyền nên không mở được file trong thư mục của người dùng
        with open(path, 'wb') as f, open(os.path.join(self.dir, 'dumpcap.log'), 'a') as err:
            p = subprocess.Popen([*SUDO, 'dumpcap', '-q', '-f', CAPTURE_FILTER, *(x for i in ifs for x in ('-i', i)), '-w', '-'],
                                 stdin=subprocess.DEVNULL, stdout=f, stderr=err)
        self.procs.append((path, p))

    def dead(self):
        return [path for path, p in self.procs if p.poll() is not None]

    @staticmethod
    def _tree(pid):
        kids = sh(['pgrep', '-P', str(pid)], check=False).split()
        return [x for k in kids for x in Capture._tree(k)] or [str(pid)]

    def stop(self):
        for _, p in self.procs:
            if p.poll() is None:                         # dumpcap chạy bằng root nên phải kill qua sudo
                sh([*SUDO, 'kill', '-TERM', *self._tree(p.pid)], check=False)
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    sh([*SUDO, 'kill', '-KILL', *self._tree(p.pid)], check=False)
        parts, out = [path for path, _ in self.procs], os.path.join(self.dir, 'capture.pcapng')
        self.procs = []
        if len(parts) == 1:
            os.replace(parts[0], out)
        elif parts:
            sh(['mergecap', '-w', out, *parts])          # hỏng thì các part vẫn còn nguyên
            for x in parts:
                os.remove(x)


def read_pcapng(path):
    """[(tên card, t_ms, khung Ethernet)]. File đang ghi dở thì đọc tới khối trọn vẹn cuối cùng."""
    with open(path, 'rb') as f:
        b = f.read()
    out, ifs, p = [], [], 0
    while p + 12 <= len(b):
        typ, size = struct.unpack('<II', b[p:p + 8])
        if size < 12 or p + size > len(b):
            break
        d = b[p + 8:p + size - 4]
        p += size
        if typ == 0x0A0D0D0A:
            if d[:4] != b'\x4d\x3c\x2b\x1a':
                raise ValueError(f'{path}: không phải pcapng little-endian')
            ifs = []
        elif typ == 1:
            if struct.unpack('<H', d[:2])[0] != 1:
                raise ValueError(f'{path}: không phải khung Ethernet')
            name, res, o = '', 10**6, 8
            while o + 4 <= len(d):
                code, n = struct.unpack('<HH', d[o:o + 4])
                v = d[o + 4:o + 4 + n]
                if code == 2:
                    name = v.decode().rstrip('\0')
                elif code == 9:
                    res = 2 ** (v[0] & 127) if v[0] & 128 else 10 ** v[0]
                o += 4 + (n + 3) // 4 * 4
            ifs.append((name, res))
        elif typ == 6:
            i, hi, lo, n = struct.unpack('<IIII', d[:16])
            name, res = ifs[i]
            out.append((name, ((hi << 32) | lo) * 1000 / res, d[20:20 + n]))
    return out


def wire_mode(path, if_wifi, run):
    """Chế độ THẬT của run nhìn từ gói tin trên Wi-Fi: 'A-CON' | 'A-NON' | 'B-Qn' | None. Không tin lời firmware."""
    key, votes = f'"run":"{run}"'.encode(), collections.Counter()
    for name, _, pkt in read_pcapng(path):
        if name != if_wifi or key not in pkt.replace(b' ', b'') or pkt[12:14] != b'\x08\x00':
            continue
        ip = pkt[14:]
        l4 = ip[(ip[0] & 15) * 4:]
        if ip[9] == 17 and l4[2:4] == b'\x16\x33' and l4[9] == 2:         # POST tới UDP 5683
            votes['A-CON' if (l4[8] >> 4) & 3 == 0 else 'A-NON'] += 1
        elif ip[9] == 6 and l4[2:4] == b'\x07\x5b':                      # PUBLISH ở đầu segment tới TCP 1883
            b = l4[(l4[12] >> 4) * 4:]
            if b[0] >> 4 == 3:
                votes[f'B-Q{(b[0] >> 1) & 3}'] += 1
    return votes.most_common(1)[0][0] if votes else None


# ================================================================ tc netem 4 chiều + cắt uplink
class Netem:
    def __init__(self, cfg):
        self.ifs = {'wifi': (cfg['if_wifi'], 'ifb0'), 'up': (cfg['if_up'], 'ifb1')}
        self.cidr, self.log = cfg['up_cidr'], []

    def _do(self, *cmd, check=True):
        out = sh([*SUDO, *cmd], check)
        self.log.append(f'{now_ms()}\t{" ".join(cmd)}')
        return out

    def _stat(self):
        self.log.append('# ' + sh(['tc', '-s', 'qdisc', 'show'], check=False).strip().replace('\n', '\n# '))

    def apply(self, rules):
        """rules: {'wifi_out', 'wifi_in', 'up_out', 'up_in'} -> tham số netem, '' là bỏ qua."""
        for seg, (dev, ifb) in self.ifs.items():
            if rules.get(seg + '_out'):
                self._do('tc', 'qdisc', 'add', 'dev', dev, 'root', 'netem', *rules[seg + '_out'].split())
            if rules.get(seg + '_in'):
                sh([*SUDO, 'modprobe', 'ifb', 'numifbs=2'], check=False)
                sh([*SUDO, 'ip', 'link', 'add', ifb, 'type', 'ifb'], check=False)      # đã có thì thôi
                self._do('ip', 'link', 'set', 'dev', ifb, 'up')
                self._do('tc', 'qdisc', 'add', 'dev', dev, 'handle', 'ffff:', 'ingress')
                self._do('tc', 'filter', 'add', 'dev', dev, 'parent', 'ffff:', 'matchall',
                         'action', 'mirred', 'egress', 'redirect', 'dev', ifb)
                self._do('tc', 'qdisc', 'add', 'dev', ifb, 'root', 'netem', *rules[seg + '_in'].split())
        self._stat()

    def clear(self, *segs):
        """Gỡ sạch; gọi được nhiều lần, kể cả khi lượt trước chết giữa chừng để lại luật."""
        self._stat()
        for seg in segs or self.ifs:
            dev, ifb = self.ifs[seg]
            for args in ((dev, 'root'), (dev, 'ingress'), (ifb, 'root')):
                sh([*SUDO, 'tc', 'qdisc', 'del', 'dev', *args], check=False)
            self.log.append(f'{now_ms()}\tgỡ netem {dev}, {ifb}')

    def uplink(self, up):
        dev = self.ifs['up'][0]
        self._do('ip', 'link', 'set', dev, 'up' if up else 'down')
        if up:                                           # NetworkManager có thể đã gỡ IP tĩnh khi card down
            self._do('ip', 'addr', 'replace', self.cidr, 'dev', dev)


def offload_off(ifs, path):
    """Tắt gro/gso/tso, lưu bằng chứng; trả về các dòng vẫn còn 'on'."""
    still = []
    with open(path, 'w', encoding='utf-8') as f:
        for i in ifs:
            sh([*SUDO, 'ethtool', '-K', i, 'gro', 'off', 'gso', 'off', 'tso', 'off'], check=False)
            txt = sh(['ethtool', '-k', i], check=False)
            f.write(f'### ethtool -k {i}\n{txt}\n')
            still += [f'{i} {m}' for m in re.findall(r'^((?:generic-(?:receive|segmentation)|tcp-segmentation)-offload: on.*)$', txt, re.M)]
    return still


# ================================================================ Logger trên Server: MQTT ctl/run + HTTP
class Server:
    FILES = {'raw.jsonl': 'raw.jsonl', 'wire.jsonl': 'wire.jsonl', 'events.jsonl': 'events.jsonl', 'server_side.json': 'server_side.json',
             'clock_before.txt': 'clock_server_before.txt', 'clock_after.txt': 'clock_server_after.txt'}

    def __init__(self, ip):
        self.ip = ip

    def ctl(self, run, action, timeout=120):
        """Tương đương server_ctl.sh start|stop: chờ logger trả 'ready' / 'done'."""
        import paho.mqtt.client as mqtt
        from paho.mqtt.enums import CallbackAPIVersion
        t, got, ev = f'ee4266/{GROUP}/ctl/run', [], threading.Event()
        c = mqtt.Client(CallbackAPIVersion.VERSION2)

        def on_msg(_c, _u, m):
            b = json.loads(m.payload)
            if b.get('run') == run and b.get('action') == action:
                got.append(b)
                ev.set()
        c.on_connect = lambda c_, *_: c_.subscribe(t + '/ack', qos=1)
        c.on_subscribe = lambda c_, *_: c_.publish(t, json.dumps({'run': run, 'action': action}), qos=1)
        c.on_message = on_msg
        try:
            c.connect(self.ip, 1883, 30)
        except OSError as e:
            raise RunError(f'không nối được broker {self.ip}:1883: {e}') from e
        c.loop_start()
        ok = ev.wait(timeout)
        c.disconnect()
        c.loop_stop()
        if not ok:
            raise RunError(f'logger không trả lời "{action}" sau {timeout} s – logger trên Server có đang chạy không?')
        if got[0].get('state') == 'error':
            raise RunError(f'logger báo lỗi: {got[0]}')
        return got[0]

    def get(self, path):
        """Nội dung file trên Server; None nếu Server không có file đó. Không nối được -> RunError."""
        try:
            with urllib.request.urlopen(f'http://{self.ip}:8000/{path}', timeout=20) as r:
                return r.read()
        except urllib.error.HTTPError:
            return None
        except OSError as e:
            raise RunError(f'không vào được http://{self.ip}:8000 – logger trên Server đã chạy với --http-port 8000 chưa? ({e})') from e

    def unique_count(self, run):
        """Số khóa (dev, boot, seq) duy nhất Server đã nhận của run."""
        keys = set()
        for line in (self.get(f'{run}/raw.jsonl') or b'').splitlines():
            try:
                p = json.loads(json.loads(line)['payload'])
                if p['run'] == run:
                    keys.add((p['dev'], p['boot'], p['seq']))
            except (ValueError, KeyError, TypeError):    # dòng đang ghi dở, bản tin status/ctl
                continue
        return len(keys)

    def fetch(self, run, run_dir):
        """Kéo log thô về; trả về danh sách file thiếu."""
        miss = []
        for src, dst in self.FILES.items():
            b = self.get(f'{run}/{src}')
            if b is None:
                miss.append(src)
            else:
                with open(os.path.join(run_dir, dst), 'wb') as f:
                    f.write(b)
        return miss

    def fetch_broker_log(self, run_dir, t_begin):
        """Phần mosquitto.log từ đầu lượt; False nếu Server không để file ở experiments/_server/."""
        b = self.get('_server/mosquitto.log')
        if b is None:
            return False
        with open(os.path.join(run_dir, 'mosquitto.log'), 'wb') as f:
            f.writelines(l for l in b.splitlines(True) if not re.match(rb'\d{10}:', l) or int(l[:10]) >= t_begin // 1000)
        return True


# ================================================================ 8 bước của một lượt
@functools.lru_cache(maxsize=None)
def prepare():
    lack = [x for x in ('dumpcap', 'mergecap', 'tc', 'ethtool', 'chronyc') if not shutil.which(x)]
    if lack:
        raise SystemExit(f'Thiếu {lack}: sudo apt install wireshark-common iproute2 ethtool chrony')
    sudo_keepalive()


def sleep_until(t_ms):
    time.sleep(max(0, (t_ms - now_ms()) / 1000))


def run_steps(cfg, flow):
    """Chạy một lượt, luôn ghi run.json, trả về lượt có hợp lệ không. flow: phần riêng của Luồng A hoặc B."""
    prepare()
    run, d, n, label, e5 = cfg['run'], cfg['run_dir'], cfg['n'], LABEL[cfg['mode']], cfg['e5']
    esp, srv, nem, cap = Esp(cfg), Server(cfg['server_ip']), Netem(cfg), Capture(d)
    os.makedirs(d)
    m = re.fullmatch(r'(E\d)(?:-(\w+))?-\w+-r(\d)(?:-t\d+)?', run)      # chỉ tên kiểu ma trận mới được phân tích
    cell = {'exp': m[1], 'cond': m[2] or '', 'rep': int(m[3])} if m else {}
    J = {'run': run, **cfg.get('cell', cell), 'mode': label, 'valid': True, 'notes': [],
         'cfg': cfg, 'e5_events': {}, 'clock_before': {}, 'clock_after': {}, 't_begin_ms': now_ms()}
    opened = False
    say(f'=== {run} ({label}) ===')
    esp.uart.log_to(os.path.join(d, 'esp32_uart.log'))

    def bad(msg):
        J['valid'] = False
        J['notes'].append(msg)
        say('  KHÔNG HỢP LỆ: ' + msg)

    def save_clock(when, r):
        with open(os.path.join(d, f'clock_esp32_{when}.json'), 'w', encoding='utf-8') as f:
            json.dump(r, f, ensure_ascii=False, indent=2)
        with open(os.path.join(d, f'chrony_{when}.txt'), 'w', encoding='utf-8') as f:
            f.write(sh(['chronyc', 'tracking'], check=False))
        J['clock_' + when]['esp'] = {k: v for k, v in r.items() if k != 'samples'}
        say(f'  đồng hồ ESP32 {when}: {J["clock_" + when]["esp"]}')
        if not r['ok']:
            raise RunError(f'đồng hồ ESP32 ({when}) CHƯA ĐẠT')

    try:
        # 1. Tiền kiểm, tắt offload
        nem.clear()
        esp.resync() if cfg.get('reset') else esp.ready()
        flow.precheck()
        still = offload_off((cfg['if_wifi'], cfg['if_up']), os.path.join(d, 'offload.txt'))
        if still:
            J['notes'].append(f'card không cho tắt offload: {still}')
        # 2. Đồng hồ trước lượt, mạng sạch. Logger tự đo đồng hồ Server khi start/stop; lệch thì chờ w32time, tối đa 3 lần
        for k in range(3):
            opened = True
            ck = J['clock_before']['srv'] = srv.ctl(run, 'start').get('clock_before') or {}
            if ck.get('ok') is not False:
                break
            say(f'  đồng hồ Server CHƯA ĐẠT {ck}, chờ 60 s ({k + 1}/3)')
            time.sleep(60)
        else:
            raise RunError('đồng hồ Server (before) CHƯA ĐẠT')
        save_clock('before', esp.synced_clock())
        J['boot_start'], J['esp_ip'], mono = esp.set_mode(cfg['mode']), esp.ip(), time.time() - time.monotonic()
        # 3. Bắt gói rồi đặt netem. E5a tách 2 tiến trình: card uplink down không được làm mất phần Wi-Fi
        for ifs in ([cfg['if_wifi']], [cfg['if_up']]) if e5['mode'] == 'down' else ([cfg['if_wifi'], cfg['if_up']],):
            cap.start(*ifs)
        time.sleep(2)
        if cap.dead():
            raise RunError('dumpcap không chạy được, xem dumpcap.log')
        nem.apply(cfg['netem'])
        # 4. Warm-up với mã riêng, rồi xác nhận chế độ thật bằng gói tin
        i, _ = esp.start(f'{run}-warmup', cfg['warmup'])
        esp.report(f'{run}-warmup', i, cfg['warmup'] + 300)
        time.sleep(2)                                    # dumpcap ghi ra file theo nhịp
        real = wire_mode(cap.procs[0][0], cfg['if_wifi'], f'{run}-warmup')
        if real != ('A-CON' if cfg['mode'] == 'put' else label):        # E6: warm-up CON để bridge học IP của ESP32
            raise RunError(f'chế độ thật trên dây là {real}, không phải {label}. Sửa UART_CMDS trong run_test.py theo bảng help:\n'
                           + esp.uart.text_after('help'))
        flow.after_warmup()
        # 5. N mẫu chính thức
        if cfg['mode'] == 'put':                         # E6: e6_server.py trên Server gửi lệnh, thay cho bước 5 và 6
            i = esp.uart.mark()
            J['window_ms'], J['counters'] = flow.commands(esp)
        else:
            i, t0 = esp.start(run, n)
            say(f'  sinh {n} mẫu')
            if e5['mode']:
                sleep_until(t0 + e5['cut_at'] * 1000)
                J['e5_events']['t_cut_ms'] = now_ms()
                nem.uplink(False) if e5['mode'] == 'down' else nem.apply({'up_out': 'loss 100%', 'up_in': 'loss 100%'})
                say('  ĐÃ CẮT uplink')
                sleep_until(t0 + (e5['cut_at'] + e5['duration']) * 1000)
                J['e5_events']['t_restore_ms'] = now_ms()
                nem.uplink(True) if e5['mode'] == 'down' else nem.clear('up')
                say('  ĐÃ KHÔI PHỤC uplink')
                if cap.dead():                               # dumpcap thoát khi card down: bắt tiếp vào phần mới
                    cap.start(cfg['if_up'])
            sleep_until(t0 + n * 1000)
            # 6. Drain: Server đủ N khóa và (Luồng A) bridge xả hết, hoặc hết giờ
            deadline = t0 + (n + cfg['drain']) * 1000
            while now_ms() < deadline:
                try:
                    if srv.unique_count(run) >= n and flow.drained():
                        break
                except RunError:
                    pass                                     # uplink đang nối lại, hỏi lại sau
                time.sleep(1)
            J['window_ms'] = [t0, min(now_ms(), deadline)]
            say(f'  đóng cửa sổ nhận sau {(J["window_ms"][1] - t0) / 1000:.0f} s')
        # 7. Mạng sạch, bộ đếm nguồn, đồng hồ sau lượt
        nem.clear()
        if cfg['mode'] == 'put':
            J['esp32_uart_status_final'] = flow.final_led(esp)
            hdr = {'boot': esp.ready()}
            with esp.uart.cv:
                lines = [l for _, l in esp.uart.lines[i:]]
        else:
            hdr, J['counters'], lines = esp.report(run, i, 330)
        J['firmware'] = {**cfg['firmware'], **hdr}       # ESP32 tự báo thì lấy theo ESP32
        J['firmware_declared_only'] = sorted(set(cfg['firmware']) - set(hdr))
        J['boot_end'] = int(hdr.get('boot', J['boot_start']))
        if J['boot_end'] != J['boot_start']:
            bad(f'ESP32 khởi động lại giữa lượt (boot {J["boot_start"]} -> {J["boot_end"]})')
        if any(re.match(r'SNTP_SYNC|(?:\x1b\[[\d;]*m)*[IWE] \(\d+\).*sntp', l, re.I) for l in lines):
            bad('ESP32 đồng bộ SNTP lại giữa lượt')
        J['gateway_clock_step_ms'] = round((time.time() - time.monotonic() - mono) * 1000, 3)
        if abs(J['gateway_clock_step_ms']) > 5:
            bad(f'đồng hồ Gateway nhảy {J["gateway_clock_step_ms"]} ms giữa lượt')
        time.sleep(2)
        save_clock('after', esp.clock())
        # 8. Theo dõi thêm để bắt bản trùng, bản đến muộn
        time.sleep(cfg['tail'])
        J['t_end_ms'] = now_ms()
    except BaseException as e:                           # Ctrl+C hay lỗi bất ngờ: lượt dở dang KHÔNG được coi là hợp lệ
        bad(str(e) if isinstance(e, RunError) else f'dừng giữa chừng: {type(e).__name__} {e}')
        if not isinstance(e, Exception):
            raise
    finally:
        # Mỗi việc dọn dẹp tự bắt lỗi riêng: việc này hỏng không được làm mất việc sau
        def attempt(what, fn):
            try:
                return fn()
            except (RunError, OSError, ValueError) as e:
                bad(f'{what}: {e}')

        def close_server():
            ck = J['clock_after']['srv'] = srv.ctl(run, 'stop').get('clock_after') or {}
            if ck.get('ok') is False:
                bad('đồng hồ Server (after) CHƯA ĐẠT')
            miss = srv.fetch(run, d)
            if miss:
                bad(f'Server thiếu file {miss}')
            with open(os.path.join(d, 'server_side.json'), encoding='utf-8') as f:
                J['logger_granted_qos'] = json.load(f).get('suback', {}).get('granted_qos')
            if J['logger_granted_qos'] != [2]:
                bad(f'logger được cấp QoS {J["logger_granted_qos"]}, phải là [2]')
            if e5['mode'] and not srv.fetch_broker_log(d, J['t_begin_ms']):
                J['notes'].append('Server không có experiments/_server/mosquitto.log: phải chép tay mosquitto.log vào thư mục lượt này')
                say('  LƯU Ý: ' + J['notes'][-1])

        attempt('gỡ netem', nem.clear)
        if e5['mode'] == 'down':
            attempt('bật lại uplink', lambda: nem.uplink(True))
        attempt('dừng dumpcap', cap.stop)
        with open(os.path.join(d, 'netem.txt'), 'w', encoding='utf-8') as f:
            f.write(f'# netem={cfg["netem"]} e5={e5}\n' + '\n'.join(nem.log) + '\n')
        if opened:
            attempt('cắt log bridge', lambda: flow.collect(d))
            attempt('thu log Server', close_server)
        J.update(flow.meta())
        esp.uart.log_to(None)
        with open(os.path.join(d, 'run.json'), 'w', encoding='utf-8') as f:
            json.dump(J, f, ensure_ascii=False, indent=2)
    say(f'  XONG {run}: {"HỢP LỆ" if J["valid"] else "KHÔNG HỢP LỆ"} | nguồn {J.get("counters")}')
    return J['valid']
