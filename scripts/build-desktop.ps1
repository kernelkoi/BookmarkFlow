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
    if (-not $SkipFrontend) {
        Write-Host '==> Building Vue 3 frontend (frontend/dist)...' -ForegroundColor Cyan
        npm --prefix frontend run build
        if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' }
    }

    if (-not $SkipSidecar -and -not $CheckOnly) {
        Write-Host '==> Checking PyInstaller for Python backend sidecar...' -ForegroundColor Cyan
        $pyinstaller = Get-Command pyinstaller -ErrorAction SilentlyContinue
        if ($null -ne $pyinstaller) {
            $binDir = Join-Path $Root 'desktop\src-tauri\binaries'
            New-Item -ItemType Directory -Force -Path $binDir | Out-Null
            pyinstaller --onefile --noconsole --name bookmarkflow-backend `
                --distpath $binDir `
                (Join-Path $Root 'backend\app\__main__.py')
            if ($LASTEXITCODE -ne 0) { throw 'Sidecar build failed.' }
        } else {
            Write-Warning 'pyinstaller not found on PATH; skipping standalone sidecar binary (desktop app will fall back to uv run --project backend in dev).'
        }
    }

    Push-Location (Join-Path $Root 'desktop\src-tauri')
    try {
        if ($CheckOnly) {
            Write-Host '==> Running cargo check on Tauri 2 desktop crate...' -ForegroundColor Cyan
            cargo check
        } else {
            Write-Host '==> Building Tauri 2 desktop application...' -ForegroundColor Cyan
            $tauriCli = Get-Command cargo-tauri -ErrorAction SilentlyContinue
            if ($null -ne $tauriCli) {
                cargo tauri build
            } else {
                cargo build --release
                Write-Warning 'cargo-tauri CLI not installed (install with: cargo install tauri-cli); built release binary only.'
            }
        }
        if ($LASTEXITCODE -ne 0) { throw 'Rust/Tauri build failed.' }
    } finally {
        Pop-Location
    }
} finally {
    Pop-Location
}
