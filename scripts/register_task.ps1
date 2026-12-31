<#
.SYNOPSIS
Registers (or removes) a daily Windows Task Scheduler job that runs an InternHunt scrape.

.DESCRIPTION
The task runs `uv run python -m internhunt scrape` in the project folder this
script lives in, and needs uv on PATH.

The task runs as you, only while you are logged on, and needs no elevation.
If the PC was off at the scheduled time it runs as soon as possible afterwards
(StartWhenAvailable). It never starts a second copy while one is still running,
and it also runs on battery. Progress and errors show up in the scrape history
(Tarama page); runs it starts are recorded as triggered_by=scheduled.

.PARAMETER RunTime
Time of day, 24-hour HH:mm. Default 09:00.

.PARAMETER TaskName
Default InternHunt-Scrape. Registering again under the same name replaces the task.

.PARAMETER Unregister
Remove the task and exit.

.EXAMPLE
.\scripts\register_task.ps1

.EXAMPLE
.\scripts\register_task.ps1 -RunTime 07:30

.EXAMPLE
.\scripts\register_task.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [ValidatePattern('^([01]\d|2[0-3]):[0-5]\d$')]
    [string]$RunTime = "09:00",
    [string]$TaskName = "InternHunt-Scrape",
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

if ($Unregister) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed scheduled task '$TaskName'."
    } else {
        Write-Host "No scheduled task named '$TaskName'."
    }
    return
}

# The working directory matters: a scheduled task would otherwise start in
# C:\Windows\System32, where uv finds no project.
$workingDirectory = Split-Path -Parent $PSScriptRoot
$uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $uv) {
    throw "uv was not found on PATH. Install it first: https://docs.astral.sh/uv/"
}
$execute = $uv.Source
$arguments = "run python -m internhunt scrape --triggered-by scheduled"

$action = New-ScheduledTaskAction -Execute $execute -Argument $arguments -WorkingDirectory $workingDirectory
$trigger = New-ScheduledTaskTrigger -Daily -At $RunTime
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)
# Current user, only while logged on, no elevation: registering needs no admin rights.
$principal = New-ScheduledTaskPrincipal `
    -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "Runs an InternHunt scrape daily; progress is in the app's scrape history." `
    -Force | Out-Null

$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Host "Registered scheduled task '$TaskName'."
Write-Host "  Runs daily at $RunTime, or as soon as possible after a missed start."
Write-Host "  Command:   $execute $arguments"
Write-Host "  Folder:    $workingDirectory"
Write-Host "  Next run:  $($info.NextRunTime)"
Write-Host "  Remove it: .\scripts\register_task.ps1 -Unregister -TaskName $TaskName"
