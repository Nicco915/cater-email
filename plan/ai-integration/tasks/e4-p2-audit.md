# E.4 白天 Claude：P1/P2 独立对抗复审

在协调者提供的已验收 main base 上使用独立 Orca worktree，与P3开发并行；只做独立审核和合成复现，不改业务代码、迁移、模板、评测资产或协调者计划。你不是P2实现者，不信任实现测试的预期值；读 README.md、contracts.md、p2-review.md、p2-rework-design.md 以及 evals/ai_mapping/README.md / docs/ai-mapping-evaluation.md（存在时）了解验收边界。旧DeepSeek分工已被当前白天全部Claude覆盖。

目标：审查实际公共输入→服务端stage→确认事务→可信快照→core→实际Excel/追溯链。优先找错误放行、漏/合并行、串票、错价格口径、伪费用、过期stage/审批/lease上下文、映射或override绕过最终核对、hash/版本/来源替换。至少选5个不照搬现有tests预期的独立负例和一个合法正例，生成纯合成材料，公开API/CLI执行并重开输出验证；若拒绝应验证无交付文件/零越权状态变更。可使用既有合成builder作脚手架，但预期按业务契约自行推导，不能以已有测试passed作为结论。

只允许在 `reviews/p2-independent/` 添加合成复现脚本与精简报告（不得包含真实商业/联系信息或凭据）；临时数据库/邮件/Excel放忽略runtime或tmp，不提交。记录命令、代码base、反例、预期与实际、严重级别、可达公共边界；无问题也如实写覆盖及限制，不能宣称绝对质量。评测资产的selfcheck不是实际实现评分，本任务不冒充已跑P5全量corpus适配。

发现阻断缺陷立刻通过ask/status报协调者；不要自行修复、合并或让P3 worker修改P2。无真实模型/邮件网络，不读取复制.env/keychain/商业input/main runtime；模板/hold/outbox/生产权限不变。不push，不启动子agent。完成后commit你拥有的审核脚本/报告，报告hash与结果，worker_done后停止；协调者决定集成与后续派发。
