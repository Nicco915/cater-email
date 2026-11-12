# 派发与依赖登记

Run：`run_44a2168ffbe2`。完整计划基准commit：`6600e4f`。协调者主树：`/Users/nz/Downloads/cater`。

|阶段|负责人/预计量|Task|依赖|
|---|---|---|---|
|P1|Claude20%|task_ac591f93c1ce|P0|
|P2|Claude25%|task_23168d9d4bd8|P1|
|P3|Claude20%|task_d82ad05695ea|P2|
|P4|Claude15%|task_ac0039f14437|P3|
|E|DeepSeek10%|task_bce9a58da476|P0；与P1并行|
|P5|Claude10%|task_4050d74e58b7|P4、E|

## 已启动的独立worktree

P1：`/Users/nz/orca/workspaces/cater/cater-ai-p1`；branch `Nicco915/cater-ai-p1`；dispatch `ctx_399a0dc3b391`；terminal `term_c8ea3426-9d9e-4856-b126-e283825cee12`。Orca原生worker-start new-child，setup skip，不复制凭据/真实runtime。新worktree默认keptOpen，验收后再按所有权安全清理。

E：`/Users/nz/orca/workspaces/cater/cater-ai-eval`；branch `Nicco915/cater-ai-eval`；dispatch `ctx_f7bc58858ac1`；terminal `term_92f4e944-a51f-4703-af89-e6efe1f7b01c`。Orca创建Git worktree，专属terminal启动dsh；鉴于原生附加不支持该Harness，使用返回preamble的手动dispatch，初始prompt只投递一次，后续只用mailbox协调。验收归档后关闭精确窗口。

P2-P5仅登记依赖，尚未启动；协调者审核并集成前阶段后，从已审核main建立后续worktree。工作树间不共享编辑和数据库。每个worker必须commit并报告hash，协调者审核后cherry-pick，不push。详细CLI回执保存在忽略的runtime/ai-orchestration，不含邮箱秘密。
