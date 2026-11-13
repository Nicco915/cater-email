# P3 审核记录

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
