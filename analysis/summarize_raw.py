#!/usr/bin/env python3
"""
EE4266 – Tóm tắt nhanh log thô của logger (raw_*.jsonl): đếm mẫu, thiếu, trùng, THỨ TỰ tới,
độ trễ đầu-cuối (p50/p95/max). Dùng cho M1 và kiểm tra store-and-forward ở M2.

Không sửa file log thô. Nếu có --dedup-out thì ghi tập dữ liệu ĐÃ LOẠI TRÙNG ra file riêng
(F7: loại trùng làm ở bước phân tích, ghi ra tập dữ liệu riêng).

Khóa duy nhất của một mẫu: (run, dev, boot, seq) – mục 5.1.

  python3 summarize_raw.py ../server/logger/logs/raw_20261122_103000.jsonl
  python3 summarize_raw.py raw.jsonl --run E1-ACON-r1 --dedup-out dedup_E1-ACON-r1.jsonl
"""
import argparse
import collections
import json
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('raw', nargs='+')
    ap.add_argument('--run', default=None, help='chỉ xét một mã run')
    ap.add_argument('--dedup-out', default=None)
    a = ap.parse_args()

    per_run = collections.defaultdict(lambda: {'lines': 0, 'keys': collections.Counter(), 'dup_flag': 0,
                                                'retain': 0, 'qos': collections.Counter(), 'boots': set(), 'devs': set(),
                                                'arrival': []})
    other = collections.Counter()
    first = {}
    for path in a.raw:
        with open(path, encoding='utf-8') as f:
            for line in f:
                rec = json.loads(line)
                try:
                    p = json.loads(rec['payload'])
                    key = (p['run'], p['dev'], p['boot'], p['seq'])
                except (ValueError, KeyError, TypeError):
                    other[rec['topic']] += 1          # status, ack… không phải mẫu dữ liệu
                    continue
                if a.run and p['run'] != a.run:
                    continue
                s = per_run[p['run']]
                s['lines'] += 1
                s['keys'][key] += 1
                s['dup_flag'] += rec['dup']
                s['retain'] += rec['retain']
                s['qos'][rec['qos']] += 1
                s['boots'].add(p['boot'])
                s['devs'].add(p['dev'])
                if key not in first:
                    first[key] = rec
                    s['arrival'].append((rec['t_recv_ms'], p['seq'], rec['t_recv_ms'] - p['ts']))

    for run, s in sorted(per_run.items()):
        uniq = len(s['keys'])
        dups = sum(n - 1 for n in s['keys'].values() if n > 1)
        seqs = sorted(k[3] for k in s['keys'])
        missing = sorted(set(range(1, max(seqs) + 1)) - set(seqs)) if seqs else []
        print(f'== run {run}  dev={sorted(s["devs"])}')
        print(f'   dòng log thô        : {s["lines"]}')
        print(f'   mẫu duy nhất        : {uniq}   (seq lớn nhất {max(seqs) if seqs else "-"})')
        print(f'   bản trùng tới logger: {dups}   (cờ DUP=1: {s["dup_flag"]}, RETAIN=1: {s["retain"]})')
        print(f'   QoS nhận            : {dict(s["qos"])}')
        print(f'   seq bị thiếu        : {len(missing)} {missing[:20]}{" ..." if len(missing) > 20 else ""}')
        arr = sorted(s['arrival'])                       # theo thời điểm tới logger
        inversions, hi = [], 0
        for _, seq, _ in arr:
            if seq < hi:
                inversions.append(seq)
            hi = max(hi, seq)
        print(f'   tới SAI thứ tự      : {len(inversions)} {inversions[:20]}  (mẫu tới sau một seq lớn hơn)')
        lat = sorted(x[2] for x in arr)
        if lat:
            q = lambda p: lat[max(0, min(len(lat) - 1, int(round(p / 100 * len(lat) + 0.5)) - 1))]
            print(f'   độ trễ t_recv−ts (ms): p50 {q(50):.1f}  p95 {q(95):.1f}  max {lat[-1]:.1f}'
                  f'   (chỉ hợp lệ khi đồng hồ đạt mục 6.7)')
        if len(s['boots']) > 1:
            print(f'   !! boot thay đổi giữa lượt {sorted(s["boots"])} -> lượt LỖI (mục 5.1)')
    if other:
        print('== bản tin không phải mẫu dữ liệu:', dict(other))

    if a.dedup_out:
        with open(a.dedup_out, 'w', encoding='utf-8') as f:
            for key, rec in first.items():
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        print(f'đã ghi {len(first)} bản ghi (bản nhận ĐẦU TIÊN của mỗi khóa) -> {a.dedup_out}')


if __name__ == '__main__':
    sys.exit(main())
