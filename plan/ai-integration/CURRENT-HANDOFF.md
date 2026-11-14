# 当前精简交接（2026-11-14）

这是恢复入口。完整阶段计划在 README.md，质量契约在 contracts.md；历史 Task/Dispatch、复核反例与证据分别在 dispatches.md、progress.md、p2-review.md、p3-review.md 和 tasks/，不靠长聊天恢复。

## 最新授权与当前可信基线

用户要求：所有未完成及后续开发/返工/独立审计都交给 DeepSeek Harness；Codex负责计划、派发、监控和审核。独立worktree、所有完成改动commit、不自行push；重大业务/外部选择直接中断询问。下一阶段换新协调session，保持单一协调者。

主树 /Users/nz/Downloads/cater；Run run_44a2168ffbe2；当前协调终端 term_1ae216ab-fb52-4262-9db4-480522306950。

**P2 E.4后续修复已验收集成**：source6704871→main2e51699，五个checkpoint映射见p2-review.md。独立主树完整tests1190 passed/3 skipped（仅缺pwsh）、exit0/97.53s；公开CLI合成8/8 PASS、exit0。冒号商品身份反例均已阻断；两套真正旧v2源/块四文件与修复前归档逐字节一致。证据在忽略的runtime/ai-orchestration/p2-2e51699-main-full-tests.log、p2-2e51699-main-results.json、p2-2e51699-main-audit.log。

P2已完成Task task_41529181a99d / ctx_46fee4c0f357；精确DSH终端term_90a696ff-3be2-4014-b93c-f74ad3a3bcb1已关闭，ptyKilled=true。原cater-ai-p2树/commits保留，仅uv.lock未跟踪；不自动纳入/删除。此前P1/E及P2审计工具bda6e4c保持已验收。

## 当前P3与独立审计

所有工作树位于 /Users/nz/orca/workspaces/cater/，不私合其他树。

|范围|Task / 当前Dispatch|终端 / worktree|状态|
|---|---|---|---|
|P3采用权威续修|task_33f485cceb49 / ctx_d61ec1f998df|term_5a59618d-6bf0-4454-9522-164a742ceac0 / cater-ai-p3|2925cef最终两窗口已修好，实际独审新增decide采用旁路；续修中，未合入|
|P3审计公共API适配|task_e8f4d2223d80 / ctx_48d04318ebd8|term_453b96f2-3c88-4e45-a613-34c4179b1558 / cater-ai-p3-audit|v4实际2925cef门禁exit1；修旧接口调用与服务端scope证据；未合入|

P3最新任务书tasks/p3-adoption-authority-review.md，交接runtime/coordinator-p3-adoption-review-20261114.md；审计任务书tasks/p3-audit-public-api-review.md，交接runtime/coordinator-p3-audit-api-20261114.md。tasks/p3-final-boundary-review.md保留历史。协调者在e9384ee独立复现：①真实stage构块后切off仍写context/事件1、任务0；②最终调用授权检查推进601s，deadline00:05却在00:10:01仍调用provider、提案0。修最终stage事务权威和全部耗时工作之后的调用/认领时效守卫，保留原六项二审与真正旧v2档。原task_6fbf9d3d3fbb / ctx_22d5ae9f764a已完成，不能再往该邮箱送新任务。

P3此前六项要求详见tasks/p3-review2.md：模式/政策代次撤销、每阶段新鲜时刻、请求语义版本贯穿执行到确认、提案/job指针/事件同事务、有界类型预算先于转换递归、必要证据脱敏损失影响完整性。原四漏洞已修，勿回退；shadow不得升级。P3全部业务代码仍未集成main。

审计v4提交：34f82e0、32d9348、7ecf6a0、fc33ae9、252d903、a496ddd、bfa1a8a、4d0eb81。报告102/102矩阵与环境/契约/工具自检通过；原四假PASS已处理。二审tasks/p3-audit-review2.md涉及无packet提前拒绝的独立源/范围/完整对照事实，以及决定先/锁串行化/stage先三路独立观测。TOOL-REPORT.md、selfcheck-v2-results.json、observer-smoke-v2.json保留历史；临时fake修复副本仅证明工具分支可达，**不能代替实际P3业务验收**。下一步在实际固定commit上跑runner --checkout <P3树> --include-business --output <新证据路径>；默认必须全部PASS才exit0，不用collect-findings作门禁。公共API变更须证明支持路径，TypeError/RuntimeError不能算业务拒绝。

## 接下来执行

