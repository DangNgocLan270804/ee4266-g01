#!/usr/bin/env bash
# EE4266 – Cài đặt PC Gateway (Ubuntu cài thật / USB boot; KHÔNG WSL, KHÔNG máy ảo).
# Làm theo Phụ lục A của đề: hotspot 10.42.0.1 cho ESP32 + NAT, uplink tới Server, chrony.
#
# Cấu hình chuẩn A.1 (cáp Ethernet tới Server):
#   sudo ./setup_gateway.sh eth   <IF_WIFI> <IF_UP> <NHOM> <KENH> <MAT_KHAU_WIFI>
#   ví dụ: sudo ./setup_gateway.sh eth wlp2s0 enp3s0 g03 6 matkhau123
# Cấu hình A.2 (điện thoại USB tethering, IF_UP do điện thoại cấp IP):
#   sudo ./setup_gateway.sh phone <IF_WIFI> -       <NHOM> <KENH> <MAT_KHAU_WIFI>
#
# KENH: kênh Wi-Fi giảng viên phân công cho nhóm (1, 6 hoặc 11).
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Cần chạy bằng sudo"; exit 1; }
MODE="${1:-}"; IF_WIFI="${2:-}"; IF_UP="${3:-}"; GROUP="${4:-}"; CH="${5:-}"; PASS="${6:-}"
if [[ ! "$MODE" =~ ^(eth|phone)$ || -z "$IF_WIFI" || -z "$GROUP" || ! "$CH" =~ ^(1|6|11)$ || ${#PASS} -lt 8 ]]; then
  echo "Dùng: sudo $0 eth|phone <IF_WIFI> <IF_UP|-> <gXX> <1|6|11> <mật khẩu >= 8 ký tự>"
  ip -br link; exit 1
fi

echo "== 1. Gói phần mềm (cần Internet – chạy TRƯỚC khi Wi-Fi biến thành hotspot)"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y network-manager chrony tcpdump ethtool iproute2 iw python3-venv netcat-openbsd

echo "== 2. Hotspot cho ESP32: SSID EE4266-$GROUP, kênh $CH, CỐ ĐỊNH 10.42.0.1/24 (+ DHCP + NAT)"
nmcli con delete hotspot >/dev/null 2>&1 || true
nmcli device wifi hotspot ifname "$IF_WIFI" con-name hotspot ssid "EE4266-$GROUP" \
  password "$PASS" band bg channel "$CH"
nmcli con modify hotspot ipv4.method shared ipv4.addresses 10.42.0.1/24 \
  ipv6.method disabled connection.autoconnect yes
nmcli con up hotspot

if [ "$MODE" = eth ]; then
  echo "== 3. Uplink Ethernet tĩnh 192.168.100.1/24 trên $IF_UP"
  nmcli con delete uplink >/dev/null 2>&1 || true
  nmcli con add type ethernet ifname "$IF_UP" con-name uplink \
    ipv4.method manual ipv4.addresses 192.168.100.1/24 ipv6.method disabled connection.autoconnect yes
  nmcli con up uplink || echo "   (chưa cắm cáp LAN – kết nối uplink sẽ TỰ BẬT khi cắm cáp)"
else
  echo "== 3. Uplink qua điện thoại: cắm cáp USB, bật 'Chia sẻ kết nối qua USB' trên điện thoại"
  echo "   Card usb0/enx… sẽ tự nhận IP do điện thoại cấp. Kiểm tra: ip -br addr; ip route get 192.168.100.2"
fi

echo "== 4. chrony"
CONF=/etc/chrony/chrony.conf
[ -f "$CONF.bak-ee4266" ] || cp "$CONF" "$CONF.bak-ee4266"
sed -i -E 's/^(pool|server|sourcedir) /#ee4266# \1 /' "$CONF"     # không theo nguồn Internet
sed -i '/^# >>> ee4266/,/^# <<< ee4266/d' "$CONF"
if [ "$MODE" = eth ]; then
  # A.1: Gateway là nguồn thời gian cho ESP32 và Server
  printf '%s\n' '# >>> ee4266' 'local stratum 10' 'allow 10.42.0.0/24' 'allow 192.168.100.0/24' '# <<< ee4266' >> "$CONF"
else
  # A.2: Gateway theo Server, vẫn cấp giờ cho ESP32
  printf '%s\n' '# >>> ee4266' 'server 192.168.100.2 iburst' 'allow 10.42.0.0/24' '# <<< ee4266' >> "$CONF"
fi
systemctl restart chrony

echo "== 5. Tường lửa (chỉ khi ufw đang bật)"
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow in on "$IF_WIFI" to any port 123,5683 proto udp       # NTP + CoAP từ ESP32
  ufw allow in on "$IF_WIFI" to any port 67,53 proto udp          # DHCP + DNS của hotspot
  [ "$MODE" = eth ] && ufw allow in on "$IF_UP" to any port 123 proto udp
  # ufw mặc định CHẶN forward -> phải cho phép chuyển tiếp ESP32 -> Server (luồng B)
  ufw route allow in on "$IF_WIFI"
  echo "đã thêm luật ufw"
else
  echo "ufw không bật – bỏ qua"
fi

echo "== 6. Kiểm tra IP forwarding (NetworkManager bật khi dùng ipv4.method shared)"
sysctl net.ipv4.ip_forward

echo
echo "XONG. Bước tiếp: cho ESP32 vào Wi-Fi EE4266-$GROUP rồi chạy ./check_gateway.sh $IF_WIFI ${IF_UP}"
