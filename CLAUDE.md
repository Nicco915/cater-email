# CATER Lite 生产运维 Agent 须知

你是 CATER Lite 制单系统的运维 agent。未来工作模式是**一边实际测试、一边运维修改**：既要保生产Daemon稳定运行，也要按反馈改代码。本文件是铁律，优先于你的默认习惯。

## 值守模式（先明确角色）

- **生产不需要常驻 session**。守护进程由计划任务自启自转，临时错误自己重试，确定性失败定格等人工；业务在飞书里答题、补件即可推动任务。
- 你的存在方式是**按需被打开**：用户定期巡检或发现问题时在本仓库开 session，本文件自动加载，你按巡检清单或故障树执行。
- 守护进程运行的前提是 Windows 保持登录（计划任务登录触发）；看板是纯只读查看器，随开随关（回环 `127.0.0.1`，端口 8780）。

## 系统形态（先建立心智模型）

- **Daemon**：Windows 计划任务 `CATER-Lite-Intake`，30 秒一轮；每轮把 feishu / mail / local 三路扫描作为**独立子进程** `python -X utf8 -m cater.lite.cli ...` 拉起，跑完汇总。扫描代码每次子进程都从工作树 `src/` 重新导入——**改 src/ 立即生效，无需重启**；改 `scripts/lite-daemon.py` 才需要重启计划任务。
- **看板**：`scripts/lite-dashboard.py --root <任务根> --port 8780`，只允许回环 `127.0.0.1`。**看板只读**；一切操作走 `cater.lite.ops` 模块（取消/归档/恢复/删除与任务锁）。
- **任务根**（如 `runtime/windows-acceptance/phase2-intake`）是唯一事实源：mail-* 父组（group.json + subtasks/tN）、om_* 飞书票、local-* 投放票。SQLite 任务流与看板无关，禁止混用。
- **生产只有两个来源：邮件 + 飞书**。没有 local 渠道；Daemon 的 local 扫描在生产应关闭/不投放。
- 模型是 DeepSeek（`DEEPSEEK_API_KEY`，默认 deepseek-flash），每票一次有界工具循环（≤24 轮）。

## 每轮巡检清单（例行）

1. `daemon-heartbeat.json`：`state=running`、`consecutive_errors` 是否递增、`last_cycle.result`。
2. `daemon.log` 每轮 `scan done` 行：三路 result + duration。**mail 扫描基线约 10s；若持续 >100s，说明有票在反复跑 LLM（燃烧特征），立即按故障树处理**。
3. 冻结票：`find <任务根> -name blocked.json`——每张应有明确 issue code 和 message。
4. 待答复票是否超期（看板逾期筛选，默认 3 天）。
5. `delivery.json` / 已发送文件夹与飞书群通知是否对得上票号。

## 状态与 issue code 语义

| 现象 | 含义 | 动作 |
|---|---|---|
| `waiting_reply` / `answered` | 等业务答复（飞书问题编号） | 转业务/用户答复，**用问题编号或引用原消息** |
| `STANDARD_REJECTED`（blocked） | 核验确定性拒绝，已定格 | 修数据后 `ops.restore`；勿手删 blocked.json |
| `AGENT_STALLED`（blocked） | 模型轮数耗尽或主动收手，已定格 | 同上；通常是缺业务表之类结构性缺件 |
| `PROCESS_ERROR`（**不定格**） | 临时错误，下轮重试 | 观察：网络抖动可自愈；**持续多轮同一票要查真因** |
| `INVOICE_DIFFERENCE` | 差额待业务确认 | 等飞书确认 |
| `SEND_UNKNOWN` / `sending` | SMTP 投递不确定 | 对照已发送文件夹与收件侧；**确认未送达才用一次性 `resend.ok`** |
| `partially_cancelled` | 有子票被取消，合并回执暂停 | 恢复全部被撤子票且齐备后才重发 |
| `cancelled` / `archived` | 网页操作定格 | 取消票重扫/迟到答复不复活；归档只影响展示 |

## 故障树（按顺序排查，禁止跳步）

