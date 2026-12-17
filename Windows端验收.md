# CATER Agent V2 Windows 全量验收

面向 Windows Agent。使用远程分支 `Nicco915/cater-v2-p3`，从该分支最新提交复验。回传报告 `62b740a` 是本轮修复前的对照。验收分为合成回归、真实 DeepSeek 合成票、Windows 渠道与回退演练，以及获授权后的真实订单 A10。每次记录实际提交号。

## 1. 独立环境

在专用 Windows 克隆中执行以下 PowerShell 命令。实时渠道初始关闭，所有合成票写入新目录。保留现有 Lite 服务、配置和游标。专用 DeepSeek 密钥通过当前进程的 `DEEPSEEK_API_KEY` 注入。回传时仅提交脱敏报告，密钥、业务原件、完整会话与日志留在本机。

```powershell
git fetch origin refs/heads/Nicco915/cater-v2-p3:refs/remotes/origin/Nicco915/cater-v2-p3
git switch --detach origin/Nicco915/cater-v2-p3
git rev-parse HEAD
git status --short
py -3 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
$env:PYTHONPATH = "src"
& $py -m pip install -e '.[dev]' -r plan/agent-v2/requirements-p0.txt
& $py -m pip check
& $py --version
& $py -m pip show claude-agent-sdk
docker info --format '{{.ServerVersion}} {{.OSType}}'
docker build -t cater-agent-v2:p0 docker/agent-v2
docker image inspect cater-agent-v2:p0 --format '{{.Id}}'
$run = Join-Path $env:TEMP ("cater-v2-acceptance-" + [guid]::NewGuid())
New-Item -ItemType Directory $run | Out-Null
```

确认 SDK 0.2.195、随附 CLI 2.1.348、Docker Desktop WSL2 Linux 容器、固定镜像、模型 `deepseek-flash` 和端点 `https://api.deepseek.com/anthropic`。记录 Windows 版本。测试账户有符号链接权限时执行全部链接用例。缺少权限时，目录用例改用实际 Junction，文件链接用例以 WinError 1314 为由跳过。记录跳过项，具备权限后补测文件链接。

## 2. 回归与合成验收

```powershell
& $py -m pytest -q -ra tests/agent_v2
& $py -m pytest -q -ra tests/agent_v2/test_p2_acceptance.py
& $py -m pytest -q -ra tests/agent_v2/test_p3_workflow_qa.py tests/agent_v2/test_p3_scheduler.py tests/agent_v2/test_p3_channels_delivery.py tests/agent_v2/test_p3_daemon_rollback.py
& $py -m pytest -q -ra tests/core/test_template_writer.py -k 'storage_types or zero_rows or single_and_extended'
```

本轮 macOS 参考结果为 V2 全套 278 项通过。记录 Windows 通过、失败、跳过及命令退出码。若窗口内有已获授权的本地回归夹具，再运行 `& $py -m pytest -q -ra tests/core tests/lite tests/golden`。报告说明缺失夹具、Windows 权限失败及已知旧 TGO 回归，不以模拟结果替代 Windows 实机证据。

## 3. P0 与 A9

按 [P0 Windows 步骤](plan/agent-v2/11-p0-windows-acceptance.md) 完成 W1–W3。可沿用本手册的 `$py` 和 Docker 镜像。W1 记录 SDK 实际工具、模型和可获取的出站证据。首次注入错误后应成功重试并读出 TEST-482、USD 55.90。强制超时容器须清理，下一次执行成功。W2 检查同名票隔离、只读源文件和候选、宿主文件与凭据隔离、无网络及 Docker 不可用时拒绝。盲审应拒绝 USD 56.90。W3 两次独立进程重扫无新增 SDK 调用，COD 恢复使用原生成会话 B 票状态不变，审核使用独立且可恢复的会话。

额外验证新的票级启动封顶。

```powershell
$cap = Join-Path $run 'launch-cap'
& $py -m cater.agent_v2.p0 $cap init
& $py -m cater.agent_v2.p0 $cap extract --launch-limit 1
& $py -m cater.agent_v2.p0 $cap resume
& $py -m cater.agent_v2.p0 $cap resume
& $py -m cater.agent_v2.p0 $cap resume --answer COD
& $py -m cater.agent_v2.p0 $cap blind
Get-Content (Join-Path $cap 'a\workflow.json') -Raw | ConvertFrom-Json |
    Select-Object sdk_launches, launch_limit, responses, estimated_microusd
```

生成后应见 `sdk_launches=1`，待答重扫为 `waiting`。有答复的恢复和审核均返回 `launch_cap`，启动数保持为 1。正常流程再用默认 8 次复测。分别复跑次数和费用轮间门控，记录 `response_budget` 与 `cost_budget`。单轮 HTTP 重试计数和实际费用硬上限属于后续加固，报告分别记录已观测响应、token 和估算费用。

## 4. P1 与 P2 使用真实 DeepSeek

```powershell
& $py -m cater.agent_v2.workflow (Join-Path $run 'p1') 'parts-live' --init-synthetic
$env:CATER_P2_ACCEPTANCE_ROOT = Join-Path $run 'p2'
@'
import json
import os
from pathlib import Path

from cater.agent_v2.synthetic_p2 import create_all_p2_fixtures
from cater.agent_v2.workflow import run_ticket

root = Path(os.environ["CATER_P2_ACCEPTANCE_ROOT"])
(root / "fixtures").mkdir(parents=True, exist_ok=True)
(root / "runs").mkdir(parents=True, exist_ok=True)
fixtures = create_all_p2_fixtures(root / "fixtures")
for name in ("parts_unfamiliar_layout", "machine_unfamiliar_layout"):
    bundle = fixtures[name]
    result = run_ticket(
        root / "runs", bundle["ticket_id"],
        manifest=bundle["manifest"], business_type=bundle["business_type"],
        references=bundle.get("references"), confirmations=bundle.get("confirmations"),
    )
    fields = ("status", "reason", "sdk_launches", "repair_count", "validation_issues")
    print(json.dumps({"case": name, **{k: result.get(k) for k in fields}}, ensure_ascii=False))
'@ | & $py -X utf8 -
```

