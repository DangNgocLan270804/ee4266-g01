#!/usr/bin/env bash
# EE4266 – Bắt gói đồng thời trên 2 giao diện của Gateway (cùng một đồng hồ).
#   sudo ./capture.sh <IF_WIFI> <IF_UP> <tên_lần_bắt> [số_giây]
# Ví dụ: sudo ./capture.sh wlp2s0 enp3s0 m1_mqtt_qos 120
# Kết quả: captures/<tên>_wifi.pcap và captures/<tên>_up.pcap (mở bằng Wireshark).
# Không ghi số giây thì bắt tới khi bấm Ctrl+C.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Cần chạy bằng sudo"; exit 1; }
IF_WIFI="${1:?}"; IF_UP="${2:?}"; NAME="${3:?}"; DUR="${4:-}"
OUT="$(cd "$(dirname "$0")" && pwd)/captures"
mkdir -p "$OUT"

# Mục 6.6: tắt offload để pcap thấy đúng từng gói như trên dây (không bị gộp/tách bởi card mạng).
for IF in "$IF_WIFI" "$IF_UP"; do
  for feat in gro gso tso; do
    ethtool -K "$IF" "$feat" off 2>/dev/null || echo "  ($IF không cho đổi $feat – bỏ qua)"
  done
done

# Chỉ bắt lưu lượng của dự án: MQTT 1883, CoAP 5683, NTP 123, ICMP, ARP, DHCP.
FILTER='tcp port 1883 or udp port 5683 or udp port 123 or icmp or arp or udp port 67 or udp port 68'
ARGS=(-n -s 0 -U --time-stamp-precision=micro)

tcpdump "${ARGS[@]}" -i "$IF_WIFI" -w "$OUT/${NAME}_wifi.pcap" "$FILTER" &
P1=$!
tcpdump "${ARGS[@]}" -i "$IF_UP"   -w "$OUT/${NAME}_up.pcap"   "$FILTER" &
P2=$!
cleanup() {
  trap - EXIT INT TERM
  kill -TERM "$P1" "$P2" 2>/dev/null || true   # tcpdump ghi nốt bộ đệm rồi thoát
  wait "$P1" "$P2" 2>/dev/null || true
  echo; ls -la "$OUT/${NAME}_wifi.pcap" "$OUT/${NAME}_up.pcap"
}
trap cleanup EXIT INT TERM

if [ -n "$DUR" ]; then sleep "$DUR"; else echo "Đang bắt gói… bấm Ctrl+C để dừng"; wait "$P1" "$P2" || true; fi