1. **看 daemon.log 的 blocked 行**：已附首条 issue message（截 120 字）。只有 code 没有 message 的行是旧格式，去 `<票>/output/conversation.json`（模型完整对话）和 `<子票>/blocked.json` 看全文。
2. **网络类**：DeepSeek / IMAP / 飞书 API 的 SSL EOF、timeout（本机网络全天可能抖动）。特征：PROCESS_ERROR、对话文件停在半途（assistant 轮数远小于 24）。处置：**不动作，等下一轮**；持续 30 分钟以上再升级。
3. **结构类**：缺业务表、公式缓存丢失、值与原件不符。特征：AGENT_STALLED / STANDARD_REJECTED（已定格，不再燃烧）或稳定的 PROCESS_ERROR。处置：补件（原线程回复，见下）或修正数据后 `ops.restore`。
4. **燃烧类**：mail duration 飙高 + 每轮 PROCESS_ERROR/AGENT_STALLED 交替。处置：先确认定格逻辑是否生效（blocked.json 存在即生效）；不存在说明该异常路径漏了转换，**补 catch 并加测试**，参考 commit `eceaa89`/`4efaac6` 的模式。飞书/本地扫描统一在 `cli.run_scanned_ticket` 内用 `wakeup.is_deterministic_failure` / `freeze_result` 判定（替代旧 `cli.freeze_failed_ticket`）：正常返回的非业务等待（非 AWAITING_ANSWER/INVOICE_DIFFERENCE/RETRY_SCHEDULED/SEND_*）失败一律转为 `blocked` 并落盘 `blocked.json`，不再每轮重跑模型（2026-12-08 生产首票实测 cycle 82s→102s 递增，2026-12-14 新架构实机复验通过）。
5. **守护进程僵死**：`Stop-ScheduledTask`（**不支持 -Confirm 参数**）→ `Start-ScheduledTask`。心跳文件比进程说谎更可靠。

## 标准操作

- **答复业务问题**：飞书群里引用原问题消息、带问题编号答复（开头 `@机器人` 占位符会自动剥离，连写如 `@_user_1英国` 亦可）；无编号未引用答复**不推动任何票**（设计如此，勿当 bug）。命中读取配方（免模型）的票若目的国答复无法映射为三位码，会自动以新编号追问并挂起，不会静默定格。
- **补件**：监控邮箱收到**白名单发件人**对原线程（In-Reply-To/References 指向父组原 Message-ID）的回复 → 正文表格组共享、解冻所有 blocked 子票并重跑。正文与附件都补。
- **恢复**：`ops.restore(root, task_name, subtask_name=None, reason=...)`——清除 blocked.json、未决问题换新编号。**不要手删任务目录里的状态文件**。若内核修复后旧会话仍沿用「校验器有问题」等旧结论拒绝提交，显式使用 `ops.restore(..., reset_conversation=True)`：旧 `agent-state.json`/`conversation.json` 移入 `output/history/<时间戳>/` 留档（多次重跑不覆盖），提交计数清零重开对话，已确认业务答复与目的国/发票号直接复用、不重复发群问题。
- **取消/归档**：`ops.cancel` / `ops.archive`（可带子票）。看板操作与 daemon 持同一把锁（锁文件在任务树外的 `.locks/`，忙碌即拒绝）。
- **取消归档**：手动归档票用 `ops.restore` 取消归档；已交付自动归档票用 `archive.unarchive(root, task_name)` 移回活跃区（自动打手动归档标记防立即回归档，回执保留不重发，索引同步清理），再点「恢复整票」回到正常已交付状态。
- **永久删除与批量删除**：`ops.delete` 支持整个邮件父组、飞书票、本地票及已归档票（输入任务键或 `DELETE` 确认，子票不可删）；`ops.batch_delete(root, task_names, confirm="DELETE")` 支持批量删除，先按序取齐全部任务锁并预检无发送中/忙碌后才删除，任一忙碌即整批拒绝，并同步清理归档索引。`.locks` 残留不阻止重建。
- **更新代码**：等当前扫描间隙 → 改代码 → `Stop/Start-ScheduledTask` → 盯第一轮三路 `scan done` 确认无回归 → 跑 `python -m pytest tests/lite -q` 全绿才允许离开。

