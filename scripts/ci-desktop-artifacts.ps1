<#
.SYNOPSIS
    CI 门禁：用冻结环境契约启动 PyInstaller sidecar，实测 /api/health，
    校验 NSIS 打包资源与前端静态资源。只使用临时目录与合成数据，绝不触碰
    真实用户数据或运行目录。

    设计说明：桌面前端由 Tauri WebView 直接加载 tauri.conf.json 的
    build.frontendDist（../../frontend/dist），sidecar 独立启动时只负责
    API，因此本脚本不检测 sidecar 的根路径返回。

    可本地运行：./scripts/ci-desktop-artifacts.ps1（sidecar 需已构建）。
    非零退出即门禁失败。
#>
[CmdletBinding()]
param(
    [string]$SidecarPath,
    [string]$RepoRoot,
    [int]$HealthTimeoutSeconds = 90
)

$ErrorActionPreference = 'Stop'

if (-not $RepoRoot) {
    $RepoRoot = Split-Path -Parent $PSScriptRoot
}
if (-not $SidecarPath) {
    $SidecarPath = Join-Path $RepoRoot 'desktop\src-tauri\binaries\bookmarkflow-backend.exe'
}
$TauriConfigPath = Join-Path $RepoRoot 'desktop\src-tauri\tauri.conf.json'

$script:Failures = New-Object System.Collections.Generic.List[string]
function Assert-Ci([string]$Name, [bool]$Condition, [string]$Detail) {
    if ($Condition) {
        Write-Host ("PASS: {0}" -f $Name) -ForegroundColor Green
    } else {
        Write-Host ("FAIL: {0} -- {1}" -f $Name, $Detail) -ForegroundColor Red
        $script:Failures.Add("$Name -- $Detail")
    }
}

Write-Host '==> CI desktop artifacts gate' -ForegroundColor Cyan

# ---------------------------------------------------------------- sidecar 存在
Assert-Ci 'sidecar 产物存在' (Test-Path -LiteralPath $SidecarPath -PathType Leaf) `
    "未找到冻结 sidecar：$SidecarPath（请先用 build-desktop.ps1 同等 PyInstaller 参数构建）"

# ---------------------------------------------------------------- NSIS 资源（JSON 解析）
Write-Host '==> NSIS 资源检查（tauri.conf.json）' -ForegroundColor Cyan
$bundle = $null
try {
    $raw = Get-Content -LiteralPath $TauriConfigPath -Raw -Encoding UTF8
    $config = $raw | ConvertFrom-Json
    $bundle = $config.bundle
} catch {
    Assert-Ci 'tauri.conf.json 可解析' $false "解析失败：$($_.Exception.Message)"
}

if ($null -ne $bundle) {
    Assert-Ci 'bundle.targets 含 nsis' `
        (($bundle.targets -as [string[]]) -contains 'nsis') `
        "targets=$($bundle.targets -join ',')"

    $tauriDir = Split-Path -Parent $TauriConfigPath
    $nsis = $bundle.windows.nsis
    $installerIcon = Join-Path $tauriDir $nsis.installerIcon
    $uninstallerIcon = Join-Path $tauriDir $nsis.uninstallerIcon
    Assert-Ci 'installerIcon 文件存在' (Test-Path -LiteralPath $installerIcon -PathType Leaf) "缺失：$installerIcon"
    Assert-Ci 'uninstallerIcon 文件存在' (Test-Path -LiteralPath $uninstallerIcon -PathType Leaf) "缺失：$uninstallerIcon"

    # 基线检查：webviewInstallMode 不应被新增设置（基线未配置）。
    $hasWebviewInstallMode = $false
    if ($null -ne $bundle.windows.PSObject.Properties['webviewInstallMode']) {
        $hasWebviewInstallMode = $true
    }
    Assert-Ci 'webviewInstallMode 未新增设置（基线一致）' (-not $hasWebviewInstallMode) `
        'tauri.conf.json bundle.windows 新增了 webviewInstallMode，与基线不一致'

    foreach ($icon in $bundle.icon) {
        Assert-Ci ("bundle.icon 存在: {0}" -f $icon) `
            (Test-Path -LiteralPath (Join-Path $tauriDir $icon) -PathType Leaf) "缺失：$icon"
    }
}

# ---------------------------------------------------------------- 前端静态资源
# 桌面前端由 Tauri WebView 直接加载 build.frontendDist，sidecar 只负责 API，
# 故此处校验 Tauri 实际要加载的静态资源本身，而不是 sidecar 根路径内容。
# （backend/main.py 在 REPO_ROOT/frontend/dist 缺失时返回 not_built JSON，
#  那是 sidecar 单独启动的预期行为，不是门禁断言。）
if ($null -ne $config -and $null -ne $config.build) {
    $frontendDist = $config.build.frontendDist
    if ($frontendDist) {
        $frontendDistAbs = [IO.Path]::GetFullPath((Join-Path $tauriDir $frontendDist))
        Write-Host "==> 前端静态资源（Tauri WebView 加载 frontendDist: $frontendDistAbs）" -ForegroundColor Cyan

        Assert-Ci 'frontendDist 目录存在' (Test-Path -LiteralPath $frontendDistAbs -PathType Container) `
            "缺失：$frontendDistAbs（CI job 需先 npm run build 产出 frontend/dist）"

        if (Test-Path -LiteralPath $frontendDistAbs -PathType Container) {
            $indexHtml = Join-Path $frontendDistAbs 'index.html'
            Assert-Ci 'frontendDist 含 index.html' (Test-Path -LiteralPath $indexHtml -PathType Leaf) "缺失：$indexHtml"

            # assets 目录至少含一个构建产物文件（vite 产物 hash 文件名）。
            $assetsDir = Join-Path $frontendDistAbs 'assets'
            $hasAssets = $false
            if (Test-Path -LiteralPath $assetsDir -PathType Container) {
                $assets = @(Get-ChildItem -LiteralPath $assetsDir -File -ErrorAction SilentlyContinue)
                $hasAssets = ($assets.Count -gt 0)
            }
            Assert-Ci 'assets 目录含构建产物文件' $hasAssets "assets 目录缺失或为空：$assetsDir"
        }
    } else {
        Assert-Ci 'build.frontendDist 配置存在' $false 'tauri.conf.json build.frontendDist 为空'
    }
}

