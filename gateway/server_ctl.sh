#!/usr/bin/env bash
# EE4266 – Gateway điều khiển logger trên Server cho từng lượt chạy (M2, F8).
# Script chạy lượt E1 gọi:
#   ./server_ctl.sh start E1-ACON-r1          # logger mở file riêng + đo đồng hồ TRƯỚC, chờ "ready"
#   ... warm-up, chạy 200 mẫu, drain ...
#   ./server_ctl.sh stop  E1-ACON-r1          # logger đo đồng hồ SAU + đóng file, chờ "done"
#   ./server_ctl.sh fetch E1-ACON-r1 runs/E1-ACON-r1/server   # tải file từ Server về thư mục lượt
# Cần: sudo apt install -y mosquitto-clients curl
# Biến môi trường (tùy chọn): SERVER=192.168.100.2 GROUP=g01 HTTP_PORT=8000 TIMEOUT=90
set -euo pipefail
SERVER=${SERVER:-192.168.100.2}
GROUP=${GROUP:-g01}
HTTP_PORT=${HTTP_PORT:-8000}
TIMEOUT=${TIMEOUT:-90}
T="ee4266/$GROUP/ctl/run"

usage() { echo "Dung: $0 start|stop <run>   |   $0 fetch <run> <thu_muc_dich>"; exit 2; }
[ $# -ge 2 ] || usage
ACT=$1; RUN=$2

case "$ACT" in
  start|stop)
    tmp=$(mktemp)
    # Subscribe ack TRƯỚC rồi mới publish lệnh, để không lỡ ack.
    mosquitto_sub -h "$SERVER" -t "$T/ack" -q 1 -W "$TIMEOUT" > "$tmp" 2>/dev/null &
    SUB=$!
    sleep 1
    mosquitto_pub -h "$SERVER" -t "$T" -q 1 -m "{\"run\":\"$RUN\",\"action\":\"$ACT\"}"
    pat="\"run\": \"$RUN\", \"action\": \"$ACT\""
    while kill -0 "$SUB" 2>/dev/null && ! grep -qF "$pat" "$tmp"; do sleep 0.5; done
    kill "$SUB" 2>/dev/null || true
    line=$(grep -F "$pat" "$tmp" || true)
    rm -f "$tmp"
    if [ -z "$line" ]; then
      echo "LOI: khong nhan duoc ack '$ACT' tu logger trong ${TIMEOUT}s (logger co dang chay? broker $SERVER?)" >&2
      exit 1
    fi
    echo "$line"
    if echo "$line" | grep -q '"state": "error"'; then exit 1; fi
    if echo "$line" | grep -q '"ok": false'; then
      echo "CANH BAO: do lech dong ho Server–Gateway CHUA DAT (> 15 ms) -> luot nay khong hop le (muc 6.7)" >&2
      exit 3
    fi
    ;;
  fetch)
    [ $# -eq 3 ] || usage
    DEST=$3
    mkdir -p "$DEST"
    for f in raw.jsonl wire.jsonl events.jsonl clock_before.txt clock_after.txt server_side.json; do
      if curl -fsS -o "$DEST/logger_$f" "http://$SERVER:$HTTP_PORT/$RUN/$f"; then
        echo "da tai $DEST/logger_$f"
      else
        echo "LOI: khong tai duoc $RUN/$f" >&2; exit 1
      fi
    done
    ;;
  *) usage ;;
esac
