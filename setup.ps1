<#
  setup.ps1 - one self-healing installer for the X Reply & Follow Bot.

  Runs at every launch (see the .bat files). It CHECKS each dependency and
  AUTO-INSTALLS whatever is missing, so a clean machine - or a fresh Windows
  Sandbox - becomes ready on the first run with no manual steps.

  Strategy per tool:
    1. already on PATH / installed  -> skip
    2. winget available             -> install with winget   (host machines)
    3. winget missing/failed        -> download the official installer directly
                                       (Windows Sandbox ships WITHOUT winget)

  Installs: Python 3.12, Node.js LTS, the Python venv + pip packages, the npm
  packages (cloakbrowser/playwright), and the Playwright Chromium browser used
  by the duck.ai capture + the "cloak" action backend.
  (No ffmpeg/yt-dlp - this bot does no video.)

  Safe to run repeatedly: once everything is present it exits in a second.
  Force a full re-check with:  powershell -File setup.ps1 -Force
#>
param([switch]$Force)

$ErrorActionPreference = 'Stop'
$Root  = $PSScriptRoot
$App   = Join-Path $Root 'app'
$Marker = Join-Path $App '.setup_ok'
$Req   = Join-Path $App 'requirements.txt'

function Info($m){ Write-Host "  $m" -ForegroundColor Gray }
function Ok($m)  { Write-Host "  [OK] $m" -ForegroundColor Green }
function Warn($m){ Write-Host "  [!]  $m" -ForegroundColor Yellow }
function Step($m){ Write-Host "`n==> $m" -ForegroundColor Cyan }