# ---------------------------------------------------------------- 冻结 sidecar 实跑
if ($script:Failures.Count -eq 0) {
    Write-Host '==> 冻结 sidecar 启动与端点实测（sidecar 只负责 API；桌面前端由 Tauri WebView 加载 frontendDist，不检测 sidecar 根路径）' -ForegroundColor Cyan

    $runRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('bookmarkflow-ci-{0}' -f [guid]::NewGuid())
    $dataDir = Join-Path $runRoot 'data'
    $browserBaseDir = Join-Path $runRoot 'browser-base'
    New-Item -ItemType Directory -Force -Path $dataDir, $browserBaseDir | Out-Null

    # 空闲回环端口：先绑 0 端口取回实际端口再释放（与桌面壳 pick_loopback_port 同思路）。
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = [int]$listener.LocalEndpoint.Port
    $listener.Stop()

    $child = $null
    $stdoutPath = Join-Path $runRoot 'stdout.log'
    $stderrPath = Join-Path $runRoot 'stderr.log'
    try {
        $env:BOOKMARKFLOW_HOST = '127.0.0.1'
        $env:BOOKMARKFLOW_PORT = "$port"
        $env:BOOKMARKFLOW_DATA_DIR = $dataDir
        # 隔离真实浏览器资料：指向临时目录，浏览器发现不会读到用户资料。
        $env:BOOKMARKFLOW_BROWSER_BASE_DIR = $browserBaseDir
        $env:BOOKMARKFLOW_INSIGHTS_ENABLED = 'true'
        $env:BOOKMARKFLOW_MONITOR_SCHEDULER_ENABLED = 'true'
        # FETCH_PROXY 校验后设/移除；门禁场景移除。
        $env:BOOKMARKFLOW_FETCH_PROXY = $null
        Remove-Item Env:\BOOKMARKFLOW_FETCH_PROXY -ErrorAction SilentlyContinue

        $child = Start-Process -FilePath $SidecarPath `
            -ArgumentList '--host', '127.0.0.1', '--port', "$port" `
            -WorkingDirectory $runRoot -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath

        $deadline = [datetime]::UtcNow.AddSeconds($HealthTimeoutSeconds)
        $healthOk = $false
        while ([datetime]::UtcNow -lt $deadline) {
            if ($child.HasExited) {
                break
            }
            try {
                $resp = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 `
                    -Uri "http://127.0.0.1:$port/api/health"
                if ($resp.StatusCode -eq 200) { $healthOk = $true; break }
            } catch {
                Start-Sleep -Milliseconds 1500
            }
        }
        Assert-Ci '/api/health 返回 200' $healthOk `
            "sidecar 启动后 $HealthTimeoutSeconds 秒内未返回 200（可能已退出，见 stderr.log）"
        # 不检测 sidecar 根路径：桌面前端由 Tauri WebView 直接加载
        # build.frontendDist（../../frontend/dist），sidecar 只负责 API，
        # 其根路径在 frontend/dist 单处缺失时返回与真实产品布局不一致的
        # JSON（REPO_ROOT/_MEIPASS 定位），与桌面端实际行为无关，不作断言。
    } finally {
        # PyInstaller onefile 双进程结构：Start-Process 拉起的是 bootloader
        # 父进程，真正提供服务的同名 bookmarkflow-backend.exe 是其拉起的子进程。
        # 只 Stop 父 PID 会让服务子进程残留、占用 stdout/stderr 日志句柄，
        # 导致下面删除 runRoot 静默失败（临时目录留在 %TEMP%）。
        # 只杀本次脚本按 ParentProcessId 递归收集的 PID 树，绝不按进程名批量杀其他实例。
        if ($null -ne $child) {
            $treePids = New-Object System.Collections.Generic.List[int]
            $treePids.Add([int]$child.Id)
            $pending = New-Object System.Collections.Generic.List[int]
            $pending.Add([int]$child.Id)
            while ($pending.Count -gt 0) {
                $cur = $pending[0]
                $pending.RemoveAt(0)
                try {
                    Get-CimInstance -ClassName Win32_Process -Filter "ParentProcessId=$cur" -ErrorAction SilentlyContinue |
                        ForEach-Object {
                            $treePids.Add([int]$_.ProcessId)
                            $pending.Add([int]$_.ProcessId)
                        }
                } catch {}
            }
            # 后代在前、父进程在后；倒序先停后代再停父进程。
            for ($i = $treePids.Count - 1; $i -ge 0; $i--) {
                $treePid = $treePids[$i]
                if ($null -ne (Get-Process -Id $treePid -ErrorAction SilentlyContinue)) {
                    try { Stop-Process -Id $treePid -ErrorAction Stop } catch {}
                }
            }
            # 轮询确认整棵 PID 树都已退出（最多 10 秒），不依赖 Stop-Process 单次结果。
            $killDeadline = [datetime]::UtcNow.AddSeconds(10)
            while ([datetime]::UtcNow -lt $killDeadline) {
                $alive = @($treePids | Where-Object { $null -ne (Get-Process -Id $_ -ErrorAction SilentlyContinue) })
                if ($alive.Count -eq 0) { break }
                Start-Sleep -Milliseconds 200
            }
            $stillAlive = @($treePids | Where-Object { $null -ne (Get-Process -Id $_ -ErrorAction SilentlyContinue) })
            if ($stillAlive.Count -gt 0) {
                Write-Host ("WARN: 本次脚本启动的进程树仍有 PID 未退出：{0}" -f ($stillAlive -join ', ')) -ForegroundColor Yellow
                $script:Failures.Add("进程树未完全退出：$($stillAlive -join ', ')")
            }
        }
        # 进程树确认退出后再删临时目录；删除后检查是否仍存在，失败明确上报并重试一次。
        $cleanupOk = $true
        if (Test-Path -LiteralPath $runRoot) {
            try {
                Remove-Item -LiteralPath $runRoot -Recurse -Force -ErrorAction Stop
            } catch {
                $cleanupOk = $false
            }
            if (-not $cleanupOk -and (Test-Path -LiteralPath $runRoot)) {
                try {
                    Remove-Item -LiteralPath $runRoot -Recurse -Force -ErrorAction Stop
                    $cleanupOk = $true
                } catch {
                    $cleanupOk = $false
                }
            }
        }
        if (-not $cleanupOk -and (Test-Path -LiteralPath $runRoot)) {
            Write-Host ("FAIL: 临时目录删除失败：{0}（进程树可能仍有残留占用句柄）" -f $runRoot) -ForegroundColor Red
            $script:Failures.Add("临时目录删除失败：$runRoot")
        }
        Remove-Item Env:\BOOKMARKFLOW_HOST, Env:\BOOKMARKFLOW_PORT, Env:\BOOKMARKFLOW_DATA_DIR, `
            Env:\BOOKMARKFLOW_BROWSER_BASE_DIR, Env:\BOOKMARKFLOW_INSIGHTS_ENABLED, `
            Env:\BOOKMARKFLOW_MONITOR_SCHEDULER_ENABLED -ErrorAction SilentlyContinue
    }
}

# ---------------------------------------------------------------- 汇总
Write-Host ''
if ($script:Failures.Count -gt 0) {
    Write-Host ('CI 桌面产物门禁失败，共 {0} 项：' -f $script:Failures.Count) -ForegroundColor Red
    $script:Failures | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
    exit 1
}
Write-Host 'CI 桌面产物门禁全部通过。' -ForegroundColor Green
exit 0
