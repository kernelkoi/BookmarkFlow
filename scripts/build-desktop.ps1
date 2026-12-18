<#
.SYNOPSIS
    Build BookmarkFlow standalone Windows desktop installer (Tauri 2 + Vue 3 + Python Sidecar).
#>
param(
    [switch]$SkipFrontend,
    [switch]$SkipSidecar,
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
    $uvLocal = Join-Path $Root 'uv-local.ps1'
    if (Test-Path $uvLocal) { . $uvLocal }

    if (-not $SkipFrontend) {
        Write-Host '==> Building Vue 3 frontend (frontend/dist)...' -ForegroundColor Cyan
        npm --prefix frontend run build
        if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' }
    }

    if (-not $SkipSidecar -and -not $CheckOnly) {
        Write-Host '==> Building standalone Python backend sidecar (bookmarkflow-backend.exe)...' -ForegroundColor Cyan
        $binDir = Join-Path $Root 'desktop\src-tauri\binaries'
        $workDir = Join-Path $env:TEMP 'bookmarkflow-pyinstaller-work'
        New-Item -ItemType Directory -Force -Path $binDir | Out-Null
        uv run --project backend --with pyinstaller pyinstaller `
            --onefile --clean `
            --name bookmarkflow-backend `
            --distpath $binDir `
            --workpath $workDir `
            --specpath $workDir `
            --paths (Join-Path $Root 'backend') `
            --collect-submodules uvicorn `
            --collect-submodules fastapi `
            --collect-submodules starlette `
            --collect-submodules mcp.server `
            --collect-submodules mcp.shared `
            --collect-submodules mcp.types `
            --exclude-module mcp.cli `
            --collect-submodules app `
            (Join-Path $Root 'backend\app\__main__.py')
        if ($LASTEXITCODE -ne 0) { throw 'Sidecar build failed.' }
    }

    Push-Location (Join-Path $Root 'desktop\src-tauri')
    try {
        if ($CheckOnly) {
            Write-Host '==> Running cargo check on Tauri 2 desktop crate...' -ForegroundColor Cyan
            cargo check
        } else {
            Write-Host '==> Building Tauri 2 Windows NSIS installer...' -ForegroundColor Cyan
            $sidecarPath = Join-Path $Root 'desktop\src-tauri\binaries\bookmarkflow-backend.exe'
            $extraArgs = @()
            $tempCfg = $null
            if (Test-Path $sidecarPath) {
                $tempCfg = Join-Path $env:TEMP 'bookmarkflow-tauri-resources.json'
                '{"bundle":{"resources":["binaries/bookmarkflow-backend.exe"]}}' | Set-Content -Path $tempCfg -Encoding Ascii
                $extraArgs = @('--config', $tempCfg)
            }
            try {
                $tauriCli = Get-Command cargo-tauri -ErrorAction SilentlyContinue
                if ($null -ne $tauriCli) {
                    cargo tauri build @extraArgs
                } else {
                    npx --yes @tauri-apps/cli@2 build @extraArgs
                }
            } finally {
                if ($null -ne $tempCfg) { Remove-Item -Force -ErrorAction SilentlyContinue $tempCfg }
            }
        }
        if ($LASTEXITCODE -ne 0) { throw 'Rust/Tauri build failed.' }
    } finally {
        Pop-Location
    }
} finally {
    Pop-Location
}
