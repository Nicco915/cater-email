# P2 三审返工：最终值校验、实际公式定义域、费用行公开闭环

本轮白天全部 Claude。继续原 worktree `/Users/nz/orca/workspaces/cater/cater-ai-p2`、branch `Nicco915/cater-ai-p2`。保留至 fb92fa6 的全部 checkpoint；尚未合入 main，不 push，不启动 P3，不接触凭据/商业数据/外部模型。二审四项要求与设计审核仍有效。以下是协调者独立复现的新缺口及对 worker 所报费用边界的架构决定，不需要新增业务授权。

## A. 最终生效值校验必须位于所有变更之后

当前 `_process_confirmed` 调用 `_verify_effective_parts_records`，随后 `_finish_parts` 内 `_apply_overrides` 又能改字段，校验结果与最终写入值不一致。协调者用真实公开 staging/confirm/build_confirmed_request/process_job 合成链复现：合法 kit 原单价 10.50、数量 6，request 增加 override `record_key=SYN-P001, field=unit_price, value=999`；结果 status=ready，effective_checks 全 pass，重开实际台账 H6=999。

请保证映射路径的全部影响业务值的修改（包括原有人工 override、规范化和价格策略应用）之后、writer 之前执行最终核对；同一最终记录集同时驱动 checks、记录摘要、provenance 和 Excel。不能依靠入口只读或界面隐藏字段，core 公共接口同样不可绕过；也不要让审核后记录被再次覆盖。合法人工修正按原有授权流程保留，但不能把改价等同于豁免金额/费用/箱单核对。不要为解决此项擅自改变所有 v1 旧票处理语义，必要时仅对携带冻结映射的路径接线。

补正反例：上述单价 override、数量/金额/净重 override、重复料号 override 有歧义；对最终生效值错误者必须阻断且无交付文件，审计中不能残留“全 pass 对应交付值”的误导。合法修正的最终数值仍完整复核并输出，冻结摘要/原值不可篡改。错误的映射不能被后续覆盖掩盖其来源或变成另一套未批准规则。

## B. 公式不仅恒等，还须在实际可信输入上有定义、与缓存一致

e52584b 已修复抽样判等和跨行引用，但 locator 只证明有理函数恒等，未执行原始 AST 的实际求值。当前 `_ast_rational` 仅拒绝**恒零**分母，无法排除特定真实值上的零分母。

协调者独立构造两行合法 M/O/P，N 为 `=(J15+M15)*(J15-10)/(J15-10)`（行 16 同理），实际 J=10、M=1、缓存 N=11；完整 `locate_final_chain` 仍认定四角色，无 missing/ambiguous。代数上约掉 J−10 后等价，但原公式在当前输入未定义，不能成为费用/价格链证据。

在保留精确恒等证明及独立业务值重算的前提下，对受限 AST 用实际可信来源值做有预算的确定求值，逐个原表达式分母检查非零；求值结果与缓存按明确的金额/重量精度规则比较。引用值缺失/非有限/错误、实际零分母、缓存伪造/不一致均显式阻断，不能把缺值补 0，不能只求约分后的规范式。原料号/费用/总计定位及 source/sheet/row 绑定不变；预览和正式解析仍共用口径。异常转受控业务问题，不使服务进程崩溃。

新增上述实际零分母反例（缓存看似正确）、非零正常等价重排正例、缓存不一致和引用值缺失反例；验证 locator、预览及执行路径都不能通过错误版式。

## C. 架构决定：费用行作为受控业务角色核算，不能通用忽略行

worker 如实报告 allocated 公共 staging 不通，协调者也独立复现 `kit_mail(allocated=True)` + unit_price 指向第 15 列：0 个可用映射，header_row=10 blocking ROW_COVERAGE。仅 core 私有消费函数测试不构成原定 public 端到端验收，必须补齐。

准许在本 P2 引入**版本化、代码实现的 kit 费用行角色/受控 profile**：明确区分商品明细、费用业务行、总计与结构行。费用行不输出为商品，但必须被覆盖账本归属、有来源证据、参与原总额与 fee-once 核对以及分摊链；不是通用 exclusion。可以新增专用 profile 或明确升级现 profile，先回报所选 schema/API/pin 方案；不得把语义变化偷偷留在旧 profile/validator/adapter 版本或固定摘要外。

最低约束：

- 仅限本票可信资产、已确认发票区域；费用角色由代码白名单语义和结构确定，不能由模型/客户端携带 approved/ignore/pass 来批准。真实源 label、身份列为空、必要费用数值、唯一费用锚点及可信总计/公式关系都要逐项验证；label 碰巧包含 charge 或无料号本身都不足以判费。现实现不支持的多费用/歧义先阻断，不猜一个。
- 商品行即使叫 CHARGE 仍属商品；在费用行放入料号、额外商品字段/业务内容、未知内容、多个费用候选、跨区域/跨票、费用缺值/错总额/错分摊应阻断。不能靠将身份列留空把商品隐藏成费用，不能扫描并忽略所有无料号行，不能把费用行误作表头缩小覆盖。
- 泛用 proposal exclusions 继续独立审查/默认阻断，不能把这次授权扩大成任意排除；现 residue 审批的两类白名单也不扩大。输出费用角色的覆盖/数值核对证据，而不是删除 ROW_COVERAGE 的失败。
- source/bundle/row/role/profile/policy/版本定义等绑定进入服务端 stage 验证与冻结摘要，确认事务复核，执行期从实际源重提/重算；旧 pin/旧 stage 不得静默迁移到新语义，明确重 stage/替代规则，已确认历史兼容策略须说明。
- 核心约定仍为 O 最终单价、P 独立核对、原 I/J 单独保留、fee 恰好一次、舍入差可见、台账 H 写单价/I 留空。不要改模板/列序/类型或以费用行输出商品来迁就覆盖校验。

必须恢复全合成 public 端到端：导入含真实公式缓存且无标题辅助列的 allocated 邮件 → 受控规则启用 → staging → CLI/服务公开 confirm → DB trusted snapshot → build request → process_job → 重开实际台账核 H 与留空 I、商品行数/数量/HS/净重及审计。正例需证明 fee 一次、原/最终金额和舍入差留痕；负例至少覆盖伪费用吞商品、费用歧义/篡改、错误/未知行、stage 后变更、错误 mapping/override 与公式实际零分母，并证明不 ready、无交付文件。不要通过 monkeypatch 私有验证器或手工伪造 mapping_verification、snapshot/DB 信任根制造正例。

## 交付

先报告 C 的最小契约/版本设计，A/B 可独立推进。全部 checkpoint commit，逐项说明修复与测试；初审/二审此前反例继续保留。协调者复核通过后才集成 P2 和启动 P3；此次是原阶段完善，不是把未完部分推到下一阶段。
