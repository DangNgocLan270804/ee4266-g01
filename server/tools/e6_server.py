#!/usr/bin/env python3
"""
EE4266 M3 – E6 (lệnh LED), phần SERVER: bước 4-5-6. Không phải sửa gì giữa các lượt, thông số do e6_gateway.py gửi sang.
    python e6_server.py
Chờ READY -> trả STARTED -> phát lệnh, thu ACK -> gửi DONE kèm kết quả -> tự thoát. Mosquitto và logger.py vẫn phải chạy.
"""
import csv
import io
import json
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

BROKER = ('127.0.0.1', 1883)
TOPIC_DK = 'ee4266/g01/ctl/e6'
TOPIC_LENH = 'ee4266/g01/esp32-1/cmd/led'
TOPIC_ACK = TOPIC_LENH + '/ack'
THU_MUC_TAM = Path(__file__).resolve().parent / 'e6_server_tmp'
COT = ['stt', 'case', 'cmd_id', 'ver', 'led', 'ts', 'ttl_ms', 'status', 'rtt_ms', 'led_ack', 't_applied', 'ack_lap']
# perf_counter: đơn điệu và mịn dưới 1 µs. time.monotonic() trên Windows với Python < 3.13 chỉ mịn 15,6 ms.
dong_ho = time.perf_counter


def danh_sach_lenh(cfg):
    v = cfg['ver_bat_dau']
    if cfg['kieu_test'] == 'chuan_100':
        ds = [('chuan', v + i, 1 - i % 2, 0) for i in range(cfg['so_lenh'])]
    else:                                                # (case mong đợi, ver, led, ts lùi về trước bao nhiêu ms)
        ds = [('applied', v + 1, 1, 0), ('duplicate', v + 1, 1, 0), ('stale', v, 0, 0), ('expired', v + 2, 0, cfg['ttl_ms'] + 5000)]
    return [{'stt': i, 'case': c, 'cmd_id': f'g01-{ver:06d}', 'ver': ver, 'led': led, 'ttl_ms': cfg['ttl_ms'], 'lui_ms': lui, 'ack_lap': 0}
            for i, (c, ver, led, lui) in enumerate(ds, 1)]


def nhan_ack(ds, p, t):
    """ACK đầu tiên của mỗi lần gửi thì tính RTT; ACK thừa của cùng cmd_id chỉ đếm (MQTT QoS 1 giao lặp)."""
    gui = [x for x in ds if x['cmd_id'] == p.get('cmd_id') and 't_gui' in x]
    x = next((x for x in gui if 'status' not in x), None)
    if x:
        x.update(rtt_ms=round((t - x['t_gui']) * 1000, 3), led_ack=p.get('led'), t_applied=p.get('t_applied'), status=p.get('status'))
    elif gui:
        gui[-1]['ack_lap'] += 1


