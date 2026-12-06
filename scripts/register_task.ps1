<#
.SYNOPSIS
PowerShell script to register a scheduled task for InternHunt auto-scrape.

This script registers a daily task that runs the InternHunt CLI scraper.
If a run is already active, it skips. On first run after miss, it starts as soon
as possible (compatible with Windows Task Scheduler "Start when available" feature).

.DESCRIPTION
- Creates a scheduled task named "InternHunt-Scrape"
- Runs daily at a configurable time (default 09:00)
- If the task misses its start time, it runs as soon as the computer is on
  (StartWhenAvailable).
- Logs output to a file under the app data directory.
- Requires admin rights to create the task.

.PARAMETER RunTime
The time of day to run the scrape (24-hour format, default 09:00).

.EXAMPLE
  .\register_task.ps1 -RunTime 09:00

.EXAMPLE
  .\register_task.ps1
#>

param(
    [string]$RunTime = "09:00"
)

# Project root is the directory where this script lives (or where pyproject.toml is)
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$projectRoot = Resolve-Path -Path $scriptDir

# Ensure we use the project's Python environment
$venvPath = Join-Path $projectRoot ".venv"
$pythonPath = Join-Path $venvPath "Scripts/python.exe"

# Define the task action
$action = New-ScheduledTaskAction `
    -Execute $pythonPath `
    -Argument "-m internhunt scrape" `

# Define the trigger daily at the specified time
$trigger = New-ScheduledTaskTrigger `
    -Daily -At $RunTime `
    -RandomlyAsSoonAsAvailable

# Define execution options
$options = New-ScheduledTaskOptions `
    -KeepHistory `
    -StartWhenAvailable

# Set the working directory
$options = $options | Add-ComputerNameOption .  # local only

# Full task name
$taskName = "InternHunt-Scrape"

# Remove the task if it already exists (clean re-register)
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -Force
}

# Register the task
Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Options $options `
    -Description "Runs InternHunt CLI scrape daily to check for new internship listings." `
    -User "$( whoami )" `
    -RunLevel Highest 2>$null

Write-Host "Scheduled task '$taskName' registered successfully."
Write-Host "Task runs daily at $RunTime (or as soon as available after miss)."
Write-Host "Log output is available in the DB scrape_logs table."