# P3 审核记录

## 最新结论：2026-11-14 P3离线阶段验收通过并集成

source ba8088b（15个业务checkpoint）→main 7f9b22a；审计source cb8db66（14个checkpoint）→main 1e8473a。完整源/main映射、验证与终端关闭回执见p3-integration.json，历史发现/未通过报告均保留。没有push。真实provider未接通，不冒称商业/生产外联验收。

协调者代码复核与独立实际ba8088b门禁：11条业务全部PASS，117矩阵/环境/契约/工具自检PASS、exit0；采用旁路现在真实业务拒绝，正常stage→confirm仍采用且建票同事务。scope来源是明确合成持久plan seed，不以旧bundle参数TypeError代替业务拒绝。此前两个最终时间/授权窗口也已独立修好，保留全部负例和真正旧v2档。

集成后主树42a09e6完整tests：**1301 passed、3 skipped、exit0、101.44s**；3跳过仅缺pwsh。运行自独立/tmp cwd，清理全部继承CATER_*，PYTHONPATH显式main/src；dotenv发现测试只用自己的临时env，未加载主树.env。P3实际main门禁11/11+117矩阵全部PASS、exit0；P2在P3集成后的公开CLI兼容门禁8/8 PASS、exit0，POS-1实际4.39/4.25、原吞行拒绝零写入均保持。证据分别ignored runtime/ai-orchestration/p3-42a09e6-main-full-tests.log、p3-42a09e6-main-audit-v5-results.json、p2-post-p3-42a09e6-main-results.json。随后1e8473a只更新历史审计报告/旧基线结果元数据，无业务或runner代码变更，未无意义重复整套测试。

P3与审计worktree原commits保留，两精确owned DSH终端均在worker_done和idle证明后关闭、ptyKilled=true。registered2925cef审核基线保留用于追溯，不是实施分支。下一阶段P4可基于已验收离线接口推进；真实provider Gate A、实单业务Gate B与目标上传Gate C仍待用户，默认off/无真实模型或邮件外发。新协调session按CURRENT-HANDOFF.md接管，所有P4/P5实施与独审仍DeepSeek Harness。

## 2026-11-14：2925cef最终窗口修好，实际完整独审仍未通过

协调者以真实AppService/SQLite和fake合成kit独立重放：构块后off现在MappingConfirmationError、context=False、stage成功事件0、任务0；第二次调用授权检查推进601s现在provider调用0/提案0。2925cef这些修复成立，P3仍未集成。

审计树4d0eb81的v4 runner针对干净实际2925cef运行--include-business，exit1。证据ignored runtime/ai-orchestration/p3-2925cef-audit-v4-results.json与.log。环境/102矩阵/契约/工具自检PASS；ADV-1C/2/3/COV-1A/PUB-1 PASS。ADV-4高：stage后独立ProposalStore.decide_proposal(adopt=True)仍adopted/任务0；构块钩内独立决定也adopted，后续stage虽拒绝，采用事实已越过确认权威。没有错误建票/交付，但仍违反采用权限契约。tasks/p3-adoption-authority-review.md交原DSH树修，模型采用须与确认建票同一受控事务，任意conn/布尔参数不是审批。

ADV-1A/1B与COV错误来自审计资产调用已删除的客户端bundle/allowlists原型签名：TypeError不是业务拒绝，脚本rc1导致缺3case。协调者接受应用公共ID-only接口安全变更（本轮无已发布生产模型API兼容承诺），详见tasks/p3-audit-public-api-review.md；工具需证明精确移除的注入面+真实新支持路径/服务端范围/零副作用，不全局白名单TypeError。公共空服务端票域仍须真实ModelJobError+零job/provider写入。审计与实现分别原树续修。

新任务：实现task_33f485cceb49 / ctx_d61ec1f998df；审计task_e8f4d2223d80 / ctx_48d04318ebd8，均同原DSH终端读取新交接并已开始。实现设计msg_57d784fc7c22：公开decide对模型来源fail-closed，确认服务用私有本次能力在同一事务采用；协调者要求能力绑定真实已验权调用/连接/票域，不凭caller字段相等授予权限。设计通过不代表代码验收。未reset/提前P4/P5；主树P2的1190/3与8/8验收保持，无P3合入/push。

## 初审9b8c576：未通过，尚未集成

源提交a7371cb/82a17a4/623d85e/acb42b2/9b8c576，worker报告离线范围交付和49项新增测试。首次worker_done缺dispatchId被Orca拒绝，随后ctx_f5a4149bddad正确补报succeeded；这是回报参数问题已纠正，不代替代码验收。

协调者从/tmp清除CATER_*后独立合成复现：

- 当前off，route_candidate(mode=assisted)仍提交pending job。
- 尚未完成的pending job可通过record_suggestion(validated=caller)登记，再stage/confirm/process_job ready，proposal adopted而provider_calls=0、job仍pending。
- provider handler中可控时钟推进601秒，已过deadline/lease，pump仍succeeded/recorded（沿用调用前now）。
- 提交后篡改合成源再pump，provider被调用后抛UnboundLocalError，job留succeeded/none。

另代码审核发现profile-bound已知规则全部被路由跳过、发布原子/恢复及并发额度和响应有界处理不足。详细修复要求tasks/p3-review1.md。P3继续原Claude树返工，不cherry-pick、不启动P4，真实provider仍待Gate A。

## 独立审核 eb02f9f 已回报

固定9b8c576、只新增reviews/p3-independent，未改业务代码。11条verdict覆盖合法CLI正例及成对scope/引用防线；新增ADV-1A/1B（外部bundle到fake provider后才拒/空scope仍调用）、ADV-2（裁剪不完整输入可被采用）、ADV-3（遗留finalize公开adopt旁路）、ADV-4（stage决定竞态）四组发现。全部合成与离线fake，未发生真实数据外发。

原P3树返工任务合并修复，完整边界与对ADV-2的首版fail-closed处理已追加p3-review1.md。独立审核资产尚未合入；原始报告事实保留，不以discovery脚本成功执行当安全回归通过。P4继续等待审核门禁。

审核工具d2fe5e1已交付严格子进程执行器/manifest/checkout选择，但协调者4项独立判定调用证明仍误报PASS：拒绝+越权写、RuntimeError假拒绝、TypeError旁路错误、仅stage_error且其他观测缺失。具体事实与所有judge/观察器完整schema/坏状态优先要求已追加p3-audit-tool-handoff.md；继续同审核树补强，暂不集成资产。业务返工不受此工具交付状态影响。

## 二审1763ad0：原4项修复，仍未通过

源新增c92613b/e7c8121/1763ad0，worker正式worker_done已收到，尚未集成。协调者独立重跑原反例：off参数现在ModelJobError/0 jobs；pending validated现在ModelJobError/0 proposals；601秒回调现在running/none/0 proposals（待deadline恢复）；坏源现在failed/rejected/0 provider calls。

另独立复现3项：handler中切off后仍succeeded/recorded并登记1提案，切回assisted可stage；2作业长回调后第二作业已过期但仍被调用，provider_calls=2；profile目录版本模拟2→3后，旧job的catalog digest已不符仍可新stage成version3。代码复核还发现发布INSERT与job指针分事务的权威窗口、事务前旧时刻、无界repr/metadata与必要脱敏完整性问题，详见tasks/p3-review2.md。继续原Claude树返工，P4不启动、无真实模型流量。
