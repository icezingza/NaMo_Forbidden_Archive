# หยุดเว็บแชท Slow Burn และเซิร์ฟเวอร์โมเดลที่ scripts\windows\start_web.ps1 เป็นผู้เปิด
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$State = Join-Path $Repo 'local\slowburn\web_runtime'

function Stop-Tree([int]$ProcessId) {
  Get-CimInstance Win32_Process -Filter "ParentProcessId=$ProcessId" -ErrorAction SilentlyContinue | ForEach-Object { Stop-Tree $_.ProcessId }
  Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
}

foreach ($name in @('web.pid','llama.pid')) {
  $f = Join-Path $State $name
  if (Test-Path -LiteralPath $f) {
    $procId = 0
    [void][int]::TryParse((Get-Content -LiteralPath $f -Raw).Trim(), [ref]$procId)
    if ($procId -gt 0) { Stop-Tree $procId }
    Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue
  }
}

Get-CimInstance Win32_Process | Where-Object {
  $_.CommandLine -and ($_.CommandLine -like '*local\slowburn\web_app.py*' -or $_.CommandLine -like '*local/slowburn/web_app.py*')
} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Write-Host 'หยุดเว็บแชทแล้ว (เซิร์ฟเวอร์โมเดลที่เปิดไว้ก่อนหน้าโดยไม่ได้เปิดผ่านสคริปต์นี้ จะไม่ถูกปิด)'
