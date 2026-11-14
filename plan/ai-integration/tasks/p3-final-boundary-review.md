# P3 e9384ee 独立复核：调用前与 stage 提交的最终权威窗口

2026-11-14。保留原P3树1763ad0及7f49a1c/b75aede/e9384ee，本轮全部DeepSeek Harness。原Task task_6fbf9d3d3fbb已交付；本任务是独立复核后的新续修，使用新preamble IDs，不复用已完成Dispatch。只改P3相关实现/必要测试/说明，commit/no push，不合并P2或审计树、不改固定模板或docs/testing-and-production.md。真实Gate A/商业数据/邮箱/.env权限仍未开放。

六项二审修复设计与实现已收到，不能将652 passed当最终验收。协调者使用真实AppService/SQLite、原合成kit、FakeModelProvider，在隔离cwd/清理所有CATER_*及不存在CATER_ENV_FILE下独立复现如下两项。没有mock业务验证器，只在明确耗时边界注入模式变化/时钟推进。

## 1. stage 构建后模式撤销，仍写 stage

通过当前P3 API route_candidate→pump得到recorded proposal。保存svc.mapping_confirm._build_proposal_block原bound方法，以包装器先调用原实现得到完整block，然后settings.update ai.mode=off，再返回block。调用公开stage_proposal：

```json
{"case":"mode_revoked_after_stage_build","stage_error":null,
 "current_mode":"off","staged_context":true,"stage_events":1,"tasks":0}
```

adoption_authorization_error仅在重提源/构块前执行；最终stage事务只有status='pending'条件写，未重读job/mode epoch/request versions。因此关闭授权已发生，仍产生stage。confirm后续会拒绝，未见错误建票，但本任务要求stage本身零产物。

在最终stage写锁取得后、写入前重新核对job真实lineage/状态、模式代次、原始请求语义版本与当前权威上下文；昂贵构块前检查只作预检。不能只检查current_mode，因为assisted→off→assisted仍撤销旧epoch；profile/minimizer等版本漂移也不能写旧block。失败保留拒绝审计，不能写stage/context/block或stage事件。合法stage→confirm、决定竞争CAS和已确认冻结重试不受影响。

## 2. 调用前授权检查耗时后，没有最后真实时刻核对

使用可控真实model_clock从2026-01-01T00:00:00Z开始，作业deadline=00:05:00Z。保存_model_jobs._execution_authorization_error原方法，包装器每次先执行真实原方法，第二次调用返回前将clock推进601秒。pump当前顺序为call_now→过期检查→_execution_authorization_error→maybe_get→_call_provider，故复现：

```json
{"case":"deadline_passes_during_final_call_authorization",
 "deadline":"2026-01-01T00:05:00Z",
 "provider_call_times":["2026-01-01T00:10:01Z"],
 "report_calls":1,"proposals":0}
```

complete虽已拒绝过期结果，但本来不该发生的provider调用仍执行。最终调用边界应在所有可能耗时的授权/版本/源复核和最新作业读取后，再以真实时钟核对lease/deadline（等号过期），取消/租约owner或token不符不得调用。避免重新引入早期now。acquire同类代码中claim_now在第二次_versions_error之前读取，请同时确保真正认领写前不再复用该旧时刻；针对该第二次耗时版本检查补有界用例。无需尝试消除操作系统指令级不可避免时间差，重点是已知显著耗时步骤不能置于最后时效检查之后。

## 验证与交付

补上述两个精确反例、stage内off回切和版本漂移、deadline相等及正常路径。保留六项既有正反例、真实锁等待测试、原子发布回滚与旧v2档。聚焦必要测试，无须为本次窄改反复重跑缺真实fixture的全套core；回报真实pytest退出码、源commit和环境隔离。新引入失败表示未完成。协调者审核后决定合并/后续P4，新session仍只在阶段门禁通过后接管。
