#Requires -Version 5.1
<#
.SYNOPSIS
    Register the CATER Lite Feishu intake loop as a scheduled task.

.DESCRIPTION
    CATER-Lite-Intake runs scripts\lite-daemon.py with the project venv Python
    at user logon, restarting it if the process exits unexpectedly. Logs go to
    the intake root's daemon.log. Runs as the registering user (interactive
    token), so it can read the project .env and Windows credential store.

.PARAMETER Remove
    Unregister the scheduled task instead of creating it.

.EXAMPLE
    PowerShell -ExecutionPolicy Bypass -File scripts\register-lite-task.ps1
    PowerShell -ExecutionPolicy Bypass -File scripts\register-lite-task.ps1 -Remove
#>
param(
    [switch]$Remove,
    [string]$IntakeRoot = "runtime\windows-acceptance\feishu-intake",
    [int]$Interval = 30
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$TaskName = "CATER-Lite-Intake"

if ($Remove) {
    $Existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($Existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed scheduled task $TaskName."
    }
    return
}

$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Daemon = Join-Path $PSScriptRoot "lite-daemon.py"
$Root = Join-Path $RepoRoot $IntakeRoot
$Reference = Get-ChildItem (Join-Path $RepoRoot "database\*.xlsx") | Select-Object -First 1
if (-not (Test-Path $Python)) { throw "venv Python not found: $Python" }
if (-not $Reference) { throw "machine reference workbook not found under database\" }

$Action = New-ScheduledTaskAction `
    -Execute $Python `
    -Argument "-X utf8 `"$Daemon`" --root `"$Root`" --reference `"$($Reference.FullName)`" --interval $Interval" `
    -WorkingDirectory $RepoRoot

$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "CATER Lite Feishu intake loop (test acceptance)" `
    -Force | Out-Null

Write-Host "Registered $TaskName (at logon, interval ${Interval}s, root $Root)."
Write-Host "Start now:  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "Inspect:    Get-ScheduledTask -TaskName '$TaskName'"
Write-Host "Status:     PowerShell -ExecutionPolicy Bypass -File scripts\lite-status.ps1"
Write-Host "Logs:       PowerShell -ExecutionPolicy Bypass -File scripts\lite-logs.ps1 -Tail 50"