补充执行资源：协调者通过Orca登记只作读取/离线审核的基线树 /Users/nz/orca/workspaces/cater/cater-p3-audit-baseline-2925（worktree身份wt2:local:39f13815-f244-440c-8a8e-0378b93e8b70），精确HEAD2925cef1f8e7e2038e47c1fe14e4b912a054dddd、创建后status干净、setup skip、无实施agent。已发送审计任务作--checkout基线；禁止编辑/提交/自行移除。此前worker尝试raw git worktree add /tmp/p3-clean-2925cef的权限提示由协调者拒绝，实际未执行；本次用Orca管理生命周期，不需要用户介入。原P3采用权威8af867b已checkpoint提交，正式交付/验收仍待完成。

最新实际复核：2925cef已独立修好两处最终窗口，但v4对干净实际树完整11条业务门禁exit1：ADV-4 stage后公开decide可直接adopted/任务0（真实权限旁路）；ADV-1A/1B旧bundle参数TypeError、COV脚本旧API崩溃导致缺3case（工具适配错误）。不合入P3。续修任务书分别tasks/p3-adoption-authority-review.md与tasks/p3-audit-public-api-review.md；协调者明确批准ID-only应用绑定接口删除旧原型bundle/allowlists签名，但TypeError不能单独充当业务拒绝。新Task/Dispatch见上表；两者已实际读取新交接并工作。采用权限设计msg_57d784fc7c22已审方向可行，代码未验收。

1. 核对P3新交付和当前HEAD，独立重放两项最终窗口与必要旧反例；不把worker自报/Task完成等同验收。
2. 审核v4审计资产并对实际P3固定代码跑完整11条业务门禁；发现工具接口不匹配交原DSH审计树修，不能改业务迁就错误测试。
3. P3通过再协调集成，冲突交原worker处理；必要主树回归必须实际包含已验收P2修复。worker未获合并其他树权限。
4. 验收后再进入P4离线审核/追溯界面，P5回归/评测/真实四票；尚未启动。旧带Claude标签的P4 task_dd57d3f2ffa8、P5 task_f97cb6249b87提供者安排均被最新用户授权覆盖。依赖Task completed不是P3审核门禁通过。

## 隔离与质量边界

模型仅建议；已审规则优先；确定性schema/来源作用域/完整闭包/全物理行覆盖/有限数值与业务核对→显式人审→不可变可信快照→原源重读执行/重试→既有固定模板写入回读。通用规则启用与本票采用分权；重复料号不合并；O最终单价/P独立数量×单价、费用仅分摊一次、ledger H单价/I空；仅精确批准残留，禁止全局忽略。旧schema2块真字节重放，新schema3单一来源。process_job不调用模型。

Gate A供应商/地址/数据范围/预算仍待用户，禁止真实模型/IMAP/SMTP/Feishu或商业资料外发；Gate B业务决定与Gate C用户实际上传保留。凭据仅主树忽略.env/0600，禁止钥匙串/Git/日志/任务书。worker禁止读取主树商业input/output/runtime/.env；仅明确授权的runtime/ai-orchestration/legacy-v2-synthetic-xvxfj7fb/可读/复制，优先使用已提交合成副本，源/块bytes不得重生成。禁止改docs/testing-and-production.md。

测试清理所有继承CATER_*、隔离cwd、fake；常规定向用不存在CATER_ENV_FILE。专测dotenv发现时可在自己的临时cwd unset该变量，不能加载repo.env。main完整测试从/tmp移除CATER_*，本地使用主树已有fixture；不把商业fixture复制给worker。缺fixture的51项已由P2逐项举证，主树完整回归1190/3已消除该验证空缺。

## Orca与新session接管

DSH使用已配置dsh --profile dsh-tui（登录成功）；自动hooks缺失，显式邮箱 orca orchestration inbox --terminal dispatch:<当前ID> --limit 10 --full，worker_done用当前精确Task/Dispatch/--from。旧三Claude进程已精确停止/ptyKilled=true，旧记录在dispatches.md，无重复worker。已完成Dispatch若send报dispatch_inactive，创建明确的复核follow-up Task并保留依赖沿革，原终端确认idle后manual dispatch+短文件新preamble，不能复用旧IDs或重置Run。

P4阶段边界：先更新并commit此摘要，旧协调停止派发。用 orca agent launch --agent codex --worktree path:/Users/nz/Downloads/cater --surface terminal --prompt 'Read plan/ai-integration/CURRENT-HANDOFF.md; become the sole coordinator, dispatch all implementation/audit work to DeepSeek Harness.' --json 启动新协调session并保存receipt。新session加载skills、确认旧协调idle，在自己的live terminal按当时CLI帮助执行 orca orchestration run-use --id run_44a2168ffbe2 --takeover-legacy --json，核对owner/mail后check；失败则停止派发，不reset、不双跑。新协调仍由Codex监控审核，实施/审计均DSH。

当前仅压缩为本持久交接；尚未创建P4新session，未声称调用不存在的聊天压缩API。
