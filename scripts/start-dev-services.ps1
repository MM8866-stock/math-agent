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
$runsRoot = Join-Path $runtimeRoot "runs"
$null = New-Item -ItemType Directory -Path $runsRoot -Force
$runId = "{0}-pid{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $PID
$runRoot = Join-Path $runsRoot $runId
$null = New-Item -ItemType Directory -Path $runRoot -Force
$eventLogPath = Join-Path $runtimeRoot "service-events.jsonl"

function Add-ServiceEvent {
    param(
        [string]$Service,
        [string]$Action,
        [hashtable]$Data = @{}
    )

    $payload = [ordered]@{
        timestamp = (Get-Date).ToUniversalTime().ToString("o")
        run_id    = $runId
        service   = $Service
        action    = $Action
    }
    foreach ($key in $Data.Keys) {
        $payload[$key] = $Data[$key]
    }
    $payload | ConvertTo-Json -Depth 8 -Compress | Add-Content -Encoding UTF8 -LiteralPath $eventLogPath
}

function Get-ServiceStatePath {
    param([string]$Service)

    return Join-Path $runtimeRoot ("{0}-state.json" -f $Service)
}

function Read-ServiceState {
    param([string]$Service)

    $statePath = Get-ServiceStatePath -Service $Service
    if (-not (Test-Path -LiteralPath $statePath)) {
        return $null
    }
    try {
        return Get-Content -LiteralPath $statePath -Encoding UTF8 -Raw | ConvertFrom-Json
    }
    catch {
        return $null
    }
}

function Get-StateValue {
    param(
        [object]$State,
        [string]$Name
    )

    if ($null -eq $State) {
        return $null
    }
    $property = $State.PSObject.Properties[$Name]
    if ($null -eq $property) {
        return $null
    }
    return $property.Value
}

function Save-ServiceState {
    param(
        [string]$Service,
        [hashtable]$State
    )

    $statePath = Get-ServiceStatePath -Service $Service
    $State | ConvertTo-Json -Depth 8 | Set-Content -Encoding UTF8 -LiteralPath $statePath
}

function New-ServiceLogPath {
    param(
        [string]$Service,
        [string]$Stream
    )

    return Join-Path $runRoot ("{0}-{1}.log" -f $Service, $Stream)
}

function Join-CommandLine {
    param(
        [string]$FilePath,
        [string[]]$ArgumentList
    )

    return (@($FilePath) + $ArgumentList) -join " "
}

function Get-ManagedServiceLogs {
    param(
        [string]$Service,
        [int]$ProcessId
    )

    $state = Read-ServiceState -Service $Service
    $statePid = Get-StateValue -State $state -Name "pid"
    if ($null -ne $statePid -and [int]$statePid -eq $ProcessId) {
        return [pscustomobject]@{
            stdout_log = Get-StateValue -State $state -Name "stdout_log"
            stderr_log = Get-StateValue -State $state -Name "stderr_log"
            app_log    = Get-StateValue -State $state -Name "app_log"
            note       = "reused managed process; logs restored from service state"
        }
    }
    return [pscustomobject]@{
        stdout_log = $null
        stderr_log = $null
        app_log    = $null
        note       = "reused process was not started by this script state; historical stdout/stderr cannot be captured"
    }
}

function New-ServiceSummaryItem {
    param(
        [string]$Service,
        [string]$Status,
        [int]$ProcessId,
        [string]$Url,
        [string]$StdoutLog,
        [string]$StderrLog,
        [string]$AppLog,
        [string]$CommandLine,
        [string]$LogNote
    )

    $primaryLog = $AppLog
    if ([string]::IsNullOrWhiteSpace($primaryLog)) {
        $primaryLog = $StdoutLog
    }
    if ([string]::IsNullOrWhiteSpace($primaryLog)) {
        $primaryLog = $StderrLog
    }
    if ([string]::IsNullOrWhiteSpace($primaryLog)) {
        $primaryLog = "-"
    }

    return [pscustomobject]@{
        service      = $Service
        status       = $Status
        pid          = $ProcessId
        url          = $Url
        log          = $primaryLog
        app_log      = $AppLog
        stdout_log   = $StdoutLog
        stderr_log   = $StderrLog
        event_log    = $eventLogPath
        run_id       = $runId
        run_dir      = $runRoot
        command_line = $CommandLine
        log_note     = $LogNote
    }
}

