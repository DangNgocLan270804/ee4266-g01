#!/usr/bin/env bash
# EE4266 – Kiểm tra nhanh PC Server trước M1. Chạy: ./check_server.sh
ok()   { printf '  \e[32m[OK]\e[0m   %s\n' "$*"; }
bad()  { printf '  \e[31m[LỖI]\e[0m %s\n' "$*"; }
info() { printf '  ....   %s\n' "$*"; }

echo "1. Địa chỉ IP"
if ip -4 -br addr | grep -q '192\.168\.100\.2/24'; then ok "có 192.168.100.2/24"; else bad "chưa có 192.168.100.2/24"; fi
ip -4 -br addr | sed 's/^/         /'

echo "2. Mosquitto"
if systemctl is-active --quiet mosquitto; then ok "mosquitto đang chạy ($(mosquitto -h 2>/dev/null | head -1))"; else bad "mosquitto không chạy: sudo journalctl -u mosquitto -n 30"; fi
if ss -ltn | grep -qE '0\.0\.0\.0:1883|\*:1883'; then ok "đang nghe 0.0.0.0:1883"; else bad "không nghe trên 0.0.0.0:1883 (kiểm tra /etc/mosquitto/conf.d/ee4266.conf)"; fi

echo "3. Thử publish/subscribe qua 192.168.100.2"
T="ee4266/selftest/$$"
( mosquitto_sub -h 192.168.100.2 -t "$T" -C 1 -W 3 > /tmp/ee4266_selftest 2>&1 & )
sleep 0.5
mosquitto_pub -h 192.168.100.2 -t "$T" -m "ping-$$" -q 1 2>/dev/null
sleep 1
if grep -q "ping-$$" /tmp/ee4266_selftest 2>/dev/null; then ok "nhận lại được bản tin thử"; else bad "không nhận lại bản tin thử (firewall? listener?)"; fi

echo "4. chrony"
if chronyc -n sources 2>/dev/null | grep -qE '^\^\* *192\.168\.100\.1'; then
  ok "đang đồng bộ theo Gateway 192.168.100.1 (dấu ^*)"
elif chronyc -n tracking 2>/dev/null | grep -q 'Reference ID.*7F7F0101\|LOCAL'; then
  info "Server đang là nguồn thời gian cục bộ (đúng nếu dùng Phụ lục A.2)"
else
  bad "chưa thấy ^* 192.168.100.1 – Gateway đã chạy chrony chưa?"
fi
chronyc -n sources 2>/dev/null | sed 's/^/         /'
chronyc tracking 2>/dev/null | grep -E 'Reference|System time|Last offset|RMS offset' | sed 's/^/         /'

echo "5. Tường lửa"
if grep -qs '^ENABLED=yes' /etc/ufw/ufw.conf; then
  info "ufw đang BẬT – xem luật bằng: sudo ufw status (phải có 1883/tcp và 123/udp)"
else
  info "ufw không bật"
fi
