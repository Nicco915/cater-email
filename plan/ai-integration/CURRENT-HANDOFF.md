# 当前精简交接（2026-11-14）

这是当前状态入口，完整设计见 README.md / contracts.md；历史证据见 dispatches.md、progress.md 和各 review。替代长聊天作为下一 session 的恢复上下文，历史不删除。

## 用户最新授权

全部未完成开发、返工、独立审计、后续新任务交给 **DeepSeek Harness**。Codex 只做计划、监控、审核与集成。保留 worktree，所有完成改动 commit，不自行 push。重大业务决定或外部服务阻断直接中断询问用户；日常实现自行推进。下一阶段换新的协调 session，避免两个协调者同时派发。

Run: `run_44a2168ffbe2`。当前协调终端 `term_1ae216ab-fb52-4262-9db4-480522306950`。主树 `/Users/nz/Downloads/cater`，本轮恢复前 HEAD17478b0。当前三个 worker 均已在 DSH 实际读取文件/分析代码（deepseek-flash/max），不是仅收到输入。用户刚完成登录，已可调用。

## 当前三个并行任务

|范围|Task|当前 Dispatch|当前终端|worktree|
|---|---|---|---|---|
|p2|task_41529181a99d|ctx_46fee4c0f357|term_90a696ff-3be2-4014-b93c-f74ad3a3bcb1|/Users/nz/orca/workspaces/cater/cater-ai-p2|
|p3|task_8f8abce679de|ctx_eafa1dcfdc44|term_5a59618d-6bf0-4454-9522-164a742ceac0|/Users/nz/orca/workspaces/cater/cater-ai-p3|
|audit|task_ab344e5d7298|ctx_595d7b56f9c7|term_453b96f2-3c88-4e45-a613-34c4179b1558|/Users/nz/orca/workspaces/cater/cater-ai-p3-audit|

1. P2：HEAD5b3b3ed，保留2c3f27e/4179a04/5b3b3ed；读 tasks/p2-total-audit-fix.md **全部及末节 be0ccff**。金额聚合/停止边界必须来自独立受控表头语义，不能由调用方列映射或纯数值拟合授权。Factor/Price Copy 反例、错 amount→UnitPrice/HS/ID/sets、旧正例与真正旧 v2 档均待最终验证。uv.lock 未跟踪保留，不能自动纳入。
2. P3：HEAD1763ad0，全部 P3 代码未集成；读 tasks/p3-review2.md。六项：在途 off/政策撤销、每个阶段取得真实时钟（含锁后/提交前）、请求语义版本到 stage/confirm 不漂移、提案 INSERT/link/event 与最终权威检查原子事务、摘要/metadata 类型预算先于转换递归、必要证据脱敏损失影响完整性。原四漏洞已独立复核修好，不能回退。worker 先发简明设计状态后自行实现。
3. 审计：HEADd2fe5e1，保留已有未提交 reviews/p3-independent/run_audit.py；只改该 reviews 子树。读 tasks/p3-audit-tool-handoff.md **末节618365c**。四个假 PASS 必须修观察器与 judge：拒绝后仍写提案、RuntimeError 当合法拒绝、TypeError 旁路当安全、ADV2 只有异常无事实仍 PASS。严格必填观测/类型、坏状态优先、已知业务错误与前后状态、ADV4 真实交错证明。保留历史发现，不能把旧报告改成未来 PASS。

当前执行以表格和最新续修任务为准；上方分项中的初始HEAD/原始任务书保留审核背景。P2续修交接为其ignored runtime/coordinator-p2-label-review-20261114.md，P3为runtime/coordinator-p3-final-boundary-20261114.md；审计仍runtime/coordinator-resume-deepseek-20261114.md。每份包含当前完整preamble和绝对任务路径。DSH自动hooks缺失，使用显式邮箱 `orca orchestration inbox --terminal dispatch:<当前ID> --limit 10 --full`，完成用当前精确worker_done；不得回用旧IDs。工作结束idle，协调者审核/取证后关闭精确终端，不批量关闭。

旧 Claude Dispatch 依次 ctx_11477b107a7d / ctx_d1728bc797b5 / ctx_09aa2d62a87d 已逐一 worker-stop，均 stopped、closed_agent_terminal、ptyKilled=true；旧 terminal 已移除，无重复实现进程。**同 Task+同 worktree** 手动续派，未 reset Run，未创建新 Task 隐藏错误。手动 dispatch 的 retry_of 字段为空，沿革在此明确保存。

## 可信基线和待审核集成

P3二审正式交付7f49a1c/b75aede/e9384ee，报告app652 passed/7 skipped；仍未集成。协调者独立复现stage构块后切off仍stage成功/context=True/事件1/任务0，以及调用前第二次执行授权检查推进601s后仍调用provider于00:10:01（deadline00:05:00）/提案0。新续修任务书 tasks/p3-final-boundary-review.md，旧ctx_22d5ae9f764a已worker_done；新Task/Dispatch需看随后回执。不是已发现错误交付，前置阶段权威仍须修复。

P2新标签续修已原终端实际读取新交接并工作：task_41529181a99d / ctx_46fee4c0f357；旧Task交付历史保留。收到补充证据msg_0fee172a7fac，51项为缺machine_mail.html等fixture；真实core退出码1。app的dotenv发现测试用隔离temp cwd与unset CATER_ENV_FILE，常规core/定向设不存在env；没有复制主树商业样本。后续不为缺样本重复全量跑。

