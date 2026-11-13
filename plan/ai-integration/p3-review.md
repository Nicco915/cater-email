# P3 审核记录

## 初审9b8c576：未通过，尚未集成

源提交a7371cb/82a17a4/623d85e/acb42b2/9b8c576，worker报告离线范围交付和49项新增测试。首次worker_done缺dispatchId被Orca拒绝，随后ctx_f5a4149bddad正确补报succeeded；这是回报参数问题已纠正，不代替代码验收。

协调者从/tmp清除CATER_*后独立合成复现：

- 当前off，route_candidate(mode=assisted)仍提交pending job。
- 尚未完成的pending job可通过record_suggestion(validated=caller)登记，再stage/confirm/process_job ready，proposal adopted而provider_calls=0、job仍pending。
- provider handler中可控时钟推进601秒，已过deadline/lease，pump仍succeeded/recorded（沿用调用前now）。
- 提交后篡改合成源再pump，provider被调用后抛UnboundLocalError，job留succeeded/none。

另代码审核发现profile-bound已知规则全部被路由跳过、发布原子/恢复及并发额度和响应有界处理不足。详细修复要求tasks/p3-review1.md。P3继续原Claude树返工，不cherry-pick、不启动P4，真实provider仍待Gate A。
