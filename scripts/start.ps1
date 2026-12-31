<#
.SYNOPSIS
Updates this project folder, starts InternHunt and opens it in the browser.

.DESCRIPTION
Started by double-clicking InternHunt.cmd. If InternHunt already runs from this
folder, only its page is opened. If the update fails (no internet, your own
changes in a file that the update also changes), the version that is already
here starts. Nothing you changed is ever overwritten.

Keep this file ASCII: Windows PowerShell reads it with the old Windows codepage.
#>
$ErrorActionPreference = "Stop"

function Wait-BeforeClosing {
    # Without this a double-clicked window closes before anyone can read it.
    if (-not $env:INTERNHUNT_NO_PAUSE) { Read-Host "Press Enter to close" | Out-Null }
}

Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv is not installed, or not on PATH: https://docs.astral.sh/uv/" -ForegroundColor Red
    Wait-BeforeClosing
    exit 1
}

# A running app would mix its old code with the updated pages, so look first.
uv run python -m internhunt open
if ($LASTEXITCODE -eq 0) { exit 0 }

if (Get-Command git -ErrorAction SilentlyContinue) {
    Write-Host "Looking for updates..."
    git pull --ff-only
    $updated = $LASTEXITCODE -eq 0
} else {
    Write-Host "git is not installed, or not on PATH."
    $updated = $false
}
if (-not $updated) {
    Write-Host "NOT UPDATED. The reason is above. Starting the version you already have." -ForegroundColor Yellow
}

Write-Host "Close this window to stop InternHunt."
uv run python -m internhunt serve --open
$code = $LASTEXITCODE
if ($code -ne 0) { Wait-BeforeClosing }
exit $code
