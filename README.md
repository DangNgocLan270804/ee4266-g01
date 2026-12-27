# EE4266 – Nhóm g01: IoT Gateway CoAP ↔ MQTT

**Mốc hiện tại: M3** – kết quả đo E1–E6 trên ba luồng: A (CoAP qua bridge), B (MQTT trực tiếp), C (lệnh LED).

Báo cáo: [M1](docs/M1-thiet-ke.docx) · [M2](docs/M2-bao-cao.docx) · [M3](docs/M3-bao-cao.docx). Dữ liệu đo: [`experiments/`](experiments/)

## Thành viên

| Họ tên | MSSV | Phụ trách chính |
|---|---|---|
| Đặng Ngọc Lân | 20222318 | Server: Mosquitto, logger, phân tích, tài liệu |
| Nguyễn Anh Tú | 20251003E | Gateway (Linux), firmware ESP32 |

## Cấu trúc repo

```
firmware/MQTT_M1/   firmware luồng B ở mốc M1 (PlatformIO, framework ESP-IDF 6.0.0)
firmware/MQTT_M3/   firmware luồng B dùng để đo E1–E5
firmware/CoAP_M3/   firmware luồng A và C, dùng để đo E1–E6
gateway/            setup_gateway.sh   – hotspot + DHCP + NAT + chrony (chạy một lần)
                    check_gateway.sh   – kiểm tra nhanh trước mỗi buổi đo
                    capture.sh         – tắt offload, bắt gói đồng thời 2 giao diện
                    serve_captures.sh  – cho Server tải pcap qua cáp LAN
                    run_test.py        – chạy một lượt hoặc cả buổi E1–E5 (đồng hồ, bắt gói, netem, tải log)
                    e6_gateway.py      – chạy E6, phần Gateway
                    exp_common.py, coap_exp.py, mqtt_exp.py – phần dùng chung và phần riêng từng luồng
                    test_scripts.py    – tự kiểm tra cấu hình các script
gateway/bridge/     bridge CoAP ↔ MQTT
server/mosquitto/   ee4266.conf        – phần cấu hình nối vào mosquitto.conf
server/logger/      logger.py          – ghi log thô mọi bản tin (F7)
server/windows/     setup_time_windows.ps1, do_lech_dong_ho.ps1, check_server_windows.ps1
server/tools/       e6_server.py       – phát lệnh LED và thu ACK cho E6
                    cmd_sender.py      – gửi lệnh LED ở mốc M2
                    fake_device.py     – thiết bị giả, CHỈ để dò lỗi, không dùng làm số liệu
experiments/        mỗi lượt M3 một thư mục <run>/ (run.json, pcap, log UART, log bridge, log thô, đo đồng hồ)
analysis/           analyze_m3.py      – tính bảng và vẽ đồ thị M3 từ dữ liệu thô
                    summarize_raw.py   – đếm mẫu, thiếu, trùng theo (run, dev, boot, seq)
docs/               tài liệu nộp các mốc
```

## Sơ đồ địa chỉ

| Mạng | Dải | Gateway | Server | ESP32 |
|---|---|---|---|---|
| Đoạn thiết bị (hotspot `Clawnicals`, 2,4 GHz kênh 1; ở M1 là `EE4266-g01`, kênh 6) | 10.42.0.0/24 | `wlo1` 10.42.0.1 | – | DHCP |
| Uplink (cáp LAN, IP tĩnh) | 192.168.100.0/24 | `enp2s0` 192.168.100.1 | "Ethernet 2" 192.168.100.2 | – |

- Gateway làm NAT: broker thấy ESP32 đến từ 192.168.100.1. Server **không có route** về 10.42.0.0/24 và không có default gateway trên card LAN.
- Nguồn giờ: chrony trên Gateway (`local stratum 10`, không theo Internet). Server đồng bộ bằng w32time, ESP32 bằng SNTP, đều về Gateway.

## Phiên bản phần mềm

| Thành phần | Phiên bản |
|---|---|
| ESP-IDF (PlatformIO `framework = espidf`) / esp-mqtt | 6.0.0 / espressif/mqtt 1.1.0 |
| espressif/coap (libcoap) | 4.3.5~8 |
| aiocoap | <phiên bản> |
| Hệ điều hành Gateway | Ubuntu 22.04.5 LTS (kernel 6.8.0-149-generic) |
| Hệ điều hành Server | Windows 11 25H2 (build 26200) |
| Python Gateway / Server | 3.10.12 / 3.12.9 |
| paho-mqtt | 2.2.0 (cả hai máy) |
| Mosquitto (Server, Windows service) | 2.1.4 |
| chrony (Gateway) | 4.2 |
| Wireshark Gateway / Server | 3.6.2 / 4.6.10 |

Lệnh xem: Gateway `lsb_release -d`, `chronyd -v`, `~/ee4266-venv/bin/python --version`, `~/ee4266-venv/bin/pip show aiocoap`; Server `& "C:\Program Files\mosquitto\mosquitto.exe" -h`.

## Chạy lại phân tích M3

