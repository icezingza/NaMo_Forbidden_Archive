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

Write-Host 'Stopped web chat. A model server that was already running before this script started is left running.'
