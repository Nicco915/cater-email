# P2返工设计审核

worker方案msg_9f4aef9b4d63：parts profile v3只作用parts、实际映射记录进入writer；server stage IDs原子确认；精确source review复核；无标题受限公式依赖图；CLI确认与Web审查表单。方向通过，以下约束已反馈。

返工方案方向通过，可按里程碑实施；这仍是未完成P2的Claude续接，P3以后DeepSeek。补齐以下衔接，避免新一轮接口假闭环：
1 profile新增target_kind/ticket_required/ticket_scalars等所有影响执行语义的键，必须纳入profile_definition_digest（现函数只摘取固定旧字段）；版本pin与定义摘要都验证。测试修改其中任一项但版本不变也应拒绝旧确认重放。
2 ticket scalars不能为凑e2e而直接相信candidate预览总值或HTTP数值。invoice_no/gross_weight/packages须来源于本票已确认区域、可重提并核对的证据引用；若规则模板需支持锚点/单元格选择器，设计为受限声明式、唯一定位、范围绑定，不能允许任意表达式/路径。跨区域标量不应被错当跨行detail join，也不能绕过票域/行覆盖/来源追溯。原P1 API签名不变不代表数据契约无需文档测试。
3 server-owned staged IDs确认时要在同一事务复核当前plan/fingerprint、candidate、实际源hash、规则状态/适用拒绝条件及pins、完整server验证证据，再原子采用/建票。stage之后停用/替代规则如何处理要明确：未确认不得套新规则/静默过期，已确认重试不得被后续停用影响。阶段失败全部零写，保持无关票不变。
4 新增server stage字段要有真正增量迁移和升级测试（检查已运行migration16的库也能安全升级，不只改CREATE TABLE文本），历史不完整stage记录需明确失效/重stage，不能伪造验证。审批每次理由和拒绝理由均保存，实际DB rowcount复核避免并发双采用。
5 split_preview与正式解析共享定位器是正确方向，但保留原/最终金额两个事实及舍入差，不能改一份总额掩盖原发票。无标题公式链按本次已确认业务语义验证，每行分摊比例与Σfee都核，常数或未知/跨表公式不允许自己凑等式通行。
先完成基础修复和公开入口到实际Excel的真实链路证据。普通实现自主，不需等我另批；业务新歧义ask。

## 2026-11-13 二审返工方案审核

回报 msg_c24a002fb3fa（task_96fc2199a9b2 / ctx_c651eee3c8bc）：Claude 确认四项独立复现属实，拟在消费覆盖后立即校验实际记录、统一 amount/total_price 名称，以有预算的精确有理多项式规范化替代 spot sets，绑定当前行并在 Fraction 前限制字面量，按物理行配对并拒绝有歧义的 override。方向通过，继续原树 Claude 实施；尚无修复交付或验收。

补充必须落实的约束：

1. 总量依据来自本票可信、可重提的源单元格/已确认业务事实。`InvoiceInfo.total_qty` 当前是明细和（`qty_cell_sum`），不得称作独立 TOTAL 单元格证据。区分明细守恒、原行值对比、实际总计、箱单交叉核对；缺少独立锚点时不得虚构，现有必需依据缺失继续阻断。全部覆盖的字段及依赖都要核对，不能只有 unit_price 获得保护。
2. `kit_allocated_final_v1` 原单价/原金额与最终 O/P 两套事实必须分别保存；effective 校验按冻结且已批准的价格策略进行。禁止 overlay 回原价却保留 allocated 通过标记，禁止把最终 ΣP 强行比成原 TOTAL 后否定已授权的舍入差；fee 只能计算一次。映射失败不得退回旧值继续 ready。
3. 有理多项式判等的运算预算要在展开/交叉相乘前执行，避免先产生大中间结果再检查；精确引用绑定保持 source/sheet/row，嵌套 ROUND 等无法证明的形态明确阻断。分母在实际可信输入上须非零；代数约分不能掩盖原表达式的零分母。缓存值重算继续独立执行。
4. 物理行配对至少绑定实际资产、sheet 和 row，并核对身份字段来源；相同整数行号或相同料号都不构成跨资产一一对应证据。合法重复料号分别输出并溯源，不确定的跨区域 join 仍阻断，不借修复引入按顺序猜配。
5. Description 映射 product_name 的正例应是同字段合法业务值和可信来源，最终输出满足原字段质量要求；“不同列值被写出”本身不能证明语义正确。错误行金额映射单价必须保留为阻断反例，并验证无交付文件。

以上为二审既有安全与质量边界的具体衔接，无新商业授权，无真实外联，P3 仍等待协调者验收集成。

## 三审费用行契约审核

msg_ea5b5bf9d814 报告 A/B checkpoint 8203b95（待独立复核），并提出新 `parts_invoice_kit_v1` v1、`fee_row_role`、adapter v2 和执行期费用重绑定。方向通过，继续实施以下最小闭环：

- 专用 profile 明确 pin 已批准 `kit_allocated_final_v1` 价格策略（含版本）。本次 allocated 路径要求恰好一个完整、唯一、可核算的费用角色，不是只要求数量≤1；普通无费用旧 profile 保留旧语义。profile 内所有影响执行的配置（包括 fee_row_role、price_policy 及将来字段）必须进入 definition digest，不继续依赖易漏字段的固定旧键列表。不能因模板只映射最终 O 单价，就拿 O 列去解释费用行的原单价/原金额；原 I/J 与最终 O/P 语义分别由可信定位证明。
- 费用分类须由确定代码从实际 bundle 验证身份列为空、精确白名单标签和受控的原始数量/单价/金额列、允许单元格形状与数值关系，禁止泛化 charge 子串判断。输出覆盖账本中的 fee role 与来源；所有未解释内容行仍阻断。费用原额、原发票总额、分摊 ΣM 及原始/最终价格链仍需独立核对。
- adapter 版本变更、profile/validator 语义版本和完整定义摘要在 stage、事务 confirm、frozen block 与执行重放一致比较；adapter digest 包含 fee_rows 完整证据。若语义改变导致未发布 P2 的旧 stage/确认不可用，明确拒绝并提示重新 stage，不能自动重签旧摘要；正式旧单票 v1 不受影响。不得笼统声称旧确认兼容而实际全部抛弃，文档需写清适用范围。
- 执行期费用绑定必须包括真实资产 ID/hash、sheet、物理 row、标签和实际金额/必要字段值，不能只按文件名或行号认同。同名不同资产、替换费用、伪造来源、跨票/跨区域都拒绝。无效 fee role 不能降级成“未启用策略”并按原价继续 ready。
- 真正 public allocated e2e 必须使用实际导入/stage/confirm/DB snapshot/core/writer，验证最终 H=O、I 留空、fee 一次和舍入差，同时补伪费用、缺失/多费用、实际零分母、篡改/旧 pin 的阻断反例；私有消费函数构造结果只保留为定向测试。

编排记录校正：该 status 使用旧 task_96fc2199a9b2/ctx_c651eee3c8bc 标识；worker-show 已确认其 succeeded/exited/released。当前唯一原生续接为 task_bfe9717bde44 / ctx_120ed6868ca1，terminal term_3e33b3d1d5ade4ab4c9b41ca252e621a、同一工作树。后续回报/提问/worker_done 必须使用当前标识，不能向旧任务结算；无重叠活跃 worker 的证据，不重复启动。
