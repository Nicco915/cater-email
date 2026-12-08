#Requires -Version 5.1
<#
.SYNOPSIS
    Register the CATER Lite Feishu intake loop as a scheduled task.

.DESCRIPTION
    CATER-Lite-Intake runs scripts\lite-daemon.py with the project venv Python,
    restarting it if the process exits unexpectedly. Logs go to the intake
    root's daemon.log. Runs as the registering user (interactive token), so it
    can read the project .env and Windows credential store.

    Default (acceptance) registration starts the task at user logon. With
    -Manual the Trigger parameter is omitted entirely: the task never starts
    by itself and only runs on demand (Start-ScheduledTask or the
    start-lite-production.bat entry). -Manual alone does NOT select the
    production setup - production registration must also pass the production
    -IntakeRoot, -Config and -Reference explicitly.

.PARAMETER Remove
    Unregister the scheduled task instead of creating it.

.PARAMETER Manual
    Register without any trigger (manual on-demand start only). To convert an
    already-registered task instead, disable its existing triggers and pass
    them back to Set-ScheduledTask (keeps principal and settings); use the
    migration block in the production doc (12-8, section 4), which handles
    the triggerless ($null Triggers) case.

.PARAMETER Config
    Mail TOML passed as --config (production: config\production.local.toml).
    Omitted for acceptance registration.

.PARAMETER Reference
    HS reference workbook passed as --reference. Default: first workbook
    under database\ (acceptance behavior).

.PARAMETER LocalInput
    Drop folder passed as --local-input (created when missing). Omitted for
    acceptance registration.

.EXAMPLE
    PowerShell -ExecutionPolicy Bypass -File scripts\register-lite-task.ps1

.EXAMPLE
    PowerShell -ExecutionPolicy Bypass -File scripts\register-lite-task.ps1 -Manual `
        -IntakeRoot runtime\production-intake -Config config\production.local.toml `
        -Reference D:\path\to\hs-reference.xlsx -LocalInput runtime\production-intake\local-input

.EXAMPLE
    PowerShell -ExecutionPolicy Bypass -File scripts\register-lite-task.ps1 -Remove
#>
param(
    [switch]$Remove,
    [switch]$Manual,
    [string]$IntakeRoot = "runtime\windows-acceptance\feishu-intake",
    [int]$Interval = 30,
    [string]$Config = "",
    [string]$Reference = "",
    [string]$LocalInput = ""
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
if (-not (Test-Path $Python)) { throw "venv Python not found: $Python" }

if ($Reference) {
    $ReferencePath = (Resolve-Path $Reference).Path
} else {
    $Found = Get-ChildItem (Join-Path $RepoRoot "database\*.xlsx") | Select-Object -First 1
    if (-not $Found) { throw "machine reference workbook not found under database\" }
    $ReferencePath = $Found.FullName
}

$ArgumentLine = "-X utf8 `"$Daemon`" --root `"$Root`" --reference `"$ReferencePath`" --interval $Interval"
if ($Config) {
    $ArgumentLine += ' --config "{0}"' -f (Resolve-Path $Config).Path
}
if ($LocalInput) {
    $LocalInputPath = Join-Path $RepoRoot $LocalInput
    New-Item -ItemType Directory -Path $LocalInputPath -Force | Out-Null
    $ArgumentLine += ' --local-input "{0}"' -f $LocalInputPath
}

$Action = New-ScheduledTaskAction `
    -Execute $Python `
    -Argument $ArgumentLine `
    -WorkingDirectory $RepoRoot

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

$Register = @{
    TaskName    = $TaskName
    Action      = $Action
    Settings    = $Settings
    Description = "CATER Lite Feishu intake loop (test acceptance)"
    Force       = $true
}
if (-not $Manual) {
    $Register.Trigger = New-ScheduledTaskTrigger -AtLogOn
}
Register-ScheduledTask @Register | Out-Null

if ($Manual) {
    Write-Host "Registered $TaskName (manual start only, no trigger, interval ${Interval}s, root $Root)."
    Write-Host "Note: -Manual alone does not select production paths; production must pass"
    Write-Host "-IntakeRoot runtime\production-intake -Config config\production.local.toml -Reference <HS workbook>."
} else {
    Write-Host "Registered $TaskName (at logon, interval ${Interval}s, root $Root)."
    Write-Host "Production must not keep the logon trigger; see the -Manual examples in this script's help."
}
Write-Host "Start now:  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "Inspect:    Get-ScheduledTask -TaskName '$TaskName'"
Write-Host "Status:     PowerShell -ExecutionPolicy Bypass -File scripts\lite-status.ps1"
Write-Host "Logs:       PowerShell -ExecutionPolicy Bypass -File scripts\lite-logs.ps1 -Tail 50"