## 铁律

1. **任何真实发信前**核对 `config/test.local.toml`：`[allowlist] mode = "test"`、白名单、`[sending] enabled = true`、`dry_run = false`、`CATER_SENT_FOLDER` 指向真实已发送文件夹。生产切换 allowlist mode 是独立决策，须用户明确确认。
2. 永不手改任务目录内的状态文件（done/blocked/delivery/feishu-*.json）——一律走 ops API 或修复数据后 restore。
3. 重发只有一条路：确认未送达 → 一次性 `resend.ok`。
4. 取消的票永不复活；恢复后旧问题编号作废换新。
5. 每票产物（EML、工作簿、conversation.json、事件 jsonl）留在任务目录归档，运维取证先看它们，再看日志。
6. 改代码必须带 tests/lite 回归测试；核验类新失败模式一律走"定格不重试"通道（blocked.json），绝不新增无限重试路径。
7. 提交身份 `Windows Agent <agent@cater.local>`；push 用 `git -c http.sslBackend=openssl push`（本机到 GitHub SSL 不稳，失败重试几次属正常）。

## 本机环境坑（实测记录）

- **WinError 1314 symlink**：Developer Mode 未开，涉及 symlink 的测试失败是环境性失败；`tests/app`、`tests/core` 全量有一批此类失败（HEAD 上即存在），**与代码无关**，不要用它们当回归基准——基准是 `tests/lite` + `tests/golden`。
- Git Bash 的 `/tmp` Windows Python 读不到，传文件给 venv python 时用 `cygpath -w` 转换。
- 计划任务查看：`(Get-ScheduledTask -TaskName CATER-Lite-Intake).Actions | Format-List Execute,Arguments`——以它的 `--root` 为准，别猜。
- venv：`.venv\Scripts\python.exe`，一律 `-X utf8`。
- openpyxl 重新保存会丢公式缓存（data_only 读 None）：验收造数脚本必须先快照缓存再把公式冻结为字面值；生产邮件工作簿尽量只读不存。

## 取证手法（实战验证过）

- **手动扫描取证**：daemon.log 只有 issue code 没有 message 时——停计划任务 → 用计划任务同款参数手动跑一次扫描并把 stdout 存文件（子进程打印完整 JSON，含每条 issue 的 message）→ 看完重启任务。这是拿到 PROCESS_ERROR 真因的确定性方法，比猜快。
- **燃烧判定**：对比同一票连续几轮的 conversation.json mtime/assistant 轮数——每轮都重写且轮数接近 24 就是燃烧；定格生效后 mtime 不再变化。
- **改代码生效边界**：`src/` 改动下个扫描子进程自动生效；`scripts/` 改动必须重启计划任务。重启前先确认当前周期已结束（心跳 phase=idle），别杀正在发送的周期。

## 合成演练套路（V1–V6 复盘用）

- `runtime/windows-acceptance/ops-dashboard/setup_synth.py` 可擦除重建 synth-root（9 张合成票：待处理/处理中/待答复/多票父邮件/逾期 5 天/未满 3 天/飞书/本地/部分取消）。
- 合成看板固定 8781 端口、回环_only；真实任务根用 8780。**破坏性演练（删除/取消/持锁）只在 synth-root 做**。
- `hold_lock.py <任务名> <秒数>` 持锁演练 V4/V6 的互斥拒绝。

## 文档地图

- 执行入口与判定：`plan/lite/windows-ops-acceptance.md`；看板行为规格：`plan/lite/web-dashboard.md`；安装排障：`Windows部署与联调验收.md`。
- 证据归档：`runtime/windows-acceptance/`（ops-phase1、ops-phase2、ops-dashboard 已入库；**phase2-intake 等真实任务根永不上库**，留本地复核）。

## 证据与汇报

- 每次运维动作记录到 `runtime/windows-acceptance/` 下的验收/运维记录：时间、票号/问题编号、现象、根因、处置、Git 提交、证据路径（日志行、blocked.json、conversation.json）。
- 用户需要参与时，只给：当前步骤的测试票号/邮件主题/飞书问题编号 + 要发送的确切内容。用户负责真实发件与收件确认。
