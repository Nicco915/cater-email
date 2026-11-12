# 公共契约与验收边界 v1

架构计划：README.md。所有模型相关能力初始off。该文件是跨worktree契约，worker可以提出改进，破坏性修改先发给协调者和依赖任务，不得私自改变约定。

## 1. EvidenceBundle（版本化JSON，原始文件只读）

必须有schema_version、bundle_id、source manifest（source_id/sha256/media_type）、regions及coverage/incomplete信息。cell evidence包含稳定evidence_id/source_id/sheet/cell、raw_value/raw_type、formula（如有）、cached_value/cache_present；正文包含segment/table/row/cell定位和原文本。不要求“看起来数字”就转float；标识符前导零保留。完整性不能由模型或截断上下文宣称。

稳定ID基于文件内容/定位和提取器版本，而非随机UUID；重放同版本同文件可重获相同证据引用。bundle摘要绑定源hash和提取器版本。sources使用系统分配ID；模型不能提供任意磁盘路径。对原值与公式缓存不一致、xls无法提取所需公式证据、超限等保留状态并拒绝依赖该证据的推断。

## 2. MappingProposal（建议，不是事实或批准）

包含schema_version、proposal_id、bundle_id/digest、candidate_scope、region_refs、field_mappings、identity_links、profile_refs、evidence_refs、unresolved_questions。模型提案不能自己设approved/ready/actor/ignore_blocking，也不能提供最终输出文件/任意value覆盖。建议置信度只供展示，不决定放行。

允许操作是枚举定义的有限声明式读/关联/已实现profile；首版不提供任意公式/代码执行。计算只调用代码内版本化规则，不对模型字符串eval。拒绝未知字段、未知版本、非法引用、跨来源范围和未解释明细行。审核人声明的排除通过独立review对象，不与模型输出混为一谈。

## 3. ValidationResult / Confirmation

checks包含rule_id/version、pass/fail、evidence_refs、scope、expected/observed、blocking、reason/action。程序重新读取原数据，不盲信模型提取值。分票/行归属覆盖不重不漏，重复料号按稳定行身份区分。

review包含真实actor/role、reason、time、batch/plan/fingerprint、candidate/source hash/region/profile范围、批准类型及精确差异。只有服务端可签入actor/时间。价格/身份等歧义必须单独决定，不能用残留审批替代。

## 4. Registry / Snapshot

规则id+version不可变，draft/enabled/disabled、适用和拒绝条件、mapping/profile、审查和测试来源、parent/superseded关联齐全。模型提案->本票确认->启用通用规则是三个不同权限动作。系统自动应用已审核规则要记录system actor+rule version，不能伪造人工确认。

新增快照schema需向后兼容v1，映射/规则/审批/证据摘要所有影响业务字段都进入canonical trusted hash，数据库trusted hash与实际消费payload绑定、源文件hash和票域复核保留。重试不调模型，规则更新/模型变化不改变已确认记录。撤销/重分析新版本，不覆盖。

## 5. Provider / Jobs / Trace

Provider输入仅允许的数据化证据和相关规则，输出提案/问题解释；无shell/SQL/发信/系统文件工具。fake provider始终可用，无真实联网默认。记录provider/model_id（如可用revision）、prompt/schema/extractor/validator版本、输入摘要、响应、tokens/耗时、错误、取消及采用状态。保留必要的可见理由/引用，不收集内部思考链。数据库持久队列须能处理重复请求、过期租约、取消、重启和晚到响应。

追溯链artifact+sheet/cell -> record/field -> raw/computed inputs -> evidence+source hash -> mapping/registry/proposal -> checks/review -> snapshot+template/validator versions。失败和拒绝也保留。普通append-only审计不是防DB管理员篡改保证；本阶段准确描述限制。

## 6. 工程约束

已有process_job JSON边界与标准记录保持兼容。模板只经现有writer输出，模板契约不受provider影响。核心执行路径不联网；UI既有CSRF/Origin/Host/escaping保护保留；路径安全/资产范围/TOCTOU/状态与outbox边界不可削弱。秘密不进配置序列化、数据库、日志或Git。所有测试合成，真实数据仅协调者在主机授权范围测试。

## 7. 交付证据

每阶段必须展示正向与对抗失败结果、可重放源定位、原流程回归、commit及变更清单。最终输出需重开校验和非目标包部件哈希检查；明确Excel应用实际验收与程序回读的区别。固定样例成功或模型意见一致不构成完整质量证明。