P2正式交付0a66d5b，协调者对该树独立跑公开合成8例全部PASS/exit0（ignored runtime/ai-orchestration/p2-0a66d5b-independent-results.json）。但另独立复现 Part Code=Total: Seal Kit、qty=5、price空、amount=23，在前两行qty2/3、amount8/15后被吞，3→2且全pass；TOTAL AMOUNT: SEAL KIT同形。尚未验收，续修任务书 tasks/p2-total-label-review.md，需以最新follow-up回执为准，旧ctx_8131d4af9a6d已worker_done。P3 checkpoint7f49a1c+b75aede已提交，测试/完整交付仍待完成。

审计树交付工具修正34f82e0、报告/证据32d9348，后续 hardening 仍在提交。协调者独立证明 ADV-2 实际观察器的 submit 正确拒绝无 packet 形状被 judge 误判 FAIL，而自检伪有 packet 得 PASS；ADV-4 还缺正确锁串行化路径。完整续修要求见 tasks/p3-audit-review2.md，审计资产仍未验收集成。

主树已验收 P1/E 与 P2至55dc5f0；完整主树隔离测试1138 passed/3 skipped（缺pwsh），证据 ignored runtime/ai-orchestration/p2-main-full-tests.txt。P2 独审工具至bda6e4c，环境哨兵+16矩阵通过。**P2 后续漏洞修复、全部 P3、P3 审计资产均尚未验收集成。** 不把 worker 自报或 Task completed 当验收。

先审 P2 最终补丁/完整8例/兼容；通过才 cherry-pick其未集成提交。P3 修复完成后独立重放六项反例、审计 runner 对精确新代码、fake 正向链和 genuine v2 archive；审通过再集成，并按变更跑必要主树回归。跨树补丁冲突交原 worker 处理，不私自并行改业务。

P3 已用 msg_a8dcde28f205 发送六项修复设计并继续实现；协调者 msg_60e81699fa86 审核方向可行，补充最终写前新鲜时刻（不只锁后固定 tx_now）、deadline 等号过期、assisted→off→assisted 的 epoch 撤销、语义配置版本定义与可信幂等绑定。仅设计审核，不是代码验收。

真实旧 v2 合成档唯一例外授权路径：`/Users/nz/Downloads/cater/runtime/ai-orchestration/legacy-v2-synthetic-xvxfj7fb/`，只读/复制其无商业数据的 bytes 做回放，不重新生成冒充旧档。worker 其余主树 runtime、input/output、.env 一律不可读。所有测试清理全部 CATER_*，显式不存在 CATER_ENV_FILE，隔离 cwd，用 fake；不依赖空 env 阻止 dotenv。

## 不可削弱的质量边界

原材料/hash → 受控证据/作用域 → 已审核规则优先 → 模型仅建议 → 确定性 schema/闭包/全行覆盖/有限数值和业务核对 → 人审 → 不可变可信快照 → 原源重读执行/重试 → 现有固定模板写入/回读。模型不补造字段、不批准、不修改输出模板；规则记忆在版本化注册库，无模型聊天记忆依赖。重复料号保留物理行身份。O最终单价/P独立数量×单价核对，费用只分摊一次；ledger H单价、I空。只允许明确范围的两类残留审核，不全局忽略。

off/shadow/assisted 和版本权限贯穿全链；本票采用、通用规则启用分权；旧 schema2 冻结块必须按旧字节校验，新 schema3 禁止双重来源。process_job不调用模型。禁止真实业务模型/IMAP/SMTP/飞书外联与商业资料外发；Gate A 供应商/地址/数据范围/预算待用户选择。凭据只在忽略的 .env/0600，禁止钥匙串、日志、Git、任务书。禁止改 docs/testing-and-production.md。

## 下一阶段 / 新协调 session

P4/P5 **未启动**。旧带 Claude 标签的排队 Task task_dd57d3f2ffa8(P4)、task_f97cb6249b87(P5) 的提供者安排已由最新授权覆盖；依赖边的 completed 不等于 P3 验收，不能自动启动。后续全部使用 DSH，保留历史并在执行任务书中覆盖旧标签。

在 P2/P3 及审计验收完成、开始 P4 的阶段边界：

1. 本 session 更新此文件（集成 commits、已验证门禁、未解决项、当前句柄），commit 并停止派发。
2. 用 `orca agent launch --agent codex --worktree path:/Users/nz/Downloads/cater --surface terminal --prompt 'Read plan/ai-integration/CURRENT-HANDOFF.md and continue as the sole coordinator; all implementation/audit workers must use DeepSeek Harness.' --json` 启动**新协调** session，保存 receipt；不是 DeepSeek 实现 worker。
3. 新 session 读取本文件和 skills，核对旧协调 idle 后在自己的 live terminal 执行 `orca orchestration run-use --id run_44a2168ffbe2 --takeover-legacy --json`（遵循当时 CLI 帮助），确认 owner/mail 路由，再 check；不得 reset 或并行创建新 Run 隐藏历史。接管不成功则停止派发并报告，不双跑。
4. 新协调用审核过的离线 P3 接口派发 DeepSeek P4，随后 P5。Gate A真实提供者可独立等用户决定；P4离线不需因此停。真实四票最终业务/上传验收仍保留用户 Gate B/C。

当前仅保存精简交接并恢复任务；未声称已经创建下一阶段新 session，也未调用不存在的自动聊天压缩 API。
