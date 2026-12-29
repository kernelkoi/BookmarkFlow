<#
.SYNOPSIS
Run BookmarkFlow quality checks without updating dependencies or touching runtime data.
.DESCRIPTION
Use -Mode Quick, Full, Critical, Release, Risk, or Help. Full can be split with
-Scope Backend or Frontend. Set UV_PROJECT_ENVIRONMENT in the calling shell if
using an external Python 3.12 environment. This script does not source uv-local.ps1.
In Full runs with a frontend scope, the gate also installs the Playwright managed
Chromium and runs the opt-in UI smoke (tests/ui_smoke.py) against the temporary
app; a missing Playwright package, missing browser, browser launch failure, a
failing smoke or a missing Python 3.12 is a hard FAIL, never a silent skip.
.PARAMETER BaseRef
Risk only: also review committed paths since the merge base with this ref.
#>
[CmdletBinding()]
param(
    [ValidateSet('Quick', 'Full', 'Critical', 'Release', 'Risk', 'Help')]
    [string]$Mode = 'Quick',
    [ValidateSet('All', 'Backend', 'Frontend')]
    [string]$Scope = 'All',
    [string]$BaseRef = ''
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'

if ($Mode -eq 'Help') {
    Get-Help $PSCommandPath -Full
    exit 0
}
if (($Mode -in @('Critical', 'Release', 'Risk') -and $Scope -ne 'All') -or
    ($BaseRef -and $Mode -ne 'Risk')) {
    Write-Host '[FAIL] Critical, Release and Risk require All; BaseRef is for Risk only.'
    exit 2
}

$uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$uvPath = if ($uv) { $uv.Source } else { '' }
if ($Mode -eq 'Risk') {
    if (-not $uvPath) {
        Write-Host '[FAIL] Risk requires uv and an installed Python 3.12.'
        exit 2
    }
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $riskArgs = @()
    if ($BaseRef) { $riskArgs = @("--base-ref=$BaseRef") }
    $riskPython = & $uvPath python find --system --no-python-downloads 3.12
    if ($LASTEXITCODE -ne 0 -or -not $riskPython) {
        Write-Host '[FAIL] Cannot locate an installed Python 3.12 for Risk.'
        exit 2
    }
    & $riskPython -I -B -X utf8 (Join-Path $PSScriptRoot 'quality-risk.py') @riskArgs
    $code = $LASTEXITCODE
    $watch.Stop()
    Write-Host ('[RISK] exit={0} ({1:F2}s)' -f $code, $watch.Elapsed.TotalSeconds)
    exit $code
}

$results = New-Object 'System.Collections.Generic.List[object]'
$total = [Diagnostics.Stopwatch]::StartNew()

function Add-Result($Name, $Status, $Seconds, $Detail) {
    $results.Add([pscustomobject]@{ Name = $Name; Status = $Status })
    Write-Host ('[{0}] {1} ({2:F2}s) {3}' -f $Status, $Name, $Seconds, $Detail)
}

function Invoke-Check($Name, $Directory, $Executable, [string[]]$Arguments, $Skip = '') {
    if ($Skip) {
        Add-Result $Name 'SKIP' 0 $Skip
        return $false
    }
    $watch = [Diagnostics.Stopwatch]::StartNew()
    Write-Host ">> $Name"
    try {
        if (-not $Executable) { throw 'Required command not found on PATH.' }
        Push-Location -LiteralPath $Directory
        try {
            & $Executable @Arguments | Out-Host
            $code = $LASTEXITCODE
        }
        finally { Pop-Location }
        $watch.Stop()
        if ($code -ne 0) {
            Add-Result $Name 'FAIL' $watch.Elapsed.TotalSeconds "exit=$code"
            return $false
        }
        Add-Result $Name 'PASS' $watch.Elapsed.TotalSeconds ''
        return $true
    }
    catch {
        Add-Result $Name 'FAIL' $watch.Elapsed.TotalSeconds $_.Exception.Message
        return $false
    }
}

$temp = Join-Path ([IO.Path]::GetTempPath()) ('bookmarkflow-quality-' + [guid]::NewGuid().ToString('N'))
$created = $false
$saved = @{}
$overrides = @{
    BOOKMARKFLOW_DATA_DIR = Join-Path $temp 'data'
    BOOKMARKFLOW_BROWSER_BASE_DIR = Join-Path $temp 'browsers'
    BOOKMARKFLOW_RELEASE_DIST = Join-Path $temp 'dist'
    PYTEST_ADDOPTS = $null
    PYTEST_PLUGINS = $null
    PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
}
$backendSkip = if ($Scope -eq 'Frontend') { 'frontend scope' } else { '' }
$frontendSkip = if ($Scope -eq 'Backend') { 'backend scope' } else { '' }
$venv = if ($env:UV_PROJECT_ENVIRONMENT) { $env:UV_PROJECT_ENVIRONMENT } else { '.venv' }
if (-not [IO.Path]::IsPathRooted($venv)) { $venv = Join-Path $backend $venv }
$python = if ($env:OS -eq 'Windows_NT') { Join-Path $venv 'Scripts/python.exe' } `
    else { Join-Path $venv 'bin/python' }
$node = Get-Command node -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$nodePath = if ($node) { $node.Source } else { '' }
try {
    $null = New-Item -ItemType Directory -Path $temp -ErrorAction Stop
    $created = $true
    $names = @(Get-ChildItem Env: | Where-Object Name -like 'BOOKMARKFLOW_*' | ForEach-Object Name)
    foreach ($key in (@($overrides.Keys) + $names)) {
        if ($saved.ContainsKey($key)) { continue }
        $saved[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $overrides[$key], 'Process')
    }

    $locked = Invoke-Check 'Backend lock' $backend $uvPath @(
        'lock', '--check', '--offline', '--no-python-downloads', '--python', '3.12'
    ) $backendSkip
    # Invoke the installed venv directly. Even uv run --no-sync may create an environment.
    $pythonArgs = @('-I', '-B', '-X', 'utf8')
    $pythonSkip = if ($backendSkip) { $backendSkip } elseif (-not $locked) { 'backend lock failed' }
    $runtime = Invoke-Check 'Backend Python 3.12' $backend $python ($pythonArgs + @(
        '-c', 'import sys; print(sys.version); sys.exit(int(sys.version_info[:2] != (3, 12)))'
    )) $pythonSkip
    if (-not $runtime -and -not $pythonSkip) {
        Write-Host 'Use UV_PROJECT_ENVIRONMENT to select an existing Python 3.12 environment.'
    }
    $pytestSkip = if ($backendSkip) { $backendSkip } elseif (-not $runtime) { 'backend prerequisite failed' }
    $null = Invoke-Check 'Ruff' $backend $python ($pythonArgs + @(
        '-m', 'ruff', 'check', '--no-cache', 'app', 'tests', '../scripts/quality-risk.py'
    )) $pytestSkip
    $pytest = $pythonArgs + @('-m', 'pytest', '-p', 'no:cacheprovider')
    $suite = if ($Mode -eq 'Quick') { @('tests/test_architecture.py', 'tests/test_api_system.py') } else { @('tests') }
    $null = Invoke-Check 'pytest' $backend $python ($pytest + @(
        '--basetemp', (Join-Path $temp 'pytest')
    ) + $suite) $pytestSkip
    $criticalSkip = if ($pytestSkip) { $pytestSkip } elseif ($Mode -notin @('Critical', 'Release')) { 'mode' }
    $null = Invoke-Check 'Critical regressions' $backend $python ($pytest + @(
        '--basetemp', (Join-Path $temp 'critical'), 'tests/test_db.py', 'tests/test_backup.py',
        'tests/test_api_system.py', 'tests/test_history.py', 'tests/test_critical_regressions.py',
        'tests/test_monitor_preview.py', 'tests/test_web_fetcher.py'
    )) $criticalSkip

    # Resolve local binaries directly: never substitute a package from npm cache or global PATH.
    $null = Invoke-Check 'TypeScript' $frontend $nodePath @(
        'node_modules/vue-tsc/bin/vue-tsc.js', '--noEmit'
    ) $frontendSkip
    $frontendTests = @(
        Get-ChildItem -Path (Join-Path $frontend 'tests') -Filter '*.test.mjs' -ErrorAction SilentlyContinue |
            Sort-Object Name |
            ForEach-Object { "tests/$($_.Name)" }
    )
    $null = Invoke-Check 'Frontend tests' $frontend $nodePath (@('--test') + $frontendTests) $frontendSkip
    $buildSkip = if ($frontendSkip) { $frontendSkip } elseif ($Mode -eq 'Quick') { 'mode' }
    $built = Invoke-Check 'Vite build' $frontend $nodePath @(
        'node_modules/vite/bin/vite.js', 'build', '--outDir', $env:BOOKMARKFLOW_RELEASE_DIST, '--emptyOutDir'
    ) $buildSkip
    # UI smoke gate: Full + frontend scope only. Every prerequisite is a hard
    # failure, never a skip: the Playwright package must exist, its managed
    # Chromium must be installed and launch, and the smoke must pass.
    $browserSkip = if ($frontendSkip) { $frontendSkip } elseif ($Mode -ne 'Full') { 'mode' }
    $null = Invoke-Check 'Playwright Chromium' $frontend $nodePath @(
        'node_modules/playwright/cli.js', 'install', 'chromium'
    ) $browserSkip
    $uiSmokeSkip = if ($frontendSkip) { $frontendSkip } elseif ($Mode -ne 'Full') { 'mode' }
    $null = Invoke-Check 'UI smoke' $backend $python ($pythonArgs + @(
        '-m', 'pytest', 'tests/ui_smoke.py', '--basetemp', (Join-Path $temp 'ui-smoke')
    )) $uiSmokeSkip
    $releaseSkip = if ($Mode -ne 'Release') { 'mode' } elseif ($pytestSkip) { $pytestSkip } `
        elseif (-not $built) { 'build failed' }
    $null = Invoke-Check 'Release smoke' $backend $python ($pytest + @(
        '--basetemp', (Join-Path $temp 'release'), 'tests/release_smoke.py'
    )) $releaseSkip
}
catch {
    Add-Result 'Quality runner' 'FAIL' $total.Elapsed.TotalSeconds $_.Exception.Message
}
finally {
    foreach ($key in $saved.Keys) {
        [Environment]::SetEnvironmentVariable($key, $saved[$key], 'Process')
    }
    if ($created) {
        try { Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction Stop }
        catch { Add-Result 'Temporary directory cleanup' 'FAIL' 0 $_.Exception.Message }
    }
}

$failed = @($results | Where-Object Status -eq 'FAIL').Count
$passed = @($results | Where-Object Status -eq 'PASS').Count
$skipped = @($results | Where-Object Status -eq 'SKIP').Count
Write-Host ('{0}/{1}: {2} passed, {3} failed, {4} skipped ({5:F2}s)' -f `
    $Mode, $Scope, $passed, $failed, $skipped, $total.Elapsed.TotalSeconds)
if ($failed -gt 0) { exit 1 }
exit 0
