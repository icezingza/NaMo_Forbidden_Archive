$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Slow = Join-Path $Repo 'local\slowburn'
$State = Join-Path $Slow 'web_runtime'
New-Item -ItemType Directory -Force -Path $State | Out-Null
$Kit = $env:NAMO_LOCAL_KIT
if (-not $Kit) { $Kit = Join-Path $env:USERPROFILE 'namo\namo-local-llm' }
$Port = 8787
if ($env:NAMO_WEB_PORT) { $Port = [int]$env:NAMO_WEB_PORT }

function Test-Health([string]$Url) {
  try {
    $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
    return $r.StatusCode -eq 200
  } catch { return $false }
}

function Test-Web {
  try {
    Invoke-WebRequest -Uri "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 2 | Out-Null
    return $true
  } catch {
    if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { return $true }
    return $false
  }
}

function Find-Python {
  foreach ($c in @(@('py','-3'), @('python',''))) {
    $exe = $c[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    try {
      if ($c[1]) { & $exe $c[1] -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" | Out-Null }
      else { & $exe -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" | Out-Null }
      if ($LASTEXITCODE -eq 0) { return $c }
    } catch {}
  }
  throw 'Python 3.10 or later was not found.'
}

if (-not (Test-Health 'http://127.0.0.1:8082/health')) {
  Write-Host 'Starting model server...'
  $kitStart = Join-Path $Kit 'start_server.bat'
  if (Test-Path -LiteralPath $kitStart) {
    $env:NAMO_NO_PAUSE = '1'
    $p = Start-Process -FilePath "$env:SystemRoot\System32\cmd.exe" -ArgumentList '/d','/c',('"' + $kitStart + '"') -WorkingDirectory $Kit -WindowStyle Minimized -PassThru
  } elseif ($env:NAMO_LLAMA_SERVER -and $env:NAMO_MODEL_PATH) {
    $tpl = Join-Path $PSScriptRoot 'templates\qwen3-nothink.jinja'
    $a = @('-m', ('"' + $env:NAMO_MODEL_PATH + '"'), '--host', '127.0.0.1', '--port', '8082', '-c', '4096', '--jinja')
    if ((Split-Path -Leaf $env:NAMO_MODEL_PATH) -match 'qwen3') { $a += @('--chat-template-file', ('"' + $tpl + '"')) }
    $p = Start-Process -FilePath $env:NAMO_LLAMA_SERVER -ArgumentList $a -WindowStyle Minimized -PassThru
  } else {
    throw "Model kit not found at $Kit, and NAMO_LLAMA_SERVER / NAMO_MODEL_PATH are not set."
  }
  [IO.File]::WriteAllText((Join-Path $State 'llama.pid'), [string]$p.Id)
  $ok = $false
  for ($i=0; $i -lt 180; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Health 'http://127.0.0.1:8082/health') { $ok = $true; break }
  }
  if (-not $ok) { throw 'Model server was not ready within 180 seconds.' }
} else {
  Write-Host 'Model server already running at 127.0.0.1:8082.'
}

if (-not (Test-Web)) {
  $py = Find-Python
  $argList = @()
  if ($py[1]) { $argList += $py[1] }
  $argList += @((Join-Path $Slow 'web_app.py'), '--port', [string]$Port)
  $proc = Start-Process -FilePath $py[0] -ArgumentList $argList -WorkingDirectory $Slow -WindowStyle Minimized -RedirectStandardOutput (Join-Path $State 'web.out.log') -RedirectStandardError (Join-Path $State 'web.err.log') -PassThru
  [IO.File]::WriteAllText((Join-Path $State 'web.pid'), [string]$proc.Id)
  $ok = $false
  for ($i=0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-Web) { $ok = $true; break }
    if ($proc.HasExited) { break }
  }
  if (-not $ok) {
    Get-Content (Join-Path $State 'web.err.log') -ErrorAction SilentlyContinue
    Get-Content (Join-Path $State 'web.out.log') -ErrorAction SilentlyContinue
    throw 'Web chat did not start.'
  }
} else {
  Write-Host 'Web chat already running.'
}

Start-Sleep -Milliseconds 400
Get-Content (Join-Path $State 'web.out.log') -Encoding UTF8 -ErrorAction SilentlyContinue
$tokenPath = Join-Path $Slow 'web_token.txt'
if (Test-Path -LiteralPath $tokenPath) {
  $token = (Get-Content -LiteralPath $tokenPath -Raw -Encoding UTF8).Trim()
  Start-Process ("http://127.0.0.1:$Port/?t=" + $token)
}
