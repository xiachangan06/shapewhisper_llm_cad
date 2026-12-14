param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8002,
    [string]$PythonPath = '',
    [switch]$Restart
)

$ErrorActionPreference = 'Stop'
if (-not $PythonPath) {
    $PythonPath = (Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
}
$PythonPath = (Resolve-Path -LiteralPath $PythonPath -ErrorAction Stop).Path
$projectRoot = $PSScriptRoot
$siteUrl = "http://127.0.0.1:$Port"
$healthUrl = "$siteUrl/api/health"
$logDirectory = Join-Path $projectRoot 'output\server'
$stdoutPath = Join-Path $logDirectory "server-$Port.stdout.log"
$stderrPath = Join-Path $logDirectory "server-$Port.stderr.log"

function Get-CadHealth {
    try {
        $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
        if ($health.status -eq 'ok' -and $health.cadquery -and $health.version -eq '2.0.0') {
            return $health
        }
    }
    catch {
        return $null
    }
    return $null
}

if ($Restart -and (Get-CadHealth)) {
    $record = Get-Content -LiteralPath (Join-Path $logDirectory "server-$Port.json") -Raw | ConvertFrom-Json
    $process = Get-Process -Id $record.pid
    $started = [DateTimeOffset]::Parse($record.started_at_utc).UtcDateTime
    $ageAtReady = ($started - $process.StartTime.ToUniversalTime()).TotalSeconds
    $listener = netstat.exe -ano -p tcp | Select-String "^\s*TCP\s+127\.0\.0\.1:$Port\s+0\.0\.0\.0:0\s+\S+\s+$($process.Id)\s*$"
    if (-not $listener -or $record.url -ne $siteUrl -or $record.stdout -ne $stdoutPath -or
        $process.Path -ne $PythonPath -or $ageAtReady -lt 0 -or $ageAtReady -gt 30) {
        throw "Cannot confirm ownership of the CAD server. Restart cancelled."
    }
    $sessions = Invoke-RestMethod -Uri "$siteUrl/api/sessions" -TimeoutSec 5
    if ($sessions | Where-Object { $_.active_job_id }) {
        throw "Active CAD job. Restart after it completes."
    }
    Stop-Process -InputObject $process -ErrorAction Stop
    if (-not $process.WaitForExit(10000)) { throw "Server did not stop." }
} elseif (Get-CadHealth) {
    Write-Output "CAD server is already running: $siteUrl"
    exit 0
}

if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw "Python not found: $PythonPath. Pass -PythonPath with a Python interpreter from the project environment."
}

New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$entryPath = Join-Path $projectRoot 'run_app.py'
$arguments = @('-B', ('"{0}"' -f $entryPath), '--port', $Port)
$serverProcess = Start-Process -FilePath $PythonPath -ArgumentList $arguments `
    -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath

$deadline = [DateTime]::UtcNow.AddSeconds(25)
do {
    if (Get-CadHealth) {
        $serverProcess.Refresh()
        if ($serverProcess.HasExited) {
            throw "The launched process exited. Check $stderrPath"
        }
        [pscustomobject]@{
            pid = $serverProcess.Id
            url = $siteUrl
            started_at_utc = [DateTime]::UtcNow.ToString('o')
            stdout = $stdoutPath
            stderr = $stderrPath
        } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $logDirectory "server-$Port.json") -Encoding UTF8
        Write-Output "CAD server is ready: $siteUrl"
        Write-Output "Process ID: $($serverProcess.Id)"
        Write-Output "Logs: $logDirectory"
        exit 0
    }
    $serverProcess.Refresh()
    if ($serverProcess.HasExited) {
        throw "CAD server exited with code $($serverProcess.ExitCode). Check $stderrPath"
    }
    Start-Sleep -Milliseconds 250
} while ([DateTime]::UtcNow -lt $deadline)

throw "Server is still starting or unavailable. Check $stderrPath before starting it again."
