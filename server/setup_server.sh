#!/usr/bin/env bash
# EE4266 – Cài đặt PC Server (Ubuntu 22.04/24.04): IP tĩnh, Mosquitto, chrony, venv cho logger.
#
# Cấu hình chuẩn A.1 (cáp Ethernet Gateway <-> Server):
#   sudo ./setup_server.sh eth <IF_ETHERNET>
# Cấu hình A.2 (Gateway không có cổng Ethernet, dùng điện thoại USB tethering):
#   sudo ./setup_server.sh phone <IF_WIFI_CUA_SERVER> <SSID_UPLINK> <MAT_KHAU>
#
# Xem tên card mạng:  ip -br link
set -euo pipefail

MODE="${1:-}"
[ "$(id -u)" -eq 0 ] || { echo "Cần chạy bằng sudo"; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
case "$MODE" in
  eth)   IF="${2:?thiếu tên card Ethernet}";;
  phone) IF="${2:?thiếu tên card Wi-Fi của Server}"; SSID="${3:?thiếu SSID, ví dụ EE4266-g03-up}"; PASS="${4:?thiếu mật khẩu (>= 8 ký tự)}";;
  *) echo "Dùng: sudo $0 eth <IF>   hoặc   sudo $0 phone <IF_WIFI> <SSID> <PASS>"; ip -br link; exit 1;;
esac

echo "== 1. Mạng uplink: Server = 192.168.100.2/24 (chế độ $MODE)"
nmcli con delete uplink >/dev/null 2>&1 || true
nmcli con delete uplink-ap >/dev/null 2>&1 || true
if [ "$MODE" = eth ]; then
  nmcli con add type ethernet ifname "$IF" con-name uplink \
    ipv4.method manual ipv4.addresses 192.168.100.2/24 ipv6.method disabled connection.autoconnect yes
  nmcli con up uplink
else
  # Phụ lục A.2: Server phát hotspot uplink, CỐ ĐỊNH 192.168.100.2 (không để mặc định 10.42.0.1)
  nmcli device wifi hotspot ifname "$IF" con-name uplink-ap ssid "$SSID" password "$PASS" band a \
    || nmcli device wifi hotspot ifname "$IF" con-name uplink-ap ssid "$SSID" password "$PASS" band bg
  nmcli con modify uplink-ap ipv4.method shared ipv4.addresses 192.168.100.2/24 connection.autoconnect yes
  nmcli con up uplink-ap
fi

echo "== 2. Cài gói"
apt-get update
apt-get install -y mosquitto mosquitto-clients chrony python3-venv tcpdump

echo "== 3. Mosquitto"
install -m 644 "$HERE/mosquitto/ee4266.conf" /etc/mosquitto/conf.d/ee4266.conf
systemctl enable mosquitto
systemctl restart mosquitto
sleep 1
systemctl --no-pager --lines=5 status mosquitto || true

echo "== 4. chrony"
CONF=/etc/chrony/chrony.conf
[ -f "$CONF.bak-ee4266" ] || cp "$CONF" "$CONF.bak-ee4266"
# Tắt nguồn thời gian Internet để Server chỉ theo đúng nguồn của lab
sed -i -E 's/^(pool|server|sourcedir) /#ee4266# \1 /' "$CONF"
sed -i '/^# >>> ee4266/,/^# <<< ee4266/d' "$CONF"
if [ "$MODE" = eth ]; then
  printf '%s\n' '# >>> ee4266' 'server 192.168.100.1 iburst' '# <<< ee4266' >> "$CONF"
else
  # A.2: đảo chiều – Server là nguồn thời gian, Gateway theo Server
  printf '%s\n' '# >>> ee4266' 'local stratum 10' 'allow 192.168.100.0/24' '# <<< ee4266' >> "$CONF"
fi
systemctl restart chrony

echo "== 5. Tường lửa"
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow 1883/tcp
  ufw allow 123/udp
  echo "đã mở 1883/tcp và 123/udp trên ufw"
else
  echo "ufw không bật – bỏ qua"
fi

echo "== 6. Python venv cho logger"
sudo -u "${SUDO_USER:-root}" python3 -m venv "$HERE/logger/.venv"
sudo -u "${SUDO_USER:-root}" "$HERE/logger/.venv/bin/pip" install -q -r "$HERE/logger/requirements.txt"

echo
echo "XONG. Kiểm tra bằng:  ./check_server.sh"
echo "Chạy logger:         $HERE/logger/.venv/bin/python $HERE/logger/logger.py --group gXX --out-dir ~/ee4266-logs"
