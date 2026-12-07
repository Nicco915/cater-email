#Requires -Version 5.1
<#
.SYNOPSIS
    Show CATER Lite daemon and intake status for operations.

.DESCRIPTION
    Reads the CATER-Lite-Intake scheduled task, daemon-heartbeat.json,
    daemon-tasks.json and the task directories under the intake root, then
    prints one status view: scheduled task state, daemon PID and heartbeat,
    last Feishu scan, mailbox scanning (honestly shown as not connected until
    phase two), task counts by state, and the log location.

    waiting_reply is a business state and never counts as a failure. Exit code
    is 1 when attention is needed (daemon gone, stale heartbeat, scan errors,
    failed tasks) and 0 otherwise.

.PARAMETER IntakeRoot
    Intake task root relative to the repository, same value used when
    registering the scheduled task.

.PARAMETER TaskName
    Scheduled task name registered by scripts\register-lite-task.ps1.

.PARAMETER Json
    Emit the merged status object as JSON instead of the text view.

.EXAMPLE
    PowerShell -ExecutionPolicy Bypass -File scripts\lite-status.ps1

.EXAMPLE
    PowerShell -ExecutionPolicy Bypass -File scripts\lite-status.ps1 -Json
#>
param(
    [string]$IntakeRoot = "runtime\windows-acceptance\feishu-intake",
    [string]$TaskName = "CATER-Lite-Intake",
    [switch]$Json
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$Root = Join-Path $RepoRoot $IntakeRoot
if (-not (Test-Path $Root)) { throw "intake root not found: $Root" }

function Get-JsonFile([string]$Path) {
    if (-not (Test-Path $Path)) { return $null }
    try { return (Get-Content $Path -Raw -Encoding UTF8 | ConvertFrom-Json) }
    catch { return $null }
}

$problems = New-Object System.Collections.Generic.List[string]

# --- 计划任务 -----------------------------------------------------------------
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$taskInfo = if ($task) { $task | Get-ScheduledTaskInfo } else { $null }
if (-not $task) { $problems.Add("计划任务 $TaskName 未注册（scripts\register-lite-task.ps1）") }

# --- 守护进程心跳 ---------------------------------------------------------------
$heartbeat = Get-JsonFile (Join-Path $Root "daemon-heartbeat.json")
$pidAlive = $false
$heartbeatAge = $null
if ($heartbeat) {
    if ($heartbeat.PSObject.Properties['pid'] -and $heartbeat.pid) {
        $pidAlive = [bool](Get-Process -Id $heartbeat.pid -ErrorAction SilentlyContinue)
    }
    if ($heartbeat.PSObject.Properties['beat_at'] -and $heartbeat.beat_at) {
        $heartbeatAge = [int]([DateTimeOffset]::UtcNow -
            [DateTimeOffset]::Parse($heartbeat.beat_at)).TotalSeconds
    }
    if ($heartbeat.state -eq "running" -and -not $pidAlive) {
        $problems.Add("守护进程已退出（心跳仍为 running，PID $($heartbeat.pid) 不存在；强制停止时属预期，正常退出会写 exited）")
    }
    if ($pidAlive -and $heartbeat.PSObject.Properties['interval']) {
        # 单次扫描最长 1800 秒，超过 间隔+1900 秒无心跳视为卡住
        if ($heartbeatAge -gt ($heartbeat.interval + 1900)) {
            $problems.Add("心跳过期（$heartbeatAge 秒未更新），守护进程可能卡住")
        }
    }
    if ($heartbeat.consecutive_errors -gt 0) {
        $problems.Add("连续扫描错误 $($heartbeat.consecutive_errors) 次，最近：$($heartbeat.last_cycle.detail)")
    }
} else {
    $problems.Add("无心跳文件 daemon-heartbeat.json（守护进程尚未以新版入口运行）")
}

# --- 任务快照 -------------------------------------------------------------------
$taskStates = @{}
$taskSnapshot = Get-JsonFile (Join-Path $Root "daemon-tasks.json")
$records = @()
if ($taskSnapshot -and $taskSnapshot.PSObject.Properties['tasks']) {
    $records = @($taskSnapshot.tasks)
    foreach ($record in $records) {
        $state = [string]$record.state
        if (-not $taskStates.ContainsKey($state)) { $taskStates[$state] = 0 }
        $taskStates[$state] += 1
    }
    foreach ($record in ($records | Where-Object { $_.state -in @("failed", "send_unknown") })) {
        $label = if ($record.ticket) { $record.ticket } else { $record.task }
        $problems.Add("需处理任务 $label（$($record.task)，$($record.state)）：$($record.detail)")
    }
} else {
    # 守护进程还没写过快照时按目录粗分，保持状态入口可用
    foreach ($dir in (Get-ChildItem $Root -Directory)) {
        $state = if (Test-Path (Join-Path $dir.FullName "done.json")) { "ready" }
                 elseif (Test-Path (Join-Path $dir.FullName "output\feishu-question.json")) { "waiting_reply" }
                 else { "intake" }
        if (-not $taskStates.ContainsKey($state)) { $taskStates[$state] = 0 }
        $taskStates[$state] += 1
    }
}

function Get-Count([string]$Name) {
    if ($taskStates.ContainsKey($Name)) { return $taskStates[$Name] } else { return 0 }
}

$status = [pscustomobject]@{
    root           = $Root
    scheduled_task = if ($task) {
        [pscustomobject]@{
            name = $TaskName; state = [string]$task.State
            last_run = if ($taskInfo) { $taskInfo.LastRunTime } else { $null }
            last_result = if ($taskInfo) { $taskInfo.LastTaskResult } else { $null }
            next_run = if ($taskInfo) { $taskInfo.NextRunTime } else { $null }
        }
    } else { $null }
    daemon         = if ($heartbeat) {
        [pscustomobject]@{
            pid = $heartbeat.pid; pid_alive = $pidAlive
            state = $heartbeat.state; phase = $heartbeat.phase
            exit_reason = $heartbeat.exit_reason
            started_at = $heartbeat.started_at; beat_at = $heartbeat.beat_at
            heartbeat_age_s = $heartbeatAge
            cycles = $heartbeat.cycles; consecutive_errors = $heartbeat.consecutive_errors
            last_cycle = $heartbeat.last_cycle
        }
    } else { $null }
    sources        = if ($heartbeat) { $heartbeat.sources } else { $null }
    tasks          = [pscustomobject]@{
        snapshot_at = if ($taskSnapshot) { $taskSnapshot.updated_at } else { $null }
        ready = Get-Count "ready"; waiting_reply = Get-Count "waiting_reply"
        answered = Get-Count "answered"; failed = Get-Count "failed"
        send_unknown = Get-Count "send_unknown"
        intake = Get-Count "intake"; unknown = Get-Count "unknown"
        records = $records
    }
    log            = if ($heartbeat) { $heartbeat.log } else {
        [pscustomobject]@{ file = (Join-Path $Root "daemon.log"); rotation = "daily"; keep_days = 30 }
    }
    problems       = $problems
}

if ($Json) {
    $status | ConvertTo-Json -Depth 6
    if ($problems.Count) { exit 1 } else { exit 0 }
}

# --- 文本视图 -------------------------------------------------------------------
$stateNames = @{
    ready = "完成"; waiting_reply = "待答复"; answered = "已答复待恢复"
    failed = "失败"; intake = "新到件"; unknown = "待定位"; send_unknown = "发送不确定"
    cancelled = "已取消"; archived = "已归档"; partially_cancelled = "部分取消"
}
$sourceNames = @{ feishu = "飞书"; mail = "邮箱"; local = "本地" }
Write-Host "== 计划任务 =="
if ($task) {
    Write-Host ("  {0}  状态 {1}  上次运行 {2}  结果 {3}" -f $TaskName, $task.State,
        $(if ($taskInfo.LastRunTime) { $taskInfo.LastRunTime.ToString("yyyy-MM-dd HH:mm:ss") } else { "-" }),
        $(if ($taskInfo) { $taskInfo.LastTaskResult } else { "-" }))
} else {
    Write-Host "  $TaskName 未注册"
}
Write-Host "== 守护进程 =="
if ($heartbeat) {
    $aliveText = if ($pidAlive) { "存活" } else { "不存在" }
    $beatText = if ($null -ne $heartbeatAge) { "$heartbeatAge 秒前" } else { "-" }
    Write-Host ("  PID {0}（{1}）  心跳 {2}  阶段 {3}  状态 {4}  周期 {5}  连续错误 {6}" -f
        $heartbeat.pid, $aliveText, $beatText, $heartbeat.phase, $heartbeat.state,
        $heartbeat.cycles, $heartbeat.consecutive_errors)
    if ($heartbeat.state -eq "exited") {
        Write-Host ("  退出原因 {0}  退出时间 {1}" -f $heartbeat.exit_reason, $heartbeat.exited_at)
    }
    if ($heartbeat.last_cycle) {
        Write-Host ("  最近周期 {0}  结果 {1}  {2}" -f
            $heartbeat.last_cycle.at, $heartbeat.last_cycle.result, $heartbeat.last_cycle.detail)
    }
} else {
    Write-Host "  无心跳文件（守护进程尚未以新版入口运行）"
}
Write-Host "== 扫描 =="
if ($heartbeat -and $heartbeat.PSObject.Properties['sources']) {
    foreach ($property in $heartbeat.sources.PSObject.Properties) {
        $label = if ($sourceNames.ContainsKey($property.Name)) { $sourceNames[$property.Name] } else { $property.Name }
        $source = $property.Value
        if ($source.connected) {
            Write-Host ("  {0}  最近 {1}  结果 {2}" -f $label,
                $(if ($source.last_scan_at) { $source.last_scan_at } else { "-" }),
                $(if ($source.last_result) { $source.last_result } else { "-" }))
        } else {
            Write-Host ("  {0}  未接入（{1}）" -f $label, $source.note)
        }
    }
} else {
    Write-Host "  飞书  未知  邮箱  未接入  本地  未知"
}
Write-Host "== 任务 =="
Write-Host ("  完成 {0}  待答复 {1}  已答复待恢复 {2}  失败 {3}  发送不确定 {4}  新到件 {5}" -f
    (Get-Count "ready"), (Get-Count "waiting_reply"), (Get-Count "answered"),
    (Get-Count "failed"), (Get-Count "send_unknown"), (Get-Count "intake"))
foreach ($record in ($records | Where-Object { $_.state -eq "waiting_reply" })) {
    Write-Host ("  待答复  {0}  问题 {1}  任务 {2}" -f $record.ticket, $record.question_id, $record.task)
}
foreach ($record in ($records | Where-Object { $_.state -in @("failed", "send_unknown") })) {
    Write-Host ("  {0}  {1}  任务 {2}  {3}" -f $stateNames[$record.state],
        $(if ($record.ticket) { $record.ticket } else { "?" }), $record.task, $record.detail)
}
Write-Host "== 日志 =="
Write-Host ("  {0}（按天轮转，保留 {1} 天；用 scripts\lite-logs.ps1 查看）" -f
    $status.log.file, $status.log.keep_days)
if ($problems.Count) {
    Write-Host "== 需处理 =="
    foreach ($problem in $problems) { Write-Host "  ! $problem" }
    exit 1
}
exit 0