Add-ServiceEvent -Service "system" -Action "run_started" -Data @{
    repo_root = $repoRoot
    run_dir   = $runRoot
}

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
        $processInfo = Get-ProcessInfo -ProcessId $backendPid
        $backendCommandLine = ""
        if ($null -ne $processInfo) {
            $backendCommandLine = $processInfo.CommandLine
        }
        $managedLogs = Get-ManagedServiceLogs -Service "backend" -ProcessId $backendPid
        $summary += New-ServiceSummaryItem `
            -Service "backend" `
            -Status "reused" `
            -ProcessId $backendPid `
            -Url $backendUrl `
            -StdoutLog $managedLogs.stdout_log `
            -StderrLog $managedLogs.stderr_log `
            -AppLog $managedLogs.app_log `
            -CommandLine $backendCommandLine `
            -LogNote $managedLogs.note
        Add-ServiceEvent -Service "backend" -Action "reused" -Data @{
            pid          = $backendPid
            url          = $backendUrl
            app_log      = $managedLogs.app_log
            stdout_log   = $managedLogs.stdout_log
            stderr_log   = $managedLogs.stderr_log
            command_line = $backendCommandLine
            log_note     = $managedLogs.note
        }
    }
    else {
        $backendOut = New-ServiceLogPath -Service "backend" -Stream "stdout"
        $backendErr = New-ServiceLogPath -Service "backend" -Stream "stderr"
        $backendArgs = @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--log-level", "info")
        $backendCommandLine = Join-CommandLine -FilePath $pythonCommand -ArgumentList $backendArgs
        $backendProcess = Start-BackgroundProcess `
            -FilePath $pythonCommand `
            -ArgumentList $backendArgs `
            -WorkingDirectory $backendDir `
            -StdoutLog $backendOut `
            -StderrLog $backendErr

        if (-not (Wait-HttpReady -Url $backendUrl -TimeoutSec 60)) {
            throw "Backend startup timed out. Check logs in $runtimeRoot."
        }
        Save-ServiceState -Service "backend" -State @{
            pid          = $backendProcess.Id
            stdout_log   = $backendOut
            stderr_log   = $backendErr
            run_id       = $runId
            run_dir      = $runRoot
            command_line = $backendCommandLine
            started_at   = (Get-Date).ToUniversalTime().ToString("o")
        }
        $summary += New-ServiceSummaryItem `
            -Service "backend" `
            -Status "started" `
            -ProcessId $backendProcess.Id `
            -Url $backendUrl `
            -StdoutLog $backendOut `
            -StderrLog $backendErr `
            -AppLog $null `
            -CommandLine $backendCommandLine `
            -LogNote "started by script; stdout/stderr are persisted"
        Add-ServiceEvent -Service "backend" -Action "started" -Data @{
            pid          = $backendProcess.Id
            url          = $backendUrl
            stdout_log   = $backendOut
            stderr_log   = $backendErr
            command_line = $backendCommandLine
        }
    }
}

if (-not $SkipWorker) {
    $workerProcess = Find-ExistingProcessByPattern -Pattern "celery\s+-A\s+app\.tasks\.celery_app\s+worker"
    if ($null -ne $workerProcess) {
        $workerPid = [int]$workerProcess.ProcessId
        $managedLogs = Get-ManagedServiceLogs -Service "celery" -ProcessId $workerPid
        $summary += New-ServiceSummaryItem `
            -Service "celery" `
            -Status "reused" `
            -ProcessId $workerPid `
            -Url "-" `
            -StdoutLog $managedLogs.stdout_log `
            -StderrLog $managedLogs.stderr_log `
            -AppLog $managedLogs.app_log `
            -CommandLine $workerProcess.CommandLine `
            -LogNote $managedLogs.note
        Add-ServiceEvent -Service "celery" -Action "reused" -Data @{
            pid          = $workerPid
            app_log      = $managedLogs.app_log
            stdout_log   = $managedLogs.stdout_log
            stderr_log   = $managedLogs.stderr_log
            command_line = $workerProcess.CommandLine
            log_note     = $managedLogs.note
        }
    }
    else {
        $workerOut = New-ServiceLogPath -Service "celery" -Stream "stdout"
        $workerErr = New-ServiceLogPath -Service "celery" -Stream "stderr"
        $workerAppLog = New-ServiceLogPath -Service "celery" -Stream "app"
        $workerArgs = @(
            "-m", "celery",
            "-A", "app.tasks.celery_app",
            "worker",
            "--loglevel=info",
            "--pool=solo",
            "--without-gossip",
            "--without-mingle",
            "--without-heartbeat",
            "--logfile", $workerAppLog
        )
        $workerCommandLine = Join-CommandLine -FilePath $pythonCommand -ArgumentList $workerArgs
        $workerStarted = Start-BackgroundProcess `
            -FilePath $pythonCommand `
            -ArgumentList $workerArgs `
            -WorkingDirectory $backendDir `
            -StdoutLog $workerOut `
            -StderrLog $workerErr
        Start-Sleep -Seconds 3
        if ($workerStarted.HasExited) {
            throw "Celery worker failed to start. Check logs in $runtimeRoot."
        }
        Save-ServiceState -Service "celery" -State @{
            pid          = $workerStarted.Id
            stdout_log   = $workerOut
            stderr_log   = $workerErr
            app_log      = $workerAppLog
            run_id       = $runId
            run_dir      = $runRoot
            command_line = $workerCommandLine
            started_at   = (Get-Date).ToUniversalTime().ToString("o")
        }
        $summary += New-ServiceSummaryItem `
            -Service "celery" `
            -Status "started" `
            -ProcessId $workerStarted.Id `
            -Url "-" `
            -StdoutLog $workerOut `
            -StderrLog $workerErr `
            -AppLog $workerAppLog `
            -CommandLine $workerCommandLine `
            -LogNote ("started by script; celery app log is {0}, stdout is {1}" -f $workerAppLog, $workerOut)
        Add-ServiceEvent -Service "celery" -Action "started" -Data @{
            pid          = $workerStarted.Id
            stdout_log   = $workerOut
            stderr_log   = $workerErr
            app_log      = $workerAppLog
            command_line = $workerCommandLine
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
        $processInfo = Get-ProcessInfo -ProcessId $frontendPid
        $frontendCommandLine = ""
        if ($null -ne $processInfo) {
            $frontendCommandLine = $processInfo.CommandLine
        }
        $managedLogs = Get-ManagedServiceLogs -Service "frontend" -ProcessId $frontendPid
        $summary += New-ServiceSummaryItem `
            -Service "frontend" `
            -Status "reused" `
            -ProcessId $frontendPid `
            -Url $frontendUrl `
            -StdoutLog $managedLogs.stdout_log `
            -StderrLog $managedLogs.stderr_log `
            -AppLog $managedLogs.app_log `
            -CommandLine $frontendCommandLine `
            -LogNote $managedLogs.note
        Add-ServiceEvent -Service "frontend" -Action "reused" -Data @{
            pid          = $frontendPid
            url          = $frontendUrl
            app_log      = $managedLogs.app_log
            stdout_log   = $managedLogs.stdout_log
            stderr_log   = $managedLogs.stderr_log
            command_line = $frontendCommandLine
            log_note     = $managedLogs.note
        }
    }
    else {
        $frontendOut = New-ServiceLogPath -Service "frontend" -Stream "stdout"
        $frontendErr = New-ServiceLogPath -Service "frontend" -Stream "stderr"
        $env:NEXT_PUBLIC_API_BASE_URL = "http://127.0.0.1:8000/api/v1"
        $frontendArgs = @("run", "dev", "--", "--hostname", "127.0.0.1", "--port", "3000")
        $frontendCommandLine = Join-CommandLine -FilePath $npmCommand -ArgumentList $frontendArgs
        $frontendProcess = Start-BackgroundProcess `
            -FilePath $npmCommand `
            -ArgumentList $frontendArgs `
            -WorkingDirectory $frontendDir `
            -StdoutLog $frontendOut `
            -StderrLog $frontendErr

        if (-not (Wait-HttpReady -Url $frontendUrl -TimeoutSec 90)) {
            throw "Frontend startup timed out. Check logs in $runtimeRoot."
        }
        Save-ServiceState -Service "frontend" -State @{
            pid          = $frontendProcess.Id
            stdout_log   = $frontendOut
            stderr_log   = $frontendErr
            run_id       = $runId
            run_dir      = $runRoot
            command_line = $frontendCommandLine
            started_at   = (Get-Date).ToUniversalTime().ToString("o")
        }
        $summary += New-ServiceSummaryItem `
            -Service "frontend" `
            -Status "started" `
            -ProcessId $frontendProcess.Id `
            -Url $frontendUrl `
            -StdoutLog $frontendOut `
            -StderrLog $frontendErr `
            -AppLog $null `
            -CommandLine $frontendCommandLine `
            -LogNote "started by script; stdout/stderr are persisted"
        Add-ServiceEvent -Service "frontend" -Action "started" -Data @{
            pid          = $frontendProcess.Id
            url          = $frontendUrl
            stdout_log   = $frontendOut
            stderr_log   = $frontendErr
            command_line = $frontendCommandLine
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
Write-Host "Events:   $eventLogPath"
Write-Host "Run dir:  $runRoot"
