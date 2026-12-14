# CATER Lite 票内续聊与归档上线手册

本页供已运行 CATER Lite 的 Windows 生产 Agent 直接执行。发布来源为远端 `main`，其中须包含 Windows 修复 `ceb5e17` 和验收报告 `417444d`。验收记录见 [Windows 实机验收报告](windows-ticket-conversation-acceptance-report.md)。初次部署、白名单及计划任务注册见 [生产基础配置](../../12-8-生产配置.md)。

本次升级复用现有计划任务 `CATER-Lite-Intake`、Windows venv、生产邮箱、飞书群和 `runtime\production-intake`。保留生产收件水位和历史去重记录。Windows 验收检出和验收任务根仅作留档。生产继续双击 `start-lite-production.bat` 手动启动，计划任务的登录触发器保持停用。

## 1. 盘点在途票和来件水位

在原 Windows 生产检出执行。先读实际计划任务动作，确认它指向本仓库、生产配置和生产任务根。运行状态脚本并查看旧看板，记下旧代码 SHA、待答复、已出表待发送、发送中、发送不确定及待人工票。对未完成的旧票，本次没有既有模型会话的自动迁移。优先在旧版收尾，不能收尾的逐票记录人工接管方式，在上线前确认新版不会把它们继续处理或外发。同一生产邮箱和飞书群始终只有一套守护。

```powershell
$ErrorActionPreference = 'Stop'
$Repo = (Get-Location).Path
$TaskName = 'CATER-Lite-Intake'
$IntakeRoot = 'runtime\production-intake'
$Root = Join-Path $Repo $IntakeRoot
$OldCommit = (git rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0) { throw '无法读取生产提交' }
if (-not (Test-Path -LiteralPath $Root -PathType Container)) { throw '未找到生产任务根' }
$Task = Get-ScheduledTask -TaskName $TaskName
$Task.Actions | Format-List Execute, Arguments, WorkingDirectory
$Task.Triggers | Format-Table Enabled, CimClass
powershell.exe -ExecutionPolicy Bypass -File .\scripts\lite-status.ps1 -IntakeRoot $IntakeRoot
```

记下邮箱文件夹的 `last_uid` 和 `uid_validity`、飞书最后已核对的来件或接续位置、邮件及飞书已确认交付的记录。生产账号及群保持原值。安排一个暂缓发新票的窗口，并记录这段时间实际到达的邮件及飞书建单消息，恢复后逐项对账。

## 2. 停旧进程并保留回退副本

等扫描到 `idle`，确认没有正在投递的邮件，再停止生产计划任务。核对原守护 PID 已退出，收起旧生产看板，确认 Windows 验收守护没有占用生产来源。把备份保存在受控的本地目录，放在 Git 仓库和活跃任务根之外。备份生产任务根、配置、计划任务动作及原提交。不要在仓库中保存 `.env`、任务记录或备份。

```powershell
if ((Get-ScheduledTask -TaskName $TaskName).State -eq 'Running') {
    Stop-ScheduledTask -TaskName $TaskName
}
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State

$Backup = Join-Path 'D:\替换为受控的本地备份目录' (Get-Date -Format 'yyyyMMdd-HHmmss')
New-Item -ItemType Directory -Path $Backup -Force | Out-Null
Set-Content -LiteralPath (Join-Path $Backup 'previous-commit.txt') -Value $OldCommit -Encoding UTF8
Export-ScheduledTask -TaskName $TaskName | Set-Content -LiteralPath (Join-Path $Backup 'scheduled-task.xml') -Encoding Unicode
Copy-Item -LiteralPath .\config\production.local.toml -Destination $Backup
robocopy $Root (Join-Path $Backup 'production-intake') /E /COPY:DAT /DCOPY:DAT /R:2 /W:2 /XJ
if ($LASTEXITCODE -ge 8) { throw '生产任务根备份失败，请先处理备份' }
```

确认备份含现有 `mail-state.json`、`daemon-state.json`、已有的 `feishu-cursor.json`、票目录和回执。为本次上线保留这些状态文件和目录原地使用。若还没有 `feishu-cursor.json`，先核对原扫描起点以来已知的飞书建单是否有对应任务或交付记录。发现已清理的历史来件可能被重新建单时，先对账再接入生产群。只在确有切换需要时另行处理环境变量或凭据，不向报告输出其值。

