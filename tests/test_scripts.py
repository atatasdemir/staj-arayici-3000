"""PowerShell helper scripts: static checks that need no Task Scheduler and no admin rights."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

from internhunt.config import project_root

POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")

# Parses a script and reports syntax errors and any command it calls that this
# PowerShell cannot resolve (e.g. a cmdlet that does not exist).
CHECK = r"""
$errors = $null
$tokens = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:SCRIPT_UNDER_TEST, [ref]$tokens, [ref]$errors)
foreach ($e in $errors) { "SYNTAX line $($e.Extent.StartLineNumber): $($e.Message)" }
$commands = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.CommandAst] }, $true) |
    ForEach-Object { $_.GetCommandName() } | Where-Object { $_ } | Sort-Object -Unique
foreach ($name in $commands) {
    if (-not (Get-Command $name -ErrorAction SilentlyContinue)) { "UNKNOWN COMMAND: $name" }
}
"checked $(@($commands).Count) commands"
"""


@pytest.mark.skipif(
    sys.platform != "win32" or POWERSHELL is None,
    reason="Task Scheduler cmdlets exist on Windows only",
)
def test_register_task_script_parses_and_calls_only_real_cmdlets():
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", CHECK],
        env={**os.environ, "SCRIPT_UNDER_TEST": str(project_root() / "scripts" / "register_task.ps1")},
        capture_output=True,
        text=True,
        timeout=120,
    )
    problems = [
        line for line in result.stdout.splitlines() if line.startswith(("SYNTAX", "UNKNOWN"))
    ]
    assert result.returncode == 0, result.stderr
    assert problems == []
    assert "checked" in result.stdout  # the checker itself ran to the end