def pct(v, p):
    """Phân vị nearest-rank, giống analyze_m3.py."""
    v = sorted(v)
    return v[max(0, -(-len(v) * p // 100) - 1)] if v else None


def tong_hop(ds, phien):
    rtt = [x['rtt_ms'] for x in ds if x.get('status') == 'applied']
    cuoi = max((x for x in ds if x.get('status') == 'applied'), key=lambda x: x['ver'], default={})
    acked = sum('status' in x for x in ds)
    return {'run_id': phien['run_id'], 'ten_luot': phien['du_lieu']['ten_luot'], 'sent': len(ds), 'acked': acked, 'missing': len(ds) - acked,
            **{s: sum(x.get('status') == s for x in ds) for s in ('applied', 'duplicate', 'stale', 'expired')},
            'ack_lap': sum(x['ack_lap'] for x in ds), 'p50_ms': pct(rtt, 50), 'p95_ms': pct(rtt, 95), 'max_ms': max(rtt, default=None),
            'ver_applied_cuoi': cuoi.get('ver'), 'led_applied_cuoi': cuoi.get('led'), 'python': sys.version.split()[0]}


def main():
    phien, ds, ready, dung, ly_do = {}, [], threading.Event(), threading.Event(), []

    def huy(why):
        ly_do.append(why)
        dung.set()

    def on_message(_c, _u, m):
        t = dong_ho()
        try:
            p = json.loads(m.payload)
            if m.topic == TOPIC_ACK:
                nhan_ack(ds, p, t)
            elif p['loai'] == 'READY' and not phien:
                phien.update(p)
                ready.set()
            elif p['loai'] == 'GATEWAY_ABORT' and p['run_id'] == phien.get('run_id'):
                huy('Gateway đã hủy lượt')
        except (ValueError, KeyError, TypeError, AttributeError):
            print('  bỏ qua bản tin sai định dạng:', m.topic, m.payload[:100])

    def cho(giay):
        """Ngủ từng giây một (Windows chỉ nhận Ctrl+C giữa hai lần chờ), dừng ngay khi lượt bị hủy."""
        han = dong_ho() + giay
        while not dung.wait(max(0, min(1, han - dong_ho()))):
            if dong_ho() >= han:
                return
        raise RuntimeError(ly_do[0])

    c = mqtt.Client(CallbackAPIVersion.VERSION2)
    c.on_connect = lambda c_, *_: c_.subscribe([(TOPIC_DK, 1), (TOPIC_ACK, 1)])       # chung một SUBACK: thấy READY nghĩa là đã nghe ACK
    c.on_disconnect = lambda *_: huy('mất kết nối Mosquitto')
    c.on_message = on_message
    c.connect(*BROKER, 30)
    c.loop_start()

    def gui(loai, **k):
        return c.publish(TOPIC_DK, json.dumps({'loai': loai, 'run_id': phien['run_id'], **k}, ensure_ascii=False), qos=1, retain=False)

    try:
        print('>>> [BƯỚC 4] Đang chờ READY từ Gateway... (Ctrl+C để thoát)', flush=True)
        while not ready.wait(1):                         # chờ từng giây để Ctrl+C có tác dụng trên Windows
            pass
        cfg = phien['du_lieu']
        print('>>> Đã nhận cấu hình:', cfg, flush=True)
        thu_muc = THU_MUC_TAM / phien['run_id']
        try:
            thu_muc.mkdir(parents=True)
        except FileExistsError:                          # hai cửa sổ cùng gửi thì mỗi lệnh thành hai
            raise RuntimeError('có e6_server.py khác cũng đang chạy, tắt bớt một rồi đo lại') from None
        ds += danh_sach_lenh(cfg)
        gui('STARTED')

        moc = dong_ho()
        for x in ds:
            cho(moc - dong_ho())
            moc += cfg['nhip_gui_giay']
            x['ts'] = time.time_ns() // 1_000_000 - x['lui_ms']
            x['t_gui'] = dong_ho()
            c.publish(TOPIC_LENH, json.dumps({k: x[k] for k in ('cmd_id', 'ver', 'ts', 'ttl_ms', 'led')}, separators=(',', ':')), qos=1, retain=False)
            print(f'\r>>> [BƯỚC 5] {x["stt"]}/{len(ds)} lệnh, {sum("status" in y for y in ds)} ACK', end='', flush=True)

        print('\n>>> [BƯỚC 6] Đã gửi xong, chờ ACK muộn...', flush=True)
        han = dong_ho() + cfg['drain_giay']
        while any('status' not in x for x in ds) and dong_ho() < han:
            cho(0.2)
        cho(cfg['tail_giay'])

        s, f = tong_hop(ds, phien), io.StringIO()
        w = csv.DictWriter(f, COT, extrasaction='ignore', lineterminator='\n')
        w.writeheader()
        w.writerows(ds)
        (thu_muc / 'e6_commands.csv').write_text(f.getvalue(), encoding='utf-8')
        (thu_muc / 'e6_summary.json').write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(s, ensure_ascii=False, indent=2))
        tin = gui('DONE', du_lieu={'e6_summary': s, 'e6_commands_csv': f.getvalue()})
        tin.wait_for_publish(10)
        if not tin.is_published():
            raise RuntimeError(f'broker không xác nhận DONE, kết quả còn ở {thu_muc}')
        print('>>> [XONG 4-5-6] Đã báo Gateway chạy bước 7-8. Server tự ngắt.')
        return 0
    except (Exception, KeyboardInterrupt) as e:          # noqa: BLE001 – lỗi gì cũng phải báo để Gateway dọn mạng
        loi = str(e) or type(e).__name__
        if phien:
            gui('ERROR', ly_do=loi).wait_for_publish(5)
        print(f'\n>>> [LỖI] {loi}. ' + ('Đã báo Gateway hủy và dọn mạng. ' if phien else '') + 'Server tự ngắt.')
        return 1
    finally:
        c.on_disconnect = None
        c.disconnect()
        c.loop_stop()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except OSError as e:
        sys.exit(f'[DỪNG] Không nối được Mosquitto {BROKER}: {e}')
