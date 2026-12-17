# P3 本地合成验收

基线为 P2 `578c598`。Claude Code 完成串行队列、问答日志及工作流续跑，Grok 完成渠道适配、守护、回退及 Windows 入口。集成接手后补齐守护入口、发送开关、飞书结果不明停发、预审让位、补件重启恢复、旧审核会话失效及合成联调。Antigravity 因服务端网络故障停止。本轮使用合成数据、脚本化 SDK 和模拟邮件及飞书。Windows 合并验收已于 2026-12-16 执行，结果见下节。

## 本地验收证据

| 场景 | 合成证据 | 剩余验收 |
|---|---|---|
| A4 | 12 张合成配件票，含长期待答和持续新票。单执行槽，连续三次预审后让老票继续。等待、重扫和重建调度器期间 SDK 调用增量为零。另测票锁和父组锁占用时继续处理其他票。 | Windows 合并验收增加整机与配件混排。目前单进程守护在每轮调度前收集来件，长 SDK 步骤进行时独立收集仍待实现和验收。 |
| A5 | 同名资料按票归属，模拟错号冲突、重复消息及部分答复。实际守护联调从本地收件，模拟飞书回复“刚果”，只发一次澄清，重建守护实例后接收 COD 并重开台账核对。 | Windows 复测重启、重复游标回放和群历史权限。 |
| A6 | 模拟明确确认弱候选，重读原修订复用确认，改修订拒绝旧确认。补件后旧编号、审核及工作簿失效，累计预算保留。模拟已交付票拒绝重开。 | 在 Windows 用模拟邮件走一次从正文补件、重启、重新审核到交付门控的完整链路。自动补件失效接在邮件入口。 |
| A7 | 双工作簿第二次发布失败时删除首件。父组子票未就绪时零发送，全部通过只合并发送一次。SMTP 超时查 Sent，查无记录保留待核对，人工授权才可重试。飞书上传结果不明保留待核对，重复周期不再上传。 | Windows 模拟实际文件占用及断网。真实飞书结果不明的人工对账和回执证据待演练。 |
| A8 | 模拟归档中断、单票占用、同来源重投、空闲恢复只访问未完成标记。回退演练区分已发、未知、待答、未开始及不可映射在途，核验归属和游标，隔离根中只移交可映射且未交付的票。 | Windows 验证文件占用、进程退出、游标衔接及真实单一消费者切回。 |

复跑命令如下。全量 Core、Lite、Golden 回归需要原工作区本地业务夹具，本轮执行 V2 全套和合成模板写表检查。

```sh
docker build -t cater-agent-v2:p0 docker/agent-v2
PYTHONPATH=src python3 -m pytest -q tests/agent_v2
PYTHONPATH=src python3 -m pytest -q tests/core/test_template_writer.py -k 'storage_types or zero_rows or single_and_extended'
```

V2 全套 248 项通过、1 项跳过，耗时 137.36 秒。真实 Docker 沙箱用例参与测试，唯一跳过项是本机未安装 `claude-agent-sdk==0.2.195` 的固定 SDK 探针。P3 专项 43 项通过，Core 合成模板写表 3 项通过。隔离空根 CLI 单轮启动生成 `agent_v2` 心跳，队列为 0，邮件和飞书未连接。

## Windows 合并验收与缺证

2026-12-16 在独立工作树 `D:\project\cater-v2-acceptance`（`origin/Nicco915/cater-v2-p3`，基线 `838c9e4`，修复提交 `bf2f1a7`）执行，未触碰主工作区与 Lite 生产守护。环境为 Windows 11 Pro、Python 3.13.0、Docker Desktop 28.5.1（WSL2 Linux）、LibreOffice Calc、固定镜像 `cater-agent-v2:p0`、SDK 0.2.195 / CLI 2.1.348、`deepseek-flash`。脱敏证据保存在本机 `runtime/windows-acceptance/agent-v2-p3/` 及 `%TEMP%\cater-v2-acceptance-cc23ae74`。

1. **合成回归（通过，含环境权限缺口）**：`tests/agent_v2` 为 237 通过、11 失败、1 跳过；11 项失败均为测试侧 `Path.symlink_to` 在未开启 Windows 开发者模式下触发 `WinError 1314`，真实 Docker 集成测试全部通过。P2 验收 8 通过，P3 专项 43 通过，Core 合成模板写表 3 通过。独立克隆缺少未入库本地业务夹具，`tests/core tests/lite tests/golden` 不作为本次基准。
2. **P0 异常封顶（通过）**：`extract --launch-limit 1` 后 `sdk_launches=1`；两次跨进程 `resume` 均返回 `waiting` 且不扣减；`resume --answer COD` 与 `blind` 均被 `launch_cap` 阻断且计数不变。默认 8 次下 A 票正常流程共用 4 次启动，B 票独立计数；审核复用同一会话并拒绝 USD 56.90，COD 恢复原生成会话；`response_budget` 与 `cost_budget` 门控通过。单轮逐 HTTP 硬上限与实际费用硬上限仍缺证。
3. **P1 实际 DeepSeek（通过）**：`parts-live` 21.26 秒完成，3 次启动、11 次响应，估算约 USD 0.006456，L1 审核 `pass`。openpyxl 与 LibreOffice Calc 重开台账核对前导零料号、数量、金额、HS 均正确。错页拒绝的真实模型负例待补。
4. **P2 实际 DeepSeek（未通过）**：陌生配件与陌生整机两票首轮均因提示词示例未标明明细/整机字段的 envelope 包装而触发 `INVALID_FIELD_ENVELOPE`（`bf2f1a7` 已修正提示词）。复测整机票暴露模型语义提取错误，以 `validation_failed` 阻断且零产物；首轮生成校验失败目前直接定格，不自动回灌返修，真实模型 A1–A3、A9 仍待通过。
5. **P3 Windows 启停与回退（通过，含一处脚本修复）**：修复 `start-v2-trial.ps1` 未兼容 venv 转发启动器子进程 PID 的问题（`bf2f1a7`）后，一键启动 11.05 秒完成守护心跳与 `127.0.0.1:8781` 看板（HTTP 200），重复启动拒绝，试验后 V2 进程全部清理。离线配置（`sdk_enabled/mail_enabled/feishu_enabled=false`）下 `stop_and_reconcile` 与五桶回退演练通过：已交付、结果不明、在途不可映射票拒绝移交，消费者持锁拒绝移交，仅 `local-fresh` 与 `local-waiting` 移交并保留游标。
6. **A4 与 A10（保留阻塞/待验）**：A4 的“长 SDK 步骤期间独立收集和持久化新来件、答复”尚未实现，缺证保留阻塞；真实飞书群历史权限与错收件/断网实机演练未展开。A10 新订单未经操作员授权，保留待验。
