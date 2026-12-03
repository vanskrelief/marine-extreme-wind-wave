# Run in PowerShell as the desktop user who owns this workspace.
# Installs one recurring, non-overlapping Windows Task Scheduler job.
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonExe = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) {
    $pythonExe = Join-Path $projectRoot '.venv-wind\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) {
    throw "Forecast Python environment not found: $pythonExe"
}
$taskName = 'ExtremeWindWave-MemberA-IFS-Archive'
$action = New-ScheduledTaskAction -Execute $pythonExe -Argument '-m src.member_b.automatic_forecasts --once' -WorkingDirectory $projectRoot
$existingTask = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
$trigger = if ($existingTask) { $existingTask.Triggers } else { New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(20) -RepetitionInterval (New-TimeSpan -Hours 3) }
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description 'Download complete ECMWF forecasts, analyse and verify events/comparisons/targets, then atomically update the wind-wave pages every three hours.' -Force | Out-Null
$task = Get-ScheduledTask -TaskName $taskName
$info = Get-ScheduledTaskInfo -TaskName $taskName
[pscustomobject]@{
    TaskName = $task.TaskName
    State = $task.State
    NextRunTime = $info.NextRunTime
    Execute = $task.Actions[0].Execute
    Arguments = $task.Actions[0].Arguments
    WorkingDirectory = $task.Actions[0].WorkingDirectory
    RepetitionInterval = $task.Triggers[0].Repetition.Interval
}
