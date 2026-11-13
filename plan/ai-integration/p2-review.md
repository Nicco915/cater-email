# P2初审：未通过，等待返工

源8999e88+1643f97，42个新增测试。未改主树、未集成。协调者在临时合成服务独立复现：缺少规则必需条件仍match1；parts mapping可stage进machine候选；伪造单条pass checks能adopt proposal；篡改资产后残留审批仍写新plan；常数最终价和任意显式fee可启用要求公式证明的allocated profile。代码审核还发现验证mapping记录未驱动实际输出、无标题公式布局无法识别、confirm原始块输入未绑定stage及CLI/Web确认闭环缺失。完整要求见tasks/p2-review1.md。

## 2026-11-13 二审：仍未通过

已审核返工 checkpoint 080d1b3/4777d58/843b852/4817cda/5cc63af；未集成 main。确认记录开始实际驱动输出、CLI/Web 有公开接线，但发现输出质量阻断：映射覆盖发生在旧业务核对后，错误正例把行金额当单价仍 ready 并写入实际台账。协调者独立运行该测试 1 passed，说明测试目前接受错误业务值，不能证明质量。

公式 locator 另独立复现固定两组抽样可被非等价公式通过、行 15 引用行 16 整链仍完整匹配；科学计数法字面量在界限检查前构造 Fraction，需限制解析资源。实际消费还按 part_code 建字典，违背 P1 row_keyed 对重复料号物理行的保留约定。详细反例、修复范围和验收见 tasks/p2-review2.md。继续 Claude 原树返工，P3 不启动，无需用户介入商业决策。
