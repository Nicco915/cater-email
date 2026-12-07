#Requires -Version 5.1
<#
.SYNOPSIS
    Show CATER Lite daemon logs for operations.

.DESCRIPTION
    The daemon writes daemon.log under the intake root, rotates it daily
    (UTC midnight) into daemon.log.YYYY-MM-DD and keeps 30 days by default.
    This entry lists the available log files and prints the selected day,
    optionally filtered by ticket number so one ticket's intake, reply,
    verification, output and delivery lines can be read together.

.PARAMETER IntakeRoot
    Intake task root relative to the repository, same value used when
    registering the scheduled task.

.PARAMETER Date
    Day to show as yyyy-MM-dd. Defaults to the current daemon.log (today).

.PARAMETER Ticket
    Only show lines containing this ticket number or task id.

.PARAMETER Tail
    Only show the last N lines.

.PARAMETER Follow
    Keep printing new lines of the current daemon.log (Ctrl+C to stop).

.EXAMPLE
    PowerShell -ExecutionPolicy Bypass -File scripts\lite-logs.ps1 -Tail 50

.EXAMPLE
    PowerShell -ExecutionPolicy Bypass -File scripts\lite-logs.ps1 -Ticket CQLALB261103KHCB
#>
param(
    [string]$IntakeRoot = "runtime\windows-acceptance\feishu-intake",
    [string]$Date,
    [string]$Ticket,
    [int]$Tail = 0,
    [switch]$Follow
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$Root = Join-Path $RepoRoot $IntakeRoot
$Current = Join-Path $Root "daemon.log"
if (-not (Test-Path $Root)) { throw "intake root not found: $Root" }

$rotated = @(Get-ChildItem (Join-Path $Root "daemon.log.*") -ErrorAction SilentlyContinue |
    Sort-Object Name)
Write-Host "日志目录 $Root"
Write-Host ("可用日志: daemon.log{0}" -f $(if ($rotated) { ", " + (($rotated | ForEach-Object Name) -join ", ") } else { "（尚无轮转历史）" }))

$selected = $Current
if ($Date) {
    $candidate = Join-Path $Root "daemon.log.$Date"
    if (Test-Path $candidate) { $selected = $candidate }
    elseif ($Date -eq (Get-Date).ToString("yyyy-MM-dd") -and (Test-Path $Current)) { $selected = $Current }
    else { throw "找不到 $Date 的日志（可选值见上方列表；当天日志在 daemon.log）" }
}
if (-not (Test-Path $selected)) { throw "日志文件不存在: $selected（守护进程尚未运行过）" }

Write-Host "查看 $selected$(if ($Ticket) { "（过滤 $Ticket）" })`n"

if ($Follow) {
    if ($Ticket) { Get-Content $selected -Wait -Tail 20 -Encoding UTF8 | Select-String -SimpleMatch $Ticket }
    else { Get-Content $selected -Wait -Tail 20 -Encoding UTF8 }
    return
}

$lines = Get-Content $selected -Encoding UTF8
if ($Ticket) { $lines = $lines | Select-String -SimpleMatch $Ticket }
if ($Tail -gt 0) { $lines = $lines | Select-Object -Last $Tail }
if ($lines) { $lines | ForEach-Object { if ($_ -is [Microsoft.PowerShell.Commands.MatchInfo]) { $_.Line } else { $_ } } }
else { Write-Host "（无匹配日志行）" }
