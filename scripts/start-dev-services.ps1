[CmdletBinding()]
param(
    [switch]$SkipBackend,
    [switch]$SkipWorker,
    [switch]$SkipFrontend
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$backendDir = Join-Path $repoRoot "backend"
$frontendDir = Join-Path $repoRoot "frontend"
$runtimeRoot = Join-Path $env:TEMP "math-agent-dev-services"
$null = New-Item -ItemType Directory -Path $runtimeRoot -Force

function Get-ListeningProcessId {
    param([int]$Port)

    $connection = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -eq $connection) {
        return $null
    }
    return [int]$connection.OwningProcess
}

function Get-ProcessInfo {
    param([int]$ProcessId)

    return Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
}

function Test-ProcessCommandLine {
    param(
        [int]$ProcessId,
        [string]$Pattern
    )

    $processInfo = Get-ProcessInfo -ProcessId $ProcessId
    if ($null -eq $processInfo -or [string]::IsNullOrWhiteSpace($processInfo.CommandLine)) {
        return $false
    }
    return $processInfo.CommandLine -match $Pattern
}

function Find-ExistingProcessByPattern {
    param([string]$Pattern)

    return Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -match $Pattern } |
        Select-Object -First 1
}

function Test-FrontendOwnedByRepo {
    param([string]$FrontendDirectory)

    $escapedDir = [regex]::Escape($FrontendDirectory)
    $nextProcesses = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -and
            $_.CommandLine -match "next" -and
            $_.CommandLine -match $escapedDir
        } |
        Select-Object -First 1

    return $null -ne $nextProcesses
}

function Test-HttpReady {
    param(
        [string]$Url,
        [int]$TimeoutSec = 5
    )

    try {
        $null = Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec $TimeoutSec
        return $true
    }
    catch {
        return $false
    }
}

function Wait-HttpReady {
    param(
        [string]$Url,
        [int]$TimeoutSec = 60
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Test-HttpReady -Url $Url -TimeoutSec 5) {
            return $true
        }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Assert-PortListening {
    param(
        [int]$Port,
        [string]$Name
    )

    $processId = Get-ListeningProcessId -Port $Port
    if ($null -eq $processId) {
        throw "$Name is not listening on port $Port."
    }
    return $processId
}

function Invoke-CheckedCommand {
    param(
        [string]$FilePath,
        [string[]]$ArgumentList,
        [string]$WorkingDirectory,
        [string]$Label
    )

    Push-Location $WorkingDirectory
    try {
        & $FilePath @ArgumentList
        if ($LASTEXITCODE -ne 0) {
            throw ("{0} failed with exit code {1}" -f $Label, $LASTEXITCODE)
        }
    }
    finally {
        Pop-Location
    }
}

function Start-BackgroundProcess {
    param(
        [string]$FilePath,
        [string[]]$ArgumentList,
        [string]$WorkingDirectory,
        [string]$StdoutLog,
        [string]$StderrLog
    )

    return Start-Process `
        -FilePath $FilePath `
        -ArgumentList $ArgumentList `
        -WorkingDirectory $WorkingDirectory `
        -RedirectStandardOutput $StdoutLog `
        -RedirectStandardError $StderrLog `
        -PassThru `
        -WindowStyle Hidden
}

$pythonCommand = (Get-Command python.exe -ErrorAction Stop).Source
$npmCommand = (Get-Command npm.cmd -ErrorAction Stop).Source

$postgresPid = Assert-PortListening -Port 5432 -Name "PostgreSQL"
$redisPid = Assert-PortListening -Port 6379 -Name "Redis"

Write-Host "PostgreSQL ready on 5432 (PID $postgresPid)"
Write-Host "Redis ready on 6379 (PID $redisPid)"

Invoke-CheckedCommand `
    -FilePath $pythonCommand `
    -ArgumentList @("-m", "alembic", "upgrade", "head") `
    -WorkingDirectory $backendDir `
    -Label "Alembic upgrade"

$summary = @()

if (-not $SkipBackend) {
    $backendUrl = "http://127.0.0.1:8000/api/v1/health"
    $backendPid = Get-ListeningProcessId -Port 8000
    if ($null -ne $backendPid) {
        if (-not (Test-ProcessCommandLine -ProcessId $backendPid -Pattern "uvicorn\s+app\.main:app")) {
            throw "Port 8000 is occupied by another process."
        }
        if (-not (Test-HttpReady -Url $backendUrl)) {
            throw "Backend process exists on port 8000 but health check failed."
        }
        $summary += [pscustomobject]@{
            service = "backend"
            status  = "reused"
            pid     = $backendPid
            url     = $backendUrl
            log     = "-"
        }
    }
    else {
        $backendOut = Join-Path $runtimeRoot "backend-stdout.log"
        $backendErr = Join-Path $runtimeRoot "backend-stderr.log"
        $backendProcess = Start-BackgroundProcess `
            -FilePath $pythonCommand `
            -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000") `
            -WorkingDirectory $backendDir `
            -StdoutLog $backendOut `
            -StderrLog $backendErr

        if (-not (Wait-HttpReady -Url $backendUrl -TimeoutSec 60)) {
            throw "Backend startup timed out. Check logs in $runtimeRoot."
        }
        $summary += [pscustomobject]@{
            service = "backend"
            status  = "started"
            pid     = $backendProcess.Id
            url     = $backendUrl
            log     = $backendOut
        }
    }
}

