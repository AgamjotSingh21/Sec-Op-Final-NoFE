# One-click: run SecondOpinion on this laptop and share it with a public link.
#
# Usage (from the project folder):
#   powershell -ExecutionPolicy Bypass -File .\start-public.ps1
#
# Keep this window open while people use the link. Press Ctrl+C to stop sharing.

# 'Continue': native tools (pip, npm, ollama) write progress to stderr; failures are checked via exit codes
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Port = 5002
Set-Location $Root

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "`nERROR: $msg" -ForegroundColor Red; Read-Host 'Press Enter to close'; exit 1 }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User')
}
function Test-Url($url) {
    try { Invoke-RestMethod -Uri $url -TimeoutSec 3 -ErrorAction Stop | Out-Null; return $true } catch { return $false }
}

# ---------- 1. Prerequisites ----------
Step 'Checking Node.js, Python and Ollama'
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { Fail 'Node.js not found. Install the LTS version from https://nodejs.org and run this again.' }
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { Fail 'Python not found. Install Python 3.11 or 3.12 from https://python.org and run this again.' }
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) { Fail 'Ollama not found. Install it from https://ollama.com/download and run this again.' }

if (-not (Test-Url 'http://127.0.0.1:11434/api/tags')) {
    Write-Host 'Starting Ollama...'
    Start-Process ollama -ArgumentList 'serve' -WindowStyle Hidden
    $ok = $false
    for ($i = 0; $i -lt 30; $i++) { Start-Sleep 1; if (Test-Url 'http://127.0.0.1:11434/api/tags') { $ok = $true; break } }
    if (-not $ok) { Fail 'Ollama did not start. Open the Ollama app manually and run this again.' }
}
$models = (Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags').models | ForEach-Object { $_.name }
if (-not ($models | Where-Object { $_ -like 'llama3*' })) {
    Step 'Downloading Llama 3 (~4.7 GB, first time only)'
    ollama pull llama3
    if ($LASTEXITCODE -ne 0) { Fail 'Could not download llama3.' }
}

# ---------- 2. Python retrieval + knowledge base (first run only) ----------
$Py = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Py)) {
    Step 'Creating Python environment (first time only)'
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { Fail 'Could not create .venv' }
}
& $Py -c 'import chromadb, sentence_transformers' 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    Step 'Installing Python packages (first time only, a few minutes)'
    & $Py -m pip install -r requirements-deploy.txt
    if ($LASTEXITCODE -ne 0) { Fail 'pip install failed' }
}
if (-not (Test-Path (Join-Path $Root 'chroma_db'))) {
    Step 'Building the knowledge base (first time only, a few minutes)'
    & $Py build_db.py
    if ($LASTEXITCODE -ne 0) { Fail 'build_db.py failed' }
}

# ---------- 3. Dashboard + API ----------
if (-not (Test-Path (Join-Path $Root 'client\dist\index.html'))) {
    Step 'Building the dashboard (first time only)'
    Push-Location client; npm install; npm run build; $code = $LASTEXITCODE; Pop-Location
    if ($code -ne 0) { Fail 'Dashboard build failed' }
}
if (-not (Test-Path (Join-Path $Root 'server\node_modules'))) {
    Step 'Installing API packages (first time only)'
    Push-Location server; npm install; $code = $LASTEXITCODE; Pop-Location
    if ($code -ne 0) { Fail 'npm install failed' }
}

# A fixed random login secret, kept in server\.env (git-ignored) so logins survive restarts
$EnvFile = Join-Path $Root 'server\.env'
if (-not (Test-Path $EnvFile) -or -not (Select-String -Path $EnvFile -Pattern '^JWT_SECRET=' -Quiet)) {
    $secret = -join ((1..64) | ForEach-Object { '{0:x}' -f (Get-Random -Maximum 16) })
    Add-Content -Path $EnvFile -Value "`r`nJWT_SECRET=$secret"
}

# ---------- 4. Start the app in its own window ----------
if (Test-Url "http://localhost:$Port/api/health") {
    Write-Host "`nApp already running on port $Port."
} else {
    Step 'Starting SecondOpinion (opens in a second window - keep it open)'
    Start-Process powershell -ArgumentList '-NoExit', '-Command',
        "`$host.UI.RawUI.WindowTitle = 'SecondOpinion app'; Set-Location '$Root\server'; `$env:PORT = '$Port'; `$env:OLLAMA_TIMEOUT_MS = '900000'; npm start"
    $ok = $false
    for ($i = 0; $i -lt 60; $i++) { Start-Sleep 1; if (Test-Url "http://localhost:$Port/api/health") { $ok = $true; break } }
    if (-not $ok) { Fail 'The app did not start. Check the "SecondOpinion app" window for the error.' }
}
Write-Host "Local:  http://localhost:$Port" -ForegroundColor Green

# ---------- 5. Public link via Cloudflare Tunnel ----------
if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
    Step 'Installing cloudflared (first time only)'
    winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements
    Refresh-Path
    if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
        Fail 'cloudflared installed but not found yet. Close this window and run the script again.'
    }
}

Step 'Creating public link'
$Log = Join-Path $env:TEMP 'secondopinion-tunnel.log'
Remove-Item $Log -ErrorAction SilentlyContinue
$tunnel = Start-Process cloudflared -ArgumentList 'tunnel', '--url', "http://localhost:$Port" `
    -NoNewWindow -PassThru -RedirectStandardError $Log

$url = $null
for ($i = 0; $i -lt 60 -and -not $url; $i++) {
    Start-Sleep 1
    if (Test-Path $Log) {
        $m = Select-String -Path $Log -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' | Select-Object -First 1
        if ($m) { $url = $m.Matches[0].Value }
    }
}
if (-not $url) { Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue; Fail "No link received. See $Log" }

Set-Clipboard -Value $url
Write-Host ''
Write-Host '=================================================================' -ForegroundColor Green
Write-Host "  PUBLIC LINK:  $url" -ForegroundColor Green
Write-Host '  (copied to clipboard - share it with anyone)' -ForegroundColor Green
Write-Host '=================================================================' -ForegroundColor Green
Write-Host 'The link can take ~30 seconds to start working the first time.'
Write-Host 'Keep this window AND the "SecondOpinion app" window open. Ctrl+C here stops sharing.'
Write-Host 'Keep the laptop plugged in and stop it from sleeping (Settings > System > Power).'
Start-Process $url

try { Wait-Process -Id $tunnel.Id } finally { Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue }
