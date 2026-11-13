# P2 独立复审发现返工：伪 TOTAL 吞行

本轮全部Claude。继续原P2 worktree `/Users/nz/orca/workspaces/cater/cater-ai-p2`、branch `Nicco915/cater-ai-p2`（原已验收source1cdea1c）；不reset、不merge其他工作树、不push。主树现有同一P2代码55dc5f0，P3在独立树修改票域/提案接口，请只修复本缺陷，不改P3相关功能/迁移。全部数据合成，原凭据/商业材料/模板/hold/outbox约束不变。

## 已独立复现

E.4审核db9447f位于 `/Users/nz/orca/workspaces/cater/cater-ai-p2-audit/reviews/p2-independent/`，报告和synth.py纯合成可读。NEG-2：3行商品明细，末行SYN-A103的description为TOTAL开头且qty为非数值文本，之后没有真正TOTAL行。协调者在主树用该synth +公开extract_workbook/instantiate_rule_template/build_standard_records再次复现：输入3行，只有SYN-A101/A102两条记录，validation所有check pass。

下游预览INVOICE_TOTAL_NOT_FOUND/FACT_MISSING与确认仍阻断，未发现错误交付；但验证器不能声称全覆盖却静默丢弃商品行。`_classify_total_row`只排除**已消费**的身份值，而解析在疑似TOTAL处提前截止后末行身份根本不在该集合，构成循环自证。

## 要求

修复**行选择Resolver与验证器覆盖/合计分类的共同边界**：合计角色必须有独立结构/语义/数值依据；商品身份/行形状应从可信身份列与完整原始范围判断，不仅来自已截断的consumed集合。不凭任意描述含TOTAL或任意一格有数字就终止明细；未知或歧义行继续覆盖并阻断，不能丢掉它来让缺失/非法qty检查消失。禁止以skip该case或增加global ignore解决。

保留真实TOTAL及Total品名/料号、双表头、费用角色、TOTAL后第二业务区域等原正反例。新增末行及中间行描述TOTAL、未见过料号、qty非数字/缺失、有/无真实合计、不合法合计锚点等变体，确保3行全保留或显式阻断，不会再产生2条记录+全pass。正确合计与已验收allocated公共流程仍通过，固定模板不变。

版本和兼容如实处理：有效旧rule冻结块应可重放；曾依赖此吞行bug的提案/stage应拒绝而不是保持错误行为。不能无意改变全部旧验证结果/摘要、或悄悄跳过pin；必要的新语义版本先报告兼容办法。本次尚无已交付生产模型快照，不伪造自动迁移。

用E.4 NEG-2公开staging链证明修复后拒绝且无提案/任务/交付越权写；附原合法POS-1回归。无需改独立审计报告历史记录，业务代码与回归tests由你修、checkpoint commit并报告；非零新增失败表示未完成。协调者审核后集成，P3由协调者另行告知衔接，worker不得私下merge/cherry-pick P3。