Cần Python ≥ 3.8 và matplotlib (`pip install matplotlib`). Chạy trên Windows hay Linux đều được.
```bash
cd analysis
python analyze_m3.py                      # tính lại mọi bảng, vẽ mọi đồ thị vào analysis/ket_qua/
python analyze_m3.py --list-plots         # tên các đồ thị
python analyze_m3.py --plots cdf_E2-L10   # vẽ lại một đồ thị
python analyze_m3.py --only E4            # một thí nghiệm
```

## Chạy lại một lượt đo M3

1. Server: chạy Mosquitto và logger.
   ```powershell
   cd server\logger
   .\.venv\Scripts\python.exe logger.py --group g01 --http-port 8000
   ```
2. ESP32: nạp firmware CoAP cho luồng A và E6, firmware MQTT cho luồng B.
3. Gateway: luồng A và E6 cần bật bridge trước.
   - E1–E5: sửa phần CẤU HÌNH trong `gateway/run_test.py` rồi chạy `python3 run_test.py`.
   - E6: sửa phần CẤU HÌNH trong `gateway/e6_gateway.py` rồi chạy `python3 e6_gateway.py`; khi màn hình báo CHỜ SERVER thì chạy `python e6_server.py` trong `server/tools/` trên Server.
4. Thư mục lượt được ghi vào `experiments/<run>/` trên Gateway.

## Tình trạng dữ liệu M3

- 33 lượt hợp lệ, trong đó 31 lượt thuộc ma trận 69 lượt của đề và 2 lượt B-Q2 đo thêm ở E5 (a).
- Ma trận còn thiếu 38 lượt: E1 10, E2 20, E5 8. Mỗi ô của E1, E2, E5 mới có một lượt, chưa có độ dao động giữa các lần lặp.
- Các lượt không dùng để phân tích: E1-BQ0-r1, E1-ANON-r1, E4-D50-ANON-r1, E4-D50-ACON-r1, E5-B-ACON-r1, E6-L0-r1, E6-L0-r2.

## Chạy lại M1

### 1. Gateway (Linux) – một lần, lúc còn Internet
```bash
cd gateway
sudo ./setup_gateway.sh eth wlo1 enp2s0 g01 6 <MAT_KHAU_HOTSPOT>
./check_gateway.sh wlo1 enp2s0
```

### 2. Server (Windows) – PowerShell Run as administrator
```powershell
Set-NetIPInterface -InterfaceAlias "Ethernet 2" -Dhcp Disabled
New-NetIPAddress   -InterfaceAlias "Ethernet 2" -IPAddress 192.168.100.2 -PrefixLength 24
cd server\windows
powershell -ExecutionPolicy Bypass -File .\setup_time_windows.ps1
powershell -ExecutionPolicy Bypass -File .\check_server_windows.ps1 -Adapter "Ethernet 2"
```
Logger (PowerShell thường, chạy suốt buổi đo):
```powershell
cd server\logger
.\.venv\Scripts\python.exe logger.py --group g01 --out-dir C:\ee4266\logs
```

### 3. Firmware ESP32
Mở `firmware/MQTT_M1` bằng PlatformIO → Build → Upload → Monitor (115200). Khi khởi động: SNTP từ 10.42.0.1, kết nối `mqtt://192.168.100.2:1883`, Client ID `g01-esp32-1`, Clean Session 0, Will `offline` QoS 1 retain.

### 4. Một lượt luồng B
| Bước | Máy | Lệnh |
|---|---|---|
| Đo đồng hồ trước | Server | `powershell -ExecutionPolicy Bypass -File .\do_lech_dong_ho.ps1` |
| Bắt gói | Gateway | `sudo ./capture.sh wlo1 enp2s0 M1-BQ1 90` |
| Chạy | ESP32 | `run M1-BQ1` → `qos 1` → `start 60`, lưu khối `===RUN_BEGIN … ===RUN_END` |
| Đo đồng hồ sau | Server | `do_lech_dong_ho.ps1` |
| Tóm tắt | Server | `.\.venv\Scripts\python.exe ..\..\analysis\summarize_raw.py C:\ee4266\logs\raw_<stamp>.jsonl --run M1-BQ1` |

Lệnh UART khác: `ka 10` (Keep Alive 10 s cho demo LWT, về 30 s sau khi khởi động lại), `show`, `stats`, `report`, `ping`, `stop`.

### 5. Demo LWT
Server: `mosquitto_sub -h 127.0.0.1 -t "ee4266/g01/+/status" -v -F "%U r=%r %t %p"` → ESP32: `ka 10` → rút USB → broker phát `offline` sau khoảng 1,5 × 10 s.

## Kết quả M1

### Luồng B, run `M1-test`, boot 82, 29/11/2026

