# EE4266 – Đo và LƯU minh chứng độ lệch đồng hồ Server so với Gateway (mục 6.7, đề bắt buộc với Server Windows).
# Chạy trước và sau mỗi lượt thí nghiệm (khi không có netem):
#   powershell -ExecutionPolicy Bypass -File .\do_lech_dong_ho.ps1
# Kết quả lưu ở C:\ee4266\logs\clock\clock_<giờ>.txt  → chép vào thư mục lượt chạy trong experiments/.
param(
  [string]$Ntp = "192.168.100.1",
  [int]$Samples = 10,
  [string]$OutDir = "C:\ee4266\logs\clock"
)
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$f = Join-Path $OutDir ("clock_" + (Get-Date -Format "yyyyMMdd_HHmmss") + ".txt")

"# EE4266 – do lech dong ho Server so voi Gateway $Ntp, luc $(Get-Date -Format o)" | Tee-Object -FilePath $f
w32tm /query /status 2>&1 | Tee-Object -FilePath $f -Append
$lines = w32tm /stripchart /computer:$Ntp /samples:$Samples 2>&1
$lines | Tee-Object -FilePath $f -Append

# Mỗi dòng mẫu có dạng:  10:30:01, d:+00.0005123s o:-00.0012345s  [...]
#   d = thời gian khứ hồi (RTT), o = độ lệch đồng hồ Server so với Gateway
$best = $null
foreach ($l in $lines) {
  if ("$l" -match 'd:([+-]?[\d.,]+)s\s+o:([+-]?[\d.,]+)s') {
    $d = [double]::Parse($Matches[1].Replace(',', '.'), [Globalization.CultureInfo]::InvariantCulture) * 1000
    $o = [double]::Parse($Matches[2].Replace(',', '.'), [Globalization.CultureInfo]::InvariantCulture) * 1000
    if ($null -eq $best -or $d -lt $best.d) { $best = @{ d = $d; o = $o } }
  }
}
if ($null -eq $best) {
  "KHONG doc duoc mau nao – Gateway co tra loi NTP khong? (ping 192.168.100.1, chronyc clients tren Gateway)" | Tee-Object -FilePath $f -Append
  exit 1
}
$err = [math]::Abs($best.o) + $best.d / 2
$sum = "TOM TAT: RTT_min = {0:N2} ms, offset tai RTT_min = {1:N2} ms, sai so bao thu = |offset| + RTT_min/2 = {2:N2} ms" -f $best.d, $best.o, $err
$sum | Tee-Object -FilePath $f -Append
if ($err -le 15) { "=> DAT (<= 15 ms)" | Tee-Object -FilePath $f -Append } else { "=> CHUA DAT (> 15 ms): chay w32tm /resync /force, doi vai phut roi do lai" | Tee-Object -FilePath $f -Append }
Write-Host ""
Write-Host "Da luu: $f"
