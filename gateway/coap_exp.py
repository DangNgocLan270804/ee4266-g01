"""Luồng A (A-CON / A-NON) và luồng C (E6, lệnh LED): phần riêng quanh bridge. 8 bước chung nằm ở exp_common.run_steps."""
import csv
import glob
import json
import os
import subprocess
import sys
import time

import exp_common as ec


class CoapFlow:
    def __init__(self, cfg):
        self.cfg = cfg

    def _rows(self, offset=0):
        """Các dòng CSV của bridge kể từ offset (byte)."""
        with open(self.csv, newline='', encoding='utf-8') as f:
            head = f.readline()
            f.seek(max(offset, len(head.encode())))
            return list(csv.DictReader(f, next(csv.reader([head]))))

    def _queue(self, rows):
        return next((int(r['queue_len']) for r in reversed(rows) if r['queue_len']), 0)

    def precheck(self):
        if ':5683 ' not in ec.sh(['ss', '-uln'], check=False):
            raise ec.RunError('không có chương trình nào nghe UDP 5683: bridge chưa chạy')
        fs = glob.glob(os.path.join(self.cfg['bridge_dir'], 'logs', 'bridge_f5_*.csv'))
        if not fs:
            raise ec.RunError(f'không thấy {self.cfg["bridge_dir"]}/logs/bridge_f5_*.csv: sửa BRIDGE_DIR trong run_test.py')
        self.csv = max(fs, key=os.path.getmtime)
        for _ in range(15):
            if not self._queue(self._rows()):
                break
            time.sleep(1)
        else:
            raise ec.RunError('hàng đợi bridge chưa rỗng')
        self.offset = os.path.getsize(self.csv)

    def after_warmup(self):
        if not any(r['event'] == 'published' for r in self._rows(self.offset)):
            raise ec.RunError(f'{self.csv} không có mẫu warm-up nào được PUBACK: BRIDGE_DIR trỏ sai, hoặc bridge không nối được broker')

    def drained(self):
        return self._queue(self._rows(self.offset)) == 0

    def collect(self, run_dir):
        with open(self.csv, 'rb') as f, open(os.path.join(run_dir, 'bridge_f5.csv'), 'wb') as g:
            head = f.readline()
            f.seek(max(self.offset, len(head)))
            g.write(head + f.read())

    def meta(self):
        """Tham số bridge lấy từ config.py của chính bridge, không gõ lại bằng tay."""
        code = ('import json,sys;sys.path.insert(0,sys.argv[1]);from config import BridgeConfig as B;c=B();'
                'print(json.dumps({"client_id":c.mqtt_client_id,"clean_session":int(c.mqtt_clean_session),'
                '"keepalive_s":c.mqtt_keepalive,"qos_pub":c.mqtt_qos,"queue_max":c.queue_maxsize,'
                '"full_policy":c.drop_policy,"backoff_s":[c.reconnect_min_sec,c.reconnect_max_sec],"cmd_timeout_s":c.coap_cmd_timeout_sec}))')
        p = subprocess.run([sys.executable, '-c', code, self.cfg['bridge_dir']], capture_output=True, text=True)
        return {'bridge': json.loads(p.stdout) if p.returncode == 0 else {'error': p.stderr.strip()[-200:]}}


def run_exp(cfg):
    return ec.run_steps(cfg, CoapFlow(cfg))
