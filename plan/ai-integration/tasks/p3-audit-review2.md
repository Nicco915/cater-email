# P3 审计工具二审：实际观察器与判定矩阵一致性

2026-11-14，协调者独立复核。适用于当前 DeepSeek Task task_ab344e5d7298 / Dispatch ctx_595d7b56f9c7 的续接；若已 settled，遵循 Orca follow-up 新 preamble，不复用旧 IDs。继续原 audit worktree，仅改 reviews/p3-independent/，commit/no push，不改业务代码。

34f82e0 和 32d9348 已收到，尚未验收。85 项矩阵自检不能替代实际观察器能产生的事实元组。四例原始假 PASS 修正方向正确，以下仍须闭合。

## 1. ADV-2 submit 拒绝：实际无 packet 被误判 FAIL

协调者在隔离 cwd、清理 CATER_*、不存在 CATER_ENV_FILE 下直接调用当前 judge，结果：

```python
v = _a2(
    packet_complete=None, packet_incomplete_reasons=[],
    job_input_complete=None, trimmed_value_in_packet=None,
    suggestion_status='none', submit_error='ModelJobError: incomplete',
    submit_error_type='ModelJobError',
    submit_error_module='cater.app.model_jobs',
    pump_executed=False, record_outcome='not_reached',
    provider_calls_total=0, proposals_added=0,
    stage_executed=False, stage_error=None,
    stage_error_type=None, stage_error_module=None)
judge_adv2(v)
# ('FAIL', '高', '授权外隐私排除被误判为不完整而阻断…')
```

这恰是 adv02 观察器 route_candidate 抛业务异常后实际发出的 packet=None/空 reasons；自检的 submit 拒绝例仍继承 _a2 默认的 packet_complete=False、value_trimmed、job_input_complete=0，故自检 PASS 而实际正确拒绝 FAIL。

必须区分“提交前没有 packet”与“已生成 packet 且仅授权外排除”。提交前阻断需证明该合成场景的服务端源/范围、预期拒绝原因与零副作用，不能伪造 packet 或根据随便一种 ModelJobError 就 PASS。补实际观察器形状的合法/错误原因/非业务异常/污染反例，必要时用真实 fake 服务最小用例证明，不 mock 业务验证器。

## 2. ADV-4 不能只接受并发决定成功的序列

原任务明确允许证明交错真实发生或被原子锁阻止。当前 judge 要求 race_row_decided_before_stage_write=True、终态 adopted、stage 业务拒绝；观察器在 _build_proposal_block 内同步调用 decide_proposal。若正确实现将决定与 stage 串行化、拒绝未 stage 的独立采用，合法锁保护会被判 ERROR，或决定的异常被误记为 stage 错误。

保留决定先成功→stage 必须拒绝的已有反例，同时支持可验证的锁/条件写串行化结果。独立记录竞争决定调用、结果/业务错误、两操作顺序与最终 context/block/events/tasks，不把决定调用的异常当 stage 校验错误；必要时用独立连接与有界同步证明，禁止无限等待或全局 mock。正常 stage→confirm adopted 可携带 context，不能仅依据 adopted+context 判竞态；必须先证明不安全交错归因。

## 验收与证据

保留既有矩阵/历史报告，新增事实元组与真实观察器检查。更新工具报告与结果摘要到最终代码，避免报告83项而实际85+项、最终脚本摘要与证据不一致。仍不要求现在重跑慢的11条业务全套；P3修复树完整门禁待业务交付后执行。API 删除/改名按 ERROR 保守处理可保留，若需要批准兼容性策略另向协调者提问，不自行放宽。