## 3. 更新生产检出并手动启动

确认当前是原生产工作区的 `main`，工作区没有待处理的跟踪文件改动。先确认远端包含验收提交，再快进更新。每一步失败都先检查原因，不用强制重置解决。启动前暂时将本地生产 TOML 的 `[sending]` 设为 `enabled = false`、`dry_run = true`，保留原设置的备份。飞书答疑和交付仍会生效，所以首轮扫描完成前保持来件窗口安静。

```powershell
git status --short --branch
git fetch origin
if ($LASTEXITCODE -ne 0) { throw '无法获取远端 main' }
git merge-base --is-ancestor 417444d origin/main
if ($LASTEXITCODE -ne 0) { throw '远端 main 未包含 Windows 验收版本' }
git pull --ff-only origin main
if ($LASTEXITCODE -ne 0) { throw '生产 main 无法快进更新' }
git rev-parse HEAD
```

双击 `start-lite-production.bat`。已有计划任务配置正常时，无需重新注册。核对本机回环看板 `http://127.0.0.1:8780/` 显示同一个生产任务根。确认只有一个生产守护，心跳的 `collector.enabled` 为 `true`，`collector.last_at` 持续更新，`last_result` 无持续错误，飞书和邮件完成扫描。

```powershell
$Heartbeat = Get-Content -LiteralPath (Join-Path $Root 'daemon-heartbeat.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$Heartbeat | Select-Object pid, state, phase, beat_at, cycles
$Heartbeat.collector | Format-List
$Heartbeat.sources | Format-List
powershell.exe -ExecutionPolicy Bypass -File .\scripts\lite-logs.ps1 -IntakeRoot $IntakeRoot -Tail 50
```

保持原生产根及邮箱 UID 水位。首次启用增量飞书轮询时，如没有 `feishu-cursor.json`，会使用原 `daemon-state.json` 的扫描起点并读取重叠窗口。对照备份、历史票和上线窗口的来件，确认没有旧票意外重建、重复交付或漏建单。首次扫描异常回放了无法对账的历史消息时暂停守护并取证，避免重置任一来源水位。

## 4. 首批生产确认与放量

1. 首轮健康后，只投一张由获准地址发来的邮件整机票和一张飞书配件票。邮件正文带原业务表及工作簿附件。飞书上传后引用原文件发 `CATER 建单`，答复引用原问题或附编号。趁 SMTP 关闭，核对邮件产物、回执目标和待发送队列。飞书票核验后会回传到生产群。
2. 邮件重新打开工作簿，核对票号、目的国、明细、数量、重量和金额。飞书核对同一票号、产物和群回执。有需要答复的票，先观察一轮未答期间的原问题、模型记录和群消息数，再正常续答。
3. 确认生产 SMTP 授权，核对**全部**待发组的收件地址、线程及附件，再恢复 `[sending] enabled = true`、`dry_run = false`。下一轮会处理已齐备的待发邮件。检查 `delivery.json`、已发送文件夹和 Outlook 原线程，确认只收到预期回执。
4. 核对已确认交付的飞书票和邮件父组退出活跃列表，归档详情可查。未确认交付的票留在活跃区。将停机窗口的邮件和飞书建单逐一对照，看板和水位一致后恢复常规批量。

## 5. 暂停、恢复与记录

发现串票、错目的国、漏建单、错发、重复发件或收件状态无法对账时，暂停生产守护。SMTP 投递不确定时，保留原回执和归档，先查实际已发送及 Outlook 收件。只有确认未送达且获准，才按现有运维流程对对应任务使用一次性 `resend.ok`。

- 若新版尚未接收或处理生产来件，可保留当前目录证据后，按备份恢复原代码、配置及必要的启动动作，再核对来源水位和旧守护状态。回退前始终确认新版进程已退出。
- 若新版已收件、发出飞书问题、交付或归档，保留两边记录和最新游标。先逐票核对已接收、已发出及未决项，再决定修复后续跑还是回退。不要直接把旧备份覆盖到现有生产任务根，旧代码也不得直接接管尚未核对的新归档状态。
- 上线记录保存在 Windows 本地。记录新旧 SHA、停机窗口、前后水位、心跳、首批票号和回执、归档状态及未决项。凭据、业务原件和运行目录保留本机。
