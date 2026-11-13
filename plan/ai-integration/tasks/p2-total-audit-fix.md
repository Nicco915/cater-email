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

## 2c3f27e 复核：原例修复，两个相邻吞行变体仍未通过

协调者使用你新增的 `_write_invoice/_proposal` 合成builder独立运行，前两行固定为SYN-A101(qty6,price10.5,amount63)、SYN-A102(qty3,price4.25,amount12.75)，第三行如下，均无真实合计：

1. `(part_code=9（数值型单元格）, description='TOTAL SYNTHETIC SEAL KIT', qty='ON REQUEST', price=5, amount=15)`：validation无blocking且全pass，3行仍变2条。代码只保护str身份；数值9又与上两行qty之和碰巧相等，被跨列累计判为合计。
2. `(part_code='Total Seal Kit', description='SYNTHETIC DESCRIPTION', qty=9, price=None, amount=45)`：同样全pass、3变2。TOTAL前缀SKU因单价缺失不满足“完整明细形状”，qty恰等上两行和，于是被当合计吞掉，必填单价错误消失。

**继续修复，不集成2c3f27e。** 身份保护必须覆盖数值型等实际非空身份，不仅str；TOTAL开头的料号/品名缺失或非法qty/price时仍是商品/歧义行，不能把“不完整商品”当“已证明合计”。对真正落在身份列的合计数量等已支持版式，应以独立的合计标签位置/受控语义与缺少商品身份/字段形状证明，不能再次靠模型范围或数据异常自证。

`amount_col`等语义锚应真正参与依据：禁止“任何单元格=任意一列累计”作为合计证明（料号、HS、单价、sets等数字凑和不是合计授权）。只用已明确的业务聚合角色/结构锚；真实合计数值错误应可被TOTAL_CONSISTENCY或其他明确检查阻断，不能为了兼容未证明的跨列格式扩大弱判据。合计标签在商品描述列、TOTAL前缀SKU、数值SKU与误差/空值等组合都应保留明细或显式阻断。支持原已证明的合法数量/words合计；其余歧义明确hold，不猜测。

补上述两个精确反例及数值ID/Total前缀ID×qty/price缺失或非法的关键组合，核对保留完整行或阻断而非截断后全pass；保留所有既有正反例和公开staging零写断言。

为真实证明兼容，协调者已在**尚未应用2c3f27e的已验收main**生成两份纯合成schema2规则冻结块（普通parts与allocated kit），源字节/adapter结果一起只读保存于 `/Users/nz/Downloads/cater/runtime/ai-orchestration/legacy-v2-synthetic-xvxfj7fb/`。本次明确授权你只读取/复制这个独立合成目录到本树测试runtime（不涉及任何商业或凭据）；相对sources.path可改为测试路径，块与源字节本身不改，检查新代码重放摘要/结果与旧档一致。README说明源代码提交。不要只用新代码重新stage后宣称旧块兼容。

## msg_909e243c4d14 设计修订反馈

数值身份保护、纯合计标签与Total SKU区分、旧档真实重放方向通过，可按以下边界直接实施，无需另等批准。“同列只允许有明细数值贡献者”仍不满足要求：数值料号、HS、单价、sets等列也都有数值贡献，这仍是任意数字凑和。累计证明必须限于明确的受控业务聚合语义，例如映射/受控profile确定的qty、amount及明确已定位net_weight；禁止identity/HS/unit_price等数字列参与候选合计证明。额外不受信的数字列不能因为巧合等于其列累计就获得合计角色。

行首首个非空格只是结构条件，不单独构成可信语义。合计标签须受控完整标签/已支持words合计前缀，不能把TOTAL开头任意描述都认作标签；即使描述处于首列也不自动晋升。数量锚点“有数字即可判总计”只能在已经证明合计标签位置/角色、且没有商品身份/异常明细证据之后使用；缺qty/price或非法业务值不能成为排除商品的依据。

仅为兼容已证明的`TOTAL | 5`数量写在身份列的版式，可要求受控行首合计标签、身份格为行内唯一数值、其值与明确数量聚合锚一致；不得跨任意数字列匹配。若其他版式无法独立证明其合计角色，明确阻断，不以“旧代码曾过”作为放宽理由。新增numeric HS/料号/价格列巧合凑和、首列TOTAL商品描述等反例；内部判据revision不要与mapping schema或validator版本概念混淆。

## 4179a04复核：禁止用数学拟合替代字段语义

原两个反例已修，但新`amount_anchors`枚举所有数值列找`a*b≈c`，不能证明c是金额。常数1×单价副本可以把Unit Price列升级为金额；HS副本/sets也同理，既违反ce24680约束，也引入不必要的组合搜索成本。该实现尚未验收、不集成。

协调者独立精确复现（普通parts_invoice_v1，表头row1，四字段按语义表头映射，after_header stop_at=total）：

```
Part Code | Qty        | Unit Price | Amount | Factor | Price Copy
SYN-A     | 2          | 4          | 8      | 1      | 4
SYN-B     | 3          | 5          | 15     | 1      | 5
TOTAL     | ON REQUEST | 9          |        |        |
```

validation所有check pass、只返回前2条，非法qty被吞掉。原因：E×F=C在前2行成立，C单价列被认作金额锚，末行C9碰巧等于单价累计，被当合计。必须成为阻断回归例。

**具体修订边界**：删除全数值列因式枚举/拟合。聚合锚只能来自受控语义定位：声明字段与独立可信表头/受控profile确定的qty、amount/net_weight；需补原发票金额列时，在已验证同一表头行按明确受控别名唯一定位（可复用既有kit解析器T'Price/原价表头词表），不能猜公式乘积。别名多匹配或无法证明就阻断。身份/HS/单价/sets/任意副本列永不靠数字关系获聚合权。这个修复可以让错误列映射更早被准确拒绝；负例无需为了“必须stage成功再core阻断”而引入弱判据，调整为任一正确边界阻断并证明无交付即可，保留真正合法正例和旧v2档案重放。

数值身份必须在qty锚直接判合计之前得到保护；仅`TOTAL|5`严格两格/已证明数量总计例外允许身份格数值跨到qty聚合。纯合计候选若带无法解释的商品字段或非法业务值，保留为歧义/阻断，不通过将“缺字段商品”改名合计来消除错误。所有旧反例继续；先简报受控语义锚定位方案，随后自主实现，不另开实现树。

## msg_5a86ede3a304 语义锚方案衔接

删除数值拟合、同已验证表头受控别名唯一定位的方向通过，按以下边界直接实施，无需另等批准：

- 提案“声明amount”本身不是可信语义。尤其index映射指向已知Unit Price/HS/身份/sets列或与其他字段冲突时，不能因此获得聚合权。金额锚仍须独立受控语义证据（真实表头/已实现profile或明确已审范围）支持；映射与证据冲突明确拒绝，不用declared字段自证。
- 同一header_row的结构检查`_verify_header_row`只是第一层，需复用现有HEADER_BOUNDARY的语义/来源/范围约束，不能为新锚另开一个仅结构通过的弱入口。多匹配、未证明表头/列角色继续hold。
- 找到实际金额表头只可支持独立合计边界核对，不能把错误提案的amount取值静默换成真实列来“修好”提案。错误字段映射可更早阻断，不为了错列负例必须stage成功放宽边界。

把六列表格反例的amount改成index指向Unit Price（与unit_price同列）也纳入反例，确保单价列不会借声明amount获聚合权；旧合法档案与正常words/数量合计继续重放验证。其他方案细节照已批准范围推进。
