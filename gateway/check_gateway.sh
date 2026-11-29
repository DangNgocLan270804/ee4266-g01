#!/usr/bin/env bash
# EE4266 – Checklist mạng trên Gateway (Phụ lục A, bắt buộc trước M1).
#   ./check_gateway.sh <IF_WIFI> [IF_UP]      (A.2: bỏ trống IF_UP, script tự dò card USB)
IF_WIFI="${1:?Dùng: $0 <IF_WIFI> [IF_UP]}"; IF_UP="${2:-}"
ok()   { printf '  \e[32m[OK]\e[0m   %s\n' "$*"; }
bad()  { printf '  \e[31m[LỖI]\e[0m %s\n' "$*"; }
info() { printf '  ....   %s\n' "$*"; }

if [ -z "$IF_UP" ] || [ "$IF_UP" = "-" ]; then
  IF_UP=$(ip route get 192.168.100.2 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p')
  info "tự dò <IF_UP> = ${IF_UP:-không tìm thấy}"
fi

echo "1. Địa chỉ và route"
ip -4 -br addr | sed 's/^/         /'
ip -4 addr show "$IF_WIFI" | grep -q '10\.42\.0\.1/24' && ok "$IF_WIFI = 10.42.0.1/24" || bad "$IF_WIFI chưa có 10.42.0.1/24 (nmcli con up hotspot)"
R=$(ip route get 192.168.100.2 2>/dev/null)
echo "$R" | grep -q "dev $IF_UP" && ok "đường tới Server đi ra $IF_UP" || bad "đường tới 192.168.100.2 không đi ra $IF_UP: $R"

echo "2. Hotspot, DHCP, NAT"
nmcli -t -f NAME,DEVICE,STATE con show --active | grep -q '^hotspot:' && ok "hotspot đang bật" || bad "hotspot chưa bật"
[ "$(cat /proc/sys/net/ipv4/ip_forward)" = 1 ] && ok "ip_forward = 1" || bad "ip_forward = 0"
LEASE=$(ls /var/lib/NetworkManager/dnsmasq-"$IF_WIFI".leases 2>/dev/null)
if [ -n "$LEASE" ] && [ -s "$LEASE" ]; then ok "ESP32 đã nhận IP:"; sed 's/^/         /' "$LEASE"; else info "chưa thấy thiết bị nào nhận DHCP (ESP32 đã vào Wi-Fi chưa?)"; fi
iw dev "$IF_WIFI" station dump 2>/dev/null | grep -E '^Station|signal:' | sed 's/^/         /'

echo "3. Server"
ping -c 3 -W 1 192.168.100.2 >/dev/null && ok "ping 192.168.100.2" || bad "không ping được 192.168.100.2 (cáp? IP Server?)"
nc -z -w 2 192.168.100.2 1883 && ok "cổng 1883 trên Server mở" || bad "không kết nối được 192.168.100.2:1883 (Mosquitto? firewall?)"

echo "4. chrony"
chronyc -n sources 2>/dev/null | sed 's/^/         /'
chronyc -n clients 2>/dev/null | sed 's/^/         /' || true
info "A.1: Server và ESP32 phải xuất hiện trong 'chronyc clients' (cần sudo nếu không hiện)."

echo "5. Offload (phải TẮT trước khi bắt gói – mục 6.6)"
for IF in "$IF_WIFI" "$IF_UP"; do
  [ -n "$IF" ] || continue
  S=$(ethtool -k "$IF" 2>/dev/null | grep -E '^(generic-receive-offload|generic-segmentation-offload|tcp-segmentation-offload):' | tr '\n' ' ')
  echo "$S" | grep -q ': on' && bad "$IF còn offload bật: $S → chạy ./capture.sh (tự tắt)" || ok "$IF: offload đã tắt"
done
