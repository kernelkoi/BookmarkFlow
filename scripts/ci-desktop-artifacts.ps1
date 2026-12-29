<#
.SYNOPSIS
    CI 门禁：用冻结环境契约启动 PyInstaller sidecar，实测 /api/health 与首页行为，
    并校验 NSIS 打包资源。只使用临时目录与合成数据，绝不触碰真实用户数据或运行目录。

    可本地运行：./scripts/ci-desktop-artifacts.ps1（sidecar 需已构建）。
    非零退出即门禁失败。
#>
[CmdletBinding()]
param(
    [string]$SidecarPath,
    [string]$RepoRoot,
    [int]$HealthTimeoutSeconds = 90,
    [switch]$SkipHomePageCheck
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

# ---------------------------------------------------------------- 冻结 sidecar 实跑
if ($script:Failures.Count -eq 0 -or $PSBoundParameters.ContainsKey('SkipHomePageCheck')) {
    Write-Host '==> 冻结 sidecar 启动与端点实测' -ForegroundColor Cyan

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

        if ($healthOk -and -not $SkipHomePageCheck) {
            # 首页静态页：真实检测冻结 sidecar 是否能提供首页 HTML。
            # 冻结产物 REPO_ROOT=Path(__file__).resolve().parents[2] 解析到 _MEIPASS 父目录，
            # 通常找不到 frontend/dist；若基线如此，此断言如实失败并标注已知未决，不伪造通过。
            $homeOk = $false
            $homeDetail = ''
            try {
                $homeResp = Invoke-WebRequest -UseBasicParsing -TimeoutSec 10 -Uri "http://127.0.0.1:$port/"
                $contentType = ''
                if ($null -ne $homeResp.Headers['Content-Type']) {
                    $contentType = "$($homeResp.Headers['Content-Type'])"
                }
                $body = [string]$homeResp.Content
                $isHtml = $contentType -like 'text/html*' -or $body -match '(?is)<!doctype\s+html|<html[\s>]'
                if ($homeResp.StatusCode -eq 200 -and $isHtml) {
                    $homeOk = $true
                } else {
                    $homeDetail = "状态码=$($homeResp.StatusCode)，Content-Type=$contentType，返回非首页 HTML（疑似 {`"frontend`": `"`not_built`"} 占位 JSON）"
                }
            } catch {
                $homeDetail = "请求首页失败：$($_.Exception.Message)"
            }
            if (-not $homeOk) {
                Assert-Ci '首页 GET / 返回 200 且为 HTML（已知未决边界）' $false ('{0}；实测结论：冻结 sidecar 在基线无法提供首页 HTML（REPO_ROOT/_MEIPASS 找不到 frontend/dist），该项按已知未决断言失败边界处理，不伪造通过；需产品侧单独决策（冻结时打包前端资源）' -f $homeDetail)
            } else {
                Assert-Ci '首页 GET / 返回 200 且为 HTML' $true ''
            }
        }
    } finally {
        # 只停止自己启动的进程，按 PID 精确杀；不 taskkill 整名。
        if ($null -ne $child -and -not $child.HasExited) {
            try { Stop-Process -Id $child.Id -ErrorAction Stop } catch {}
        }
        # 清理本次门禁创建的临时目录（含 stdout/stderr 日志）。
        Remove-Item -LiteralPath $runRoot -Recurse -Force -ErrorAction SilentlyContinue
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
