# Start BookmarkFlow: sync dependencies, build the frontend if needed, run the server.
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 [-Rebuild] [-NoBrowser] [-Port 8000]
#                                                               [-DataDir DIR] [-BrowserBaseDir DIR]
# -DataDir puts the library somewhere else than the default data\ directory.
# -BrowserBaseDir overrides where browser profiles are looked up (normally %LOCALAPPDATA%).
param(
    [switch]$Rebuild,
    [switch]$NoBrowser,
    [int]$Port = 0,
    [string]$DataDir = "",
    [string]$BrowserBaseDir = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

# Machine-local settings live in uv-local.ps1 at the repo root (git-ignored), for example
#   $env:UV_PROJECT_ENVIRONMENT = "E:\somewhere\bookmarkflow-venv"
#   $env:UV_CACHE_DIR = "E:\somewhere\uv\cache"
$local = Join-Path $root "uv-local.ps1"
if (Test-Path $local) { . $local }

$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { $uv = Join-Path $env:USERPROFILE ".local\bin\uv.exe" }
if (-not (Test-Path $uv)) { throw "uv not found. Install it from https://docs.astral.sh/uv/ and retry." }

if ($Port -gt 0) { $env:BOOKMARKFLOW_PORT = "$Port" }
if ($DataDir) { $env:BOOKMARKFLOW_DATA_DIR = $DataDir }
if ($BrowserBaseDir) { $env:BOOKMARKFLOW_BROWSER_BASE_DIR = $BrowserBaseDir }
$url = if ($Port -gt 0) { "http://127.0.0.1:$Port" } else { "http://127.0.0.1:8000" }

$index = Join-Path $root "frontend\dist\index.html"
if ($Rebuild -or -not (Test-Path $index)) {
    Push-Location (Join-Path $root "frontend")
    try {
        if (-not (Test-Path "node_modules")) {
            npm install
            if ($LASTEXITCODE) { throw "npm install failed" }
        }
        npm run build
        if ($LASTEXITCODE) { throw "frontend build failed" }
    }
    finally { Pop-Location }
}

$browserJob = $null
if (-not $NoBrowser) {
    # Open the browser once the server answers /api/health.
    $browserJob = Start-Job -ArgumentList $url -ScriptBlock {
        param($target)
        for ($i = 0; $i -lt 120; $i++) {
            try {
                Invoke-WebRequest "$target/api/health" -UseBasicParsing -TimeoutSec 1 | Out-Null
                Start-Process $target
                break
            }
            catch { Start-Sleep -Milliseconds 500 }
        }
    }
}

Push-Location (Join-Path $root "backend")
try {
    Write-Host "BookmarkFlow is starting at $url  (Ctrl+C to stop)"
    uv run python -m app
}
finally {
    Pop-Location
    if ($browserJob) {
        Stop-Job $browserJob -ErrorAction SilentlyContinue
        Remove-Job $browserJob -Force -ErrorAction SilentlyContinue
    }
}
