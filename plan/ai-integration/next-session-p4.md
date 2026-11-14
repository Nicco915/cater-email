# 新协调session接管P4（2026-11-14）

你是目标新协调者，用户明确要求阶段边界换新session监控分发。旧协调者已完成本阶段审核/集成/验证；本次按下面的握手步骤核实接管后才退出派发。你不是实施worker，不创建新Run或重做P3。

## 2026-11-14重派修正

首次新session term_30efa0f6-972d-4eba-8889-65582a77dabb已启动，但旧文档误用--takeover-legacy，CLI拒绝：Legacy takeover is only available for the automatically adopted Run（request98bc03b1-6bb9-4848-be74-d79ef7d9f0c1）。目标Run的legacy=0，原owner仍旧term_1ae216ab-fb52-4262-9db4-480522306950，P4未启动，未改文件/重置Run。用户已明确要求重新派遣，复用同一个已空闲的新session，不再新开协调者。

重派握手现已完成：新session自己的普通run-use成功，旧协调独立run-show确认owner=term_30efa0f6-972d-4eba-8889-65582a77dabb、consumer_generation=2、legacy=0，见p4-coordinator-handoff.json。目标在握手后idle且未提前派发。收到最终“继续P4”提示后无需重复接管或再等确认，直接做下面第4步；第3步owner记录已由本次交接commit保存。以后换另一个session才重新按普通run-use核对，不使用legacy flag。

## 先接管再派发

1. 读本文件、CURRENT-HANDOFF.md、README.md、contracts.md、p3-review.md、p3-integration.json；按本机SKILL.md加载Orca orchestration/orca-cli版本匹配指南。凭据/.env/商业input/output/runtime不是恢复上下文。
2. 在你自己的live终端执行 `orca orchestration run-use --id run_44a2168ffbe2 --json`，再以run-current/run-show --full核对owner/mail指向你的真实句柄；不得以旧term_1ae216ab-fb52-4262-9db4-480522306950作from。本Run是legacy=0，不使用--takeover-legacy。握手成功并收到最终继续指令后才派P4；接管失败记录具体错误，禁止reset/新Run/双协调。
3. 记录接管回执，更新CURRENT-HANDOFF当前owner并commit。可把自己命名“P4协调 · DeepSeek实施”。再check处理邮件；旧worker均完成并已关闭，不重复拉起。
4. 从已审核最新main为P4建新Orca child worktree，复用ready Task task_dd57d3f2ffa8。其旧Claude标题/inline spec被2026-11-14全部DeepSeek授权覆盖；完整当前任务书是tasks/p4-deepseek.md。P5 task_f97cb6249b87仍pending依赖P4/E，不提前启动。

## 工作方式

Codex只做计划、派发、监控、审核、cherry-pick/冲突协调及计划文档；所有业务实现/返工/独审均DeepSeek Harness。用户已授权worktree/commit，默认不push。重大业务/外部选择直接终端询问，日常本地提交不再向用户确认。不要用内部Codex/Claude子代理替代DSH，不自行实现业务代码。

已验证入口 `dsh --profile dsh-tui`（已登录）。Orca terminal create在exact新树启动，manual dispatch到该handle，return-preamble但不inject；完整preamble+当前任务书/约束写其ignored runtime文件，初始提示仅“读文件”。长JSON留足预算，解析后只展示小字段；截断时用dispatch-show恢复，不盲目重复mutation。自动hooks缺失，worker显式读取dispatch邮箱并用当前Task/Dispatch/--from worker_done。旧完成邮箱send若dispatch_inactive，建立明确review follow-up保留依赖/历史，确认idle再复用；不复用旧ID/reset。

独立任务派发后结束turn等Orca唤醒，不poll/watch/sleep。收到用户指定check就执行。菜单按实际屏幕/精确范围处理，不改全局许可。Git worktree元数据通常在主树.git，worker提交会请求单次写权限；用户已授权，由协调者核对owned文件后放行。建/移除工作树用Orca登记，不让worker私下raw git worktree add。

## 验收与范围

完整执行README P4.1—4.5与tasks/p4-deepseek.md。公共ID绑定、server scope、模式代次/版本/plan守卫和确认事务内部采用能力已验收；UI不能恢复bundle/allowlists注入或直接decide/finalize采用。stage只是准备，采用须显式confirm建票；通用规则启用另行审核。来源/计算/检查/审批/快照/模板追溯完整，跨票与路径访问受控；Orca浏览器合成证明成功、失效/拒绝、模型off/不可用与CSRF/Origin/Host/转义。固定模板/输出列、hold/outbox与邮件权限不变，不加Feishu机器人。

最新main证据：1301 passed/3 skipped（缺pwsh）；P3实际main11/11业务+117矩阵PASS；P2兼容8/8 PASS。路径和commit映射见p3-integration.json。代码不变不重跑整套；P4新变更做必要验证。可用已安装解释器 `/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python`，终端关闭不删依赖；不要无故下载包。

测试清理全部CATER_*、隔离cwd，常规定向设不存在CATER_ENV_FILE；dotenv专测仅自己临时cwd可unset，不加载repo.env。商业fixture只主树本地使用，不复制给worker/模型。唯一主树runtime例外是已授权纯合成legacy-v2-synthetic-xvxfj7fb，优先已提交copy且不重生成bytes。禁止改docs/testing-and-production.md。

P3只离线完成，真实provider Gate A（服务/地址/数据范围/预算）仍待用户；P4离线可继续。Gate B真实业务、Gate C实际上传仍需用户；真实四票验收未完成。fake/评分自检不是生产验收。完整计划、review与历史必须保存，完成改动commit。
