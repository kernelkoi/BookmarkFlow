# Development mode: the backend with auto-reload plus the Vite dev server.
# The UI is served at http://localhost:5173, which proxies /api and /agent to the backend.
#   powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 [-Port 8000]
param(
    [int]$Port = 8000
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

$local = Join-Path $root "uv-local.ps1"
if (Test-Path $local) { . $local }

$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { $uv = Join-Path $env:USERPROFILE ".local\bin\uv.exe" }
if (-not (Test-Path $uv)) { throw "uv not found. Install it from https://docs.astral.sh/uv/ and retry." }
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw "Node.js not found." }

Push-Location (Join-Path $root "frontend")
try {
    if (-not (Test-Path "node_modules")) {
        npm install
        if ($LASTEXITCODE) { throw "npm install failed" }
    }
}
finally { Pop-Location }

$env:BOOKMARKFLOW_PORT = "$Port"
$backend = Start-Process -PassThru -NoNewWindow -FilePath $uv `
    -ArgumentList "run", "python", "-m", "app", "--reload" -WorkingDirectory (Join-Path $root "backend")
Write-Host "Backend: http://127.0.0.1:$Port (auto-reload). It stops when the dev server exits."

Push-Location (Join-Path $root "frontend")
try {
    npm run dev
}
finally {
    Pop-Location
    if ($backend -and -not $backend.HasExited) {
        # uv wraps the Python process, so stop the whole process tree.
        & taskkill /PID $backend.Id /T /F 2>$null | Out-Null
    }
}
