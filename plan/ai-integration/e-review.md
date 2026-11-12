# E协调者初审：未通过，等待返工

提交0667e96包含24个合成案例、34个来源和68个预期字段；未改生产代码，资产自检7项通过，但不是集成/真实模型验收。隔离worktree完整测试因被Git忽略的商业夹具缺失非零，不复制这些材料；最终主机回归另做。

协调者独立用评分器自检观察基线注入三项反例，均错误release_gate.passed=True：E20非ready却产出artifact、E20必需issue改blocking=False、E01 ready同时存在blocking issue（仅诊断invalid_observation=1）。这些是评测门槛阻断缺陷，当前不cherry-pick。返工任务见tasks/e-review1.md。未来真实adapter必须读取实际执行/trace，不能用预期构造observed；当前镜像自检仅验证评分器基础，不证明实现正确。
