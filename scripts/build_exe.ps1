# Builds dist\internhunt.exe, a single-file executable that needs no Python install.
#
#   .\scripts\build_exe.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Push-Location $root
try {
    uv run --group build pyinstaller internhunt.spec --noconfirm --clean
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (exit code $LASTEXITCODE)" }
} finally {
    Pop-Location
}

$exe = Join-Path (Join-Path $root "dist") "internhunt.exe"
Write-Host "Built $exe"
