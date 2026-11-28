param(
    [string]$RunTime = "07:00"
)

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$ScriptPath = Join-Path $ProjectRoot "scripts\run_headless.py"

if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

$Action = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$ScriptPath`" --email" -WorkingDirectory $ProjectRoot
$Trigger = New-ScheduledTaskTrigger -Daily -At $RunTime
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask `
    -TaskName "IndiaJobHunterDailyMorning" `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "Runs India Job Hunting Agent every morning, exports fresh-to-old Excel, and emails it." `
    -Force

Write-Host "Scheduled task 'IndiaJobHunterDailyMorning' registered for $RunTime daily!"
