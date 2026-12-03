param([int]$BuilderProcessId = 0)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$auditDir = Join-Path $projectRoot 'outputs/pacific_rectangle'
$pythonPath = Join-Path $projectRoot '.venv-wind/Scripts/python.exe'
function Write-Phase([string]$phase, [string]$state = 'running') {
    @{status=$state; phase=$phase; updated_at_utc=[DateTime]::UtcNow.ToString('o')} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $auditDir 'activation_progress.json') -Encoding UTF8
}
Write-Phase 'waiting_for_independently_verified_baseline'
while ($true) {
    $statusPath = Join-Path $auditDir 'build_status.json'
    if (Test-Path -LiteralPath $statusPath) {
        $buildState = Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($buildState.status -eq 'complete') { break }
    }
    if ($BuilderProcessId -gt 0 -and -not (Get-Process -Id $BuilderProcessId -ErrorAction SilentlyContinue)) {
        Write-Phase 'builder_exited_before_completion' 'failed'
        exit 1
    }
    Start-Sleep -Seconds 15
}
foreach ($step in @('activate_pacific_rectangle_forecasts','check_pacific_rectangle_integration')) {
    Write-Phase $step
    $worker = Start-Process -FilePath $pythonPath -ArgumentList @('-X','utf8','-B','-u',('scripts/' + $step + '.py')) -WorkingDirectory $projectRoot -WindowStyle Hidden -Wait -PassThru -RedirectStandardOutput (Join-Path $auditDir ($step + '.log')) -RedirectStandardError (Join-Path $auditDir ($step + '.err.log'))
    if ($worker.ExitCode -ne 0) { Write-Phase $step 'failed'; exit 1 }
}
Write-Phase 'baseline_and_fixed_recent_forecasts_activated' 'complete'