function Refresh-Path {
    $m = [Environment]::GetEnvironmentVariable('Path','Machine')
    $u = [Environment]::GetEnvironmentVariable('Path','User')
    $env:Path = (@($m,$u) | Where-Object { $_ }) -join ';'
}
function Have($cmd){ [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function HaveWinget { [bool](Get-Command winget -ErrorAction SilentlyContinue) }

# Honour a proxy if the user set one (e.g. routing through a local proxy without TUN).
# Checks HTTPS_PROXY / HTTP_PROXY / ALL_PROXY (any casing).
function Get-Proxy {
    foreach($n in 'HTTPS_PROXY','HTTP_PROXY','ALL_PROXY','https_proxy','http_proxy','all_proxy'){
        $v = [Environment]::GetEnvironmentVariable($n)
        if($v){ return $v }
    }
    return $null
}
$script:Proxy = Get-Proxy
if($script:Proxy){
    Info "using proxy: $script:Proxy"
    # pip + Invoke-WebRequest read HTTP(S)_PROXY already; npm needs these:
    $env:npm_config_proxy       = $script:Proxy
    $env:npm_config_https_proxy = $script:Proxy
}

function Download($url, $out){
    Info "downloading $([IO.Path]::GetFileName($out)) ..."
    $dir = Split-Path $out -Parent
    if(-not (Test-Path $dir)){ New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $old = $ProgressPreference; $ProgressPreference = 'SilentlyContinue'
    $iwr = @{ Uri = $url; OutFile = $out; UseBasicParsing = $true }
    if($script:Proxy){ $iwr['Proxy'] = $script:Proxy }
    try   { Invoke-WebRequest @iwr }
    finally { $ProgressPreference = $old }
}

function Winget-Try($id){
    if(-not (HaveWinget)){ return $false }
    Info "winget install $id ..."
    try {
        winget install -e --id $id --accept-source-agreements --accept-package-agreements `
            --disable-interactivity 2>&1 | Out-Null
        return $true
    } catch { Warn "winget failed for $id ($_)"; return $false }
}

# --------------------------------------------------------------------------
Write-Host ""
Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  X Reply & Follow Bot - environment setup"  -ForegroundColor Cyan
Write-Host "============================================" -ForegroundColor Cyan
Refresh-Path

# Fast path: everything verified once and the core tools still resolve.
if((Test-Path $Marker) -and -not $Force `
    -and (Have 'node') `
    -and (Test-Path (Join-Path $App '.venv\Scripts\python.exe')) `
    -and (Test-Path (Join-Path $App 'node_modules'))){
    Ok "environment already set up (delete app\.setup_ok or pass -Force to recheck)."
    exit 0
}

# --- 1. Python ------------------------------------------------------------
Step "Python 3.12+"
if((Have 'python') -or (Have 'py')){
    $pcmd = if(Have 'py'){ 'py' } else { 'python' }
    Ok "Python present: $(& $pcmd --version 2>&1)"
} else {
    if(-not (Winget-Try 'Python.Python.3.12')){
        $exe = Join-Path $env:TEMP 'python-3.12.8-amd64.exe'
        Download 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' $exe
        Info "installing Python (per-user, adds to PATH) ..."
        Start-Process $exe -Wait -ArgumentList `
            '/quiet','InstallAllUsers=0','PrependPath=1','Include_pip=1','Include_test=0'
    }
    Refresh-Path
    if((Have 'python') -or (Have 'py')){ Ok "Python installed." } else { throw "Python install failed - install Python 3.12 manually from python.org and re-run." }
}
$PY = if(Have 'py'){ 'py' } else { 'python' }

# --- 2. Node.js -----------------------------------------------------------
Step "Node.js 18+"
if(Have 'node'){
    Ok "Node present: $((node --version) 2>&1)"
} else {
    if(-not (Winget-Try 'OpenJS.NodeJS.LTS')){
        $msi = Join-Path $env:TEMP 'node-lts-x64.msi'
        Download 'https://nodejs.org/dist/v20.18.1/node-v20.18.1-x64.msi' $msi
        Info "installing Node.js ..."
        Start-Process 'msiexec.exe' -Wait -ArgumentList '/i',"`"$msi`"",'/qn','/norestart'
    }
    Refresh-Path
    if(Have 'node'){ Ok "Node installed." } else { Warn "Node not detected yet - close & re-run if a reboot was suggested." }
}

# --- 3. Python venv + packages -------------------------------------------
Step "Python packages (.venv)"
$venvPy = Join-Path $App '.venv\Scripts\python.exe'
if(-not (Test-Path $venvPy)){
    Info "creating virtual environment ..."
    Push-Location $App
    & $PY -m venv .venv
    Pop-Location
}
if(Test-Path $venvPy){
    Info "installing pip packages ..."
    & $venvPy -m pip install --upgrade pip --quiet
    & $venvPy -m pip install -r $Req --quiet
    Ok "Python packages installed."
} else { throw "venv creation failed." }

# --- 4. Node packages + Playwright browser -------------------------------
$nodeOk = $true
if(Have 'node'){
    Step "Node packages + Playwright browser"
    Push-Location $App
    # Make npm survive a flaky proxy: explicit proxy + retries + low concurrency
    # (some local proxies reset too-many parallel HTTPS connections -> ECONNRESET).
    if($script:Proxy){
        cmd /c "npm config set proxy $script:Proxy"       | Out-Null
        cmd /c "npm config set https-proxy $script:Proxy" | Out-Null
    }
    cmd /c "npm config set fetch-retries 5"            | Out-Null
    cmd /c "npm config set fetch-retry-maxtimeout 120000" | Out-Null
    cmd /c "npm config set fetch-timeout 600000"       | Out-Null

    # start from a clean node_modules (a prior aborted install can leave partials)
    if(Test-Path 'node_modules'){
        try { Remove-Item 'node_modules' -Recurse -Force -ErrorAction Stop }
        catch { Warn "couldn't fully clear old node_modules (locked) - npm will reconcile" }
    }
    Info "npm install ..."
    $npmOk = $false
    foreach($attempt in 1..3){
        cmd /c "npm install --no-audit --no-fund --maxsockets 3"
        if($LASTEXITCODE -eq 0){ $npmOk = $true; break }
        Warn "npm install failed (attempt $attempt/3) - retrying ..."
        Start-Sleep -Seconds 4
    }
    if($npmOk){
        Info "playwright install chromium ..."
        cmd /c "node node_modules\playwright\cli.js install chromium"
        if($LASTEXITCODE -ne 0){ cmd /c "node node_modules\playwright-core\cli.js install chromium" }
        if($LASTEXITCODE -eq 0){ Ok "Node packages + browser ready." }
        else { $nodeOk = $false; Warn "playwright browser download failed - re-run install.bat to retry." }
    } else {
        $nodeOk = $false
        Warn "npm install failed after 3 tries (network/proxy) - re-run install.bat to retry."
    }
    Pop-Location
} else {
    $nodeOk = $false
    Warn "skipping npm/playwright - Node not available (cloak backend + duck.ai capture need it)."
}

# --- done -----------------------------------------------------------------
if(-not $nodeOk){
    if(Test-Path $Marker){ Remove-Item $Marker -Force }
    Write-Host ""
    Warn "setup finished with warnings above - some downloads need a retry."
    exit 1
}
Set-Content -Path $Marker -Value (Get-Date -Format o) -Encoding ascii
Write-Host ""
Write-Host "============================================" -ForegroundColor Green
Write-Host "  Setup complete. The bot is ready to run."   -ForegroundColor Green
Write-Host "============================================" -ForegroundColor Green
Write-Host ""
