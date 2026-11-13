# P3 白天 Claude：P2 后离线模型建议与持久任务交接

完整读取 README.md、contracts.md、tasks/p3-day-claude.md、p2-review.md、p2-rework-design.md。本文件是当前补充任务书；历史 p3-claude.md/deepseek.md 不代表当前负责人。协调者确认主树完整回归与验收后才启动；启动消息给出准确 base commit。用户授权独立 Orca worktree、checkpoint commit、协调者审核。本轮只用 Claude，不自行派发子任务、不 push、不合并其他分支。

## 接手基线

P2 代码集成终点 55dc5f0（source 1cdea1c）；最终验收证据见后续 p2-review.md。现在有规则库、ProposalStore、MappingConfirmationService、SourceReviewService、schema2 inline frozen mapping、server-owned staged ID 原子确认与执行期实际重放。`parts_invoice_v1`、`parts_invoice_kit_v1` 是不同受控 profile；后者 pin `kit_allocated_final_v1` v1、受控费用角色，adapter schema2。先阅读 docs/evidence-and-mapping.md、docs/multi-ticket-offline.md 以及相关实现/测试，不复刻另一套确认/持久队列框架。

P2 审核中修复的边界必须保持：原/最终价格事实分开；受控 AST 精确判等+实际输入求值+独立缓存重算；原费用 I/J 与最终 O/P 分离；fee 恰好一次；所有覆盖/人工修正后、writer 前验证最终记录；重复料号按物理行保留；未知行和泛用 exclusions 不自动放行。模板 H 写最终单价/I 留空等全部旧约束继续。

## 实施范围与先报契约

完整实现 README P3 的离线部分：provider-neutral/fake、模式off/shadow/assisted、SQLite durable jobs、租约/重启恢复/幂等/有限重试/取消/晚到响应防护、证据最小化与闭包/来源索引、版本化prompt与严格提案验证、规则优先路由、CLI显式提交/查询/取消和可审核trace。先简报状态机、幂等键/租约token、provider与服务API、迁移号及P2提案衔接设计，再分步骤开发与commit。

模型提案不是通用启用规则。本票采用和通用规则启用继续是独立权限动作；不能为让模型建议进入现有 rule-only staging 接口而自动创建/启用通用规则。P2已有server stage只接受已启用规则，若需新增per-ticket proposal staging/冻结来源契约，请先发给协调者明确兼容扩展与审计设计，不擅自用假rule key/伪人工审批绕过。P4负责完整审核UI，本阶段CLI/服务须有明确交接，不能用手工SQL/改JSON替代操作闭环。

所有输入只由应用加载可信资产和证据；模型无磁盘路径/文件读写、shell/SQL/邮件/审批工具。provider输出必须经过严格schema/引用/票域/完整性与业务约束；不能通过清理未知字段、删除错误行或强制改profile修成通过。闭包不足/上下文超限留下可见状态，不以截断摘要宣称全票完整。最终core执行/重试不调用模型。

off必须零provider调用、零真实网络；shadow只允许建议/作业/审计记录，不改变plan、任务、确认状态、规则启用、hold或outbox；assisted也要显式用户审查确认，不能自动ready。未知/坏提案、伪批准/值覆盖、取消/过期lease/旧plan响应必须保留失败或拒绝审计，不能覆盖新版本。已知规则路径不因模型失效停止。异步作业接线沿用应用现有生命周期，不能只测试孤立队列类。

## Gate 与验证

Gate A尚未决定供应商/端点/数据范围/预算。本阶段不得选择真实供应商、实现默认外联或发出任何真实model/mail请求；真实provider适配留显式待决项，可先保留无联网接口/fake transport契约。不得读取/复制主树.env、keychain、商业input/runtime到worker、prompt、配置序列化、日志、DB或Git；不得要求用户聊天发密钥。普通网络技术文档查询可以进行，但绝不向外发送仓库/商业材料。

测试全部合成与隔离runtime。worker缺失商业fixture的已知基线与新增失败分开，不能改测试掩盖；主树最终完整回归由协调者执行。用公开CLI/AppService路径展示规则优先、未知→fake建议→验证记录、取消/恢复/晚到响应、off零调用、shadow零业务变更；对抗不合法引用、越权输出、prompt injection和日志/配置秘密泄漏。最终报告准确区分离线完成、真实provider待Gate A、未做真实模型或实单验收。

不可编辑协调者 plan/ai-integration、evals/ai_mapping、docs/ai-mapping-evaluation.md、docs/testing-and-production.md，不修改固定模板或生产业务授权。所有代码由你的独立工作树提交并报告hash、测试、剩余风险，stop after worker_done；协调者审核集成后才开始P4。
