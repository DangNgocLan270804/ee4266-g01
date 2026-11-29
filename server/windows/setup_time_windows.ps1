# EE4266 – Server Windows lấy giờ từ Gateway (chrony 192.168.100.1). Yêu cầu F1 + mục 6.7.
# Chạy trong PowerShell (Admin), SAU KHI đã cắm cáp và ping được 192.168.100.1:
#   powershell -ExecutionPolicy Bypass -File .\setup_time_windows.ps1
#Requires -RunAsAdministrator
param([string]$Ntp = "192.168.100.1")

Write-Host "== 1. Bật dịch vụ Windows Time (w32time), cho tự chạy khi khởi động"
Set-Service w32time -StartupType Automatic
Start-Service w32time -ErrorAction SilentlyContinue

Write-Host "== 2. Chỉ lấy giờ từ Gateway $Ntp (0x8 = chế độ client NTP)"
w32tm /config /manualpeerlist:"$Ntp,0x8" /syncfromflags:manual /reliable:no /update | Out-Host

Write-Host "== 3. Hỏi giờ Gateway mỗi 64 s (mặc định Windows 1024 s, quá thưa cho thí nghiệm)"
$k = "HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\Config"
Set-ItemProperty -Path $k -Name MinPollInterval -Value 6 -Type DWord
Set-ItemProperty -Path $k -Name MaxPollInterval -Value 6 -Type DWord

Restart-Service w32time
Start-Sleep -Seconds 2
Write-Host "== 4. Đồng bộ ngay"
w32tm /resync /force | Out-Host
Start-Sleep -Seconds 3
w32tm /query /status | Out-Host
Write-Host ""
Write-Host "Dòng 'Source:' phải là $Ntp. Nếu là 'Local CMOS Clock' thì chờ 1–2 phút rồi chạy lại: w32tm /resync /force"