if (-not $SkipWorker) {
    $workerProcess = Find-ExistingProcessByPattern -Pattern "celery\s+-A\s+app\.tasks\.celery_app\s+worker"
    if ($null -ne $workerProcess) {
        $summary += [pscustomobject]@{
            service = "celery"
            status  = "reused"
            pid     = [int]$workerProcess.ProcessId
            url     = "-"
            log     = "-"
        }
    }
    else {
        $workerOut = Join-Path $runtimeRoot "celery-stdout.log"
        $workerErr = Join-Path $runtimeRoot "celery-stderr.log"
        $workerStarted = Start-BackgroundProcess `
            -FilePath $pythonCommand `
            -ArgumentList @("-m", "celery", "-A", "app.tasks.celery_app", "worker", "--loglevel=info", "--pool=solo", "--without-gossip", "--without-mingle", "--without-heartbeat") `
            -WorkingDirectory $backendDir `
            -StdoutLog $workerOut `
            -StderrLog $workerErr
        Start-Sleep -Seconds 3
        if ($workerStarted.HasExited) {
            throw "Celery worker failed to start. Check logs in $runtimeRoot."
        }
        $summary += [pscustomobject]@{
            service = "celery"
            status  = "started"
            pid     = $workerStarted.Id
            url     = "-"
            log     = $workerOut
        }
    }
}

if (-not $SkipFrontend) {
    $frontendUrl = "http://127.0.0.1:3000"
    $frontendPid = Get-ListeningProcessId -Port 3000
    if ($null -ne $frontendPid) {
        if (-not (Test-FrontendOwnedByRepo -FrontendDirectory $frontendDir)) {
            throw "Port 3000 is occupied by another process."
        }
        if (-not (Test-HttpReady -Url $frontendUrl)) {
            throw "Frontend process exists on port 3000 but page check failed."
        }
        $summary += [pscustomobject]@{
            service = "frontend"
            status  = "reused"
            pid     = $frontendPid
            url     = $frontendUrl
            log     = "-"
        }
    }
    else {
        $frontendOut = Join-Path $runtimeRoot "frontend-stdout.log"
        $frontendErr = Join-Path $runtimeRoot "frontend-stderr.log"
        $env:NEXT_PUBLIC_API_BASE_URL = "http://127.0.0.1:8000/api/v1"
        $frontendProcess = Start-BackgroundProcess `
            -FilePath $npmCommand `
            -ArgumentList @("run", "dev", "--", "--hostname", "127.0.0.1", "--port", "3000") `
            -WorkingDirectory $frontendDir `
            -StdoutLog $frontendOut `
            -StderrLog $frontendErr

        if (-not (Wait-HttpReady -Url $frontendUrl -TimeoutSec 90)) {
            throw "Frontend startup timed out. Check logs in $runtimeRoot."
        }
        $summary += [pscustomobject]@{
            service = "frontend"
            status  = "started"
            pid     = $frontendProcess.Id
            url     = $frontendUrl
            log     = $frontendOut
        }
    }
}

$summaryPath = Join-Path $runtimeRoot "service-summary.json"
$summary | ConvertTo-Json -Depth 3 | Set-Content -Encoding UTF8 -LiteralPath $summaryPath

Write-Host ""
Write-Host "Service status:"
$summary | Format-Table -AutoSize
Write-Host ""
Write-Host "Backend:  http://127.0.0.1:8000/api/v1/health"
Write-Host "Frontend: http://127.0.0.1:3000"
Write-Host "Summary:  $summaryPath"
