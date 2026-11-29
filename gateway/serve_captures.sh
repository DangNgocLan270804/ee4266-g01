#!/usr/bin/env bash
# EE4266 – Cho Server tải file pcap từ Gateway qua cáp LAN, không cần USB.
#   ./serve_captures.sh            (chạy trên Gateway, để nguyên cửa sổ)
# Trên Server mở trình duyệt:  http://192.168.100.1:8000   → bấm vào file .pcap để tải
# Xong thì bấm Ctrl+C để tắt.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)/captures"
mkdir -p "$DIR"
if command -v ufw >/dev/null && sudo -n true 2>/dev/null && sudo ufw status | grep -q "Status: active"; then
  sudo ufw allow from 192.168.100.0/24 to any port 8000 proto tcp >/dev/null
fi
echo "Đang chia sẻ $DIR"
echo "Trên Server mở:  http://192.168.100.1:8000   (Ctrl+C để dừng)"
python3 -m http.server 8000 --bind 192.168.100.1 --directory "$DIR"