| Chỉ số | QoS 0 | QoS 1 | QoS 2 |
|---|---|---|---|
| generated / enqueued (ESP32) | 50 / 50 | 50 / 50 | 50 / 50 |
| dropped_src / send_fail (ESP32) | 0 / 0 | 0 / 0 | 0 / 0 |
| send_ok / queue_max (ESP32) | 50 / 1 | 50 / 1 | 50 / 1 |
| PUBLISH dữ liệu: Wi-Fi (wlo1) / uplink (Ethernet 2) | 50 / 50 | 50 / 50 | 50 / 50 |
| Logger: bản ghi thô / mẫu duy nhất | 50 / 50 | 50 / 50 | 50 / 50 |
| Logger: thiếu / trùng / QoS nhận | 0 / 0 / 0 | 0 / 0 / 1 | 0 / 0 / 2 |
| Chờ ack tại ESP32, trung vị / p95 (ms) | – | 17 / 25 (PUBACK) | 29,5 / 38 (PUBCOMP) |

- Không có gói TCP nào phải gửi lại và không có cờ DUP ở cả hai phía Gateway.
- Lúc chạy 3 lượt này, đồng hồ Gateway và ESP32 nhanh 7 giờ so với Server (thấy qua gói NTP trong pcap), nên các lượt chỉ dùng để đếm mẫu, không dùng để tính độ trễ đầu-cuối.
- Lượt QoS 1 dài 100 mẫu (boot 101), chạy sau khi Server đã đồng bộ lại theo Gateway: độ trễ đầu-cuối trung vị 7,5 ms, p95 17,9 ms, 100/100 mẫu (tham khảo, không đo độ lệch đồng hồ trước và sau lượt).

### Mạng, đồng bộ thời gian, Keep Alive / LWT

- Ping Gateway → Server: RTT trung bình 0,79 ms (4/4). Cổng 1883 mở.
- Gói từ ESP32: phía Wi-Fi nguồn 10.42.0.157, TTL 64; phía uplink nguồn 192.168.100.1, TTL 63, tức là đã qua NAT của Gateway.
- Đồng bộ Server–Gateway: RTT_min 0,38 ms, offset 6,71 ms, sai số bảo thủ 6,90 ms ≤ 15 ms.
- Logger: SUBACK cấp QoS 2 cho `ee4266/g01/#` (bắt trên loopback của Server).
- Keep Alive 10 s: PINGREQ mỗi 5,06 s; rút nguồn ESP32 thì broker ngắt sau 15,77 s (≈ 1,5 × 10 s) và phát LWT `offline`. Với Keep Alive 30 s: 45 s (= 1,5 × 30 s).

## Dữ liệu M1

Pcap, run.json và CSV của M1 nằm trong `experiments/gateway/` và `experiments/server/`; log của logger và đo đồng hồ nằm trong `logs/`.

| File | Nội dung |
|---|---|
| `raw_20261129_110515.jsonl` | Log thô của logger, mỗi dòng một lần nhận, ghi **trước mọi bước lọc**: `t_recv_ms`, `t_cb_ms`, `topic`, `qos`, `dup`, `retain`, `mid`, `len`, `payload` |
| `events_20261129_110515.jsonl` | connect (`session_present`), suback (QoS được cấp), disconnect |
| `M1-test_boot82_qos{0,1,2}_run.json` | Cấu hình lượt và bộ đếm nguồn của ESP32 |
| `M1-test_boot82_qos{1,2}.csv` | Mốc thời gian từng mẫu tại ESP32: `seq, t_gen, t_send_start, t_done` |
| `IoT_Gateway.pcapng` | Bắt trên `wlo1` của Gateway (phía Wi-Fi), 3 lượt QoS 0/1/2 |
| `result.pcapng` | Bắt trên "Ethernet 2" của Server (phía uplink), cùng 3 lượt |
| `ka10.pcapng` | Phía Wi-Fi, lượt QoS 1 100 mẫu và Keep Alive 10 s |
| `result(ka).pcapng` | Phía uplink, demo Keep Alive 10 s và LWT |
| `loopback_suback.pcapng` | Loopback của Server: CONNECT/SUBSCRIBE/SUBACK của logger |
| `clock_20261129_104642.txt` | Đo độ lệch đồng hồ Server–Gateway |

Loại trùng chỉ làm ở bước phân tích và ghi ra file riêng (`summarize_raw.py --dedup-out`), không sửa log gốc.

## Nguồn tham khảo

- Đặc tả MQTT 3.1.1 (OASIS); ví dụ ESP-IDF 6.0 `examples/protocols/mqtt/tcp`, `examples/protocols/icmp_echo`.
- Tài liệu paho-mqtt 2.x, Mosquitto 2.0 (`mosquitto.conf`), chrony, tcpdump, NetworkManager (`nmcli`).

## Sử dụng AI

- M1: Claude (Anthropic) hỗ trợ viết script cấu hình Gateway/Server, `logger.py`, `summarize_raw.py`, bổ sung firmware và soạn một phần báo cáo.
- M3: Claude viết script đo, script phân tích, logger, sửa lỗi bridge, viết nháp báo cáo M3 và chụp màn hình Wireshark từ pcap của nhóm.
- Log, pcap và run.json là dữ liệu thô từ hệ thống của nhóm, AI không tạo và không sửa.