按 [P1 报告](plan/agent-v2/14-p1-report.md) 复验单票、错页、候选隔离、Git 批准与回退。按 [P2 报告](plan/agent-v2/16-p2-report.md) 复验 A1–A3 和 A9。记录生成与审核会话、冻结取证、候选只读比较、交付清单摘要，以及用 Excel 或 LibreOffice 重开适用模板后的字段、金额、单位与公式核对。错页和植入错误必须触发阻断并保留零产物证据。三级审核、自主升级、每次返修新建审核会话和最多两次返修需要各有证据。负例使用可复现注入，标明实际模型与脚本替身的覆盖范围。

本轮复验优先核对两张陌生票均返回 `complete`。配件应生成 1 份工作簿，整机应生成 2 份。整机重点核对数量与净重引用不同的来源单元格、序列号的双来源证据，配件核对独立复算使用一致的规则版本。若触发返修，记录失败阶段、校验码、修复次数和最后的发布结果。盲审重试要核对新会话、候选未挂载，以及与其他返修共用两次上限。未通过时保留零交付证据。Windows 实测结果与 macOS 真实模型结果分别记录。

## 5. P3 Windows 启停、渠道和回退

保留示例配置中的离线开关，在专用克隆内创建配置。若已有本地配置，先核对并备份，保留原文件。

```powershell
if (-not (Test-Path config/v2-trial.local.toml)) {
    Copy-Item config/v2-trial.example.toml config/v2-trial.local.toml
}
Get-Content config/v2-trial.local.toml
.\start-v2-trial.bat
Get-Content runtime/v2-trial/daemon-heartbeat.json
Invoke-WebRequest 'http://127.0.0.1:8781/' -UseBasicParsing | Select-Object StatusCode
```

确认使用隔离运行根、环回看板、专用进程和预期心跳。重复启动须拒绝。只停止本次 V2 试验的进程，复跑启动并记录两次心跳与进程信息。按 [P3 报告](plan/agent-v2/17-p3-report.md) 和 [切换回退手册](plan/agent-v2/09-production-cutover.md) 在隔离根复验以下场景。

| 编号 | 实机验证与通过标准 |
|---|---|
| A4 | 混排至少 10 张合成整机和配件票，单执行槽、预审优先、老票有进展、长期待答重扫零调用。长 SDK 步骤期间的独立收件已有合成覆盖：收件只在单次 `workflow.run_ticket` 内重叠，使用 `v2-intake-collect`，来件和答复落盘后才推进游标，停机等待在途收件，关闭收件后不再收取，当前步骤结束后不再启动后续步骤。复跑第 2 节的三条 P3 测试文件。2026-12-16 的合并验收未包含这条路径，Windows 复跑完成前实机项仍待验。 |
| A5 | 同名附件、错号、部分回复和重复回放只关联正确票。重启后仅澄清一次并在台账回读 COD。 |
| A6 | 同证据复用确认，模拟邮件补件后重启并重新审核。旧编号、审核及产物不得取得交付资格，票级预算保留。 |
| A7 | 文件占用、半成品、SMTP 结果不明、飞书上传断网及父组子票等待均应阻止误发。对账后只允许一次合并交付。合成用例覆盖邮件扫描中断且水位不前移、飞书历史超时且不写游标、本地共享冲突后重试、SMTP 连接重置后保留 sending 且不重发、飞书上传共享冲突后不二次上传。Windows 须复跑这些用例。真实飞书历史权限、错邮箱和实网断开仍待演练。 |
| A8 | 归档中断、文件占用、同来源重投和空闲恢复。演练停止、核对待发送回执及游标、仅移交可映射且未交付的票，验证单一消费者切回及无重复交付。 |

A4 可单独复跑 `& $py -m pytest -q tests/agent_v2/test_p3_scheduler.py -k a4_long_step_persists_reply`。执行证据需显示原 SDK 步骤尚未返回时，新票与答复已落盘，而第二张票还未启动 SDK。记录 Windows 重启后的游标和去重情况。真实飞书群历史权限、错邮箱和实网断开的证据仍需在授权的隔离试验渠道采集，无法采集时标记待验。

## 6. A10 实单与回传

A1–A9 所需证据和试单前检查满足后，由操作员明确授权一张真实新订单、收件目标和试单窗口。依 [切换回退手册](plan/agent-v2/09-production-cutover.md) 核对收件、答复、本人实际收到的附件、原件事实、双阶段审核、回执和归档，并演练回退。未获授权或前置项阻塞时，A10 保留待验。

回传 Markdown 报告。每条记录环境、实际提交、命令、预期、实测、脱敏证据位置、状态及失败原因。状态使用「通过」「失败」「待验」「阻塞」。至少逐项覆盖 W1–W3、A1–A10，附测试统计、跳过理由、SDK 响应与用量、费用口径、耗时和回滚结果。列出影响放行的每个缺口。会话 ID、票号和日志仅保留核对所需的脱敏摘要。
