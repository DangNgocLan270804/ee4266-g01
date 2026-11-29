# EE4266 – Kiểm tra nhanh Server Windows trước M1. Chạy trong PowerShell (Admin):
#   powershell -ExecutionPolicy Bypass -File .\check_server_windows.ps1 -Adapter "Ethernet"
param([string]$Adapter = "Ethernet")
function OK($m)   { Write-Host "  [OK]   $m" -ForegroundColor Green }
function BAD($m)  { Write-Host "  [LOI]  $m" -ForegroundColor Red }
function INFO($m) { Write-Host "  ....   $m" }

Write-Host "1. IP tinh tren card '$Adapter'"
$nic = Get-NetAdapter -Name $Adapter -ErrorAction SilentlyContinue
if (-not $nic) { BAD "Khong co card ten '$Adapter' – xem ten dung bang: Get-NetAdapter" }
else {
  INFO "Trang thai card: $($nic.Status)  (phai la Up khi da cam cap)"
  $ips = (Get-NetIPAddress -InterfaceAlias $Adapter -AddressFamily IPv4 -ErrorAction SilentlyContinue).IPAddress
  if ($ips -contains "192.168.100.2") { OK "co 192.168.100.2" } else { BAD "chua co 192.168.100.2 (dang co: $ips)" }
}

Write-Host "2. Mosquitto"
$svc = Get-Service mosquitto -ErrorAction SilentlyContinue
if ($svc -and $svc.Status -eq 'Running') { OK "dich vu mosquitto dang chay" } else { BAD "mosquitto KHONG chay: Start-Service mosquitto" }
$lis = Get-NetTCPConnection -LocalPort 1883 -State Listen -ErrorAction SilentlyContinue
if ($lis | Where-Object { $_.LocalAddress -eq '0.0.0.0' }) { OK "dang nghe 0.0.0.0:1883" } else { BAD "khong nghe 0.0.0.0:1883 (kiem tra 'listener 1883 0.0.0.0' trong mosquitto.conf)" }

Write-Host "3. Firewall"
foreach ($n in "EE4266 MQTT", "EE4266 ping") {
  $r = Get-NetFirewallRule -DisplayName $n -ErrorAction SilentlyContinue
  if ($r | Where-Object { "$($_.Enabled)" -eq 'True' }) { OK "co luat '$n'" } else { BAD "thieu luat '$n'" }
}

Write-Host "4. Gateway 192.168.100.1"
if (Test-Connection 192.168.100.1 -Count 2 -Quiet) { OK "ping duoc Gateway" } else { BAD "khong ping duoc 192.168.100.1 (cap? IP Gateway?)" }

Write-Host "5. Dong ho"
$src = (w32tm /query /source 2>&1 | Out-String).Trim()
if ($src -like "192.168.100.1*") { OK "w32time lay gio tu $src" } else { BAD "nguon gio dang la '$src' – chay setup_time_windows.ps1" }
