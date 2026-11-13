# P2初审：未通过，等待返工

源8999e88+1643f97，42个新增测试。未改主树、未集成。协调者在临时合成服务独立复现：缺少规则必需条件仍match1；parts mapping可stage进machine候选；伪造单条pass checks能adopt proposal；篡改资产后残留审批仍写新plan；常数最终价和任意显式fee可启用要求公式证明的allocated profile。代码审核还发现验证mapping记录未驱动实际输出、无标题公式布局无法识别、confirm原始块输入未绑定stage及CLI/Web确认闭环缺失。完整要求见tasks/p2-review1.md。

## 2026-11-13 二审：仍未通过

已审核返工 checkpoint 080d1b3/4777d58/843b852/4817cda/5cc63af；未集成 main。确认记录开始实际驱动输出、CLI/Web 有公开接线，但发现输出质量阻断：映射覆盖发生在旧业务核对后，错误正例把行金额当单价仍 ready 并写入实际台账。协调者独立运行该测试 1 passed，说明测试目前接受错误业务值，不能证明质量。

公式 locator 另独立复现固定两组抽样可被非等价公式通过、行 15 引用行 16 整链仍完整匹配；科学计数法字面量在界限检查前构造 Fraction，需限制解析资源。实际消费还按 part_code 建字典，违背 P1 row_keyed 对重复料号物理行的保留约定。详细反例、修复范围和验收见 tasks/p2-review2.md。继续 Claude 原树返工，P3 不启动，无需用户介入商业决策。

## 三审：fb92fa6 尚未通过

worker 交付 e52584b/e3e4c13/fb92fa6，报告 app579 passed/7 skipped、core 缺商业夹具 51 项与基线一致；已修复前轮抽样/跨行、字面量资源、覆盖后核对与物理行消费。协调者发现最终 override 仍在生效核对之后：完整合成公开链修改单价为999，ready、effective_checks 全 pass，实际台账 H6=999；原始 AST 的实际零分母也可被有理恒等判等放过。上述均已独立复现。

worker 主动报告 allocated 费用行被 ROW_COVERAGE 阻断，协调者独立复现。决定按版本化受控 kit 业务角色核算费用，保留覆盖/金额/fee-once/来源审计；不授权通用忽略/任意 exclusions。完整返工与 public e2e 验收要求见 tasks/p2-review3.md。主树仍只含已验收 P1/E 与计划；P2 不集成，P3 不启动，无需用户介入。

### 三审交付 0297c0e 复核

8203b95/f42597f/0297c0e 已交付。协调者从 /tmp 清除全部 CATER_* 后独立运行四组定向测试（final_formula、mapped_execution_checks、mapping_fee_role、mapping_freeze）：70 passed/2.49s；A/B 修复与 allocated 公开正例已覆盖。仍未验收：8cc25a2 约定的价格策略 pin、费用恰好1、完整 profile 定义摘要与资产ID/hash费用绑定尚未落实；费用业务列仍沿用映射最终 O 单价解释，测试为绕过限制删掉原费用行 I 单价，必须恢复原 I 非空结构并按原/最终两套语义验证，不能删源值迁就实现。

当前原生 follow-up ctx_5b17a85ad82c 正在继续 8cc25a2 契约；上述具体差距已通过 mailbox 反馈，不另开实现树，不合入 P2、不启动 P3。
