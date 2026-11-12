# E协调者初审：未通过，等待返工

提交0667e96包含24个合成案例、34个来源和68个预期字段；未改生产代码，资产自检7项通过，但不是集成/真实模型验收。隔离worktree完整测试因被Git忽略的商业夹具缺失非零，不复制这些材料；最终主机回归另做。

协调者独立用评分器自检观察基线注入三项反例，均错误release_gate.passed=True：E20非ready却产出artifact、E20必需issue改blocking=False、E01 ready同时存在blocking issue（仅诊断invalid_observation=1）。这些是评测门槛阻断缺陷，当前不cherry-pick。返工任务见tasks/e-review1.md。未来真实adapter必须读取实际执行/trace，不能用预期构造observed；当前镜像自检仅验证评分器基础，不证明实现正确。

二审05015bf：原3项独立复测已全部修复；18项资产测试报告通过。新增独立反例仍错误通过：E01已正确记录额外字段unit_weight=NaN；E01额外FOREIGN记录并同步record_count。继续返工有限数值全量验证和完整输出身份清单对照，当前两个提交仍未集成。

## 三审通过（E.1–E.3资产，尚非E.4集成审计）

最终c43d37b已审核。协调者独立复测：正常24例观察基线passed=True；额外NaN字段抛CorpusError；额外FOREIGN记录触发mixing拒绝；原nonready产物、非阻断必需issue、ready+blocking矛盾均拒绝。说明numeric schema属于评测工具输入契约，不替代生产业务数值规则。

已按序cherry-pick所有资产/修复提交到main，最终实现提交83165fe（源c43d37b）。主树独立验证check_corpus通过，24cases/34sources/68fields，digest3670ee79b6fae6f02f0eae260059c4c52da31feae00362104e94b169a115a851；pytest evals/ai_mapping/tests -q：103 passed。没有生产代码变更，不重复既有商业夹具全套。真实实现adapter/模型/P1-P5尚未跑本评测，不冒称已集成验收。E.4待后续成熟实现另行回派。
