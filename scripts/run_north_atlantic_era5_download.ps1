$ErrorActionPreference = 'Stop'
$downloadRoot = Split-Path -Parent $PSScriptRoot
$auditDir = Join-Path $downloadRoot 'outputs/member_A_north_atlantic_era5_edh'
New-Item -ItemType Directory -Force -Path $auditDir | Out-Null
for ($attempt = 1; $attempt -le 10; $attempt++) {
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$outLog = Join-Path $auditDir ('download_scheduled_' + $stamp + '.log')
$errLog = Join-Path $auditDir ('download_scheduled_' + $stamp + '.err.log')
$pythonPath = Join-Path $downloadRoot '.venv-edh/Scripts/python.exe'
$record = @{
    started_at_utc = [DateTime]::UtcNow.ToString('o')
    supervisor_name = 'ExtremeWindWave-NorthAtlantic-ERA5-Download'
    wrapper_pid = $PID
    attempt = $attempt
    maximum_attempts = 10
    stdout_log = $outLog
    stderr_log = $errLog
}
$record | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $auditDir 'supervisor_status.json') -Encoding UTF8
$downloadProcess = Start-Process -FilePath $pythonPath -ArgumentList @('-X','utf8','-X','faulthandler','-B','-u','scripts/download_north_atlantic_era5_edh.py') -WorkingDirectory $downloadRoot -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog -Wait -PassThru
$record.finished_at_utc = [DateTime]::UtcNow.ToString('o')
$record.exit_code = $downloadProcess.ExitCode
$record | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $auditDir 'supervisor_status.json') -Encoding UTF8
# Native crashes bypass Python's exception handler. Do not leave a stale
# "running" status after the process has actually exited.
if ($downloadProcess.ExitCode -ne 0 -and $downloadProcess.ExitCode -ne 2) {
    $statusPath = Join-Path $auditDir 'status.json'
    if (Test-Path -LiteralPath $statusPath) {
        $failureState = Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($failureState.status -eq 'running') {
            $failureState.status = 'failed'
            $failureState.updated_at_utc = [DateTime]::UtcNow.ToString('o')
            $failureState | Add-Member -NotePropertyName 'error_type' -NotePropertyValue 'ProcessExit' -Force
            $failureState | Add-Member -NotePropertyName 'exit_code' -NotePropertyValue $downloadProcess.ExitCode -Force
            $temporaryStatus = Join-Path $auditDir '.status.process_exit.tmp'
            $failureState | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $temporaryStatus -Encoding UTF8
            Move-Item -LiteralPath $temporaryStatus -Destination $statusPath -Force
        }
    }
}
# Quality failures are preserved for review; automatic retries are for interrupted
# downloads only. There is no recurring trigger or change to the IFS task.
if ($downloadProcess.ExitCode -eq 2) { exit 0 }
if ($downloadProcess.ExitCode -eq 0) { exit 0 }
# Retry transient failures within this task rather than relying on Scheduler.
$statusPath = Join-Path $auditDir 'status.json'
if (Test-Path -LiteralPath $statusPath) {
    $lastState = Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($lastState.http_status -in @(401,403,404,429)) { exit 1 }
    if ($lastState.error_type -in @('ValueError','MissingKey','OSError')) { exit 1 }
}
if ($attempt -lt 10) {
    $record.supervisor_status = 'waiting_to_retry'
    $record.retry_after_seconds = 60
    $record | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $auditDir 'supervisor_status.json') -Encoding UTF8
    Start-Sleep -Seconds 60
}
}
exit 1
