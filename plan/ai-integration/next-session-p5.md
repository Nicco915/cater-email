# 下一阶段 P5 接续入口（2026-11-15）

P4 **离线范围已验收集成**，不需要继续返工或重复接管 P4。用户要求下一阶段更换协调 session；当前 P4 协调者只准备本文件，不启动另一个协调者、Run 或 P5 worker。本文件不是已经完成协调权转移的证明。

## 先读与核对

完整阅读 CURRENT-HANDOFF.md、README.md、contracts.md、p4-integration.json、p4-review.md 和 tasks/p5-deepseek.md；保留历史失败事实。加载 orca-cli / orchestration 技能及当前二进制指南。全部实施、返工和独立审计继续 DeepSeek Harness，Codex 只计划、监督、审核和集成；无内部 subagents。默认不 push。

现有 Run `run_44a2168ffbe2`（legacy=0），当前协调 handle `term_30efa0f6-972d-4eba-8889-65582a77dabb`、consumer_generation=2。不要 reset/创建 Run/自行启动另一个协调者。只有用户明确把已启动的新 live session 指定为下一协调者之后，才依当前 Orca 指南完成同 Run 的普通接管与 run-current/run-show 验证；**不要用 --takeover-legacy**。旧 P4 接管已完成的事实不代表一个新 session 自动拥有 Run。记录真实新 owner/generation；不得在双协调状态下派发。

## 已完成与固定基线

- P4 source `aca92a777ee9ecca4de3923805d2012419b84d66` 的 15 个业务提交已按序映射到 main `5fa6a3c..6ea6df3`；精确映射 p4-integration.json。
- 独审 v5 `529a902→82710e7`：严格 9/9 probes、84/84 fixed checks、exit0；协调者对冻结源完整复跑同样通过，真实 HEAD/import/src+tests/raw 绑定完整。
- 视觉补采 `731f542→ce305a7`：70 张真实 1440×900 viewport、16 场景，协调者检查哈希/尺寸/唯一性及关键下方视口；原错误拼接图未覆盖且明确无效。报告 reviews/p4-independent/v5-browser-followup/REPORT.md。
- 主树全量回归 **1345 passed / 3 skipped（仅缺 pwsh）/exit0**：1331（排除 config）+14 config 独立进程，无重复计数。P3 **11 business +117 matrix/环境/契约/工具 PASS**，P2 **8 compatibility PASS**。原 P3 1301/3 历史证据不改写。
- full tests 开始 main82710e7；期间697451c只添加任务书，后续测试元数据697451c。随后只添加审计视觉证据/协调计划，src/tests/docs/runner 未变。无需仅因计划 commit 变化重跑全套。
- 证据 ignored runtime/ai-orchestration/p4-aca92a7-coordinator-v5/、p4-82710e7-main-regression/、p4-browser-followup-coordinator-review.json。商业 fixtures 只协调者主树本地使用，不传给 workers。

主树 `/Users/nz/Downloads/cater`。P4 实施 `/Users/nz/orca/workspaces/cater/cater-ai-p4` 和独审 `/Users/nz/orca/workspaces/cater/cater-ai-p4-audit` 的全部树/提交保留。两个精确 DSH terminal 已正式完成、idle 证明后关闭，ptyKilled=true；映射/回执在 p4-integration.json。不要向已关闭 handle 发送新任务；生命周期操作用 Orca，不 raw worktree 删除或 reset。

## P5 允许推进与仍开放的 Gate

现有 task `task_f97cb6249b87` 保持 blocked，原因已更新为阶段/新 session 边界，**不是 P4 未通过**。新协调权确认后，核对 E 资产及各阶段验收，在实际 reviewed main 新建独立 Orca P5 tree，更新该任务为 ready，按 tasks/p5-deepseek.md 派发 DSH。不要创建重复 P5/Run 或复用历史 completed Dispatch。先做 5.1–5.3 离线公开 Web/CLI/独立评测整合；独立审核仍 DSH。四票主机实单/Excel 实测属于协调者本地授权范围，worker 不读实单；新业务歧义直接问用户，不代做决定。

Gate A（真实 provider/endpoint/可外发数据/预算）未决，禁止真实模型、IMAP/SMTP/Feishu 外联。Gate B（实际业务歧义）及 C（用户关键字段/目标系统上传）保持开放；fake/scorer/pytest 和截图都不等于真实模型、真实四票、Excel 应用或上传验收。旧 batch-admin 下载仍 batch-scoped，候选审核证据链接才是 candidate-scoped，不混称。

固定输出/价格口径及权限边界不变：O 最终 vs I 原始单价、费用一次、ledger H 单价/I 空、重复行不合并；source scope/闭包/有限数值/源重读/不可变快照/最终时刻 authority 不回退。模型采用只能真实 stage→confirm 事务；stage 不是采用，规则启用独立审核。离线 --register-trace 只增加 UNRELEASED 独立目录，不解 hold、不改生产状态、不入 outbox、不发信。

## 执行惯例

DSH `dsh --profile dsh-tui`；若内建 worker launch 不支持，沿已验证 manual terminal+dispatch --return-preamble（不 inject）流程：完整当前协议/spec 写 worker ignored runtime，短 prompt 指向文件。显式 CURRENT dispatch 邮箱和准确 worker_done。completed mailbox 不可重用，必要 follow-up 保留父/依赖与失败历史。派出独立工作后结束 turn，等 Orca wake，不 poll/watch/sleep。提交菜单先核对 exact terminal/owned diff，再 allow once，不改全局许可。

可用 Python `/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python`。测试清全部继承 CATER_*、隔离 tmp cwd；通常设不存在 CATER_ENV_FILE，dotenv 专测独立进程仅允许自己的临时 cwd。禁止读取 worker 无权读取的主树 `.env`/商业 runtime，禁止修改 docs/testing-and-production.md，秘密不进任务/日志/Git。所有阶段结果如实记录，保存当前 handoff 并 commit。
